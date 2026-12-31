"""The PC runner's watch over its logins' usage: the usage lines each running run pinned to a subscription
appends are read as they come (caps applied, `registry.subscription_heard`); every login here, each
program's default one (the owner's own editor sessions') and each subscription's, is asked its usage
by its own CLI (`ask`, `AgentProvider.current_usage`) while something can have moved it (`LoginCheck.due`); what moved goes to
the server (`SubscriptionUsageReport`).

Its own reader, not the registry's event fold: `registry.append_event` folds a CONVERSATION's events
only, and the incremental stream mirror runs in the MCP server's loop, not in the runner; and Codex
writes its usage only into its session record inside the subscription folder, never on the stream."""

import asyncio
import json
import threading
import time
from collections.abc import Callable, Collection, Iterable
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Literal
from uuid import UUID

from galaius_core import AgentProvider, LoginIdentity, LoginUsage, ShutEntry, SubscriptionUsageReport, UsageWindow
from pydantic import BaseModel, Field, PrivateAttr

from galaius.agents import registry as reg
from galaius.agents.limits import held, quota
from galaius.agents.limits.switch_policy import SwitchPolicy
from galaius.agents.transport.events import stream_lines
from galaius.agents.providers import PROVIDERS, AgentProvider as Program, held_environment
from galaius.agents.limits.subscriptions import Subscription, SubscriptionRefused
from galaius.host.file_stamp import FileStamp

#: Which logins one pass asks (`SubscriptionWatch.ask`): `all` of them (a sign-in here just ended), `due` those something can have
#: moved (the timed pass), `shown` every one not asked within `ASK_SECONDS` (the person looks at their usage now).
Pass = Literal["all", "due", "shown"]
#: How often a login in use is asked its usage: 1-2 s, about 1 s of CPU, no model turn each.
ASK_SECONDS = 120.0
#: How often one nobody uses on this computer is asked all the same: another computer or the vendor's own app can use its account.
#: Under the half hour past which a page says when a reading was taken.
UNUSED_ASK_SECONDS = 1200.0
#: A login within this many points of a share it is passed over at (`SwitchPolicy.share`) is asked as one in use.
NEAR_POINTS = 15


class LoginCheck(BaseModel):
    """The last time a login's CLI was asked, and what tells that asking it again could say something else."""

    #: 0: it could not answer, so the next pass asks it once more.
    at: float
    #: The stamps of the files its sign-in is kept in (never read), once it answered (a CLI renews its token as it answers):
    #: moved since, it may be another account.
    files: tuple[FileStamp | None, ...]
    #: Which login it is; None: it could not say.
    identity: LoginIdentity | None
    #: It is signed in and its CLI names no window for it (a held token, an API key): its runs' own lines say its usage (`heard`).
    silent: bool

    @staticmethod
    def stamps(home: Path) -> tuple[FileStamp | None, ...]:
        return tuple(FileStamp.at(home / name) for name in (*Subscription.CREDENTIALS, held.HELD))

    def same_sign_in(self, files: tuple[FileStamp | None, ...]) -> bool:
        """Its sign-in is known to be the one asked then; a login kept in no file here (a system keychain) never is."""
        return any(files) and files == self.files

    def due(self, which: Pass, now: float, files: tuple[FileStamp | None, ...], usage: Collection[UsageWindow], worked: float, stopped: bool,
            transcripts: Callable[[], Iterable[Path]]) -> bool:
        """`usage`: its readings; `worked`: when a run was last seen working on it; `stopped`: its vendor said its limit is
        reached; `transcripts`: its CLI's sessions, listed last, for one written since: his editor's, a terminal's."""
        if which == "all" or files != self.files or not 0 <= (since := now - self.at) < UNUSED_ASK_SECONDS:   # a clock set back asks again
            return True
        if since < ASK_SECONDS:
            return False
        if which == "shown":
            return True
        return not self.silent and (worked > self.at or self._near(usage, now, stopped) or self._written(transcripts()))

    def _near(self, usage: Collection[UsageWindow], now: float, stopped: bool) -> bool:
        """A window close to the share its login is passed over at, or one that reopened since. One used up has nothing to say
        before that; a login `stopped` with none read used up is asked, only a reading ending that stop (`quota.usage_heard`)."""
        if stopped and all(window.used_percent < 100 for window in usage):
            return True
        rule = SwitchPolicy.current(online=False)
        return any(window.resets_at is not None and self.at < window.resets_at.timestamp() <= now
                   or window.used_percent < 100 and (share := rule.share(window.window)) is not None and window.used_percent >= share - NEAR_POINTS
                   for window in usage)

    def _written(self, transcripts: Iterable[Path]) -> bool:
        return any((stamp := FileStamp.at(path)) is not None and stamp.mtime_ns / 1e9 > self.at for path in transcripts)


