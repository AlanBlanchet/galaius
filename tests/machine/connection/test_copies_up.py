"""Invariant: a conversation's copy cut half-way goes on where it stopped, sent whole once, as soon as its computer is back (2026-12-25: a
client update cut one of 35 MB; its server waited an hour, and its packed file stayed), over real requests and a real process killed."""

import hashlib
import http.server
import io
import json
import lzma
import os
import signal
import subprocess
import sys
import tarfile
import threading
import time
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from galaius_core import WORKSPACE_TRANSFER_PART, CopySince, FileStart, PackGrowth, RunPack

from galaius.host.line import LINE
from galaius.machine.copies_up import CopiesUp, CopyNote
from galaius.machine.projects.workspace_copy import WorkspaceTransfers

MACHINE = UUID(int=7)
#: Incompressible: three parts once packed.
SAID = os.urandom(2 * WORKSPACE_TRANSFER_PART + 4096)
#: The sender as its own process, which the test kills.
SENDER = """
import sys
from pathlib import Path
from uuid import UUID
from galaius.host.line import LINE
from galaius.machine.copies_up import CopiesUp
from galaius.machine.projects.workspace_copy import WorkspaceTransfers
LINE._read = None
server, transfer, said = sys.argv[1:]
body = Path(said).read_bytes()
CopiesUp(transfers=WorkspaceTransfers(endpoint=lambda path: server + path, headers={}), machine=UUID(int=7)).send(UUID(transfer), [("run/a.jsonl", body, len(body))])
"""


@pytest.fixture
def server():
    """The server's side of a transfer: each part kept once its digest holds, the end checked whole. `status` answers in its place when set;
    part `holds` is taken only once `free` is set."""
    said = SimpleNamespace(parts={}, puts=Counter(), ended=[], status=None, holds=None, reached=threading.Event(), free=threading.Event())

    class Relay(http.server.BaseHTTPRequestHandler):
        def _answer(self, status: int) -> None:
            self.send_response(said.status or status)
            self.send_header("content-length", "0")
            self.end_headers()

        def do_PUT(self) -> None:
            body, index = self.rfile.read(int(self.headers["content-length"])), int(self.path.rsplit("/", 1)[1])
            said.puts[index] += 1
            if index == said.holds and not said.free.is_set():
                said.reached.set()
                said.free.wait(30)
                return
            if said.status is None:
                assert hashlib.sha256(body).hexdigest() == self.headers["x-galaius-digest"]
                said.parts[index] = body
            self._answer(204)

        def do_POST(self) -> None:
            outcome = json.loads(self.rfile.read(int(self.headers["content-length"])))["outcome"]
            if said.status is None:
                said.ended.append(outcome)
            self._answer(204)

        def log_message(self, *_args) -> None: ...

    serving = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Relay)
    threading.Thread(target=serving.serve_forever, daemon=True).start()
    said.address = f"http://127.0.0.1:{serving.server_port}"
    said.whole = lambda: b"".join(said.parts[index] for index in sorted(said.parts))
    yield said
    said.free.set()
    serving.shutdown()


@pytest.fixture(autouse=True)
def alone(tmp_path, monkeypatch):
    """No wait between two tries, and a folder of its own on Windows too, whose data folder does not follow the home folder."""
    monkeypatch.setattr(WorkspaceTransfers, "WAITS", ())
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "AppData" / "Local"))


def copies(server, machine: UUID = MACHINE) -> CopiesUp:
    return CopiesUp(transfers=WorkspaceTransfers(endpoint=lambda path: server.address + path, headers={}), machine=machine)


def left() -> list[str]:
    return sorted(path.name for path in CopiesUp.folder().iterdir())


def aged(*paths: Path) -> None:
    for path in paths:
        os.utime(path, (time.time() - CopiesUp.LAPSES - 60,) * 2)


