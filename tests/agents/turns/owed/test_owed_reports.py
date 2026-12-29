"""A report still owed to a conversation the person talks to reaches it (`handback.EndWatch`, `handback.Asked`). Owner 2026-12-29:
« Check why the Alan project stoped working like that. It said it had things to do, and just stopped »: his conversation ended its
turn waiting on two directors; both answered that day, neither answer was handed to it, and nothing looked again."""

import json
import os
import time
import uuid

import pytest

from galaius.agents import agent_queue
from galaius.agents import registry as reg
from galaius.agents.catalog import relations
from galaius.agents.turns import handback
from tests.agents.turns.test_handback import _answered, _carried_since_ever, _ended, _finishes, _no_signal, _Refusing, _working, sent  # noqa: F401 — fixtures
from tests.support.agents import setup_queue

HOUR = 3600.0
LEAD, DIRECTOR, MANAGER, MAKER = (f"{number}{str(uuid.UUID(int=number))[1:]}" for number in range(1, 5))   # its first 8 characters tell each apart


@pytest.fixture(autouse=True)
def _two_hours(monkeypatch):
    monkeypatch.setenv("GALAIUS_AGENT_MESSAGE_EXPIRY_HOURS", "2")


def _asks(asker: str, run_id: str, at: float, text: str = "Go on.") -> None:
    reg.record_message_event(from_run=asker, to_run=run_id, text=text)
    _dated(asker, run_id, at)


def _handed(run_id: str, to: str, at: float) -> None:
    reg.record_message_event(from_run=run_id, to_run=to, text="Its report.", reports=(run_id,))
    _dated(run_id, to, at)


def _dated(sender: str, to: str, at: float) -> None:
    """The last message between two runs, written `at` that time."""
    for run_id in (sender, to):
        path = reg.messages_path(run_id)
        *before, last = path.read_text().splitlines()
        path.write_text("\n".join((*before, json.dumps({**json.loads(last), "at": at}))) + "\n")


def _watch(**kept) -> handback.EndWatch:
    """A watch that looks at the endings alone: no queue sweep, no sweep of the reports still owed."""
    return handback.EndWatch(**{"owed_tried": time.time(), "queues_swept": time.time(), **kept})


def _to(sent: list[dict]) -> list[str]:  # noqa: F811
    return [call["run_id"] for call in sent]


def _asked_anew_while_an_older_ask_is_open(now: float) -> None:
    """Member 1: the director asked the manager something, answered its coordinator, was asked something new and ended on it; the
    manager still works, on what someone else asked it."""
    _ended(LEAD, now - 5 * HOUR, agent="main")
    _ended(DIRECTOR, now - 300, agent="marketing-director", parent_run_id=LEAD)
    reg._merge_record_locked(DIRECTOR, {"started_at": now - 30 * HOUR})
    _working(MANAGER, agent="production-manager", parent_run_id=LEAD)
    reg._merge_record_locked(MANAGER, {"started_at": now - 40 * HOUR, "asked_by": [DIRECTOR]})
    assert DIRECTOR in reg.get_run(MANAGER).askers
    _asks(DIRECTOR, MANAGER, now - 20 * HOUR)
    _handed(DIRECTOR, LEAD, now - 6 * HOUR)
    _asks(LEAD, DIRECTOR, now - 5.1 * HOUR, "And the three themes?")
    _answered(DIRECTOR, "DONE: the three themes.")


def test_an_answer_to_a_new_ask_never_waits_on_an_agent_asked_before_the_last_report(sent):  # noqa: F811
    now = time.time()
    _asked_anew_while_an_older_ask_is_open(now)

    handback.hand_back(DIRECTOR)

    assert _to(sent) == [LEAD] and "the three themes" in sent[0]["message"]
    assert handback.hand_back(DIRECTOR) == []


