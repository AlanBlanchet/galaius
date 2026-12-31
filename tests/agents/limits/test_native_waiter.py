"""The native waiter (`rust/front`, `line wait`) against the line it waits in: its gates say what `SpawnLine._admits`
says on the same registry, it holds a queued spawn with no Python process, and it hands every start to the full waiter.
The binary is built apart (`cargo build --release` in `rust/`, or `GALAIUS_FRONT_BIN`); without it those tests skip."""

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from galaius.agents import registry as reg
from galaius.agents import spawn_line, spawn_wait
from galaius.agents.limits.admission import SoftMemory
from galaius.agents.spawn_line import Place, SpawnLine
from galaius.config.place_rules import PLACE_RULES
from galaius.host.processes import process_parent, process_started
from tests.support import register_run

ROOT = Path(__file__).resolve().parents[3]
FRONT = Path(os.environ.get("GALAIUS_FRONT_BIN") or ROOT / "rust" / "target" / "release" / "galaius-front")
native = pytest.mark.skipif(sys.platform != "linux" or not FRONT.is_file(), reason="the native front is built apart")
pytestmark = pytest.mark.timeout(240)


@pytest.fixture
def runtime(tmp_path, monkeypatch) -> Path:
    """A runtime holding the native program beside its interpreter, as the active one."""
    folder = tmp_path / "runtime" / "bin"
    folder.mkdir(parents=True)
    interpreter = folder / "python"
    interpreter.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    interpreter.chmod(0o755)
    shutil.copy(FRONT, folder / PLACE_RULES.line.native_program)
    monkeypatch.setattr(spawn_line, "active_interpreter", lambda: str(interpreter))
    monkeypatch.setattr("galaius.upgrade.store.active_interpreter", lambda: str(interpreter))   # where the program is looked for (`host.front`)
    monkeypatch.delenv("GALAIUS_FRONT", raising=False)
    return folder


def worker(run_id: str, *, parent: str | None = None, **fields) -> subprocess.Popen:
    """Run `run_id` at work here, a live process of its own."""
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    register_run(run_id, pid=process.pid, parent_run_id=parent, **fields)
    return process


@pytest.fixture
def workers():
    started: list[subprocess.Popen] = []

    def start(run_id: str, **fields) -> subprocess.Popen:
        started.append(worker(run_id, **fields))
        return started[-1]

    yield start
    for process in started:
        process.kill()
        process.wait()


def waiting(run_id: str, parent: str | None = None) -> Place:
    me = os.getpid()
    return Place(run_id=run_id, asked_at=time.time(), state="waiting", holder=me, holder_started=process_started(me),
                 parent_run_id=parent, spawn=spawn_line.Spawn(task="t", cwd="."))


def native_verdict(line: SpawnLine, run_id: str) -> str:
    """What the native gates say of `run_id`'s place now: `starts`, `places` or `memory` (`line gate`)."""
    command = [str(FRONT), "line", "gate", run_id, line.gates().model_dump_json()]
    return subprocess.run(command, capture_output=True, text=True, check=True, timeout=30).stdout.strip()


#: (limit, runs at work as (id, parent), line as (id, parent)): every shape `AtWork` treats apart.
SCENES = [
    (1, [], [("h", None)]),
    (1, [("a", None)], [("h", None)]),
    (2, [("a", None)], [("h", None)]),
    (1, [("lead", None)], [("child", "lead")]),                                      # shares its parent's place
    (1, [("lead", None), ("first", "lead")], [("second", "lead")]),                   # the share is taken
    (1, [("top", None), ("lead", "top")], [("child", "lead")]),                       # one level only
    (2, [("a", None), ("b", None)], [("h", None), ("behind", "a")]),                  # behind the head, sharing
    (1, [("a", None)], [("h", None), ("behind", None)]),                              # behind the head, no share
    (2, [("lead", None), ("c1", "lead"), ("c2", "lead")], [("h", None)]),
]


