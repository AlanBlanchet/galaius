"""The agent programs (Claude Code, Codex) this computer's owner installs from the web
(`AgentProgramInstallRequest`): its vendor's own install script, fetched from the address the
provider declares (`AgentProvider.installers`, never one the server sends), run for this user with
a system-only environment, then the program's own sign-in, waited for until its status command
says it is signed in. A subscription's sign-in (`subscription_id`) runs the same way inside that
subscription's own folder (`Subscription`), never touching the default login: one job per program
and login at a time; what each stands at is `AgentProviderState`.

A held sign-in (`AgentProgramInstallRequest.held`) runs the program's held command instead (`AgentProgram.held`), under a
terminal when it draws only on one (refused where this system has none, `AgentPrograms.TERMINALS`), else on pipes, with the same address or device code; the credential it leaves (the
token it prints, or its login file in the folder) is kept in the folder (`Subscription.hold`), taken sealed for the
platform (`held_take`) and put on his other PCs (`held_put`), never logged nor answered otherwise."""

import asyncio
import base64
import codecs
import logging
import os
import re
import select
import struct
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import ClassVar
from urllib.parse import urljoin, urlsplit
from uuid import UUID, uuid4

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from galaius_core.identity.sealing import seal_to
from galaius_core import (
    Refused,
    DEVICE_CODE,
    SIGN_IN_CODE,
    AgentProgramFailure,
    AgentProgramStep,
    AgentProvider,
    AgentProviderState,
    AgentSignIn,
    AgentSignOutRequest,
    PasteSignIn,
    SealedHeld,
    UsageWindow,
)
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, ValidationError

from galaius.agents.providers import PROVIDERS, LoginStatus, ProgramInstaller, held_environment
from galaius.agents.providers import AgentProvider as Program
from galaius.agents.limits import held as held_login
from galaius.agents.limits.subscriptions import Subscription, SubscriptionRefused
from galaius.host.file_stamp import FileStamp
from galaius.host.processes import end_process_tree, process_group_options
from galaius.machine.sign_in_browser import SignInHandoff

if sys.platform != "win32":
    import fcntl
    import termios

logger = logging.getLogger(__name__)


class ProgramFailed(Refused[AgentProgramFailure]):
    """An install or sign-in stopped: its reason what the server words for the owner."""


class SignInScreen(BaseModel):
    """What a sign-in printed after its code, read by its output reader and never shown: a held sign-in's token, or that
    its vendor refused the code."""

    token: str | None = Field(default=None, repr=False)
    refused: bool = False


class SignInProcess(BaseModel):
    """One sign-in program running: its lines (`lines`) and how the pasted code reaches it (`write`), through pipes, or
    a terminal of its own (`terminal`: a command that draws its screen only on one)."""

    model_config = ConfigDict(arbitrary_types_allowed=True)
    process: subprocess.Popen
    #: The terminal's own side (a pseudo-terminal); None: pipes.
    terminal: int | None = None
    #: Columns of that terminal: wide enough that an address or a token is never wrapped.
    COLUMNS: ClassVar[int] = 1000
    #: Line breaks and carriage returns a terminal screen is redrawn with.
    BREAKS: ClassVar[re.Pattern[str]] = re.compile(r"[\r\n]+")
    #: How often a terminal's reader looks whether its program ended, and how long `close` waits for that reader.
    TICK: ClassVar[float] = 0.2
    CLOSE_SECONDS: ClassVar[float] = 5
    #: Its reader holds its terminal (`lines`), and let go of it; `close` asked.
    _reading: bool = PrivateAttr(default=False)
    _read: threading.Event = PrivateAttr(default_factory=threading.Event)
    _closing: threading.Event = PrivateAttr(default_factory=threading.Event)
    _lock: threading.Lock = PrivateAttr(default_factory=threading.Lock)

    @classmethod
    def started(cls, argv: list[str], environment: dict[str, str], *, terminal: bool) -> "SignInProcess":
        if not terminal:
            return cls(process=subprocess.Popen(argv, env=environment, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                                text=True, errors="replace", **process_group_options()))
        main, side = os.openpty()
        try:
            fcntl.ioctl(side, termios.TIOCSWINSZ, struct.pack("HHHH", 50, cls.COLUMNS, 0, 0))
            process = subprocess.Popen(argv, env={**environment, "TERM": "xterm-256color"}, stdin=side, stdout=side, stderr=side, **process_group_options())
        except BaseException:
            os.close(main)
            raise
        finally:
            os.close(side)
        return cls(process=process, terminal=main)

    def lines(self) -> Iterator[str]:
        """What it prints, line by line, until it ends. Its terminal is read only here and closed here once read to its
        end (`close` waits for that): closed under a read, its number could be another file's by the next one."""
        if self.terminal is None:
            assert self.process.stdout is not None
            yield from self.process.stdout
            return
        with self._lock:
            if (terminal := self.terminal) is None:  # closed before its first read
                return
            self._reading = True
        decoder, pending = codecs.getincrementaldecoder("utf-8")("replace"), ""
        try:
            while True:
                # A program that ended leaves nothing more to read even when a helper it left keeps the terminal open.
                ready = select.select([terminal], [], [], self.TICK)[0]
                if not ready and self.process.poll() is None and not self._closing.is_set():
                    continue
                try:
                    chunk = os.read(terminal, 65536) if ready else b""
                except OSError:  # EIO: the program ended, its terminal closed
                    chunk = b""
                pending += decoder.decode(chunk, final=not chunk)
                *complete, pending = self.BREAKS.split(pending)
                yield from complete
                if not chunk:
                    if pending:
                        yield pending
                    return
        finally:
            os.close(terminal)
            self._read.set()

    def write(self, code: str) -> None:
        """The code, once, as typed: a line on its pipe, then its input closed; Enter on its terminal."""
        if self.terminal is not None:
            os.write(self.terminal, (code + "\r").encode())
            return
        assert self.process.stdin is not None
        self.process.stdin.write(code + "\n")
        self.process.stdin.close()

    def close(self) -> None:
        """Its terminal closed once its reader (`lines`) let go of it; never read, closed here. A reader still holding it
        past `CLOSE_SECONDS` keeps it: one descriptor kept beats one read from another file."""
        with self._lock:
            if self.terminal is None:
                return
            self._closing.set()
            if not self._reading:
                os.close(self.terminal)
            self.terminal, reading = None, self._reading
        if reading and not self._read.wait(self.CLOSE_SECONDS):
            logger.warning("a sign-in's terminal reader did not end within %g s; its terminal stays open", self.CLOSE_SECONDS)


