"""One galaius MCP server per computer: relays (`galaius.mcp_relay`) of different callers share it,
each served as its own caller; a relay outlives its server; a server of an older runtime leaves."""

import asyncio
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import anyio
import pytest

import galaius
import galaius.mcp_relay as relay_module
from galaius.mcp.announcement import GatewayServed, GatewayToolWire, McpAnnouncement
from galaius.mcp.endpoint import SharedEndpoint
from galaius.server.shared import Connection, SharedServer, SharedServerSettings
from tests.support.child_site import isolated_module

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="shared MCP server: Unix sockets")


@pytest.fixture
def tmp_path():
    """A short folder under /tmp: a Unix socket's path holds 104 bytes on macOS, which pytest's own folder there
    (/private/var/folders/…/pytest-of-runner/…) already passes (2026-11-01 runner: « AF_UNIX path too long »). The
    product's own socket (`Endpoint.of`) is ~/.galaius/run/mcp-<16 hex>.sock."""
    with tempfile.TemporaryDirectory(prefix="galaius-", dir="/tmp") as folder:
        yield Path(folder).resolve()


ROOT = Path(__file__).resolve().parents[2]
FRONT = Path(os.environ.get("GALAIUS_FRONT_BIN") or ROOT / "rust" / "target" / "release" / "galaius-front")
PYTHON_RELAY = [sys.executable, "-I", "-S", relay_module.__file__]


@pytest.fixture(params=["python", "native", "served"], autouse=True)
def relay(request, monkeypatch) -> str:
    """Every scene through both relays: the module's own and the native one (`rust/front`, `mcp relay`), and through that one with
    the native server (`mcp serve`) in front of the Python one (`endpoint`)."""
    if request.param != "python":
        if sys.platform != "linux" or not FRONT.is_file():
            pytest.skip("the native front is built apart")
        monkeypatch.setattr(Client, "program", [str(FRONT), "mcp", "relay"])
    return request.param


class Client:
    """An MCP client talking to a relay over its stdio."""

    program = PYTHON_RELAY

    def __init__(self, endpoint: dict, environment: dict, cwd: Path) -> None:
        self.process = subprocess.Popen([*self.program, json.dumps(relay_module.Endpoint.parsed(endpoint).dumped())], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, env={**os.environ, **environment}, cwd=cwd)
        self.next_id = 0

    def send(self, method: str, params: dict | None = None, notify: bool = False) -> int | None:
        body = {"jsonrpc": "2.0", "method": method, **({"params": params} if params is not None else {})}
        if not notify:
            self.next_id += 1
            body["id"] = self.next_id
        self.process.stdin.write((json.dumps(body) + "\n").encode())
        self.process.stdin.flush()
        return body.get("id")

    def answer(self, identifier: int, seconds: float = 90) -> dict:
        deadline = time.time() + seconds
        while time.time() < deadline:
            line = self.process.stdout.readline()
            assert line, self.process.stderr.read().decode()[-2000:]
            body = json.loads(line)
            if body.get("id") == identifier:
                return body
        raise TimeoutError(identifier)

    def call(self, method: str, params: dict | None = None) -> dict:
        return self.answer(self.send(method, params))

    def start(self) -> dict:
        answer = self.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}})
        self.send("notifications/initialized", notify=True)
        return answer

    def tool(self, name: str, **arguments) -> str:
        answer = self.call("tools/call", {"name": name, "arguments": arguments})
        assert "result" in answer, answer
        return answer["result"]["content"][0]["text"]

    def close(self) -> None:
        self.process.stdin.close()
        self.process.wait(15)


