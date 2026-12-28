"""Invariant: a news' file the server does not hold yet reaches it by itself (owner 2026-12-25: a 13 MB PDF of a news never opened): sent
again after a cut line and after the process that told it is gone, one sender at a time, over a real request, however slow its reader."""

import http.server
import os
import threading
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import httpx
import pytest

from galaius.account.holdings import AccountHoldings
from galaius.agents import registry as reg
from galaius.host.file_lock import FILE_LOCK
from galaius.host.line import LINE
from galaius.machine.files_up import FilesUp
from galaius.machine.projects.workspace_copy import WorkspaceTransfers

DECK = b"%PDF" + os.urandom(3 * 1024 * 1024)
#: What this computer is linked as while the tests note their files.
LINKED = uuid4()


@pytest.fixture
def server():
    """Takes each PUT slowly (a slow line: `pause` seconds after each piece), refusing the first `refuse` of them; what it holds, by path."""
    held: dict[str, bytes] = {}
    said = SimpleNamespace(held=held, refuse=0, asked=0, pause=0.005, runs={}, too_large=set())

    class Relay(http.server.BaseHTTPRequestHandler):
        def do_PUT(self) -> None:
            said.asked += 1
            left, body = int(self.headers["Content-Length"]) if "Content-Length" in self.headers else None, b""
            if left is None:   # sent piece by piece
                while size := int(self.rfile.readline(), 16):
                    body += self.rfile.read(size)
                    self.rfile.readline()
                    time.sleep(said.pause)
                self.rfile.readline()
            else:
                while len(body) < left:
                    body += self.rfile.read(min(65536, left - len(body)))
                    time.sleep(said.pause)
            asked = urlsplit(self.path)
            key, status = asked.path.rsplit("/", 1)[-1], 204 if said.asked > said.refuse else 429
            if key in said.too_large:
                status = 413
            if status == 204:
                held[key], said.runs[key] = body, parse_qs(asked.query).get("run")
            self.send_response(status)
            self.end_headers()

        def log_message(self, *_args) -> None: ...

    serving = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Relay)
    threading.Thread(target=serving.serve_forever, daemon=True).start()
    said.link = SimpleNamespace(endpoint=lambda path: f"http://127.0.0.1:{serving.server_port}{path}", authorization={}, machine_id=LINKED)
    yield said
    serving.shutdown()


def kept(run_id: str, content: bytes, linked_as: UUID | None = LINKED) -> str:
    key = reg.RunFiles.keep(run_id, content, ".pdf")
    if linked_as is not None:
        reg.RunFiles.hand_over(run_id, key, linked_as)   # as a news does (`NewsFiles.keep`)
    FilesUp.note(run_id, key)
    return key


def owed() -> int:
    return len(list(FilesUp.folder().iterdir()))


def test_what_did_not_go_through_goes_at_a_later_look(server) -> None:
    first, second = kept("run-1", DECK), kept("run-2", b"%PDF two")
    server.refuse = 1
    assert FilesUp.sweep(server.link) == 0 and server.asked == 1 and owed() == 2, "the line is refused to the next one too: tried again later"
    assert FilesUp.sweep(server.link) == 2 and owed() == 0
    assert server.held == {first: DECK, second: b"%PDF two"}
    assert FilesUp.sweep(server.link) == 0 and server.asked == 3, "sent once"


def test_one_file_that_did_not_reach_galaius_stops_no_other(server, monkeypatch) -> None:
    """2026-12-28: of twenty files told at once, one met a cut line and the nineteen after it waited for the next look."""
    cut, *others = [kept(f"run-{number}", b"%PDF " + bytes([number])) for number in range(4)]
    push, cuts = WorkspaceTransfers.push_file, [1]

    def pushed(self, key, source, run):
        if key == cut and cuts:
            cuts.pop()
            raise httpx.ConnectError("no route")
        push(self, key, source, run)
    monkeypatch.setattr(WorkspaceTransfers, "push_file", pushed)
    assert FilesUp.sweep(server.link) == 3 and set(server.held) == set(others) and owed() == 1
    assert FilesUp.sweep(server.link) == 1 and cut in server.held and owed() == 0