class AgentPrograms(BaseModel):
    """What each agent program here stands at, and the one job (install, then sign-in) per program
    the web started. `environment` is what every program it runs gets: system variables only, never
    the machine's token or a project's secrets (threat M3)."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    environment: dict[str, str]
    #: Where installer output goes (never a sign-in's: it carries one-time codes, threat M4).
    log_path: Path
    #: Whether this provider may run agents here (the owner's switch, `AgentProviderState.active`).
    active: Callable[[str], bool] = Field(default=lambda _name: True)
    #: Each program's default login's last usage reading here (the runner's `SubscriptionWatch.login_usage`).
    usage: Callable[[str], tuple[UsageWindow, ...]] = Field(default=lambda _name: ())
    #: Each told (from the sign-in's thread) when a sign-in here ends signed in: its login's usage is asked at once, never at
    #: the next timed pass (owner 2026-11-07 « when you use Claude Code and you do slash usage … it shows you the usage »).
    signed_in_listeners: list[Callable[[], None]] = Field(default_factory=list)
    #: How downloads reach the network (a test's own transport; None: the system's).
    transport: httpx.BaseTransport | None = None
    #: This system gives a program a terminal of its own (a pseudo-terminal): a held sign-in that draws on one
    #: (`HeldLoginForm.terminal`) is refused where there is none; any other runs on pipes, on every system.
    TERMINALS: ClassVar[bool] = os.name == "posix"
    install_seconds: ClassVar[float] = 600
    sign_in_seconds: ClassVar[float] = 15 * 60
    #: How long a program may check the code it was handed before its sign-in ends (it never answers on some codes).
    code_seconds: ClassVar[float] = 90
    poll_seconds: ClassVar[float] = 3
    #: How long a sign-in may stay without an address or code before its terminal command is offered.
    terminal_seconds: ClassVar[float] = 20
    script_bytes: ClassVar[int] = 2 * 1024 * 1024
    redirects: ClassVar[int] = 5
    CODE: ClassVar[re.Pattern[str]] = re.compile(DEVICE_CODE)
    PASTED: ClassVar[re.Pattern[str]] = re.compile(SIGN_IN_CODE)
    #: How a code comes sealed to a sign-in's key (`PasteSignIn.seal_key`): what WebCrypto's RSA-OAEP with SHA-256 makes.
    SEAL: ClassVar[padding.OAEP] = padding.OAEP(mgf=padding.MGF1(algorithm=hashes.SHA256()), algorithm=hashes.SHA256(), label=None)
    #: What a terminal draws but a line never says: an OSC sequence (an OSC-8 link's target), any other escape.
    ANSI: ClassVar[re.Pattern[str]] = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-?]*[ -/]*[@-~]|\x1b[@-Z\\-_78=>]")
    #: A cursor moved forward (`ESC[<n>G`, `ESC[<n>C`): a terminal screen's space between words.
    MOVED: ClassVar[re.Pattern[str]] = re.compile(r"\x1b\[\d*[GC]")
    #: How many logins' CLIs `states` asks at once (each a status check, a version and maybe an account ask).
    STATE_CHECKS: ClassVar[int] = 8
    #: The steps a job is under way in: asked again, it is not started twice (threat M6).
    RUNNING: ClassVar[frozenset[str]] = frozenset({"installing", "signing_in"})

    #: Each job by its program and login (a subscription's id; None: the default login).
    _jobs: dict[tuple[str, UUID | None], AgentProviderState] = PrivateAttr(default_factory=dict)
    #: Each sign-in under way, by the same key: the program a pasted code is handed to (`paste`), and its attempt's id and
    #: own private key the code comes sealed to (`PasteSignIn.seal_key`), never written anywhere.
    _logins: dict[tuple[str, UUID | None], tuple[SignInProcess, UUID, rsa.RSAPrivateKey]] = PrivateAttr(default_factory=dict)
    #: Each login's last status check that completed, when (monotonic) and the stamps its credential files had before it
    #: ran (`_credentials`), by program and environment (`_status`).
    _answered: dict[tuple[str, frozenset[tuple[str, str]]], tuple[float, LoginStatus, tuple[FileStamp | None, ...]]] = PrivateAttr(default_factory=dict)
    _lock: threading.Lock = PrivateAttr(default_factory=threading.Lock)
    #: Each executable's `--version` answer, with the stamp its file had then (`version`).
    _versions: dict[str, tuple[FileStamp, str]] = PrivateAttr(default_factory=dict)

    @staticmethod
    def installable() -> tuple[Program, ...]:
        return tuple(provider for provider in PROVIDERS.values() if provider.installer() is not None)

    def states(self) -> tuple[AgentProviderState, ...]:
        """Each installable program's default login, then each subscription signed in here: its job's
        state while it runs, else what it is now (a failed job's failure stays shown until it is
        installed and signed in), a subscription's with its last usage reading."""
        with self._lock:
            jobs = dict(self._jobs)
        logins = [(provider, None) for provider in self.installable()] + [(subscription.program, subscription) for subscription in Subscription.all()]

        def state(login: tuple[Program, Subscription | None]) -> AgentProviderState:
            provider, subscription = login
            job = jobs.get(self._key(provider, subscription))
            return job if job is not None and job.step in self.RUNNING else self._now(provider, job, subscription)

        # Each login's CLI asked at once, never one after another: a row of logins takes seconds,
        # every first open of the conversation list waiting on it.
        with ThreadPoolExecutor(max_workers=max(1, min(len(logins), self.STATE_CHECKS)), thread_name_prefix="program-state") as pool:
            return tuple(pool.map(state, logins))

    def install(self, name: AgentProvider, subscription_id: UUID | None = None, *, held: bool = False) -> AgentProviderState:
        """Starts `name`'s job (inside `subscription_id`'s folder, made now when new; `held`: its held command,
        `AgentProgram.held`; refused when it has none, or draws on a terminal where this system has none, `TERMINALS`) unless one runs
        or it is ready (held: holding its credential); its state either way."""
        provider = PROVIDERS[name]
        subscription = Subscription.create(subscription_id, name) if subscription_id is not None else None
        key = self._key(provider, subscription)
        form = provider.held
        signs_in = subscription is not None and form is not None and form.command is not None and (self.TERMINALS or not form.terminal)
        refused = "unsupported_system" if provider.installer() is None else "held_unsupported" if held and not signs_in else None
        if refused is not None:
            return self._base(provider, subscription).model_copy(update={"step": "failed", "failure": refused, "changed_at": datetime.now(UTC)})
        with self._lock:
            if (job := self._jobs.get(key)) is not None and job.step in self.RUNNING:
                return job
        now = self._now(provider, None, subscription)
        if now.step == "ready" and (not held or (subscription is not None and subscription.held is not None)):
            return now
        with self._lock:
            if (job := self._jobs.get(key)) is not None and job.step in self.RUNNING:
                return job
            started = self._jobs[key] = now.model_copy(update={"step": "signing_in" if now.available else "installing", "expired": False, "changed_at": datetime.now(UTC)})
        threading.Thread(target=self._job, args=(provider, subscription, held), name=f"program-{name}", daemon=True).start()
        return started

    def signed_in(self, name: str, subscription_id: UUID | None) -> bool | None:
        """Whether `name`'s login (`subscription_id`'s; None: the default one) is signed in here now, as its
        state reads (`_status`); a subscription no longer here is not."""
        try:
            subscription = Subscription.of(subscription_id) if subscription_id is not None else None
        except SubscriptionRefused:
            return False
        return self._known(PROVIDERS[name], self._environment(subscription)).signed_in

    def signed_in_as(self, name: str, login: str, *, besides: tuple[UUID | None, ...] = ()) -> Iterator[UUID | None]:
        """Each login of `name` here signed in now as account `login` (`LoginStatus.login`: one account signed in in two
        folders is one login), but `besides`: this PC's own (None) first, then each subscription of `name`, each asked only
        once the one before did not answer as it. A held login's digest names its token too: it matches only itself."""
        program = PROVIDERS[name]
        for subscription in (None, *(found for found in Subscription.all() if found.provider == name)):
            here = subscription.id if subscription is not None else None
            if here in besides:
                continue
            status = self._known(program, self._environment(subscription))
            if status.signed_in and status.login == login:
                yield here

    def paste(self, name: AgentProvider, subscription_id: UUID | None, attempt: UUID, sealed: str) -> AgentProviderState:
        """The code its vendor's page showed the person (`AgentSignIn.paste`), `sealed` in his browser to sign-in `attempt`'s
        own key, opened here and written once to that program of `name` waiting here (`subscription_id`'s; None: the default
        login), its input then closed: nothing else reaches it. Never kept or logged. Its state after. Refused
        (PermissionError) when that sign-in no longer waits for a code (ended, another attempt since), one was already
        handed to it, or what came is not a code sealed to it."""
        key = name, subscription_id
        with self._lock:
            job, (login, waiting, private) = self._jobs.get(key), self._logins.get(key, (None, None, None))
            heard = None if job is None or job.step != "signing_in" or job.sign_in is None else job.sign_in.paste
            if heard is not None and heard.attempt == attempt and heard.pasted:  # a second press, its program done or not
                raise SubscriptionRefused("sign_in_over", f"a code was already handed to this {name} sign-in: start it again for another")
            if heard is None or heard.attempt != attempt or waiting != attempt or login is None or private is None or login.process.poll() is not None:
                raise SubscriptionRefused("sign_in_over", f"no {name} sign-in waits for this code here: start it again")
            try:
                code = private.decrypt(base64.b64decode(sealed, validate=True), self.SEAL).decode("utf-8").strip()
            except (ValueError, UnicodeError) as error:
                raise SubscriptionRefused("code_invalid", f"not a {name} sign-in code sealed to this sign-in") from error
            if not self.PASTED.fullmatch(code):  # one line, nothing a terminal would read as more input
                raise SubscriptionRefused("code_invalid", f"not a {name} sign-in code")
            if (whole := PROVIDERS[name].paste_code) is not None and not whole.fullmatch(code):
                raise SubscriptionRefused("code_invalid", f"not the whole code {name}'s page shows: it is still waiting for it")
            assert job is not None and job.sign_in is not None
            unsent = job
            self._jobs[key] = job = job.model_copy(update={"sign_in": job.sign_in.model_copy(update={"paste": heard.model_copy(update={"pasted": True})}), "changed_at": datetime.now(UTC)})
            try:
                login.write(code)
            except OSError as error:  # it ended between the check and the write: it ends « stopped », never « code refused »
                self._jobs[key] = unsent
                raise SubscriptionRefused("sign_in_over", f"the {name} sign-in ended before its code: start it again") from error
        return job

    def _login(self, key: tuple[str, UUID | None]) -> subprocess.Popen | None:
        """The sign-in program running for `key`, None before it started or once it ended (under `_lock`)."""
        login = self._logins.get(key)
        return None if login is None else login[0].process

    def held_take(self, name: AgentProvider, subscription_id: UUID, seal_key: str) -> SealedHeld | None:
        """`subscription_id`'s held login here sealed to `seal_key` (`seal_to`: SubjectPublicKeyInfo DER, base64, the key
        the platform made for this request alone); None: no held login here. Refused (PermissionError) when `seal_key` is
        no RSA key of 2048 bits or more, or the folder is another program's."""
        try:
            subscription = Subscription.of(subscription_id).runs(name)
        except SubscriptionRefused as refused:
            if refused.refusal.reason == "not_signed_in":
                return None
            raise
        if (credential := subscription.held) is None:
            return None
        try:
            key = serialization.load_der_public_key(base64.b64decode(seal_key, validate=True))
        except ValueError as error:
            raise PermissionError("not a key to seal a held login to") from error
        if not isinstance(key, rsa.RSAPublicKey) or key.key_size < 2048:
            raise PermissionError("a held login is sealed only to an RSA key of 2048 bits or more")
        return seal_to(seal_key, credential)

    def held_put(self, name: AgentProvider, subscription_id: UUID, credential: str) -> AgentProviderState:
        """`credential` kept as `subscription_id`'s held login here, its folder made when absent (another program's
        refused); the same one again writes nothing. That login's state after (its status asked with it). Refused
        (PermissionError) when it is not what its CLI reads (`held.fits`)."""
        provider = PROVIDERS[name]
        if (form := provider.held) is None:
            raise ProgramFailed("held_unsupported", f"{name} has no held login")
        if not held_login.fits(form, credential):
            raise PermissionError(f"not a {name} held login")
        subscription = Subscription.create(subscription_id, name)
        subscription.hold(credential)
        return self._now(provider, None, subscription)

    def sign_out(self, name: AgentProvider, subscription_id: UUID) -> AgentProviderState:
        """`subscription_id` signed out: a sign-in of it under way ended first, then its program's own sign-out inside its
        folder, then the folder removed with whatever credential it kept. The default login is never touched. Its state after."""
        subscription = Subscription.of(subscription_id)
        if subscription.provider != name:
            raise PermissionError(f"subscription {subscription_id} is a {subscription.provider} login, not {name}")
        key = self._key(subscription.program, subscription)

        def settling() -> bool:  # an install, or a sign-in not yet started, in its folder
            with self._lock:
                job = self._jobs.get(key)
                return job is not None and (job.step == "installing" or (job.step == "signing_in" and self._login(key) is None))

        if not _until(lambda: not settling(), AgentSignOutRequest.settle_seconds):
            raise SubscriptionRefused("sign_in_busy", f"{name} is still installing or starting its sign-in here after "
                                                      f"{AgentSignOutRequest.settle_seconds:.0f}s; sign out once it is ready")
        with self._lock:
            job = self._jobs.get(key)
            login = self._login(key) if job is not None and job.step == "signing_in" else None
        if login is not None:  # a sign-in under way in its folder: ended first, it is what he undoes
            end_process_tree(login.pid)
            if not _until(lambda: (job := self._jobs.get(key)) is None or job.step not in self.RUNNING, AgentSignOutRequest.stop_seconds):
                raise SubscriptionRefused("sign_in_busy", f"its {name} sign-in did not stop; sign out again")
        state, answered = self._base(subscription.program, subscription), (subscription.program.name, frozenset(self._environment(subscription).items()))
        self._logout(subscription)
        with self._lock:
            self._jobs.pop(self._key(subscription.program, subscription), None)
            self._answered.pop(answered, None)
        return state.model_copy(update={"step": "signed_out", "signed_in": False, "usage": (), "changed_at": datetime.now(UTC)})

    # ---- the job -------------------------------------------------------------------------

    def _job(self, provider: Program, subscription: Subscription | None, held: bool = False) -> None:
        key = self._key(provider, subscription)
        try:
            if not provider.available():
                self._install(provider, key)
            self._sign_in(provider, subscription, held)
        except ProgramFailed as failed:
            logger.warning("%s program: %s (%s)", provider.name, failed.refusal, failed)
            self._update(key, step="failed", failure=failed.refusal, detail=str(failed)[:400], sign_in=None)
        except Exception as error:  # one job's crash is its own failure, never the runner's, never a stuck step
            logger.exception("%s program job crashed", provider.name)
            self._update(key, step="failed", failure="install_failed", detail=f"{type(error).__name__}: {error}"[:400], sign_in=None)

    def _install(self, provider: Program, key: tuple[str, UUID | None]) -> None:
        installer = provider.installer()
        assert installer is not None  # `install` refuses a program without one
        with tempfile.TemporaryDirectory(prefix="galaius-program-") as folder:  # 0700 on POSIX
            script = Path(folder) / Path(urlsplit(installer.url).path).name
            script.write_bytes(self.download(installer))
            try:
                done = subprocess.run([*installer.shell, str(script)], env={**self.environment, **installer.environment}, cwd=folder,
                                      stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=self.install_seconds)
            except FileNotFoundError as error:
                raise ProgramFailed("unsupported_system", f"{installer.shell[0]} is not on this computer") from error
            except subprocess.TimeoutExpired as error:
                raise ProgramFailed("install_failed", f"the installer ran past {self.install_seconds:g} s") from error
        self._log(provider, done.stdout + done.stderr)
        if done.returncode != 0 or not provider.available():
            raise ProgramFailed("install_failed", self.last_line(done.stderr or done.stdout) or f"the installer exited {done.returncode}")
        self._update(key, available=True, version=self.version(provider))

    def download(self, installer: ProgramInstaller) -> bytes:
        """The script, over https, through `installer.hosts` only (each redirect checked), at most
        `script_bytes`; TLS checked as always (threat M3)."""
        url = installer.url
        try:
            with httpx.Client(follow_redirects=False, timeout=30, transport=self.transport) as client:
                for _hop in range(self.redirects + 1):
                    parts = urlsplit(url)
                    if parts.scheme != "https" or parts.hostname not in installer.hosts or parts.port not in (None, 443):
                        raise ProgramFailed("download_failed", f"the installer address left its vendor ({parts.scheme}://{parts.hostname})")
                    with client.stream("GET", url) as answer:
                        if answer.is_redirect:
                            url = urljoin(url, answer.headers.get("location", ""))
                            continue
                        if answer.status_code != 200:
                            raise ProgramFailed("download_failed", f"{parts.hostname} answered HTTP {answer.status_code}")
                        body = bytearray()
                        for chunk in answer.iter_bytes():
                            body += chunk
                            if len(body) > self.script_bytes:
                                raise ProgramFailed("download_failed", "the installer is larger than any install script")
                        return bytes(body)
        except httpx.HTTPError as error:
            raise ProgramFailed("download_failed", f"{type(error).__name__}: {error}"[:300]) from error
        raise ProgramFailed("download_failed", "too many redirects")

    def _sign_in(self, provider: Program, subscription: Subscription | None, held: bool = False) -> None:
        """Its own sign-in command, kept waiting (stdin open) until its status says signed in, `sign_in_seconds` at most.
        Claude Code prints an address any browser signs in at (`paste_link`): the web opens it in the person's browser,
        wherever he is, and the code its page then shows comes back once (`paste`); this PC opens no browser. Codex prints
        a device code the web shows. A program with neither: the address it handed `BROWSER` (`SignInHandoff`), to open
        on this PC; none after `terminal_seconds`: the command to run it by hand in a terminal here. A subscription's runs
        inside its folder, and is undone when the default login no longer names the same login after it. `held`: its held
        command instead (`AgentProgram.held`, under a terminal when it asks one), done once its credential is in the
        folder and signs its status in: a token it prints kept there (removed again when it signs nothing in; never a
        terminal command, whose screen never reaches here), or its login file there."""
        key, environment = self._key(provider, subscription), self._environment(subscription)
        status = self._status(provider, environment)
        if status.signed_in and (not held or (subscription is not None and subscription.held is not None)):
            self._update(key, step="ready", signed_in=True, expired=False, account=status.account, login=status.login, sign_in=None)
            return
        default = self._status(provider, self.environment).login if subscription is not None else ""
        form = provider.held if held else None
        printed = form is not None and form.variable is not None  # its credential is a token on its screen
        deadline = datetime.now(UTC) + timedelta(seconds=self.sign_in_seconds)
        self._update(key, step="signing_in", signed_in=False, expired=False, sign_in=AgentSignIn(expires_at=deadline))
        terminal, handed, screen = time.monotonic() + self.terminal_seconds, 0.0, SignInScreen()
        # 0700 on POSIX; on Windows a helper still holding the file never hides how the sign-in ended.
        with tempfile.TemporaryDirectory(prefix="galaius-sign-in-", ignore_cleanup_errors=True) as folder:
            handoff = SignInHandoff(link_file=Path(folder) / "link", browser=environment.get("BROWSER", ""), opens=provider.paste_link is None)
            arguments = form.command if form is not None else provider.login_arguments
            login = SignInProcess.started([provider.executable(), *arguments], {**environment, **handoff.environment()}, terminal=form is not None and form.terminal)
            attempt, private = uuid4(), rsa.generate_private_key(public_exponent=65537, key_size=2048)
            with self._lock:
                self._logins[key] = login, attempt, private
            seal = base64.b64encode(private.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)).decode()
            threading.Thread(target=self._read_output, args=(provider, key, login, attempt, seal, screen), daemon=True).start()
            try:
                while True:
                    time.sleep(self.poll_seconds)
                    heard = self._heard(key)
                    waited = time.monotonic() >= terminal
                    if heard is None or heard.code is not None:
                        pass
                    elif heard.paste is None and heard.link is None and (link := handoff.link()) is not None and (provider.paste_link is None or waited):
                        self._signing(key, link=link)  # no address for any browser printed: this PC's own
                    elif waited and heard.command is None and not printed:  # beside any address: the web shows it when it cannot show the address
                        self._signing(key, command=provider.login_command(subscription.overlay() if subscription is not None else {}))
                    if printed and screen.token is not None and subscription is not None:
                        subscription.hold(screen.token)
                        status = self._status(provider, self._environment(subscription))
                        if status.signed_in is False:  # unknown (a slow check): asked again at the next poll
                            subscription.forget_held()  # never handed on (`held_take`)
                            raise ProgramFailed("sign_in_failed", "the token its sign-in printed does not sign it in")
                    elif printed:
                        status = LoginStatus(signed_in=False)  # its folder signs in only once the token is kept there
                    else:
                        status = self._status(provider, environment)
                        if status.signed_in and form is not None and subscription is not None and subscription.held is None:
                            raise ProgramFailed("sign_in_failed", f"signed in, but its sign-in left no {form.file} in its folder")
                    if status.signed_in:
                        if subscription is not None and self._status(provider, self.environment).login != default:
                            self._logout(subscription)
                            raise ProgramFailed("sign_in_failed", "the sign-in changed this computer's default login; the subscription was signed out again")
                        self._update(key, step="ready", signed_in=True, account=status.account, login=status.login, sign_in=None)
                        for listener in tuple(self.signed_in_listeners):
                            listener()
                        return
                    if screen.refused:
                        raise ProgramFailed("code_refused", "its vendor refused the code")
                    if login.process.poll() is not None:
                        if (heard := self._heard(key)) is not None and heard.paste is not None and heard.paste.pasted:
                            raise ProgramFailed("code_refused", f"its sign-in ended (exit {login.process.returncode}) after the code: its vendor refused it")
                        raise ProgramFailed("sign_in_failed", f"its sign-in ended (exit {login.process.returncode}) without signing in")
                    if datetime.now(UTC) >= deadline:
                        raise ProgramFailed("sign_in_expired", f"not signed in within {self.sign_in_seconds / 60:.0f} min")
                    if (heard := self._heard(key)) is not None and heard.paste is not None and heard.paste.pasted:
                        handed = handed or time.monotonic()
                        if time.monotonic() - handed > self.code_seconds:
                            raise ProgramFailed("code_refused", f"no answer within {self.code_seconds:g} s after the code")
            finally:
                with self._lock:
                    self._logins.pop(key, None)
                if login.process.poll() is None:
                    end_process_tree(login.process.pid)
                    try:
                        login.process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        login.process.kill()
                login.close()  # once its reader let go of its terminal

    def _read_output(self, provider: Program, key: tuple[str, UUID | None], login: SignInProcess, attempt: UUID, seal: str, screen: SignInScreen) -> None:
        """What the sign-in prints for the person, onto its state while it still waits: a device code, or the address any
        browser signs in at (`paste_link`, then waiting for the code its page shows). After the code nothing it prints
        reaches the web (it may echo it): only onto `screen`, never shown, its vendor refusing the code (`code_refused`),
        or a held sign-in's token (`token_said`). Its output is never logged (threat M4)."""
        for line in login.lines():
            word = self.ANSI.sub("", self.MOVED.sub(" ", line)).strip()
            if (heard := self._heard(key)) is not None and heard.paste is not None and heard.paste.pasted:
                if provider.code_refused is not None and provider.code_refused.search(word):
                    screen.refused = True
                elif provider.token_said is not None and screen.token is None and (token := provider.token_said.search(word)) is not None:
                    screen.token = token.group(1)
                continue
            if self.CODE.match(word):
                self._signing(key, code=word)
            elif provider.paste_link is not None and (found := provider.paste_link.search(word)) is not None:
                self._signing(key, link=found.group(1), paste=PasteSignIn(attempt=attempt, seal_key=seal))

    def _heard(self, key: tuple[str, UUID | None]) -> AgentSignIn | None:
        """What sign-in `key` said so far, read under the lock (a paste may be changing it)."""
        with self._lock:
            return self._jobs[key].sign_in

    def _signing(self, key: tuple[str, UUID | None], *, code: str | None = None, link: str | None = None, command: str | None = None,
                 paste: PasteSignIn | None = None) -> None:
        """What the sign-in under way just said (its device code, an address, its terminal command, that it waits for a
        pasted code), onto its state while it still waits; what is not a sign-in's (an address that is not https) is
        dropped, unlogged."""
        found = {name: value for name, value in (("code", code), ("link", link), ("command", command), ("paste", paste)) if value is not None}
        with self._lock:
            current = self._jobs[key]
            if current.step != "signing_in" or current.sign_in is None:
                return
            try:
                heard = AgentSignIn.model_validate({**current.sign_in.model_dump(), **found})
            except ValidationError as refused:
                # Which rule it broke, never the value (an address, a code: threat M4).
                logger.info("%s sign-in: dropped what it reported (%s)", key[0], ", ".join(f"{error['loc'][0]}: {error['type']}" for error in refused.errors()))
                return
            if heard != current.sign_in:
                self._jobs[key] = current.model_copy(update={"sign_in": heard, "changed_at": datetime.now(UTC)})

    # ---- states ----------------------------------------------------------------------------

    def _update(self, key: tuple[str, UUID | None], *, only_while: AgentProgramStep | None = None, **changes: object) -> None:
        """One job state change, under the lock, never running anything: a terminal state is always
        written; a change `only_while` a step is dropped once the job left it."""
        if unknown := changes.keys() - AgentProviderState.model_fields.keys():
            raise ValueError(f"not a program state field: {sorted(unknown)}")
        with self._lock:
            current = self._jobs[key]
            if only_while is not None and current.step != only_while:
                return
            self._jobs[key] = AgentProviderState.model_validate({**current.model_dump(), **changes, "changed_at": datetime.now(UTC)})

    @staticmethod
    def _key(provider: Program, subscription: Subscription | None) -> tuple[str, UUID | None]:
        return provider.name, subscription.id if subscription is not None else None

    def _environment(self, subscription: Subscription | None) -> dict[str, str]:
        """What a program runs with for this login: the system variables, its folder named to it, its held login only
        there (`held_environment`)."""
        return held_environment(self.environment if subscription is None else {**self.environment, **subscription.overlay()})

    def _status(self, provider: Program, environment: dict[str, str]) -> LoginStatus:
        """Its login now; a check that could not complete (a CLI slow to answer on a busy PC) is its last
        completed answer, however old, never « signed out » (load 60-80 read one login ready, signed out, ready in four
        reads, 2026-11-18); a login never answered is unknown (`signed_in` None)."""
        key = provider.name, frozenset(environment.items())
        stamps = self._credentials(provider, environment)
        status = asyncio.run(provider.login_status(environment))
        with self._lock:
            if status.signed_in is not None:
                self._answered[key] = time.monotonic(), status, stamps
            elif (last := self._answered.get(key)) is not None:
                return last[1]
        return status

    def _known(self, provider: Program, environment: dict[str, str]) -> LoginStatus:
        """Its login as `_status` last answered (signed in or out), while `provider.LOGIN_REUSE_SECONDS` have not passed since:
        every look at the programs (the web's page polling every few seconds, a list, a resume pass) ran each login's CLI for
        it, up to three starts per login (`login_status`), 2 starts a second with many logins, ~1 s of CPU
        each: a load past the cores. An expired login (the one he is about to sign in again) and a check that could not answer are never reused; the sign-in's own
        reads (`_job`) never come here, and write what they find."""
        with self._lock:
            last = self._answered.get((provider.name, frozenset(environment.items())))
        if last is not None and not last[1].expired and time.monotonic() - last[0] < provider.LOGIN_REUSE_SECONDS \
                and last[2] == self._credentials(provider, environment):
            return last[1]
        return self._status(provider, environment)

    @staticmethod
    def _credentials(provider: Program, environment: dict[str, str]) -> tuple[FileStamp | None, ...]:
        """What says the login changed without running its CLI: the stamps of the files it keeps its tokens in (never read).
        A `claude login` / `logout` in a terminal rewrites them, so the next look asks the CLI at once, not up to
        `LOGIN_REUSE_SECONDS` later; a login kept elsewhere (a keychain) stays on the window."""
        home = provider.auth_home(environment)
        return tuple(FileStamp.at(home / name) for name in Subscription.CREDENTIALS)

    def _logout(self, subscription: Subscription) -> None:
        """Its program's own sign-out inside its folder, then the folder. A sign-out that fails keeps
        the folder (refused, saying why): where the login also lives outside it (macOS keychain, keyed
        by the folder's path), removing the folder alone would orphan it. A held login's folder: the folder alone (its
        credential is kept there, and its vendor's sign-out could end it on every PC holding it)."""
        if subscription.program.logout_arguments and subscription.held is None and subscription.program.available():
            try:
                done = subprocess.run([subscription.program.executable(), *subscription.program.logout_arguments], env=self._environment(subscription),
                                      stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=AgentSignOutRequest.logout_seconds)
            except (OSError, subprocess.TimeoutExpired) as error:
                raise PermissionError(f"{subscription.provider}'s sign-out did not complete ({type(error).__name__}); the subscription stays, sign out again") from error
            if done.returncode != 0:
                raise PermissionError(f"{subscription.provider}'s sign-out failed: {self.last_line(done.stderr or done.stdout) or f'exit {done.returncode}'}; the subscription stays, sign out again")
        with self._lock:
            self._answered.pop((subscription.provider, frozenset(self._environment(subscription).items())), None)
        subscription.remove()

    def _base(self, provider: Program, subscription: Subscription | None = None) -> AgentProviderState:
        installed = provider.available()
        return AgentProviderState(provider=provider.name, active=self.active(provider.name), available=installed,
                                  version=self.version(provider) if installed else "",
                                  subscription_id=subscription.id if subscription is not None else None,
                                  usage=subscription.usage() if subscription is not None else self.usage(provider.name))

    def _now(self, provider: Program, last: AgentProviderState | None, subscription: Subscription | None = None) -> AgentProviderState:
        """What `provider` is here now; `last`, a finished job's failure, while it is not signed in, and
        its `changed_at` (when the web's job last moved it) while it is still ready: the server tells
        the owner of a sign-in once, by that time."""
        base = self._base(provider, subscription)
        status = self._known(provider, self._environment(subscription)) if base.available else LoginStatus(signed_in=None)
        if not status.signed_in and last is not None and last.step == "failed":
            return last
        step: AgentProgramStep = "missing" if not base.available else "ready" if status.signed_in else "signed_out"
        kept = last.changed_at if last is not None and last.step == step else None
        account = status.account
        if not account and subscription is not None and status.login and (named := subscription.state().identity).login == status.login:
            account = named.account  # a held login's status names none: its sign-in's screen may have
        return base.model_copy(update={"step": step, "signed_in": status.signed_in, "expired": status.expired, "account": account, "login": status.login, "changed_at": kept,
                                       "usage": base.usage if step == "ready" else ()})

    def version(self, provider: Program) -> str:
        """What its executable says with `--version`, asked again only once that file changed (`FileStamp`): every look at
        the programs ran each login's CLI for it, 15 at a time (2026-11-03)."""
        try:
            executable = provider.executable()
            stamp = FileStamp.at(executable)
            if stamp is not None and (said := self._versions.get(executable)) is not None and said[0] == stamp:
                return said[1]
            done = subprocess.run([executable, "--version"], env=self.environment, capture_output=True, text=True, errors="replace",
                                  timeout=15, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            return ""
        version = self.last_line(done.stdout)[:80]
        if stamp is not None and done.returncode == 0:
            self._versions[executable] = stamp, version
        return version

    @classmethod
    def last_line(cls, text: str) -> str:
        lines = [cls.ANSI.sub("", line).strip() for line in text.splitlines()]
        return next((line for line in reversed(lines) if line), "")[:400]

    def _log(self, provider: Program, output: str) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("a", encoding="utf-8") as log:
            log.write(f"--- {datetime.now(UTC).isoformat()} {provider.name} install\n{output[-20_000:]}\n")


def _until(done: Callable[[], bool], seconds: float) -> bool:
    """Whether `done` held within `seconds`, looked at every 50 ms."""
    deadline = time.monotonic() + seconds
    while not done():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.05)
    return True
