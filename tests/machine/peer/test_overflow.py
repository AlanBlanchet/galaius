"""A spawn this PC's line holds starts on another PC of its owner with a free place, and its answer reaches the run that asked."""

import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from galaius_core import (
    MachineRunEvents,
    PcFleet,
    PcState,
    PeerProject,
    PeerProjects,
    PeerRefusal,
    PeerStarted,
    PeerWindow,
    TranscriptItem,
)

from galaius.agents import messaging
from galaius.agents import registry as reg
from galaius.agents.spawn_line import Spawn, SpawnLine
from galaius.agents.turns import handback
from galaius.config.settings import Config
from galaius.machine.peer import overflow, words
from galaius.machine.peer.client import PeerError, PeerUnavailable
from tests.support import register_run

HERE = uuid4()
OTHER = PcState(id=uuid4(), name="Other PC", state="online", dispatchable=True, places_free=3)
PROJECT = PeerProject(id=uuid4(), name="My App")


class Client:
    """The runner's answers: the fleet, the projects, each start (refused with `refusal`), then the run's windows in turn."""

    def __init__(self, *, other: PcState = OTHER, refusal: str | None = None, windows: tuple[tuple[TranscriptItem, ...], ...] = ()) -> None:
        self.other, self.refusal, self.windows, self.started, self.asked = other, refusal, list(windows), [], 0

    def fleet(self) -> PcFleet:
        return PcFleet(pcs=(PcState(id=HERE, name="this PC", this=True, state="online", dispatchable=True, places_free=0), self.other))

    def projects(self) -> PeerProjects:
        return PeerProjects(projects=(PROJECT,))

    def start(self, target, project, role, task, **rest) -> PeerStarted:
        self.started.append((target, project, role, task))
        if self.refusal:
            raise PeerError(PeerRefusal(code=self.refusal, message=f"Other PC: {self.refusal}"))
        return PeerStarted(dispatch_id=uuid4(), run_id=uuid4(), machine_id=target, machine_name=self.other.name, conversation_id=uuid4(), permission="workspace_write")

    def events(self, machine, run_id, cursor=None, wait_s=0.0) -> PeerWindow:
        self.asked += 1
        items = self.windows.pop(0) if self.windows else ()
        return PeerWindow(events=MachineRunEvents(run_id=run_id, cursor=(cursor or 0) + len(items), items=items))


@pytest.fixture
def full(monkeypatch, tmp_path):
    """A line of one place, taken; its waiters never started; a project folder « my-app »; no real follower nor wait."""
    monkeypatch.delenv("GALAIUS_RUN_ID", raising=False)
    monkeypatch.setattr(SpawnLine, "_hold", lambda self, run_id, spawn, asker: None)
    monkeypatch.setattr(words.time, "sleep", lambda seconds: None)
    busy = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    follower = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    monkeypatch.setattr(reg, "start_participant", lambda *argv, **rest: follower)
    register_run(run_id="busy", pid=busy.pid)
    folder = tmp_path / "my-app"
    (folder / ".git").mkdir(parents=True)
    yield SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60), folder
    for child in (busy, follower):
        child.kill()
        child.wait()


def _spawn(folder: Path, task: str = "find the vendor's limits", agent: str = "web-researcher", parent: str | None = "lead",
           delegate: str | None = None) -> Spawn:
    return Spawn(task=task, cwd=str(folder), agent=agent, parent_run_id=parent, session_id="s1", delegate=delegate)


def test_a_spawn_held_by_a_full_line_starts_on_the_free_pc_out_of_the_line_with_its_named_files(full, tmp_path):
    line, folder = full
    out = tmp_path / ".galaius" / "out" / "briefs"
    out.mkdir(parents=True)
    (out / "B.md").write_text("THE BRIEF BODY")
    (tmp_path / "secret.txt").write_text("NOT CARRIED")
    spawn = _spawn(folder, task=f"brief {out / 'B.md'} and {tmp_path / 'secret.txt'}")
    admission = line.enter(spawn)
    assert admission.ahead == 0
    client = Client()
    placed, why = overflow.take(line, admission, spawn, client=client, home=tmp_path)
    assert isinstance(placed, overflow.Placed) and why is None
    assert placed.machine_name == "Other PC" and placed.parent_run_id == "lead" and placed.role == "web-researcher"
    assert line.describe(admission.run_id) is None   # never started twice: out of this PC's line
    (target, project, role, task), = client.started
    assert (target, project, role) == (OTHER.id, PROJECT.id, "web-researcher")
    assert "THE BRIEF BODY" in task and "NOT CARRIED" not in task and spawn.task in task
    assert [entry.run_id for entry in overflow.placed_for("lead")] == [placed.run_id]   # its asker's RUNNING close stands on it


