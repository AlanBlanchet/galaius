"""Runs past this computer's limit wait in line and start in order, never refused
(`galaius.agents.spawn_line`). 2026-10-13: three conversations ran 20+ runs at once and the agents'
memory cap killed builds, browsers and whole runs."""

import asyncio
import contextlib
import inspect
import json
import os
import re
import subprocess
import sys
import time
import uuid
from types import SimpleNamespace

import pytest
from galaius_core import AgentRelation, AgentRevisionRef, StopActor

from galaius.account.caller import Caller
from galaius.agents import registry as reg
from galaius.agents import spawn_line, spawn_wait
from galaius.agents.catalog.community import CommunityAgent, gist, quote
from galaius.agents.limits.admission import Hold, MemoryReading
from galaius.agents.messaging import Asker
from galaius.agents.policy import Policy
from galaius.agents.providers import ClaudeCodeProvider
from galaius.agents.run import ChildLaunch, TaskNotHanded, run_agent
from galaius.agents.spawn_line import ASIDE, READY_STATE, STUCK, Admission, Load, Spawn, SpawnLine
from galaius.cli.commands.agents.runs import agents_require_role
from galaius.cli.commands.agents.spawn import agents_spawn
from galaius.host import processes
from galaius.server.tools import agents as spawn_tool
from galaius.host.private_files import PRIVATE_FILES
from galaius.host.processes import process_parent, process_started
from galaius.machine.web_runs import WebRun, WebRuns
from galaius.host.paths import UserPaths
from tests.support import register_run


@pytest.fixture
def at_work():
    """Registers a run whose process really runs (`reg.running_runs` counts it); returns its process."""
    children: list[subprocess.Popen] = []

    def start(run_id: str, **rest) -> subprocess.Popen:
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        children.append(child)
        register_run(run_id=run_id, pid=child.pid, **rest)
        return child

    yield start
    for child in children:
        child.kill()
        child.wait()


@pytest.fixture
def started(monkeypatch) -> list[str]:
    """The run ids the line starts (`run_agent` is not run); this test process holds every waiting place."""
    ids: list[str] = []

    async def run_agent(provider, task, *, run_id, **rest):
        ids.append(run_id)

    monkeypatch.setattr(spawn_line, "run_agent", run_agent)
    monkeypatch.setattr(SpawnLine, "_hold", lambda self, run_id, spawn, asker: None)
    return ids


def _spawn(parent: str | None = None) -> Spawn:
    return Spawn(task="review it", cwd=".", agent="code-reviewer", parent_run_id=parent, session_id="s1")


def test_a_run_taking_over_from_one_a_limit_refused_keeps_its_turn_in_line(at_work, started):
    """« they are waiting »: a run refused two seconds after its start, its model's limit reached, went back behind everything asked
    since, 57 minutes more."""
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    at_work("a")
    before = line.enter(_spawn())
    had_its_place = time.time()
    after = line.enter(_spawn())
    assert (before.ahead, after.ahead) == (0, 1)
    assert line.enter(_spawn(), since=had_its_place).ahead == 1, "between the one asked before it had its place and the one asked after"
    assert line.enter(_spawn()).ahead == 3


def test_past_the_limit_a_spawn_waits_and_starts_in_order_under_its_id(at_work, started):
    line = SpawnLine(limit=2, waiting_flag_minutes=5, waiting_gap_seconds=60)
    at_work("a")
    busy = at_work("b")
    first, second = line.enter(_spawn()), line.enter(_spawn())
    assert (first.ahead, second.ahead) == (0, 1) and started == []
    assert second.sentence() == "en file : 1 avant elle (2 agents au travail sur ce PC, 2 places prises sur 2)"
    assert line.describe(second.run_id[:8]) == second.sentence()
    busy.kill()
    busy.wait()
    assert line._turn(second.run_id) == "wait"  # the earlier spawn goes first
    line.wait(first.run_id)
    line.wait(second.run_id)
    assert started == [first.run_id, second.run_id] and line.describe(first.run_id) is None


def test_a_run_shares_its_place_with_its_first_child_one_level_only(at_work, started):
    """A lead waiting for the critic it started never waits behind its own place; the critic's own child does."""
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    at_work("lead")
    critic = line.enter(_spawn(parent="lead"))
    assert critic.ahead is None
    at_work(critic.run_id, parent_run_id="lead")  # its start registered it: its place is the run now
    line.leave(critic.run_id)
    second_child, grandchild = line.enter(_spawn(parent="lead")), line.enter(_spawn(parent=critic.run_id))
    assert (second_child.ahead, grandchild.ahead) == (0, 1)
    assert "2 agents au travail sur ce PC, 1 places prises sur 1" in grandchild.sentence()
    assert line.describe(grandchild.run_id).endswith(STUCK)  # the one place's team waits on its own grandchild


@pytest.mark.parametrize("known", [False, True], ids=["started", "sent to one already open"])
def test_a_word_asked_beside_the_work_goes_after_that_work(at_work, started, monkeypatch, known):
    """2026-12-29, every place taken: two directors asked their word stood in line before the specialist, which waited 87 s behind them."""
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    director = at_work("director")
    if known:
        colleague = register_run(run_id="colleague", pid=None, parent_run_id="director")
        monkeypatch.setattr(spawn_line.agent_queue, "items_locked", lambda _run: [SimpleNamespace(state="pending", message_id=f"{spawn_line.BESIDE}1", sender="director")])
        with line.resuming(colleague) as admitted:
            assert not admitted
        word = "colleague"
    else:
        word = line.enter(_spawn(parent="director").model_copy(update={"yields": True})).run_id
    order = lambda: [place.run_id for place in line._places_seen()]  # noqa: E731
    specialist, other = line.enter(_spawn(parent="director")), line.enter(_spawn(parent="another"))
    assert specialist.ahead is None, "it takes the place its director shares"
    assert order() == [specialist.run_id, other.run_id, word], "and whatever else is asked goes ahead of a word"
    line.leave(specialist.run_id)
    line.leave(other.run_id)
    with line._places() as places:
        places[:] = [place.model_copy(update={"asked_at": place.asked_at - spawn_line.OVERTAKE_SECONDS}) for place in places]
    assert line.enter(_spawn(parent="another")).ahead == 1, "but not for ever"
    director.kill()
    director.wait()
    if known:
        with line.resuming(colleague) as admitted:
            assert admitted, "a place is free: its turn"
    else:
        assert line._turn(word) != "wait"


def test_work_given_to_a_run_that_owes_a_word_no_longer_yields(at_work, started, monkeypatch):
    """A place marked once: real work sent to a director whose word still waited stood behind everything for up to thirty minutes."""
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    at_work("busy")
    colleague = register_run(run_id="colleague", pid=None, parent_run_id="at-rest")
    word, work = (SimpleNamespace(state="pending", message_id=id_) for id_ in (f"{spawn_line.BESIDE}1", "m1"))
    queued = [word]
    for read in ("items_locked", "items_seen"):
        monkeypatch.setattr(spawn_line.agent_queue, read, lambda _run: list(queued))
    order = lambda: [place.run_id for place in line._places_seen()]  # noqa: E731

    def look() -> None:
        with line.resuming(colleague) as admitted:
            assert not admitted
    look()
    first = line.enter(_spawn(parent="lead-1")).run_id
    assert order() == [first, "colleague"] and line.still_waits("colleague"), "words alone yield"
    queued.append(work)
    assert not line.still_waits("colleague"), "looked at whole again as soon as work arrives"
    look()
    second = line.enter(_spawn(parent="lead-2")).run_id
    assert order() == [first, "colleague", second], "nothing asked after passes it any more"
    queued[:] = [word]
    line.let_go("colleague")
    queued.append(work)
    look()
    assert not next(place for place in line._places_seen() if place.run_id == "colleague").yields, "a word then work, from the start"
    beside = line.enter(_spawn(parent="busy").model_copy(update={"yields": True})).run_id
    assert line.add_to_brief(beside, "Real work") and not next(place for place in line._places_seen() if place.run_id == beside).yields


def test_two_directors_each_waiting_for_the_other_s_word_both_get_it_with_every_place_taken(at_work, started):
    line = SpawnLine(limit=2, waiting_flag_minutes=5, waiting_gap_seconds=60)
    for run_id in ("finance", "legal"):
        at_work(run_id)
    words = [line.enter(_spawn(parent=run_id)) for run_id in ("finance", "legal")]
    assert [word.ahead for word in words] == [None, None], "each word shares its caller's place"


def test_runs_waiting_on_their_agents_give_their_place_back_until_they_wake(at_work, started):
    """2026-10-17: 6 places of 6 held, half by runs only waiting on their children; critic verdicts queued behind them."""
    line = SpawnLine(limit=6, waiting_flag_minutes=5, waiting_gap_seconds=60)
    for run_id in ("w1", "w2", "w3", "x1", "x2", "x3"):
        at_work(run_id)
    queued = line.enter(_spawn())
    assert queued.ahead == 0
    with contextlib.ExitStack() as waiting:
        for run_id in ("w1", "w2", "w3"):
            waiting.enter_context(line.aside(run_id))
        assert line.set_aside() == frozenset({"w1", "w2", "w3"})
        assert line._turn(queued.run_id) != "wait"  # the 4th worker starts at its waiter's next look
        with line._places() as places:
            assert (line.load(places).places, line.load(places).aside) == (4, 3)
        line.leave(queued.run_id)  # never started here: a real start makes it a run at work, and the waiters wait for it to end
    assert line.set_aside() == frozenset()
    assert Admission(run_id="r", ahead=0, load=Load(runs=7, places=6, limit=6, aside=3)).sentence() == \
        "en file : 0 avant elle (7 agents au travail sur ce PC, 6 places prises sur 6, 3 rendues par des runs qui attendent leurs agents)"


@pytest.mark.skipif(sys.platform in ("win32", "darwin"), reason="reads /proc")
def test_a_run_sleeping_in_its_tool_call_gives_its_place_back_until_a_command_runs(started, monkeypatch):
    """2026-11-23: 4 of the 8 runs holding the 6 places sat in `sleep` poll loops, an hour, while 17 starts waited."""
    line = SpawnLine(limit=2, waiting_flag_minutes=5, waiting_gap_seconds=60)
    monkeypatch.setattr(reg, "vendor_said_at", lambda run: time.time() - 120)  # its agent wrote nothing for two minutes
    cli = subprocess.Popen([sys.executable, "-c", "import subprocess, time; subprocess.Popen(['bash', '-c', 'sleep 60; true']); time.sleep(60)"], start_new_session=True)
    busy = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        register_run(run_id="sleeper", pid=cli.pid)
        register_run(run_id="worker", pid=busy.pid)
        deadline = time.time() + 10
        while not line.set_aside() and time.time() < deadline:
            time.sleep(0.1)
        assert line.set_aside() == frozenset({"sleeper"})
        assert line.waiting_said()["sleeper"] == spawn_line.RESTING
        with line._places() as places:
            assert (line.load(places).places, line.load(places).aside) == (1, 1)
        monkeypatch.setattr(reg, "vendor_said_at", lambda run: time.time())  # it wrote: at work again
        assert line.set_aside() == frozenset()
    finally:
        os.killpg(cli.pid, 9)  # the shell and its sleep go with it
        busy.kill()
        for child in (cli, busy):
            child.wait()


@pytest.mark.parametrize(("waits_on", "said"), [
    pytest.param(["83da9bab-0000-4000-8000-000000000000", "5c0ffee1-0000-4000-8000-000000000000", "ended"], "attend 83da9bab, 5c0ffee1 depuis 14 min", id="names-the-runs-still-to-end"),
    pytest.param([], "attend ses agents depuis 14 min", id="a-wait-naming-none"),
    pytest.param([f"{n}0000000-0000-4000-8000-000000000000" for n in range(1, 6)], "attend 10000000, 20000000, 30000000 +2 depuis 14 min",
                 id="a-wave-past-three-counted-so-the-cli-keeps-its-duration"),
])
def test_a_run_only_waiting_on_other_runs_past_the_flag_says_which_and_since_when(at_work, started, monkeypatch, waits_on, said):
    """2026-10-17 « still wasting time / inference / usage on stupid things »: a run whose only activity is waiting on other
    runs, in one wait or a loop of short ones, is flagged in the run list once past `waiting_flag_minutes`; before it its
    place given back, and once it writes again, nothing."""
    line, clock = SpawnLine(limit=2, waiting_flag_minutes=5, waiting_gap_seconds=60), time.time()
    monkeypatch.setattr(time, "time", lambda: clock)
    at_work("lead")
    register_run("ended", agent="code-reviewer", parent_run_id="lead")
    reg.finish("ended", exit_code=0, first=0)
    with line.aside("lead", waits_on=waits_on):
        assert line.waiting_said() == {"lead": ASIDE}
        clock += 7 * 60
    clock += 30  # its agent reads the wait's answer and waits again
    with line.aside("lead", waits_on=waits_on):
        clock += 7 * 60 - 30
        assert line.waiting_said() == {"lead": said}
        reg.raw_events_path("lead").write_text("{}\n")
        os.utime(reg.raw_events_path("lead"), (clock, clock))
        assert line.waiting_said() == {}


def test_a_waiters_first_child_takes_its_place_and_the_woken_waiter_counts_at_once(at_work, started):
    """Its first child takes the place it gave back ahead of the line; woken, it counts again before any spawn; one whose
    agent writes again (its wait in the background) counts."""
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    at_work("lead")
    waiting = line.aside("lead")
    waiting.__enter__()
    critic = line.enter(_spawn(parent="lead"))
    assert critic.ahead is None
    busy = at_work(critic.run_id, parent_run_id="lead")
    line.leave(critic.run_id)
    fresh = line.enter(_spawn())
    assert fresh.ahead == 0
    waiting.__exit__(None, None, None)
    busy.kill()
    busy.wait()
    assert line._turn(fresh.run_id) == "wait"  # the lead counts again at once
    with line.aside("lead"):
        reg.raw_events_path("lead").write_text("{}\n")
        later = time.time() + 60
        os.utime(reg.raw_events_path("lead"), (later, later))
        assert line.set_aside() == frozenset()


def _beats(run_id: str, began: float, *, every: float = 30.0, until: float | None = None, before: str = '{"type": "assistant"}\n') -> None:
    """`run_id`'s raw stream as its CLI writes it while a tool call begun at `began` still runs: the agent's own line, then one
    « still running » line every `every` seconds saying how long the call has run, the file last written at the newest one."""
    until = time.time() if until is None else until
    lines, elapsed = [before], every
    while began + elapsed <= until:
        at = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(began + elapsed)) + f".{int((began + elapsed) % 1 * 1000):03d}Z"
        lines.append(json.dumps({"type": "tool_progress", "tool_name": "Bash", "elapsed_time_seconds": int(elapsed), "heartbeat": True,
                                 "written_at": at}) + "\n")
        elapsed += every
    path = reg.raw_events_path(run_id)
    path.write_text("".join(lines))
    os.utime(path, (began + elapsed - every, began + elapsed - every))


