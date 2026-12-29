"""A person whose conversation's agents stopped gets one card on it, whoever is at work, no second one for the same stop, and none left once it is over."""

import os
import time
import uuid
from typing import get_args

import pytest
from galaius_core.locale import Locale

from galaius.account.app_language import AppLanguage
from galaius.agents import agent_queue, registry as reg, spawn_line
from galaius.agents.catalog.community import CommunityAgent
from galaius.agents.limits.admission import Hold, MemoryReading
from galaius.agents.limits.quota import Pause
from galaius.agents.spawn_line import Spawn, SpawnLine
from galaius.agents.turns import held_card
from galaius.agents.turns.handback import EndWatch
from tests.support import register_run

MEMORY = Hold(cause=MemoryReading(at=0.0, used_percent=91.0, release_percent=80))
SPENT = Hold(cause=Pause(reason="usage_limit", at=0.0, until=None, said="limit"), provider="claude")
SIGNED_OUT = Hold(cause=Pause(reason="login_lost", at=0.0, until=None, said="sign in"), provider="claude")
LENT = CommunityAgent(entry=uuid.uuid4(), kind="agent", title="Reviewer", author="someone/agents", instructions="Review.", digest="0" * 64, nonce="n0nce")
LATE, SOON = 46, 44
HOUR = 3600.0


@pytest.fixture
def line() -> SpawnLine:
    return SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)


def _ended(name: str, parent: str | None = None, **rest) -> str:
    """An ended run: nobody of its conversation is at work."""
    run_id = str(uuid.uuid5(uuid.NAMESPACE_OID, name))
    register_run(run_id, pid=999999, parent_run_id=parent, **rest)
    reg.finish(run_id, exit_code=0, first=0)
    return run_id


def _waits(line: SpawnLine, run_id: str, minutes: float, *holds: Hold, sender: str = "operator", **place) -> None:
    """`run_id`'s next turn, `sender`'s message to read, held here since `minutes`."""
    if place.get("spawn") is None:
        with reg.record_lock(run_id):
            agent_queue.enqueue_locked(run_id, sender=sender, message_id=uuid.uuid4().hex)
    me = os.getpid()
    with line._places() as places:
        places.append(spawn_line.Place(run_id=run_id, asked_at=time.time() - minutes * 60, state="waiting", holder=me, holds=holds,
                                       holder_started=spawn_line.process_started(me), said=Hold.said(holds) if holds else "", **place))


def _cards(run_id: str) -> list[str]:
    return [question.question for question in reg.get_run(run_id).asking]


@pytest.mark.parametrize(("holds", "minutes", "why"), [
    ((SPENT,), LATE, "usage limit"),   # he can choose another subscription
    ((MEMORY,), LATE, None), ((), LATE, None),   # nothing he can do: his agents' list says it
    ((SPENT,), SOON, None), ((SIGNED_OUT,), LATE, None),   # not long yet; its sign-in has its own notice
])
def test_a_conversation_held_long_says_so_once_with_nobody_of_it_at_work(line, holds, minutes, why):
    """2026-12-27: sixteen waits in one project, up to three hours; its person asked whether nothing had been done all that time."""
    AppLanguage.default().keep("en")
    top = _ended("top")
    for name in ("one", "two"):
        _waits(line, _ended(name, top), minutes, *holds)
    assert line.tell_held() == ([top] if why else [])
    assert line.tell_held() == []   # the next look
    assert len(_cards(top)) == (1 if why else 0) and all(why in question for question in _cards(top))
    assert why is None or "2 agents" in _cards(top)[0]


@pytest.mark.parametrize("case", ["a note of Galaius's own", "a word beside the work", "lent to someone", "never told", "itself"])
def test_only_work_of_his_own_that_waits_is_told(line, monkeypatch, case):
    top = _ended("top", **({"community": LENT} if case == "lent to someone" else {}))
    held = top if case == "itself" else _ended("one", top)
    if case == "never told":
        monkeypatch.setenv("GALAIUS_OWNER_PAUSE_NOTICE_MINUTES", "0")
    _waits(line, held, LATE, SPENT, sender=reg.SPAWN_LOST_SENDER if case == "a note of Galaius's own" else "operator", yields=case == "a word beside the work")
    assert line.tell_held() == ([top] if case == "itself" else [])


