"""A dispatcher with nothing to do but wait hands itself to the native keeper (`agents.turns.parking`, `rust/front`
`hub park`) and takes itself back: when it may, what it hands over, and the turn it settles afterwards."""

import json
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

from galaius.agents.turns import parking
from galaius.agents.run import Adopted

ROOT = Path(__file__).resolve().parents[3]
FRONT = Path(os.environ.get("GALAIUS_FRONT_BIN") or ROOT / "rust" / "target" / "release" / "galaius-front")
native = pytest.mark.skipif(sys.platform != "linux" or not FRONT.is_file(), reason="the native front is built apart")
pytestmark = pytest.mark.timeout(120)


class Clock:
    now = 100.0

    def __call__(self) -> float:
        return self.now


def turn(run_id: str, pid: int = 4242) -> parking.Turn:
    return parking.Turn(run_id=run_id, item_id="i", pid=pid, raw_index=0, lifecycle_token="t", stderr_fd=9)


def parked(clock: Clock, *turns: parking.Turn, queued: tuple[str, ...] = ()) -> parking.Parking:
    room = parking.Parking(clock=clock)
    for one in turns:
        room.running(one, ended=lambda: False)
    room._queued.update(queued)
    return room


def kept(room: parking.Parking, working: set[str], handed: set[str] | None = None) -> parking.Kept | None:
    with room.gate:
        return room.kept("token", working, working if handed is None else handed, after=30.0)


def test_it_parks_once_every_thread_has_rested_long_enough():
    clock = Clock()
    room = parked(clock, turn("a"), queued=("b",))
    assert kept(room, {"a", "b"}) is None, "quiet only from now"
    clock.now += 29.0
    assert kept(room, {"a", "b"}) is None
    clock.now += 1.0
    found = kept(room, {"a", "b"})
    assert found is not None and [one.run_id for one in found.turns] == ["a"] and found.queued == ("b",)


def test_turns_that_look_each_at_their_own_moment_are_gathered_and_parked_together():
    """Eight waits, each a sleep then a look as long: without gathering, never all asleep at once."""
    room, ended = parking.Parking(), threading.Event()
    runs = {f"r{number}" for number in range(8)}

    def waits(run_id: str, late: float) -> None:
        time.sleep(late)
        while not ended.is_set():
            room.rest(run_id, 0.1)
            time.sleep(0.1)

    threads = [threading.Thread(target=waits, args=(run_id, number * 0.025)) for number, run_id in enumerate(sorted(runs))]
    for thread in threads:
        thread.start()
    try:
        until, found = time.monotonic() + 30, None
        while found is None and time.monotonic() < until:
            with room.gate:
                found = room.kept("token", runs, runs, after=0.3)
            time.sleep(0.05)
        assert found is not None and set(found.queued) == runs
        with room.gate:
            assert room.kept("token", runs, runs, after=0.3) == found, "still so once its keeper's command is made"
    finally:
        ended.set()
        with room.gate:
            room._gather_until = float("-inf")
        for thread in threads:
            thread.join()


def test_a_wait_that_leaves_the_line_holds_the_others_a_moment_only():
    clock = Clock()
    room = parked(clock, queued=("b",))
    room._looking.add("a")   # its place came: it starts its turn and sleeps no more
    kept(room, {"a", "b"})
    clock.now += 30.0
    assert kept(room, {"a", "b"}) is None
    assert room._gather_until == clock.now + parking.GATHER_SECONDS
    held = room._gather_until
    clock.now += parking.GATHER_SECONDS + 1
    assert kept(room, {"a", "b"}) is None and room._gather_until == held, "not asked again at once"


@pytest.mark.parametrize("working, handed", [
    ({"a", "busy"}, None),          # a thread at work
    ({"a"}, {"a", "new"}),          # a run handed with no thread yet
    (set(), set()),                 # nothing to keep: the dispatcher ends by itself
])
def test_it_never_parks_while_anything_but_waiting_goes_on(working, handed):
    clock = Clock()
    room = parked(clock, turn("a"))
    kept(room, working, handed)
    clock.now += 60.0
    assert kept(room, working, handed) is None