def test_a_file_only_made_goes_by_itself_saying_whose_it_is_and_after_those_he_was_told_of(server, monkeypatch) -> None:
    """A file no news names (`create_file`, `keep_file`): nobody waits for it, so it leaves a line paid by the byte alone, and holds back
    nothing he was told of; one he is then told of goes as those do."""
    large, small = (reg.RunFiles.keep("run-1", content, ".pdf") for content in (b"%PDF" + bytes(3000), b"%PDF small"))
    for key in (large, small):
        reg.RunFiles.hand_over("run-1", key, LINKED)
        FilesUp.note("run-1", key, made=True)
    told = kept("run-2", DECK)
    monkeypatch.setattr(LINE, "every", 0)
    monkeypatch.setattr(LINE, "_read", lambda: True)
    assert FilesUp.sweep(server.link) == 1 and list(server.held) == [told] and owed() == 2
    FilesUp.note("run-1", large)
    FilesUp.note("run-1", large, made=True)   # made again since: he still waits for it
    assert FilesUp.sweep(server.link) == 1 and large in server.held and owed() == 1
    monkeypatch.setattr(LINE, "_read", lambda: False)
    assert FilesUp.sweep(server.link) == 1 and server.runs == {told: ["run-2"], large: ["run-1"], small: ["run-1"]} and owed() == 0


def test_a_file_galaius_has_no_room_for_waits_and_stops_no_other(server) -> None:
    film, deck = kept("run-1", b"%PDF film"), kept("run-2", b"%PDF deck")
    server.too_large.add(film)
    assert FilesUp.sweep(server.link) == 1 and set(server.held) == {deck} and owed() == 1
    server.too_large.clear()
    assert FilesUp.sweep(server.link) == 1 and film in server.held and owed() == 0


def test_no_server_keeps_the_note_and_a_file_gone_drops_it(server) -> None:
    key = kept("run-1", DECK)
    nobody = SimpleNamespace(endpoint=lambda path: f"http://127.0.0.1:9{path}", authorization={}, machine_id=LINKED)
    assert FilesUp.sweep(nobody) == 0 and owed() == 1
    assert FilesUp.send("run-1", key, nobody) == "Galaius was not reached"
    reg.RunFiles.path("run-1", key).unlink()
    assert FilesUp.sweep(server.link) == 0 and owed() == 0 and server.asked == 0


def test_one_sender_at_a_time(server) -> None:
    key = kept("run-1", DECK)
    other = os.open(FilesUp.folder() / f"run-1.{key}", os.O_RDWR | getattr(os, "O_BINARY", 0))
    assert FILE_LOCK.try_acquire(other)
    assert FilesUp.send("run-1", key, server.link) == FilesUp.ON_ITS_WAY and FilesUp.sweep(server.link) == 0 and server.asked == 0
    os.close(other)
    assert FilesUp.send("run-1", key, server.link) is None and server.held == {key: DECK}


def test_the_time_limit_is_each_pieces_never_the_whole_files(server) -> None:
    """The whole file takes longer than the limit; no piece of it does, even on a computer that stalls (2026-12-26: a Mac runner held one
    piece past a limit of 0.15 s)."""
    limit, server.pause = 2, 0.05
    key = kept("run-1", DECK)
    started = time.monotonic()
    WorkspaceTransfers(endpoint=server.link.endpoint, headers={}, timeout=limit).push_file(key, reg.RunFiles.path("run-1", key))
    assert time.monotonic() - started > limit and server.held == {key: DECK}
    with pytest.raises(httpx.HTTPError):
        WorkspaceTransfers(endpoint=lambda path: f"http://127.0.0.1:9{path}", headers={}).push_file(key, reg.RunFiles.path("run-1", key))


def test_a_file_owed_by_one_account_goes_up_under_no_other_and_waits_for_its_own(server) -> None:
    """Signed out, its files wait; the next account's go past them; signed in again under a new id, they go."""
    hers, his, hers_again, company = uuid4(), uuid4(), uuid4(), uuid4()
    AccountHoldings().join("https://pc.example", company, hers, "her")
    deck = kept("run-1", b"%PDF hers", hers)
    AccountHoldings().leave()
    AccountHoldings().join("https://pc.example", company, his, "him")
    bill = kept("run-2", b"%PDF his", his)
    server.link.machine_id = his
    assert FilesUp.sweep(server.link) == 1 and server.held == {bill: b"%PDF his"} and owed() == 1, "hers, noted first, holds nothing of his back"
    assert FilesUp.send("run-1", deck, server.link) == FilesUp.ANOTHERS and owed() == 1 and server.asked == 1
    AccountHoldings().leave()
    AccountHoldings().join("https://pc.example", company, hers_again, "her")
    server.link.machine_id = hers_again
    assert FilesUp.sweep(server.link) == 1 and server.held[deck] == b"%PDF hers" and owed() == 0


@pytest.mark.parametrize("why", ["nobody named", "accounts record gone"])
def test_a_file_nobody_is_known_to_owe_is_not_sent(server, why: str) -> None:
    AccountHoldings().join("https://pc.example", uuid4(), LINKED, "her")
    kept("run-1", DECK, None if why == "nobody named" else LINKED)
    if why == "accounts record gone":
        AccountHoldings().path.unlink()
    assert FilesUp.sweep(server.link) == 0 and server.asked == 0 and owed() == 1