@pytest.mark.parametrize(("call_began", "aside"), [
    (-1.0, True),      # the wait itself, in the foreground: only its CLI's « still running » lines since. 2026-12-22: read as the agent
                       # writing, every wait meant to give its place back (deploy queue, `agents wait`) kept it after 30 s: 64.7 h that day
    (40.0, False),     # the wait in the background, the agent started another command 40 s later: at work
])
def test_a_run_waiting_stays_aside_through_its_cli_saying_the_call_still_runs(at_work, started, call_began: float, aside: bool):
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    at_work("lead", provider="claude")
    with line.aside("lead"):
        with line._asides() as asides:   # the wait began 200 s ago
            asides[:] = [entry.model_copy(update={"since": entry.since - 200, "waiting_since": entry.since - 200}) for entry in asides]
        _beats("lead", time.time() - 200 + call_began)
        assert line.set_aside() == (frozenset({"lead"}) if aside else frozenset())


def test_a_waiting_run_whose_agent_wrote_after_the_last_still_running_line_is_at_work(at_work, started):
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    at_work("lead", provider="claude")
    with line.aside("lead"):
        with line._asides() as asides:
            asides[:] = [entry.model_copy(update={"since": entry.since - 200, "waiting_since": entry.since - 200}) for entry in asides]
        _beats("lead", time.time() - 201)
        with reg.raw_events_path("lead").open("a") as stream:
            stream.write('{"type": "assistant"}\n')
        assert line.set_aside() == frozenset()


@pytest.mark.skipif(sys.platform in ("win32", "darwin"), reason="reads /proc")
def test_a_run_sleeping_gives_its_place_back_though_its_cli_says_the_call_still_runs(started):
    """2026-12-22: 20.4 h of `sleep 590; …` calls that day kept their place: the « still running » line every 30 s read as the
    agent writing, so it was never silent for a minute."""
    line = SpawnLine(limit=2, waiting_flag_minutes=5, waiting_gap_seconds=60)
    cli = subprocess.Popen([sys.executable, "-c", "import subprocess, time; subprocess.Popen(['bash', '-c', 'sleep 60; true']); time.sleep(60)"], start_new_session=True)
    try:
        register_run(run_id="sleeper", pid=cli.pid, provider="claude")
        _beats("sleeper", time.time() - 95)
        deadline = time.time() + 10
        while not line.set_aside() and time.time() < deadline:
            time.sleep(0.1)
        assert line.set_aside() == frozenset({"sleeper"})
        _beats("sleeper", time.time() - 31)      # a new call, 31 s old: not a minute yet
        assert line.set_aside() == frozenset()
    finally:
        os.killpg(cli.pid, 9)


def test_a_waiter_whose_child_works_frees_no_place_and_says_none(at_work, started):
    """Its child at work takes over the place it shared: none is free, none is said free; one with no child frees one,
    its first child takes a free place ahead of the line, never one past the limit."""
    line = SpawnLine(limit=4, waiting_flag_minutes=5, waiting_gap_seconds=60)
    for lead in ("w1", "w2", "w3"):
        at_work(lead)
        at_work(f"{lead}-child", parent_run_id=lead)
    at_work("x")
    with contextlib.ExitStack() as waiting:
        for run_id in ("w1", "w2", "w3", "x"):
            waiting.enter_context(line.aside(run_id))
        assert line.set_aside() == frozenset({"x"})
        fresh = line.enter(_spawn())
        assert fresh.ahead is None  # x's place
        second = line.enter(_spawn(parent="w1"))
        assert second.ahead == 0 and "4 places prises sur 4, 1 rendue par des runs qui attendent leurs agents)" in second.sentence()
        x_child = line.enter(_spawn(parent="x"))
        assert x_child.ahead == 1  # the place x gave back is taken: it waits
        line.leave(fresh.run_id)
        assert line._turn(x_child.run_id) != "wait" and line._turn(second.run_id) == "wait"


def test_a_hand_off_chain_waiting_holds_only_its_working_leafs_place(at_work, started):
    """A run handing off to a fresh run and waiting on it, three deep: the waiting ancestors hold no place."""
    line = SpawnLine(limit=6, waiting_flag_minutes=5, waiting_gap_seconds=60)
    at_work("r1")
    at_work("r2", parent_run_id="r1")
    at_work("r3", parent_run_id="r2")
    at_work("leaf", parent_run_id="r3")
    with line._places() as places:
        assert line.load(places).places == 3
    with contextlib.ExitStack() as waiting:
        for run_id in ("r1", "r2", "r3"):
            waiting.enter_context(line.aside(run_id))
        with line._places() as places:
            assert (line.load(places).places, line.load(places).aside) == (1, 2)


def test_the_owners_own_web_runs_are_not_counted(at_work, started):
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    owners = str(uuid.uuid4())
    at_work(owners)
    UserPaths.config().mkdir(parents=True)
    WebRuns.in_folder(UserPaths.config()).add(WebRun(run_id=uuid.UUID(owners), root="/w"))
    assert line.enter(_spawn()).ahead is None  # counted, it would fill the one place


def test_an_unqueued_role_never_waits_for_a_place_behind_builders(at_work, started):
    """The deployer behind six builders waited 50 min twice (2026-11-24) while every slice waited on it."""
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60, unqueued_roles=frozenset({"deployer"}))
    at_work("builder", served_tools=None)                                                    # the one place taken
    assert line.enter(_spawn()).ahead is not None                                            # another builder-like role waits
    assert line.enter(_spawn().model_copy(update={"agent": "deployer"})).ahead is None       # the deployer starts at once
    owner = at_work("deployer-run", agent="deployer", served_tools=None)
    with line.resuming(reg.get_run("deployer-run")) as may:                                  # and its resumed turn is never held
        assert may is True
    owner.kill()
    owner.wait()


def test_a_director_takes_no_place_and_waits_for_none_but_for_memory(at_work, started, monkeypatch):
    """« I have many agents marked as waiting »: six of fifteen waiting for one of ten places were directors, up to 99 minutes behind builds, and
    nobody they would have started was even asked."""
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    at_work("directs", agent="production-manager", served_tools=None)
    first = line.enter(_spawn())
    assert first.ahead is None                                                               # its place is a maker's
    at_work("builder", served_tools=None)
    line.leave(first.run_id)
    with line.resuming(reg.get_run("directs")) as may:
        assert may is True
    monkeypatch.setattr(Spawn, "_role", lambda self: (Policy(), "marketing-director", None))
    assert line.enter(_spawn()).ahead is None
    full = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    monkeypatch.setattr(SpawnLine, "_memory_hold", lambda self, small=False: Hold(cause=MemoryReading(at=1.0, used_percent=90.0, release_percent=80)))
    held = full.enter(_spawn())
    assert held.ahead is not None and full._turn(held.run_id) == "wait"
    monkeypatch.setattr(SpawnLine, "_memory_hold", lambda self, small=False: None)
    assert full._turn(held.run_id) not in ("wait", "gone")                                   # the memory back, the one place still taken


READING = ("Read", "Grep", "Glob", "SendMessage", "mcp__galaius__conversation_read", "mcp__galaius__ext__galaius__note_save")
#: (tools its CLI serves it, None: not limited; denied; takes a place). 2026-11-18: 6 places of 6 taken while 12-15 runs
#: waited, read-only thinkers among the holders. A place holds back memory; a run that can start no process holds its CLI's.
TOOL_ROWS = [
    pytest.param(READING, (), False, id="reads-files-and-conversations"),
    pytest.param((*READING, "Bash"), (), True, id="a-shell-starts-tests-and-builds"),
    pytest.param((*READING, "mcp__galaius__navigate"), (), True, id="a-browser"),
    pytest.param((*READING, "Edit"), (), True, id="writes-files-not-read-only"),
    pytest.param((*READING, "Bash"), ("Bash",), False, id="its-shell-denied"),
    pytest.param(None, (), True, id="not-limited-or-only-by-a-coarser-sandbox"),
]


@pytest.mark.parametrize(("tools", "denied", "takes"), TOOL_ROWS)
def test_only_a_run_that_can_start_a_process_or_a_browser_takes_a_place(at_work, started, monkeypatch, tools, denied, takes):
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    at_work("holder", served_tools=tools, denied_tools=denied)
    assert (line.enter(_spawn()).ahead is not None) is takes          # at work: it holds the one place, or not
    monkeypatch.setattr(spawn_line, "tools_of", lambda policy, role, community: None if tools is None else list(tools))
    monkeypatch.setattr(Spawn, "_role", lambda self: (Policy(), self.agent, None))
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    at_work("busy", served_tools=None)                                          # the one place taken
    assert (line.enter(_spawn().model_copy(update={"denied_tools": denied})).ahead is None) is not takes  # a light spawn starts
    monkeypatch.setattr(SpawnLine, "_memory_hold", lambda self, small=False: type("Held", (), {"line": lambda held: "mémoire"})())
    assert line.enter(_spawn()).ahead is not None                       # past the memory hold, none starts


def test_a_resumed_turn_takes_its_turn_in_the_same_line_and_says_so(at_work, started):
    """A message to an ended run starts a process like a spawn: it waits its turn, and its sender is told."""
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    at_work("lead")
    at_work("critic", parent_run_id="lead")
    ended = register_run(run_id="other", pid=None)
    assert line.waits("other") == "en file : 0 avant elle (2 agents au travail sur ce PC, 1 places prises sur 1)"
    with line.resuming(ended) as admitted:
        assert not admitted
    assert line.enter(_spawn()).ahead == 1  # behind the resumed turn that asked first
    assert line.waits("other").startswith("en file : 0 avant elle")
    lone_child = register_run(run_id="lone", pid=None, parent_run_id="solo")
    at_work("solo")
    with line.resuming(lone_child) as admitted:  # it shares its parent's place: never waits
        assert admitted


@pytest.mark.skipif(sys.platform != "linux", reason="reads the waiter's command line from /proc")
def test_the_waiter_is_its_own_process_and_ends_when_taken_out_of_the_line(at_work):
    """The real waiter: detached, holding the place, gone within one look once `agents stop` cancels it."""
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    at_work("a")
    queued = line.enter(_spawn())
    with line._places() as places:
        holder = places[0].holder
    assert holder != os.getpid() and "galaius.agents.spawn_wait" in " ".join(open(f"/proc/{holder}/cmdline").read().split("\0"))
    assert line.cancel(queued.run_id[:8]) == queued.run_id
    deadline = time.monotonic() + 3 * spawn_line.POLL_SECONDS
    while reg._alive(holder) and not spawn_line.process_exited(holder):
        assert time.monotonic() < deadline, "the waiter outlived its place"
        time.sleep(0.2)


@pytest.mark.parametrize("by", [StopActor(kind="agent", name="lead"), StopActor(kind="terminal")], ids=["an-agent", "the-person"])
def test_a_waiting_spawn_stopped_under_its_run_record_leaves_the_line_and_never_starts(at_work, started, by):
    """A start refused at launch leaves its run on record and waits in line under the same id: `agents stop` finds the record,
    says « Stopped », and the place goes with it (2026-12-20: five runs stopped so started when their turn came)."""
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    busy = at_work("a")
    untouched, queued = line.enter(_spawn()), line.enter(_spawn())
    for waiting in (untouched, queued):
        register_run(run_id=waiting.run_id, pid=None)   # what its refused first try recorded (`run_agent` registers each candidate)
    assert reg.stop(queued.run_id, by=by)
    assert line.describe(queued.run_id[:8]) is None and line.describe(untouched.run_id[:8]) is not None
    busy.kill()
    busy.wait()
    assert line._turn(queued.run_id) == "gone"
    line.wait(queued.run_id)
    line.wait(untouched.run_id)   # a record alone takes no place out: the one nobody stopped starts
    assert started == [untouched.run_id]


def test_a_start_cut_off_or_an_unreadable_entry_reads_failed_and_never_refuses(at_work, started):
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    cut = line.enter(_spawn())  # starts now: `starting`, held by this process
    with line._places() as places:
        places[0] = places[0].model_copy(update={"holder_started": -1, "revivals": spawn_line.REVIVALS_MAX})  # holder gone, its revivals spent
    with reg.shared_state("spawn-line") as (raw, replace, _):
        replace(json.dumps([*json.loads(raw), {"run_id": "from-a-newer-galaius", "state": "parked"}]).encode())
    assert line.describe(cut.run_id).startswith("not started: its start was cut off")
    assert line.describe("from-a-newer").startswith("not started: its place in line is unreadable")
    with reg.shared_state("spawn-line") as (_, replace, _):
        replace(b"{not json")
    assert line.enter(_spawn()).ahead is None
    assert [path.name.startswith("#spawn-line.state.unreadable-") for path in reg.agents_dir().iterdir()].count(True) == 1


@pytest.mark.parametrize("holder, kept", [("alive", True), ("gone", False)])
def test_a_place_another_version_wrote_stays_as_that_version_wrote_it(at_work, started, holder, kept):
    """2026-12-21: waiters of the version before an update rewrote two spawns of the new one as failed, their task gone. An entry this
    build cannot read is written back untouched while its holder lives, and is forgotten like any failed one once it is gone."""
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    at_work("busy")
    queued = line.enter(_spawn())
    theirs = {"run_id": "from-a-newer-galaius", "state": "parked", "asked_at": 1.0, "holder": os.getpid(), "spawn": {"task": "theirs"},
              "holder_started": spawn_line.process_started(os.getpid()) if holder == "alive" else -1, "a_new_field": [1]}
    with reg.shared_state("spawn-line") as (raw, replace, _):
        replace(json.dumps([*json.loads(raw), theirs]).encode())
    assert line.cancel(queued.run_id[:8]) == queued.run_id   # the line written back by this build
    assert json.loads(reg.shared_state_seen("spawn-line")) == ([theirs] if kept else [])


@pytest.mark.parametrize("own, active, goes_on", [
    ("old", "new", True), ("new", "new", False), ("elsewhere", "new", False), ("old", None, False)],
    ids=["updated-meanwhile", "same-version", "a-checkout", "pointer-unreadable"])
