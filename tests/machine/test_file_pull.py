"""A PC pulls the files a message names from the server's relay by key, checks them against the key, and keeps them for the run as the person's."""

import hashlib
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from uuid import UUID

import pytest
from galaius_core import OWNER_MAKER, AgentRefused, AttachedFile, file_key

from galaius.agents import registry as reg
from galaius.host import uploads
from galaius.machine.projects import workspace_copy
from galaius.machine.projects.workspace_copy import WorkspaceRefused, WorkspaceTransfers
from tests.support import register_run

HELD = {file_key(b"recording bytes " * 1000, ".mkv"): b"recording bytes " * 1000, file_key(b"expected", ".txt"): b"tampered!"}


PUT: list[tuple[str, str | None, bytes]] = []


class Relay(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        key = self.path.rsplit("/", 1)[-1]
        body = HELD.get(key)
        self.send_response(404 if body is None else 200)
        self.send_header("Content-Length", str(len(body or b"")))
        self.end_headers()
        self.wfile.write(body or b"")

    def do_PUT(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        PUT.append((self.path, self.headers["x-galaius-digest"], body))
        self.send_response(503 if len(PUT) == 2 else 204)   # the second part fails once
        self.end_headers()

    def do_POST(self) -> None:
        PUT.append((self.path, None, self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(204)
        self.end_headers()

    def log_message(self, *_args) -> None:
        pass


@pytest.fixture
def transfers():
    server = HTTPServer(("127.0.0.1", 0), Relay)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield WorkspaceTransfers(endpoint=lambda path: f"http://127.0.0.1:{server.server_port}{path}", headers={"authorization": "Bearer t"}, timeout=5)
    server.shutdown()


def test_a_file_pulled_by_key_is_checked_against_it_and_kept_for_the_run_as_the_persons(transfers, tmp_path: Path) -> None:
    key = next(iter(HELD))
    target = tmp_path / "pulled"
    assert transfers.pull_file(key, target) == len(HELD[key]) and target.read_bytes() == HELD[key]
    for refused, why in ((file_key(b"nobody", ".txt"), "does not hold"), (file_key(b"expected", ".txt"), "damaged")):
        with pytest.raises(WorkspaceRefused, match=why):
            transfers.pull_file(refused, tmp_path / "x")
    register_run(run_id="agent")
    with pytest.raises(AgentRefused, match="notes.txt"), transfers.pulled((AttachedFile(key=key, name="a.mkv"), AttachedFile(key=file_key(b"nobody", ".txt"), name="notes.txt"))):
        pass
    with transfers.pulled((AttachedFile(key=key, name="a.mkv"),)) as ((_, scratch),):
        assert scratch.read_bytes() == HELD[key]
    assert not list(scratch.parent.iterdir())   # neither the refused pull nor the kept one leaves a scratch file
    kept = reg.RunFiles.attach("agent", ((AttachedFile(key=key, name="take 1.mkv"), target),))
    (handed,) = kept
    assert (handed.name, handed.story.maker) == ("take 1.mkv", OWNER_MAKER) and reg.RunFiles.path("agent", key).read_bytes() == HELD[key]
    assert reg.RunFiles.entry("agent", key).story.maker == OWNER_MAKER and handed.story.size == len(HELD[key])


def test_a_copy_goes_up_in_pieces_and_a_part_that_failed_goes_again_alone(transfers, tmp_path: Path, monkeypatch) -> None:
    """2026-12-25: the time limit was each 8 MB part's, which a line of 80 kB/s never met: a conversation of 35 MB began again for hours."""
    monkeypatch.setattr(workspace_copy, "WORKSPACE_TRANSFER_PART", 100_000)
    monkeypatch.setattr(WorkspaceTransfers, "WAITS", (0,))
    PUT.clear()
    whole = bytes(range(250)) * 1000
    (archive := tmp_path / "a.tar.gz").write_bytes(whole)
    sent = transfers.upload(UUID(int=7), archive, 3)
    *parts, (_, _, ended) = PUT
    assert [path.rsplit("/", 1)[-1] for path, *_ in parts] == ["0", "1", "1", "2"]
    assert b"".join(body for at, (_, _, body) in enumerate(parts) if at != 1) == whole and all(hashlib.sha256(body).hexdigest() == digest for _, digest, body in parts)
    assert sent.digest == hashlib.sha256(whole).hexdigest() and sent.digest in ended.decode()
    assert [len(piece) for piece in uploads.copied(whole)] == [uploads.PIECE] * 10 + [250_000 - 10 * uploads.PIECE]