@pytest.fixture
def endpoint(tmp_path, monkeypatch, relay):
    monkeypatch.setenv("GALAIUS_AGENTS_DIR", str(tmp_path / "agents"))
    monkeypatch.setenv("GALAIUS_RUNTIMES", str(tmp_path / "runtimes"))
    for name in ("GALAIUS_PARENT_RUN_ID", "GALAIUS_RUN_ID", "GALAIUS_SESSION_ID", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID"):
        monkeypatch.delenv(name, raising=False)
    # A server a relay starts has the user's environment, not PLAYWRIGHT_BROWSERS_PATH: the browser is where this HOME has it, else it
    # downloads one.
    cache = tmp_path / ".cache"
    cache.mkdir(exist_ok=True)
    (cache / "ms-playwright").symlink_to(os.environ["PLAYWRIGHT_BROWSERS_PATH"])
    socket = tmp_path / "s" / "mcp.sock"
    python = {"socket": str(socket), "start": isolated_module("galaius.server.shared", str(socket)), "log": str(tmp_path / "server.log"), "ahead": None}
    if relay == "served":
        native = SharedEndpoint.native_of(relay_module.Endpoint.parsed(python), str(FRONT), FRONT.parent.parent, isolated_module("galaius.mcp.endpoint"),
                                          isolated_module("galaius.mcp.own_browser"))
        yield {**native.dumped(), "start": [str(FRONT), "mcp", "serve", native.start[-1]], "python": python}
    else:
        yield python
    ours, deadline = f"(galaius.server.shared|mcp serve) .*{socket}", time.time() + 10
    subprocess.run(["pkill", "-f", ours], check=False)
    while subprocess.run(["pgrep", "-f", ours], stdout=subprocess.DEVNULL).returncode == 0:   # one still ending writes in the folder being removed
        if time.time() > deadline:
            subprocess.run(["pkill", "-KILL", "-f", ours], check=False)
        time.sleep(0.1)
    if (log := tmp_path / "server.log").exists():
        print(f"the servers of this scene said:\n{log.read_text(errors='replace')[-6000:]}")   # shown by pytest where the scene failed


def serve(endpoint: dict, **environment: str) -> subprocess.Popen:
    """The endpoint's server started here (a relay starts one with the user's environment only), listening."""
    with open(endpoint["log"], "ab") as log:   # where one a relay starts writes too: why it ended is read there
        server = subprocess.Popen(endpoint["start"], stdout=log, stderr=log, env={**os.environ, **environment})
    deadline = time.time() + 60
    while not Path(endpoint["socket"]).exists() and time.time() < deadline:
        time.sleep(0.1)
    return server


def servers(endpoint: dict) -> list[int]:
    found = subprocess.run(["pgrep", "-f", f"galaius.server.shared {endpoint.get('python', endpoint)['socket']}"], capture_output=True, text=True).stdout.split()
    return [int(pid) for pid in found]


def test_two_callers_on_one_server_each_see_their_own_identity(endpoint, tmp_path):
    first = Client(endpoint, {"GALAIUS_PARENT_RUN_ID": "run-a", "GALAIUS_SESSION_ID": "conversation-a"}, tmp_path)
    second = Client(endpoint, {"GALAIUS_PARENT_RUN_ID": "run-b", "GALAIUS_SESSION_ID": "conversation-b"}, Path.home())
    try:
        for client in (first, second):
            assert client.start()["result"]["serverInfo"]["name"] == "galaius"
        assert first.tool("agent_list").startswith("Session conversation-a:")
        assert second.tool("agent_list").startswith("Session conversation-b:")
        assert len(servers(endpoint)) == 1
    finally:
        first.close()
        second.close()


def test_a_server_and_the_relay_connected_to_it_are_listed_as_running_their_runtime(endpoint, tmp_path):
    from galaius.upgrade.store import LiveProcess, Runtime

    client = Client(endpoint, {}, tmp_path)
    try:
        client.start()
        (server,) = servers(endpoint)
        entries = [LiveProcess.model_validate_json(path.read_bytes()) for path in (tmp_path / "runtimes" / "live").glob("*.json")]
        # The relay names its runtime as two folders above its interpreter: `sys.prefix` may read the base Python under `-I -S`.
        assert {entry.pid: entry.runtime for entry in entries} == {server: Runtime.own().path, client.process.pid: Runtime(path=Path(client.program[0]).parent.parent).path}
    finally:
        client.close()


def test_a_server_a_relay_started_is_collected_once_it_leaves(tmp_path):
    """Its parent is the relay: uncollected it stays a zombie, which a liveness probe off Linux reads as running (its runtime stays in use)."""
    log, path = tmp_path / "server.log", tmp_path / "s" / "mcp.sock"
    serves_once = "import os, socket, sys; s = socket.socket(socket.AF_UNIX); s.bind(sys.argv[1]); s.listen(); print(os.getpid(), flush=True); s.accept()"
    started = relay_module.Endpoint(socket=str(path), start=[sys.executable, "-c", serves_once, str(path)], log=str(log))
    started.connect(30).close()  # listening: the connection is accepted, and the server leaves
    pid = int(log.read_text())
    time.sleep(1)
    with pytest.raises(ChildProcessError):  # no child of this process is left to collect: the reaper already did
        os.waitpid(pid, os.WNOHANG)


def test_a_store_folder_that_cannot_be_written_costs_no_client_its_tools(endpoint, tmp_path):
    (tmp_path / "runtimes").mkdir()
    (tmp_path / "runtimes" / "live").write_text("a file where the live folder goes: no process can be listed")
    client = Client(endpoint, {}, tmp_path)
    try:
        assert client.start()["result"]["serverInfo"]["name"] == "galaius"
        assert client.tool("agent_list")
        assert servers(endpoint)  # the server itself went on
    finally:
        client.close()


def test_a_relay_of_an_older_build_that_names_no_runtime_is_listed_from_its_command_line(endpoint, tmp_path):
    """The process is `sleep` started under the store's own path as its program name (a Python venv on a macOS framework build re-execs
    under another path, which would test that build, not the server): what `ps` and `/proc` list is the name it was started as."""
    from galaius.upgrade.store import LiveProcess

    runtime = tmp_path / "runtimes" / "0.0.1-older"
    (runtime / "bin").mkdir(parents=True)
    serve(endpoint)
    relay = subprocess.Popen([str(runtime / "bin" / "python"), "60"], executable=shutil.which("sleep"))
    connection = socket.socket(socket.AF_UNIX)
    try:
        connection.connect(endpoint["socket"])
        connection.sendall(json.dumps({"jsonrpc": "2.0", "method": relay_module.HELLO, "params": {"environment": {}, "cwd": str(tmp_path), "pid": relay.pid}}).encode() + b"\n")
        live = tmp_path / "runtimes" / "live" / f"{relay.pid}.json"
        deadline = time.time() + 30
        while not live.exists() and time.time() < deadline:
            time.sleep(0.1)
        assert LiveProcess.model_validate_json(live.read_bytes()).runtime == runtime.resolve()
    finally:
        connection.close()
        relay.kill()
        relay.wait()


def test_a_relay_whose_server_died_connects_again_and_answers(endpoint, tmp_path, relay):
    client = Client(endpoint, {"GALAIUS_SESSION_ID": "conversation-a"}, tmp_path)
    try:
        client.start()
        (server,) = servers(endpoint)
        os.kill(server, signal.SIGKILL)
        time.sleep(1)  # the relay sees its connection end before the next call
        assert client.tool("agent_list").startswith("Session conversation-a:")  # a new session on a new server
        assert servers(endpoint) and servers(endpoint) != [server]
        said = (tmp_path / "server.log").read_text() if relay == "served" else client.process.stderr.read1().decode()
        assert "connected again" in said
    finally:
        client.close()


@pytest.mark.parametrize("outdated", [True, False])
def test_a_server_with_no_client_leaves_soon_once_another_runtime_is_active(endpoint, tmp_path, monkeypatch, relay, outdated):
    own = FRONT.parent.parent if relay == "served" else Path(sys.prefix)
    active = tmp_path / "runtimes" / "newer" if outdated else own
    if outdated:
        (active / "bin").mkdir(parents=True)
        (active / "bin" / "python").symlink_to(sys.executable)
    (tmp_path / "runtimes").mkdir(mode=0o700, exist_ok=True)
    (tmp_path / "runtimes").chmod(0o700)
    pointer = tmp_path / "runtimes" / "current.json"
    pointer.write_text(json.dumps({"active": str(active)}))
    pointer.chmod(0o600)
    monkeypatch.setenv("GALAIUS_SHARED_MCP_OUTDATED_SECONDS", "1")
    monkeypatch.setenv("GALAIUS_SHARED_MCP_IDLE_SECONDS", "60")
    server = subprocess.Popen(endpoint["start"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        server.wait(25)
    except subprocess.TimeoutExpired:
        pass
    assert server.poll() == (0 if outdated else None)  # left on its own, not crashed
    server.kill()


class FakeServer:
    """A server on a Unix socket that answers one connection by the script it is given."""

    def __init__(self, path: Path, script) -> None:
        import socket as sockets
        import threading
        path.parent.mkdir(parents=True, exist_ok=True)
        self.listener = sockets.socket(sockets.AF_UNIX, sockets.SOCK_STREAM)
        self.listener.bind(str(path))
        self.listener.listen(1)
        self.seen: list[dict] = []
        self.thread = threading.Thread(target=self._serve, args=(script,), daemon=True)
        self.thread.start()

    def _serve(self, script) -> None:
        conn, _ = self.listener.accept()
        with conn, conn.makefile("rwb") as stream:
            def read() -> dict:
                body = json.loads(stream.readline())
                self.seen.append(body)
                return body

            def write(body: dict) -> None:
                stream.write(json.dumps(body).encode() + b"\n")
                stream.flush()
            script(read, write)


def test_a_relay_told_to_switch_replays_the_handshake_and_resends_what_never_ran(tmp_path):
    newer = {"socket": str(tmp_path / "new.sock"), "start": ["false"], "log": str(tmp_path / "log"), "ahead": None}

    def older(read, write):
        assert read()["method"] == relay_module.HELLO
        initialize = read()
        write({"jsonrpc": "2.0", "id": initialize["id"], "result": {"protocolVersion": "2025-06-18", "capabilities": {}, "serverInfo": {"name": "galaius", "version": "old"}}})
        assert read()["method"] == "notifications/initialized"
        read()  # the call: never run here
        write({"jsonrpc": "2.0", "method": relay_module.SWITCH, "params": newer})

    def newest(read, write):
        assert read()["method"] == relay_module.HELLO
        initialize = read()
        assert initialize["id"].startswith(relay_module.PRIVATE)  # the client's handshake, under the relay's own id
        write({"jsonrpc": "2.0", "id": initialize["id"], "result": {"protocolVersion": "2025-06-18", "capabilities": {}, "serverInfo": {"name": "galaius", "version": "new"}}})
        assert read()["method"] == "notifications/initialized"
        call = read()
        write({"jsonrpc": "2.0", "id": call["id"], "result": {"content": [{"type": "text", "text": "ran on the newer server"}]}})

    FakeServer(tmp_path / "old.sock", older)
    FakeServer(tmp_path / "new.sock", newest)
    client = Client({"socket": str(tmp_path / "old.sock"), "start": ["false"], "log": str(tmp_path / "log"), "ahead": None}, {}, tmp_path)
    try:
        assert client.start()["result"]["serverInfo"]["version"] == "old"
        assert client.tool("anything") == "ran on the newer server"
    finally:
        client.close()


def test_a_server_keeps_its_clients_and_the_pointer_when_the_newer_runtimes_server_never_answers(endpoint, tmp_path, monkeypatch):
    broken = tmp_path / "runtimes" / "broken"
    (broken / "bin").mkdir(parents=True)
    (broken / "bin" / "python").write_text("#!/bin/sh\nexit 3\n")
    (broken / "bin" / "python").chmod(0o755)
    shared = broken / "lib" / "python3" / "site-packages" / "galaius" / "server"
    shared.mkdir(parents=True)
    (shared / "shared.py").write_text("")  # a build whose clients share a server
    (tmp_path / "runtimes").chmod(0o700)
    pointer = tmp_path / "runtimes" / "current.json"
    pointer.write_text(json.dumps({"active": str(broken)}))
    pointer.chmod(0o600)
    monkeypatch.setenv("GALAIUS_AGENT_CEILING", "0")
    monkeypatch.setenv("GALAIUS_SHARED_MCP_START_SECONDS", "2")
    server = serve(endpoint)
    client = Client(endpoint, {"GALAIUS_SESSION_ID": "conversation-a"}, tmp_path)
    try:
        client.start()
        time.sleep(5)  # it asked the newer runtime's server, which never answered
        assert json.loads(pointer.read_text())["active"] == str(broken)  # never moved by a server
        assert client.tool("agent_list").startswith("Session conversation-a:")  # its client stays served
    finally:
        client.close()
        server.kill()


def test_a_client_an_older_supervisor_hands_over_keeps_its_session(tmp_path):
    initialize = {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}}
    held = {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "anything", "arguments": {}}}

    def server(read, write):
        assert read()["method"] == relay_module.HELLO
        replayed = read()
        assert replayed["id"].startswith(relay_module.PRIVATE) and replayed["params"] == initialize["params"]
        write({"jsonrpc": "2.0", "id": replayed["id"], "result": {"protocolVersion": "2025-06-18", "capabilities": {}, "serverInfo": {"name": "galaius", "version": "x"}}})
        assert read()["method"] == "notifications/initialized"
        call = read()
        write({"jsonrpc": "2.0", "id": call["id"], "result": {"content": [{"type": "text", "text": "held call ran"}]}})

    FakeServer(tmp_path / "s.sock", server)
    carried = {"initialize": json.dumps(initialize), "initialized": '{"jsonrpc":"2.0","method":"notifications/initialized"}', "client_initialized": True,
               "held": [json.dumps(held)], "from_runtime": str(tmp_path)}
    endpoint = {"socket": str(tmp_path / "s.sock"), "start": ["false"], "log": str(tmp_path / "log"), "ahead": None}
    relay = subprocess.Popen([*Client.program, json.dumps(endpoint), json.dumps(carried)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        answers = []
        while not any(answer.get("id") == 7 for answer in answers):
            answers.append(json.loads(relay.stdout.readline()))
        assert next(answer for answer in answers if answer.get("id") == 7)["result"]["content"][0]["text"] == "held call ran"
        assert not any(answer.get("id") == 0 for answer in answers)  # its client saw its handshake answered long ago
    finally:
        relay.stdin.close()
        relay.wait(10)

def announcement() -> McpAnnouncement:
    announced = McpAnnouncement.installed(Path(galaius.__file__).parents[1])
    if announced is None:   # an editable install: its snapshot read where it is
        announced = McpAnnouncement.read(Path(galaius.__file__).parent / "data" / "mcp_announcement.json").resolved("1.2.3", "1.0")
    return announced


def test_a_relay_wakes_the_server_as_its_client_connects_and_answers_it_meanwhile(endpoint, tmp_path, relay):
    announced = announcement()
    ahead = tmp_path / "ahead.json"
    ahead.write_text(announced.model_dump_json())
    client = Client({**endpoint, "ahead": str(ahead)}, {"GALAIUS_SESSION_ID": "conversation-a"}, tmp_path)
    try:
        assert client.start()["result"]["capabilities"]["tools"]["listChanged"] is True
        listed = client.call("tools/list")["result"]["tools"]
        assert listed == announced.lists["tools/list"]["tools"] and [*listed[0]] == [*announced.lists["tools/list"]["tools"][0]], "in the order it was written"
        if relay != "served":
            assert not Path(endpoint["socket"]).exists(), "answered before a server listens"
            assert client.call("ping")["result"] == {} and not ahead.exists()
        if relay == "native":
            kept = next(line for line in Path(f"/proc/{client.process.pid}/status").read_text().splitlines() if line.startswith("RssAnon"))
            assert int(kept.split()[1]) < 3 * 1024, kept
        deadline = time.time() + 60
        while not Path(endpoint["socket"]).exists() and time.time() < deadline:
            time.sleep(0.1)
        assert len(servers(endpoint)) == (0 if relay == "served" else 1), "with no call asked: the native server listens, the Python one is not needed yet"
        assert client.tool("agent_list").startswith("Session conversation-a:")
    finally:
        client.close()


@pytest.mark.skipif(sys.platform != "linux", reason="a server reads its own size in /proc")
@pytest.mark.parametrize("asked", ["true", "false"])
def test_a_server_grown_too_large_hands_its_clients_to_a_fresh_one_no_call_waits_for(endpoint, tmp_path, monkeypatch, relay, asked):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".galaius").mkdir(exist_ok=True)
    (tmp_path / ".galaius" / "config.env").write_text(f"GALAIUS_NATIVE_MCP_RELAY={asked}\n")
    asked_at = time.time()
    first = serve(endpoint, GALAIUS_SHARED_MCP_RETIRE_MB="1", GALAIUS_SHARED_MCP_START_SECONDS="6", GALAIUS_SHARED_MCP_OUTDATED_SECONDS="1")
    start = time.time() - asked_at   # what a call would wait for a server to start, on this computer as busy as it is now
    client = Client(endpoint, {"GALAIUS_SESSION_ID": "conversation-a"}, tmp_path)
    try:
        client.start()
        assert client.tool("agent_list").startswith("Session conversation-a:")
        (grown,) = servers(endpoint)
        slowest, deadline = 0.0, time.time() + (90 if asked == "true" else 12)
        while grown in servers(endpoint) and time.time() < deadline:
            asking = time.time()
            assert client.tool("agent_list").startswith("Session conversation-a:"), "the same client, whichever server answers"
            slowest = max(slowest, time.time() - asking)
            time.sleep(0.2)
        first.poll()   # collected: a zombie still reads as running
        assert (grown not in servers(endpoint)) is (asked == "true"), "only where the native relay is asked for"
        assert client.tool("agent_list").startswith("Session conversation-a:") and slowest < max(5, start), (slowest, start)
    finally:
        client.close()
        first.kill()


def test_a_server_taking_its_address_leaves_no_moment_without_one(endpoint, tmp_path, relay):
    """A client that finds none there starts one more server; two that start together must not take each other's address either."""
    if relay != "served":
        pytest.skip("the native server alone: forty start in a moment")
    first = serve(endpoint)
    refused, answered, stop = [], [0], threading.Event()

    def look() -> None:
        while not stop.is_set():
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
                try:
                    conn.connect(endpoint["socket"])
                    answered[0] += 1
                except OSError as error:
                    refused.append(repr(error))

    looking = threading.Thread(target=look)
    looking.start()
    others = [subprocess.Popen(endpoint["start"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for _ in range(40)]
    try:
        time.sleep(2)
        ended = [server.poll() for server in (first, *others)]
    finally:
        stop.set()
        looking.join()
        for server in (first, *others):
            server.kill()
            server.wait()
    assert not any(ended), f"some could not listen, their address taken meanwhile: {ended}"   # 0: replaced, and left as no client came
    assert answered[0] and not refused, f"{len(refused)} of {answered[0] + len(refused)} looks found none: {set(refused)}"
    assert [found.name for found in Path(endpoint["socket"]).parent.iterdir()] == [Path(endpoint["socket"]).name], "nothing left beside it"


def test_a_client_leaving_or_not_yet_known_as_the_server_hands_over_costs_the_others_nothing(tmp_path, monkeypatch):
    """The server that every agent's tools come from never ends on one client: 2026-12-29, one that left, then one that had said nothing yet, as the
    handover reached it, ended it with the calls of all the others in it."""
    monkeypatch.setenv("GALAIUS_RUNTIMES", str(tmp_path / "runtimes"))
    server = SharedServer(tmp_path / "mcp.sock", SharedServerSettings())
    server.replaced = True

    async def scene() -> tuple[list[bytes], list[bool]]:
        accepted: asyncio.Queue[Connection] = asyncio.Queue()
        await asyncio.start_unix_server(lambda reader, writer: accepted.put_nowait(Connection(reader, writer, server.store)), path=str(tmp_path / "a.sock"))
        ends, held = [], []
        for _ in range(3):
            ends.append(await asyncio.open_unix_connection(str(tmp_path / "a.sock")))
            held.append(await accepted.get())
        left, unknown, quiet = held
        for known in (left, quiet):
            known.inbound = anyio.create_memory_object_stream(0)[0]
        left.writer.transport.abort()   # its client is gone, its session not ended yet
        await asyncio.sleep(0.05)
        for first in held:   # whichever comes first: `connections` has no order
            server.connections = {first}
            await server.move_quiet()
        for connection in held:
            connection.writer.close()
        return [await end[0].read() for end in ends], [connection.moving for connection in held]

    said, moving = asyncio.run(scene())
    assert json.loads(said[2])["method"] == relay_module.SWITCH and said[1] == b"", "a client whose hello is not read yet is told at a later look"
    assert moving == [True, False, True]


def test_a_look_that_fails_is_said_and_the_server_goes_on(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("GALAIUS_RUNTIMES", str(tmp_path / "runtimes"))
    server = SharedServer(tmp_path / "s" / "mcp.sock", SharedServerSettings(tick_seconds=0.01))
    looks = []

    async def failing() -> None:
        looks.append(1)
        raise RuntimeError("one look failed")

    monkeypatch.setattr(server, "move_quiet", failing)
    monkeypatch.setattr(server, "done", lambda: len(looks) > 2)
    monkeypatch.setattr(type(server.store), "check_releases", lambda store, checker, claim: checker)
    asyncio.run(server.run())
    assert len(looks) > 1 and caplog.text.count("RuntimeError: one look failed") == 1, "said once, not at every look"
    assert not server.socket.exists() and not list(server.socket.parent.iterdir())


def test_a_client_leaving_closes_its_own_browser_session_only(endpoint, tmp_path):
    serve(endpoint, GALAIUS_HEADLESS="true")
    first, second = Client(endpoint, {}, tmp_path), Client(endpoint, {}, tmp_path)
    try:
        for client in (first, second):
            client.start()
            assert "[session: caller-" in client.tool("navigate", url="data:text/html,<p>here</p>")
        both = second.tool("session", action="list")
        assert both.count("caller-") == 2
        first.close()
        deadline = time.time() + 15
        while second.tool("session", action="list").count("caller-") != 1 and time.time() < deadline:
            time.sleep(0.5)
        left = second.tool("session", action="list")
        assert left.count("caller-") == 1 and "(yours)" in left
    finally:
        second.close()


def test_a_relay_refuses_a_socket_folder_another_user_could_open(endpoint, tmp_path):
    folder = Path(endpoint["socket"]).parent
    folder.mkdir(mode=0o755)
    folder.chmod(0o755)
    client = Client(endpoint, {}, tmp_path)
    assert client.process.wait(30) == 1
    assert "not a folder private to this user" in client.process.stderr.read().decode()
    assert not servers(endpoint)


@pytest.mark.parametrize("poisoned", [True, False])
def test_a_runtime_whose_shared_server_cannot_import_is_never_activated(tmp_path, poisoned):
    from galaius.upgrade.store import Runtime, RuntimeStore
    runtime = tmp_path / "runtime"
    (runtime / "bin").mkdir(parents=True)
    poison = "import sys; sys.modules['galaius.server.shared'] = None\n" if poisoned else ""
    (runtime / "bin" / "python").write_text(f'#!/bin/sh\nexec {sys.executable} -I -c "{poison}$3"\n')
    (runtime / "bin" / "python").chmod(0o755)
    with pytest.raises(RuntimeError) as refused:
        RuntimeStore.probe(Runtime(path=runtime))
    # poisoned: its shared server does not import; else every import passed and only the stray source is refused
    assert ("does not import" in str(refused.value) and "galaius.server.shared" in str(refused.value)) == poisoned


@pytest.mark.parametrize(("lent", "answered_ahead"), [(None, True), ("11111111-1111-4111-8111-111111111111", False)])
def test_a_lent_run_s_relay_never_answers_its_tools_ahead(tmp_path, monkeypatch, lent, answered_ahead):
    """Live 2026-12-09: a member's holder was answered the announced list (every run's, without its member's tools) and its
    CLI kept it: « No such tool ». A lent connection waits for its own server's list; its announcement is still consumed."""
    announced = tmp_path / "ahead.json"
    announced.write_text(json.dumps({"tools": []}))
    if lent is None:
        monkeypatch.delenv(relay_module.LENT_RUN, raising=False)
    else:
        monkeypatch.setenv(relay_module.LENT_RUN, lent)
    relay = relay_module.McpRelay(relay_module.Endpoint(socket=str(tmp_path / "s.sock"), start=["false"], log=str(tmp_path / "log"), ahead=str(announced)))
    assert (relay.ahead is not None) == answered_ahead and not announced.exists()


def test_a_run_given_a_tool_is_told_it_by_its_relay_in_its_first_tool_list(endpoint, tmp_path, monkeypatch, relay):
    """What the launcher writes for a relay (`Endpoint.for_client`: `as_served`, in the run's own environment) holds, for a run of
    a role holding a gift, the tools that run was given: its client reads them in its first `tools/list`, answered at once
    like every other list, and keeps them."""
    run, tool = "22222222-2222-4222-8222-222222222222", {"name": "ext__given__find", "description": "Finds.", "inputSchema": {"type": "object", "properties": {}}}
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("GALAIUS_RUN_ID", run)
    monkeypatch.setenv(GatewayServed.ROLE, "director")
    McpAnnouncement.record_gateway(GatewayServed(given_roles=("director",)))
    McpAnnouncement.record_given(run, (GatewayToolWire(**tool),))
    told = announcement().as_served()
    ahead = tmp_path / "ahead.json"
    ahead.write_text(told.model_dump_json())
    client = Client({**endpoint, "ahead": str(ahead)}, {"GALAIUS_SESSION_ID": "conversation-a"}, tmp_path)
    try:
        assert client.start()["result"]["serverInfo"]["name"] == "galaius"
        first = client.call("tools/list")["result"]["tools"]
        assert first[-1] == tool and "agent_list" in [listed["name"] for listed in first]
        if relay == "native":
            assert not Path(endpoint["socket"]).exists(), "answered before a server listens"
    finally:
        client.close()


@pytest.mark.timeout(300)   # it waits for servers to leave, four times over
def test_a_client_that_asked_nothing_for_a_while_costs_no_python_server_until_it_asks_again(endpoint, tmp_path, monkeypatch, relay):
    """The native server leaves the Python one once it holds nothing of the client's; a browser session open there keeps it."""
    if relay != "served":
        pytest.skip("only the native server lets it go")
    for name, seconds in (("REST", "2"), ("RESTED", "1"), ("TICK", "0.2")):
        monkeypatch.setenv(f"GALAIUS_SHARED_MCP_{name}_SECONDS", seconds)
    ahead = tmp_path / "ahead.json"
    ahead.write_text(announcement().model_dump_json())
    client = Client({**endpoint, "ahead": str(ahead)}, {"GALAIUS_SESSION_ID": "conversation-a"}, tmp_path)

    def left(seconds: float) -> bool:
        deadline = time.time() + seconds
        while servers(endpoint) and time.time() < deadline:
            time.sleep(0.2)
        return not servers(endpoint)

    try:
        client.start()
        assert servers(endpoint) == [] and client.call("ping")["result"] == {}
        for _ in range(2):
            assert client.tool("agent_list").startswith("Session conversation-a:") and servers(endpoint)
            assert left(30), "nothing is held there"
        for own, named in (({}, {}), ({"session": "shop"}, {"name": "shop"})):
            client.tool("navigate", url="data:text/html,<p>here</p>", **own)
            client.tool("get_page_state", **own)
            assert not left(8), "a browser session it calls is open there"
            client.call("tools/call", {"name": "session", "arguments": {"action": "close", **named}})
            assert left(30)
    finally:
        client.close()


#: What the native server asks about a caller, answered « no »; answered by a program that fails: it cannot be told.
UNSURE = {"no": ["echo", "null"], "failing": ["false"], "nonsense": ["echo", "{}"], "missing": ["/nowhere/python"]}


def acting(client: Client, *steps: dict, **arguments: str) -> str:
    return client.tool("run_actions", actions=[*steps], **arguments)


@pytest.fixture
def told(endpoint, tmp_path, monkeypatch, relay):
    """The endpoint of the native server for a client that knows its tools: only then does it answer any itself."""
    if relay != "served":
        pytest.skip("only the native server drives a browser itself")
    monkeypatch.setenv("GALAIUS_HEADLESS", "true")

    def told(tools: list[str] | None = None, **server) -> dict:
        ahead = tmp_path / "ahead.json"
        body = announcement().model_dump(mode="json")
        listed = body["lists"]["tools/list"]
        listed["tools"] = [tool for tool in listed["tools"] if tools is None or tool["name"] in tools]
        ahead.write_text(json.dumps(body))
        *start, asked = endpoint["start"]
        return {**endpoint, "start": [*start, json.dumps(json.loads(asked) | server)], "ahead": str(ahead)}

    return told


PAGE = {"type": "navigate", "url": "data:text/html,<title>Kept</title><button onclick=\"this.textContent='gone'\">Go</button><iframe srcdoc=in></iframe>"}


def test_a_page_driven_natively_goes_on_in_the_python_server_with_the_call_it_answers(told, endpoint, tmp_path):
    client = Client(told(), {}, tmp_path)
    try:
        client.start()
        said = acting(client, PAGE, {"type": "evaluate_js", "script": "window.kept = 41; return document.title"}, {"type": "click", "name": "Go"})
        assert "Kept" in said and servers(endpoint) == [], said
        name = said.split("[session: ")[1].split("]")[0]
        assert "Kept" in client.tool("get_page_state") and servers(endpoint)
        after = acting(client, {"type": "evaluate_js", "script": "return [window.kept + 1, document.querySelector('button').textContent, frames.length]"})
        assert f"[session: {name}]" in after and '[42, "gone", 1]' in after.replace("'", '"'), after
        assert f"{name} (yours)" in client.tool("session", action="list")
        assert "closed" in client.tool("session", action="close")
        assert "Kept" in acting(client, PAGE)
    finally:
        client.close()


def test_a_session_closed_natively_opens_again_blank(told, endpoint, tmp_path):
    client = Client(told(), {}, tmp_path)
    try:
        client.start()
        acting(client, PAGE)
        assert "closed" in client.tool("session", action="close")
        assert "about:blank" in acting(client, {"type": "evaluate_js", "script": "return location.href"}) and servers(endpoint) == []
    finally:
        client.close()


def test_a_session_callers_name_is_theirs_together_wherever_it_is_driven(told, endpoint, tmp_path):
    one, other = (Client(told(), {}, tmp_path) for _ in range(2))
    kept = {"type": "evaluate_js", "script": "return window.kept"}
    try:
        one.start()
        assert "[session: shop]" in acting(one, PAGE, {"type": "evaluate_js", "script": "window.kept = 41"}, session="shop")
        assert "  shop — idle" in one.tool("session", action="list")
        other.start()
        assert "41" in acting(other, kept, session="shop")
        one.close()
        assert "41" in acting(other, kept, session="shop") and servers(endpoint) == [], "a caller leaving closes its own session only"
        one = Client(told(), {}, tmp_path)
        one.start()
        assert "Kept" in other.tool("get_page_state", session="shop") and servers(endpoint)
        assert "41" in acting(one, kept, session="shop"), "the other callers' calls follow it to the Python server"
        acting(one, PAGE)
        listed = one.tool("session", action="list")
        assert listed.count("  shop") == 1 and " (yours)" in listed and listed.count("auto-close") == 1, listed
        assert "closed" in one.call("tools/call", {"name": "session", "arguments": {"action": "close", "name": "shop"}})["result"]["content"][0]["text"]
    finally:
        one.close()
        other.close()


def test_a_name_no_session_may_have_is_refused_as_the_python_server_refuses_it(told, endpoint, tmp_path):
    client = Client(told(), {}, tmp_path)
    try:
        client.start()
        for name in ("../up", "nul", "com1.x", ".a", "a" * 65):
            assert "invalid session name" in acting(client, PAGE, session=name), name
    finally:
        client.close()


@pytest.mark.parametrize("answer", UNSURE)
def test_a_caller_the_native_server_may_not_serve_or_cannot_tell_is_the_python_server_s(told, endpoint, tmp_path, answer):
    client = Client(told(browser=UNSURE[answer]), {}, tmp_path)
    try:
        client.start()
        assert "Kept" in acting(client, PAGE, {"type": "evaluate_js", "script": "return document.title"}) and servers(endpoint)
        assert client.tool("session", action="list").count("caller-") == 1
    finally:
        client.close()


def test_a_tool_its_client_was_not_told_of_is_never_answered_natively(told, endpoint, tmp_path):
    client = Client(told(tools=["agent_list"]), {}, tmp_path)
    try:
        client.start()
        acting(client, PAGE)
        assert servers(endpoint)
    finally:
        client.close()


def test_a_call_given_up_stops_and_leaves_the_session_usable(told, endpoint, tmp_path):
    client = Client(told(), {}, tmp_path)
    try:
        client.start()
        acting(client, PAGE)
        long = client.send("tools/call", {"name": "run_actions", "arguments": {"actions": [{"type": "sleep", "duration": 60}]}})
        client.send("notifications/cancelled", {"requestId": long}, notify=True)
        assert client.answer(long, 10)["error"]["message"] == "Request cancelled"
        started = time.time()
        assert "Kept" in acting(client, {"type": "evaluate_js", "script": "return document.title"})
        assert time.time() - started < 30 and servers(endpoint) == []
    finally:
        client.close()


def test_the_coordinator_reads_which_sites_a_run_shows_natively(told, tmp_path, monkeypatch):
    """`core.shown_sites` lends what a run's own pages show, the ones the Python server never saw too."""
    program = f"import sys, subprocess; body = subprocess.run({isolated_module('galaius.mcp.own_browser')!r}, stdin=sys.stdin, capture_output=True, check=True).stdout; " \
              "print(__import__('json').dumps(__import__('json').loads(body) | {'run': 'r1'}))"
    asked = told(browser=[sys.executable, "-c", program])
    client = Client(asked, {}, tmp_path)
    monkeypatch.setattr(SharedEndpoint, "python_of", staticmethod(lambda runtime: relay_module.Endpoint.parsed(asked["python"])))
    from galaius.upgrade.store import Runtime
    monkeypatch.setattr(Runtime, "own", classmethod(lambda cls: None))
    try:
        client.start()
        acting(client, PAGE)
        assert SharedEndpoint.shown_beside("r1") == [PAGE["url"]] and SharedEndpoint.shown_beside("r2") == []
        client.tool("session", action="close")
        assert SharedEndpoint.shown_beside("r1") == []
    finally:
        client.close()


def test_a_client_goes_on_with_the_python_server_once_the_native_one_failed(told, endpoint, tmp_path):
    """Killed under a client, or never able to start: the client is served by the Python one, for as long as it lives."""
    serving = {**told(), "behind": endpoint["python"]}
    first, second = Client(serving, {"GALAIUS_SESSION_ID": "conversation-a"}, tmp_path), None
    try:
        first.start()
        acting(first, PAGE)
        subprocess.run(["pkill", "-KILL", "-f", f"mcp serve .*{endpoint['python']['socket']}"], check=True)
        first.call("tools/call", {"name": "agent_list", "arguments": {}})   # may have been on its way to the one that died: refused then
        assert first.tool("agent_list").startswith("Session conversation-a:") and servers(endpoint)
        assert "Kept" in acting(first, PAGE)
        broken = tmp_path / "ahead.json"
        broken.write_text(announcement().model_dump_json())
        second = Client({**serving, "start": ["false"], "ahead": str(broken), "socket": str(tmp_path / "s" / "none.sock")}, {"GALAIUS_SESSION_ID": "conversation-b"}, tmp_path)
        second.start()
        assert second.tool("agent_list").startswith("Session conversation-b:")
    finally:
        first.close()
        if second is not None:
            second.close()


def test_a_call_longer_than_one_read_reaches_the_server(endpoint, tmp_path):
    """asyncio reads a line of 64 KiB at most by itself: a longer call ended its client's connection."""
    client = Client(endpoint, {"GALAIUS_SESSION_ID": "conversation-a"}, tmp_path)
    try:
        client.start()
        long = client.call("tools/call", {"name": "conversation_search", "arguments": {"query": "x" * 200_000}})
        assert "result" in long, str(long)[:300]
        assert client.tool("agent_list").startswith("Session conversation-a:")
    finally:
        client.close()