@pytest.mark.parametrize(("agent", "parent", "other", "said", "delegate"), [
    ("backend-engineer", "lead", OTHER, None, None),   # a role working from this PC's own work: the normal wait, said nowhere
    ("web-researcher", None, OTHER, None, None),       # nobody here to hand its report to
    ("web-researcher", "lead", PcState(id=uuid4(), name="Other PC", state="offline", why_not="not connected"), "Other PC: not connected", None),
    ("web-researcher", "lead", OTHER, None, "ask_app_engineer"),   # a role its start cannot resolve (named beside a delegate): never placed under its bare name
])
def test_a_spawn_stays_in_line_here_when_no_other_pc_may_take_it(full, tmp_path, agent, parent, other, said, delegate):
    line, folder = full
    spawn = _spawn(folder, agent=agent, parent=parent, delegate=delegate)
    admission = line.enter(spawn)
    client = Client(other=other)
    kept, why = overflow.take(line, admission, spawn, client=client, home=tmp_path)
    assert kept is admission and client.started == [] and line.describe(admission.run_id) is not None
    assert (why is None) if said is None else (said in why)


def test_a_start_refused_there_puts_the_spawn_back_in_line(full, tmp_path):
    line, folder = full
    spawn = _spawn(folder)
    first = line.enter(spawn)
    again, why = overflow.take(line, first, spawn, client=Client(refusal="peer_off"), home=tmp_path)
    assert "not started on Other PC" in why and "back in line" in why
    assert again.ahead == 0 and again.run_id != first.run_id and line.describe(again.run_id) is not None


def test_the_follower_hands_each_answer_to_the_asker_once_then_ends_when_the_run_went_quiet(full, tmp_path, monkeypatch):
    line, folder = full
    spawn = _spawn(folder)
    placed, _ = overflow.take(line, line.enter(spawn), spawn, client=Client(), home=tmp_path)
    handed: list[tuple[str, str, str | None, str | None]] = []
    monkeypatch.setattr(messaging, "deliver_message", lambda run_id, text, *, sender=None, message_id=None, **rest:
                        handed.append((run_id, text, sender, message_id)) or messaging.Delivery(state="queued", text="", run_id=run_id))
    now = [0.0]

    def clock() -> float:
        now[0] += 400.0
        return now[0]

    windows = ((TranscriptItem(at=1, kind="step", text="search"),), (TranscriptItem(at=2, kind="final", text="Found: 3 limits."),))
    client = Client(windows=windows)
    assert overflow.follow(placed.key, client=client, clock=clock, sleep=lambda seconds: None) == 1
    (asker, text, sender, message_id), = handed
    assert asker == "lead" and sender == reg.ELSEWHERE_SENDER and message_id == f"elsewhere-{placed.run_id}-1"
    assert "Found: 3 limits." in text and "Other PC" in text
    assert overflow.placed_for("lead") == []   # followed to its end: no longer awaited


def test_doctor_counts_the_places_config_env_gives_the_line(monkeypatch, tmp_path):
    from galaius.config.user import UserConfig
    from galaius.diagnostics import health

    monkeypatch.delenv("GALAIUS_AGENT_RUNS_MAX", raising=False)
    monkeypatch.setattr(UserConfig, "PATH", tmp_path / "config.env")
    (tmp_path / "config.env").write_text("GALAIUS_AGENT_RUNS_MAX=10\n")
    assert health._places_max() == 10 != Config().agent_runs_max
    (tmp_path / "config.env").write_text("GALAIUS_AGENT_RUNS_MAX=ten\n")
    assert health._places_max() == Config().agent_runs_max


# Edges from the tester's round (7b4bece7): each a case the first guard left open.


def _handed(monkeypatch):
    handed = []
    monkeypatch.setattr(messaging, "deliver_message", lambda run_id, text, *, sender=None, message_id=None, **rest:
                        handed.append((run_id, text, message_id)) or messaging.Delivery(state="queued", text="", run_id=run_id))
    return handed


def _clock(step=400.0):
    now = [0.0]

    def clock():
        now[0] += step
        return now[0]
    return clock, now


def _placed(line, folder, tmp_path):
    spawn = _spawn(folder)
    return overflow.take(line, line.enter(spawn), spawn, client=Client(), home=tmp_path)[0]


def test_race_line_frees_between_enter_and_cancel_starts_here_only(full, tmp_path):
    line, folder = full
    spawn = _spawn(folder)
    admission = line.enter(spawn)
    with line._places() as places:   # the waiter's look took the freed place first
        places[:] = [p.model_copy(update={"state": "starting"}) if p.run_id == admission.run_id else p for p in places]
    client = Client()
    kept, why = overflow.take(line, admission, spawn, client=client, home=tmp_path)
    assert kept is admission and why is None and client.started == []


