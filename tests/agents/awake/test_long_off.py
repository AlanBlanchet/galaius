"""What was under way when this computer stopped goes on when it starts, however long it was off or asleep (`galaius.host.awake`).
Owner 2027-01-01: his PC off 29 h, 13 runs at work when it stopped stayed stopped; reports owed and messages waiting were dropped
as « 29.1 h » old."""

import time

import pytest

from galaius.agents import agent_queue
from galaius.agents import registry as reg
from galaius.agents.turns import handback
from galaius.host.awake import Awake
from tests.agents.test_agent_registry import resuming  # noqa: F401 — fixture
from tests.agents.turns.owed.test_owed_reports import _watch
from tests.agents.turns.test_handback import _answered, _carried_since_ever, _ended, _no_signal, sent  # noqa: F401 — fixtures
from tests.support.agents import setup_queue

HOUR, DAY = 3600.0, 86400.0
OFF = [pytest.param(29 * HOUR, id="29-hours"), pytest.param(3 * DAY, id="3-days"), pytest.param(14 * DAY, id="2-weeks")]
#: How the time off reaches a reader: its service looked since (the stretch is written), or the reader comes first after a start.
LOOKED = [pytest.param(True, id="its-service-looked-since"), pytest.param(False, id="read-before-its-first-look")]


@pytest.fixture(autouse=True)
def _two_hours(monkeypatch, _carried_since_ever):  # noqa: F811
    """A queued message, and a report for an agent, wait two hours, as installed."""
    monkeypatch.setenv("GALAIUS_AGENT_MESSAGE_EXPIRY_HOURS", "2")


def _stopped(at: float, *, looked_since: bool = True, on_again: float | None = None) -> None:
    """This computer last looked `at`, then nothing (off, or asleep) until `on_again` (now), where `looked_since` says its service looked."""
    with reg.shared_state(reg._AWAKE) as (_raw, write, _keep):
        write(Awake(looked=at).written())
    if looked_since:
        reg.looked_awake(on_again)


def _cut(run_id: str, at: float, *, pid: int = 431, **fields) -> None:
    """Run `run_id` at work, its process gone since `at`."""
    reg.register(run_id=run_id, pid=pid, provider="claude", name="w", agent="app-engineer", model="claude-opus-5-5")
    reg._merge_record_locked(run_id, {"status": "interrupted", "finished_at": at, **fields})


def _owed() -> list[str]:
    return sorted(run.run_id for run, _cut in reg.schedule_resumes())


@pytest.mark.parametrize("looked", LOOKED)
@pytest.mark.parametrize("off", OFF)
def test_a_run_cut_as_the_computer_stopped_comes_back_whatever_the_time_off(resuming, off, looked):  # noqa: F811
    now = time.time()
    _cut("at-work", now - off - 40)
    _stopped(now - off, looked_since=looked)

    assert _owed() == ["at-work"]
    assert reg.self_resuming(reg.get_run("at-work"))   # the run that asked it is not told of a cut it comes back from


@pytest.mark.parametrize("off", OFF)
def test_the_day_it_has_is_counted_while_the_computer_is_on(resuming, off):  # noqa: F811
    """A day of this computer on after its end, before the stop or after it, and it is left to a person as before."""
    now = time.time()
    _cut("before", now - off - 25 * HOUR)
    _cut("at-work", now - off - 40, pid=432)
    _stopped(now - off)
    assert _owed() == ["at-work"]

    with reg.shared_state(reg._AWAKE) as (raw, write, _keep):   # 25 hours on since, a look every few seconds
        write(Awake.read(raw).model_copy(update={"looked": now + 25 * HOUR}).written())
    assert [run.run_id for run, _cut in reg.schedule_resumes(now=now + 25 * HOUR)] == []


def test_runs_abandoned_before_the_stop_stay_asleep(resuming):  # noqa: F811
    """2026-11-24: 37 runs cut up to a month before woke at once and re-ran stale briefs. Two weeks off wake none of them."""
    now, off = time.time(), 14 * DAY
    for index in range(37):
        _cut(f"old-{index:02d}", now - off - (30 + index * 19) * HOUR, pid=500 + index)
    _cut("at-work", now - off - 40)
    _stopped(now - off)

    assert _owed() == ["at-work"]


def test_a_run_its_person_stopped_stays_stopped(resuming):  # noqa: F811
    now = time.time()
    _cut("his-stop", now - 29 * HOUR - 40, stopped_by={"kind": "person"}, held_at=now - 29 * HOUR - 40)
    _stopped(now - 29 * HOUR)

    assert _owed() == [] and not reg.self_resuming(reg.get_run("his-stop"))


@pytest.mark.parametrize("resumes_made, comes_back", [(1, True), (reg.AUTO_RESUMES_PER_CUT, False)], ids=["resumed-once", "resumed-twice-in-a-row"])
@pytest.mark.parametrize("stopped_with_the_pc", [True, False])
def test_a_run_resumed_minutes_before_the_next_stop_comes_back_and_its_resumes_in_a_row_stay_counted(resuming, stopped_with_the_pc, resumes_made, comes_back):  # noqa: F811
    """Started again, then the computer is switched off within `RESUME_GRACE`: that is no resume that failed. One whose process
    went away by itself that soon, the computer on, is left to a person as before."""
    now, off = time.time(), 29 * HOUR
    _cut("again", now - off - 40, resumed_at=now - off - 200, resumed_cut="process_gone", resumed_cuts=resumes_made)
    if stopped_with_the_pc:
        _stopped(now - off)
    else:
        _stopped(now - off - 2 * HOUR, on_again=now - off - HOUR)   # back on an hour before its end, and on since
        with reg.shared_state(reg._AWAKE) as (raw, write, _keep):
            write(Awake.read(raw).model_copy(update={"looked": now}).written())

    assert _owed() == (["again"] if comes_back and stopped_with_the_pc else [])