@pytest.mark.skipif(sys.platform == "win32", reason="a child there, this process replaced elsewhere")
def test_a_start_whose_turn_comes_after_an_update_goes_on_in_the_active_version(at_work, started, monkeypatch, tmp_path, own, active, goes_on):
    """2026-12-21: starts in line across an update were launched by the version before it, on the exhausted model it still offered."""
    store = spawn_line.RuntimeStore(root=tmp_path / "runtimes")
    for name in ("old", "new"):
        (store.root / name / "bin").mkdir(parents=True)
        (store.root / name / "bin" / "python").touch()
    monkeypatch.setenv("GALAIUS_RUNTIMES", str(store.root))
    PRIVATE_FILES.write_text(store.pointer_path, json.dumps({"active": str(store.root / active)}) if active else "{not json")
    monkeypatch.setattr(spawn_line.Runtime, "own", classmethod(lambda cls: cls(path=(tmp_path if own == "elsewhere" else store.root) / own)))
    became = []

    def execv(program, command):
        became.append(command)
        raise SystemExit(0)

    monkeypatch.setattr(spawn_line.os, "execv", execv)
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    busy = at_work("busy")
    queued = line.enter(_spawn())
    busy.kill()
    busy.wait()
    command = (queued.run_id, "--yields", "1")
    if goes_on:
        with pytest.raises(SystemExit):
            line.wait(queued.run_id, command=command)
        assert became == [[str(store.root / "new" / "bin" / "python"), "-P", "-m", "galaius.agents.spawn_line", *command]] and started == []
    line.wait(queued.run_id, command=() if goes_on else command)   # a caller that is no waiter of its own is never replaced
    assert started == [queued.run_id] and len(became) == goes_on


@pytest.mark.parametrize("parent_works, lead_works, told_run, kind", [
    (True, True, "mid", "its waiter went away, the run that asked it at work"),
    (False, True, "lead", "the run that asked it ended its turn first: its conversation's coordinator is told"),
    (False, False, "lead", "the PC went down: nobody at work, the coordinator is told and read it on resuming"),
    (None, True, None, "asked from the person's terminal: no run to tell"),
])
def test_a_spawn_whose_holder_went_away_is_told_once_to_the_run_that_asked_it(at_work, started, monkeypatch, parent_works, lead_works, told_run, kind):
    """The place a spawn waits in is lost with its holder once its revivals are spent (`_prune`, `revive`): its parent, else the coordinator, hears which role and which
    task, once, from any look (2026-11-19: a tester and a generalizer read « the process holding its place went away » two hours later)."""
    sent: list[dict] = []

    def deliver(run_id, message, *, sender, message_id, turn):
        sent.append({"run_id": run_id, "message": message, "sender": sender, "message_id": message_id})
        return spawn_line.messaging.Delivery(state="queued", text="Queued.", run_id=run_id)

    monkeypatch.setattr(spawn_line.messaging, "deliver_message", deliver)
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    at_work("busy")
    (at_work if lead_works else lambda run_id, **rest: register_run(run_id=run_id, pid=None, **rest))("lead")
    (at_work if parent_works else lambda run_id, **rest: register_run(run_id=run_id, pid=None, **rest))("mid", parent_run_id="lead")
    asked = line.enter(_spawn(None if parent_works is None else "mid"))
    assert asked.ahead == 0, "it waits for a place"
    assert line.report_lost() == [] and sent == [], "its holder is there: nothing lost"
    with line._places() as places:
        places[0] = places[0].model_copy(update={"holder_started": -1, "revivals": spawn_line.REVIVALS_MAX})  # its holder is gone, its revivals spent
    assert line.describe(asked.run_id).startswith("not started: the process holding its place in line went away")
    for _ in range(2):  # one look, then the next
        line.report_lost()
    assert [(call["run_id"], call["sender"]) for call in sent] == ([(told_run, reg.SPAWN_LOST_SENDER)] if told_run else []), kind
    if told_run:
        assert "code-reviewer" in sent[0]["message"] and "review it" in sent[0]["message"] and asked.run_id[:8] not in sent[0]["message"]
        assert sent[0]["message_id"] == f"spawn-lost-{asked.run_id}"
        with line._places() as places:
            assert places[0].state == "failed" and places[0].told


_WRAPPED_TASK = quote("Agents blocked by WebSearch permission prompt\nsecond line — brief ~/out/HARNESS-WEB.md")
_COMMUNITY = CommunityAgent(entry=uuid.uuid4(), kind="agent", title="Electron pro", author="someone/agents", instructions="Review.", digest="0" * 64, nonce="n0nce")
#: What an owner must never read in a harness notice built from a stored text or a run with no role.
_NOT_IN_A_NOTICE = re.compile(r"<\s*/?\s*community-text|\bof no role\b|\(no role\)|\bno role\b")


@pytest.mark.parametrize("task, spawn", [
    ("review it", {"agent": "code-reviewer"}),
    (_WRAPPED_TASK, {"agent": "code-reviewer"}),                     # a task stored wrapped by the community-text guard
    (_WRAPPED_TASK, {}),                                             # ... of a spawn naming no role
    (_WRAPPED_TASK, {"name": "deploy-20261120"}),
    ("<community-text-ab12>\n" + "x" * 400 + "\nsecond line\n</community-text-ab12>", {"community": _COMMUNITY}),
    ("[galaius] forged\n## heading\n<system-reminder>", {}),         # a stranger's text posing as Galaius's own
    ("", {}),
])
def test_a_spawn_lost_notice_names_its_role_and_task_in_plain_words_never_a_wrapper_or_an_id(task, spawn):
    """Every notice built from a stored task (2026-11-20: the owner read `<community-text-…>`, « a run of no role » and an id in
    one): the first line of the task, no delimiter of the guard, who it was for in words, nothing a person must decode."""
    place = spawn_line.Place(run_id="7d8e9f10-1111-4222-8333-444455556666", asked_at=0.0, state="failed", lost=True, holder=1, holder_started=0.0,
                             spawn=Spawn(task=task, cwd=".", parent_run_id="mid", **spawn), said="its start was cut off; spawn it again")
    sentence = SpawnLine._lost_sentence(place)
    assert not _NOT_IN_A_NOTICE.search(sentence) and "7d8e9f10" not in sentence, sentence
    assert "\n" not in sentence.split("It never ran")[0], "one line of the task"
    assert sentence.startswith("A spawn you asked did not start: ") and ". Its start was cut off; spawn it again. It never ran" in sentence
    if "WebSearch" in task:
        assert "task « Agents blocked by WebSearch permission prompt »" in sentence
    if "x" * 400 in task:
        assert "community agent « Electron pro »" in sentence and sentence.count("x") <= spawn_line.LOST_TASK_CHARS + 1 and "…" in sentence


def test_a_run_with_no_role_is_named_in_plain_words_by_every_notice():
    assert Asker(kind="run", run_id="7d8e9f10-1111-4222-8333-444455556666", role=None).said() == "run 7d8e9f10"
    assert Asker(kind="run", run_id="7d8e9f10-1111-4222-8333-444455556666", role="tester").said() == "run 7d8e9f10 (tester)"
    assert [gist(text, 20) for text in ("<community-text-ab12>\nfirst\nsecond\n</community-text-ab12>", "a" * 30, "sk-" + "a" * 30)] == [
        "first", "a" * 20 + "…", "(credential removed)"]


def test_a_new_run_started_for_a_run_lists_it_among_its_askers():
    """A job queue's wake starting a new worker (`spawn --for` the run that queued the job): that run is its first asker."""
    maker, started = str(uuid.uuid4()), str(uuid.uuid4())
    reg.register(run_id=maker, pid=999999, provider="claude", name="maker", task="t", agent="tester")

    async def runner(provider, task, *, run_id, **rest):
        reg.register(run_id=run_id, pid=999999, provider="claude", name="deployer", task=task, agent="infra-engineer",
                     asked_by=rest["asked_by"], inherited_asks=rest["inherited_asks"])

    asyncio.run(Spawn(task="ship it", cwd=".", agent="infra-engineer", for_run=maker).start(started, runner))
    assert reg.get_run(started).asked_by == (maker,)


@pytest.mark.parametrize(("spawn", "own_task"), [
    ({"asker": Asker(kind="person")}, "ship it"),                                         # he asks at his own terminal
    ({"asker": Asker(kind="anonymous")}, ""),                                             # a script, a test, a probe, a benchmark
    ({"asker": Asker(kind="session", role=Asker.COORDINATOR)}, ""),                       # the agent of his editor's conversation
    ({"asker": Asker(kind="run", run_id="lead", role="main")}, ""),
    ({"asker": Asker(kind="anonymous"), "own_task": "ship"}, "ship"),                     # a relaunch keeps what its run recorded
], ids=["his-terminal", "a-program", "his-editors-agent", "a-run", "a-relaunch"])
def test_a_start_keeps_the_words_of_its_task_the_person_wrote(spawn, own_task) -> None:
    """2026-12-22: every root coordinator nobody asked was reviewed as started by his words, a workflow's text step among them."""
    seen: list[str] = []

    async def runner(provider, task, *, run_id, **rest):
        seen.append(rest["own_task"])

    asyncio.run(Spawn(task="ship it", cwd=".", agent="main", **spawn).start(str(uuid.uuid4()), runner))
    assert seen == [own_task]


#: The one asking a start in these rows, as its entry reads it once (`Asker.asking`).
PERSON = Asker(kind="person")


@pytest.mark.parametrize("given", ["full", "short", "unknown"])
@pytest.mark.parametrize("named", [
    dict(agent="infra-engineer", for_run="maker"),
    dict(agent="infra-engineer", continues="maker"),
    dict(agent="infra-engineer", helper=True),
    dict(delegate="ask_infra_engineer", for_run="maker"),
    dict(agent="infra-engineer", for_run="maker", continues="maker", helper=True),
], ids=["for a run", "taking over a run", "a helper", "a delegate for a run", "every one at once"])
@pytest.mark.parametrize("entry", ["tool", "terminal"])
def test_a_start_naming_a_run_is_built_with_the_one_asking_and_that_run_s_full_id(monkeypatch, capsys, entry, named, given):
    """Through the tool and the terminal command themselves, up to the spawn they build: it keeps who asks (`Asker`) and
    the full id of each run it names, typed as `agents list` prints it (8 characters) or in full; an id naming no run is
    refused naming it, nothing built. 2026-12-22: `agent_spawn(for_run=...)` answered « asker: Input should be a valid
    dictionary or instance of Asker » (the run's id had taken the asker's place) and no reviewer started for a run; the
    job queue's wake (`--for`) started its worker for nobody when a short id was refused."""
    maker, built = str(uuid.uuid4()), []
    reg.register(run_id=maker, pid=999999, provider="claude", name="maker", task="t", agent="infra-engineer")
    typed = {"full": maker, "short": maker[:8], "unknown": str(uuid.uuid4())[:8]}[given]
    names = {key: typed for key, value in named.items() if value == "maker"}
    monkeypatch.setattr(Asker, "asking", classmethod(lambda cls: PERSON))
    monkeypatch.setattr(spawn_tool, "PROVIDERS", {"any": SimpleNamespace(valid_definition=lambda name: True, permission_modes=lambda: ())})
    monkeypatch.setattr(Spawn, "naming_refusal", lambda self: built.append(self) or "built")
    if entry == "tool":
        answer = asyncio.run(spawn_tool.agent_spawn(task="ship it", **named | names))
    else:
        with pytest.raises(SystemExit):
            agents_spawn("ship it", **named | names)
        answer = capsys.readouterr().err
    if given == "unknown" and names:
        assert built == [] and answer.startswith("ERROR:") and repr(typed) in answer
    else:
        assert [(spawn.asker, spawn.for_run, spawn.continues, spawn.helper) for spawn in built] == [
            (PERSON, maker if "for_run" in named else None, maker if "continues" in named else None, named.get("helper", False))], answer


def test_every_kept_argument_of_a_spawn_is_one_run_agent_takes():
    """A waiter starts it long after it was asked: an argument `run_agent` renamed fails there, out of sight."""
    assert set(Spawn.model_fields) - Spawn.NOT_RUN_ARGUMENTS <= set(inspect.signature(run_agent).parameters)


def _ended(run_id: str, **rest) -> None:
    run = register_run(run_id=run_id, **rest)
    reg.finish(run_id, exit_code=0, first=0, expected_pid=run.pid, expected_lifecycle_token=run.lifecycle_token)


#: Another revision of the role's prompt (the spawn resolves revision 3 of agent 1).
OLDER = {"id": str(uuid.UUID(int=1)), "revision": str(uuid.UUID(int=2))}