@pytest.mark.parametrize("error", [PeerError(PeerRefusal(code="in_progress", message="Other PC: project being put there")),
                                   PeerUnavailable("link timed out after the start was sent")], ids=["on_its_way", "unavailable"])
def test_start_still_on_its_way_there_is_never_also_put_back_in_line_here(full, tmp_path, monkeypatch, error):
    line, folder = full
    monkeypatch.setattr(overflow, "PLACE_PATIENCE", 0.0)
    client = Client()
    client.start = lambda *a, **k: (_ for _ in ()).throw(error)
    spawn = _spawn(folder)
    again, why = overflow.take(line, line.enter(spawn), spawn, client=client, home=tmp_path)
    assert isinstance(again, overflow.Placed) or line.describe(again.run_id) is None, f"may run on both PCs: {why}"


def test_a_one_line_answer_stated_only_is_handed_back(full, tmp_path, monkeypatch):
    line, folder = full
    placed = _placed(line, folder, tmp_path)
    handed = _handed(monkeypatch)
    clock, _ = _clock()
    windows = ((TranscriptItem(at=1, kind="stated", text="[web-researcher] Limit is 3 req/s."),),)
    overflow.follow(placed.key, client=Client(windows=windows), clock=clock, sleep=lambda s: None)
    assert handed and "Limit is 3 req/s." in handed[0][1] and "No answer" not in handed[0][1], [h[1][-80:] for h in handed]


def test_a_run_ended_there_without_answer_is_told_within_an_hour_not_24h(full, tmp_path, monkeypatch):
    line, folder = full
    placed = _placed(line, folder, tmp_path)
    clock, now = _clock()
    seen_at = []
    monkeypatch.setattr(overflow, "hand_back", lambda p, text, i: seen_at.append(now[0]) or messaging.Delivery(state="queued", text="", run_id=p.parent_run_id))
    windows = ((TranscriptItem(at=1, kind="error", text="run stopped there"),),)   # then every window empty
    overflow.follow(placed.key, client=Client(windows=windows), clock=clock, sleep=lambda s: None)
    assert seen_at and seen_at[0] <= 3600, f"asker first told at t={seen_at[:1]} s"


def test_long_poll_empty_windows_after_an_answer_end_on_quiet_and_hand_back_once(full, tmp_path, monkeypatch):
    line, folder = full
    placed = _placed(line, folder, tmp_path)
    handed = _handed(monkeypatch)
    clock, _ = _clock(step=20.0)
    client = Client(windows=((TranscriptItem(at=1, kind="final", text="done"),),))
    assert overflow.follow(placed.key, client=client, clock=clock, sleep=lambda s: None) == 1
    assert [m for _, _, m in handed] == [f"elsewhere-{placed.run_id}-1"] and client.asked <= 60, client.asked   # bounded: never a busy loop


def test_follower_that_never_started_leaves_the_asker_covered_or_told(full, tmp_path, monkeypatch):
    line, folder = full
    monkeypatch.setattr(reg, "start_participant", lambda *a, **k: (_ for _ in ()).throw(OSError("no fork")))
    handed = _handed(monkeypatch)
    placed = _placed(line, folder, tmp_path)
    assert isinstance(placed, overflow.Placed)
    assert overflow.placed_for("lead") or handed, "answer silently dropped: no follower, asker neither covered nor told"


def test_follower_crash_leaves_the_asker_covered_or_told(full, tmp_path, monkeypatch):
    line, folder = full
    handed = _handed(monkeypatch)
    _placed(line, folder, tmp_path)
    monkeypatch.setattr(overflow.Placed, "alive", lambda self: False)   # follower killed (OOM / reboot)
    assert overflow.placed_for("lead") or handed, "follower died: answer silently dropped"


@pytest.mark.parametrize("tail", [".", ":", ")", "»"])
def test_a_named_brief_followed_by_punctuation_is_carried(tmp_path, tail):
    out = tmp_path / ".galaius" / "out" / "briefs"
    out.mkdir(parents=True)
    (out / "B.md").write_text("BODY")
    assert "BODY" in overflow.carried(f"Read ~/.galaius/out/briefs/B.md{tail} then act", tmp_path)


def test_a_start_left_on_its_way_is_asked_again_under_its_key_by_the_follower_then_followed(full, tmp_path, monkeypatch):
    line, folder = full
    monkeypatch.setattr(overflow, "PLACE_PATIENCE", 0.0)
    slow = Client(refusal="in_progress")
    spawn = _spawn(folder)
    placed, _ = overflow.take(line, line.enter(spawn), spawn, client=slow, home=tmp_path)
    assert isinstance(placed, overflow.Placed) and placed.run_id == "" and placed.text
    handed = _handed(monkeypatch)
    clock, _ = _clock()
    keys: list[str] = []
    later = Client(windows=((TranscriptItem(at=1, kind="final", text="done there"),),))
    first_start = later.start
    later.start = lambda *a, key=None, **k: keys.append(key) or first_start(*a, **k)
    assert overflow.follow(placed.key, client=later, clock=clock, sleep=lambda s: None) == 1
    assert keys == [placed.key] and "done there" in handed[0][1]


