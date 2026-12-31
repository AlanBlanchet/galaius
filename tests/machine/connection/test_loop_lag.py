"""A loop that answers nothing is said, so a link dropped for unanswered pings (code 1011) is told from a stalled uplink
(2026-11-23 10:36 UTC: the service log was silent 7 minutes before one)."""

import asyncio
import contextlib
import ctypes
import os
import logging
import subprocess
import sys
import time
from pathlib import Path

import pytest

from galaius.machine.connection import runner


@pytest.mark.asyncio
async def test_a_blocked_loop_is_said_with_how_long_and_a_quiet_one_is_not(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, tmp_path) -> None:
    monkeypatch.setenv("GALAIUS_AGENTS_DIR", str(tmp_path / "agents"))
    monkeypatch.setattr(runner, "LOOP_LAG_SECONDS", 0.3)
    watch = asyncio.create_task(runner.MachineRunner._watch_loop_lag(None))
    with caplog.at_level(logging.WARNING, logger=runner.logger.name):
        await asyncio.sleep(1.5)
        assert not [record for record in caplog.records if "answered nothing" in record.getMessage()]
        time.sleep(0.9)   # a synchronous call on the loop
        await asyncio.sleep(1.5)
    watch.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await watch
    said = [record.getMessage() for record in caplog.records if "answered nothing" in record.getMessage()]
    assert len(said) == 1 and "load average" in said[0]


def _waits() -> None:
    time.sleep(2)


def _keeps_the_interpreter_lock() -> None:
    """Native code that never lets the lock go (`PyDLL`): no other thread of this process runs meanwhile, the watch's own included."""
    ctypes.PyDLL("kernel32").Sleep(2000) if sys.platform == "win32" else ctypes.PyDLL(None).sleep(2)
    time.sleep(0.3)   # the watch may not be the first thread the lock goes to: on Windows this one was back at the loop before it (CI, 2026-12-30, two pushes)


@pytest.mark.asyncio
@pytest.mark.parametrize(("holds_the_loop", "held"), [(_waits, False), (_keeps_the_interpreter_lock, True)])
async def test_a_loop_that_stalls_past_the_dump_time_has_every_threads_stack_written(monkeypatch: pytest.MonkeyPatch, tmp_path, caplog: pytest.LogCaptureFixture,
                                                                                     holds_the_loop, held) -> None:
    """2026-12-07: 112 stalls of 5-163 s dropped his PC's link 26 times and no profiler could attach: the call that held the loop is named."""
    monkeypatch.setenv("GALAIUS_AGENTS_DIR", str(tmp_path / "agents"))
    monkeypatch.setattr(runner, "LOOP_LAG_SECONDS", 0.3)
    monkeypatch.setattr(runner, "STALL_DUMP_SECONDS", 0.5)
    watch = asyncio.create_task(runner.MachineRunner._watch_loop_lag(None))
    with caplog.at_level(logging.WARNING, logger=runner.logger.name):
        await asyncio.sleep(1.2)
        holds_the_loop()
        await asyncio.sleep(1.2)
    watch.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await watch
    stalls = list((tmp_path / "loop-stalls").glob("machine-*.txt"))
    assert len(stalls) == 1
    written = stalls[0].read_text()
    named = [block for block in written.split("Timeout (")[1:] if f"in {holds_the_loop.__name__}\n" in block]   # the call that held it, from inside the stall
    assert len(named) == 1 and "Thread 0x" in named[0] and ("itself held" in named[0]) == held, written
    said = [record.getMessage() for record in caplog.records if "answered nothing" in record.getMessage()]
    assert said and "every thread's stack in" in said[-1]


def test_stacks_written_of_threads_at_work_never_end_the_process() -> None:
    """The stacks were read by faulthandler's own thread, of threads still running: this same program ended on a segmentation fault within a
    second (3.12.8), and so would have the link of a PC, at a stall."""
    program = """
import io, sys, threading, time
from galaius.machine.connection.stalls import StallWatch, stacks

def deep(n):
    return n and deep(n - 1) + 1

def at_work():
    while True:
        for n in range(60): deep(n)
        exec(compile("def f():\\n  return [x for x in range(20) if (lambda y: y)(x)]\\nf()", "made", "exec"), {})

threading.Thread(target=at_work, daemon=True).start()
written = io.StringIO()
watch, ends = StallWatch(written, 0.001, 1_000_000_000), time.monotonic() + 4
while time.monotonic() < ends:
    watch.beat()
    time.sleep(0.02)
print(written.getvalue().count("Timeout ("), "in at_work" in written.getvalue())
"""
    ended = subprocess.run([sys.executable, "-c", program], capture_output=True, text=True, timeout=60, cwd=Path(__file__).resolve().parents[3], check=False)
    count, named = (ended.stdout.split() or ["0", ""])[:2]
    assert ended.returncode == 0 and int(count) > 20 and named == "True", (ended.returncode, ended.stdout, ended.stderr[-2000:])


def test_stall_files_of_earlier_links_are_pruned_to_the_newest_few(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Tester 4fc3b89b: the cap applied only at opening and old files were never deleted."""
    monkeypatch.setenv("GALAIUS_AGENTS_DIR", str(tmp_path / "agents"))
    folder = tmp_path / "loop-stalls"
    folder.mkdir()
    for n in range(8):
        (folder / f"machine-{n}.txt").write_text("old")
        os.utime(folder / f"machine-{n}.txt", (1000 + n, 1000 + n))
    stalls = runner.stall_file()
    stalls.close()
    left = sorted(path.name for path in folder.glob("machine-*.txt"))
    assert len(left) == runner.STALL_FILES_KEPT + 1 and "machine-7.txt" in left and "machine-0.txt" not in left