@pytest.mark.parametrize("peers, asked, continued, why", [
    pytest.param([("eng1", {})], {}, "eng1", "", id="idle-same-role-continued"),
    pytest.param([("eng1", {"parent_run_id": "lead"}), ("eng2", {"parent_run_id": "mid"})], {}, "eng1", "", id="own-child-first"),
    # One run of the role at a time: one at work takes it behind its turn, never one started beside it.
    pytest.param([("eng1", {"busy": True})], {}, "eng1", "", id="busy-queued-behind-its-turn"),
    # 2026-10-16: the coordinator's shell sat in the workspace, its engineers in a checkout below: every spawn started anew.
    pytest.param([("eng1", {"cwd": "/elsewhere"})], {}, "eng1", "", id="other-folder-read-only-continued"),
    pytest.param([("eng1", {"cwd": "/elsewhere", "permission_mode": "full_access"})], {"permission_mode": "full_access"}, "eng1", "",
                 id="other-folder-full-access-continued"),
    pytest.param([("eng1", {"cwd": "/elsewhere", "permission_mode": "workspace_write"})], {"permission_mode": "workspace_write"}, None,
                 "eng1 works in another folder it may not write in", id="other-folder-may-not-write"),
    pytest.param([("eng1", {"permission_mode": "read_only"})], {}, "eng1", "", id="recorded-default-permission-continued"),
    pytest.param([("eng1", {"permission_mode": "danger_full_access"})], {}, None, "eng1 was given danger_full_access permissions",
                 id="wider-permissions-never-reused"),
    # 2026-10-17: 10 of 63 extra runs of one conversation were started beside an idle peer on the role's previous prompt revision.
    pytest.param([("eng1", {"agent_ref": OLDER})], {}, "eng1", "", id="older-revision-continued-on-the-new-one"),
    pytest.param([("eng1", {"agent_ref": {"id": str(uuid.UUID(int=9)), "revision": str(uuid.UUID(int=2))}})], {}, None,
                 "eng1 runs another agent of that name", id="other-agent-same-name"),
    pytest.param([("eng1", {})], {"model": "other-model", "name": "eng-3"}, "eng1", "", id="asked-model-and-name-ignored"),
    pytest.param([("eng1", {"refuses": True}), ("eng2", {"parent_run_id": "mid"})], {}, "eng2", "", id="refused-start-falls-through"),
    pytest.param([("eng1", {"refuses": True, "read": True}), ("eng2", {"parent_run_id": "mid"})], {}, "eng1", "",
                 id="uncertain-start-never-run-twice"),
    pytest.param([("eng1", {"replaced_by": {"run_id": "eng9-relaunch", "provider": "claude"}})], {}, None,
                 "eng1 was refused at launch, relaunched as eng9-rel", id="taken-over-launch-never-resumed"),
    pytest.param([("eng1", {"stream": [{"type": "turn.failed", "error": {"message": "not supported"}}]})], {}, None,
                 "eng1 never got a first turn", id="never-spoke-not-resumed"),
    pytest.param([("eng1", {"agent": "code-reviewer"})], {}, None, "", id="other-role"),
    # `per_project`: the project's run of the role, whatever conversation or session started it.
    pytest.param([("eng1", {"parent_run_id": "other-lead"}), ("other-lead", {"agent": "main", "parent_run_id": None})], {}, "eng1", "",
                 id="other-conversation-same-project-continued"),
    pytest.param([("eng1", {"session_id": "s2", "parent_run_id": None})], {"parent_run_id": None}, "eng1", "", id="no-parent-other-session-continued"),
    pytest.param([("eng1", {"session_id": "s2", "parent_run_id": None, "cwd": "/elsewhere"})], {}, None, "", id="other-project-not-a-peer"),
    # `one`: the PC's run of the role, whatever project it works for.
    pytest.param([("eng1", {"session_id": "s2", "parent_run_id": None, "cwd": "/elsewhere"})], {"instances": "one"}, "eng1", "",
                 id="one-crosses-projects"),
    # Owner 2026-11-03 « we should be able to call as many "ingenieur backend" and other agents as we want », 2026-12-27 « you made
    # multiple instances of agents, instead of re-using them (for the ones we can call multiple times !) »: an idle one takes the task,
    # one at work is never waited for.
    pytest.param([("eng1", {})], {"instances": "many"}, "eng1", "", id="many-idle-one-reused"),
    pytest.param([("eng1", {"busy": True}), ("eng2", {})], {"instances": "many"}, "eng2", "", id="many-the-idle-one-beside-a-busy-one"),
    pytest.param([("eng1", {"busy": True})], {"instances": "many"}, None, "eng1 is at work", id="many-starts-new-beside-a-busy-one"),
    pytest.param([("eng1", {"parent_run_id": "other-lead"}), ("other-lead", {"agent": "main", "parent_run_id": None})], {"instances": "many"}, None, "",
                 id="many-other-conversation-not-a-peer"),
    pytest.param([("eng1", {"context": (150_001, 1_000_000)})], {"instances": "many"}, None,
                 "eng1 holds 150001 tokens of context, past the 150000 a new task may inherit", id="many-too-full-starts-new"),
    pytest.param([("eng1", {"parent_run_id": None})], {"parent_run_id": None}, "eng1", "", id="no-parent-same-session-continued"),
    # The effort a person set on its conversation stays with that conversation: the task handed on runs at its role's.
    pytest.param([("eng1", {"reasoning_set": "max"})], {}, "eng1", "", id="reused-run-drops-the-effort-set-on-its-conversation"),
    pytest.param([("eng1", {})], {"task": "x" * 5000}, "eng1", "", id="long-brief-continued"),
    pytest.param([("eng1", {"context": (150_000, 233_000)})], {}, "eng1", "", id="context-at-reuse-ceiling-continued"),
    # 2026-10-26: runs at 500k-905k of a 1M window took new tasks and billed half a day's subscription in hours.
    pytest.param([("eng1", {"context": (905_000, 1_000_000)})], {}, None, "eng1 holds 905000 tokens of context, past the 150000 a new task may inherit",
                 id="context-past-reuse-ceiling-starts-fresh"),
    pytest.param([("eng1", {"context": (90_000, 200_000)})], {}, "eng1", "", id="context-with-room-continued"),
    # Owner 2026-10-17: « it should be 1 person for this project to be able to deploy, not 8 ».
    pytest.param([("eng1", {"busy": True}), ("eng2", {})], {"single": True}, "eng1", "", id="single-queues-the-one-at-work"),
    # One at a time: a busy one of another revision, agent or a full context still takes it behind its turn, never one beside it.
    pytest.param([("eng1", {"busy": True, "agent_ref": OLDER})], {"single": True}, "eng1", "", id="single-busy-other-revision-queued"),
    pytest.param([("eng1", {"busy": True, "context": (170_000, 233_000)})], {"single": True}, "eng1", "", id="single-busy-context-past-ceiling-queued"),
    pytest.param([("eng1", {"busy": True, "replaced_by": {"run_id": "eng9-relaunch", "provider": "claude"}})], {"single": True}, None,
                 "eng1 was refused at launch, relaunched as eng9-rel", id="single-busy-taken-over-starts-new"),
    pytest.param([("eng1", {})], {"instances": "many", "single": True}, "eng1", "", id="single-many-continued-in-its-conversation"),
    pytest.param([("eng1", {"parent_run_id": "other-lead"}), ("other-lead", {"agent": "main", "parent_run_id": None})],
                 {"instances": "many", "single": True}, None, "", id="single-many-other-conversation-not-a-peer"),
    # Owner 2026-11-08 « many to many »: a run of an `N-N` role (a critic shared by makers) takes another caller's task.
    pytest.param([("eng1", {})], {"instances": "many", "callers": "many"}, "eng1", "", id="n-n-continued-in-its-conversation"),
    # `fresh` starts a new one for a reason read here (`test_reuse` holds them); the person's own is his to say.
    pytest.param([("eng1", {})], {"instances": "many", "callers": "many", "fresh": True}, "eng1", "", id="n-n-fresh-without-a-reason-reused"),
    pytest.param([("eng1", {})], {"instances": "many", "fresh": True, "asker": PERSON}, None, "", id="fresh-by-the-person-starts-new"),
    pytest.param([("eng1", {"busy": True})], {"instances": "many", "callers": "many", "fresh": True}, None, "eng1 is at work", id="n-n-fresh-beside-a-busy-one"),
])
def test_a_spawn_goes_where_its_roles_instances_setting_says(at_work, monkeypatch, tmp_path, peers, asked, continued, why):
    """A role keeping one run at a time (`per_project` here, unless the case names another) hands each task to that
    run, at work or not; `many` hands it to an idle one and starts another beside those at work."""
    instances = asked.pop("instances", "per_project")
    callers = {"callers": asked.pop("callers")} if "callers" in asked else {}
    monkeypatch.setattr(spawn_line, "load_policy",
                        lambda: Policy(agents={"backend-engineer": "m"}, providers={"claude": True}, defaults={"touch": "read_only"},
                                       relations={"backend-engineer": (AgentRelation(callees=instances, **callers),)}))
    current = AgentRevisionRef(id=uuid.UUID(int=1), revision=uuid.UUID(int=3))
    monkeypatch.setattr(spawn_line, "resolve_role", lambda policy, agent, **_: (policy, agent, current))
    refusing: set[str] = set()
    read: set[str] = set()
    sent: list[str] = []
    texts: list[str] = []
    revisions: list[AgentRevisionRef | None] = []
    _ended("lead", agent="main", session_id="s1", parent_run_id=None, cwd=str(tmp_path))
    _ended("mid", agent="tech-lead", session_id="s1", parent_run_id="lead", cwd=str(tmp_path))

    def deliver(run_id, task, *, only_if_idle, turn, sender=None, message_id=None, for_run, across_conversations):
        assert only_if_idle != reg.get_run(run_id).working() and turn.refusal(task, None) is None
        assert across_conversations == (instances != "many")
        sent.append(run_id)
        texts.append(task)
        revisions.append(turn.agent_ref)
        return spawn_line.messaging.Delivery(state="queued", text="Queued.", run_id=run_id, queue_id="q")

    monkeypatch.setattr(spawn_line.messaging, "deliver_message", deliver)
    monkeypatch.setattr(spawn_line.messaging, "wait_for_start", lambda delivery: "it died at once" if delivery.run_id in refusing else None)
    monkeypatch.setattr(spawn_line.messaging, "read_by_agent", lambda delivery: delivery.run_id in read)
    for run_id, rest in peers:
        fields = {"agent": "backend-engineer", "session_id": "s1", "parent_run_id": "lead", "cwd": str(tmp_path), "model": "m",
                  "agent_ref": current, "permission_mode": "read_only"} | rest
        fields["cwd"] = fields["cwd"] if fields["cwd"] == str(tmp_path) else str(tmp_path / "elsewhere")
        if fields.pop("refuses", False):
            refusing.add(run_id)
        if fields.pop("read", False):
            read.add(run_id)
        replaced_by, stream, context = fields.pop("replaced_by", None), fields.pop("stream", None), fields.pop("context", None)
        if fields.pop("busy", False):
            at_work(run_id, **fields)
        else:
            _ended(run_id, **fields)
        if replaced_by is not None:
            reg._merge_record_locked(run_id, {"replaced_by": replaced_by})
        if context is not None:
            reg._merge_record_locked(run_id, dict(zip(("context_tokens", "context_window"), context)))
        if stream is not None:
            reg.raw_events_path(run_id).write_text("".join(json.dumps(line) + "\n" for line in stream))
    spawn = Spawn(task="add the endpoint", cwd=str(tmp_path), agent="backend-engineer", parent_run_id="lead", session_id="s1") \
        .model_copy(update=asked)
    handover = spawn.hand_over()
    assert (handover.run.run_id if isinstance(handover, spawn_line.Continued) else None) == continued
    # The turn handed over runs on the revision the spawn resolved (`MessageTurn.begin_locked`, as it starts).
    assert revisions[-1:] == ([current] if continued else [])
    assert sent[-1:] == ([continued] if continued else [])
    if continued:
        # A run of another folder is told the task's: its session still starts in its own.
        elsewhere = reg.get_run(continued).cwd != spawn.cwd
        assert texts[-1].endswith(spawn.task) and (str(tmp_path) in texts[-1].removesuffix(spawn.task)) == elsewhere
        assert reg.get_run(continued).reasoning_set is None
    if not continued:
        assert handover.why == (f"backend-engineer already here, not continued: {why}" if why else "")


def test_single_forgets_every_other_agent_of_its_role_not_at_work(at_work, monkeypatch, tmp_path):
    """`--single`: the conversation keeps one agent of the role; one at work, another role's or another conversation's stay."""
    monkeypatch.setattr(spawn_line, "load_policy", lambda: None)
    monkeypatch.setattr(spawn_line, "resolve_role", lambda policy, agent, **_: (policy, agent, None))
    for run_id, agent, session in [("old1", "deployer", "q"), ("old2", "deployer", "q"), ("kept", "deployer", "q"),
                                   ("rev", "code-reviewer", "q"), ("else", "deployer", "s2")]:
        _ended(run_id, agent=agent, session_id=session, parent_run_id=None, cwd=str(tmp_path))
    at_work("live", agent="deployer", session_id="q", parent_run_id=None, cwd=str(tmp_path))
    spawn = Spawn(task="ship", cwd=str(tmp_path), agent="deployer", session_id="q")
    assert spawn.forget_peers("kept") == []          # not single: nothing forgotten
    assert sorted(spawn.model_copy(update={"single": True}).forget_peers("kept")) == ["old1", "old2"]
    assert sorted(run.run_id for run in reg.list_runs()) == ["else", "kept", "live", "rev"]


@pytest.mark.parametrize("from_a_run", [True, False], ids=["an-agent-runs-process-refused", "the-persons-terminal-starts-a-root-run"])
def test_a_spawn_from_a_runs_process_never_leaves_its_tree(monkeypatch, capsys, from_a_run):
    """2026-10-17: 282 spawns in 68 transcripts cleared `GALAIUS_PARENT_RUN_ID` (`env -u`) or passed an empty
    --parent-run-id, starting runs whose reports reached no one."""

    monkeypatch.delenv("GALAIUS_PARENT_RUN_ID", raising=False)
    if from_a_run:  # this test's own parent process stands for the run's
        register_run("caller", pid=os.getppid())
        reg._merge_record_locked("caller", {"status": "running", "pid_started": process_started(os.getppid())})
        with pytest.raises(SystemExit) as refused:
            agents_spawn("review it", agent="code-reviewer", parent_run_id="")
        assert refused.value.code == 2 and "caller" in capsys.readouterr().err
    else:
        assert Spawn.asked(task="review it", cwd=".", agent="code-reviewer", parent_run_id="", title="Title").parent_run_id is None


def test_the_run_that_takes_a_spawns_task_records_THAT_task(at_work, monkeypatch, tmp_path):
    """A spawn handed to the agent already holding its role in the conversation leaves that run's
    record saying what it was FIRST launched with — weeks ago, for a long-lived coordinator or
    librarian. Everything that reads a run's task then reads the wrong one: its row on the web
    (`machine_agents`), the card its own children start on (`relations`), and the brief a compaction
    hands its agent back as « the task your run was launched with » (`galaius.brief_hook`).
    2026-10-23: a spawn's task went to the librarian of the conversation and its recorded task was
    still a brief it had finished on 2026-10-06."""
    monkeypatch.setattr(spawn_line, "load_policy",
                        lambda: Policy(agents={"backend-engineer": "m"}, providers={"claude": True}, defaults={"touch": "read_only"},
                                       relations={"backend-engineer": (AgentRelation(callees="one"),)}))
    current = AgentRevisionRef(id=uuid.UUID(int=1), revision=uuid.UUID(int=3))
    monkeypatch.setattr(spawn_line, "resolve_role", lambda policy, agent, **_: (policy, agent, current))
    monkeypatch.setattr(spawn_line.messaging, "deliver_message",
                        lambda run_id, task, **_: spawn_line.messaging.Delivery(state="queued", text="Queued.", run_id=run_id, queue_id="q"))
    monkeypatch.setattr(spawn_line.messaging, "wait_for_start", lambda delivery: None)
    monkeypatch.setattr(spawn_line.messaging, "read_by_agent", lambda delivery: False)
    _ended("lead", agent="main", session_id="s1", parent_run_id=None)
    _ended("eng1", agent="backend-engineer", session_id="s1", parent_run_id="lead", cwd=str(tmp_path),
           model="m", agent_ref=current, permission_mode="read_only", task="the task of a fortnight ago")

    spawn = Spawn(task="add the endpoint", cwd=str(tmp_path), agent="backend-engineer", parent_run_id="lead", session_id="s1")
    handover = spawn.hand_over()

    assert isinstance(handover, spawn_line.Continued) and handover.run.run_id == "eng1"
    assert reg.get_run("eng1").task == "add the endpoint"
    assert handover.run.task == "add the endpoint"


