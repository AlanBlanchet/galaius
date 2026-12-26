"""Explicit service connection for the server-owned agent catalog.

Connection settings and private preview sessions persist separately from catalog
content. Standard authentication uses the existing protected token-file reader; a linked PC
(`auth_mode="machine"`) presents its own machine token, the one its channel already holds.
"""

import hashlib
import ipaddress
import json
import logging
import os
import re
import shutil
import stat
import time
import typing
import warnings
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager, suppress
from contextvars import ContextVar
from http.cookiejar import LWPCookieJar, LoadError
from pathlib import Path
from typing import Any, ClassVar, Literal, Self, TypeVar
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
from galaius_core.identity.accounts import Bootstrap
from pydantic import BaseModel, ConfigDict, model_validator

from galaius import USER_AGENT
from galaius.host.file_lock import exclusive
from galaius_core import AgentRefusals, Coded

from galaius.host.private_files import PRIVATE_FILES


logger = logging.getLogger(__name__)


class CatalogConnectionError(ValueError):
    """A catalog connection that cannot be used without changing its configuration."""


class RoleAbsent(Coded[AgentRefusals], CatalogConnectionError, reason="role_absent"):
    """A role this catalog does not hold (yet): its PC's release predates it, or its server no longer has it."""


class CatalogAuthenticationError(CatalogConnectionError):
    """Authentication or workspace access was refused; cached access is forbidden."""


#: What the service answers while it is not there (a front with no app behind it: each deploy cutover) or asks to be left
#: alone: not a refusal of what was asked (`CatalogOffline`).
SERVICE_DOWN: frozenset[int] = frozenset({429, 502, 503, 504})


class CatalogOffline(CatalogConnectionError):
    """The catalog service could not be reached just now: nothing is wrong with this computer's configuration, and
    whatever was asked waits instead of being refused (a message was refused while its PC was up,
    only its link down)."""


T = TypeVar("T")

_PREVIEW_SIGN_IN = "/v1/auth/local-preview"
_DAY = 86400.0
#: What an older galaius kept at the top of its folder, one file per connection: moved into `CatalogConnection.caches` or
#: deleted (`CatalogConnection.sweep`). The two names with no key are older still, written by nothing today.
_LEGACY = re.compile(r"(agent-catalog-cache|agent-tools|switch-policy|confirmed-[a-z-]+)-([0-9a-f]{16})\.json|agent-catalog-cache\.json|agent-tools-cache\.json")
_UNLINKED = "this PC is no longer linked to its Galaius server; run `galaius login` to link it again"


