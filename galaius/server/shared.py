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
runs nothing more; this server leaves once none is left. One grown past `retire_mb` hands its clients on the same way, to a fresh
server of its own runtime it starts first (`renew`). Any server leaves after a while with no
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
from galaius.agents.limits.ceiling import Ceiling, contained
from galaius.agents.turns.commands import COMMAND
from galaius.browser.handover import HandedBrowser
from galaius.browser.manager import session_name
from galaius.config.switches import switched
from galaius.config.user import UserConfig
from galaius.mcp.endpoint import SharedEndpoint
from galaius.mcp_relay import HELLO, REST, SWITCH, TAKEN, Endpoint
from galaius.host.processes import SparedMemory
from galaius.server import browser_sandbox
from galaius.server.core import CONNECTION, _auto_session_name, _auto_session_names, _lifespan, _sessions, mcp
from galaius.upgrade.store import Runtime, RuntimeStore

_log = logging.getLogger("galaius.shared")
#: Longest line a client may send: a tool call carrying a report or a page. asyncio's own limit, 64 KiB, ended the connection.
LINE_MAX = 64 << 20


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
    #: Resident megabytes past which a server is replaced by a fresh one, whichever relay its clients came through (each moves as it does to a newer
    #: runtime's): about 180 after its imports; two that had served a day of agents held 750 each, and one 1.07 GB after three hours, of the memory
    #: every agent of the computer shares.
    retire_mb: int = 450
    #: Seconds a server lives at least before it is replaced for its size: what it grew to within minutes of its start its successor grows to as
    #: well (2026-12-30: 2 GB in half a minute, and a server replaced every minute).
    renew_seconds: float = 3600.0
    #: Seconds between two looks at the runtime pointer, the clients and the release schedule.
    tick_seconds: float = 1.0
    #: Seconds a connection from the native server stays with nothing asked and nothing held (`REST`), and how long this server then
    #: stays with no client.
    rest_seconds: float = 60.0
    rested_seconds: float = 15.0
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
        self.inbound: anyio.abc.ObjectSendStream | None = None
        #: Its hello says it may be told to rest (`REST`), and when a message last went either way.
        self.rests, self.heard = False, time.monotonic()
        #: The name of its own browser session, given by the native server, which drives one too (`_mint_session_name` else).
        self.session: str | None = None
        #: One command a native `galaius` asks instead of tools (`galaius.agents.turns.commands`), said in its hello.
        self.command: object = None

    def track(self, body: dict, inbound: bool) -> None:
        """Keep `in_flight` current with one message: a request opens its id on its side, an answer closes it."""
        self.heard = time.monotonic()
        if "id" not in body:
            return
        asking = "method" in body
        side = "client" if inbound == asking else "server"  # who asked: a request from the client, an answer to the server
        (self.in_flight.add if asking else self.in_flight.discard)(f"{side}:{json.dumps(body['id'])}")

    def quiet(self) -> bool:
        return not self.in_flight

    def holds(self) -> bool:
        """What a move would lose: its own browser session, what one closed for want of use opens again with, or the sandbox display
        shared with others."""
        own = _auto_session_names.get(self)
        return (own is not None and _sessions.holds(own)) or browser_sandbox._sandbox is not None

    async def hello(self, seconds: float) -> tuple[Caller, Path | None]:
        """Who calls, and the runtime the relay runs from (None from a relay that names none)."""
        raw = await asyncio.wait_for(self.reader.readline(), seconds)
        if not raw:
            raise EOFError  # a look whether this server answers (`SharedServer.follow_active`), not a client
        body = json.loads(raw)
        if body.get("method") != HELLO:
            raise ValueError(f"expected {HELLO}, got {body.get('method')!r}")
        self.rests = body["params"].get("rests") is True
        self.session = session_name(own) if (own := body["params"].get("session")) else None
        self.command = body["params"].get("command")
        runtime = body["params"].get("runtime")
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
                if self.command is not None:
                    return await self.answer()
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

    async def answer(self) -> None:
        """The command its hello asks (`COMMAND`): `true`, then, once the client says to go on, what it prints as one line; `null` for one this
        server does not take. A client that left first (it may have asked Python instead) has nothing done for it."""
        try:
            asked = COMMAND.validate_python(self.command)
        except ValidationError:
            asked = None
        self.say(b"null" if asked is None else b"true")
        if asked is None or not await self.reader.readline():
            return
        self.in_flight.add("command")   # until all it started is done here
        try:
            await asked.run(lambda printed: self.say(printed.model_dump_json().encode()))
        finally:
            self.in_flight.clear()

    def say(self, line: bytes) -> None:
        self.writer.write(line + b"\n")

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
                body = message.model_dump(by_alias=True, exclude_none=True)
                if body.get("method") == TAKEN and self.session is not None:
                    await self.take(body.get("params") or {})
                    continue
                self.track(body, inbound=True)
                await inbound.send(SessionMessage(message))

    async def take(self, said: dict) -> None:
        """A browser session its client calls, its own or a named one, driven by the native server until now, goes on here."""
        self.heard = time.monotonic()
        try:
            handed = HandedBrowser.model_validate(said)
        except ValidationError as error:
            _log.warning("a browser session was handed over in a form this server does not read: %s", error)
            return
        mine = handed.session == _auto_session_name()
        if not mine and _sessions.holds(handed.session):
            _log.warning("the browser session %s was handed over while one of that name is open here, which goes on", handed.session)
            return
        await _sessions.close(handed.session)
        await _sessions.get(session_name(handed.session)).take(handed)

    async def _write(self, outbound) -> None:
        async with outbound:
            async for item in outbound:
                body = item.message.model_dump(by_alias=True, exclude_none=True)
                self.track(body, inbound=False)
                self.writer.write(json.dumps(body, separators=(",", ":")).encode() + b"\n")
                await self.writer.drain()

    async def move(self, endpoint: Endpoint | None) -> None:
        """Tell the relay to move to `endpoint` (None: to rest) and run nothing more of it here: only while it is still quiet
        and holds nothing, decided with no await before `moving` (a request read meanwhile would run twice). One whose hello is not
        read yet, or that asks a command, has no session to end: it is told at a later look, if it is still here."""
        if self.moving or self.inbound is None or not self.quiet() or self.holds():
            return
        self.moving = True
        said = {"method": REST} if endpoint is None else {"method": SWITCH, "params": endpoint.dumped()}
        self.writer.write(json.dumps({"jsonrpc": "2.0", **said}).encode() + b"\n")
        with suppress(OSError):   # its client has just left: `serve` ends it, and the others here never knew
            await self.writer.drain()
        await self.inbound.aclose()  # its session ends: nothing it sent later runs here