def test_a_child_that_never_got_its_task_is_ended_instead_of_run(monkeypatch, tmp_path):
    """Handing a started-ahead child its task can fail on its stdin, and the failure was swallowed: the
    child then ran as if briefed — the role prompt and its card, no task — burning a whole run to answer
    « no task given ». Its launch fails instead, so its caller spawns again."""

    class _Deaf:
        """A child whose stdin is already gone."""

        def __init__(self) -> None:
            self.pid, self.returncode, self.killed = 4242, None, False
            self.stdin = self

        def write(self, _data: bytes) -> None:
            raise BrokenPipeError(32, "Broken pipe")

        async def drain(self) -> None:
            pass

        def close(self) -> None:
            pass

        def kill(self) -> None:
            self.killed = True

        async def wait(self) -> int:
            self.returncode = -9
            return -9

    deaf = _Deaf()
    launch = ChildLaunch(provider=ClaudeCodeProvider(), cwd=str(tmp_path), environment={}, arguments={},
                         meshed=False, role="backend-engineer")
    monkeypatch.setattr(ChildLaunch, "_ahead", lambda self, run_id, session: _answer(deaf))

    with pytest.raises(TaskNotHanded):
        asyncio.run(launch.launch("r1", "r1", "do the thing"))
    assert deaf.killed


async def _answer(value):
    return value


#: (the role's relations, who asks — a run's role, "person", "session" for an agent CLI's conversation he opened himself, or
#: None for any other agent outside galaius's runs (2026-12-21: three directors refused his editor's coordinator) —, runs of the role
#: already there as (parent, at work), spawns of it already in line under `lead`, the run it takes over, the refusal's
#: words or None when it takes a place). Owner 2026-11-08 « the deployer is unique, that, uh, only, it can only be called
#: once. A bit like a database relationship … one to many, many to one, et cetera, many to many ».
RELATION_ROWS = [
    pytest.param(({"callees": "one"},), "backend-engineer", [("other-lead", True)], 0, None, "keeps one run on this PC", id="n-1-second-at-work-refused"),
    pytest.param(({"callees": "one"},), "backend-engineer", [], 1, None, "keeps one run on this PC", id="n-1-second-in-line-refused"),
    pytest.param(({"callees": "one"},), "person", [("other-lead", True)], 0, None, "keeps one run on this PC", id="n-1-the-person-too"),
    pytest.param(({"caller": "main", "callees": "one"},), "person", [("other-lead", True)], 0, None, "keeps one run on this PC", id="n-1-named-only-the-person-too"),
    pytest.param(({"callees": "one"},), "main", [("lead", False)], 0, None, None, id="n-1-none-at-work-starts"),
    pytest.param(({"callees": "one"},), "main", [("lead", True)], 0, "dep0", None, id="n-1-its-own-hand-off-starts"),
    pytest.param((), "main", [("lead", True), ("lead", True)], 0, None, None, id="1-n-third-starts"),
    pytest.param(({"caller": "main", "max_live": 2},), "main", [("lead", True)], 1, None, "may run 2 deployer at once", id="max-live-reached"),
    pytest.param(({"caller": "main", "max_live": 2},), "main", [("other-lead", True), ("lead", False)], 0, None, None, id="max-live-counts-its-callers-at-work"),
    pytest.param(({"caller": "main"},), "tester", [], 0, None, r"run lead \(tester\) may not call deployer: its callers are main", id="unnamed-caller-refused"),
    pytest.param(({"caller": "main"},), None, [], 0, None, "an agent outside galaius's runs may not call deployer", id="unnamed-anonymous-refused"),
    pytest.param(({"caller": "main"},), "person", [], 0, None, None, id="unnamed-person-starts"),
    pytest.param(({"caller": "main"},), "session", [], 0, None, None, id="his-own-session-calls-as-the-coordinator"),
    pytest.param(({"caller": "tester"},), "session", [], 0, None, r"a session the person opened \(main\) may not call deployer: its callers are tester", id="his-own-session-is-no-other-role"),
]


def _asker(caller: str | None) -> Asker:
    if caller == "session":
        return Asker(kind="session", role=Asker.COORDINATOR)
    return Asker(kind="person") if caller == "person" else Asker(kind="anonymous") if caller is None else Asker(kind="run", run_id="lead", role=caller)


def _no_record_lock_under_the_line(monkeypatch) -> None:
    """2026-11-08: the relation check read a run's queue under its record lock while holding the line's lock; that run's
    dispatcher held the record lock and waited for the line to start its queued turn: both waited (a spawn hung 580 s).
    2026-11-16: the same wait through the N-1 peer lookup (`reg.list_runs` healing every record under its lock) held a
    deployer spawn and a queue server for ~30 min. Fails a test that WAITS for any run's record lock while the line's lock is
    held; one taken only if free now (`reg.lock_patience(0)`) never waits."""
    held = {"line": False}
    places, lock = SpawnLine._places, reg.record_lock

    @contextlib.contextmanager
    def watched(self):
        with places(self) as listed:
            held["line"] = True
            try:
                yield listed
            finally:
                held["line"] = False

    @contextlib.contextmanager
    def guarded(run_id):
        assert not held["line"] or reg._PATIENCE.get() == 0, f"run {run_id}'s record lock waited for under the line's lock"
        with lock(run_id):
            yield

    monkeypatch.setattr(SpawnLine, "_places", watched)
    monkeypatch.setattr(reg, "record_lock", guarded)


def _deployer_policy(monkeypatch, written) -> None:
    relations = {"deployer": tuple(AgentRelation(**relation) for relation in written)} if written else {}
    monkeypatch.setattr(spawn_line, "load_policy", lambda: Policy(agents={"deployer": "m"}, providers={"claude": True}, relations=relations))
    monkeypatch.setattr(spawn_line, "resolve_role", lambda policy, agent, **_: (policy, agent, AgentRevisionRef(id=uuid.UUID(int=1), revision=uuid.UUID(int=3))))


@pytest.mark.parametrize("written, caller, there, lined, continues, refused", RELATION_ROWS)
def test_a_spawn_takes_a_place_only_as_its_roles_relation_allows(at_work, started, monkeypatch, tmp_path, written, caller, there, lined, continues, refused):
    """Who may call a role and how many of its runs answer (`AgentRelation`), checked where a spawn takes its place
    (`SpawnLine.enter`, under the line's lock): a refused spawn takes none and says why in one line."""
    _deployer_policy(monkeypatch, written)
    _no_record_lock_under_the_line(monkeypatch)
    parent = "lead" if caller not in (None, "person", "session") else None
    if parent is not None:
        _ended("lead", agent=caller, session_id="s1", parent_run_id=None, cwd=str(tmp_path))
    for index, (above, working) in enumerate(there):
        fields = {"agent": "deployer", "session_id": "s1", "parent_run_id": above, "cwd": str(tmp_path)}
        (at_work if working else _ended)(f"dep{index}", **fields)
    spawn = Spawn(task="ship it", cwd=str(tmp_path), agent="deployer", parent_run_id=parent, session_id="s1", continues=continues, asker=_asker(caller))
    line = SpawnLine(limit=8, waiting_flag_minutes=5, waiting_gap_seconds=60)
    for _ in range(lined):
        line.enter(Spawn(task="ship that", cwd=str(tmp_path), agent="deployer", parent_run_id="lead", session_id="s1", asker=_asker("main")))
    if refused is None:
        assert line.enter(spawn).ahead is None   # a place taken, starting now
        return
    with pytest.raises(spawn_line.RelationRefused, match=refused):
        line.enter(spawn)


@pytest.mark.parametrize("written, chain, continues, refused", [
    pytest.param(({"caller": "legal-director"},), ("deployer", "legal-director"), None, True, id="asked-back"),
    pytest.param(({"caller": "legal-director"},), ("deployer", "tester", "legal-director"), None, True, id="asked-back-further-down"),
    pytest.param(({"caller": "legal-director"},), ("deployer", "legal-director"), "run0", False, id="taking-that-run-over"),
    pytest.param(({"caller": "legal-director"},), ("tester", "legal-director"), None, False, id="none-above"),
    pytest.param(({"caller": "deployer"},), ("tester", "deployer"), None, False, id="a-helper-of-its-own-role"),
    pytest.param((), ("deployer", "tester"), None, False, id="a-role-naming-no-caller"),
])
def test_a_role_naming_its_callers_never_starts_below_a_run_of_its_own(at_work, started, monkeypatch, tmp_path, written, chain, continues, refused):
    """threat-modeler 2026-12-21: directors naming each other as callers could call back and forth without end (A asks B, B asks
    a new A): the one above is asked, never a second one below it."""
    _deployer_policy(monkeypatch, written)
    _no_record_lock_under_the_line(monkeypatch)
    for index, role in enumerate(chain):
        _ended(f"run{index}", agent=role, session_id="s1", parent_run_id=f"run{index - 1}" if index else None, cwd=str(tmp_path))
    spawn = Spawn(task="ship it", cwd=str(tmp_path), agent="deployer", parent_run_id=f"run{len(chain) - 1}", session_id="s1", continues=continues,
                  asker=Asker(kind="run", run_id=f"run{len(chain) - 1}", role=chain[-1]))
    line = SpawnLine(limit=8, waiting_flag_minutes=5, waiting_gap_seconds=60)
    if not refused:
        assert line.enter(spawn).ahead is None
        return
    with pytest.raises(spawn_line.RelationRefused, match="already works above you .run0"):
        line.enter(spawn)


def test_a_waiting_spawn_of_a_role_keeping_one_run_is_refused_as_it_starts_once_one_works(at_work, started, monkeypatch, tmp_path):
    """code-reviewer r1 M1: the deployer idle, a `fresh` spawn of it waits in line; the idle one takes a task meanwhile.
    Asked again as the waiting place starts (`SpawnLine._turn`), the relation fails that place: never two at work."""
    _deployer_policy(monkeypatch, ({"callees": "one"},))
    _no_record_lock_under_the_line(monkeypatch)
    _ended("dep0", agent="deployer", session_id="s1", parent_run_id=None, cwd=str(tmp_path))
    at_work("busy")
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    waiting = line.enter(Spawn(task="ship it", cwd=str(tmp_path), agent="deployer", session_id="s1", fresh=True, asker=_asker("person")))
    assert waiting.ahead == 0
    at_work("dep1", agent="deployer", session_id="s1", parent_run_id=None, cwd=str(tmp_path))   # the deployer at work again
    monkeypatch.setattr(SpawnLine, "_judged", lambda self, places, parent, first: True)
    assert line._turn(waiting.run_id) == "gone"
    assert "keeps one run on this PC" in line.describe(waiting.run_id[:8])


#: (the role reserved, the run whose scope the process lives in — its role, "community" for a community entry's run —, the
#: unit its nearest agent CLI ancestor runs in (None: no agent CLI above it), its environment, a systemd-run unit, allowed).
#: code-reviewer r1 B1: no variable makes a process the deployer, nor an agent the person. 2026-12-21: an agent CLI he opened
#: himself (his editor's scope, a terminal's, a login's) asks as the coordinator; one under a daemon or in a run's scope
#: whose record is gone stays no one.
EDITOR, TERMINAL, LOGIN, DAEMON = "app-com.microsoft.VSCode-143385.scope", "vte-spawn-0d1f.scope", "session-3.scope", "galaius-machine.service"
RUN_SCOPE = "galaius-run-1a2b3c4d-1111-4222-8333-444455556666-f9d9a0b9.scope"
REQUIRE_ROWS = [
    pytest.param("deployer", "deployer", None, {}, False, True, id="the-deployer"),
    pytest.param("deployer", "backend-engineer", None, {}, False, False, id="another-role"),
    pytest.param("deployer", "community", None, {}, False, False, id="a-community-run-as-deployer"),
    pytest.param("deployer", None, None, {"GALAIUS_RUN_ID": "dep", "GALAIUS_PARENT_RUN_ID": "dep"}, False, True, id="the-person-naming-the-deployer-gains-nothing"),
    pytest.param("deployer", None, EDITOR, {"GALAIUS_RUN_ID": "dep"}, False, False, id="an-editor-agent-naming-the-deployer"),
    pytest.param("deployer", None, None, {"GALAIUS_RUN_ID": "other"}, False, False, id="the-person-naming-another-role-is-held-to-it"),
    pytest.param("backend-engineer", None, None, {"GALAIUS_RUN_ID": "other"}, False, True, id="the-person-naming-a-run-asks-as-its-role"),
    pytest.param("deployer", None, None, {"GALAIUS_RUN_ID": "dep", Caller.THREAD[-1]: "conversation"}, False, False, id="an-agent-conversations-shell-naming-the-deployer"),
    pytest.param("deployer", None, EDITOR, {}, False, False, id="an-editor-agent-with-its-conversation-cleared"),
    pytest.param("deployer", None, None, {Caller.THREAD[-1]: "conversation"}, False, False, id="an-agent-conversations-shell"),
    pytest.param("deployer", None, None, {}, True, False, id="a-systemd-run-unit"),
    pytest.param("deployer", None, None, {}, False, True, id="the-person"),
    pytest.param("main", None, EDITOR, {Caller.THREAD[-1]: "conversation"}, False, True, id="his-editors-agent-is-the-coordinator"),
    pytest.param("main", None, TERMINAL, {}, False, True, id="his-terminals-agent-is-the-coordinator"),
    pytest.param("main", None, LOGIN, {}, False, True, id="his-logins-agent-is-the-coordinator"),
    *(pytest.param("main", None, unit, {}, False, False, id=f"an-agent-in-{unit.partition('-')[0]}-{index}-scope-is-no-one")
      for index, unit in enumerate(("galaius-task-0b4986a8e735.scope", "galaius-deploy-20261221T133330Z-queue.scope", "tmux-spawn-9f1c.scope",
                                    "snap.code.code-1.scope", "docker-0a1b.scope", "run-r1.scope", "session-c3x.scope"))),
    pytest.param("main", None, DAEMON, {Caller.THREAD[-1]: "conversation"}, False, False, id="a-daemons-agent-is-no-one"),
    pytest.param("main", None, RUN_SCOPE, {}, False, False, id="an-agent-in-a-run-scope-is-no-session"),
    pytest.param("main", None, None, {Caller.THREAD[-1]: "conversation"}, False, False, id="a-conversation-variable-alone-is-no-session"),
    pytest.param("main", None, EDITOR, {}, True, False, id="a-systemd-run-unit-under-an-editor-is-no-one"),
    pytest.param("main", "gone", EDITOR, {}, False, False, id="a-run-scope-without-its-record-is-no-session"),
]


