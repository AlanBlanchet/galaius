"""What a run concluded from its agents' reports reaches the run that asked it, though another of its agents still works.
2026-12-31: a build lead read its reviewer's PASS at 01:27; at every end of its turns one of its agents worked on something else, so
its report was held for 28 hours, and the one its coordinator read meanwhile closed the ask for good."""

import json
import time
import uuid

import pytest

from galaius.agents import agent_queue
from galaius.agents import registry as reg
from galaius.agents.catalog import relations
from galaius.agents.turns import handback
from tests.agents.turns.test_handback import _answered, _carried_since_ever, _ended, _no_signal, _working, sent  # noqa: F401 — fixtures
from tests.agents.turns.owed.test_owed_reports import _asks, _dated, _watch
from tests.agents.turns.test_unstarted_agents import elsewhere, in_line

MINUTE, HOUR = 60.0, 3600.0
LEAD, DIRECTOR, REVIEWER, MAKER, PEER = (f"{number}{str(uuid.UUID(int=number))[1:]}" for number in range(1, 6))


def _reports(agent: str, to: str, at: float) -> None:
    reg.record_message_event(from_run=agent, to_run=to, text="Its report.", reports=(agent,))
    _dated(agent, to, at)


def _says(run_id: str, text: str, at: float) -> None:
    """One more turn of `run_id`, ended `at` on `text`."""
    with reg.raw_events_path(run_id).open("a") as raw:
        raw.write("".join(json.dumps(line) + "\n" for line in (
            {"type": "system", "subtype": "init", "session_id": "s"},
            {"type": "result", "subtype": "success", "is_error": False, "session_id": "s", "stop_reason": "end_turn", "result": text})))
    reg._merge_record_locked(run_id, {"status": "done", "finished_at": at})


def _team(now: float, *, asker: str = "main", director: str = "production-manager", maker: bool = True) -> None:
    """The lead asked the director 5 hours ago; its reviewer reported, its maker still works."""
    _ended(LEAD, now - 4 * HOUR, agent=asker)
    _ended(DIRECTOR, now - 4 * HOUR, agent=director, parent_run_id=LEAD)
    reg._merge_record_locked(DIRECTOR, {"started_at": now - 5 * HOUR})
    _answered(DIRECTOR, "RUNNING: the reviewer and the maker are at work.")
    _ended(REVIEWER, now - 3 * HOUR, agent="product-critic", parent_run_id=DIRECTOR)
    if maker:
        _working(MAKER, agent="backend-engineer", parent_run_id=DIRECTOR)
    for agent in (REVIEWER, MAKER)[:1 + maker]:
        reg._merge_record_locked(agent, {"started_at": now - 4.5 * HOUR})


def _to_lead(sent: list[dict]) -> list[str]:  # noqa: F811
    return [call["message"] for call in sent if call["run_id"] == LEAD]


@pytest.mark.parametrize("asker, director", [
    pytest.param("main", "production-manager", id="a-director-asked-by-the-conversation"),
    pytest.param("production-manager", "marketing-director", id="a-director-asked-by-another-director"),
    pytest.param("production-manager", "backend-engineer", id="a-maker-asked-by-a-director"),
])
def test_a_conclusion_goes_though_another_agent_still_works(sent, asker, director):  # noqa: F811
    now = time.time()
    _team(now, asker=asker, director=director)
    _reports(REVIEWER, DIRECTOR, now - 3 * HOUR)
    _says(DIRECTOR, "It can open: the reviewer says PASS.", now - 2.9 * HOUR)

    _watch(live=frozenset({DIRECTOR, MAKER})).tick()

    assert len(_to_lead(sent)) == 1 and "the reviewer says PASS" in _to_lead(sent)[0]
    assert sent[0]["message_id"].startswith(relations.GOING_ON)   # its reader knows more is to come
    assert DIRECTOR in {run.run_id for run in handback.reporting(LEAD).runs}


def test_it_waits_for_the_other_agent_a_bounded_time_across_a_restart(sent, monkeypatch):  # noqa: F811
    now = time.time()
    _team(now)
    _reports(REVIEWER, DIRECTOR, now - 2 * MINUTE)
    _says(DIRECTOR, "It can open: the reviewer says PASS.", now - MINUTE)
    watch = _watch(live=frozenset({DIRECTOR, MAKER}))

    watch.tick()

    assert sent == [] and watch.grouping[DIRECTOR] == pytest.approx(now + 28 * MINUTE, abs=5)
    monkeypatch.setenv("GALAIUS_AGENT_REPORT_HOLD_MINUTES", "1")
    restarted = _watch()
    restarted.grouping = dict.fromkeys(restarted.grouping, now)
    restarted.tick()
    assert len(_to_lead(sent)) == 1


def test_the_sweep_hands_one_every_look_missed(sent):  # noqa: F811
    now = time.time()
    _team(now)
    _reports(REVIEWER, DIRECTOR, now - 3 * HOUR)
    _says(DIRECTOR, "It can open: the reviewer says PASS.", now - 2.9 * HOUR)

    _watch(owed_tried=0.0, looked=now).tick()

    assert len(_to_lead(sent)) == 1


