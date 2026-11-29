"""The key of a start: the same words keep it while the start lives (a retry never places two), a start the server ended frees it.
A runner that closes a call without answering is said as one, never a traceback."""
import json
import socket
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import pytest

from galaius_core import PcFleet, PcState, PeerProject, PeerProjects, PeerRefusal
from galaius.machine.peer import words
from galaius.machine.peer.broker import PeerBroker
from galaius.machine.peer.client import PeerClient, PeerError, PeerUnavailable


def keys_of_two_asks(tmp_path: Path, code: str) -> list[str]:
    client, sent = PeerClient(tmp_path / "peer.sock"), []

    def ask(call, seconds=0):
        sent.append(call.key)
        raise PeerError(PeerRefusal(code=code, message=f"refused: {code}"))

    client.ask = ask
    target, project = uuid4(), uuid4()
    for _ in range(2):
        with pytest.raises(PeerError):
            client.start(target, project, "tester", "run the tests")
    return sent


def test_a_start_that_needs_its_owner_is_over_so_the_next_ask_is_a_new_request(tmp_path: Path) -> None:
    first, second = keys_of_two_asks(tmp_path, "needs_owner")
    assert first != second


@pytest.mark.parametrize("code", ["pc_slow", "in_progress", "link_ceiling"])
def test_a_start_that_may_still_run_keeps_its_key(tmp_path: Path, code: str) -> None:
    first, second = keys_of_two_asks(tmp_path, code)
    assert first == second


needs_broker = pytest.mark.skipif(not PeerBroker.available, reason="the local endpoint is built for Linux and macOS (a Windows PC is a target, not a source)")


@contextmanager
def closing_runner(path: Path, said: bytes = b"") -> Iterator[list[dict]]:
    """A runner on `path` that reads each call, says `said` (no whole answer) and closes; yields the calls it read."""
    asked: list[dict] = []
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(str(path))
        server.listen()

        def serve() -> None:
            while True:
                try:
                    link, _ = server.accept()
                except OSError:
                    return
                with link, link.makefile("rb") as call:
                    asked.append(json.loads(call.readline())["call"])
                    link.sendall(said)

        threading.Thread(target=serve, daemon=True).start()
        yield asked


@needs_broker
@pytest.mark.parametrize("said", [b"", b'{"reply": {"answer"'], ids=["nothing", "cut-mid-answer"])
@pytest.mark.parametrize("verb", ["fleet", "start"])
def test_a_runner_that_closes_without_answering_is_said_never_a_traceback(path: Path, said: bytes, verb: str) -> None:
    """2026-11-29 (tester): `machine service restart` during a start raised `KeyError: 'reply'`."""
    with closing_runner(path, said):
        client = PeerClient(path)
        ask = client.fleet if verb == "fleet" else lambda: client.start(uuid4(), uuid4(), "tester", "run the tests")
        with pytest.raises(PeerUnavailable, match="closed the call without an answer") as raised:
            ask()
    assert ("may have gone through: check your other PCs before sending it again" in str(raised.value)) is (verb == "start")


@needs_broker
def test_an_unanswered_start_on_auto_promises_no_safe_retry_since_the_next_may_pick_another_pc(path: Path) -> None:
    """2026-11-29 (tester): the line promised the same command never started a second run; with `--machine auto` it picked
    another PC and sent a new request."""
    project, alpha, beta = PeerProject(id=uuid4(), name="My App"), uuid4(), uuid4()
    client = PeerClient(path)
    client.projects = lambda: PeerProjects(projects=(project,))
    lines = []
    with closing_runner(path) as asked:
        for alpha_free in (2, 0):   # the first start, maybe running there, took its places
            client.fleet = lambda free=alpha_free: PcFleet(pcs=tuple(
                PcState(id=pc, name=name, state="online", dispatchable=True, places_free=places) for pc, name, places in ((alpha, "alpha", free), (beta, "beta", 1))))
            with pytest.raises(PeerUnavailable) as raised:
                words.place(client, "auto", "My App", "run the tests", role=None, path=None, permission=None, provider=None, model=None)
            lines.append(str(raised.value))
    assert [call["target"] for call in asked] == [str(alpha), str(beta)] and asked[0]["key"] != asked[1]["key"]
    assert all(line.endswith("check your other PCs before sending it again") and "never" not in line and "run id" not in line for line in lines)