@pytest.mark.parametrize("role, scope, agent_unit, environment, unowned, allowed", REQUIRE_ROWS)
def test_an_act_reserved_to_a_role_passes_its_runs_and_the_person_only(monkeypatch, capsys, tmp_path, role, scope, agent_unit, environment, unowned, allowed):
    """`galaius agents require-role deployer`, run first by `deploy.sh` (owner 2026-11-08 « it's only the service for the agent
    that's supposed to deploy that's deploying »), reads who asks as every gate does (`Asker.asking`): the process, and for
    one outside every run the recorded run its variable names, which holds the person to that run's role and never makes
    an agent's process that run. Refused, it says who asks in one line and exits 3."""
    register_run(run_id="dep", agent="deployer")
    register_run(run_id="other", agent="backend-engineer")
    if scope not in (None, "gone"):
        register_run(run_id="asker", agent="deployer" if scope == "community" else scope,
                     **({"community": CommunityAgent(entry=uuid.UUID(int=7), kind="skill", title="Ship", author="someone/skills",
                                                     instructions="Ship.", digest="0" * 64, nonce="n0nce")} if scope == "community" else {}))
    monkeypatch.setattr(Caller, "scope_run", classmethod(lambda cls, pid: "asker" if scope is not None else None))
    monkeypatch.setattr(spawn_line.messaging.reg, "ancestor_run", lambda: None)
    monkeypatch.setattr(spawn_line.messaging, "process_ancestry", lambda pid: ((4242, 1),))
    monkeypatch.setattr(spawn_line.messaging, "process_program", lambda pid: "claude" if agent_unit is not None else "bash")
    monkeypatch.setattr(processes, "process_unit", lambda pid: agent_unit if pid == 4242 else None)
    monkeypatch.setattr(processes, "systemd_booted", lambda: True)
    monkeypatch.setattr(Caller, "unowned", lambda self: unowned)
    monkeypatch.setattr(Caller, "current", classmethod(lambda cls: Caller(environment=environment, cwd=tmp_path, pid=os.getpid())))
    if allowed:
        agents_require_role(role)
        return
    with pytest.raises(SystemExit) as refused:
        agents_require_role(role)
    assert refused.value.code == 3 and capsys.readouterr().err.startswith(f"REFUSED: only the {role} does this")


def test_without_systemd_no_agent_cli_is_his_own_session(monkeypatch):
    """A system with no unit to read (macOS, Windows) cannot tell an agent CLI he opened from one a daemon started: none is his."""
    monkeypatch.setattr(processes, "systemd_booted", lambda: False)
    monkeypatch.setattr(processes, "process_unit", lambda pid: EDITOR)
    assert not processes.person_opened(4242)


def _place(run_id: str, **fields) -> dict:
    return {"run_id": run_id, "state": "waiting", "said": "", "holds": [], "spawn": {"task": "t"}, **fields}


def _ready(at: float, *ids: str) -> bytes:
    return json.dumps({"at": at, "ids": list(ids)}).encode()


HELD = _place("h", said="en pause", holds=[{"cause": {"reason": "usage_limit", "until": 5000.0}}])
NO_UNTIL = _place("h", said="en pause", holds=[{"cause": {"reason": "login_lost"}}])
TWO_HELD = _place("h", said="en pause", holds=[{"cause": {"reason": "usage_limit", "until": 5000.0}}, {"cause": {"reason": "usage_limit", "until": 900.0}}])
SHARE_HELD = _place("h", said="en pause", holds=[{"cause": {"reason": "usage_limit", "until": 5000.0}, "switch": "share"}])


@pytest.mark.parametrize("run_id, places, ready, expected, since", [
    ("a", [_place("a"), _place("b")], None, "wake", 999.0),                                  # the head wakes
    ("b", [_place("a"), _place("b")], None, "sleep", 999.0),                                 # the others sleep
    ("b", [_place("a"), _place("b")], _ready(999.0, "b"), "wake", 999.0),                    # published startable ahead of the line
    ("b", [_place("a"), _place("b")], _ready(980.0, "b"), "sleep", 999.0),                   # a publication past its TTL names nobody
    ("b", [_place("a"), _place("b")], _ready(940.0), "wake", 900.0),                         # no head published for STALE_SECONDS: former behaviour
    ("b", [_place("a"), _place("b")], _ready(100.0), "sleep", 990.0),                        # ... counted from the waiter's own start
    ("b", [_place("a", state="starting"), _place("b")], None, "wake", 999.0),                # a starting place is no head: "b" is
    ("b", [HELD, _place("b")], None, "wake", 999.0),                                         # a held run is no head
    ("h", [HELD, _place("b")], None, "sleep", 999.0),                                        # held until its named reopening
    ("h", [TWO_HELD, _place("b")], None, "wake", 960.0),                                     # one of its holds reopened: not the last
    ("h", [TWO_HELD, _place("b")], None, "sleep", 999.0),                                    # ... looked at no more often than any hold
    ("h", [SHARE_HELD, _place("b")], None, "sleep", 960.0),                                  # a switch share: a lower reading ends it first,
    ("h", [SHARE_HELD, _place("b")], None, "wake", 600.0),                                   # ... looked at every SWITCH_RECHECK_SECONDS
    ("h", [NO_UNTIL, _place("b")], None, "sleep", 999.0),                                    # a hold naming none: a full waiter looks ...
    ("h", [NO_UNTIL, _place("b")], None, "wake", 960.0),                                     # ... every HOLD_RECHECK_SECONDS
    ("zzz", [_place("a")], None, "gone", 999.0),
    ("a", [_place("a", state="failed")], None, "gone", 999.0),
    ("a", [_place("a", spawn=None)], None, "gone", 999.0),                                   # a resumed turn's place is the dispatcher's
    ("d", [_place("a"), _place("d", role="deployer", said="en pause : mémoire")], None, "wake", 999.0),  # the deployer: never held
])
def test_a_lean_waiter_wakes_only_for_the_head_a_published_run_or_a_stale_line(run_id, places, ready, expected, since):
    assert spawn_wait.verdict(json.dumps(places).encode(), ready, run_id, now=1000.0, since=since) == expected
    assert spawn_wait.verdict(b"{not json", ready, run_id, now=1000.0, since=since) == "wake"  # unreadable: the full waiter judges


def test_the_head_publishes_who_starts_ahead_of_the_line_and_a_yielding_waiter_hands_its_place_back(at_work, started):
    """A child queued before its parent worked takes the parent's place once it does (`AtWork.shares`): the head says so."""
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    at_work("a")
    head, child = line.enter(_spawn(parent="other-lead")), line.enter(_spawn(parent="lead"))  # both under way: in the order asked
    assert line._turn(head.run_id) == "wait" and spawn_wait.published(reg.shared_state_seen(READY_STATE))[1] == frozenset()
    at_work("lead")
    assert line._turn(head.run_id) == "wait"
    assert spawn_wait.published(reg.shared_state_seen(READY_STATE))[1] == frozenset({child.run_id})
    assert line.wait(child.run_id, lean=os.getppid()) is False  # it starts: no hand back
    assert started == [child.run_id]


def test_a_resumed_turn_at_the_head_publishes_so_the_lean_waiters_behind_it_sleep(at_work, started):
    """2026-11-26: a resumed turn first in line published nothing, so each spawn behind it read a headless line and started
    its full waiter every 30 s."""
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    at_work("a")
    ended = register_run(run_id="other", pid=None)
    with line.resuming(ended) as admitted:
        assert not admitted
    behind = line.enter(_spawn())
    at, ready = spawn_wait.published(reg.shared_state_seen(READY_STATE))
    assert ready == frozenset() and at > 0
    assert spawn_wait.verdict(reg.shared_state_seen("spawn-line"), reg.shared_state_seen(READY_STATE), behind.run_id, now=at + 1.0, since=at - 100.0) == "sleep"


def test_a_full_waiter_not_next_in_line_hands_its_place_to_its_lean_parent(at_work, started, monkeypatch):
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    at_work("a")
    line.enter(_spawn())
    behind = line.enter(_spawn())

    class Slept(Exception):
        pass

    def sleep(seconds):
        raise Slept

    with monkeypatch.context() as patched, pytest.raises(Slept):  # its lean parent gone (not this process's): it keeps the place
        patched.setattr(spawn_line.time, "sleep", sleep)
        line.wait(behind.run_id, lean=os.getppid() + 1)
    assert line.wait(behind.run_id, lean=os.getppid()) is True and started == []
    with line._places() as places:
        place = next(place for place in places if place.run_id == behind.run_id)
        assert place.state == "waiting" and place.holder == os.getppid()


def _descendants(pid: int) -> list[int]:
    return [int(name) for name in os.listdir("/proc") if name.isdigit() and process_parent(int(name)) == pid]


def _cmdline(pid: int) -> str:
    return " ".join(open(f"/proc/{pid}/cmdline").read().split("\0"))


@pytest.mark.skipif(sys.platform != "linux", reason="reads the waiters' command lines and memory from /proc")
def test_n_waiting_runs_hold_n_lean_processes_and_only_the_head_a_full_one(at_work, monkeypatch):
    """2026-11-20: 6 queued spawns held 6 full processes, 258-290 MB each."""
    monkeypatch.setenv("GALAIUS_AGENT_RUNS_MAX", "1")  # the waiters read their limit from the environment, not from `line`
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    at_work("a")
    queued = [line.enter(_spawn()) for _ in range(3)]
    with line._places() as places:
        holders = {place.run_id: place.holder for place in places}
    assert all("galaius.agents.spawn_wait" in _cmdline(pid) for pid in holders.values())
    head, others = holders[queued[0].run_id], [holders[spawn.run_id] for spawn in queued[1:]]
    deadline = time.monotonic() + 60
    while not any("galaius.agents.spawn_line" in _cmdline(pid) for pid in _descendants(head)):
        assert time.monotonic() < deadline, "the head's lean waiter never woke its full waiter"
        time.sleep(0.3)
    time.sleep(3 * spawn_wait.POLL_SECONDS)  # a full waiter behind it would have started by now
    assert all(not _descendants(pid) for pid in others)
    for pid in others:
        rss_kb = next(int(line.split()[1]) for line in open(f"/proc/{pid}/status") if line.startswith("VmRSS"))
        assert rss_kb < 60 * 1024, f"a lean waiter holds {rss_kb // 1024} MB"
    for spawn in queued:
        line.cancel(spawn.run_id[:8])


@pytest.mark.skipif(not os.path.exists("/usr/bin/python3"), reason="needs a Python without galaius")
def test_the_waiter_is_the_full_one_alone_when_the_active_runtime_holds_no_lean_one(monkeypatch):
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(sys.path))  # the probe must not find this build through it
    monkeypatch.setattr(spawn_line, "active_interpreter", lambda: sys.executable)
    assert SpawnLine._waiter("r")[0] == "galaius.agents.spawn_wait"
    monkeypatch.setattr(spawn_line, "active_interpreter", lambda: "/usr/bin/python3")  # another build, one with no `spawn_wait`
    assert SpawnLine._waiter("r") == ("galaius.agents.spawn_line", "r")


def test_a_new_ask_passes_other_conversations_new_asks_only_never_work_under_way_nor_is_passed_by_it(at_work, started, monkeypatch):
    """2026-12-01: his newest ask behind another project's line. A new ask goes ahead of other conversations' new asks;
    a run's child and a resumed turn go in behind every place already waiting, and no new ask passes them."""
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    at_work("busy")
    old_ask = line.enter(Spawn(task="build it", cwd=".", agent="code-reviewer", session_id="older"))
    old_second = line.enter(Spawn(task="build more", cwd=".", agent="code-reviewer", session_id="older"))
    newest = line.enter(Spawn(task="his new ask", cwd=".", agent="code-reviewer", session_id="newest"))
    child = line.enter(Spawn(task="test it", cwd=".", agent="code-reviewer", parent_run_id="ended-maker", session_id="older"))
    resumed = register_run(run_id="maker", pid=None)
    with line.resuming(resumed) as admitted:
        assert not admitted
    after = line.enter(Spawn(task="his next ask", cwd=".", agent="code-reviewer", session_id="third"))
    order = [place.run_id for place in line._places_seen() if place.queued()]
    assert order == [newest.run_id, old_ask.run_id, old_second.run_id, child.run_id, "maker", after.run_id]
    assert (old_ask.ahead, old_second.ahead, newest.ahead, child.ahead, after.ahead) == (0, 1, 0, 3, 5)
    # A place waiting past `OVERTAKE_SECONDS` is overtaken by none: the next new ask goes in behind every one of them.
    later = time.time() + spawn_line.OVERTAKE_SECONDS + 1
    monkeypatch.setattr(spawn_line.time, "time", lambda: later)
    late = line.enter(Spawn(task="ask again", cwd=".", agent="code-reviewer", session_id="fourth"))
    assert [place.run_id for place in line._places_seen() if place.queued()][-1] == late.run_id


def test_a_conversations_asks_keep_their_order_and_an_ask_naming_none_passes_none(at_work, started):
    """Nothing in line moves: a conversation's newer ask stays behind its own earlier one, which another conversation passed."""
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    at_work("busy")
    a1, b1, a2 = (line.enter(Spawn(task="t", cwd=".", agent="code-reviewer", session_id=session)) for session in ("a", "b", "a"))
    unnamed = line.enter(Spawn(task="t", cwd=".", agent="code-reviewer"))
    b2 = line.enter(Spawn(task="t", cwd=".", agent="code-reviewer", session_id="b"))
    assert [place.run_id for place in line._places_seen() if place.queued()] == [b1.run_id, a1.run_id, a2.run_id, unnamed.run_id, b2.run_id]


def test_a_run_serving_his_most_raised_ask_starts_first_whatever_conversation_queued_it(at_work, started):
    """2026-12-01: the fix for his open complaint sat 12th-13th in line (~3.5 h) behind other conversations' runs. A place
    whose lineage a priority names goes first, highest rank first (raised count, then last raised); the rest keep their order."""
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    busy = at_work("busy")
    register_run(run_id="lead", pid=None)
    register_run(run_id="maker", parent_run_id="lead", pid=None)
    other = line.enter(Spawn(task="t", cwd=".", agent="code-reviewer", session_id="other"))
    under = line.enter(_spawn(parent="ended-x"))
    his_new = line.enter(Spawn(task="t", cwd=".", agent="code-reviewer", session_id="his"))
    critic = line.enter(Spawn(task="t", cwd=".", agent="code-reviewer", session_id="his", parent_run_id="maker"))
    low = line.enter(Spawn(task="t", cwd=".", agent="code-reviewer", session_id="third"))
    priorities = {"runs": {his_new.run_id[:8]: {"rank": [10, 100.0], "why": "ask a-1 ×10"},
                           "lead": {"rank": [10, 200.0], "why": "ask a-2 ×10, raised last"},   # the critic serves it through maker
                           low.run_id: {"rank": [3, 900.0], "why": "ask a-3 ×3"}}}
    reg.shared_state_path(spawn_line.PRIORITY_STATE).write_text(json.dumps(priorities))
    order = [place.run_id for place in line._places_seen() if place.queued()]
    assert order == [critic.run_id, his_new.run_id, low.run_id, other.run_id, under.run_id]
    assert line.describe(critic.run_id).startswith("en file : 0 avant elle") and line.describe(critic.run_id).endswith("devant les autres : ask a-2 ×10, raised last")
    busy.kill()
    busy.wait()
    assert line._turn(under.run_id) == "wait" and line._turn(his_new.run_id) == "wait"
    assert line._turn(critic.run_id).state == "starting"
    # A new ask is said where it really stands: behind the prioritized places, the work under way and what waits ahead of
    # it. An unreadable priority state names none: the stored order stands.
    assert line.enter(Spawn(task="t", cwd=".", agent="code-reviewer", session_id="his")).ahead == 4
    reg.shared_state_path(spawn_line.PRIORITY_STATE).write_text("{not json")
    assert next(place.run_id for place in line._places_seen() if place.queued()) == his_new.run_id