@native
@pytest.mark.parametrize("limit, at_work, queued", SCENES)
def test_the_native_gates_admit_exactly_what_the_line_admits(workers, limit, at_work, queued):
    line = SpawnLine(limit=limit, waiting_flag_minutes=5, waiting_gap_seconds=60)
    for run_id, parent in at_work:
        workers(run_id, parent=parent)
    with line._places() as places:
        places.extend(waiting(run_id, parent) for run_id, parent in queued)
    for index, (run_id, parent) in enumerate(queued):
        with line._places() as places:
            expected = "starts" if line._admits(places, parent, first=index == 0) else "places"
        assert native_verdict(line, run_id) == expected, (run_id, parent)


@native
def test_a_run_set_aside_frees_its_place_for_both(workers):
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    workers("a")
    with line._places() as places:
        places.append(waiting("h"))
    assert native_verdict(line, "h") == "places"
    with line._asides() as asides:
        me = os.getpid()
        asides.append(spawn_line.Aside(run_id="a", since=time.time(), holder=me, holder_started=process_started(me)))
    with line._places() as places:
        assert line._admits(places, None, first=True)
    assert native_verdict(line, "h") == "starts"


@native
@pytest.mark.parametrize("gives_way, other, says", [(False, "waiting", "starts"), (True, "waiting", "places"), (True, None, "starts")])
def test_a_place_given_back_goes_to_no_child_that_gives_way_for_both(workers, gives_way, other, says):
    line = SpawnLine(limit=2, waiting_flag_minutes=5, waiting_gap_seconds=60, last_projects=frozenset({"platform"} if gives_way else ()))
    workers("lead")
    with line._asides() as asides:
        me = os.getpid()
        asides.append(spawn_line.Aside(run_id="lead", since=time.time(), holder=me, holder_started=process_started(me)))
    child = waiting("child", "lead")
    with line._places() as places:
        places.extend([waiting("held").model_copy(update={"said": "en pause"}), *([waiting("other")] if other else []),
                       child.model_copy(update={"spawn": child.spawn.model_copy(update={"cwd": "/dev/platform"})})])
    with line._places() as places:
        child = next(place for place in places if place.run_id == "child")
        assert line._admits(places, "lead", first=False, behind=child.behind(places)) is (says == "starts")
    if other:   # alone, it is the head: the native program finds the head itself
        assert native_verdict(line, "child") == says


@native
def test_a_place_past_the_bound_goes_first_for_both(workers):
    """The native program starts the head of the line as Python stored it: the bound, over every priority, is in that order."""
    line = SpawnLine(limit=2, waiting_flag_minutes=5, waiting_gap_seconds=60, wait_max_minutes=45)
    workers("a")
    reg.shared_state_path(spawn_line.PRIORITY_STATE).write_text(json.dumps({"runs": {"raised": {"rank": [9]}}}))
    for minutes, first in ((44, "raised"), (45, "late")):
        with line._places() as places:
            places[:] = [waiting(run_id).model_copy(update={"asked_at": time.time() - age * 60, "knows_bound": True}) for run_id, age in (("raised", 1), ("late", minutes))]
        with line._places() as places:
            assert [line._admits(places, None, first=place is places[0]) for place in places] == [True, False]
        assert {run_id: native_verdict(line, run_id) for run_id in ("raised", "late")} == {run_id: "starts" if run_id == first else "places" for run_id in ("raised", "late")}


@native
@pytest.mark.parametrize("current, held", [(950, True), (500, False)])
def test_the_native_memory_gate_holds_as_the_line_s(tmp_path, workers, current, held):
    cgroup = tmp_path / "slice"
    cgroup.mkdir()
    (cgroup / "memory.max").write_text("1000\n")
    (cgroup / "memory.current").write_text(f"{current}\n")
    (cgroup / "memory.stat").write_text("inactive_file 0\n")
    line = SpawnLine(limit=4, waiting_flag_minutes=5, waiting_gap_seconds=60,
                     memory=SoftMemory(soft_percent=85, release_percent=80, cgroup=cgroup))
    with line._places() as places:
        places.append(waiting("h"))
    assert native_verdict(line, "h") == ("memory" if held else "starts")
    assert (line._memory_hold() is not None) is held
    # Between release and soft: held only while a hold began (`#memory-hold.state`), for both.
    (cgroup / "memory.current").write_text("820\n")
    assert native_verdict(line, "h") == ("memory" if held else "starts")
    assert (line._memory_hold() is not None) is held