def test_a_start_an_editors_thread_asked_is_told_on_that_threads_newest_run(line):
    session = str(uuid.uuid4())
    for name in ("before", "newest"):
        newest = _ended(name, session_id=session)
    _waits(line, str(uuid.uuid4()), LATE, SPENT, spawn=Spawn(task="review", cwd=".", agent="code-reviewer", session_id=session))
    assert line.tell_held() == [newest] and len(_cards(newest)) == 1


def _goes_on(line: SpawnLine, run_id: str) -> None:
    """`run_id` got its place and its turn read what waited."""
    with line._places() as places:
        places[:] = [place for place in places if place.run_id != run_id]
    with reg.record_lock(run_id):
        for item in agent_queue.items_seen(run_id):
            agent_queue._replace_item_locked(run_id, item.id, state="replied")


def test_the_card_leaves_once_every_agent_it_speaks_of_went_on_and_stays_till_then(line):
    """Read hours later, « nothing to do » about something over is noise."""
    AppLanguage.default().keep("en")
    top = _ended("top")
    one, two = _ended("one", top), _ended("two", top)
    _waits(line, one, LATE, SPENT)
    assert line.tell_held() == [top] and "An agent" in _cards(top)[0]
    card = reg.get_run(top).asking[0].id
    _waits(line, two, LATE, SPENT)
    assert line.tell_held() == [] and "2 agents" in _cards(top)[0]   # joined: the same card, which rings no more
    _goes_on(line, one)
    line.tell_held()
    assert [(held.id, "An agent" in held.question) for held in reg.get_run(top).asking] == [(card, True)]
    with line._places() as places:   # its dispatcher starts again: no place, its message still to read
        places.clear()
    line.tell_held()
    assert len(_cards(top)) == 1
    _goes_on(line, two)
    line.tell_held()
    settled = reg.get_run(top)
    assert settled.asking == () and [(item.question.id, item.answer) for item in settled.settled_questions] == [(card, None)]


def test_a_card_of_an_earlier_version_about_a_wait_he_can_do_nothing_about_leaves(line):
    top = _ended("top")
    one = _ended("one", top)
    _waits(line, one, LATE, MEMORY)
    assert held_card.tell(reg.get_run(top), {one: "place"}) and len(_cards(top)) == 1
    line.tell_held()
    assert _cards(top) == []


def test_a_conversation_held_again_is_told_again_only_after_half_a_day(line, monkeypatch):
    top = _ended("top")
    one = _ended("one", top)
    _waits(line, one, LATE, SPENT)
    assert line.tell_held() == [top]
    _goes_on(line, one)
    _waits(line, _ended("two", top), LATE, SPENT)
    assert line.tell_held() == [] and _cards(top) == [] and all(place.owner_told for place in line._places_seen())
    _waits(line, _ended("three", top), LATE, SPENT)
    monkeypatch.setattr(held_card, "AGAIN_SECONDS", 0.0)   # half a day later
    assert line.tell_held() == [top] and len(_cards(top)) == 1


@pytest.mark.parametrize(("reopens", "told"), [((2 * HOUR,), True), ((HOUR / 6,), False), ((2 * HOUR, HOUR / 6), False), ((None,), False)])
def test_a_usage_limit_known_to_last_is_told_at_once(line, reopens, told):
    """Nothing there starts again before the limit ends; one of his logins back sooner starts it."""
    top = _ended("top")
    _waits(line, _ended("one", top), 0, *(Hold(cause=Pause(reason="usage_limit", at=0.0, until=in_ and time.time() + in_, said="limit"), provider="claude") for in_ in reopens))
    assert line.tell_held() == ([top] if told else [])