class _Refused(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(status)
        self.status = status


def _session_payload(client: httpx.Client) -> str:
    jar = LWPCookieJar()
    for cookie in client.cookies.jar:
        jar.set_cookie(cookie)
    return "#LWP-Cookies-2.0\n" + jar.as_lwp_str(ignore_discard=True)


class Confirmation(BaseModel):
    """When the server last answered for what this computer keeps of one read (`CatalogConnection.confirmed`), under which
    access, and how many seconds another process may work from that copy without asking: the window of the process that
    asked, so one renewing in the background covers every start between two renewals."""

    model_config = ConfigDict(frozen=True)

    at: float
    seconds: float
    access_generation: UUID
    #: Which answer it was (the entity tag the copy on disk must still carry); "" for a read with none.
    tag: str = ""

    def covers(self, generation: UUID, now: float) -> bool:
        """A clock set back reads as expired: never a copy trusted past its window."""
        return self.access_generation == generation and 0 <= now - self.at < self.seconds


class CatalogConnection(BaseModel):
    """Validated connection settings, separate from replaceable catalog content."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    endpoint: str
    workspace_id: UUID | None = None
    #: `machine`: this PC's own link (`galaius.machine.connection.config.MachineConfig`): its endpoint, company and
    #: token are read from the link on every load, so a re-linked PC is followed with no step. Never
    #: written to the connection file: the link is its only record (one writer, `MachineRunner`), so
    #: no install or sync rewrites a file other running galaius processes read.
    auth_mode: Literal["preview", "token", "machine"]
    token_file: Path | None = None

    #: Seconds one process reuses a server read it just made instead of asking again: one start or
    #: message reads the catalog and the tool list several times (policy, revision pin, model
    #: ranking). Also how long a rule changed on the web can go unseen by a process that read it.
    REUSE_SECONDS: ClassVar[float] = 5.0
    #: How long each retry of one catalog request waits before it is sent again (`_request_retried`), a try having
    #: reached no server at all. Its length bounds the retries; `connect`'s own timeout bounds each try. Short on
    #: purpose: a start and a message both read the catalog, and what outlasts this is ridden out by the snapshot
    #: already held (`AgentCatalog.refresh`, `AgentCatalog.at_revision`) rather than by waiting here.
    RETRY_BACKOFF: ClassVar[tuple[float, ...]] = (0.3, 1.0, 3.0)
    #: Days a connection's folder (`cache`) is kept once no process here has read or written it: a server or company this
    #: PC no longer reaches (a test link, a PC linked elsewhere) leaves nothing behind.
    CACHE_DAYS: ClassVar[float] = 14
    #: When this process last tidied each connection folder and the folder of them (`_tidy`), monotonic.
    _tidied: ClassVar[dict[str, float]] = {}
    _recent: ClassVar[dict[tuple[str, Any, UUID], tuple[float, Any]]] = {}
    #: The machine file as last read, with what its stat said then (`_link`).
    _linked_as: ClassVar[tuple[tuple[Any, ...], Any] | None] = None
    #: Set inside `renewing`: every `recent` read asks the server again, whatever its age.
    _renewing: ClassVar[ContextVar[bool]] = ContextVar("catalog_renewing", default=False)

    @model_validator(mode="after")
    def validate_connection(self) -> Self:
        try:
            parsed = urlsplit(self.endpoint)
            parsed.port
        except ValueError as error:
            raise ValueError("invalid catalog endpoint") from error
        if (
            parsed.scheme not in {"http", "https"} or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment or parsed.path not in {"", "/"}
        ):
            raise ValueError("catalog endpoint must be an HTTP(S) origin without credentials")
        loopback = parsed.hostname == "localhost"
        try:
            loopback = loopback or ipaddress.ip_address(parsed.hostname).is_loopback
        except ValueError:
            pass
        if self.auth_mode == "preview" and not loopback:
            raise ValueError("preview authentication requires an explicit loopback endpoint")
        if not loopback and parsed.scheme != "https":
            raise ValueError("remote catalog authentication requires HTTPS")
        if (self.auth_mode == "token") != (self.token_file is not None):
            raise ValueError("token authentication requires a token file; no other mode accepts one")
        if self.token_file is not None and not self.token_file.is_absolute():
            raise ValueError("catalog token-file path must be absolute")
        return self

    @classmethod
    def path(cls) -> Path:
        # Circular layers: config.settings imports agents.providers for MEDIA_PROVIDERS;
        # providers imports catalog_connection for server-backed role discovery.
        from galaius.config.user import UserConfig

        return UserConfig.PATH.parent / "agent-catalog-connection.json"

    @staticmethod
    def _link():
        """This PC's machine link, None when it is not linked."""
        # Circular layers: machines imports agents.run -> registry -> this module.
        from galaius.machine.connection.runner import MachineRunner

        path = MachineRunner.default_config_path()
        try:
            facts = path.stat()
        except FileNotFoundError:
            return None
        # One start asks this some 25 times at ~17 ms each: read again only once the file changes in any way.
        stamp = (str(path), facts.st_ino, facts.st_mode, facts.st_size, facts.st_mtime_ns, facts.st_ctime_ns)
        if (held := CatalogConnection._linked_as) is None or held[0] != stamp:
            held = CatalogConnection._linked_as = (stamp, MachineRunner.read(path))
        return held[1]

    @classmethod
    def linked(cls) -> Self | None:
        """The connection this PC's own link gives: its server, its company, its machine token."""
        link = cls._link()
        return None if link is None else cls(endpoint=link.server_url.rstrip("/"), workspace_id=link.workspace_id, auth_mode="machine")

    @classmethod
    def load(cls, path: Path | None = None) -> Self | None:
        target = path if path is not None else cls.path()
        try:
            payload = target.read_bytes()
        except FileNotFoundError:
            return cls.linked() if path is None else None
        if len(payload) > 16 * 1024:
            raise CatalogConnectionError("catalog connection exceeds its size limit")
        try:
            connection = cls.model_validate_json(payload)
        except ValueError as error:
            try:
                mode = json.loads(payload).get("auth_mode")
            except (ValueError, AttributeError):
                mode = None
            if isinstance(mode, str) and mode not in typing.get_args(cls.model_fields["auth_mode"].annotation):
                raise CatalogConnectionError(
                    f"catalog connection {target} names auth_mode {mode!r}, written by a newer galaius; restart this process to load it"
                ) from error
            raise CatalogConnectionError("invalid catalog connection configuration") from error
        if connection.workspace_id is None:
            raise CatalogConnectionError("catalog connection has no selected workspace; sync again")
        # The loopback preview sign-in no longer exists on any server: a linked PC uses its own link,
        # on the workspace it chose (`galaius prompts use`: a company that granted this PC its prompts).
        # A key for the link's own server and workspace reads through the link too: the one its
        # sign-in left acts for nobody, so it sees none of the owner's agents, tools or prompts.
        if (linked := cls.linked()) is not None:
            same_server = connection.endpoint.rstrip("/") == linked.endpoint
            if connection.auth_mode == "machine" and same_server:
                return linked.model_copy(update={"workspace_id": connection.workspace_id})
            if connection.auth_mode in ("machine", "preview") or (same_server and connection.workspace_id == linked.workspace_id):
                return linked
        if connection.auth_mode == "machine":
            raise CatalogAuthenticationError(_UNLINKED)
        return connection

    def save(self, path: Path | None = None) -> None:
        if self.workspace_id is None:
            raise CatalogConnectionError("select a workspace before saving the catalog connection")
        target = path if path is not None else self.path()
        if self.auth_mode == "machine":
            linked = self.linked()
            if linked is None or linked.workspace_id == self.workspace_id:
                target.unlink(missing_ok=True)  # the PC link is the connection: no second copy to clobber
                return
        PRIVATE_FILES.replace_text(target, self.model_dump_json(indent=2))

    def connect(self, *, transport: httpx.BaseTransport | None = None) -> httpx.Client:
        headers = {"Origin": self.endpoint.rstrip("/"), "User-Agent": USER_AGENT}
        if self.token_file is not None:
            headers["Authorization"] = f"Bearer {PRIVATE_FILES.read_secret(self.token_file)}"
        elif self.auth_mode == "machine":
            link = self._link()
            # Its own workspace, or one that granted this PC its prompts: the server checks the grant.
            if link is None or link.server_url.rstrip("/") != self.endpoint.rstrip("/"):
                raise CatalogAuthenticationError(_UNLINKED)
            headers["Authorization"] = f"Bearer {link.token.get_secret_value()}"
        return httpx.Client(
            base_url=self.endpoint.rstrip("/"), headers=headers,
            timeout=5, follow_redirects=False, trust_env=False, transport=transport,
            event_hooks={"response": [self._written]},
        )

    def _written(self, response: httpx.Response) -> None:
        """A change this computer just made to its workspace (a prompt saved, a role bound): the next start asks again."""
        if response.request.method not in ("GET", "HEAD") and response.request.url.path.startswith("/v1/workspaces/"):
            for path in self._folder().glob("confirmed-*.json"):
                with suppress(OSError):
                    path.unlink(missing_ok=True)

    def _key(self) -> str:
        identity = f"{self.endpoint.rstrip('/')}\n{self.workspace_id}\n{self.auth_mode}\n{self.token_file}"
        return hashlib.sha256(identity.encode()).hexdigest()[:16]

    @classmethod
    def caches(cls) -> Path:
        """The one folder of everything this computer keeps per connection: a subfolder per server, company and way in
        (`cache`), never a file of them at the top of galaius's own folder (owner 2026-12-01 « too many weird files »)."""
        return cls.path().with_name("connections")

    def _folder(self) -> Path:
        return self.caches() / self._key()

    def cache(self, name: str) -> Path:
        """Where `name` (the catalog, the tool list, the switch rule, each answer's confirmation) is kept for this connection:
        its own folder, so a PC linked elsewhere never reads another's, and one left unused for `CACHE_DAYS` goes whole."""
        folder = self._folder()
        self._tidy(folder)
        return folder / name

    def forget_cache(self) -> None:
        """Everything kept for this connection gone: another account of the same company is never answered from it."""
        shutil.rmtree(self._folder(), ignore_errors=True)
        self._recent.clear()

    def _tidy(self, folder: Path) -> None:
        """At most once a day per process and folder: this connection's files an older galaius kept at the top of its folder
        moved into `folder`, which is marked used now (a read alone writes nothing, so an offline PC still keeps its
        catalog); then the whole folder swept once (`sweep`)."""
        now = time.monotonic()
        if now - self._tidied.get(str(folder), -_DAY) < _DAY:
            return
        self._tidied[str(folder)] = now
        with suppress(OSError):  # made private as it is created, an existing one made private again: no other user lists its keys
            PRIVATE_FILES.directory(folder.parent)
        top = folder.parent.parent
        # The tool list and the switch rule were kept under their own key (server and company alone).
        own = hashlib.sha256(f"{self.endpoint}\0{self.workspace_id}".encode()).hexdigest()[:16]
        for old, new in ((f"agent-catalog-cache-{folder.name}.json", "agent-catalog.json"),
                         (f"agent-tools-{own}.json", "agent-tools.json"), (f"switch-policy-{own}.json", "switch-policy.json")):
            self._adopt(top / old, folder / new)
        with suppress(OSError):  # not made yet, or a folder this process only reads (a fenced run)
            os.utime(folder)
        if now - self._tidied.get(str(folder.parent), -_DAY) >= _DAY:
            self._tidied[str(folder.parent)] = now
            self.sweep(folder.parent)

    @classmethod
    def sweep(cls, caches: Path) -> None:
        """Every per-connection file an older galaius kept beside `caches` moved in (a catalog, under the key its folder
        has) or deleted (a confirmation, a tool list, a switch rule: read again on that connection's next use), then every
        connection folder no process has used for `CACHE_DAYS` deleted."""
        try:
            beside = [path for path in caches.parent.iterdir() if _LEGACY.fullmatch(path.name)]
        except OSError:
            beside = []
        for path in beside:
            if (match := _LEGACY.fullmatch(path.name)) and match[1] == "agent-catalog-cache":
                cls._adopt(path, caches / match[2] / "agent-catalog.json")
            elif path.is_file() and not path.is_symlink():
                with suppress(OSError):
                    path.unlink()
        cutoff = time.time() - cls.CACHE_DAYS * _DAY
        try:
            folders = [path for path in caches.iterdir() if re.fullmatch(r"[0-9a-f]{16}", path.name)]
        except OSError:
            return
        for folder in folders:
            with suppress(OSError):
                facts = folder.lstat()
                if stat.S_ISDIR(facts.st_mode) and facts.st_mtime < cutoff:
                    shutil.rmtree(folder)

    @staticmethod
    def _adopt(old: Path, new: Path) -> None:
        """`old` moved to `new` (dropped when `new` is already there), keeping its age: the folder it lands in reads as used
        when `old` was last written, never now."""
        try:
            facts = old.lstat()
            if not stat.S_ISREG(facts.st_mode):
                return
            if new.exists():
                old.unlink()
                return
            before = new.parent.stat().st_mtime if new.parent.is_dir() else 0.0
            PRIVATE_FILES.directory(new.parent)
            os.replace(old, new)
            stamp = max(before, facts.st_mtime)
            os.utime(new.parent, (stamp, stamp))
        except OSError as error:  # another process moved it first, or a folder this process only reads
            logger.debug("%s was not moved to %s (%s)", old, new, error)

    def _confirmation_path(self, what: str) -> Path:
        return self.cache(f"confirmed-{what}.json")

    def confirmed(self, what: str, *, tag: str = "", generation: UUID | None = None) -> None:
        """The server just answered for `what` (200 or 304), `tag` naming that answer, and it is what this computer keeps
        on disk: every process here works from that copy for this one's reuse window (`recent`)."""
        value = Confirmation(at=time.time(), seconds=self.REUSE_SECONDS, tag=tag,
                             access_generation=self.access_generation() if generation is None else generation)
        try:
            PRIVATE_FILES.replace_text(self._confirmation_path(what), value.model_dump_json())
        except OSError as error:  # a folder this process only reads (a fenced run): its next read asks again
            logger.debug("the server's answer for %s is not shared with other processes (%s)", what, error)

    def _last_answer(self, what: str) -> Confirmation | None:
        try:
            return Confirmation.model_validate_json(self._confirmation_path(what).read_bytes())
        except (OSError, ValueError):
            return None

    def _covering(self, what: str, generation: UUID) -> Confirmation | None:
        """The server's answer for `what` still covering this moment under access `generation`."""
        held = self._last_answer(what)
        return held if held is not None and held.covers(generation, time.time()) else None

    def confirmed_tag(self, what: str, *, within: float) -> str | None:
        """Which answer for `what` the server last gave, when that was under `within` seconds ago and under today's access; no server asked."""
        held = self._last_answer(what)
        return held.tag if held is not None and held.model_copy(update={"seconds": within}).covers(self.access_generation(), time.time()) else None

    def authenticate(self, client: httpx.Client) -> Self:
        if self.auth_mode == "preview":
            with self.session_lock():
                generation = self.access_generation()
                # Another process may have denied the cookies retained by this client.
                client.cookies.clear()
                jar = LWPCookieJar(self.session_path())
                try:
                    self.check_private_file(self.session_path())
                    # CookieJar's malformed-input warning includes the cookie line.
                    # Treat corruption as an empty session without exposing its contents.
                    with warnings.catch_warnings(record=True):
                        warnings.simplefilter("always")
                        jar.load(ignore_discard=True)
                except FileNotFoundError:
                    pass
                except LoadError:
                    jar.clear()
                    self.session_path().unlink(missing_ok=True)
                client.cookies.update(jar)
                client.cookies.jar.clear_expired_cookies()
                if not client.cookies:
                    self.request(client, "POST", _PREVIEW_SIGN_IN)
                resolved = self.resolve_workspace(client)
                payload = _session_payload(client)
                with self.access_guard(generation):
                    PRIVATE_FILES.replace_text(self.session_path(), payload)
                    if resolved != self:
                        with resolved.access_guard():
                            PRIVATE_FILES.replace_text(resolved.session_path(), payload)
                return resolved
        return self.resolve_workspace(client)

    def session_path(self) -> Path:
        identity = f"{self.endpoint.rstrip('/')}\n{self.auth_mode}\n{self.workspace_id}"
        key = hashlib.sha256(identity.encode()).hexdigest()
        return self.path().parent / "agent-catalog-sessions" / f"{key}.cookies"

    @staticmethod
    def check_private_file(path: Path) -> None:
        try:
            PRIVATE_FILES.check(path)
        except PermissionError as error:
            raise CatalogConnectionError("catalog session file must be private and owned by the current user") from error
        if path.lstat().st_size > 64 * 1024:
            raise LoadError("catalog session exceeds its size limit")

    @contextmanager
    def session_lock(self, *, suffix: Literal[".lock", ".access-lock"] = ".lock"):
        path = self.session_path()
        if not path.parent.exists():
            PRIVATE_FILES.directory(path.parent)  # made private as it is created; an existing one is only checked
        try:
            PRIVATE_FILES.check(path.parent)
        except PermissionError as error:
            raise CatalogConnectionError("catalog session directory must be private and owned by the current user") from error
        with exclusive(os.open(path.with_suffix(suffix), os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)):
            yield

    @contextmanager
    def access_guard(self, generation: UUID | None = None):
        """Serialize denial, publication and fallback across independent processes."""
        with self.session_lock(suffix=".access-lock"):
            path = self.session_path().with_suffix(".generation")
            try:
                self.check_private_file(path)
                current = UUID(path.read_text())
            except FileNotFoundError:
                current = UUID(int=0)
            except (ValueError, LoadError) as error:
                raise CatalogAuthenticationError("invalid catalog access generation; cached access is disabled") from error
            if generation is not None and current != generation:
                raise CatalogAuthenticationError("catalog access was invalidated during this operation; cached access is disabled")
            yield current

    def access_generation(self) -> UUID:
        with self.access_guard() as generation:
            return generation

    def invalidate_access(self, client: httpx.Client) -> None:
        # A bootstrap may still be preparing to publish this workspace's cookies.
        # Match bootstrap publication's lock order: unselected, then selected.
        connections = (self,) if self.workspace_id is None else (self.model_copy(update={"workspace_id": None}), self)
        with ExitStack() as locks:
            for connection in connections:
                locks.enter_context(connection.access_guard())
            for connection in connections:
                PRIVATE_FILES.replace_text(connection.session_path().with_suffix(".generation"), str(uuid4()))
                connection.session_path().unlink(missing_ok=True)
            client.cookies.clear()

    def resolve_workspace(self, client: httpx.Client) -> Self:
        # Token consumers can explicitly select their workspace. They need no cookie bootstrap.
        if self.workspace_id is not None:
            return self
        try:
            bootstrap = Bootstrap.model_validate_json(self.request(client, "GET", "/v1/bootstrap"))
        except ValueError as error:
            if isinstance(error, CatalogConnectionError):
                raise
            raise CatalogConnectionError("invalid catalog workspace bootstrap") from error
        return self.model_copy(update={"workspace_id": bootstrap.current_workspace_id})

    #: How many renewal periods a renewed read is reused for (`renew_every`).
    RENEWALS_REUSED: ClassVar[int] = 10

    @classmethod
    def renew_every(cls, seconds: float) -> None:
        """This process renews its reads itself (`renewing`) every `seconds`: a start or a message
        reuses the last renewed read for up to `RENEWALS_REUSED` periods, so it never waits on the
        server, even one answering in seconds or not at all, while renewal falls behind. A rule changed on the web reaches this process's starts with the
        next renewal; one stalled that long, a start asks the server itself."""
        cls.REUSE_SECONDS = cls.RENEWALS_REUSED * seconds

    @classmethod
    @contextmanager
    def renewing(cls) -> Iterator[None]:
        """Within: every `recent` read asks the server again (conditionally), whatever its age."""
        token = cls._renewing.set(True)
        try:
            yield
        finally:
            cls._renewing.reset(token)

    def recent(self, what: str, read: Callable[[T | None], T], *, kept: Callable[[str], T | None] | None = None) -> T:
        """`read(previous)`, or what it returned less than `REUSE_SECONDS` ago in this process for
        this connection and access generation (a denial starts a new generation: nothing read
        before it is reused). `kept(tag)` reads the copy on disk (None unless it is the answer `tag` names), taken
        instead of asking while that answer still covers this moment (`confirmed`, by any process here). `previous` is the last value read, however
        old: the validator a conditional read sends, so an unchanged answer costs a 304."""
        generation = self.access_generation()
        key = (what, self, generation)
        held = self._recent.get(key)
        renewing = self._renewing.get()
        if held is not None and not renewing and time.monotonic() - held[0] < self.REUSE_SECONDS:
            return held[1]
        covering = None if kept is None or renewing else self._covering(what, generation)
        value = None if covering is None else kept(covering.tag)
        if value is None:
            value = read(held[1] if held is not None else None)
        self._recent[key] = (time.monotonic(), value)
        return value

    def request(self, client: httpx.Client, method: Literal["GET", "POST"], path: str) -> bytes:
        payload = self._send(client, method, path, etag=None)
        assert payload is not None  # only a conditional read answers 304
        return payload

    def request_if_changed(self, client: httpx.Client, path: str, etag: str | None) -> bytes | None:
        """GET `path`, or None when the server answers that its entity is still `etag` (304)."""
        return self._send(client, "GET", path, etag=etag)

    def _request_retried(self, client: httpx.Client, method: Literal["GET", "POST"], path: str, *, etag: str | None = None) -> bytes | None:
        """`_request_once`, sent again after each `RETRY_BACKOFF` pause while it reaches no server at all
        (`httpx.TransportError`: DNS, connect, or the answer dropped — a resolver blinking, a service restarting). The
        last try's failure is the caller's: one holding a validated snapshot of what it asked for falls back to it then
        (`AgentCatalog.refresh`, `AgentCatalog.at_revision`), so no blip of seconds reaches a run or a message."""
        for pause in self.RETRY_BACKOFF:
            try:
                return self._request_once(client, method, path, etag=etag)
            except (httpx.TransportError, CatalogOffline):  # nothing reached, or a front with no app behind it (`SERVICE_DOWN`)
                time.sleep(pause)
        return self._request_once(client, method, path, etag=etag)

    def _send(self, client: httpx.Client, method: Literal["GET", "POST"], path: str, *, etag: str | None) -> bytes | None:
        try:
            return self._request_retried(client, method, path, etag=etag)
        except _Refused as refused:
            status = refused.status
            # A cached preview session can stop being honoured (expired, signed out elsewhere);
            # the loopback preview grants a fresh one, so ask once more before calling it a denial.
            if self.auth_mode == "preview" and path != _PREVIEW_SIGN_IN and self._sign_in_again(client):
                try:
                    return self._request_retried(client, method, path, etag=etag)
                except _Refused as again:
                    status = again.status
            self.invalidate_access(client)
            raise CatalogAuthenticationError(
                f"catalog access refused (HTTP {status}); cached access is disabled"
                + (f"; {_UNLINKED}" if self.auth_mode == "machine" and status == 401 else "")
            ) from None

    def _sign_in_again(self, client: httpx.Client) -> bool:
        client.cookies.clear()
        try:
            self._request_once(client, "POST", _PREVIEW_SIGN_IN)
        except (_Refused, CatalogConnectionError):
            return False
        with self.access_guard():
            PRIVATE_FILES.replace_text(self.session_path(), _session_payload(client))
        return True

    def _request_once(self, client: httpx.Client, method: Literal["GET", "POST"], path: str, *, etag: str | None = None) -> bytes | None:
        with client.stream(method, path, headers={"if-none-match": f'"{etag}"'} if etag else None) as response:
            if etag and response.status_code == 304:
                return None
            workspace_refused = response.status_code == 404 and path.startswith("/v1/workspaces/")
            if response.status_code in {401, 403} or workspace_refused:
                raise _Refused(response.status_code)
            if response.status_code in SERVICE_DOWN:
                # The front answered for an app that is not there (every deploy cutover, every restart) or asked to wait:
                # the service is down JUST NOW, which refuses nothing — the caller waits (code-reviewer r1 B1).
                raise CatalogOffline(f"the Galaius service is not answering just now (HTTP {response.status_code})")
            if response.status_code < 200 or response.status_code >= 300:
                raise CatalogConnectionError(f"catalog request failed (HTTP {response.status_code})")
            payload = bytearray()
            for chunk in response.iter_bytes():
                payload.extend(chunk)
                if len(payload) > 16 * 1024 * 1024:
                    raise CatalogConnectionError("catalog response exceeds its size limit")
            return bytes(payload)