@pytest.mark.parametrize("looked", LOOKED)
@pytest.mark.parametrize("off", OFF)
def test_a_report_owed_when_the_computer_stopped_is_handed_when_it_starts(sent, off, looked):  # noqa: F811
    now = time.time()
    _ended("lead", now - off - 900, agent="tech-lead")
    _ended("maker", now - off - 20, agent="backend-engineer", parent_run_id="lead")
    _answered("maker", "DONE: the last piece.")
    _stopped(now - off, looked_since=looked)

    handback.hand_back("maker")

    assert [call["run_id"] for call in sent] == ["lead"] and "the last piece" in sent[0]["message"]


def test_a_report_two_hours_old_with_the_computer_on_is_still_not_handed_to_an_agent(sent):  # noqa: F811
    now = time.time()
    _ended("lead", now - 32 * HOUR, agent="tech-lead")
    _ended("maker", now - 32 * HOUR + 60, agent="backend-engineer", parent_run_id="lead")
    _answered("maker", "DONE: the last piece.")
    _stopped(now - 29 * HOUR)   # three hours on after it ended, then off

    assert handback.hand_back("maker") == [] and sent == []


def _waiting(monkeypatch, run_id: str, at: float, *, state: str = "pending") -> list[str]:
    """Run `run_id`, ended, with one message queued `at` that no turn read (`pending`) or whose turn was cut (`running`); the runs
    handed to a dispatcher since."""
    provider = setup_queue(monkeypatch) if not reg.get_run(run_id) else None
    handed: list[str] = getattr(_waiting, "handed", [])
    if provider is not None:
        handed = _waiting.handed = []
        monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda run, **rest: handed.append(run) or 1)
        reg.register(run_id=run_id, pid=999999, provider=provider.name, name=run_id, task="t", agent="tester", provider_session_id=f"vendor-{run_id}")
    message_id = reg.record_message_event(from_run="operator", to_run=run_id, text="for it")
    assert message_id and agent_queue.enqueue(run_id, message_id=message_id, sender="operator")
    with reg.record_lock(run_id):
        reg._merge_record_locked(run_id, {"status": "done", "finished_at": at - 600})
        agent_queue._replace_item_locked(run_id, agent_queue.items(run_id)[-1].id, state=state, enqueued_at=at, started_at=at if state == "running" else None)
    handed.clear()
    return handed


@pytest.mark.parametrize("looked", LOOKED)
@pytest.mark.parametrize("off", OFF)
@pytest.mark.parametrize("state", ["pending", "running"], ids=["waiting-in-line", "its-turn-cut-by-the-stop"])
def test_a_message_waiting_when_the_computer_stopped_is_delivered_when_it_starts(monkeypatch, off, looked, state):
    now = time.time()
    handed = _waiting(monkeypatch, "r1", now - off - 300, state=state)
    _stopped(now - off, looked_since=looked)

    assert agent_queue.revive_orphans() == ["r1"] and handed == ["r1"]
    assert [item.state for item in agent_queue.items("r1")] == [state]


def test_a_message_older_than_its_hours_with_the_computer_on_still_expires(monkeypatch):
    now = time.time()
    handed = _waiting(monkeypatch, "r1", now - 32 * HOUR)
    _stopped(now - 29 * HOUR)   # three hours on after it was queued, then off

    assert agent_queue.revive_orphans() == [] and handed == []
    assert "expired" in agent_queue.items("r1")[0].error


def test_a_computer_that_slept_counts_as_one_switched_off_at_its_services_next_look(monkeypatch, sent):  # noqa: F811
    """A suspend stops no program: the same watch looks again hours later, and writes the stretch before it reads what waited."""
    now = time.time()
    handed = _waiting(monkeypatch, "r1", now - 9 * HOUR - 300)
    watch = _watch(queues_swept=0.0)
    _stopped(now - 9 * HOUR, looked_since=False)

    watch.tick()

    assert handed == ["r1"] and agent_queue.items("r1")[0].state == "pending"
    assert reg.awake().away == ((pytest.approx(now - 9 * HOUR), pytest.approx(now, abs=5)),)


@pytest.mark.parametrize("away, looked, since, now, on", [
    ((), 95.0, 0.0, 100.0, 100.0),
    (((1000.0, 4000.0),), 4990.0, 900.0, 5000.0, 1100.0),
    (((1000.0, 4000.0),), 4990.0, 2000.0, 5000.0, 1000.0),
    (((1000.0, 4000.0),), 8990.0, 4500.0, 9000.0, 4500.0),
    (((1000.0, 4000.0),), 4990.0, 900.0, 2000.0, 100.0),
    ((), 1000.0, 900.0, 5000.0, 100.0),
], ids=["never-away", "across-a-stretch", "from-inside-it", "after-it", "read-at-a-moment-inside-it", "no-look-yet-since-it-began"])
def test_seconds_on_leave_out_each_stretch_away(away, looked, since, now, on):
    assert Awake(looked=looked, away=away).seconds(since, now) == on


def test_looks_close_together_keep_no_stretch_and_the_oldest_stretches_go():
    awake = Awake()
    for at in range(0, 3000, 10):
        awake = awake.seen(float(at))
    assert awake.away == () and awake.seconds(0.0, 3000.0) == 3000.0
    for at in range(1, Awake.KEPT + 40):
        awake = awake.seen(at * 1000.0 + 5000)
    assert len(awake.away) == Awake.KEPT and Awake.read(awake.written()) == awake and Awake.read(b"{not json") == Awake()
