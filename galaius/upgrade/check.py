"""One release check: is there a newer signed release, and if so install it beside the running one
and make it active. Run by a supervisor from the ACTIVE runtime (`galaius upgrade check
--background`), so the newest code always does the fetching; a person runs it with `galaius
upgrade check`.

Refused, and said so in `events.jsonl`: a document no shipped key signed, a file whose sha256 is
not the signed one, a release older than the newest this computer ran (never a silent
downgrade), an expired one, a build that already failed to start here."""

import os
import re
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import ClassVar

import httpx
from pydantic import BaseModel, ConfigDict, ValidationError

from galaius.config.settings import Config
from galaius.account.address import ServerAddress
from galaius.config.user import UserConfig
from galaius.host.file_lock import exclusive
from galaius.machine.connection.runner import MachineRunner
from galaius.host.private_files import PRIVATE_FILES
from galaius.upgrade.release import BuildIdentity, Release, ReleaseFile, ReleaseOrder, ReleaseRefused
from galaius.upgrade.source import ReleaseKeys, ReleaseSource
from galaius.upgrade.store import Runtime, RuntimeStore


class UpgradeCheck(BaseModel):
    """`config` carries the local-only settings (`auto_upgrade`, `upgrade_pin`,
    `upgrade_check_seconds`, `upgrade_github`)."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)
    store: RuntimeStore
    keys: ReleaseKeys
    config: Config
    #: A pin names one build by its commit: 7 to 40 lowercase hex characters.
    pin_pattern: ClassVar[re.Pattern[str]] = re.compile(r"[0-9a-f]{7,40}")

    @classmethod
    def configured(cls) -> "UpgradeCheck":
        UserConfig.apply(portable=False)
        store = RuntimeStore.default()
        try:
            store.retire(ReleaseKeys.retired_by_package())
            keys = ReleaseKeys.shipped(store.retired())
        except (OSError, ValueError):   # `run` says why, and installs nothing
            keys = ReleaseKeys(keys=())
        return cls(store=store, keys=keys, config=Config())

    @staticmethod
    def server() -> str | None:
        """The Galaius server this computer signed in to: the one `galaius login` remembers,
        else the one its machine connection is enrolled with (a computer set up before logins
        were remembered)."""
        remembered = ServerAddress.remembered()
        if remembered is not None:
            return remembered.server
        try:
            return MachineRunner.read(MachineRunner.default_config_path()).server_url
        except (OSError, ValueError, KeyError):
            return None

    def source(self) -> ReleaseSource | None:
        """ONE source per install: the signed-in server; GitHub only when no server is set up and
        the person turned it on (never because the server failed to answer)."""
        server = self.server()
        if server is not None:
            return ReleaseSource.server(server)
        return ReleaseSource.github() if self.config.upgrade_github else None

    @contextmanager
    def exclusive(self) -> Iterator[None]:
        """One check at a time on this computer (the next one then finds the work done)."""
        PRIVATE_FILES.directory(self.store.root)
        with exclusive(os.open(self.store.root / "check.lock", os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)):
            yield

    def floor(self) -> ReleaseOrder | None:
        """Nothing older than this is installed unasked: the newest build this computer ever ran
        (a bootstrap install's own build counts before the store has one)."""
        floor = self.store.pointer().floor
        own = BuildIdentity.installed() if self.store.active().path == Runtime.own().path else None
        known = [order for order in (floor, own) if order is not None]
        return max(known, key=lambda order: order.key) if known else None

    def running(self, release: Release) -> bool:
        """The active runtime IS this release: installed from it, or the bootstrap install built from
        its commit (a server installer's wheels carry their build; a GitHub one names its commit)."""
        active = self.store.active()
        if (receipt := active.receipt()) is not None:
            return receipt.identity == release.identity
        return active.path == Runtime.own().path and BuildIdentity.installed_commit() == release.commit

    def run(self) -> str:
        """What happened, in a sentence (recorded when it changed something or refused)."""
        self.store.schedule(self.config.upgrade_check_seconds)
        if not self.config.auto_upgrade:
            return "automatic upgrades are off (galaius upgrade on)"
        pin = self.config.upgrade_pin.strip()
        if pin and not self.pin_pattern.fullmatch(pin):
            self.refused(f"upgrade_pin {pin!r} is not a commit (7 to 40 hex characters): ignored; galaius upgrade pin <commit> sets one")
            pin = ""
        try:
            source = self.source()
        except ValueError as error:
            return self.refused(f"the remembered Galaius server is not a release source: {error}")
        if source is None:
            return "no Galaius server set up (galaius login), so no release to check"
        try:
            retired = self.store.retired()
        except (OSError, ValueError) as error:
            return self.refused(f"the retired release keys do not read: {error}")
        with self.exclusive(), source.client() as http:
            try:
                release = source.latest(http, self.keys.without(retired))
            except ReleaseRefused as error:
                return self.refused(f"{source.base}: {error}")
            except ValidationError as error:
                return self.refused(f"{source.base}: a signed document that is not a release ({error.error_count()} problems)")
            except httpx.HTTPStatusError as error:
                # 404 is the server answering that it has published no release, which reads very
                # differently from one that is failing: say which it is, or this looks like a bug.
                nothing = " (it has published none yet)" if error.response.status_code == 404 else ""
                return f"{source.base} offers no release{nothing} (HTTP {error.response.status_code}); trying again in {self.config.upgrade_check_seconds} s"
            except httpx.HTTPError as error:
                return f"{source.base} did not answer ({type(error).__name__}); trying again in {self.config.upgrade_check_seconds} s"
            if self.running(release):
                return f"up to date ({release.label()})"
            pinned = bool(pin) and release.commit.startswith(pin)
            if pin and not pinned:
                return f"holding the pinned build {pin}; {source.kind} offers {release.label()}"
            if release.expired():
                return self.refused(f"{release.label()} expired on {release.expires_at:%Y-%m-%d}: the server has not published since")
            if not pinned and (floor := self.floor()) is not None and release < floor:
                return self.refused(f"{source.kind} offers {release.label()}, older than {floor.label()} which this computer already ran")
            if self.store.failed(release.identity):
                return f"{release.label()} failed to start here before; waiting for a newer release"
            try:
                runtime = self.store.installed(release.identity) or self.install(source, http, release)
            except ReleaseRefused as error:
                return self.refused(f"{release.label()}: {error}")
            except (RuntimeError, OSError, httpx.HTTPError) as error:
                return self.refused(f"{release.label()} did not install: {error}")
            self.store.activate(runtime, explicit=pinned)
            self.store.prune()
        return f"{release.label()} installed and active; running processes move to it at their next quiet moment"

    def install(self, source: ReleaseSource, http: httpx.Client, release: Release) -> Runtime:
        PRIVATE_FILES.directory(self.store.root)
        with tempfile.TemporaryDirectory(prefix=".download-", dir=self.store.root) as folder:
            staging = Path(folder)
            wheels = {wheel.name: source.download(http, wheel, staging) for wheel in release.wheels}
            lock = source.download(http, release.lock, staging)
            native = tuple(path for file in release.native if file.fits() and (path := self.optional(source, http, file, staging)) is not None)
            return self.store.install(wheels, lock, BuildIdentity.of(release), source.kind, native=native)

    def optional(self, source: ReleaseSource, http: httpx.Client, file: ReleaseFile, into: Path) -> Path | None:
        """A native wheel's file, None (said) when it cannot be fetched: the install goes on without it. One whose bytes
        are not the signed ones still refuses the release."""
        try:
            return source.download(http, file, into)
        except httpx.HTTPError as error:
            self.store.record("refused", f"{file.file} could not be fetched, so this computer keeps the Python waiter: {error}"[:1000])
            return None

    def refused(self, text: str) -> str:
        """Recorded once per distinct reason (a check every few minutes never floods the log)."""
        last = self.store.events(1)
        if not last or last[0].text != text:
            self.store.record("refused", text)
        return text
