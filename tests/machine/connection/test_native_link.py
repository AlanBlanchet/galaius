"""This computer's link held by the native program (`rust/front/src/link`), its runner behind it: a real server, a real runner process."""

import asyncio
import json
import os
import signal
import sys
from pathlib import Path
from uuid import UUID

import certifi
import pytest
import websockets
from pydantic import SecretStr
from websockets.asyncio.server import serve

from galaius.host.private_files import PRIVATE_FILES
from galaius.machine.connection.link.behind import ASIDE_SECONDS, LinkMark, NativeLink
from galaius.machine.connection.config import MachineConfig

FRONT = Path(__file__).resolve().parents[3] / "rust" / "target" / "release" / "galaius-front"
native = pytest.mark.skipif(not FRONT.exists(), reason="the native program is not built here")


class Server:
    """What the link talks to: every connection's words, its beats, and a word of its own at will."""

    def __init__(self) -> None:
        self.connections: list[tuple[websockets.ServerConnection, list[dict]]] = []
        self.beats, self.status = 0, 0

    async def answer(self, connection, request):
        return connection.respond(self.status, "") if self.status else None

    async def beat(self, reader, writer) -> None:
        """Plain HTTP, which the websocket's own server does not take a POST over."""
        while (head := await reader.readline()):
            while (line := await reader.readline()).strip():
                assert not line.lower().startswith(b"authorization:") or b"Bearer iwm_" in line
            self.beats += head.startswith(b"POST /v1/machine-channel/beat ")
            writer.write(b"HTTP/1.1 204 No Content\r\n\r\n")
        writer.close()

    async def __call__(self, socket) -> None:
        said: list[dict] = []
        self.connections.append((socket, said))
        async for text in socket:
            said.append(json.loads(text))

    def said(self, kind: str, connection: int = -1) -> list[dict]:
        return [word for word in self.connections[connection][1] if word["type"] == kind] if self.connections else []


async def until(met, seconds: float = 60) -> None:
    async with asyncio.timeout(seconds):
        while not met():
            await asyncio.sleep(0.05)


#: Stands for the runner: it uses the native link as `MachineRunner._connect` does, and does what the server's `do` says.
RUNNER = '''
import asyncio, json, os, sys
from pathlib import Path
from galaius_core import AGENT_IMAGES_WIRE
import websockets
from galaius.host.private_files import PRIVATE_FILES
from galaius.machine.connection.link.behind import Behind, LinkGone, TokenRefused
from galaius.machine.connection.config import MachineConfig
from galaius.machine.peer.seal import INSTANCE

async def main():
    link = Behind.current(AGENT_IMAGES_WIRE)
    assert os.read(0, 1) == b""
    config, endpoint = MachineConfig.model_validate_json(Path(sys.argv[1]).read_text()), sys.argv[2]
    async def unreachable(why): Path(sys.argv[1] + ".unreachable").write_text(why)
    link.unreachable = unreachable
    while True:
        try:
            async with link.opened(config, endpoint, every=0.2, open_within=5) as socket:
                if not socket.greeted:
                    await socket.send(json.dumps({"type": "hello", "pid": os.getpid(), "instance": str(INSTANCE), "restarted": socket.restarted}))
                await (await socket.ping())
                await socket.send(json.dumps({"type": "ponged", "pid": os.getpid()}))
                async for text in socket:
                    word = json.loads(text)
                    if word.get("do") == "die": os._exit(9)
                    if word.get("do") == "leave": break
                    if word.get("do") == "end": return
                    await socket.send(json.dumps({"type": "agent_answer", "result": {"request_id": word["request"]["id"], "heard": len(text)}}))
        except TokenRefused:
            Path(sys.argv[1] + ".refused").touch()
            return
        except websockets.ConnectionClosed:
            pass

try: asyncio.run(main())
except LinkGone: sys.exit(1)
'''


@pytest.fixture
async def link(tmp_path):
    """The native link to a server here, its runner behind it: (the server, the link's process, the machine file)."""
    server = Server()
    beats = await asyncio.start_server(server.beat, "127.0.0.1", 0)
    async with serve(server, "127.0.0.1", 0, process_request=server.answer, max_size=None) as listening:
        address = f"127.0.0.1:{listening.sockets[0].getsockname()[1]}"
        config = MachineConfig(server_url=f"http://127.0.0.1:{beats.sockets[0].getsockname()[1]}", workspace_id=UUID(int=1), machine_id=UUID(int=2), token=SecretStr("iwm_" + "x" * 48),
                               permission_ceiling="read_only", working_directory=tmp_path)
        machine = tmp_path / "machine.json"
        machine.write_text(json.dumps({**config.model_dump(mode="json"), "token": config.token.get_secret_value()}))
        (tmp_path / "mark").touch()
        asked = NativeLink(worker=[sys.executable, "-c", RUNNER, str(machine), f"ws://{address}/v1/machine-channel"], paused=tmp_path / "paused", mark=tmp_path / "mark",
                           trust=Path(certifi.where()))
        process = await asyncio.create_subprocess_exec(str(FRONT), "machine", "link", asked.model_dump_json(), stdin=asyncio.subprocess.DEVNULL,
                                                       env={**os.environ, "HOME": str(tmp_path)})
        try:
            yield server, process, tmp_path
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()
            beats.close()