@pytest.mark.skipif(sys.platform == "win32", reason="killed by a POSIX signal")
def test_a_copy_cut_with_its_process_goes_on_from_the_part_it_stopped_at(server, tmp_path) -> None:
    transfer, body = uuid4(), tmp_path / "said"
    body.write_bytes(SAID)
    server.holds = 1
    sender = subprocess.Popen([sys.executable, "-c", SENDER, server.address, str(transfer), str(body)])
    try:
        assert server.reached.wait(60), "the second part never came"
        copies(server).sweep()
        assert server.puts == {0: 1, 1: 1}, "its sender is alive: no other sends beside it"
    finally:
        sender.send_signal(signal.SIGKILL)
        sender.wait()
    assert left() == [f"{transfer}.run.send.json", f"{transfer}.run.send.tar.gz"] and not server.ended
    packed = CopiesUp.packed(transfer).read_bytes()
    server.free.set()
    copies(server).sweep()
    assert server.puts[0] == 1, "what the server had is not sent again"
    (ended,) = server.ended
    assert server.whole() == packed and (ended["digest"], ended["size"], ended["files"]) == (hashlib.sha256(packed).hexdigest(), len(packed), 1)
    assert left() == []
    copies(server).sweep()
    assert len(server.ended) == 1


def test_a_copy_its_server_could_not_take_waits_and_goes_on(server) -> None:
    transfer = uuid4()
    server.status = 503
    copies(server).send(transfer, [("run/a.jsonl", b"said", 4)])
    assert len(left()) == 2 and not server.ended
    server.status = None
    copies(server).sweep()
    assert len(server.ended) == 1 and server.whole() and left() == []


@pytest.mark.parametrize(("files", "packed"), [(None, True), (None, False), (1, False)])
def test_a_copy_cut_while_it_was_packed_is_said_failed_at_once(server, files, packed) -> None:
    transfer = uuid4()
    CopiesUp.folder().mkdir(parents=True)
    with CopiesUp.note(transfer).open("x+b") as held:
        CopyNote(machine=MACHINE, files=files).write(held)
    if packed:
        CopiesUp.packed(transfer).write_bytes(b"half")
    copies(server).sweep()
    assert [ended["code"] for ended in server.ended] == ["interrupted"] and not server.parts and left() == []


def test_a_copy_its_server_waits_for_no_more_goes(server) -> None:
    server.status = 404
    transfer = uuid4()
    copies(server).send(transfer, [("run/a.jsonl", b"said", 4)])
    assert left() == [] and server.puts == {0: 1}


def test_only_what_this_program_packed_and_nobody_waits_for_goes(server, tmp_path) -> None:
    folder = CopiesUp.folder()
    folder.mkdir(parents=True)
    old, fresh, theirs, linked, starting = (uuid4() for _ in range(5))
    kept = [CopiesUp.packed(fresh), folder / f"{old}.send.tar.gz", folder / f"{old}.run.tar.gz", folder / "notes.run.send.tar.gz", folder / f"{str(old).upper()}.run.send.tar.gz"]
    for path in (CopiesUp.packed(old), *kept):
        path.write_bytes(b"x")
    (tmp_path / "his").write_bytes(b"his")
    aged(CopiesUp.packed(old), *kept[1:], tmp_path / "his")
    CopiesUp.packed(linked).symlink_to(tmp_path / "his")
    with CopiesUp.note(theirs).open("x+b") as held:
        CopyNote(machine=uuid4(), files=1).write(held)
    CopiesUp.note(starting).touch()   # its sender has not written it yet
    before = set(left())
    copies(server).sweep()
    assert before - set(left()) == {CopiesUp.packed(old).name} and not server.ended and not server.puts and (tmp_path / "his").exists()
    aged(CopiesUp.note(theirs), CopiesUp.note(starting))
    copies(server).sweep()
    assert not CopiesUp.note(theirs).exists() and not CopiesUp.note(starting).exists() and not server.puts


def test_a_held_copy_takes_its_turn_and_goes_whole(server, monkeypatch) -> None:
    """The runs' upload budget naming `copies`: every byte of a copy waits its turn behind the runs, none is sent twice."""
    from galaius.host import uploads

    turns: list[int] = []
    monkeypatch.setenv("GALAIUS_AGENT_UPLOAD_KBIT", "400")
    monkeypatch.setenv("GALAIUS_AGENT_UPLOAD_FOR", f"{uuid4()},copies")
    monkeypatch.setattr(uploads, "_program", lambda kbit, verb: "native" if (kbit, verb) == (400, "turn") else None)
    monkeypatch.setattr(uploads.subprocess, "run", lambda argv, **_kwargs: turns.append(int(argv[-1])) or None)
    copies(server).send(uuid4(), [("run/a.jsonl", SAID, len(SAID))])
    assert set(server.puts.values()) == {1} and len(server.ended) == 1
    assert sum(turns) == len(server.whole()) and max(turns) == uploads.PIECE