def test_a_brief_named_by_a_windows_path_is_found():
    assert overflow._PATH.findall(r"brief C:\Users\me\.galaius\out\B.md. and ~/x/y, /a/b:") == [r"C:\Users\me\.galaius\out\B.md.", "~/x/y", "/a/b:"]



# Round-2 edges from the tester (7b4bece7).
def test_a_dead_follower_is_revived_by_the_machine_service_look_not_only_by_the_askers_close(full, tmp_path, monkeypatch):
    line, folder = full
    _placed(line, folder, tmp_path)
    started = []
    monkeypatch.setattr(overflow.Placed, "alive", lambda self: False)   # this PC rebooted while the asker waits, turn ended
    monkeypatch.setattr(reg, "start_participant", lambda *argv, **rest: started.append(argv) or (_ for _ in ()).throw(OSError("probe")))
    _handed(monkeypatch)
    overflow.revive()   # what the machine service runs at every look (handback EndWatch), beside SpawnLine.revive
    assert any("galaius.machine.peer.overflow" in argv for argv in started), "nothing revives it until the asker closes again"


def test_an_older_server_answering_empty_at_once_is_asked_at_most_once_per_wait(full, tmp_path, monkeypatch):
    line, folder = full
    placed = _placed(line, folder, tmp_path)
    _handed(monkeypatch)
    now = [0.0]

    def sleep(seconds):
        now[0] += seconds
    client = Client()
    monkeypatch.setattr(overflow, "FOLLOW_MAX_SECONDS", 3600.0)
    overflow.follow(placed.key, client=client, clock=lambda: now[0], sleep=sleep)
    assert client.asked <= 3600 / overflow.FOLLOW_WAIT_SECONDS + 1, client.asked


def test_a_revived_follower_hands_the_same_answer_under_the_same_id(full, tmp_path, monkeypatch):
    line, folder = full
    placed = _placed(line, folder, tmp_path)
    handed = _handed(monkeypatch)
    now = [0.0]

    def clock():
        now[0] += 400.0
        return now[0]
    windows = ((TranscriptItem(at=1, kind="final", text="first"),),)
    overflow.follow(placed.key, client=Client(windows=windows), clock=clock, sleep=lambda s: None)
    overflow._keep(placed)   # killed before its finally: entry left, a new follower reads from the start
    overflow.follow(placed.key, client=Client(windows=windows), clock=clock, sleep=lambda s: None)
    assert len({m for _, _, m in handed}) == 1, [m for _, _, m in handed]


# Round-3 edges from the tester (7b4bece7): the machine service's own look revives; two looks never start two followers.
def test_the_machine_service_tick_revives_a_dead_follower(full, tmp_path, monkeypatch):
    line, folder = full
    placed = _placed(line, folder, tmp_path)
    overflow._keep(placed.model_copy(update={"holder": 2**22 + 7, "holder_started": 1.0}))   # its follower gone (reboot)
    started = []
    monkeypatch.setattr(reg, "start_participant", lambda *argv, **rest: started.append(argv) or (_ for _ in ()).throw(OSError("probe")))
    _handed(monkeypatch)
    handback.EndWatch().tick()
    assert any("galaius.machine.peer.overflow" in argv for argv in started), started


@pytest.mark.parametrize("scale", [0, 134_096_012_345_678_000], ids=["native", "windows_filetime"])
def test_a_second_look_while_the_first_starts_its_follower_starts_none(full, tmp_path, monkeypatch, scale):
    """`windows_filetime`: a start as Windows says it (100 ns since 1601, odd past float's 2**53), kept exact."""
    real = overflow.process_started
    if scale:
        monkeypatch.setattr(overflow, "process_started", lambda pid: None if (started := real(pid)) is None else scale + 2 * started + 1)
    line, folder = full
    placed = _placed(line, folder, tmp_path)
    overflow._keep(placed.model_copy(update={"holder": 2**22 + 7, "holder_started": 1}))
    started = []

    def start(*argv, **rest):
        started.append(argv)
        if len(started) == 1:
            overflow.revive()   # another look (the asker's close) lands while this one starts the follower
        raise OSError("probe")
    monkeypatch.setattr(reg, "start_participant", start)
    _handed(monkeypatch)
    overflow.revive()
    assert len(started) == 1, f"{len(started)} followers started for one run"
