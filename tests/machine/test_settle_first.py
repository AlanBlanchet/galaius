"""The runner's first resume pass waits for its first settle sweep: a pass reading the records mid-sweep resumes only the
cut runs settled so far (2026-12-04: a restarted PC's runner resumed 1 of 5 cut runs, settled at ~1 s each)."""

import asyncio
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from galaius.machine.connection import runner, watches


@pytest.mark.asyncio
async def test_the_first_resume_pass_sees_every_run_the_first_sweep_settles(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settled: list[str] = []
    seen: list[list[str]] = []

    def slow_sweep() -> list:
        for run_id in ("a", "b", "c"):   # each settle reads the journal: ~1 s on a real PC
            time.sleep(0.1)
            settled.append(run_id)
        return []

    async def resume_paused() -> list[str]:
        seen.append(list(settled))
        return []

    monkeypatch.setattr(watches.reg, "settle_gone", slow_sweep)
    machine = runner.MachineRunner(tmp_path / "machine.json")
    machine.settle_seconds = 30
    monkeypatch.setattr(machine, "_current_config", lambda config: config)
    monkeypatch.setattr(machine, "_agents", lambda config: SimpleNamespace(run_agents=True, resume_paused=resume_paused))
    gate = asyncio.Event()
    tasks = [asyncio.create_task(machine._settle_runs(gate)), asyncio.create_task(machine._resume_paused(None, gate))]
    try:
        async with asyncio.timeout(5):
            while not seen:
                await asyncio.sleep(0.01)
    finally:
        for task in tasks:
            task.cancel()
    assert seen == [["a", "b", "c"]]


@pytest.mark.asyncio
async def test_a_failed_first_sweep_still_lets_resumes_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    passes: list[float] = []

    def broken_sweep() -> list:
        raise OSError("unreadable record")

    async def resume_paused() -> list[str]:
        passes.append(time.monotonic())
        return []

    monkeypatch.setattr(watches.reg, "settle_gone", broken_sweep)
    machine = runner.MachineRunner(tmp_path / "machine.json")
    machine.settle_seconds = 30
    monkeypatch.setattr(machine, "_current_config", lambda config: config)
    monkeypatch.setattr(machine, "_agents", lambda config: SimpleNamespace(run_agents=True, resume_paused=resume_paused))
    gate = asyncio.Event()
    tasks = [asyncio.create_task(machine._settle_runs(gate)), asyncio.create_task(machine._resume_paused(None, gate))]
    try:
        async with asyncio.timeout(5):
            while not passes:
                await asyncio.sleep(0.01)
    finally:
        for task in tasks:
            task.cancel()
    assert len(passes) == 1
