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
from galaius.config.settings import Config
from galaius.machine.peer import overflow, words
from galaius.machine.peer.client import PeerError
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


def _spawn(folder: Path, task: str = "find the vendor's limits", agent: str = "web-researcher", parent: str | None = "lead") -> Spawn:
    return Spawn(task=task, cwd=str(folder), agent=agent, parent_run_id=parent, session_id="s1")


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


@pytest.mark.parametrize(("agent", "parent", "other", "said"), [
    ("backend-engineer", "lead", OTHER, None),   # a role working from this PC's own work: the normal wait, said nowhere
    ("web-researcher", None, OTHER, None),       # nobody here to hand its report to
    ("web-researcher", "lead", PcState(id=uuid4(), name="Other PC", state="offline", why_not="not connected"), "Other PC: not connected"),
])
def test_a_spawn_stays_in_line_here_when_no_other_pc_may_take_it(full, tmp_path, agent, parent, other, said):
    line, folder = full
    spawn = _spawn(folder, agent=agent, parent=parent)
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
    assert overflow.follow(placed.run_id, client=client, clock=clock, sleep=lambda seconds: None) == 1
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
