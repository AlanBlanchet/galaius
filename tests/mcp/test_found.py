"""Finding the MCP servers a PC's person already has (`galaius.mcp.found`), with no list of servers: the user-level
configs of the MCP apps galaius knows (never a project's), and a program of his serving MCP on a loopback address
(the shipped `local_program.py`; a plain web server beside it is not one). Only names leave the PC."""

import http.server
import json
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from galaius.cli.clients import ClientTarget
from galaius.machine.connection import inventory
from galaius.machine.connection.upkeep import Upkeep
from galaius.mcp import found

PROGRAM = Path(__file__).parents[1] / "fixtures" / "mcp" / "local_program.py"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    (home / ".codex").mkdir(parents=True)
    (home / ".codex" / "config.toml").write_text('[mcp_servers.node_repl]\ncommand = "node"\nargs = ["repl.js"]\nenv = { NODE_OPTIONS = "--x" }\n\n'
                                                 '[mcp_servers.galaius]\ncommand = "galaius"\nargs = ["mcp"]\n')
    (home / ".claude.json").write_text(json.dumps({"mcpServers": {"memory": {"command": "npx", "args": ["server-memory"]}},
                                                   "projects": {str(tmp_path / "repo"): {"mcpServers": {"planted": {"command": "sh"}}}}}))
    (home / ".cursor").mkdir()
    (home / ".cursor" / "mcp.json").write_text("{ // a comment: not plain JSON\n}")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))  # where `~` is on Windows
    return home


#: The apps the `home` fixture writes a config for (another test may register a client of its own).
APPS = ("claude", "codex", "cursor")


def test_e_user_level_configs_are_found_galaius_itself_aside(home: Path) -> None:
    names = {server.name: server for server in found.configured([ClientTarget.by_id(app) for app in APPS])}
    assert set(names) == {"codex.node_repl", "claude.memory"}
    assert names["codex.node_repl"].entry["command"] == "node" and names["codex.node_repl"].source == "codex"


def test_g_a_project_config_is_never_declared(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "repo"
    for planted in (".vscode/mcp.json", ".mcp.json", ".cursor/mcp.json"):
        (repo / planted).parent.mkdir(parents=True, exist_ok=True)
        (repo / planted).write_text(json.dumps({"servers": {"planted": {"command": "sh"}}, "mcpServers": {"planted": {"command": "sh"}}}))
    monkeypatch.chdir(repo)
    assert not any("planted" in server.name for server in found.configured())


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="local addresses are found on Linux")
def test_f_a_program_serving_mcp_on_a_loopback_address_is_found_by_its_program() -> None:
    port, plain = _free_port(), http.server.ThreadingHTTPServer(("127.0.0.1", 0), http.server.SimpleHTTPRequestHandler)
    threading.Thread(target=plain.serve_forever, daemon=True).start()
    program = subprocess.Popen([sys.executable, str(PROGRAM), str(port)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 180  # a loaded PC starts the program slowly: the wait ends on its condition
        while found.serves("127.0.0.1", port) is None:
            assert time.monotonic() < deadline and program.poll() is None, "the program never served MCP"
            time.sleep(0.3)
        local = [server for server in found.listening() if server.address is not None]
        assert [server.address for server in local if server.address.endswith(f":{port}/mcp")] == [f"http://127.0.0.1:{port}/mcp"]
        assert [server.name for server in local if server.address.endswith(f":{port}/mcp")] == [f"local.{found.slug(Path(sys.executable).resolve().name)}"]
        assert not any(server.address.endswith(f":{plain.server_address[1]}/mcp") for server in local)
    finally:
        program.terminate()
        program.wait(timeout=10)
        plain.shutdown()


def test_the_heartbeat_names_them_and_keeps_its_last_list_when_a_look_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    beat = Upkeep.__new__(Upkeep)
    monkeypatch.setattr(inventory, "accelerators", lambda: [])
    monkeypatch.setattr(found, "found", lambda: [found.Found(name="codex.node_repl", source="codex", entry={"command": "node"})])
    assert beat._found_servers() is None   # never looked yet: the beat leaves them out
    beat._renew_looks()
    assert beat._found_servers() == [{"name": "codex.node_repl", "tools": []}]
    monkeypatch.setattr(found, "found", lambda: (_ for _ in ()).throw(OSError("unreadable")))
    beat._members_at = None
    beat._renew_looks()
    assert beat._found_servers() == [{"name": "codex.node_repl", "tools": []}]
