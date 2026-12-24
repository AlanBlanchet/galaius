"""One galaius MCP server for every MCP client of this computer and runtime.

Every agent CLI used to start its own `galaius mcp`: a whole server per client (hundreds of
megabytes each, several dozen on a busy computer). Now `galaius mcp` is a small relay
(`galaius.mcp_relay`) and this module is the one server behind it: it listens on a socket private to
this user (`endpoint`: one per runtime and agents folder) and serves each relay's connection as its
own MCP session, bound to the caller the relay's hello names (`galaius.account.caller.Caller`): its
environment, folder and process identify it, never this server's.

A connection's browser session (the one minted for it) is closed when it ends; named sessions and
the sandbox display are shared as on one server. Once another runtime is active, each connection
quiet and holding nothing a move would lose is told to move (`SWITCH`, with the new endpoint) and
runs nothing more; this server leaves once none is left. One whose relay keeps the client's session itself is let go once nothing
was asked for a while (`REST`), and with every client resting the server leaves soon after. Any server leaves after a while with no
client (`SharedServerSettings`), and checks for releases while it runs: one check per computer,
not one per client."""

import asyncio
import json
import logging
import os
import sys
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path

import anyio
from mcp import types
from mcp.shared.message import SessionMessage
from pydantic import BaseModel, ConfigDict, ValidationError

from galaius.account.caller import Caller
from galaius.agents.limits.ceiling import Ceiling
from galaius.config.user import UserConfig
from galaius.mcp.endpoint import SharedEndpoint
from galaius.mcp_relay import HELLO, REST, SWITCH, Endpoint
from galaius.host.processes import share_malloc_arenas
from galaius.server import browser_sandbox
from galaius.server.core import CONNECTION, _auto_session_names, _lifespan, _sessions, mcp
from galaius.upgrade.store import Runtime, RuntimeStore

_log = logging.getLogger("galaius.shared")


def listed(store: RuntimeStore, runtime: Runtime, pid: int) -> None:
    """Record that `pid` runs `runtime` (`RuntimeStore.register`). Bookkeeping only: a store folder that cannot be written (a full disk) is
    said and never costs a client its tools, nor stops the server."""
    try:
        store.register(runtime, pid)
    except OSError as error:
        _log.warning("could not list process %d as running %s: %s", pid, runtime.path.name, error)


class SharedServerSettings(BaseModel):
    """How long a shared server waits; `GALAIUS_SHARED_MCP_<FIELD>` overrides one (tests)."""

    model_config = ConfigDict(frozen=True)
    #: Seconds a server of the active runtime stays up with no client.
    idle_seconds: float = 600.0
    #: Seconds a server of an older runtime stays up with no client.
    outdated_seconds: float = 5.0
    #: Seconds a connection that can rest (its relay keeps the client's session) stays with nothing asked.
    rest_seconds: float = 60.0
    #: Seconds a server stays up once every client rests and no browser session is open.
    rested_seconds: float = 30.0
    #: Resident megabytes past which a server whose every client can rest takes no more: the next request starts a fresh one
    #: (about 180 after its imports; two that had served a day of agents held 750 each, 2026-12-24).
    retire_mb: int = 450
    #: Seconds between two looks at the runtime pointer, the clients and the release schedule.
    tick_seconds: float = 1.0
    #: Seconds a connection has to say hello.
    hello_seconds: float = 10.0
    #: What a release check claims before it runs (the check sets the real next one).
    check_claim_seconds: float = 120.0
    #: Seconds a newly active runtime's server has to answer before that runtime is rolled back from.
    start_seconds: float = 60.0

    @classmethod
    def from_environment(cls) -> "SharedServerSettings":
        prefix = "GALAIUS_SHARED_MCP_"
        return cls.model_validate({name.removeprefix(prefix).lower(): value for name, value in os.environ.items() if name.startswith(prefix)})