class LoginReading(BaseModel):
    """A program's default login here: its last usage reading and the login its CLI last named, and what was last
    reported of them (None: nothing since this runner started, so the server's, maybe older, is replaced by the first)."""

    usage: tuple[UsageWindow, ...] = ()
    #: The model-family pools its runs streamed (`quota.POOLS`), reported beside `usage` as windows of their own.
    pools: tuple[quota.ModelPool, ...] = ()
    identity: LoginIdentity = LoginIdentity()
    reported: tuple[UsageWindow, ...] | None = None
    reported_identity: LoginIdentity = LoginIdentity()
    reported_at: datetime | None = None

    def due(self, now: datetime) -> bool:
        """The server should hear it now: never yet, its usage moved (`SubscriptionUsageReport.due`), or its CLI names
        another login than the one last reported."""
        return (self.reported is None or SubscriptionUsageReport.due(self.windows(), self.reported, self.reported_at, now)
                or bool(self.identity.login) and self.identity != self.reported_identity)

    def windows(self) -> tuple[UsageWindow, ...]:
        """Its readings of windows not reopened since (a reading past its `resets_at` is the old window's), the family pools beside them."""
        now = datetime.now(UTC)
        return tuple(window for window in (*self.usage, *(pool.window for pool in self.pools)) if window.resets_at is None or window.resets_at > now)

    def report(self, provider: AgentProvider) -> LoginUsage:
        return LoginUsage(provider=provider, windows=self.windows(), **self.identity.model_dump())