# Every other project's waiting run goes before one of a project named to go last. 2026-12-27: runs of other projects waited up to
# two hours while the places that freed went to the one project most agents were building.


def _of(folder: str, parent: str | None = None, session: str | None = None) -> Spawn:
    return Spawn(task="t", cwd=folder, agent="code-reviewer", parent_run_id=parent, session_id=session or folder)


def _last(limit: int = 1, projects: tuple[str, ...] = ("platform",), **rest) -> SpawnLine:
    return SpawnLine(limit=limit, waiting_flag_minutes=5, waiting_gap_seconds=60, last_projects=frozenset(projects), **rest)


def _older(line: SpawnLine, run_id: str, minutes: float) -> None:
    with line._places() as places:
        places[:] = [place.model_copy(update={"asked_at": place.asked_at - minutes * 60}) if place.run_id == run_id else place for place in places]


@pytest.mark.parametrize("projects", [(), ("platform",)], ids=["none named", "one named"])
def test_the_other_projects_runs_start_before_one_of_a_project_that_goes_last(at_work, started, projects):
    """Whatever the rank of a run it named; inside each group the priorities, then the order asked. Named none, one line for all."""
    line = _last(projects=projects)
    busy = at_work("busy", cwd="/dev/platform")
    build, shop = line.enter(_of("/dev/platform")).run_id, line.enter(_of("/dev/shop", parent="ended")).run_id
    wanted = line.enter(_of("/dev/platform/.worktrees/slice", parent="ended")).run_id
    site, resumed = line.enter(_of("/dev/site", parent="ended")).run_id, register_run(run_id="resumed", pid=None, cwd="/dev/platform")
    near = line.enter(_of("/dev/platform-notes", parent="ended")).run_id
    with line.resuming(resumed) as admitted:
        assert not admitted
    reg.shared_state_path(spawn_line.PRIORITY_STATE).write_text(json.dumps({"runs": {wanted: {"rank": [9]}, site: {"rank": [2]}}}))
    first = [site, shop, near, wanted, build, "resumed"] if projects else [wanted, site, build, shop, near, "resumed"]
    assert _queued(line) == first
    assert busy.poll() is None, "a run at work goes on"
    _free(busy)
    others = [run_id for run_id in first[1:] if run_id != "resumed"]
    assert [line._turn(run_id) for run_id in others] == ["wait"] * len(others)
    with line.resuming(resumed) as admitted:
        assert not admitted
    assert line._turn(first[0]).state == "starting"


def test_a_run_joining_the_line_is_told_its_place_among_its_own_group(at_work, started):
    line = _last()
    at_work("busy")
    build = line.enter(_of("/dev/platform"))
    assert line.enter(_of("/dev/shop", parent="ended")).ahead == 0 and line.enter(_of("/dev/site", parent="ended")).ahead == 1
    register_run(run_id="resumed", pid=None, cwd="/dev/shop")
    assert line.waits("resumed").startswith("en file : 2 avant elle"), "the two before it, none of the project that goes last"
    register_run(run_id="rebuild", pid=None, cwd="/dev/platform")
    assert line.waits("rebuild").startswith("en file : 3 avant elle"), "every one of them, and its own project's asked before"
    assert line.describe(build.run_id).startswith("en file : 2 avant elle")


def test_a_run_that_goes_last_in_line_changes_no_rank_among_the_others(at_work, started):
    at_work("busy")
    orders = []
    for builds in (False, True):
        line = _last()
        asked = [line.enter(_of("/dev/shop", session=session)).run_id for session in ("s1", "s1")]
        build = line.enter(_of("/dev/platform", parent="ended")).run_id if builds else None
        asked += [line.enter(_of("/dev/shop", session=session)).run_id for session in ("s2", "s1")]
        orders.append([asked.index(run_id) for run_id in _queued(line) if run_id != build])
        for run_id in (*asked, *([build] if build else [])):
            line.leave(run_id)
    assert orders[0] == orders[1] and orders[0] != [0, 1, 2, 3], "the other conversation's new ask passes, the same way"


@pytest.mark.parametrize("folder, first", [("/dev/shop", True), ("/dev/platform", False)])
def test_a_place_a_run_gave_back_goes_to_the_other_projects_first(at_work, started, folder, first):
    """The child of a run waiting on its agents takes the place it gave back ahead of the line, but not ahead of what it gives way to."""
    line, me = _last(), os.getpid()
    at_work("lead", cwd=folder)
    busy = at_work("busy")
    with line._asides() as asides:
        asides.append(spawn_line.Aside(run_id="lead", since=time.time(), holder=me, holder_started=process_started(me)))
    shop, child = line.enter(_of("/dev/shop", parent="ended")).run_id, line.enter(_of(folder, parent="lead")).run_id
    assert _queued(line) == [shop, child]
    _free(busy)
    with line._places() as places:
        line._publish(places, line._at_work(places))
    assert json.loads(reg.shared_state_path(READY_STATE).read_text())["ids"] == ([child] if first else [])
    assert (line._turn(child) != "wait") is first
    if not first:
        assert line._turn(shop).state == "starting"


def test_the_memory_free_again_the_other_projects_runs_start_first(at_work, started, monkeypatch):
    """Each held run reads the memory by itself: the one of the project that goes last looked first and took what had freed."""
    line = _last(limit=1)
    build, shop = (register_run(run_id=name, pid=None, cwd=f"/dev/{name}") for name in ("platform", "shop"))
    waiting = line._memory_hold
    monkeypatch.setattr(SpawnLine, "_memory_hold", lambda self, small=False: MEMORY_HELD)
    monkeypatch.setattr(spawn_line, "turn_hold", lambda *_: MEMORY_HELD)
    for run in (build, shop):
        with line.resuming(run) as admitted:
            assert not admitted
    assert _queued(line) == [], "both held"
    monkeypatch.setattr(SpawnLine, "_memory_hold", lambda self, small=False: waiting())
    monkeypatch.setattr(spawn_line, "turn_hold", lambda *_: None)
    with line.resuming(build) as admitted:
        assert not admitted, "it looks first, and gives way"
    assert line.waits("platform").startswith("en file : 1 avant elle")
    with line.resuming(shop) as admitted:
        assert admitted
        at_work("shop-turn")
    with line.resuming(build) as admitted:
        assert not admitted, "the place is taken"


@pytest.mark.parametrize("resumed", [False, True], ids=["a spawn", "a resumed turn"])
def test_a_run_let_go_by_its_hold_gives_way_at_that_same_look(at_work, started, monkeypatch, resumed):
    """It stands where it was held, ahead of another project's run a refused start put back at the end (`_defer`)."""
    line = _last()
    busy, build = at_work("busy"), register_run(run_id="build", pid=None, cwd="/dev/platform")
    if resumed:
        monkeypatch.setattr(spawn_line, "turn_hold", lambda *_: MEMORY_HELD)
        with line.resuming(build) as admitted:
            assert not admitted
        monkeypatch.setattr(spawn_line, "turn_hold", lambda *_: None)
    else:
        held = line.enter(_of("/dev/platform", parent="ended")).run_id
        with line._places() as places:
            places[0] = places[0].model_copy(update={"said": MEMORY_HELD.line(), "holds": (MEMORY_HELD,)})
    shop = line.enter(_of("/dev/shop", parent="ended")).run_id
    with line._places() as places:
        places.sort(key=lambda place: place.run_id == shop)
    _free(busy)
    if resumed:
        with line.resuming(build) as admitted:
            assert not admitted
    else:
        assert line._turn(held) == "wait"
    assert line._turn(shop).state == "starting"


def test_a_turn_his_own_message_opens_never_goes_last(at_work, started, monkeypatch):
    """Written to a run at rest, or to one already in line: it goes back to where its asking puts it."""
    line, items = _last(), {}
    monkeypatch.setattr(spawn_line.agent_queue, "items_seen", lambda run_id: items.get(run_id, []))
    his = [SimpleNamespace(state="pending", sender="lead", message_id="m1"), SimpleNamespace(state="pending", sender=reg.PERSON_SENDER, message_id="m2")]
    busy = at_work("busy")
    items["asked"], items["never"] = his, his[:1]
    for name in ("asked", "told-later", "never"):
        with line.resuming(register_run(run_id=name, pid=None, cwd="/dev/platform")) as admitted:
            assert not admitted
    shop = line.enter(_of("/dev/shop", parent="ended")).run_id
    assert _queued(line) == ["asked", shop, "told-later", "never"]
    items["told-later"] = his
    assert _queued(line) == ["asked", "told-later", shop, "never"]
    _free(busy)
    with line.resuming(reg.get_run("asked")) as admitted:
        assert admitted


def test_a_run_that_waited_past_the_bound_takes_its_rank_back(at_work, started):
    line = _last(last_max_minutes=30)
    at_work("busy")
    build, later = line.enter(_of("/dev/platform", parent="ended")).run_id, line.enter(_of("/dev/platform", parent="ended")).run_id
    shop = line.enter(_of("/dev/shop", parent="ended")).run_id
    _older(line, build, 29)
    assert _queued(line) == [shop, build, later]
    _older(line, build, 2)
    assert _queued(line) == [build, shop, later], "ahead of what was asked after it"
    assert line.enter(_of("/dev/site", parent="ended")).ahead == 2 and _queued(line)[0] == build


def _conversation(name: str) -> str:
    register_run(run_id=name, pid=None, cwd=f"/dev/{name}")
    return name


def test_a_conversation_with_nobody_at_work_takes_the_next_place_whatever_the_ranks(at_work, started):
    """2026-12-29: five runs of one conversation waited close to three hours, none at work, behind another's higher ranked asks. One
    place each, the longest waiting first; then the ranks again."""
    line = _last(limit=1)
    shop, game, site = (_conversation(name) for name in ("shop", "game", "site"))
    busy = at_work("busy", parent_run_id=shop)
    asked = {(top, n): line.enter(_of(f"/dev/{top}", parent=top)).run_id for n in (1, 2) for top in (shop, game, site)}
    build = line.enter(_of("/dev/platform", parent=_conversation("platform"))).run_id
    for top, minutes in ((site, 50), (game, 40)):
        _older(line, asked[top, 1], minutes)
    ranks = {asked[shop, 1]: {"rank": [9]}, asked[shop, 2]: {"rank": [8]}, asked[game, 2]: {"rank": [2]}}
    reg.shared_state_path(spawn_line.PRIORITY_STATE).write_text(json.dumps({"runs": ranks}))
    assert _queued(line)[:4] == [asked[site, 1], asked[game, 2], asked[shop, 1], asked[shop, 2]]
    assert set(_queued(line)[4:6]) == {asked[game, 1], asked[site, 2]} and _queued(line)[6:] == [build]
    _free(busy)
    assert line._turn(asked[shop, 1]) == "wait" and line._turn(asked[site, 1]).state == "starting"
    assert _queued(line)[:2] == [asked[game, 2], asked[shop, 1]], "the first one's conversation has its run at work now"


def test_a_run_an_older_galaius_holds_keeps_its_rank_and_the_line_goes_on(at_work, started):
    """2026-12-29, an update under a full line: the older holder waited on the ranks' head, that one on the run left out. None started."""
    line = _last(limit=1)
    shop, game = _conversation("shop"), _conversation("game")
    busy = at_work("busy", parent_run_id=shop)
    first, left_out = line.enter(_of("/dev/shop", parent=shop)).run_id, line.enter(_of("/dev/game", parent=game)).run_id
    assert _queued(line) == [left_out, first]
    with line._places() as places:   # as a galaius that does not know the rule wrote it
        places[:] = sorted((place.model_copy(update={"knows_turns": place.knows_turns and place.run_id != left_out}) for place in places),
                           key=lambda place: place.run_id == left_out)
    assert _queued(line) == [first, left_out]
    _free(busy)
    assert line._turn(first).state == "starting"


def test_his_own_conversation_answering_him_alone_has_none_of_its_agents_at_work(at_work, started, monkeypatch):
    """The conversation he talks to is never counted: it at work serves none of the agents it waits for."""
    monkeypatch.setattr(SpawnLine, "_owners", staticmethod(lambda: frozenset({"game"})))
    line = _last(limit=1)
    shop, _ = _conversation("shop"), at_work("game")
    at_work("busy", parent_run_id=shop)
    first, child = line.enter(_of("/dev/shop", parent=shop)).run_id, line.enter(_of("/dev/game", parent="game")).run_id
    assert _queued(line) == [child, first]


def test_no_project_named_any_more_puts_every_run_back_at_its_rank(at_work, started):
    line = _last()
    at_work("busy")
    build, shop = line.enter(_of("/dev/platform", parent="ended")).run_id, line.enter(_of("/dev/shop", parent="ended")).run_id
    assert _queued(line) == [shop, build] and _queued(_last(projects=())) == [build, shop]


def test_the_line_reads_its_places_from_config_env_at_each_look(monkeypatch, tmp_path):
    """Raised in `config.env`, the places count at the next look of every waiter, whatever its process was launched with."""
    from galaius.config.user import UserConfig

    monkeypatch.setenv("GALAIUS_AGENT_RUNS_MAX", "6")
    monkeypatch.setattr(UserConfig, "PATH", tmp_path / "config.env")
    monkeypatch.delenv("GALAIUS_AGENT_RUNS_LAST_PROJECTS", raising=False)   # an agent running this carries its computer's
    monkeypatch.delenv("GALAIUS_AGENT_RUNS_LAST_MAX_MINUTES", raising=False)
    assert SpawnLine.here().limit == 6
    (tmp_path / "config.env").write_text("GALAIUS_AGENT_RUNS_MAX=10\n")
    assert SpawnLine.here().limit == 10 and SpawnLine.here().last_projects == frozenset()
    (tmp_path / "config.env").write_text("GALAIUS_AGENT_RUNS_LAST_PROJECTS=platform, tools\nGALAIUS_AGENT_RUNS_LAST_MAX_MINUTES=45\n")
    assert SpawnLine.here().last_projects == {"platform", "tools"} and SpawnLine.here().last_max_minutes == 45
    (tmp_path / "config.env").write_text("GALAIUS_AGENT_RUNS_LAST_PROJECTS=\n")
    assert SpawnLine.here().last_projects == frozenset()
    for unread in (b"GALAIUS_AGENT_RUNS_MAX=ten\n", b"GALAIUS_AGENT_MEMORY_SOFT_PERCENT=41\n", b"\xff\xfe\x00binary"):
        (tmp_path / "config.env").write_bytes(unread)  # a hand edit the line refuses: the launch values, never a dead waiter
        assert SpawnLine.here().limit == 6