class Connection:
    """One relay's connection: its MCP session bound to its caller, and what of it is in flight
    (requests either way not answered yet), which decides when it may move."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, store: RuntimeStore) -> None:
        self.reader, self.writer, self.store = reader, writer, store
        self.in_flight: set[str] = set()
        self.moving = False
        #: Its relay keeps the client's session with no connection (`REST`).
        self.rests = False
        self.asked_at = time.monotonic()
        self.inbound: anyio.abc.ObjectSendStream | None = None

    def track(self, body: dict, inbound: bool) -> None:
        """Keep `in_flight` current with one message: a request opens its id on its side, an answer closes it."""
        self.asked_at = time.monotonic()
        if "id" not in body:
            return
        asking = "method" in body
        side = "client" if inbound == asking else "server"  # who asked: a request from the client, an answer to the server
        (self.in_flight.add if asking else self.in_flight.discard)(f"{side}:{json.dumps(body['id'])}")

    def quiet(self) -> bool:
        return not self.in_flight

    def holds(self) -> bool:
        """What a move would lose: its own browser session, or the sandbox display shared with others."""
        own = _auto_session_names.get(self)
        return (own is not None and _sessions.peek(own) is not None) or browser_sandbox._sandbox is not None

    async def hello(self, seconds: float) -> tuple[Caller, Path | None]:
        """Who calls, and the runtime the relay runs from (None from a relay that names none)."""
        raw = await asyncio.wait_for(self.reader.readline(), seconds)
        if not raw:
            raise EOFError  # a look whether this server answers (`SharedServer.follow_active`), not a client
        body = json.loads(raw)
        if body.get("method") != HELLO:
            raise ValueError(f"expected {HELLO}, got {body.get('method')!r}")
        runtime, self.rests = body["params"].get("runtime"), body["params"].get("rests") is True
        return Caller.model_validate(body["params"]), (Path(runtime) if isinstance(runtime, str) and runtime else None)

    async def serve(self, settings: SharedServerSettings) -> None:
        caller, runtime = await self.hello(settings.hello_seconds)
        # Its interpreter stays in that runtime until the client ends, which a relay that never moves (it asks nothing of galaius) would
        # otherwise hide from a prune off Linux. A relay of an older build names none: read from its command line.
        found = Runtime(path=runtime) if runtime is not None else await asyncio.to_thread(self.store.runtime_of, caller.pid)
        if found is not None:
            listed(self.store, found, caller.pid)
        token = CONNECTION.set(self)
        try:
            with caller.bound():
                inbound, self_inbound = anyio.create_memory_object_stream[SessionMessage | Exception](0)
                outbound, self_outbound = anyio.create_memory_object_stream[SessionMessage](0)
                self.inbound = inbound
                async with anyio.create_task_group() as tasks:
                    tasks.start_soon(self._read, inbound)
                    tasks.start_soon(self._write, self_outbound)
                    await mcp._mcp_server.run(self_inbound, outbound, mcp._mcp_server.create_initialization_options())
                    tasks.cancel_scope.cancel()
        finally:
            CONNECTION.reset(token)
            if (own := _auto_session_names.pop(self, None)) is not None:
                await _sessions.close(own)
            self.writer.close()

    async def _read(self, inbound) -> None:
        async with inbound:
            while raw := await self.reader.readline():
                if self.moving:
                    continue  # told to move: what it sends now runs on the next server
                try:
                    message = types.JSONRPCMessage.model_validate_json(raw)
                except ValidationError as error:
                    await inbound.send(error)
                    continue
                self.track(message.model_dump(by_alias=True, exclude_none=True), inbound=True)
                await inbound.send(SessionMessage(message))

    async def _write(self, outbound) -> None:
        async with outbound:
            async for item in outbound:
                body = item.message.model_dump(by_alias=True, exclude_none=True)
                self.track(body, inbound=False)
                self.writer.write(json.dumps(body, separators=(",", ":")).encode() + b"\n")
                await self.writer.drain()

    async def move(self, endpoint: Endpoint) -> None:
        """Tell the relay to move to `endpoint` (`_leave`)."""
        await self._leave(SWITCH, endpoint.dumped())

    async def rest(self, after: float) -> bool:
        """Let go of a relay that keeps its client's session, nothing asked for `after` seconds (`_leave`)."""
        return self.rests and time.monotonic() - self.asked_at >= after and await self._leave(REST, {})

    async def _leave(self, word: str, params: dict) -> bool:
        """Tell the relay `word` and run nothing more of it here: only while it is still quiet and holds nothing, decided
        with no await before `moving` (a request read meanwhile would run twice)."""
        if self.moving or not self.quiet() or self.holds():
            return False
        self.moving = True
        self.writer.write(json.dumps({"jsonrpc": "2.0", "method": word, "params": params}).encode() + b"\n")
        await self.writer.drain()
        await self.inbound.aclose()  # its session ends: nothing it sent later runs here
        return True