def test_what_a_run_concludes_once_that_agent_reported_is_handed_too(monkeypatch):
    """The report went while an agent of its run still worked: its run's words after that agent's own report reach the same
    conversation, which is told meanwhile that they are to come."""
    queue = _Refusing(monkeypatch, refusals=0)
    now = time.time()
    _asked_anew_while_an_older_ask_is_open(now)
    handback.hand_back(DIRECTOR)
    assert [run_id for run_id, _ in queue.sent] == [LEAD]
    assert DIRECTOR in {run.run_id for run in handback.reporting(LEAD).runs}
    assert handback.hand_back(DIRECTOR) == [] and len(queue.sent) == 1

    _finishes(MANAGER, "DONE: the manager's part.")
    handback.hand_back(MANAGER)
    assert DIRECTOR in [run_id for run_id, _ in queue.sent[1:]]
    reg.begin_turn(DIRECTOR, pid=os.getpid())
    _finishes(DIRECTOR, "DONE: with the manager's part.")
    queue.sent.clear()
    handback.hand_back(DIRECTOR)
    monkeypatch.setattr(handback, "GROUPED_SECONDS", 0.0)
    handback.hand_back(DIRECTOR)

    assert [run_id for run_id, _ in queue.sent] == [LEAD] and "with the manager's part" in queue.sent[0][1]
    assert DIRECTOR not in {run.run_id for run in handback.reporting(LEAD).runs}


def test_a_report_waits_on_an_agent_asked_for_the_same_ask(sent):  # noqa: F811
    now = time.time()
    _ended(LEAD, now - 5 * HOUR, agent="main")
    _ended(DIRECTOR, now - 300, agent="marketing-director", parent_run_id=LEAD)
    reg._merge_record_locked(DIRECTOR, {"started_at": now - 5 * HOUR})
    _answered(DIRECTOR, "RUNNING: the manager writes them; reports back here.")
    _working(MANAGER, agent="production-manager", parent_run_id=DIRECTOR)
    reg._merge_record_locked(MANAGER, {"started_at": now - HOUR})

    assert handback.hand_back(DIRECTOR) == [] and sent == []


@pytest.mark.parametrize("restarted", [False, True], ids=["the-same-watch", "a-new-watch"])
def test_an_end_written_after_the_look_that_followed_it_is_handed(sent, restarted):  # noqa: F811
    """Member 2: the manager's last agent ended; its record said so only after the next look had passed (another process writes it, with
    the time it ended). The look after found an end older than itself, and dropped it untried."""
    now = time.time()
    _ended(MANAGER, now - 1800, agent="production-manager")
    _working(MAKER, agent="backend-engineer", parent_run_id=MANAGER)
    watch = _watch()
    watch.live = watch.live | {MAKER}
    watch.tick()
    reg._merge_record_locked(MAKER, {"pid": None})
    watch.live = frozenset()             # that look saw its process gone, its end not written yet
    ended_at = watch.looked - 5
    _answered(MAKER, "DONE: the last piece.")
    reg.finish(MAKER, exit_code=0, first=0)
    reg._merge_record_locked(MAKER, {"status": "done", "finished_at": ended_at, "report_owed_to": [MANAGER]})

    (_watch() if restarted else watch).tick()

    assert _to(sent) == [MANAGER] and "the last piece" in sent[0]["message"]


def test_a_report_owed_to_the_persons_conversation_is_handed_however_late(sent):  # noqa: F811
    """Both members a day later: each look missed them; the sweep hands them in one message, once; an earlier version's one-time
    hand-back of owed reports, long made here, does not stand for it."""
    now = time.time()
    with reg.shared_state("handback-owed-handed") as (_raw, write, _keep):
        write(repr(now - 72 * HOUR).encode())
    _ended(LEAD, now - 23 * HOUR, agent="main")
    for run_id, role, at in ((DIRECTOR, "marketing-director", now - 20 * HOUR), (MANAGER, "production-manager", now - 14 * HOUR)):
        _ended(run_id, at, agent=role, parent_run_id=LEAD)
        _answered(run_id, f"DONE: {run_id}.")
    watch = _watch(owed_tried=0.0)

    watch.tick()

    assert _to(sent) == [LEAD] and all(f"DONE: {run_id}." in sent[0]["message"] for run_id in (DIRECTOR, MANAGER))
    watch.owed_tried = 0.0
    watch.tick()
    _watch(owed_tried=0.0).tick()
    assert len(sent) == 1