class SubscriptionWatch(BaseModel):
    """Byte offsets into each file it reads (a run's raw stream, a Codex session record): a line is read once; each
    program's default login's reading (`ask`)."""

    #: Told, from the thread of `heard`, that a run started on a login whose last check is older than one in use gets: the start
    #: that chose it read an old figure.
    chosen_listeners: list[Callable[[], None]] = Field(default_factory=list, exclude=True)
    _offsets: dict[Path, int] = PrivateAttr(default_factory=dict)
    _records: dict[str, Path] = PrivateAttr(default_factory=dict)
    _logins: dict[AgentProvider, LoginReading] = PrivateAttr(default_factory=dict)
    #: Each login's last check, by its program and subscription (None: the default login).
    _checks: dict[tuple[str, UUID | None], LoginCheck] = PrivateAttr(default_factory=dict)
    #: When a run was last seen working on each login, and those the last look saw at work (`heard`).
    _worked: dict[tuple[str, UUID | None], float] = PrivateAttr(default_factory=dict)
    _working: frozenset[tuple[str, UUID | None]] = PrivateAttr(default=frozenset())
    #: `ask` writes `_logins` on the runner's loop; `report`, `sent` and the program states read it from threads.
    _lock: threading.Lock = PrivateAttr(default_factory=threading.Lock)
    #: The shut entries the server last heard from this runner (`SubscriptionUsageReport.shut`); None: none yet on this connection.
    _shut_reported: tuple[ShutEntry, ...] | None = PrivateAttr(default=None)

    async def ask(self, environment: dict[str, str], which: Pass = "all") -> None:
        """Each program's default login (`environment`: the system variables), then each subscription in its own folder, those
        of `which`: its usage and which login it is now as its CLI says, one CLI at a time (`_asked`). Not installed: no
        reading; a CLI that could not answer leaves the last one. A subscription's go to its folder (`Subscription.observe`,
        as a run's would, `Subscription.identify`)."""
        environment = held_environment(environment)
        for name, provider in PROVIDERS.items():
            asked = time.time()
            answer = await self._asked(provider, None, environment, which, self.login_usage(name)) if provider.available() else ((), LoginIdentity())
            if answer is None:
                continue
            usage, identity = answer
            if usage is not None:
                await asyncio.to_thread(quota.usage_heard, name, usage, asked=asked)
            with self._lock:
                reading = self._logins.get(name, LoginReading())
                self._logins[name] = reading.model_copy(update={"usage": reading.usage if self.keeps(usage, identity) else usage,
                                                                "identity": reading.identity if identity is None else identity})
        for subscription in await asyncio.to_thread(Subscription.all):
            overlaid = held_environment({**environment, **subscription.overlay()})
            asked = time.time()
            # Its readings as they were kept, a reopened window's too: that it reopened since the last check is a reason to ask.
            if (answer := await self._asked(subscription.program, subscription.id, overlaid, which, subscription.state().usage)) is None:
                continue
            usage, identity = answer
            if usage is not None and not self.keeps(usage, identity):
                await asyncio.to_thread(subscription.observe, usage, whole=True)
                await asyncio.to_thread(quota.usage_heard, subscription.program.name, usage, asked=asked, subscription=subscription.id)
            if identity is not None:
                await asyncio.to_thread(subscription.identify, identity)
        # A login its program says nothing of is read from the server (what his PCs reported): never left unread for want of asking.
        logins = [(name, None) for name, provider in PROVIDERS.items() if provider.auth_home_env] \
            + [(subscription.provider, subscription.id) for subscription in await asyncio.to_thread(Subscription.all)]
        from galaius.agents.limits import usage_asks   # circular: usage_asks walks the registry, which imports this module

        await usage_asks.read_unread(logins, environment, SwitchPolicy.current(online=False), vendor=False)

    async def _asked(self, provider: Program, subscription: UUID | None, environment: dict[str, str], which: Pass,
                     usage: tuple[UsageWindow, ...]) -> tuple[tuple[UsageWindow, ...] | None, LoginIdentity | None] | None:
        """What one login's CLI says now, its usage and which login it is; None: not due (`LoginCheck.due`; `usage`: its
        readings). Who it is takes starts of its own, so it is asked again only once its sign-in moved. A CLI that could not
        answer is asked once more at the next pass, then as any other."""
        login, home, now = (provider.name, subscription), provider.auth_home(environment), time.time()
        files, last = await asyncio.to_thread(LoginCheck.stamps, home), self._checks.get(login)
        if last is not None and not await asyncio.to_thread(last.due, which, now, files, usage, self._worked.get(login, 0.0), self._stopped(login),
                                                            partial(provider.transcripts, home)):
            return None
        read = await provider.current_usage(environment)
        known = last is not None and last.same_sign_in(files) and last.identity is not None and (read != () or last.silent)
        identity = last.identity if known else await self.identity(provider, environment)
        again = (read is None or identity is None) and (last is None or last.at > 0)
        self._checks[login] = LoginCheck(at=0.0 if again else now, files=await asyncio.to_thread(LoginCheck.stamps, home), identity=identity,
                                         silent=read == () and identity is not None and bool(identity.login))
        return read, identity

    @staticmethod
    def _stopped(login: tuple[str, UUID | None]) -> bool:
        """Its vendor said its usage limit is reached, for every model."""
        return any((entry.provider, entry.login) == (login[0], str(login[1] or "")) and entry.reason == "limit" and entry.model is None and entry.family is None
                   for entry in quota.shut_entries())

    def _seen_working(self, logins: frozenset[tuple[str, UUID | None]]) -> None:
        now = time.time()
        started, self._working = logins - self._working, logins
        self._worked.update(dict.fromkeys(logins, now))
        if any((last := self._checks.get(login)) is not None and now - last.at >= ASK_SECONDS for login in started):
            for listener in tuple(self.chosen_listeners):
                listener()

    @staticmethod
    def keeps(usage: tuple[UsageWindow, ...] | None, identity: LoginIdentity | None) -> bool:
        """Its CLI's answer leaves the last reading: it could not be asked (None), or it names no window for a login that IS
        signed in (a held token, an API key: `rate_limits_available` false). That login's readings are the vendor's own
        lines its runs stream (`heard`); an empty answer wiping them every `usage_ask_seconds` left every held login at
        « no reading » (2026-11-20). Only a signed-out login (no login named) is read as none."""
        return usage is None or (not usage and identity is not None and bool(identity.login))

    @staticmethod
    async def identity(provider: Program, environment: dict[str, str]) -> LoginIdentity | None:
        """Which login `environment` names for `provider` now, as its status command says (`login_status`; never its
        expiry check: an expired login is the same account); none when signed out; None: it could not answer."""
        status = await provider.login_status(environment, expiry=False)
        return None if status.signed_in is None else LoginIdentity(account=status.account, login=status.login)

    def login_usage(self, provider: AgentProvider) -> tuple[UsageWindow, ...]:
        """`provider`'s default login's last reading here (`ask`)."""
        with self._lock:
            reading = self._logins.get(provider)
        return () if reading is None else reading.usage

    def heard(self) -> None:
        """Every running run's usage lines appended since the last call: a run pinned to a subscription feeds that subscription's
        windows and pools, one on this PC's own login that login's (`login_heard`); a pool at his stop holds its family there."""
        live = reg.running_runs()   # one sweep of the run records (~0.1 s of CPU for 5,600) for both kinds
        self._seen_working(frozenset((run.provider, run.subscription_id) for run in live))
        running = [run for run in live if run.subscription_id is not None]
        for run in running:
            provider = PROVIDERS[run.provider]
            files = (reg.raw_events_path(run.run_id), *filter(None, (self._session_record(run),)))
            lines = [line for path in files for line in self._usage_lines(path, run.usage_from.get(str(path), 0))]
            reg.subscription_heard(run, [event for line in lines if (event := provider.parse(line)) is not None])
            if (pools := self._pools_in(provider, lines)):
                try:
                    Subscription.of(run.subscription_id).observe_pools(pools)
                except SubscriptionRefused:
                    pass  # signed out while it ran: nothing to keep
        own = [run for run in live if run.subscription_id is None and run.provider in PROVIDERS]
        for run in own:  # a run on this PC's own login: the same lines say that login's windows, with no subscription to keep them in
            provider = PROVIDERS[run.provider]
            path = reg.raw_events_path(run.run_id)
            lines = self._usage_lines(path, 0)
            events = [event for line in lines if (event := provider.parse(line)) is not None]
            if windows := tuple(window for event in events for window in event.windows):
                self.login_heard(run.provider, windows)
            if pools := self._pools_in(provider, lines):
                Subscription.stop_pools(pools, provider=run.provider, subscription=None)
                self.login_pools(run.provider, pools)
        watched = {reg.raw_events_path(run.run_id) for run in (*running, *own)} | {self._records[run.run_id] for run in running if run.run_id in self._records}
        self._offsets = {path: offset for path, offset in self._offsets.items() if path in watched}
        self._records = {run.run_id: self._records[run.run_id] for run in running if run.run_id in self._records}

    def login_heard(self, provider: AgentProvider, windows: tuple[UsageWindow, ...]) -> None:
        """`windows` a run on `provider`'s own login streamed (oldest first) replace that login's readings of the same windows."""
        with self._lock:
            reading = self._logins.get(provider, LoginReading())
            latest = {window.window: window for window in (*reading.usage, *windows)}
            self._logins[provider] = reading.model_copy(update={"usage": tuple(latest.values())})

    def login_pools(self, provider: AgentProvider, pools: tuple[quota.ModelPool, ...]) -> None:
        """`pools` a run on `provider`'s own login streamed (oldest first) replace that login's readings of the same families."""
        with self._lock:
            reading = self._logins.get(provider, LoginReading())
            latest = {pool.pool: pool for pool in (*reading.pools, *pools)}
            self._logins[provider] = reading.model_copy(update={"pools": tuple(latest.values())})

    @staticmethod
    def _pools_in(provider: Program, lines: list[str]) -> tuple[quota.ModelPool, ...]:
        """The model-family pools (`quota.POOLS`) `lines` say, oldest first: those lines that mention one only."""
        found = []
        for line in lines:
            if "unifiedWindows" not in line:
                continue
            try:
                parsed = json.loads(line)
            except ValueError:
                continue
            found.extend(provider.pools(parsed) if isinstance(parsed, dict) else ())
        return tuple(found)

    def report(self, now: datetime) -> SubscriptionUsageReport | None:
        """What the server should hear now (`Subscription.report_due`); None: nothing. Marked reported
        only once sent (`sent`)."""
        due = tuple(usage for subscription in Subscription.all() if (usage := subscription.report_due(now)) is not None)
        with self._lock:
            logins = tuple(reading.report(name) for name, reading in self._logins.items() if reading.due(now))
        shut = tuple(quota.shut_entries(now.timestamp()))
        moved = shut != self._shut_reported
        return SubscriptionUsageReport(usage=due, logins=logins, shut=shut) if due or logins or moved else None

    def connected(self) -> None:
        """A new connection to the server (it may have restarted): the next report carries the whole shut list again, empty included."""
        self._shut_reported = None

    def sent(self, report: SubscriptionUsageReport, now: datetime) -> None:
        self._shut_reported = report.shut
        for usage in report.usage:
            Subscription.of(usage.subscription_id).reported(usage, now)
        with self._lock:
            for login in report.logins:
                self._logins[login.provider] = self._logins[login.provider].model_copy(update={
                    "reported": login.windows, "reported_identity": LoginIdentity(account=login.account, login=login.login), "reported_at": now})

    def _session_record(self, run: reg.AgentRun) -> Path | None:
        """The record in its subscription's folder where run `run`'s CLI writes its usage windows (`usage_record`); None
        for a CLI that writes none there, or before it wrote it."""
        if (provider := PROVIDERS.get(run.provider)) is None or provider.usage_records is None or not run.provider_session_id:
            return None
        if run.run_id not in self._records:
            folder = run.fence.sessions(run.provider)[0] if run.fence is not None else Subscription.of(run.subscription_id).folder / "sessions"
            found = provider.usage_record(folder, run.provider_session_id)
            if found is None:
                return None
            self._records[run.run_id] = found
        return self._records[run.run_id]

    def _usage_lines(self, path: Path, start: int) -> list[str]:
        """Those `path` gained (`_appended`) that can say a usage: every CLI's name for one opens with `rate_limit`, and the rest of a
        stream, a line per word the model writes, is never parsed here."""
        return [line for line in self._appended(path, start) if "rate_limit" in line]

    def _appended(self, path: Path, start: int) -> list[str]:
        """The complete lines `path` gained since the last read (first read: from byte `start`, where the run's current
        subscription's readings begin, `AgentRun.usage_from`)."""
        offset = self._offsets.get(path, start)
        try:
            with path.open("rb") as stream:
                stream.seek(offset)
                data = stream.read()
        except OSError:
            return []
        cut = data.rfind(b"\n") + 1
        self._offsets[path] = offset + cut
        return stream_lines(data[:cut].decode(errors="replace"))
