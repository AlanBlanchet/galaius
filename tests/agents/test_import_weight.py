"""The processes that sit at rest for hours (queue dispatcher, spawn waiter) import what they use."""

import os
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from galaius.config import switches
from galaius.config.settings import Config
from galaius.host.paths import UserPaths
from galaius.mcp.endpoint import SharedEndpoint

ROOT = Path(__file__).resolve().parents[2]


def test_the_agent_dispatcher_loads_no_screen_library():
    """2026-11-24: three dispatchers sat at 390-435 MB; numpy, PIL and playwright (22 MB) came in with a vision type through
    the model registry, none of them used to deliver a message."""
    code = ("import sys, galaius.agents.agent_queue, galaius.agents.run, galaius.agents.spawn_line;"
            "print(sorted(name for name in ('numpy', 'PIL', 'playwright') if name in sys.modules))")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, check=True, env={**os.environ, "PYTHONPATH": str(ROOT)}).stdout  # Windows starts no interpreter without SYSTEMROOT and its home variables
    assert out.strip() == "[]"


@pytest.mark.skipif(sys.platform == "win32", reason="no shared server there: each client keeps its own")
def test_a_client_s_relay_loads_neither_the_settings_nor_the_contracts(tmp_path):
    """2026-12-28: an agent's program waits for `galaius mcp` before its first word, and to become a relay to a server that was already
    listening it built 1366 data models: 3.7 s of processor time, 6.5 s on a busy computer. What starts a server works that out."""
    code = ("import json, os, sys\n"
            "os.execv = lambda program, argv: print(json.dumps([sorted(name for name in sys.modules if name in ('galaius_core', 'galaius.config.settings', 'cyclopts', 'httpx', 'mcp')), json.loads(argv[-1])['start']]), flush=True) or os._exit(0)\n"
            "sys.argv = ['galaius', 'mcp']\n"
            "from galaius.cli.app import main; main()")
    environment = {name: value for name, value in os.environ.items() if not name.startswith("GALAIUS_")}
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=120, env={
        **environment, "PYTHONPATH": str(ROOT), "HOME": str(tmp_path), "XDG_RUNTIME_DIR": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path / "config"), "GALAIUS_SUPERVISE": "1", "GALAIUS_RUNTIMES": str(tmp_path / "runtimes")})
    assert out.returncode == 0 and out.stdout, out.stderr
    loaded, start = json.loads(out.stdout)
    assert loaded == []
    assert start[1:4] == ["-I", "-m", "galaius.mcp.endpoint"] and start[-2] == "galaius.server.shared"


@pytest.mark.parametrize("variable, said, asked", [(None, None, False), (None, "GALAIUS_AGENT_CPU_WEIGHT=20\n", False), (None, "GALAIUS_NATIVE_FOR=~/one\n", True), ("GALAIUS_NATIVE_MCP_RELAY", None, True)],
                         ids=["no settings", "other settings", "named in the settings", "named in the environment"])
def test_a_relay_reads_the_settings_only_where_the_native_program_is_named(tmp_path, monkeypatch, variable, said, asked):
    """`wanted` goes without the settings when neither is named: that is right only while both are off by default."""
    assert [Config.model_fields[name.removeprefix("GALAIUS_").lower()].default for name in SharedEndpoint.NATIVE] == [False, ""]
    for name in SharedEndpoint.NATIVE:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(UserPaths, "settings", staticmethod(lambda: tmp_path / "config.env"))
    if said is not None:
        (tmp_path / "config.env").write_text(said)
    if variable is not None:
        monkeypatch.setenv(variable, "1")
    monkeypatch.setattr(switches, "native_here", lambda name, **_: True)
    assert SharedEndpoint.wanted() is asked
