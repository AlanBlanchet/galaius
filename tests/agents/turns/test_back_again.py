"""Who a report or a message reaches once another run took over from the one it is for: the run the work is with now
(`relations.live`), the first one again when the person went back to it (`registry.AgentRun.taken_by`).

2026-12-24: a conversation cut by a usage limit had been handed on, run after run; the person wrote to the first one again and it
worked for three days, while its agents' reports and every message to it still went down that old line, to a run done for days,
then to the last of the line, carrying what each agent had answered first."""

import json
import os
import time
import uuid

import pytest

from galaius.agents import agent_queue, messaging
from galaius.agents import registry as reg
from galaius.agents.catalog import relations
from galaius.agents.run_describe import describe
from galaius.agents.turns import handback
from tests.support import register_run
from tests.support.agents import QueueProvider, setup_queue

FIRST, CHILD, OTHER = (str(uuid.UUID(int=n << 96)) for n in (1, 2, 3))
LINE = tuple(str(uuid.UUID(int=n << 96)) for n in range(100, 140))   # longer than any bound a chain was read to


def _done(run_id: str, at: float, **rest) -> None:
    register_run(run_id, **{"agent": "tester", "provider": QueueProvider.name, "provider_session_id": run_id, "session_id": "web-pc", **rest})
    reg.finish(run_id, exit_code=0, first=0)
    reg._merge_record_locked(run_id, {"status": "done", "finished_at": at})


def _turn(run_id: str, said: str) -> int:
    """One more turn in `run_id`'s stream, ending on `said`; the raw line it starts at."""
    line = reg.raw_line_count(run_id)
    with reg.raw_events_path(run_id).open("a", encoding="utf-8") as stream:
        stream.write("".join(json.dumps(entry) + "\n" for entry in (
            {"type": "system", "subtype": "init", "session_id": "s"},
            {"type": "result", "subtype": "success", "is_error": False, "session_id": "s", "stop_reason": "end_turn", "result": said})))
    reg.read_events(run_id)
    return line


def _asked(run_id: str, by: str, line: int, text: str = "again") -> None:
    message = reg.record_message_event(from_run=by, to_run=run_id, text=text)
    item = agent_queue.enqueue(run_id, message_id=message, sender=by)
    with reg.record_lock(run_id):
        agent_queue._replace_item_locked(run_id, item.id, state="replied", started_at=time.time(), finished_at=time.time(), raw_index=line)


def _handed_down(line: tuple[str, ...]) -> None:
    for before, after in zip((FIRST, *line), line):
        _done(after, time.time() - 500)
        assert relations.succeed(before, after)


def _back(run_id: str) -> None:
    """The person writes to `run_id` again: a turn of its own begins and ends."""
    reg.begin_turn(run_id, pid=os.getpid())
    reg._merge_record_locked(run_id, {"status": "done", "finished_at": time.time() - 200})


@pytest.fixture(autouse=True)
def _runs(monkeypatch):
    monkeypatch.setattr(relations, "handback_since", lambda **_: 0.0)
    setup_queue(monkeypatch)
    _done(FIRST, time.time() - 600)


@pytest.fixture
def carried(monkeypatch) -> list[tuple[str, str]]:
    """Each hand-back queued, as (the run it reaches, its text)."""
    queued: list[tuple[str, str]] = []
    deliver = messaging.deliver_message

    def seen(run_id, message, **how):
        delivery = deliver(run_id, message, **how)
        assert delivery.state == "queued", delivery.text
        queued.append((delivery.run_id, message))
        return delivery

    monkeypatch.setattr(messaging, "deliver_message", seen)
    return queued


@pytest.mark.parametrize("back, length", [
    pytest.param(True, 1, id="the-person-went-back-to-it"),
    pytest.param(True, 40, id="the-person-went-back-to-it-after-a-long-line"),
    pytest.param(False, 1, id="taken-over-for-good"),
    pytest.param(False, 40, id="taken-over-for-good-down-a-long-line"),
])
def test_a_report_and_a_message_reach_the_run_the_work_is_with_now(carried, back, length):
    _handed_down(LINE[:length])
    if back:
        _back(FIRST)
    reached = FIRST if back else LINE[length - 1]
    _done(CHILD, time.time() - 100, agent="tester", parent_run_id=FIRST)
    _done(OTHER, time.time() - 100)
    _turn(CHILD, "PASS")

    handback.hand_back(CHILD)

    assert [run_id for run_id, _text in carried] == [reached] and "PASS" in carried[0][1]
    assert relations.owed(reg.get_run(CHILD)) == (), "carried once, whichever run of the line reads it"
    sent = messaging.queue_message(FIRST, "one more fact", sender=OTHER)
    assert (sent.state, sent.run_id) == ("queued", reached)


def test_a_run_gone_back_to_is_a_run_like_any_other_and_can_be_taken_over_again():
    _handed_down(LINE[:2])
    first = reg.get_run(FIRST)
    assert first.taken_by == LINE[0] and describe(FIRST).ended.successor == LINE[0][:8]
    _back(FIRST)

    first = reg.get_run(FIRST)
    assert (first.taken_by, first.successor, relations.live(FIRST)) == (None, LINE[0], FIRST)
    assert describe(FIRST).ended.successor == ""
    assert reg.with_successors(frozenset({FIRST})) == {FIRST, *LINE[:2]}, "one conversation still"
    # What it was owed and a run of the line read stays read.
    _done(CHILD, time.time() - 700, agent="tester", parent_run_id=FIRST)
    reg.record_message_event(from_run=CHILD, to_run=LINE[1], text="PASS", reports=(CHILD,))
    assert relations.owed(reg.get_run(CHILD)) == ()

    _done(LINE[2], time.time())
    assert relations.succeed(FIRST, LINE[2]) and relations.live(FIRST) == LINE[2]
    assert reg.with_successors(frozenset({FIRST})) == {FIRST, *LINE[:3]}
    relations.release(FIRST, LINE[2])   # that one never started
    assert (reg.get_run(FIRST).successor, relations.live(FIRST)) == (LINE[0], FIRST)


@pytest.mark.parametrize("asker", ["the-one-taken-over", "the-one-that-took-over"])
def test_a_report_carries_the_answer_to_the_latest_ask_whichever_run_of_the_line_asked(carried, asker):
    """The run that took over was handed what the child had answered first: the ask, kept under the id of the run it took over
    from, read as the child's very first."""
    by = FIRST if asker == "the-one-taken-over" else LINE[0]
    _done(CHILD, time.time() - 100, parent_run_id=FIRST)
    _turn(CHILD, "REJECTED: round one.")
    _asked(CHILD, by, _turn(CHILD, "REJECTED: round two."))
    if by != FIRST:
        with reg.record_lock(CHILD):
            reg.note_asker_locked(CHILD, by)
    _asked(CHILD, by, _turn(CHILD, "ACCEPTED: round three."))
    _handed_down(LINE[:1])

    handback.hand_back(CHILD)

    [(reached, text)] = carried
    assert reached == LINE[0] and "ACCEPTED: round three." in text and "round one" not in text