class SharedServer:
    """The listening server: its connections, its runtime's place among the installed ones, its idleness."""

    def __init__(self, socket: Path, settings: SharedServerSettings) -> None:
        self.socket, self.settings = socket, settings
        self.connections: set[Connection] = set()
        self.store = RuntimeStore.default()
        self.idle_since = time.monotonic()
        #: Another server of this runtime listens in its place (`renew`): each client moves there at its first quiet moment.
        self.replaced = False
        #: When it last started one, or itself started.
        self.renewed_at = time.monotonic()
        self.checker = None
        #: The newer runtime whose server answered, and where: quiet connections move there.
        self.verified: tuple[Path, Endpoint] | None = None
        #: Its last client came from the native server, which starts another at the first need.
        self.rested = False
        #: When each newer runtime's server last did not answer.
        self.refused: dict[Path, float] = {}

    @classmethod
    def main(cls, argv: list[str]) -> None:
        """Started by a relay in its allowlisted environment (`galaius.mcp_relay.STARTER`), it takes its settings and keys
        from the user's config (`UserConfig.apply`), never from a client."""
        UserConfig.apply(portable=False)
        SparedMemory.keep()  # tool calls of every client run in worker threads
        Caller.serve_many()
        Ceiling.keep_shared()  # every editor and agent of the PC holds its tools from this process
        os.chdir(Path.home())
        asyncio.run(cls(Path(argv[0]), SharedServerSettings.from_environment()).run())

    async def run(self) -> None:
        mcp._mcp_server.lifespan = _per_connection  # the server's lifespan runs once, around every connection
        async with _lifespan(mcp):
            listener, bound = await self.listen()
            _log.info("galaius MCP server for %s listening on %s", Runtime.own().label(), self.socket)
            listed(self.store, Runtime.own(), os.getpid())  # as every supervised worker: what garbage collection and the « in use » check read where there is no /proc
            failed: str | None = None
            try:
                while not self.done():
                    await asyncio.sleep(self.settings.tick_seconds)
                    try:
                        await self.look(listener, bound)
                        failed = None
                    except Exception as error:   # every agent's tools are served here: a look that fails is tried again at the next
                        if failed != (failed := repr(error)):
                            _log.exception("a look at the clients and the runtimes failed")
            finally:
                listener.close()
                if self.listening() == bound:  # never the socket a newer server bound since
                    with suppress(OSError):
                        self.socket.unlink()

    async def listen(self) -> tuple[asyncio.Server, int]:
        """Listen on the socket; the listener, and the socket's file as `listening` tells it. Bound beside, then named in one step: another
        server's socket is replaced with no moment when a client finds none, nor two servers starting together each taking the other's."""
        Endpoint.private_folder(str(self.socket))
        beside = self.socket.with_name(f".{os.getpid()}")   # shorter than the name it gets: a socket's path has a length limit
        beside.unlink(missing_ok=True)
        listener = await asyncio.start_unix_server(self._accept, path=str(beside), limit=LINE_MAX)
        os.chmod(beside, 0o600)
        bound = beside.stat().st_ino
        beside.replace(self.socket)
        return listener, bound

    def listening(self) -> int | None:
        """The file of the socket clients find now; None where there is none."""
        try:
            return self.socket.stat().st_ino
        except FileNotFoundError:
            return None

    async def look(self, listener: asyncio.Server, bound: int) -> None:
        """What it does every `tick_seconds`: releases, whether another server took its place or should, and the clients to move."""
        self.checker = self.store.check_releases(self.checker, self.settings.check_claim_seconds)
        if not self.replaced:
            if self.listening() not in (None, bound):
                self.replaced = True
                listener.close()
            elif self.outgrown():
                self.renew()
        await self.move_quiet()

    def outdated(self) -> bool:
        return self.store.active().path != Runtime.own().path

    def done(self) -> bool:
        if self.connections:
            self.idle_since = time.monotonic()
            return False
        waits = self.settings
        rested = self.rested and not _sessions.active()   # a session its callers named outlives their connections
        return time.monotonic() - self.idle_since > (waits.outdated_seconds if self.replaced or self.outdated() else waits.rested_seconds if rested else waits.idle_seconds)

    async def follow_active(self) -> Endpoint | None:
        """Where quiet connections move: the active runtime's shared server, once it answers; None while this
        server's runtime is the active one, or the active one has no shared server (an older build) or its
        server does not answer (asked again after `start_seconds`). Its clients then stay here: a server never
        moves the runtime pointer, the upgrade's own checks judge a build."""
        active, now = self.store.active(), time.monotonic()
        if active.path == Runtime.own().path or now - self.refused.get(active.path, -self.settings.start_seconds) < self.settings.start_seconds:
            return None
        if self.verified is None or self.verified[0] != active.path:
            try:
                endpoint = await asyncio.to_thread(SharedEndpoint.active_elsewhere, self.store, self.settings.start_seconds, switched("native_mcp_relay"))
            except OSError as error:
                self.refused[active.path] = now
                _log.warning("the active runtime's MCP server did not answer (%s): clients stay here", error)
                return None
            if endpoint is None:
                return None
            self.verified = active.path, endpoint
        return self.verified[1]

    async def move_quiet(self) -> None:
        for connection in list(self.connections):
            if connection.rests and time.monotonic() - connection.heard > self.settings.rest_seconds:
                await connection.move(None)
        if not self.connections or (endpoint := await self.follow_active() or (self.own_endpoint() if self.replaced else None)) is None:
            return  # no client to move: an outdated server simply leaves (`done`)
        for connection in list(self.connections):
            await connection.move(endpoint)

    def own_endpoint(self) -> Endpoint:
        """Where this server's own runtime listens, started as this process was."""
        return Endpoint(socket=str(self.socket), start=contained(list(sys.orig_argv), shared=True), log=SharedEndpoint.python_of(Runtime.own()).log)

    def outgrown(self) -> bool:
        """Past `retire_mb`, `renew_seconds` after it started (or last tried), with nothing here a new client would ask a fresh server for: no
        browser session open but the clients' own, no sandbox display."""
        if time.monotonic() - self.renewed_at < self.settings.renew_seconds:
            return False
        try:
            pages = int(Path("/proc/self/statm").read_text().split()[1])
        except (OSError, ValueError, IndexError):   # no `/proc` (not Linux): it keeps what it grew to
            return False
        return (pages * os.sysconf("SC_PAGE_SIZE") > self.settings.retire_mb << 20
                and browser_sandbox._sandbox is None and set(_sessions.active()) <= set(_auto_session_names.values()))

    def renew(self) -> None:
        """Start a fresh server beside this one, which serves until that one has taken its socket (`replaced`): no client ever
        waits for it to start. One that never does is tried again after `renew_seconds`."""
        self.renewed_at = time.monotonic()
        try:
            self.own_endpoint().started()
        except OSError as error:
            _log.warning("a fresh server could not be started: %s", error)

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        connection = Connection(reader, writer, self.store)
        self.connections.add(connection)
        try:
            await connection.serve(self.settings)
        except EOFError:
            pass
        except (OSError, ValueError, asyncio.TimeoutError) as error:
            _log.warning("a client connection ended: %s", error)
        finally:
            self.connections.discard(connection)
            self.rested = connection.rests


@asynccontextmanager
async def _per_connection(_server):
    yield {}


if __name__ == "__main__":
    SharedServer.main(sys.argv[1:])