@pytest.mark.parametrize("opened_by", ["a-child", "a-peer"])
@pytest.mark.parametrize("read", ["handed", "read-inline"])
def test_what_comes_after_the_first_report_is_handed_too(sent, read, opened_by):  # noqa: F811
    """First report given while the maker works, then a turn a child or a peer opened, then the run's later result: handed,
    without the words its asker read already."""
    now = time.time()
    _team(now)
    _reports(REVIEWER, DIRECTOR, now - 3 * HOUR)
    _says(DIRECTOR, "It can open: the reviewer says PASS.", now - 2.9 * HOUR)
    if read == "handed":
        handback.hand_back(DIRECTOR)
    else:
        handback.collected(LEAD, [handback.Report.of(reg.get_run(DIRECTOR), LEAD)])
    _dated(DIRECTOR, LEAD, now - 2.8 * HOUR)
    sent.clear()
    assert relations.owed(reg.get_run(DIRECTOR)) == ()
    reg._merge_record_locked(LEAD, {"finished_at": now - 2.7 * HOUR})

    if opened_by == "a-peer":
        _ended(PEER, now - 2.6 * HOUR, agent="marketing-director")
        _asks(PEER, DIRECTOR, now - 2.6 * HOUR, "The page is ready.")
        _says(DIRECTOR, "Noted.", now - 2.5 * HOUR)
        assert handback.hand_back(DIRECTOR) == []
    reg._merge_record_locked(MAKER, {"status": "done", "finished_at": now - 2 * HOUR, "pid": None})
    _reports(MAKER, DIRECTOR, now - 2 * HOUR)
    _says(DIRECTOR, "It is open to players.", now - 1.9 * HOUR)
    handback.hand_back(DIRECTOR)

    assert len(_to_lead(sent)) == 1 and "It is open to players." in _to_lead(sent)[0]
    assert not sent[0]["message_id"].startswith(relations.GOING_ON)
    assert handback.hand_back(DIRECTOR) == [] and len(_to_lead(sent)) == 1   # its last word: nothing is owed any more


def test_no_report_goes_for_an_older_conclusion_nor_for_words_that_only_say_the_work_was_given(sent):  # noqa: F811
    """The reviewer's report was concluded for the ask before; for the new one the director only gave the work out."""
    now = time.time()
    _team(now)
    _reports(REVIEWER, DIRECTOR, now - 3 * HOUR)
    _reports(DIRECTOR, LEAD, now - 2.9 * HOUR)
    _asks(LEAD, DIRECTOR, now - 2 * HOUR, "And the sound?")
    _asks(DIRECTOR, MAKER, now - 1.95 * HOUR, "The sound.")
    _says(DIRECTOR, "RUNNING: the maker is on the sound.", now - 1.9 * HOUR)

    assert handback.hand_back(DIRECTOR) == [] and sent == []


def test_another_runs_ask_never_cuts_the_answer_the_first_still_waits_on():
    """Two directors ask the same run; its agent reports once it answered the second: the first reads what came of it."""
    now = time.time()
    _team(now)
    _ended(PEER, now - 4 * HOUR, agent="marketing-director")
    with reg.record_lock(DIRECTOR):
        reg.note_asker_locked(DIRECTOR, PEER)
    turns = []
    for asker, at, words in ((LEAD, 3.5, "RUNNING: the reviewer is at work."), (PEER, 3.2, "Your page can go."), (REVIEWER, 3.0, "It can open: the reviewer says PASS.")):
        if asker == REVIEWER:
            _reports(REVIEWER, DIRECTOR, now - at * HOUR)
        else:
            _asks(asker, DIRECTOR, now - at * HOUR)
        turns.append((asker, reg.read_messages(DIRECTOR)[-1].event_id, 2 * len(turns) + 2, words, now - at * HOUR + 60))
    for asker, message, line, words, at in turns:
        _says(DIRECTOR, words, at)
        reg.read_events(DIRECTOR)
        item = agent_queue.enqueue(DIRECTOR, message_id=message, sender=asker)
        with reg.record_lock(DIRECTOR):
            agent_queue._replace_item_locked(DIRECTOR, item.id, state="replied", started_at=at - 30, finished_at=at, raw_index=line)

    assert "the reviewer says PASS" in handback.Report.answering(reg.get_run(DIRECTOR), LEAD).text


@pytest.mark.parametrize("maker", [in_line, elsewhere])
def test_an_agent_not_started_yet_neither_holds_a_conclusion_for_ever_nor_closes_the_ask(sent, maker):  # noqa: F811
    """The other agent has no record yet (this computer's line, or another PC): the report goes as not the last word, and what follows is handed."""
    now = time.time()
    _team(now, maker=False)
    _reports(REVIEWER, DIRECTOR, now - 3 * HOUR)
    _says(DIRECTOR, "It can open: the reviewer says PASS.", now - 2.9 * HOUR)
    maker(DIRECTOR)

    handback.hand_back(DIRECTOR)

    assert len(_to_lead(sent)) == 1 and sent[0]["message_id"].startswith(relations.GOING_ON)