class SharedServer:
    """The listening server: its connections, its runtime's place among the installed ones, its idleness."""

    def __init__(self, socket: Path, settings: SharedServerSettings) -> None:
        self.socket, self.settings = socket, settings
        self.connections: set[Connection] = set()
        self.store = RuntimeStore.default()
        self.idle_since = time.monotonic()
        #: The last client that left rests: it connects again when it needs a server.
        self.rested = False
        #: It listens no more (`outgrown`): each connection leaves at its first quiet moment.
        self.retired = False
        self.checker = None
        #: The newer runtime whose server answered: quiet connections move there.
        self.verified: Path | None = None
        #: When each newer runtime's server last did not answer.
        self.refused: dict[Path, float] = {}

    @classmethod
    def main(cls, argv: list[str]) -> None:
        """Started by a relay in its allowlisted environment (`galaius.mcp_relay.STARTER`), it takes its settings and keys
        from the user's config (`UserConfig.apply`), never from a client."""
        UserConfig.apply(portable=False)
        share_malloc_arenas()  # tool calls of every client run in worker threads
        Caller.serve_many()
        Ceiling.keep_shared()  # every editor and agent of the PC holds its tools from this process
        os.chdir(Path.home())
        asyncio.run(cls(Path(argv[0]), SharedServerSettings.from_environment()).run())

    async def run(self) -> None:
        mcp._mcp_server.lifespan = _per_connection  # the server's lifespan runs once, around every connection
        async with _lifespan(mcp):
            Endpoint.private_folder(str(self.socket))
            self.socket.unlink(missing_ok=True)
            listener = await asyncio.start_unix_server(self._accept, path=str(self.socket))
            os.chmod(self.socket, 0o600)
            bound = self.socket.stat().st_ino

            def stop_listening() -> None:
                listener.close()
                with suppress(OSError):
                    if self.socket.stat().st_ino == bound:  # never the socket a newer server bound since
                        self.socket.unlink()

            _log.info("galaius MCP server for %s listening on %s", Runtime.own().label(), self.socket)
            listed(self.store, Runtime.own(), os.getpid())  # as every supervised worker: what garbage collection and the « in use » check read where there is no /proc
            try:
                while not self.done():
                    await asyncio.sleep(self.settings.tick_seconds)
                    self.checker = self.store.check_releases(self.checker, self.settings.check_claim_seconds)
                    await self.move_quiet()
                    if not self.retired and self.outgrown():
                        self.retired = True
                        stop_listening()
                    await self.rest_quiet()
            finally:
                stop_listening()

    def outdated(self) -> bool:
        return self.store.active().path != Runtime.own().path

    def done(self) -> bool:
        if self.connections:
            self.idle_since = time.monotonic()
            return False
        if self.retired or self.outdated():
            patience = self.settings.outdated_seconds
        else:   # a session by name outlives its connection: the next one to name it finds it here
            patience = self.settings.rested_seconds if self.rested and not _sessions.active() else self.settings.idle_seconds
        return time.monotonic() - self.idle_since > patience

    async def follow_active(self) -> Endpoint | None:
        """Where quiet connections move: the active runtime's shared server, once it answers; None while this
        server's runtime is the active one, or the active one has no shared server (an older build) or its
        server does not answer (asked again after `start_seconds`). Its clients then stay here: a server never
        moves the runtime pointer, the upgrade's own checks judge a build."""
        active, now = self.store.active(), time.monotonic()
        site = active.site_packages
        if active.path == Runtime.own().path or site is None or not (site / "galaius" / "server" / "shared.py").is_file():
            return None
        endpoint = SharedEndpoint.of(active)
        if self.verified != active.path:
            if now - self.refused.get(active.path, -self.settings.start_seconds) < self.settings.start_seconds:
                return None
            try:
                await asyncio.to_thread(lambda: endpoint.connect(self.settings.start_seconds).close())
            except OSError as error:
                self.refused[active.path] = now
                _log.warning("the active runtime's MCP server did not answer (%s): clients stay here", error)
                return None
            self.verified = active.path
        return endpoint

    async def move_quiet(self) -> None:
        if not self.connections or (endpoint := await self.follow_active()) is None:
            return  # no client to move: an outdated server simply leaves (`done`)
        for connection in list(self.connections):
            await connection.move(endpoint)

    def outgrown(self) -> bool:
        """Past `retire_mb`, with nothing here another server would be asked for: every client can rest, and no browser session
        is open but the clients' own."""
        if not self.connections or not all(connection.rests for connection in self.connections) or not set(_sessions.active()) <= set(_auto_session_names.values()):
            return False
        try:
            pages = int(Path("/proc/self/statm").read_text().split()[1])
        except (OSError, ValueError, IndexError):   # no `/proc`: such a relay runs on Linux only
            return False
        return pages * os.sysconf("SC_PAGE_SIZE") > self.settings.retire_mb << 20

    async def rest_quiet(self) -> None:
        for connection in list(self.connections):
            self.rested = await connection.rest(0.0 if self.retired else self.settings.rest_seconds) or self.rested

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        connection = Connection(reader, writer, self.store)
        self.connections.add(connection)
        self.rested = False
        try:
            await connection.serve(self.settings)
        except EOFError:
            pass
        except (OSError, ValueError, asyncio.TimeoutError) as error:
            _log.warning("a client connection ended: %s", error)
        finally:
            self.connections.discard(connection)


@asynccontextmanager
async def _per_connection(_server):
    yield {}


if __name__ == "__main__":
    SharedServer.main(sys.argv[1:])
