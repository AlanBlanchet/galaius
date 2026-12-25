"""A PC's beats go out on their own thread (`Beats`): its loop held and its pools full, as on a loaded PC (2026-12-07: the loop answered
nothing for 5-163 s while on, the PC read offline 26 times in 2 h), the server still hears one every `every` s."""

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from galaius.machine.connection import transport
from galaius.machine.connection.link.beats import Beats
from galaius.machine.connection.config import MachineConfig


@pytest.fixture
def server():
    heard: list[tuple[float, str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            heard.append((time.monotonic(), self.path, self.headers.get("Authorization", "")))
            self.send_response(204)
            self.end_headers()

        def log_message(self, *_):
            pass

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    yield http.server_address[1], heard
    http.shutdown()


async def test_beats_keep_time_while_the_loop_is_held_and_every_pool_is_full(tmp_path, server, monkeypatch):
    port, heard = server
    config = MachineConfig(server_url=f"http://127.0.0.1:{port}", workspace_id="00000000-0000-0000-0000-000000000001",
                           machine_id="00000000-0000-0000-0000-000000000002", token="t" * 40, permission_ceiling="read_only", working_directory=tmp_path)
    monkeypatch.setattr(Beats, "every", 0.2)
    released = threading.Event()
    loop = asyncio.get_running_loop()
    shared = ThreadPoolExecutor(max_workers=2)
    loop.set_default_executor(shared)
    held = [loop.run_in_executor(pool, released.wait, 10) for pool in (shared, shared, *[transport.LINK_THREADS] * transport.LINK_THREADS._max_workers)]
    try:
        with Beats(config) as beats:
            assert beats.said() == {"every": 0.2}
            started = time.monotonic()
            time.sleep(2.0)                         # the loop answers nothing, both pools are full
            during = [at for at, *_ in heard if at >= started]
        time.sleep(0.5)
        assert len(during) >= 7, heard
        assert max(b - a for a, b in zip([started, *during], during)) < 0.6, during
        assert {(path, auth) for _, path, auth in heard} == {("/v1/machine-channel/beat", "Bearer " + "t" * 40)}
        ended = len(heard)
        time.sleep(0.6)
        assert len(heard) == ended                  # the link's end ends them
    finally:
        released.set()
        await asyncio.gather(*held)
        shared.shutdown()


def test_a_beat_that_raises_anything_never_ends_the_beats(tmp_path, server, monkeypatch):
    """A Windows lab PC beat no more from the second its loop came back from a 60 s hold, its link alive (2026-12-17): its beat thread
    must outlive whatever one post raises."""
    import httpx
    port, heard = server
    config = MachineConfig(server_url=f"http://127.0.0.1:{port}", workspace_id="00000000-0000-0000-0000-000000000001",
                           machine_id="00000000-0000-0000-0000-000000000002", token="t" * 40, permission_ceiling="read_only", working_directory=tmp_path)
    monkeypatch.setattr(Beats, "every", 0.2)
    post, raised = httpx.Client.post, []

    def flaky(self, *args, **kwargs):
        if len(raised) < 2:
            raised.append(1)
            raise (RuntimeError if raised == [1] else ValueError)("not an HTTP error")
        return post(self, *args, **kwargs)

    monkeypatch.setattr(httpx.Client, "post", flaky)
    with Beats(config):
        deadline = time.monotonic() + 20
        while len(heard) < 5 and time.monotonic() < deadline:     # a slow runner makes its clients slowly
            time.sleep(0.1)
    assert len(raised) == 2 and len(heard) >= 5, (raised, heard)