def request(identifier: str, **more) -> str:
    return json.dumps({"type": "agent_request", "request": {"id": identifier}, **more})


@native
@pytest.mark.asyncio
async def test_the_native_link_carries_every_word_and_beats_by_itself(link):
    server, process, folder = link
    await until(lambda: server.said("ponged"))
    assert server.connections[0][1][0]["type"] == "hello", "nothing goes out before the hello"
    assert server.connections[0][0].request.headers["Authorization"] == "Bearer iwm_" + "x" * 48
    large = request("large", padding="é" * 2_900_000)   # near the largest there is
    await server.connections[0][0].send(large)
    await until(lambda: server.said("agent_answer"))
    assert server.said("agent_answer")[0]["result"] == {"request_id": "large", "heard": len(large)}
    await until(lambda: server.beats >= 3)
    process.send_signal(signal.SIGTERM)
    assert await asyncio.wait_for(process.wait(), 20) == 0 and server.said("leaving") == [{"type": "leaving", "why": "stopping"}]
    assert not (folder / "mark").exists(), "it ended in order"


@native
@pytest.mark.asyncio
async def test_a_runner_that_dies_costs_the_connection_only_what_it_was_asked(link):
    server, process, folder = link
    await until(lambda: server.said("ponged"))
    first = server.said("hello")[0]
    await server.connections[0][0].send(json.dumps({"do": "die"}))
    await until(lambda: len(server.said("ponged")) == 2)
    assert len(server.connections) == 1 and len(server.said("hello")) == 1 and server.said("ponged")[1]["pid"] != first["pid"]
    await server.connections[0][0].send(request("kept"))
    await until(lambda: server.said("agent_answer"))
    await server.connections[0][0].send(request("lost", do="die"))   # asked, never answered: the server hears its end, and asks again
    await until(lambda: len(server.connections) == 2 and server.said("ponged"))
    assert server.said("hello")[0]["instance"] == first["instance"], "one link, whichever runner speaks"


@native
@pytest.mark.asyncio
async def test_a_connection_that_ends_is_made_again_for_the_same_runner(link):
    server, process, folder = link
    await until(lambda: server.said("ponged"))
    pid = server.said("hello")[0]["pid"]
    await server.connections[0][0].close(1012, "restarting")
    await until(lambda: len(server.connections) == 2 and server.said("ponged"))
    assert (server.said("hello")[0]["pid"], server.said("hello")[0]["restarted"]) == (pid, True)
    await server.connections[1][0].send(json.dumps({"do": "leave"}))   # a new enrollment, a swapped token
    await until(lambda: len(server.connections) == 3 and server.said("ponged"))
    (folder / "paused").touch()
    await until(lambda: server.connections[2][0].close_code is not None)
    await asyncio.sleep(3)
    assert len(server.connections) == 3
    (folder / "paused").unlink()
    await until(lambda: len(server.connections) == 4 and server.said("ponged"))
    await server.connections[3][0].send(json.dumps({"do": "end"}))
    assert await asyncio.wait_for(process.wait(), 20) == 0


@native
@pytest.mark.asyncio
async def test_a_refused_token_ends_it_and_a_server_away_does_not(link):
    server, process, folder = link
    await until(lambda: server.said("ponged"))
    server.status = 500
    await server.connections[0][0].close(1011, "")
    await until(lambda: (folder / "machine.json.unreachable").exists())
    assert "HTTP 500" in (folder / "machine.json.unreachable").read_text() and process.returncode is None
    server.status = 401
    assert await asyncio.wait_for(process.wait(), 90) == 0 and (folder / "machine.json.refused").exists()


@native
@pytest.mark.asyncio
async def test_a_runner_never_outlives_a_link_that_is_killed(link):
    server, process, folder = link
    await until(lambda: server.said("ponged"))
    pid = server.said("hello")[0]["pid"]
    process.kill()
    await process.wait()
    await until(lambda: not Path(f"/proc/{pid}").exists() or "zombie" in Path(f"/proc/{pid}/status").read_text())
    assert (folder / "mark").exists(), "its death is told to the next start"


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the native link runs on Linux only")
def test_a_link_that_died_is_left_aside_for_an_hour_and_one_cut_by_a_restart_is_not(tmp_path):
    mark = tmp_path / "mark"
    assert not LinkMark.aside(mark), "never tried"
    PRIVATE_FILES.write_text(mark, LinkMark(boot="another start of this computer").model_dump_json())
    assert not LinkMark.aside(mark)
    PRIVATE_FILES.write_text(mark, LinkMark(boot=LinkMark.this_boot()).model_dump_json())
    assert LinkMark.aside(mark) and LinkMark.aside(mark)
    left = LinkMark.model_validate_json(mark.read_text())
    PRIVATE_FILES.write_text(mark, left.model_copy(update={"failed_at": left.failed_at - ASIDE_SECONDS}).model_dump_json())
    assert not LinkMark.aside(mark)
    PRIVATE_FILES.write_text(mark, "{")
    assert LinkMark.aside(mark), "unreadable: the link goes on as it did before"