def test_the_sweep_hands_the_deepest_report_first(monkeypatch):
    """The manager owes the person's conversation its answer and its own agent's report never reached it: it reads that one first."""
    provider = setup_queue(monkeypatch)
    monkeypatch.setenv("GALAIUS_AGENT_TURN_REVIEWS", '{"coordinators": ["tester"]}')   # a role this test's provider starts
    now = time.time()
    _ended(LEAD, now - 23 * HOUR, agent="tester", provider=provider.name, provider_session_id="v-lead")
    _ended(MANAGER, now - 14 * HOUR, agent="tester", parent_run_id=LEAD, provider=provider.name, provider_session_id="v-manager")
    _answered(MANAGER, "RUNNING: the maker reports back here.")
    _ended(MAKER, now - 13 * HOUR, agent="backend-engineer", parent_run_id=MANAGER)
    _answered(MAKER, "DONE: the last piece.")

    _watch(owed_tried=0.0).tick()

    assert [item.sender for item in agent_queue.items(MANAGER)] == [MAKER] and agent_queue.items(LEAD) == []


def test_a_conversation_stopped_or_older_than_the_sweep_is_left_as_it_is(sent):  # noqa: F811
    now = time.time()
    for lead, status, at in (("stopped", "stopped", now - 5 * HOUR), ("old", "done", now - 90 * HOUR)):
        _ended(lead, at, status=status, agent="main")
        _ended(f"{lead}-agent", at + 1, agent="tester", parent_run_id=lead)
        _answered(f"{lead}-agent", "PASS.")

    _watch(owed_tried=0.0).tick()

    assert sent == []


def test_a_hand_back_too_old_for_an_agent_is_logged_and_said_to_it_once(sent, caplog):  # noqa: F811
    now = time.time()
    _ended("reviewer", now - 5 * HOUR, agent="code-reviewer")
    _ended(MAKER, now - 4 * HOUR, agent="backend-engineer", name="backend-engineer", parent_run_id="reviewer")
    _answered(MAKER, "DONE.")

    for _ in range(2):
        assert handback.hand_back(MAKER) == []

    said = [event.text for event in reg.read_messages("reviewer") if event.from_run == reg.UNDELIVERED_SENDER]
    assert sent == [] and len(said) == 1 and "backend-engineer" in said[0]
    assert [record.message for record in caplog.records if "not handed" in record.message] == [
        f"the reports of {MAKER[:8]} are not handed to run reviewer: the newest ended 4.0 h ago, an ended run is not woken for it"]


def test_a_hand_back_that_expired_in_the_persons_queue_is_queued_again(monkeypatch):
    """This computer was off, or its login shut, longer than a queued message waits: the report is queued anew, a bounded number of times."""
    provider = setup_queue(monkeypatch)
    monkeypatch.setenv("GALAIUS_AGENT_TURN_REVIEWS", '{"coordinators": ["tester"]}')   # a role this test's provider starts
    now = time.time()
    _ended(LEAD, now - 5 * HOUR, agent="tester", provider=provider.name, provider_session_id="v-lead")
    _ended(DIRECTOR, now - 4 * HOUR, agent="marketing-director", name="marketing-director", parent_run_id=LEAD)
    _answered(DIRECTOR, "DONE.")

    for tried in range(1, handback.HAND_BACK_TRIES + 3):
        handback.hand_back(DIRECTOR)
        queued = agent_queue.items(LEAD)
        assert len(queued) == min(tried, handback.HAND_BACK_TRIES)
        if queued[-1].state == "pending":
            agent_queue.mark(LEAD, queued[-1].id, "failed", error=agent_queue.EXPIRED_ERROR.format(hours=2))

    assert len([event for event in reg.read_messages(LEAD) if event.from_run == reg.UNDELIVERED_SENDER]) == 1


def test_the_sweep_starts_where_the_earlier_versions_hand_back_ended():
    assert time.time() - handback.owed_since() == pytest.approx(handback.OWED_HOURS * HOUR, abs=5)
    kept = handback.owed_since()
    assert handback.owed_since() == kept
    with reg.shared_state("handback-owed-handed") as (_raw, write, _keep):
        write(b"1000.0")
    assert handback.owed_since() == max(1000.0, relations.handback_since())
