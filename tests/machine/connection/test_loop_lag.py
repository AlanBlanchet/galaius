"""A loop that answers nothing is said, so a link dropped for unanswered pings (code 1011) is told from a stalled uplink
(2026-11-23 10:36 UTC: the service log was silent 7 minutes before one)."""

import asyncio
import contextlib
import os
import logging
import time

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


@pytest.mark.asyncio
async def test_a_loop_that_stalls_past_the_dump_time_has_every_threads_stack_written_while_it_stalls(monkeypatch: pytest.MonkeyPatch, tmp_path,
                                                                                                     caplog: pytest.LogCaptureFixture) -> None:
    """2026-12-07: 112 stalls of 5-163 s dropped his PC's link 26 times and no profiler could attach: the stacks are written by faulthandler's own
    thread, which needs neither the stalled loop nor the GIL, so the call that held the loop is named."""
    monkeypatch.setenv("GALAIUS_AGENTS_DIR", str(tmp_path / "agents"))
    monkeypatch.setattr(runner, "LOOP_LAG_SECONDS", 0.3)
    monkeypatch.setattr(runner, "STALL_DUMP_SECONDS", 0.5)
    watch = asyncio.create_task(runner.MachineRunner._watch_loop_lag(None))

    def a_call_that_holds_the_loop() -> None:
        time.sleep(1.5)

    with caplog.at_level(logging.WARNING, logger=runner.logger.name):
        await asyncio.sleep(1.2)
        a_call_that_holds_the_loop()
        await asyncio.sleep(1.2)
    watch.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await watch
    stalls = list((tmp_path / "loop-stalls").glob("machine-*.txt"))
    assert len(stalls) == 1
    written = stalls[0].read_text()
    assert "a_call_that_holds_the_loop" in written and "Thread" in written          # the blocking call, named from inside the stall
    said = [record.getMessage() for record in caplog.records if "answered nothing" in record.getMessage()]
    assert said and "every thread's stack in" in said[-1]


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