@native
@pytest.mark.parametrize("revivals", [0, spawn_line.REVIVALS_MAX])
def test_a_holder_ended_ahead_hands_the_look_to_the_full_waiter(workers, revivals):
    """A place ahead whose waiter died: its rewrite is Python's (`_prune`), so the native gates send the run to the full
    look at once; once rewritten, both say the same again."""
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    dead = subprocess.Popen(["sleep", "60"])
    started = process_started(dead.pid)
    dead.kill()
    dead.wait()
    with line._places() as places:
        places.extend([waiting("ahead").model_copy(update={"holder": dead.pid, "holder_started": started, "revivals": revivals}), waiting("h")])
    assert spawn_line._seen(spawn_line.LINE_STATE, Place)[0].holder == dead.pid, "stored as the waiter left it"
    assert native_verdict(line, "h") == "starts"
    with line._places() as places:   # the full look: kept for `revive` with no holder, or failed once its revivals are spent
        admitted = line._admits(places, None, first=next(place for place in places if place.queued()).run_id == "h")
    assert admitted is (revivals == spawn_line.REVIVALS_MAX)
    assert native_verdict(line, "h") == ("starts" if admitted else "places")


def _cmdline(pid: int) -> str:
    return " ".join(Path(f"/proc/{pid}/cmdline").read_text().split("\0"))


def _children(pid: int) -> list[int]:
    return [int(name) for name in os.listdir("/proc") if name.isdigit() and process_parent(int(name)) == pid]


@native
def test_queued_spawns_are_held_with_no_python_process_until_a_place_frees(runtime, workers, monkeypatch):
    monkeypatch.setenv("GALAIUS_AGENT_RUNS_MAX", "1")
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    holder_of_the_place = workers("a")
    queued = [line.enter(spawn_line.Spawn(task="t", cwd=".")) for _ in range(3)]
    try:
        with line._places() as places:
            holders = {place.run_id: place.holder for place in places}
        assert all("galaius-front line wait" in _cmdline(pid) for pid in holders.values())
        time.sleep(4 * spawn_wait.POLL_SECONDS)
        assert all(not _children(pid) for pid in holders.values()), "no full waiter while no place is free"
        for pid in holders.values():
            kb = next(int(row.split()[1]) for row in Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines() if row.startswith("Pss:"))
            assert kb < 5 * 1024, f"a native waiter holds {kb} kB"
        published = spawn_wait.published(reg.shared_state_seen(spawn_line.READY_STATE))
        assert time.time() - published[0] < spawn_wait.READY_TTL and published[1] == frozenset(), "the native head publishes"
        head = holders[queued[0].run_id]
        holder_of_the_place.kill()
        holder_of_the_place.wait()
        deadline = time.monotonic() + 60
        while not any("galaius.agents.spawn_line" in _cmdline(pid) for pid in _children(head)):
            assert time.monotonic() < deadline, "the head's native waiter never asked the full waiter"
            time.sleep(0.3)
    finally:
        for admission in queued:
            line.cancel(admission.run_id[:8])


def test_without_the_native_program_the_lean_waiter_holds_the_place(tmp_path, monkeypatch):
    monkeypatch.setattr("galaius.upgrade.store.active_interpreter", lambda: str(tmp_path / "python"))
    assert SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)._native_waiter("r") is None


@native
def test_switched_off_the_native_waiter_is_not_started(runtime, monkeypatch):
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    command = line._native_waiter("r")
    assert command is not None and command[1:4] == ["line", "wait", "r"] and json.loads(command[4])["limit"] == 1
    assert command[5] == str(runtime / "python"), "the full waiter's interpreter"
    monkeypatch.setenv("GALAIUS_FRONT", "off")
    assert line._native_waiter("r") is None