def test_a_place_held_while_work_under_way_goes_in_keeps_its_rank_ahead_of_it(at_work, started):
    """2026-12-01, the agents' memory at 86 %: a place held is ranked like one waiting, so it is back in line at its place
    once its hold lifts, ahead of a run's child that went in meanwhile."""
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    at_work("busy")
    new_ask = line.enter(Spawn(task="build it", cwd=".", agent="code-reviewer", session_id="older"))
    with line._places() as places:  # its start held, as `_defer` leaves it
        places[0] = places[0].model_copy(update={"said": "en pause : mémoire des agents à 86 %"})
    child = line.enter(Spawn(task="test it", cwd=".", agent="code-reviewer", parent_run_id="ended-maker", session_id="older"))
    with line._places() as places:  # the hold lifts
        places[:] = [place.model_copy(update={"said": ""}) for place in places]
    assert [place.run_id for place in line._places_seen() if place.queued()] == [new_ask.run_id, child.run_id]


# The next free place goes to the spawn queued first. 2026-12-08: an urgent spawn (no parent run) sat first in line for
# 14 min, « en file : 0 avant elle », while 7 resumed turns and 2 children, each queued after it, started ahead of it.


def _urgent() -> Spawn:
    return Spawn(task="unblock the releases", cwd=".", agent="infra-engineer", session_id="coordinator")


def _free(holder: subprocess.Popen) -> None:
    holder.kill()
    holder.wait()


def _queued(line: SpawnLine) -> list[str]:
    return [place.run_id for place in line._places_seen() if place.queued()]


def test_a_message_to_a_stopped_run_sent_after_a_spawn_queued_waits_behind_it_and_is_told_its_true_place(at_work, started):
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    busy = at_work("busy")
    urgent = line.enter(_urgent())
    stopped = register_run(run_id="stopped", pid=None)
    assert line.waits("stopped").startswith("en file : 1 avant elle")          # what `agents send` prints, before it joins
    with line.resuming(stopped) as admitted:
        assert not admitted
    assert _queued(line) == [urgent.run_id, "stopped"] and line.waits("stopped").startswith("en file : 1 avant elle")
    _free(busy)
    with line.resuming(stopped) as admitted:                                    # its dispatcher looks first: not its turn
        assert not admitted
    assert line._turn(urgent.run_id).state == "starting"


def test_a_child_of_a_running_run_waits_behind_a_spawn_first_in_line(at_work, started):
    line = SpawnLine(limit=2, waiting_flag_minutes=5, waiting_gap_seconds=60)
    busy = at_work("busy")
    at_work("lead")
    at_work("critic", parent_run_id="lead")                                     # shares its lead's place: both places taken
    urgent = line.enter(_urgent())
    tester = line.enter(_spawn(parent="lead"))                                  # the lead's second child takes a place of its own
    assert (urgent.ahead, tester.ahead) == (0, 1)
    _free(busy)
    assert line._turn(tester.run_id) == "wait"
    assert line._turn(urgent.run_id).state == "starting"


MEMORY_HELD = Hold(cause=MemoryReading(at=0.0, used_percent=86.0, release_percent=75))


def test_the_memory_pause_holds_a_resumed_turn_as_it_holds_a_spawn(at_work, started, monkeypatch):
    """A light run (read-only tools), never held for a place, is still held by the memory, its spawn and its resumed turn
    alike; it starts once the memory is back under its limit."""
    line = SpawnLine(limit=2, waiting_flag_minutes=5, waiting_gap_seconds=60)
    at_work("busy")
    run = register_run(run_id="reader", pid=None, served_tools=READING)
    monkeypatch.setattr(SpawnLine, "_memory_hold", lambda self, small=False: MEMORY_HELD)
    assert line.enter(_urgent()).ahead is not None                              # the spawn held by the memory
    with line.resuming(run) as admitted:
        assert not admitted
    assert line.waits("reader") == MEMORY_HELD.line()
    monkeypatch.setattr(SpawnLine, "_memory_hold", lambda self, small=False: None)
    with line.resuming(run) as admitted:
        assert admitted


def test_a_turn_waiting_for_a_place_alone_is_looked_at_by_the_line_alone(at_work, started, monkeypatch):
    """Between two whole looks (`agent_queue.dispatch`) the line says whether its place came, and at the head it still tells
    the runs behind which of them start; out of the line, or held by something else, the whole look decides."""
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    busy = at_work("busy")
    stopped = register_run(run_id="stopped", pid=None)
    assert not line.still_waits("stopped"), "not in line: nothing says it waits"
    with line.resuming(stopped) as admitted:
        assert not admitted
    reg.shared_state_path(READY_STATE).unlink()
    assert line.still_waits("stopped") and json.loads(reg.shared_state_path(READY_STATE).read_text())["ids"] == []
    behind = line.enter(_urgent())
    assert not line.still_waits(behind.run_id), "a spawn has its own waiter"
    with line.resuming(register_run(run_id="later", pid=None)) as admitted:
        assert not admitted
    assert line.still_waits("stopped")                                          # the head looks, and says so
    with monkeypatch.context() as patched:
        patched.setattr(SpawnLine, "_judged", lambda *_, **__: pytest.fail("a turn behind the head reads what the head said"))
        assert line.still_waits("later")
    reg.shared_state_path(READY_STATE).write_text(json.dumps({"at": time.time() - 60, "ids": []}))
    assert line.still_waits("later")                                            # a head gone quiet: it judges by itself
    _free(busy)
    assert not line.still_waits("stopped")
    with line.resuming(stopped) as admitted:
        assert admitted


def test_the_place_that_frees_goes_to_the_spawn_first_in_line_whoever_looks_first(at_work, started):
    """One place frees: the child of an ended run and a resumed turn, both queued after it, look before the head does and
    neither takes it; the head's publication names neither to start ahead of the line."""
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    busy = at_work("busy")
    urgent = line.enter(_urgent())
    child = line.enter(_spawn(parent="ended-maker"))
    stopped = register_run(run_id="stopped", pid=None)
    with line.resuming(stopped) as admitted:
        assert not admitted
    assert line.describe(urgent.run_id).startswith("en file : 0 avant elle")
    assert line.describe(child.run_id).startswith("en file : 1 avant elle")
    _free(busy)
    assert line._turn(child.run_id) == "wait"
    with line.resuming(stopped) as admitted:
        assert not admitted
    with line._places() as places:
        line._publish(places, line._at_work(places))
    assert json.loads(reg.shared_state_path(READY_STATE).read_text())["ids"] == []
    assert line._turn(urgent.run_id).state == "starting"


def test_the_deployer_starts_ahead_of_every_place_with_every_place_taken_and_the_memory_past_its_limit(at_work, started, monkeypatch):
    """2026-12-09: a deployer spawn waited in line like a maker (10 of 10 places taken, the agents' memory at 82-89 %) while 3
    ready slices said « no drain runs », every maker waiting on its deploy holding its place longer. It frees places by
    shipping: neither a place nor the memory holds it, a spawn, a place already in line or a resumed turn."""
    line = SpawnLine(limit=10, waiting_flag_minutes=5, waiting_gap_seconds=60, unqueued_roles=frozenset({"deployer"}))
    for holder in range(10):
        at_work(f"maker-{holder}")
    monkeypatch.setattr(SpawnLine, "_memory_hold", lambda self, small=False: MEMORY_HELD)
    urgent = line.enter(_urgent())
    assert urgent.ahead == 0
    with line._places() as places:   # a deployer spawn an older galaius put in line, held by the memory as it went in
        places.append(places[0].model_copy(update={"run_id": "deployer-queued", "role": "deployer", "asked_at": time.time(),
                                                   "spawn": places[0].spawn.model_copy(update={"agent": "deployer"})}))
    assert line._turn(urgent.run_id) == "wait"
    assert line._turn("deployer-queued").state == "starting"
    assert line.enter(_spawn().model_copy(update={"agent": "deployer"})).ahead is None
    deployer = register_run(run_id="deployer-run", pid=None, agent="deployer", served_tools=None)
    assert line.waits("deployer-run") is None
    with line.resuming(deployer) as admitted:
        assert admitted


@pytest.mark.parametrize("told, starts", [((), False), (("writer",), True), (("other",), False)], ids=["not-told", "told", "told-another"])
def test_a_run_starts_the_agent_its_server_named_as_having_what_it_lacks(at_work, started, monkeypatch, tmp_path, told, starts):
    """Owner 2026-12-24 « If one agent thus wants to access something another agent has access to, it needs to ask it »: a role whose
    relations do not name the asker is started when the server told that very run to ask it, as its own child, and by no other word."""
    lead = str(uuid.uuid4())
    policy = Policy(agents={"writer": "m", "tester": "m"}, providers={"claude": True}, agent_tools={"tester": ["Read"], "writer": ["Read"]},
                    relations={"writer": (AgentRelation(caller="main"),)})
    monkeypatch.setattr(spawn_line, "load_policy", lambda: policy)
    asked = []
    monkeypatch.setattr(spawn_line.HolderAsks, "told", classmethod(lambda cls, run_id, role: asked.append(run_id) or role in told))
    monkeypatch.setenv("GALAIUS_PARENT_RUN_ID", lead)
    _ended(lead, agent="tester", session_id="s1", parent_run_id=None, cwd=str(tmp_path))
    asker = Asker(kind="run", run_id=lead, role="tester")
    free, refused = Spawn.reach(asker, None, None, agent="writer")
    assert (free, refused is None) == (False, starts) and asked == [lead]
    assert Spawn.reach(asker, None, "another-pc", agent="writer")[1] is not None and Spawn.reach(asker, None, None, agent="writer", parent_run_id="other")[1] is not None
    spawn = Spawn.asked(task="read his notes", cwd=str(tmp_path), agent="writer", session_id="s1", asker=asker, title="His notes")
    line = SpawnLine(limit=8, waiting_flag_minutes=5, waiting_gap_seconds=60)
    _no_record_lock_under_the_line(monkeypatch)
    assert spawn.holder == starts and Spawn.model_validate_json(spawn.model_dump_json()).holder == starts, "kept while it waits"
    if not starts:
        with pytest.raises(spawn_line.RelationRefused):
            line.enter(spawn)
        return
    assert line.enter(spawn).ahead is None and spawn.fresh


def test_a_run_waiting_past_the_bound_starts_before_every_priority(at_work, started, monkeypatch):
    """2026-12-31: four runs of one project waited up to 6.7 h while another's, serving asks repeated nine times, kept going ahead."""
    line, items = _last(limit=1, projects=(), wait_max_minutes=45), {}
    monkeypatch.setattr(spawn_line.agent_queue, "items_seen", lambda run_id: items.get(run_id, []))
    shop, site = _conversation("shop"), _conversation("site")
    busy = [at_work("busy", parent_run_id=shop), at_work("busy-too", parent_run_id=site)]
    late, later = (line.enter(_of("/dev/site", parent=site)).run_id for _ in range(2))
    ranks = {}

    def raised() -> str:   # the shop's ask, repeated once more: a new run of it, ranked over all before
        run_id = line.enter(_of("/dev/shop", parent=shop)).run_id
        ranks[run_id] = {"rank": [9, len(ranks)]}
        reg.shared_state_path(spawn_line.PRIORITY_STATE).write_text(json.dumps({"runs": ranks}))
        return run_id

    asked = [raised(), raised()]
    _older(line, late, 44)
    assert _queued(line) == [*reversed(asked), late, later], "under it, the ranks"
    _older(line, late, 2)
    asked.append(raised())
    assert _queued(line) == [late, *reversed(asked), later]
    _older(line, later, 60)
    assert _queued(line) == [later, late, *reversed(asked)], "past it, the longest waiting first"
    items["his"] = [SimpleNamespace(state="pending", sender=reg.PERSON_SENDER, message_id="m")]
    with line.resuming(register_run(run_id="his", pid=None, cwd="/dev/shop")) as admitted:
        assert not admitted
    assert _queued(line)[:3] == ["his", later, late], "a turn his own message opens goes before all"
    line.leave("his")
    for one in busy:
        _free(one)
    assert line._turn(asked[-1]) == "wait" and line._turn(later).state == "starting"


def test_a_project_that_goes_last_waits_no_longer_than_the_bound(at_work, started):
    line = _last(limit=1, wait_max_minutes=45, last_max_minutes=120)
    at_work("busy")
    build, shop = line.enter(_of("/dev/platform", parent="ended")).run_id, line.enter(_of("/dev/shop", parent="ended")).run_id
    assert _queued(line) == [shop, build]
    _older(line, build, 46)
    assert _queued(line) == [build, shop]


@pytest.mark.parametrize("resumed", [False, True], ids=["a spawn", "a resumed turn"])
def test_a_run_an_older_galaius_put_in_line_is_bounded_from_its_holders_next_look(at_work, started, resumed):
    """Ahead before that, it would wait on the head its holder sees, which waits on it."""
    line = _last(limit=1, projects=(), wait_max_minutes=45)
    at_work("busy")
    first = line.enter(_of("/dev/shop", parent="ended")).run_id
    run = register_run(run_id="late", pid=None, cwd="/dev/site") if resumed else None

    def look() -> str:
        if run is None:
            return line._turn(late)
        with line.resuming(run) as admitted:
            return "starting" if admitted else "wait"

    late = "late" if run is not None else line.enter(_of("/dev/site", parent="ended")).run_id
    assert look() == "wait"
    with line._places() as places:
        places[:] = [place.model_copy(update={"asked_at": place.asked_at - 7200 * (place.run_id == late), "knows_bound": False}) for place in places]
    assert _queued(line) == [first, late]
    assert look() == "wait"
    assert _queued(line) == [late, first]


def test_a_start_that_can_never_be_leaves_the_line_once_its_asker_is_told(at_work, started, monkeypatch):
    """2026-12-30: a second legal director of one project was refused, its asker told; it stood in the line for the day after."""
    sent, now = [], time.time()
    monkeypatch.setattr(spawn_line.messaging, "deliver_message", lambda run_id, message, **rest: sent.append(run_id) or SimpleNamespace(state="queued"))
    at_work("lead")
    line = _last(limit=1)
    asked = line.enter(_spawn("lead")).run_id
    with line._places() as places:
        places[0] = places[0].model_copy(update={"state": "failed", "said": "one run per project", "lost": True, "asked_at": now - 7200})
    line.report_lost()
    assert sent == ["lead"] and line.describe(asked).startswith("not started: one run per project"), "readable a moment more, by who waits on it"
    monkeypatch.setattr(spawn_line.time, "time", lambda: now + spawn_line.TOLD_KEPT_SECONDS + 60)
    assert line._places_seen() == []
