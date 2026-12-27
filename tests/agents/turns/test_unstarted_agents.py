"""A run whose agents have no record yet (in this computer's line, placed on another) has not ended for the run that asked
it: its interim words are no report, whoever reads the question (`handback.Asked.coming`). 2026-12-27: a director ended its
turn on « RUNNING » with its two agents in line; that text was handed as its report, and its final one reached nobody."""

import os
import time
from uuid import uuid4

import pytest

from galaius.agents import registry as reg
from galaius.agents import spawn_line
from galaius.agents.catalog import relations
from galaius.agents.spawn_line import Place, Spawn, SpawnLine
from galaius.agents.turns import handback, running_claim
from galaius.cli.commands.agents.runs import agents_list
from galaius.host.processes import process_started
from galaius.machine.peer import overflow
from tests.agents.turns.test_handback import _answered, _carried_since_ever, _ended, _no_signal, _watch, _working, sent  # noqa: F401 — fixtures

LEAD, DIRECTOR, SUB, MAKER = "lead", "director", "sub-director", "a1b2c3d4-maker"
INTERIM = "RUNNING: dispatched the tester; its report resumes me."


def in_line(parent: str, *, state: str = "waiting") -> None:
    """A tester run `parent` asked, in this computer's line: no record yet."""
    me = os.getpid()
    with spawn_line._listed(spawn_line.LINE_STATE, Place) as places:
        places.append(Place(run_id=MAKER, asked_at=time.time(), state=state, holder=me, holder_started=process_started(me), parent_run_id=parent,
                            role="tester", spawn=Spawn(task="check the rows", cwd=".", agent="tester", parent_run_id=parent, session_id="s1")))


def elsewhere(parent: str) -> None:
    """A tester run `parent` asked, placed on another PC and not answered yet."""
    me = os.getpid()
    overflow._keep(overflow.Placed(key="key-1", run_id=MAKER, machine_id=uuid4(), machine_name="Other PC", project=uuid4(), parent_run_id=parent,
                                   role="tester", task="check the rows", asked_at=time.time(), holder=me, holder_started=process_started(me)))


def at_work(parent: str) -> None:
    _working(MAKER, agent="tester", parent_run_id=parent)


def resting(*chain: str) -> None:
    """A lead whose turn ended, then each run of `chain` asked by the one before it, ended on interim words."""
    _ended(LEAD, 100.0, agent="main", session_id="s1")
    for at, (asker, run_id) in enumerate(zip((LEAD, *chain), chain), start=1):
        _ended(run_id, 100.0 + at, agent="production-manager" if run_id == DIRECTOR else "tech-lead", parent_run_id=asker, session_id="s1")
        _answered(run_id, INTERIM)


WAITS = [
    pytest.param((DIRECTOR,), in_line, id="1-its-agent-in-this-computers-line"),
    pytest.param((DIRECTOR,), elsewhere, id="1-its-agent-placed-on-another-pc"),
    pytest.param((DIRECTOR, SUB), in_line, id="2-two-below-an-agent-in-line"),
    pytest.param((DIRECTOR, SUB), at_work, id="2-two-below-an-agent-at-work"),
]


@pytest.mark.parametrize("chain, maker", WAITS)
def test_interim_words_are_no_report_while_an_agent_below_is_still_to_come(sent, chain, maker):  # noqa: F811
    resting(*chain)
    maker(chain[-1])

    for run_id in reversed(chain):
        assert handback.hand_back(run_id) == []
    assert sent == []
    assert [run.run_id for run in handback.reporting(LEAD).runs] == [DIRECTOR]


@pytest.mark.parametrize("chain, maker", WAITS)
@pytest.mark.parametrize("close, refused", [
    ("RUNNING: production-manager reports back here.", False),
    ("RUNNING: the tester checks the rows, production-manager reports back here.", False),
    ("RUNNING: a1b2c3d4 checks the rows; reports back here.", False),
    ("RUNNING: deployer ships it; reports back here.", True),
])
def test_a_running_close_stands_on_a_resting_agent_and_on_what_it_waits_on(sent, chain, maker, close, refused):  # noqa: F811
    resting(*chain)
    maker(chain[-1])
    for run_id in reversed(chain):
        handback.hand_back(run_id)   # the look of each end, as the watcher makes it
    _working(LEAD, agent="main", session_id="s1")
    _working("deployer-1", agent="deployer", parent_run_id="other-root")

    reason = running_claim.refusal(LEAD, close)

    assert (reason is not None) == refused, reason