def test_a_turn_being_collected_keeps_it_awake_and_restarts_the_quiet():
    clock = Clock()
    room = parked(clock, turn("a", pid=1_999_999), turn("b", pid=1_999_998))
    kept(room, {"a", "b"})
    clock.now += 60.0
    with room.reaping(1_999_999):
        assert kept(room, {"a", "b"}) is None and kept(room, {"b"}) is None, "its record is being written"
    assert kept(room, {"b"}) is None, "quiet counted again from the turn's end"
    room.running(turn("a", pid=1_999_999), ended=lambda: False)
    clock.now += 60.0
    assert kept(room, {"a", "b"}) is None, "a collected child is never taken for a running one"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX wait statuses")
@pytest.mark.parametrize("program, code", [("raise SystemExit(7)", 7), ("import os, signal; os.kill(os.getpid(), signal.SIGTERM)", -signal.SIGTERM)])
def test_an_adopted_child_ends_with_the_code_popen_would_say(program, code):
    child = subprocess.Popen([sys.executable, "-c", program])
    assert Adopted(child.pid).wait() == code
    child.returncode = code   # collected by `Adopted`


@native
def test_the_keeper_wakes_python_when_a_turn_ends_and_leaves_it_the_exit_status(tmp_path, monkeypatch):
    """The dispatcher's shape: a process starts a turn's child, becomes the keeper, and the Python the keeper execs, in
    the same process, collects that child."""
    home = tmp_path
    agents = home / "agents"
    agents.mkdir(mode=0o700)
    (agents / "#agent-dispatcher.state").write_text(json.dumps({"current": None, "runs": {"token": ["r"]}}))
    said = tmp_path / "said.json"
    resumed = tmp_path / "python"
    resumed.write_text(textwrap.dedent(f"""\
        #!{sys.executable}
        import json, os, sys
        kept = json.loads(sys.argv[-1])
        pid, status = os.waitpid(kept["turns"][0]["pid"], 0)
        open({str(said)!r}, "w").write(json.dumps({{"argv": sys.argv[1:-1], "code": os.waitstatus_to_exitcode(status), "me": os.getpid(),
                                                  "stderr": os.pread(kept["turns"][0]["stderr_fd"], 100, 0).decode()}}))
        """))
    resumed.chmod(0o755)
    gates = json.dumps({"limit": 1, "memory": None, "agents": str(agents), "web_runs": str(home / "web.json")})
    launcher = textwrap.dedent(f"""\
        import json, os, subprocess, sys, tempfile
        errors = tempfile.TemporaryFile()
        child = subprocess.Popen([sys.executable, "-c", "import sys, time; sys.stderr.write('boom'); sys.stderr.flush(); time.sleep(2); sys.exit(3)"], stderr=errors)
        os.set_inheritable(errors.fileno(), True)
        kept = {{"token": "token", "turns": [{{"run_id": "r", "item_id": "i", "pid": child.pid, "raw_index": 0, "lifecycle_token": "t", "stderr_fd": errors.fileno()}}], "queued": []}}
        os.execv({str(FRONT)!r}, [{str(FRONT)!r}, "hub", "park", json.dumps(kept), {gates!r}, {str(resumed)!r}])
        """)
    process = subprocess.Popen([sys.executable, "-c", launcher], env={**os.environ, "HOME": str(home)})
    assert process.wait(timeout=60) == 0
    heard = json.loads(said.read_text())
    assert heard == {"argv": ["-P", "-m", "galaius.agents.agent_queue", "--serve", "token", "--resume"], "code": 3, "me": process.pid, "stderr": "boom"}


def test_a_process_with_no_keeper_stays_as_it_is():
    clock = Clock()
    room = parked(clock, turn("a"))
    room.never()
    kept(room, {"a"})
    clock.now += 60.0
    assert kept(room, {"a"}) is None


def test_the_gate_is_free_between_two_looks():
    room = parking.Parking()
    assert room.gate.acquire(blocking=False)
    room.gate.release()
    finished = threading.Event()
    threading.Thread(target=lambda: (room.rest("a", 0.0), finished.set())).start()
    assert finished.wait(5)
