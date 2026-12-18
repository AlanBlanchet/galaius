"""A path named to a gateway tool that sends: this PC puts the bytes itself, whatever is cut on the way."""

import hashlib
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from uuid import uuid4

import pytest

from galaius.account.caller import Caller
from galaius.agents.catalog.connection import CatalogConnection
from galaius.agents.tool_gateway import GatewayTool, ToolGateway
from galaius.media import sending
from galaius.media.sending import FileSending, SentTree

TOOL = GatewayTool(name="ext__google_drive__mine_send", server_id="s", tool="mine_send", sends="path")


class Remote:
    """The server (its first answer a 502, as while it switches) and the provider's resumable upload, cut once half way."""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.kept: dict[str, bytes] = {}
        self.partial: dict[str, bytes] = {}
        self.cuts = 1
        remote = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args) -> None:
                return None

            def answer(self, status: int, body: bytes = b"", **headers: str) -> None:
                self.send_response(status)
                for name, value in {**headers, "content-length": str(len(body))}.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:
                call = json.loads(self.rfile.read(int(self.headers["content-length"])))
                remote.calls.append(call)
                if len(remote.calls) == 1:
                    return self.answer(502)
                slow = [file["path"] for file in call["arguments"]["sending"]["files"] if file["sha256"][:20] in remote.kept][1:]   # one file a round, as while it converts
                files = [{"path": file["path"], **({"state": "again"} if file["path"] in slow else {"state": "there", "url": "https://drive/x"} if file["sha256"][:20] in remote.kept else
                                                   {"state": "put", "url": f"/v1/machine/files/{file['sha256'][:20]}"})} for file in call["arguments"]["sending"]["files"]]
                return self.answer(200, json.dumps({"content": [{"type": "text", "text": "[external:google_drive] " + json.dumps({"files": files})}]}).encode())

            def do_PUT(self) -> None:
                key = self.path.rsplit("/", 1)[-1]
                if not self.path.startswith("/upload/"):
                    remote.kept[key] = self.rfile.read(int(self.headers["content-length"]))
                    return self.answer(204)
                held, span = remote.partial.get(key, b""), self.headers.get("content-range", "")
                if not span.startswith("bytes */"):
                    assert int(re.match(r"bytes (\d+)-", span)[1]) == len(held)
                    length = int(self.headers["content-length"])
                    if remote.cuts:
                        remote.cuts -= 1
                        remote.partial[key] = held + self.rfile.read(length // 2)
                        self.close_connection = True
                        return self.connection.close()
                    held = remote.partial[key] = held + self.rfile.read(length)
                total = int(span.rsplit("/", 1)[1])
                if len(held) < total:
                    return self.answer(308, range=f"bytes=0-{len(held) - 1}")
                return self.answer(200, b'{"id": "drive-id"}')

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def remote(monkeypatch):
    monkeypatch.setattr(FileSending, "WAIT", 0.001)
    found = Remote()
    yield found
    found.server.shutdown()


@pytest.fixture
def work(tmp_path, monkeypatch):
    """A working folder with a tree to send, the caller being a person's own session there."""
    home = tmp_path / "work"
    (home / "Archive" / "Vide").mkdir(parents=True)
    (home / "Archive" / ".ssh").mkdir()
    (home / "Archive" / "TP : été.docx").write_bytes(b"a")
    (home / "Archive" / "id_rsa").write_text("k")
    (home / "Archive" / "lien.pdf").symlink_to("/etc/hostname")
    monkeypatch.setattr(sending, "asking", lambda: None)
    with Caller(environment={}, cwd=home, pid=1).bound():
        yield home


def _gateway(tmp_path, remote: Remote) -> ToolGateway:
    token = tmp_path / "token"
    token.write_text("iwk_test")
    token.chmod(0o600)
    return ToolGateway(connection=CatalogConnection(endpoint=remote.url, workspace_id=uuid4(), auth_mode="token", token_file=token))


def test_a_folder_is_sent_whole_across_a_server_that_switches(tmp_path, work, remote) -> None:
    for number in range(45):
        (work / "Archive" / f"{number}.txt").write_text(f"file {number}")
    said = json.loads(FileSending.sent(_gateway(tmp_path, remote), TOOL, {"path": "Archive", "folder": "f:1"}, "main", None))
    assert said["there"] == 46 and "left" not in said and "refused" not in said
    assert sorted(said["skipped"]) == ["Archive/.ssh: a credential store", "Archive/id_rsa: a credential store", "Archive/lien.pdf: a link"]
    assert {"path": "Archive/TP : été.docx", "url": "https://drive/x"} in said["files"]
    assert len(remote.kept) == 46 and remote.kept[hashlib.sha256(b"file 7").hexdigest()[:20]] == b"file 7"
    assert remote.calls[0]["arguments"] == {"folder": "f:1", "sending": {"files": [], "folders": ["Archive/Vide"]}}, "the path itself never leaves this PC"
    assert max(len(call["arguments"]["sending"]["files"]) for call in remote.calls) <= FileSending.BATCH


def test_an_upload_cut_half_way_goes_on_from_where_the_provider_stands(tmp_path, work, remote) -> None:
    content = bytes(range(256)) * 20_000
    (work / "film.mp4").write_bytes(content)
    sent = FileSending(gateway=_gateway(tmp_path, remote), tool=TOOL, arguments={}, tree=SentTree.named("film.mp4"))
    with sent.tree.opened("film.mp4") as handle:
        assert sent._upload(handle, len(content), f"{remote.url}/upload/film") == ("drive-id", None)
    assert remote.partial["film"] == content and remote.cuts == 0
    assert sent._put(sent.tree.file("film.mp4"), "http://elsewhere/x") == (None, "the address given is not a safe one")


def test_a_run_sends_only_what_it_may_read(tmp_path, work, monkeypatch) -> None:
    outside = tmp_path / "ailleurs.pdf"
    outside.write_bytes(b"x")
    for tools, allowed in ((None, True), (("Bash",), True), (("WebSearch",), False)):
        monkeypatch.setattr(sending, "asking", lambda tools=tools: SimpleNamespace(fence=None, served_tools=tools))
        if allowed:
            assert SentTree.named(str(outside)).files == ("ailleurs.pdf",)
        else:
            with pytest.raises(PermissionError, match="only what is in its working folder"):
                SentTree.named(str(outside))
    for refused in ("Archive/id_rsa", "Archive/.ssh", "absent.pdf"):
        with pytest.raises((PermissionError, ValueError)):
            SentTree.named(refused)