def test_a_running_close_on_no_run_coming_back_says_the_two_ways_out(sent):  # noqa: F811
    """Nothing reports back once the director's report was carried: refused, and neither way out it names is refused next."""
    _ended(LEAD, 100.0, agent="main")
    _ended(DIRECTOR, 101.0, agent="production-manager", parent_run_id=LEAD)
    _answered(DIRECTOR, "DONE: shipped.")
    assert handback.hand_back(DIRECTOR)
    _working(LEAD, agent="main")

    reason = running_claim.refusal(LEAD, "RUNNING: production-manager reports back here.")

    assert reason is not None and "no run of yours" in reason
    assert "DONE, or BLOCKED: <reason>" in reason and "PARTIAL" not in reason and "message" in reason.splitlines()[-1]


@pytest.mark.parametrize("maker", [in_line, elsewhere])
def test_every_reader_says_a_run_resting_on_an_agent_with_no_record_has_not_ended(capsys, monkeypatch, maker):
    resting(DIRECTOR)
    maker(DIRECTOR)
    director, lead = reg.get_run(DIRECTOR), reg.get_run(LEAD)

    assert handback.owed_at_end(director) == ()
    assert "Your agents still at work: production-manager-director (project: none), between turns: its report is still to come." in relations.card(lead)
    assert "Your agents still at work: a1b2c3d4 tester" in relations.card(director)
    monkeypatch.setattr(reg, "resolve_session_id", lambda *_, **__: "s1")
    agents_list(session_id="s1")
    row = next(line for line in capsys.readouterr().out.splitlines() if "director" in line and "production-manager" not in line.split()[0])
    assert "waits on: a1b2c3d4 tester" in row


def test_the_record_of_a_turn_ended_on_an_agent_in_line_names_no_run_a_turn_is_coming_for():
    _ended(LEAD, 100.0, agent="main")
    _working(DIRECTOR, agent="production-manager", parent_run_id=LEAD)
    in_line(DIRECTOR)

    _answered(DIRECTOR, INTERIM)
    reg.finish(DIRECTOR, exit_code=0, first=0)

    assert reg.get_run(DIRECTOR).report_owed_to == ()


def cancelled() -> None:
    assert SpawnLine.here().cancel(MAKER) == MAKER


def failed() -> None:
    SpawnLine.here()._settle(MAKER, "its login was refused")


def started() -> None:
    at_work(DIRECTOR)
    SpawnLine.here().leave(MAKER)


@pytest.mark.parametrize("leaves, handed", [(cancelled, True), (failed, True), (started, False)])
def test_an_agent_that_leaves_the_line_unstarted_ends_the_wait_of_the_run_that_asked_it(sent, monkeypatch, leaves, handed):  # noqa: F811
    """Withdrawn or failed in line, it will never report: the director's words are its report from then on, and its asker
    is told at the watcher's next look, however long the line held that agent (older than a queued message waits). One
    that started is waited on as any run at work."""
    monkeypatch.setenv("GALAIUS_AGENT_MESSAGE_EXPIRY_HOURS", "0.0001")
    monkeypatch.setattr(SpawnLine, "report_lost", lambda self: [])   # its own notice goes to the asking run, read apart
    monkeypatch.setattr(SpawnLine, "revive", lambda self: [])
    resting(DIRECTOR)
    in_line(DIRECTOR)
    watch = _watch()
    reg._merge_record_locked(DIRECTOR, {"finished_at": time.time()})
    reg._merge_record_locked(LEAD, {"finished_at": time.time() - handback.GROUPED_SECONDS - 1})

    assert watch.tick() == [] and sent == []

    time.sleep(0.5)
    leaves()
    watch.tick()

    assert [(call["run_id"], INTERIM in call["message"]) for call in sent] == ([(LEAD, True)] if handed else [])


def test_a_look_reads_the_line_once_whatever_the_number_of_agents(sent, monkeypatch):  # noqa: F811
    """`_resume` runs at every end of a run: the line is one read per look, never one per agent asked about."""
    resting(DIRECTOR)
    in_line(DIRECTOR)
    for index in range(20):
        _ended(f"eng-{index:02d}", 150.0, agent="backend-engineer", parent_run_id=LEAD)
    reads, seen = [], spawn_line._seen
    monkeypatch.setattr(spawn_line, "_seen", lambda name, kind: reads.append(name) or seen(name, kind))

    assert handback._resume(LEAD) is not None and len(sent) == 1

    assert reads == [spawn_line.LINE_STATE]
