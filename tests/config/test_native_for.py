"""Where the native programs are used (`galaius.config.switches.native_here`)."""

from pathlib import Path

import pytest

from galaius.config.switches import native_here, native_somewhere

SWITCH = "native_mcp_relay"


@pytest.mark.parametrize(("said", "cwd", "run_id", "used"), [
    ("", "one", "r1", False),
    ("{home}/one", "one", None, True),
    ("~/one", "one/.worktrees/copy", None, True),
    ("{home}/one", "one-more", None, False),
    ("{home}/one", "", "r1", False),
    (" r1 , {home}/other", "one", "r1", True),
    ("r1", "one", "r10", False),
    ("r1", "one", None, False),
])
def test_a_native_program_is_used_in_the_folders_and_runs_named(tmp_path, monkeypatch, said, cwd, run_id, used):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GALAIUS_NATIVE_FOR", said.format(home=tmp_path))
    assert native_here(SWITCH, cwd=Path(tmp_path, cwd) if cwd else None, run_id=run_id) is used
    assert native_somewhere(SWITCH) is bool(said)
    monkeypatch.setenv("GALAIUS_NATIVE_MCP_RELAY", "true")
    assert native_here(SWITCH, cwd=None, run_id=None), "switched on: everywhere"
