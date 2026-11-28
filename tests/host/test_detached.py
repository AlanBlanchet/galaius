"""A command returns once its detached work says so (2026-11-28 « not block other code pieces »): the caller reading its
output is not held by what runs on, and gets the exit code said."""

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

WORK = """
import sys, time
from pathlib import Path
import threading
from galaius.agents import registry as reg
from galaius.host.processes import Detached

how, tail = sys.argv[1], Path(sys.argv[2])

def work(release):
    print("answer")
    if how == "refuses":
        raise SystemExit(2)
    if how == "dies":
        raise KeyError("boom")
    release(tail.with_suffix(".log"))
    print("unheard")
    print("kept for the log", file=sys.stderr, flush=True)
    time.sleep(1.5)
    tail.write_text("done")

reg.recently_cut()   # a command that read the run records, as a spawn has, runs their cache's trimming thread
assert "record-cache-trim" in [thread.name for thread in threading.enumerate()] and Detached.possible()
Detached.run(work)
"""


@pytest.mark.skipif(sys.platform != "linux", reason="only Linux detaches (`Detached.possible`)")
@pytest.mark.parametrize(("how", "code", "runs_on"), [("releases", 0, True), ("refuses", 2, False), ("dies", 1, False)])
def test_a_command_returns_at_its_works_answer_never_at_its_end(tmp_path, how, code, runs_on):
    tail, started = tmp_path / "tail", time.monotonic()
    done = subprocess.run([sys.executable, "-c", WORK, how, str(tail)], cwd=ROOT, capture_output=True, text=True, timeout=60,
                          env={**os.environ, "PYTHONPATH": str(ROOT), "GALAIUS_AGENTS_DIR": str(tmp_path / "agents")})
    assert done.returncode == code and done.stdout == "answer\n"
    if not runs_on:
        assert not tail.exists()
        return
    assert not tail.exists(), f"returned only after its work ended ({time.monotonic() - started:.1f} s)"
    while not tail.exists() and time.monotonic() - started < 30:
        time.sleep(0.05)
    assert tail.read_text() == "done" and tail.with_suffix(".log").read_text() == "kept for the log\n" and "kept" not in done.stderr