PART = 64 * 1024
#: Seven small parts once packed.
SAID_SMALL = os.urandom(6 * PART + 100)


def asked(body: bytes, *held: tuple[str, bytes], now: bool = False, name: str = "run/a.jsonl") -> tuple:
    """What `CopiesUp.send` takes of a conversation of one file `body`, its server holding `held`."""
    return ([(name, body, len(body))], RunPack(files=1, size=len(body), session=uuid4()),
            CopySince(held=tuple(FileStart(name=there, size=len(said), digest=hashlib.sha256(said).hexdigest()) for there, said in held), part=PART, now=now))


@pytest.fixture
def line(monkeypatch, server):
    """This computer's line: paid by the byte once `after` parts went up."""
    told = SimpleNamespace(after=0)
    monkeypatch.setattr(LINE, "every", 0.0)
    monkeypatch.setattr(LINE, "_read", lambda: len(server.parts) >= told.after)
    return told


def test_a_copy_waits_where_it_is_on_a_line_paid_by_the_byte_and_goes_on_from_there(server, line) -> None:
    transfer, line.after = uuid4(), 3
    copies(server).send(transfer, *asked(SAID_SMALL))
    assert server.puts == {0: 1, 1: 1, 2: 1} and not server.ended
    packed = CopiesUp.packed(transfer).read_bytes()
    for _ in range(3):
        copies(server).sweep()
    assert server.puts == {0: 1, 1: 1, 2: 1} and not server.ended, "nothing goes up while it lasts, not even a try"
    line.after = 10**9
    copies(server).sweep()
    assert set(server.puts.values()) == {1} and server.whole() == packed, "each part went once"
    assert server.ended[0]["part"] == PART and left() == []


def test_a_copy_its_owner_waits_for_goes_on_any_line(server, line) -> None:
    transfer = uuid4()
    copies(server).send(transfer, *asked(SAID_SMALL))
    assert not server.puts
    copies(server).hurry(transfer)
    copies(server).sweep()
    assert len(server.ended) == 1 and left() == []
    copies(server).send(uuid4(), *asked(SAID_SMALL, now=True))
    assert len(server.ended) == 2 and left() == []


NEW = b"one more line\n" * 40


@pytest.mark.parametrize(("held", "now", "start"), (
    (SAID_SMALL, SAID_SMALL + NEW, len(SAID_SMALL)),
    (SAID_SMALL, bytes([SAID_SMALL[0] ^ 1]) + SAID_SMALL[1:] + NEW, 0),
    (SAID_SMALL, SAID_SMALL[:-1], 0),
    (SAID_SMALL, SAID_SMALL, None),
    (b"", NEW, 0),
    (None, NEW, 0),
    (None, b"", 0),
    (SAID_SMALL, b"", 0),
), ids=("grown", "its start changed", "shorter", "the same", "empty there", "new", "new and empty", "emptied"))
def test_a_copy_sends_what_its_server_lacks_and_says_what_it_is_whole(server, held, now, start) -> None:
    copies(server).send(uuid4(), *asked(now, *([] if held is None else [("run/a.jsonl", held)]), ("run/gone.png", b"g")))
    with tarfile.open(fileobj=io.BytesIO(lzma.decompress(server.whole()))) as archive:
        sent = {member.name: archive.extractfile(member).read() for member in archive}
    growth = PackGrowth.model_validate_json(sent.pop(PackGrowth.NAME))
    assert (growth.count, growth.size, growth.gone) == (1, len(now), ("run/gone.png",))
    if start is None:
        assert growth.files == () and sent == {}
        return
    (file,) = growth.files
    assert (file.start, file.size, file.digest) == (start, len(now), hashlib.sha256(now).hexdigest())
    assert (held or b"")[:file.start] + sent.get(file.name, b"") == now
    if start:
        assert len(server.whole()) < 1000