def _refused(run_id: str) -> None:
    """No model could start `run_id`'s turn."""
    with reg.record_lock(run_id):
        reg.fail_turn_locked(run_id, "resume refused: no model the claude CLIs can run clears it")
        held_card.note_refused(run_id)


@pytest.mark.parametrize("then", ["works", "ended otherwise", "taken over", "refused again"])
def test_a_turn_no_model_could_start_is_told_at_once_until_the_run_works_again(line, then):
    """2026-12-23 to 28: twelve such refusals, none told; each of those runs stood still until someone looked."""
    AppLanguage.default().keep("en")
    top = _ended("top")
    one = _ended("one", top)
    _refused(one)
    assert held_card.tell_refused() == [top] and held_card.tell_refused() == []
    assert "no model it can use" in _cards(top)[0] and "press" in reg.get_run(top).asking[0].explanation
    line.tell_held()
    assert len(_cards(top)) == 1
    if then == "refused again":
        _refused(one)
    elif then == "works":
        reg.begin_turn(one, pid=os.getpid())
    elif then == "ended otherwise":
        reg.finish(one, exit_code=0, first=0)
    else:
        with reg.record_lock(one):
            reg._merge_record_locked(one, {"successor": str(uuid.uuid4())})
    assert held_card.tell_refused() == []
    line.tell_held()
    assert len(_cards(top)) == (1 if then == "refused again" else 0)
    if then == "ended otherwise":   # it went on, then no model could start it once more: told again, whenever that is
        _refused(one)
        assert held_card.tell_refused() == [top] and len(_cards(top)) == 1


def test_a_refused_turn_has_its_own_card_beside_the_one_of_a_wait(line):
    top = _ended("top")
    _waits(line, _ended("one", top), LATE, SPENT)
    _refused(_ended("two", top))
    assert line.tell_held() == [top] and held_card.tell_refused() == [top] and len(_cards(top)) == 2


@pytest.mark.parametrize("node", ["sat12-bq159-5778dcd2-edd6-4ae8-a64e-d6ba7430411d-92E54EEC26B8.local", "alan-pc", "DESKTOP-4F2K9QX"])
@pytest.mark.parametrize("language", [Locale.FR, Locale.EN])
def test_a_computers_name_never_makes_two_cards_one(node, language):
    """A long name was most of the words of both: the refusal's card erased the wait's."""
    refused = held_card.card("no_model", 1, language, pc=node)
    assert not any(refused.same_thing(held_card.card(cause, 1, language, pc=node)) for cause in get_args(held_card.Cause) if cause != "no_model")


def test_a_card_its_record_did_not_take_is_tried_again(line, monkeypatch):
    top = _ended("top")
    _waits(line, _ended("one", top), LATE, SPENT)
    with monkeypatch.context() as broken:
        broken.setattr(reg, "_merge_record_locked", lambda *_args, **_rest: None)
        assert line.tell_held() == []
    assert line.tell_held() == [top] and len(_cards(top)) == 1


def test_the_watch_on_this_computers_runs_posts_it(line, monkeypatch):
    top = _ended("top")
    _waits(line, _ended("one", top), LATE, SPENT)
    monkeypatch.setattr(SpawnLine, "here", classmethod(lambda cls: line))
    monkeypatch.setattr(SpawnLine, "revive", lambda self: None)
    monkeypatch.setattr(SpawnLine, "let_through", lambda self: None)
    _refused(_ended("two", top))
    EndWatch().tick()
    assert len(_cards(top)) == 2   # the wait's, the refusal's


@pytest.mark.parametrize("language", list(Locale))
@pytest.mark.parametrize("cause", list(get_args(held_card.Cause)))
@pytest.mark.parametrize("held", [1, 3])
def test_its_words_pass_what_every_card_is_held_to(language, cause, held):
    assert held_card.card(cause, held, language, pc="my-pc").unclear() == ()
