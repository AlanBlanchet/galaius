"""Whom a run works for, told with each call of a server's tool: from what this computer wrote before its agent read a word of it."""

import json
import time
from uuid import uuid4

import pytest

from galaius.agents import agent_queue, registry as reg
from galaius.agents.gateway import call_asks
from galaius.agents.gateway.call_asks import asks_of
from galaius.agents.gateway.tool_gateway import SHAPE, AgentToolList, ToolGateway
from galaius.agents.transport.events import AgentEvent
from tests.agents.gateway.test_tool_gateway import LISTING, FakeServer


class Runs:
    def __init__(self) -> None:
        self.clock = 1000.0
        reg.agents_dir().mkdir(parents=True, exist_ok=True)

    def tick(self) -> float:
        self.clock += 1
        return self.clock

    def run(self, *, provider: str = "claude", **fields) -> str:
        run_id = str(uuid4())
        reg.save_run(reg.AgentRun(run_id=run_id, kind="process", provider=provider, name=run_id, status="running", started_at=self.tick(), **fields))
        return run_id

    def send(self, to: str, sender: str, read: bool = True, **said) -> str:
        """`sender`'s message to `to`; `read`: its turn has it, as the dispatcher and the inbox hook write it first."""
        message = str(uuid4())
        with reg.messages_path(to).open("a") as stream:
            stream.write(AgentEvent(kind="message", event_id=message, from_run=sender, to_run=to, text="read it", at=self.tick(), **said).model_dump_json() + "\n")
        items = [*agent_queue.items_seen(to), agent_queue.QueueItem(id=str(uuid4()), message_id=message, sender=sender, enqueued_at=self.clock,
                                                                   state="running" if read else "pending", started_at=self.tick() if read else None)]
        self._keep(to, items)
        return message

    def _keep(self, run_id: str, items) -> None:
        (reg.agents_dir() / f"{run_id}{reg.QUEUE_SUFFIX}").write_text(json.dumps({"version": 1, "items": [item.model_dump(mode="json") for item in items]}))

    def end(self, run_id: str) -> None:
        self._keep(run_id, [item if item.finished_at or not item.started_at else item.model_copy(update={"finished_at": self.tick(), "state": "replied"}) for item in agent_queue.items_seen(run_id)])
        with reg.events_path(run_id).open("a") as stream:
            stream.write(json.dumps({"kind": "done", "at": self.tick()}) + "\n")


@pytest.fixture
def runs() -> Runs:
    return Runs()


def named(run_id: str) -> set[str]:
    return {ask["run_id"] for ask in asks_of(run_id)}


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_a_message_it_has_read_is_told_at_once_and_one_that_waits_is_not(runs, provider):
    asker, holder = runs.run(), runs.run(provider=provider)
    runs.send(holder, reg.PERSON_SENDER)
    runs.send(holder, asker, read=False)
    assert named(holder) == set()
    runs.send(holder, asker)
    assert named(holder) == {asker}


def test_it_asks_for_its_turn_and_for_those_that_carry_it_on_until_somebody_else_asks(runs):
    asker, holder = runs.run(), runs.run()
    helper = runs.run(parent_run_id=holder)
    runs.send(holder, asker)
    runs.end(holder)
    runs.send(holder, helper, reports=(helper,))
    assert named(holder) == {asker}, "its own agent's report carries the ask on"
    runs.end(holder)
    runs.send(holder, reg.PERSON_SENDER)
    assert named(holder) == set(), "his own work"
    assert named(helper) == {holder}, "started before anybody asked"
    late = runs.run(parent_run_id=holder)
    assert named(late) == {holder}


def test_those_above_are_told_as_they_worked_when_they_asked(runs):
    first, between = runs.run(), runs.run()
    runs.send(between, first)
    started, asked = runs.run(parent_run_id=between), runs.run()
    runs.send(asked, between)
    runs.end(between)
    runs.send(between, reg.PERSON_SENDER)
    assert named(started) == named(asked) == {between, first}, "the ask that made it start or write stands, whatever it does since"
    again = runs.run(parent_run_id=between)
    assert named(again) == {between}


def test_a_run_launched_for_another_works_for_it_in_its_first_turn(runs):
    head, asker, writes = runs.run(), runs.run(), runs.run()
    holder = runs.run(parent_run_id=head, asked_by=(asker,))
    runs.send(holder, reg.PERSON_SENDER)
    assert named(holder) == {head, asker}, "a message read in it leaves its task what it was"
    reg.save_run(reg.get_run(holder).model_copy(update={"asked_by": (asker, writes)}))
    runs.send(holder, writes, read=False)
    assert named(holder) == {head, asker}, "it writes, and is not read yet"
    runs.end(holder)
    runs.send(holder, reg.PERSON_SENDER)
    assert named(holder) == {head}


def test_what_cannot_be_told_is_not_said(runs, monkeypatch):
    asker, elsewhere, holder = runs.run(), str(uuid4()), runs.run()
    assert asks_of(None) is None and asks_of(str(uuid4())) is None and asks_of(holder) == []
    runs.send(holder, elsewhere)
    runs.send(holder, "session:x")
    assert named(holder) == {elsewhere}, "a run of another computer is named, a session of an editor is a person's"
    assert [ask["known"] for ask in asks_of(holder)] == [False]
    runs.send(holder, asker)
    monkeypatch.setattr(call_asks, "MAX_ASKS", 1)
    assert asks_of(holder) is None


@pytest.mark.parametrize("reads", [True, False])
def test_a_call_says_it_to_a_server_that_reads_it_and_to_no_other(runs, tmp_path, monkeypatch, reads):
    asker, holder = runs.run(), runs.run()
    runs.send(holder, asker)
    fake = FakeServer(200, {"content": []})
    gateway = fake.gateway(tmp_path)
    monkeypatch.setattr(ToolGateway, "cached", lambda self: LISTING.model_copy(update={"asks": reads}))
    gateway.call("ext__Context7__query-docs", {}, role="researcher", run_id=holder)
    assert [ask["run_id"] for ask in fake.calls[-1].get("asked_by", ())] == ([asker] if reads else [])
    assert ("asked_by" in fake.calls[-1]) is reads and AgentToolList().asks is False and "asks" in SHAPE


def test_a_long_first_turn_costs_no_whole_read_of_its_stream_twice(runs):
    head, holder = runs.run(), None
    holder = runs.run(parent_run_id=head, asked_by=(runs.run(),))
    runs.send(holder, reg.PERSON_SENDER)
    line = json.dumps({"kind": "tool_result", "text": 'said "kind": "done" ' + "x" * 2000}) + "\n"
    reg.events_path(holder).write_text(line * 20_000)
    before = time.process_time()
    assert len(named(holder)) == 2 and time.process_time() - before < 1.0
