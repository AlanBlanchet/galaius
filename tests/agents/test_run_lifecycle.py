"""The agent-run machinery never loses or strands work when one of its own code paths breaks or the PC reboots: the repair
channel never depends on the broken path. One row per way it happened (2026-11-21 / 11-22):

1. a resume / send / hand-back raising a code error (`'Model' object has no attribute 'context_length'`) kept four critic
   reports from their makers for a day, ~200 tracebacks an hour per run;
2. a reboot lost six queued spawns, no run record left;
3. a poll starting a subprocess at every tick (`claude auth status` for every login every few seconds);
4. a run's work lost between its end and its asker (2026-12-01..07): a hand-back that expired refused every later report of the same
   ended turn, 136 refusals logged (04e207c3 ×29, a visual verdict never carried); a tester cut with its process (03173abd) was never
   resumed and its maker heard its verdict 36 h later, by hand; a DNS loss ended 46 runs on the network backoff while the name never
   resolved."""

import ast
import json
import os
import socket
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

from galaius.agents import agent_queue, messaging, registry as reg, run as run_module, spawn_line
from galaius.agents.catalog import relations
from galaius.agents.limits import fallback
from galaius.agents.spawn_line import REVIVALS_MAX, Spawn, SpawnLine
from galaius.agents.turns import handback
from galaius.config.settings import Config
from tests.agents.limits.test_resume_swap import _stopped_run
from tests.support import register_run

BUG = "'Model' object has no attribute 'context_length'"


def _a_resume_raising(monkeypatch: pytest.MonkeyPatch) -> None:
    """What the 2026-11-22 bug did: the window of the run's model is read from a field its registry row has not."""
    def broken(model, candidates):
        raise AttributeError(BUG)

    monkeypatch.setattr(run_module, "_context_of", broken)
    monkeypatch.setattr(messaging, "policy_for_continuation", lambda run, provider, environment=None: broken(None, None))


def _fresh_runs(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """The runs the fallback starts: `run_agent` is replaced by a runner that records the run (no CLI is started)."""
    started: list[dict] = []

    async def runner(provider, task, *, run_id, **rest):
        started.append({"run_id": run_id, "task": task, **rest})
        reg.register(run_id=run_id, pid=999998, provider="claude", name=rest.get("name") or "worker", task=task, agent=rest.get("agent"),
                     parent_run_id=rest.get("parent_run_id"))
        return SimpleNamespace(run_id=run_id)

    monkeypatch.setattr(run_module, "run_agent", runner)
    return started


def _reported(run_id: str, text: str) -> None:
    reg.raw_events_path(run_id).write_text("".join(json.dumps(line) + "\n" for line in (
        {"type": "system", "subtype": "init", "session_id": "vendor"},
        {"type": "result", "subtype": "success", "is_error": False, "session_id": "vendor", "stop_reason": "end_turn", "result": text})))


def test_a_send_to_an_ended_run_whose_resume_raises_a_code_error_reaches_a_fresh_run_carrying_its_last_report(monkeypatch, tmp_path):
    _stopped_run(monkeypatch, tmp_path)
    _reported("r1", "VERDICT: PASS on the perf review.")
    _a_resume_raising(monkeypatch)
    started = _fresh_runs(monkeypatch)

    delivery = messaging.deliver_message("r1", "does the fix pass?", sender="operator")

    assert delivery.state == "queued" and delivery.relaunched_as == started[0]["run_id"], delivery
    task = started[0]["task"]
    assert "does the fix pass?" in task and "VERDICT: PASS on the perf review." in task and BUG in task
    fresh = reg.get_run(started[0]["run_id"])
    assert fresh.relaunched_from.run_id == "r1" and fresh.relaunched_from.cause == "fault" and "AttributeError" in fresh.relaunched_from.said
    assert reg.get_run("r1").replaced_by.run_id == fresh.run_id
    assert relations.live("r1") == fresh.run_id, "what is sent to the ended run later reaches its successor"
    assert "could not be resumed" in fresh.relaunched_from.line("tester")


def test_a_send_replayed_after_its_fallback_never_starts_a_second_fresh_run(monkeypatch, tmp_path):
    _stopped_run(monkeypatch, tmp_path)
    _a_resume_raising(monkeypatch)
    started = _fresh_runs(monkeypatch)
    first = messaging.deliver_message("r1", "does the fix pass?", sender="operator", message_id="m-1")
    again = messaging.deliver_message("r1", "does the fix pass?", sender="operator", message_id="m-1")   # a client's retry
    assert len(started) == 1 and again.repeated and again.run_id == first.run_id


def test_a_second_message_for_a_replaced_run_goes_to_its_fresh_successor_not_to_a_third_run(monkeypatch, tmp_path):
    _stopped_run(monkeypatch, tmp_path)
    _a_resume_raising(monkeypatch)
    started = _fresh_runs(monkeypatch)
    messaging.deliver_message("r1", "first question", sender="operator")
    fresh = started[0]["run_id"]
    sent: list[tuple[str, str]] = []
    real = messaging._queue_message
    monkeypatch.setattr(messaging, "_queue_message", lambda run_id, message, **rest: (
        sent.append((run_id, message)), real(run_id, message, **rest) if run_id == fresh else (_ for _ in ()).throw(AttributeError(BUG)))[1])
    messaging.deliver_message("r1", "second question", sender="operator")
    assert len(started) == 1 and sent[-1] == (fresh, "second question")


def test_an_error_that_is_no_code_fault_still_reaches_its_sender_and_starts_no_run(monkeypatch, tmp_path):
    _stopped_run(monkeypatch, tmp_path)
    started = _fresh_runs(monkeypatch)
    monkeypatch.setattr(messaging, "policy_for_continuation", lambda *args, **kwargs: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        messaging.deliver_message("r1", "go on", sender="operator")
    assert started == []


def test_a_resume_the_dispatcher_cannot_start_for_a_code_reason_goes_to_a_fresh_run_at_once_never_tried_again(monkeypatch, tmp_path):
    _stopped_run(monkeypatch, tmp_path)
    _reported("r1", "Shipped.")
    started = _fresh_runs(monkeypatch)
    monkeypatch.setattr(agent_queue.QueuedTurn, "launch", lambda self, run, prompt, *, raw_index: (_ for _ in ()).throw(AttributeError(BUG)))
    messaging.deliver_message("r1", "go on", sender="operator")

    agent_queue.dispatch("r1")

    [item] = agent_queue.items("r1")
    assert item.state == "handed" and item.attempts == 0, "no pause, no second try of a bug"
    assert len(started) == 1 and "go on" in started[0]["task"] and "Shipped." in started[0]["task"]
    assert reg.get_run("r1").status != "failed", "the run is not failed by what its own code broke"


def test_no_fresh_run_possible_the_failure_still_reads_on_the_run_and_its_sender(monkeypatch, tmp_path):
    _stopped_run(monkeypatch, tmp_path)
    monkeypatch.setattr(fallback, "_successor", lambda run, task, relaunches: None)
    monkeypatch.setattr(agent_queue.QueuedTurn, "launch", lambda self, run, prompt, *, raw_index: (_ for _ in ()).throw(AttributeError(BUG)))
    messaging.deliver_message("r1", "go on", sender="operator")
    agent_queue.dispatch("r1")
    [item] = agent_queue.items("r1")
    assert item.state == "failed" and BUG in item.error


def test_a_hand_back_that_raises_every_time_is_tried_with_growing_pauses_and_reported_once(monkeypatch, caplog):
    calls: list[str] = []

    def broken(run_id, **_):
        calls.append(run_id)
        raise ValueError("unreadable")

    monkeypatch.setattr(handback, "hand_back", broken)
    monkeypatch.setattr(SpawnLine, "revive", lambda self: [])
    monkeypatch.setattr(SpawnLine, "report_lost", lambda self: [])
    watch = handback.EndWatch()
    watch.held = frozenset({"eng"})   # a run that ended since the last look
    with caplog.at_level("ERROR"):
        for _ in range(6):   # six looks within the first pause
            watch.tick()
        assert calls == ["eng"], "one try, then its pause"
        pauses = []
        for _ in range(handback.HAND_BACK_TRIES + 2):
            if "eng" in watch.failed:
                pauses.append(watch.failed["eng"].tries)
                watch.failed["eng"].next_at = 0.0   # its pause is over
            watch.tick()
    assert pauses[:3] == [1, 2, 3] and "eng" not in watch.failed, "given up after its tries"
    assert len(calls) == handback.HAND_BACK_TRIES
    assert sum("failed; tried again" in record.getMessage() for record in caplog.records) == 1, "its traceback once"
    assert sum("given up" in record.getMessage() for record in caplog.records) == 1
    delays = [handback.HandBackFailure.after(handback.HandBackFailure(tries=n, next_at=0.0), 0.0).next_at for n in range(1, 12)]
    assert delays == sorted(delays) and delays[-1] == handback.HAND_BACK_LAST_PAUSE


# --- 4. a run's work lost between its end and its asker ------------------------------------------------------------------------------

class _Queue:
    """`deliver_message` as the hand-back meets it: its queue item and transcript entry under one message id (`queue_message`),
    told again as `repeated` (`Delivery.repeat`), an expired one as an error; no dispatcher starts."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.sent: list[tuple[str, str]] = []
        monkeypatch.setattr(handback.messaging, "deliver_message", self.deliver)
        monkeypatch.setattr(relations, "handback_since", lambda **_: 0.0)

    def deliver(self, run_id, message, *, sender, message_id, only_if_idle, turn, across_conversations, keep_unstarted):
        if (item := next((item for item in agent_queue.items(run_id) if item.message_id == message_id), None)) is not None:
            return messaging.Delivery(state="error" if item.state == "failed" else "queued", text="again", run_id=run_id, repeated=True)
        assert agent_queue.enqueue(run_id, message_id=message_id, sender=sender, turn=turn)
        reg.record_message_event(from_run=sender, to_run=run_id, text=message, event_id=message_id, **turn.event_fields())
        self.sent.append((run_id, message))
        return messaging.Delivery(state="queued", text="Queued.", run_id=run_id, queue_id="q")

    def expire(self) -> None:
        """Every pending item fails as `agent_queue._expire_old_locked` fails it: not delivered within its hours."""
        for run_id in {run_id for run_id, _ in self.sent}:
            with reg.record_lock(run_id):
                for item in agent_queue.items_locked(run_id):
                    if item.state == "pending":
                        agent_queue._replace_item_locked(run_id, item.id, state="failed", finished_at=time.time(), error="expired")


def _ended_run(run_id: str, at: float, *, status: str = "done", said: str | None = None, **rest) -> None:
    register_run(run_id, pid=None, provider_session_id=f"vendor-{run_id}", **rest)
    reg._merge_record_locked(run_id, {"status": status, "finished_at": at})
    if said is not None:
        _reported(run_id, said)


def test_a_report_ending_after_its_askers_hand_back_expired_still_reaches_it_and_no_look_asks_again(monkeypatch):
    """04e207c3 (11-27): its hand-back expired undelivered; the visual verdict that ended 6 h later was refused under the same id,
    and every later look asked again (29 refusals logged over a week)."""
    queue, clock = _Queue(monkeypatch), [1_000.0]
    monkeypatch.setattr(handback, "time", SimpleNamespace(time=lambda: clock[0]))
    _ended_run("lead", 1_000.0, agent="tech-lead")   # an agent: a conversation the person talks to is handed however late (`test_owed_reports`)
    _ended_run("critic-1", 1_010.0, said="FAIL: a stray scrollbar.", agent="visual-critic", parent_run_id="lead")
    clock[0] = 1_020.0
    assert [delivery.state for delivery in handback.hand_back("critic-1")] == ["queued"]
    queue.expire()   # its dispatcher went away: not delivered within its hours

    clock[0] = 1_010.0 + 3 * 3600
    assert handback.hand_back("critic-1") == [], "an old ending wakes nothing and asks nothing again"
    _ended_run("critic-2", clock[0], said="PASS: no stray scrollbar.", agent="visual-critic", parent_run_id="lead")
    clock[0] += 5
    delivered = handback.hand_back("critic-2")
    assert [(delivery.run_id, delivery.state) for delivery in delivered] == [("lead", "queued")]
    assert "PASS: no stray scrollbar." in queue.sent[-1][1]
    assert handback.hand_back("critic-2") == [] and len(queue.sent) == 2, "a look after it queues nothing twice"

    queue.expire()   # that one expired unread too; the same critic ends again on a new round (tester f1536cdb)
    clock[0] += 3 * 3600
    reg._merge_record_locked("critic-2", {"finished_at": clock[0]})
    _reported("critic-2", "PASS: round 2.")
    clock[0] += 5
    assert [delivery.run_id for delivery in handback.hand_back("critic-2")] == ["lead"] and "PASS: round 2." in queue.sent[-1][1]


def test_a_child_cut_with_its_process_that_no_runner_resumes_stops_holding_its_asker(monkeypatch):
    """03173abd (12-05): a tester cut with its process was never resumed; its maker waited on « it resumes by itself » for 36 h."""
    queue = _Queue(monkeypatch)
    monkeypatch.setattr(SpawnLine, "revive", lambda self: [])
    monkeypatch.setattr(SpawnLine, "report_lost", lambda self: [])
    reg.cut_resume_since(now=0.0)   # a runner here resumes cuts
    now = time.time()
    _ended_run("maker", now - 3600, agent="backend-engineer")
    _ended_run("tester", now - 60, status="interrupted", said="DONE. Verdict: FAIL, one test red.", agent="tester", parent_run_id="maker")
    assert reg.cut_cause(reg.get_run("tester")) == "process_gone"
    watch = handback.EndWatch(live=frozenset({"tester"}))
    assert watch.tick() == [] and queue.sent == [], "due at once: the runner resumes it"

    reg._merge_record_locked("tester", {"finished_at": now - reg.RESUME_OVERDUE - 60})   # no runner took it meanwhile
    assert [delivery.run_id for delivery in watch.tick()] == ["maker"]
    assert "Verdict: FAIL, one test red." in queue.sent[0][1]


def test_a_message_to_a_gone_run_that_expires_lets_its_asker_hear_that_runs_report(monkeypatch):
    """03173abd (12-05): the maker asked its tester a question after the tester's process went; the message waited for a dispatcher
    that was gone, expired 2 h later, and nothing told the maker (an agent sender is not messaged of an expiry)."""
    queue = _Queue(monkeypatch)
    monkeypatch.setattr(SpawnLine, "revive", lambda self: [])
    monkeypatch.setattr(SpawnLine, "report_lost", lambda self: [])
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda run_id, **rest: 1)
    now, bound = time.time(), Config().agent_message_expiry_hours * 3600
    _ended_run("maker", now - bound - 120, agent="backend-engineer")
    _ended_run("tester", now - bound - 300, said="DONE. Verdict: FAIL.", agent="tester", parent_run_id="maker")
    message_id = reg.record_message_event(from_run="maker", to_run="tester", text="is the second fix in?")
    assert agent_queue.enqueue("tester", message_id=message_id, sender="maker")
    with reg.record_lock("tester"):
        agent_queue._replace_item_locked("tester", agent_queue.items("tester")[0].id, enqueued_at=now - bound - 60)
    watch = handback.EndWatch()
    assert watch.tick() == [] and agent_queue.items("tester")[0].state == "failed"
    reg._merge_record_locked("maker", {"finished_at": now - 30})   # the maker's last turn: what it hears is not old

    assert [delivery.run_id for delivery in watch.tick()] == ["maker"]
    assert "Verdict: FAIL." in queue.sent[0][1]


def test_the_run_that_sent_a_message_that_expired_unread_is_told_once_which_to_whom_and_why(monkeypatch):
    """2026-12-10: a coordinator's round-2 message to an ended maker and a critic's verdict for it both expired; nobody was told."""
    told: list[tuple[str, str, str, str]] = []

    def deliver(run_id, message, *, sender, message_id, turn, **_):
        if any(message_id == seen[3] for seen in told):
            return messaging.Delivery(state="queued", text="again", run_id=run_id, repeated=True)
        told.append((run_id, message, sender, message_id))
        return messaging.Delivery(state="queued", text="Queued.", run_id=run_id, queue_id="q")

    monkeypatch.setattr(handback.messaging, "deliver_message", deliver)
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda run_id, **rest: 1)
    now, bound = time.time(), Config().agent_message_expiry_hours * 3600
    _ended_run("lead", now - bound - 400, agent="main")
    _ended_run("maker", now - bound - 300, agent="app-engineer", parent_run_id="lead")
    _ended_run("critic", now - bound - 200, said="FAIL: one row.", agent="ux-critic", parent_run_id="lead", asked_by=("maker",))
    asked = reg.record_message_event(from_run="lead", to_run="maker", text="Round 2: fix the two rows the critic lists.")
    report = f"{handback.HAND_BACK_ID}1.0-critic-2.0"
    reg.record_message_event(from_run="critic", to_run="maker", text="FAIL: one row.", event_id=report)
    for message_id, sender in ((asked, "lead"), (report, "critic")):
        assert agent_queue.enqueue("maker", message_id=message_id, sender=sender)
    with reg.record_lock("maker"):
        for item in agent_queue.items("maker"):
            agent_queue._replace_item_locked("maker", item.id, enqueued_at=now - bound - 60)
    assert agent_queue.revive_orphans() == [] and {item.state for item in agent_queue.items("maker")} == {"failed"}

    assert [delivery.run_id for delivery in handback.tell_undelivered()] == ["lead"], "one message for both, to the coordinator: never the run they were for"
    (run_id, said, sender, _), lines = told[0], told[0][1].splitlines()
    assert (run_id, sender, len(lines)) == ("lead", reg.UNDELIVERED_SENDER, 2)
    assert "your message to app-engineer (run maker)" in lines[0] and "« Round 2: fix the two rows the critic lists. »" in lines[0] and "Send it again" in lines[0]
    assert "ux-critic (run critic)'s report to app-engineer (run maker)" in lines[1] and "`galaius run critic`" in lines[1]
    assert all("Not delivered, dropped after 2.0 h" in line and "expired: not delivered within 2 h" in line for line in lines)
    assert handback.tell_undelivered() == [] and len(told) == 1, "told once: nothing is left written"


def test_a_message_that_expired_stays_written_until_its_sender_could_be_told_and_a_report_to_the_coordinator_wakes_no_one(monkeypatch):
    refused = [True]
    monkeypatch.setattr(handback.messaging, "deliver_message", lambda run_id, message, **_: messaging.Delivery(
        state="error" if refused[0] else "queued", text="ERROR: its queue is full." if refused[0] else "Queued.", run_id=run_id))
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda run_id, **rest: 1)
    now, bound = time.time(), Config().agent_message_expiry_hours * 3600
    _ended_run("lead", now - bound - 400, agent="main")
    _ended_run("maker", now - bound - 300, agent="app-engineer", parent_run_id="lead")
    asked = reg.record_message_event(from_run="maker", to_run="lead", text="which of the two?")
    report = f"{handback.HAND_BACK_ID}1.0-maker-2.0"
    reg.record_message_event(from_run="maker", to_run="lead", text="DONE.", event_id=report)
    for message_id in (asked, report):
        assert agent_queue.enqueue("lead", message_id=message_id, sender="maker")
    with reg.record_lock("lead"):
        for item in agent_queue.items("lead"):
            agent_queue._replace_item_locked("lead", item.id, enqueued_at=now - bound - 60)
    agent_queue.revive_orphans()

    assert [delivery.state for delivery in handback.tell_undelivered()] == ["error"]
    kept = agent_queue.undelivered(reg.shared_state_seen(agent_queue.UNDELIVERED))
    assert [entry.message_id for entry in kept] == [asked], "the question waits for the next sweep; the report to the top of its tree has no run to tell"
    refused[0] = False
    assert [delivery.run_id for delivery in handback.tell_undelivered()] == ["maker"]
    assert agent_queue.undelivered(reg.shared_state_seen(agent_queue.UNDELIVERED)) == []


@pytest.mark.parametrize(("working", "held"), [(False, False), (True, False), (False, True)], ids=["gone", "at-work", "held"])
def test_a_message_a_live_dispatcher_never_starts_for_a_gone_run_expires_and_frees_the_run(monkeypatch, working, held):
    """03173abd (12-05): its maker's message came 3 min after its process went; that message's dispatcher lived 18 h and never
    started the turn, so the run read « coming back » (`resuming`): never settled, resumed nor reported until the PC restarted, then
    past its resume window. A run still at work keeps what waits for its next tool call."""
    monkeypatch.setattr(agent_queue, "_dispatcher_matches", lambda state: True)
    monkeypatch.setattr(reg.AgentRun, "process_running", lambda self: working)
    now, bound = time.time(), Config().agent_message_expiry_hours * 3600
    register_run("tester", pid=None, provider_session_id="vendor-tester", agent="tester")
    if held:   # a person's stop: what waits goes once he releases it
        reg._merge_record_locked("tester", {"held_at": now})
    message_id = reg.record_message_event(from_run="maker", to_run="tester", text="is the second fix in?")
    assert agent_queue.enqueue("tester", message_id=message_id, sender="maker")
    assert held or reg._status_for(reg.get_run("tester")) == ("running" if working else "starting")
    assert agent_queue.revive_orphans(expired=(expired := set())) == [] and expired == set(), "within its hours it waits"

    with reg.record_lock("tester"):
        agent_queue._replace_item_locked("tester", agent_queue.items("tester")[0].id, enqueued_at=now - bound - 60)
    assert agent_queue.revive_orphans(expired=expired) == []
    freed = not working and not held
    assert (expired, agent_queue.items("tester")[0].state) == (({"tester"}, "failed") if freed else (set(), "pending"))
    assert held or reg._status_for(reg.get_run("tester")) == ("interrupted" if freed else "running")


@pytest.mark.parametrize(("resolves", "resumed"), [(False, []), (True, ["eng"])])
def test_a_run_its_network_cut_resumes_only_once_its_providers_name_resolves(monkeypatch, resolves, resumed):
    """12-01 / 12-05: « Can't reach the API server (ENOTFOUND) » for 1.5 h; each run's backoff was spent in 4 min on turns that failed
    at once. While the name does not resolve the run waits, its backoff unspent."""
    import asyncio

    from galaius.agents.providers import PROVIDERS
    from galaius.machine.agents import MachineAgents

    reg.cut_resume_since(now=0.0)
    _ended_run("eng", time.time() - 600, status="failed", agent="backend-engineer")
    reg.raw_events_path("eng").write_text(json.dumps({"type": "result", "subtype": "success", "is_error": True, "session_id": "s",
                                                      "result": "API Error: Can't reach the API server — check your internet or DNS (ENOTFOUND)"}) + "\n")
    reg.get_run("eng") and reg.settle_gone()
    run = reg._derive(reg.get_run("eng"))
    assert reg.cut_cause(run) == "network_lost"
    monkeypatch.setattr(type(PROVIDERS["claude"]), "api_resolves", lambda self: resolves)
    agents = MachineAgents.model_construct(programs=None)   # its resume pass alone: no program to ask a sign-in of
    taken: list[str] = []

    async def resume(self, run, cause, *, agents=()):
        taken.append(run.run_id)
        return True
    monkeypatch.setattr(MachineAgents, "_resume", resume)
    monkeypatch.setattr(MachineAgents, "_cut_with", lambda self, run_id, resumed: [])
    asyncio.run(agents.resume_paused())
    assert taken == resumed
    assert (reg.get_run("eng").resumed_cuts == 0) is (not resolves), "no step of its backoff spent while the name does not resolve"


def _items_now(run_id, **update):
    """Every pending or running queue item of `run_id` updated with `update`."""
    with reg.record_lock(run_id):
        for item in agent_queue.items_locked(run_id):
            if item.state in {"pending", "running"}:
                agent_queue._replace_item_locked(run_id, item.id, **update)


def _first_hand_back(monkeypatch):
    """`lead` ended at 1000, its critic at 1010, the critic's hand-back queued at 1020 (tester 8818ab40's cases follow)."""
    queue, clock = _Queue(monkeypatch), [1_000.0]
    monkeypatch.setattr(handback, "time", SimpleNamespace(time=lambda: clock[0]))
    _ended_run("lead", 1_000.0, agent="main")
    _ended_run("critic-1", 1_010.0, said="FAIL: first.", agent="visual-critic", parent_run_id="lead")
    clock[0] = 1_020.0
    assert [d.state for d in handback.hand_back("critic-1")] == ["queued"]
    return queue, clock


def test_second_report_ends_while_first_handback_pending_then_delivered(monkeypatch):
    queue, clock = _first_hand_back(monkeypatch)
    _ended_run("critic-2", 1_030.0, said="PASS: second.", agent="visual-critic", parent_run_id="lead")
    clock[0] = 1_040.0
    assert handback.hand_back("critic-2") == [], "asker has a pending item: held"
    _items_now("lead", state="replied", started_at=1_050.0, finished_at=1_100.0)   # lead read it, its turn ended
    reg._merge_record_locked("lead", {"finished_at": 1_100.0})
    clock[0] = 1_110.0
    out = handback.hand_back("critic-2")
    assert [d.run_id for d in out] == ["lead"], queue.sent
    assert "PASS: second." in queue.sent[-1][1] and "FAIL: first." not in queue.sent[-1][1], queue.sent[-1][1]
    assert handback.hand_back("critic-2") == [] and handback.hand_back("critic-1") == [] and len(queue.sent) == 2


def test_second_report_ends_while_first_pending_then_first_expires(monkeypatch):
    queue, clock = _first_hand_back(monkeypatch)
    _ended_run("critic-2", 1_030.0, said="PASS: second.", agent="visual-critic", parent_run_id="lead")
    queue.expire()
    clock[0] = 1_040.0
    out = handback.hand_back("critic-2")
    assert [d.run_id for d in out] == ["lead"]
    assert "PASS: second." in queue.sent[-1][1] and "FAIL: first." in queue.sent[-1][1]
    assert handback.hand_back("critic-2") == [] and handback.hand_back("critic-1") == [] and len(queue.sent) == 2


def test_expired_handback_asker_resumed_by_a_person_since(monkeypatch):
    queue, clock = _first_hand_back(monkeypatch)
    reg._merge_record_locked("lead", {"agent": "tech-lead"})   # an agent: a conversation the person talks to is handed however late
    queue.expire()
    clock[0] = 1_010.0 + 3 * 3600
    assert handback.hand_back("critic-1") == []
    reg._merge_record_locked("lead", {"finished_at": clock[0] + 60})   # a person's message woke it; its turn ended
    clock[0] += 120
    out = handback.hand_back("critic-1")
    assert [d.run_id for d in out] == ["lead"] and "FAIL: first." in queue.sent[-1][1]
    assert handback.hand_back("critic-1") == [] and len(queue.sent) == 2, "once"
    _items_now("lead", state="replied", started_at=clock[0], finished_at=clock[0] + 30)
    reg._merge_record_locked("lead", {"finished_at": clock[0] + 30})
    clock[0] += 60
    assert handback.hand_back("critic-1") == [] and len(queue.sent) == 2, "read: never again"


def test_handback_stopped_mid_turn_is_not_handed_again(monkeypatch):
    """The asker's turn read the hand-back, a person stopped it (`registry.stop` -> cancel_pending_locked cancels the running item)."""
    queue, clock = _first_hand_back(monkeypatch)
    _items_now("lead", state="running", started_at=1_030.0)
    with reg.record_lock("lead"):
        agent_queue.cancel_pending_locked("lead")
    reg._merge_record_locked("lead", {"status": "done", "finished_at": 1_200.0})   # resumed by the person later, ended
    clock[0] = 1_210.0
    out = handback.hand_back("critic-1")
    assert out == [] and len(queue.sent) == 1, ("the report it read mid-turn handed again", queue.sent[-1][1][:80])


def test_handback_withdrawn_unread_stays_owed(monkeypatch):
    queue, clock = _first_hand_back(monkeypatch)
    with reg.record_lock("lead"):
        agent_queue.cancel_pending_locked("lead")   # stopped before it started: never read
    reg._merge_record_locked("lead", {"finished_at": 1_200.0})
    clock[0] = 1_210.0
    assert [d.run_id for d in handback.hand_back("critic-1")] == ["lead"] and len(queue.sent) == 2


@pytest.mark.parametrize(("cause", "at", "held"), [
    ("usage_limit", 0.0, True), ("network_lost", 0.0, True), ("overloaded", 0.0, True),   # each times its own resume
    ("login_lost", None, True),                                                              # waits for a sign-in
    ("process_gone", 0.0, False), ("killed", 0.0, False),                                    # due at once, unclaimed past RESUME_OVERDUE
    ("process_gone", 1_000.0 - reg.RESUME_OVERDUE + 1, True),                                # still within it
])
def test_only_a_cut_due_at_once_and_left_unclaimed_stops_holding_its_askers(monkeypatch, cause, at, held):
    monkeypatch.setattr(reg, "cut_resume", lambda run, now=None: reg.CutOwed(cause, "sign_in" if at is None else "itself", at))
    monkeypatch.setattr(reg, "relaunch_pending", lambda run, now=None: False)
    assert reg.self_resuming(SimpleNamespace(), now=1_000.0) is held


@pytest.mark.parametrize(("egress", "raised", "resolves"), [
    (None, None, True), ((), None, True),                         # no host named: its turn decides
    (("api.example",), socket.gaierror(-2, "Name or service not known"), False),
    (("api.example",), OSError("no route"), True), (("api.example",), UnicodeError("label too long"), True),
    (("api.example",), None, True),
])
def test_a_providers_api_resolves_only_when_its_name_lookup_answers(monkeypatch, egress, raised, resolves):
    from galaius.agents.providers import PROVIDERS

    provider = PROVIDERS["claude"]
    monkeypatch.setattr(type(provider), "fenced", None if egress is None else SimpleNamespace(egress=egress))

    def lookup(*args, **kwargs):
        if raised is not None:
            raise raised
        return []
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    assert provider.api_resolves() is resolves


@pytest.fixture
def line_held_by_this_test(monkeypatch) -> list[str]:
    """Every waiter the line starts (`_hold`) recorded, none started."""
    held: list[str] = []
    monkeypatch.setattr(SpawnLine, "_hold", lambda self, run_id, spawn, asker: held.append(run_id))
    return held


def _spawn() -> Spawn:
    return Spawn(task="review the fix", cwd=".", agent="code-reviewer", parent_run_id=None, session_id="s1")


def _busy_line() -> SpawnLine:
    busy = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    register_run("busy", pid=os.getpid())
    return busy


def test_a_queued_spawn_whose_holder_is_gone_keeps_its_place_and_is_held_again(line_held_by_this_test):
    """A reboot: no process of the line is left (`holder_started` reads another process), the run has no record. The spawn is neither failed
    nor told lost: it waits in its place and `revive` starts its waiter again."""
    line = _busy_line()
    first, second = line.enter(_spawn()), line.enter(_spawn())
    with line._places() as places:
        places[:] = [place.model_copy(update={"holder_started": -1}) for place in places]   # every holder gone
    line_held_by_this_test.clear()

    seen = line._places_seen()
    assert [(place.run_id, place.state, place.lost) for place in seen] == [(first.run_id, "waiting", False), (second.run_id, "waiting", False)]
    assert line.report_lost() == [], "nobody is told of a spawn that still waits"
    assert line.revive() == [first.run_id, second.run_id] and line_held_by_this_test == [first.run_id, second.run_id]
    with line._places() as places:
        assert [place.revivals for place in places] == [1, 1]


def test_a_revived_spawn_starts_when_a_place_frees_in_the_order_it_was_asked(monkeypatch):
    started: list[str] = []

    async def runner(provider, task, *, run_id, **rest):
        started.append(run_id)

    monkeypatch.setattr(spawn_line, "run_agent", runner)
    monkeypatch.setattr(SpawnLine, "_hold", lambda self, run_id, spawn, asker: None)
    line = _busy_line()
    first, second = line.enter(_spawn()), line.enter(_spawn())
    with line._places() as places:
        places[:] = [place.model_copy(update={"holder_started": -1}) for place in places]
    reg.save_run(reg.get_run("busy").model_copy(update={"status": "done", "finished_at": time.time()}))
    reg.finish("busy", exit_code=0, first=0)

    assert line._turn(second.run_id) == "wait", "the earlier spawn goes first"
    turn = line._turn(first.run_id)
    assert turn != "wait" and turn != "gone" and turn.run_id == first.run_id


def test_a_spawn_whose_start_keeps_killing_its_holder_is_told_lost_after_its_revivals(line_held_by_this_test, monkeypatch):
    told: list[str] = []
    monkeypatch.setattr(spawn_line.messaging, "deliver_message", lambda run_id, message, **rest: (
        told.append(run_id), spawn_line.messaging.Delivery(state="queued", text="q", run_id=run_id))[1])
    register_run("lead", pid=os.getpid())
    line = _busy_line()
    asked = line.enter(Spawn(task="review the fix", cwd=".", agent="code-reviewer", parent_run_id="lead", session_id="s1"))
    for _ in range(REVIVALS_MAX):
        with line._places() as places:
            places[:] = [place.model_copy(update={"holder_started": -1}) for place in places]   # held again, gone again
        line.revive()
        assert line.report_lost() == []
    with line._places() as places:
        places[:] = [place.model_copy(update={"holder_started": -1}) for place in places]
    assert line.describe(asked.run_id).startswith("not started: the process holding its place in line went away")
    line.report_lost()
    assert told == ["lead"]


def test_a_waiter_that_cannot_start_leaves_its_spawn_lost_and_its_asker_told(monkeypatch):
    def cannot(self, run_id, spawn, asker):
        self._settle(run_id, "its waiter could not start: no such folder")
        raise OSError("no such folder")

    monkeypatch.setattr(SpawnLine, "_hold", lambda self, run_id, spawn, asker: None)
    line = _busy_line()
    asked = line.enter(_spawn())
    with line._places() as places:
        places[:] = [place.model_copy(update={"holder_started": -1}) for place in places]
    monkeypatch.setattr(SpawnLine, "_hold", cannot)
    assert line.revive() == []
    with line._places() as places:
        assert places[0].run_id == asked.run_id and places[0].state == "failed" and places[0].lost


def _told(monkeypatch) -> list[str]:
    told: list[str] = []
    monkeypatch.setattr(spawn_line.messaging, "deliver_message", lambda run_id, message, **rest: (
        told.append(run_id), spawn_line.messaging.Delivery(state="queued", text="q", run_id=run_id))[1])
    return told


def test_a_queued_spawn_its_start_refuses_is_told_to_the_run_that_asked_it(monkeypatch):
    """2026-12-07, c674cd7c: queued, then refused as it started (its environment named another subscription's folder): failed
    in the line, its asker never told, read only by a doctor run 2 h later."""
    from galaius.agents.limits.subscriptions import SubscriptionRefused

    async def refused(self, run_id, runner=None):
        raise SubscriptionRefused("pinned_elsewhere", "this run's environment names another subscription's folder")

    told = _told(monkeypatch)
    monkeypatch.setattr(SpawnLine, "_hold", lambda self, run_id, spawn, asker: None)
    monkeypatch.setattr(Spawn, "start", refused)
    register_run("lead", pid=None)   # no process at work: no place to share
    line = _busy_line()
    asked = line.enter(Spawn(task="review the fix", cwd=".", agent="code-reviewer", parent_run_id="lead", session_id="s1"))
    reg.save_run(reg.get_run("busy").model_copy(update={"status": "done", "finished_at": time.time()}))
    reg.finish("busy", exit_code=0, first=0)

    assert line.wait(asked.run_id) is False
    assert line.describe(asked.run_id) == "not started: this run's environment names another subscription's folder"
    line.report_lost()
    assert told == ["lead"]


def test_a_failed_spawn_is_not_forgotten_before_its_asker_is_told(monkeypatch):
    """Expiry: a failed place leaves the line after `FAILED_KEPT_SECONDS`; one whose asker was never told stays until it is, then
    `TOLD_KEPT_SECONDS` more for whoever still waits on it."""
    told = _told(monkeypatch)
    monkeypatch.setattr(SpawnLine, "_hold", lambda self, run_id, spawn, asker: None)
    register_run("lead", pid=os.getpid())
    line = _busy_line()
    asked = line.enter(Spawn(task="review the fix", cwd=".", agent="code-reviewer", parent_run_id="lead", session_id="s1"))
    line._settle(asked.run_id, "its waiter could not start: no such folder")
    with line._places() as places:
        places[:] = [place.model_copy(update={"asked_at": place.asked_at - spawn_line.FAILED_KEPT_SECONDS - 1}) for place in places]

    assert [place.run_id for place in line._places_seen()] == [asked.run_id], "kept while its asker was not told"
    line.report_lost()
    assert told == ["lead"]
    assert [place.run_id for place in line._places_seen()] == [asked.run_id], "just told: whoever waits on it still reads why"
    with line._places() as places:
        places[:] = [place.model_copy(update={"told_at": place.told_at - spawn_line.TOLD_KEPT_SECONDS - 1}) for place in places]
    with line._places() as places:
        assert places == [], "told, it goes"


@pytest.mark.skipif(sys.platform == "win32", reason="its waiter is a POSIX process, killed with SIGKILL (the lean waiter is not exercised on Windows)")
def test_a_queued_spawn_survives_its_waiters_death_with_a_real_waiter_process(tmp_path):
    """The real waiter (`spawn_wait`) killed as a reboot kills it: the spawn is held by a new one."""
    import signal

    from galaius.host.processes import process_exited

    line = _busy_line()
    asked = line.enter(Spawn(task="x", cwd=str(tmp_path), agent="code-reviewer", session_id="s1"))
    first = next(place.holder for place in line._places_seen() if place.run_id == asked.run_id)
    assert first != os.getpid()
    try:
        os.kill(first, signal.SIGKILL)
        deadline = time.time() + 10
        while time.time() < deadline and not process_exited(first):
            time.sleep(0.05)
        assert line.report_lost() == [] and [place.state for place in line._places_seen()] == ["waiting"]
        assert line.revive() == [asked.run_id]
        second = next(place.holder for place in line._places_seen() if place.run_id == asked.run_id)
        assert second not in (first, os.getpid()) and not process_exited(second)
    finally:
        for place in line._places_seen():
            if place.holder_started is not None and place.holder != os.getpid():
                try:
                    os.kill(place.holder, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        with line._places() as places:
            places.clear()


#: The call sites that start a process inside a loop that repeats on a clock, each with the bound that holds it (row 3: `claude auth status`
#: for every login every few seconds). A new site starts here or is refused by the next test.
def test_every_subprocess_started_inside_a_polling_loop_carries_a_rate_bound():
    root = Path(spawn_line.__file__).resolve().parents[1]
    unbounded = []
    for source in sorted(root.rglob("*.py")):
        tree = ast.parse(source.read_text(encoding="utf-8"))
        for loop in (node for node in ast.walk(tree) if isinstance(node, ast.While)):
            if not (isinstance(loop.test, ast.Constant) and loop.test.value is True):
                continue
            calls = [node for node in ast.walk(loop) if isinstance(node, ast.Call) and _starts_process(node)]
            sleeps = [node for node in ast.walk(loop) if isinstance(node, ast.Call) and _is_sleep(node)]
            if calls and sleeps and not _bounded(source, loop):
                unbounded.append(f"{source.relative_to(root)}:{loop.lineno}")
    assert unbounded == [], f"a `while True` that sleeps between ticks and starts a process each tick, with no `# rate-bound:` line: {unbounded}"


def _starts_process(call: ast.Call) -> bool:
    function = call.func
    name = function.attr if isinstance(function, ast.Attribute) else function.id if isinstance(function, ast.Name) else ""
    owner = function.value.id if isinstance(function, ast.Attribute) and isinstance(function.value, ast.Name) else ""
    return (owner == "subprocess" and name in {"run", "Popen", "check_output", "check_call", "call"}) or name in {"start_participant"}


def _is_sleep(call: ast.Call) -> bool:
    function = call.func
    return isinstance(function, ast.Attribute) and function.attr == "sleep"


def _bounded(source: Path, loop: ast.While) -> bool:
    lines = source.read_text(encoding="utf-8").splitlines()[loop.lineno - 1:loop.end_lineno]
    return any("rate-bound:" in line for line in lines)


def test_a_login_status_command_runs_once_per_reuse_window_however_often_it_is_asked(monkeypatch):
    """The poll that started `claude auth status` for every login every few seconds: a signed-in login is not asked again within
    `LOGIN_REUSE_SECONDS` (the web page polls every few seconds)."""
    import asyncio

    from galaius.agents.providers import PROVIDERS, LoginStatus

    provider, started = PROVIDERS["claude"], []

    async def status(self, env, *, timeout=10, named=True):
        started.append(env)
        return LoginStatus(signed_in=True, account="a", login="0123456789abcdef")

    monkeypatch.setattr(type(provider), "login_status", status)
    monkeypatch.setattr(provider, "_logged_in", {})   # its confirmations stay with this test

    async def poll():
        return [await provider.authenticated({"CLAUDE_CONFIG_DIR": f"/logins/{n % 25}"}) for n in range(200)]

    assert all(asyncio.run(poll())) and len(started) == 25, "once per login, not once per poll"


def test_a_login_one_process_confirmed_is_believed_by_the_next_until_the_clis_files_change(monkeypatch, tmp_path):
    """Each `galaius agents spawn` is a process of its own: the login the last one confirmed holds for the next within
    `LOGIN_REUSE_SECONDS` (no `claude auth status` twice per start), until the CLI's sign-in file is rewritten (a sign-in,
    a sign-out, a token renewed) or a check finds it signed out."""
    import asyncio

    from galaius.agents.providers import PROVIDERS, LoginStatus

    provider, started, signed_in = PROVIDERS["claude"], [], [True]

    async def status(self, env, *, timeout=10, named=True):
        started.append(env)
        return LoginStatus(signed_in=signed_in[0], account="a", login="0123456789abcdef" if signed_in[0] else "")

    monkeypatch.setattr(type(provider), "login_status", status)
    monkeypatch.setattr(provider, "_logged_in", {})
    home = tmp_path / "login"
    home.mkdir()
    (home / ".credentials.json").write_text("{}")
    env = {"CLAUDE_CONFIG_DIR": str(home)}

    def next_process() -> bool | None:
        provider._logged_in.clear()   # what one process confirmed in memory, the next never has
        return asyncio.run(provider.authenticated(env))

    assert next_process() and next_process() and len(started) == 1
    assert provider.login(env) == "0123456789abcdef", "the login the shared confirmation names"
    time.sleep(0.01)
    (home / ".credentials.json").write_text('{"renewed": 1}')
    assert next_process() and len(started) == 2, "a rewritten sign-in file is asked again"
    signed_in[0] = False
    monkeypatch.setattr(type(provider), "LOGIN_REUSE_SECONDS", 0.0)
    assert next_process() is False
    monkeypatch.setattr(type(provider), "LOGIN_REUSE_SECONDS", 300.0)
    signed_in[0] = True
    assert next_process() and len(started) == 4, "a login found signed out is never believed from an older confirmation"


# --- 3. a maker closing DONE on a slice that passed its critic and sits on no remote ---------------------------------------------

def _slice(tmp_path: Path, *, pushed: bool, verdict: str | None, critic_after_commit: bool = True) -> str:
    """A maker `maker` working in a clone, one commit made during its run; its child critic ended with `verdict` as its report
    (None: no critic ran); the commit pushed to the remote or not."""
    from tests.support import commit_all, init_repo, run_git

    remote = init_repo(tmp_path / "remote.git", bare=True)
    work = init_repo(tmp_path / "work")
    run_git(work, "remote", "add", "origin", str(remote))
    (work / "a.txt").write_text("a")
    commit_all(work, "slice")
    if pushed:
        run_git(work, "push", "-q", "origin", "main")
    made = float(run_git(work, "log", "-1", "--format=%ct").stdout.strip())
    register_run("maker", agent="backend-engineer", cwd=str(work), pid=None)
    reg._merge_record_locked("maker", {"started_at": made - 100})
    if verdict is not None:
        register_run("critic", agent="perf-critic", parent_run_id="maker", pid=None)
        _reported("critic", verdict)
        reg._merge_record_locked("critic", {"status": "done", "finished_at": made + 5 if critic_after_commit else made - 5})
    return str(work)


DONE_CLOSE = "DONE: fix merged and live.\n"


@pytest.mark.parametrize(("pushed", "verdict", "after", "refused"), [
    (False, "PASS: the perf review passes.", True, True),    # the 11-22 strand: passed, committed, on no remote
    (False, "ACCEPTED.", True, True),
    (True, "PASS: ok.", True, False),                        # delivered
    (False, "FAIL: p95 regressed.", True, False),            # not passed
    (False, None, True, False),                              # no critic ran
    (False, "PASS: ok.", False, False),                      # it judged an earlier commit
])
def test_a_done_close_on_a_slice_that_passed_its_critic_and_is_on_no_remote_is_refused(tmp_path, pushed, verdict, after, refused):
    from galaius.agents.turns import running_claim

    _slice(tmp_path, pushed=pushed, verdict=verdict, critic_after_commit=after)
    said = running_claim.refusal("maker", DONE_CLOSE)
    assert (said is not None) is refused, said
    if refused:
        assert "on no remote" in said and "critic" in said and "PARTIAL" in said


def test_the_stop_hook_blocks_that_close_and_stays_silent_on_a_delivered_one(tmp_path, monkeypatch, capsys):
    import io
    import sys

    from galaius import close_hook

    work = _slice(tmp_path, pushed=False, verdict="PASS: ok.")

    def stop(cwd: str) -> str:
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"last_assistant_message": DONE_CLOSE, "cwd": cwd})))
        monkeypatch.setattr(sys, "argv", ["close_hook", "maker", str(tmp_path / "records")])
        (tmp_path / "records").mkdir(exist_ok=True)
        close_hook.main()
        return capsys.readouterr().out

    assert json.loads(stop(work))["decision"] == "block"
    from tests.support import run_git
    run_git(Path(work), "push", "-q", "origin", "main")
    assert stop(work) == ""
    assert stop(str(tmp_path)) == "", "a folder that is no repository costs no read of the records"


def test_a_critic_that_began_before_the_commit_never_passes_it_though_it_ended_after(tmp_path):
    from galaius.agents.turns import running_claim

    _slice(tmp_path, pushed=False, verdict="PASS: ok.")
    made = reg.get_run("maker").started_at + 100
    reg._merge_record_locked("critic", {"started_at": made - 50})   # it began on the tree before the commit
    assert running_claim.refusal("maker", DONE_CLOSE) is None


def test_the_close_is_judged_in_the_folder_its_turn_ended_in(tmp_path):
    from galaius.agents.turns import running_claim

    work = _slice(tmp_path, pushed=False, verdict="PASS: ok.")
    reg._merge_record_locked("maker", {"cwd": str(tmp_path)})   # started elsewhere than where it worked
    assert running_claim.refusal("maker", DONE_CLOSE) is None
    assert running_claim.refusal("maker", DONE_CLOSE, cwd=work) is not None


def test_a_message_that_is_a_piece_of_the_last_report_is_still_sent_not_taken_for_a_replay(monkeypatch, tmp_path):
    _stopped_run(monkeypatch, tmp_path)
    _reported("r1", "VERDICT: PASS on the perf review, ok.")
    _a_resume_raising(monkeypatch)
    started = _fresh_runs(monkeypatch)
    messaging.deliver_message("r1", "first question", sender="operator")
    sent: list[str] = []
    monkeypatch.setattr(messaging, "queue_message", lambda live, message, **rest: (sent.append(message), messaging.Delivery(state="queued", text="q", run_id=live))[1])
    real = messaging._relaunched
    monkeypatch.setattr(messaging, "_queue_message", lambda *args, **rest: (_ for _ in ()).throw(AttributeError(BUG)))
    delivery = real("r1", "ok", AttributeError(BUG), lambda live: messaging.queue_message(live, "ok"))
    assert not delivery.repeated and sent == ["ok"] and len(started) == 1


def test_two_looks_reviving_at_once_start_one_waiter_for_a_spawn(monkeypatch):
    import threading

    started: list[str] = []
    monkeypatch.setattr(SpawnLine, "_hold", lambda self, run_id, spawn, asker: (time.sleep(0.2), started.append(run_id))[1])
    line = _busy_line()
    asked = line.enter(_spawn())
    started.clear()
    with line._places() as places:
        places[:] = [place.model_copy(update={"holder_started": -1}) for place in places]
    results: list[list[str]] = []
    threads = [threading.Thread(target=lambda: results.append(line.revive())) for _ in range(2)]
    [thread.start() for thread in threads]
    [thread.join() for thread in threads]
    assert started == [asked.run_id] and sorted(map(len, results)) == [0, 1]


def test_a_send_repeated_while_its_first_fresh_run_still_starts_reaches_that_run(monkeypatch, tmp_path):
    import threading

    _stopped_run(monkeypatch, tmp_path)
    _a_resume_raising(monkeypatch)
    started: list[str] = []

    async def slow(provider, task, *, run_id, **rest):
        import asyncio
        started.append(run_id)
        await asyncio.sleep(0.5)   # the first start is not on record yet when the retry arrives
        reg.register(run_id=run_id, pid=999998, provider="claude", name="worker", task=task, agent=rest.get("agent"))
        return SimpleNamespace(run_id=run_id)

    monkeypatch.setattr(run_module, "run_agent", slow)
    results: list[messaging.Delivery] = []
    first = threading.Thread(target=lambda: results.append(messaging.deliver_message("r1", "q?", sender="operator", message_id="m-1")))
    first.start()
    time.sleep(0.1)
    results.append(messaging.deliver_message("r1", "q?", sender="operator", message_id="m-1"))
    first.join()
    assert len(started) == 1 and len({delivery.run_id for delivery in results}) == 1 and any(delivery.repeated for delivery in results)


def test_a_hold_that_raises_anything_leaves_no_spawn_claimed_without_a_waiter(monkeypatch):
    line = _busy_line()
    monkeypatch.setattr(SpawnLine, "_hold", lambda self, run_id, spawn, asker: None)
    first, second = line.enter(_spawn()), line.enter(_spawn())
    with line._places() as places:
        places[:] = [place.model_copy(update={"holder_started": -1}) for place in places]
    monkeypatch.setattr(SpawnLine, "_hold", lambda self, run_id, spawn, asker: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError):
        line.revive()
    assert [(place.state, place.holder_started) for place in line._places_seen()] == [("waiting", None), ("waiting", None)]
    held: list[str] = []
    monkeypatch.setattr(SpawnLine, "_hold", lambda self, run_id, spawn, asker: held.append(run_id))
    assert line.revive() == [first.run_id, second.run_id] == held, "the next look holds them"


def test_a_done_close_is_judged_in_the_runs_own_folder_when_its_turn_ended_in_no_repository(tmp_path, monkeypatch, capsys):
    import io
    import sys

    from galaius import close_hook

    _slice(tmp_path, pushed=False, verdict="PASS: ok.")
    records = reg.agents_dir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    for cwd in (str(elsewhere), None, str(tmp_path / "missing")):
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps({"last_assistant_message": DONE_CLOSE} | ({"cwd": cwd} if cwd else {}))))
        monkeypatch.setattr(sys, "argv", ["close_hook", "maker", str(records)])
        close_hook.main()
        assert json.loads(capsys.readouterr().out)["decision"] == "block", cwd
        (records / "maker.close-refusals").unlink(missing_ok=True)


def _slow_runner(monkeypatch, started: list[str], seconds: float) -> None:
    async def slow(provider, task, *, run_id, **rest):
        import asyncio
        started.append(run_id)
        await asyncio.sleep(seconds)
        reg.register(run_id=run_id, pid=999998, provider="claude", name="worker", task=task, agent=rest.get("agent"))
        return SimpleNamespace(run_id=run_id)

    monkeypatch.setattr(run_module, "run_agent", slow)


def _joined(before: set[threading.Thread]) -> None:
    """Every thread started since `before` ended (the abandoned start goes on writing its records after `replaced_by`
    shows): never one still writing once this test's registry is gone (`_no_test_reaches_the_real_run_registry`)."""
    for thread in set(threading.enumerate()) - before:
        thread.join(timeout=30)


def test_a_fresh_run_that_takes_longer_than_its_bound_leaves_the_original_error_to_the_sender_and_no_lock_held(monkeypatch, tmp_path):
    before = set(threading.enumerate())
    _stopped_run(monkeypatch, tmp_path)
    _a_resume_raising(monkeypatch)
    started: list[str] = []
    _slow_runner(monkeypatch, started, 3.0)
    monkeypatch.setattr(fallback, "SPAWN_SECONDS", 0.3)
    began = time.time()
    with pytest.raises(AttributeError):
        messaging.deliver_message("r1", "q?", sender="operator", message_id="m-1")
    assert time.time() - began < 2.0, "the sender is not held for the whole start"
    assert reg.get_run("r1").replaced_by is None
    with reg.shared_state(messaging.RELAUNCHED), reg.record_lock("r1"):   # neither lock is held by the abandoned start
        pass
    deadline = time.time() + 10   # the abandoned start records itself in THIS test's registry, never in one after it
    while time.time() < deadline and reg.get_run("r1").replaced_by is None:
        time.sleep(0.1)
    assert reg.get_run("r1").replaced_by.run_id == started[0]
    _joined(before)


def test_a_send_retried_after_a_start_that_ended_late_finds_that_run_and_starts_no_second(monkeypatch, tmp_path):
    before = set(threading.enumerate())
    _stopped_run(monkeypatch, tmp_path)
    _a_resume_raising(monkeypatch)
    started: list[str] = []
    _slow_runner(monkeypatch, started, 0.8)
    monkeypatch.setattr(fallback, "SPAWN_SECONDS", 0.2)
    with pytest.raises(AttributeError):
        messaging.deliver_message("r1", "q?", sender="operator", message_id="m-1")
    deadline = time.time() + 10
    while time.time() < deadline and reg.get_run("r1").replaced_by is None:   # the abandoned start ends and records itself
        time.sleep(0.1)
    again = messaging.deliver_message("r1", "q?", sender="operator", message_id="m-1")
    assert len(started) == 1 and again.repeated and again.run_id == started[0]
    _joined(before)


@pytest.mark.parametrize(("waited_minutes", "told"), [(9, []), (11, ["lead"])])
def test_the_asker_of_a_run_held_past_ten_minutes_is_told_once_with_the_holders_named(monkeypatch, waited_minutes, told):
    """2026-11-24: three spawns held 2.1 h by a memory pause, four resumed runs « en pause »: no word reached their parents."""
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(spawn_line.messaging, "deliver_message", lambda run_id, message, **rest: (
        sent.append((run_id, message)), spawn_line.messaging.Delivery(state="queued", text="q", run_id=run_id))[1])
    register_run("lead", pid=os.getpid())
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    said = "en pause : mémoire des agents à 103 % de leur plafond (dont critic-venue-limit-tap44.service : 2.9 Go, hors agents), reprise sous 80 %"
    me, now = os.getpid(), time.time()
    with line._places() as places:
        places.append(spawn_line.Place(run_id="held-run", asked_at=now - waited_minutes * 60, state="waiting", holder=me,
                                       holder_started=spawn_line.process_started(me), parent_run_id="lead",
                                       spawn=Spawn(task="review the fix", cwd=".", agent="code-reviewer", parent_run_id="lead", session_id="s1"),
                                       said=said))

    line.report_slow(now=now)
    line.report_slow(now=now + 30)   # the next look: said once

    assert [run_id for run_id, _ in sent] == told
    if told:
        assert "critic-venue-limit-tap44.service : 2.9 Go" in sent[0][1] and f"waited {waited_minutes} min" in sent[0][1]


def test_an_ended_asker_is_never_woken_by_the_note_on_a_slow_spawn_and_is_told_once_it_works_again(monkeypatch):
    """A coordinator that spawned runs and ended, its memory group full: each waiting spawn's note once started a turn on it
    (`deliver_message` wakes an ended run). Nothing is sent and nothing marked told until it works; then it is told once."""
    sent: list[str] = []
    monkeypatch.setattr(spawn_line.messaging, "deliver_message", lambda run_id, message, **rest: (
        sent.append(run_id), spawn_line.messaging.Delivery(state="queued", text="q", run_id=run_id))[1])
    register_run("lead", pid=999999)
    reg.finish("lead", exit_code=0, first=0)
    assert not reg.get_run("lead").working()
    line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
    me, now = os.getpid(), time.time()
    spawn = Spawn(task="review the fix", cwd=".", agent="code-reviewer", parent_run_id="lead", session_id="s1")
    with line._places() as places:
        places.append(spawn_line.Place(run_id="held-run", asked_at=now - 3600, state="waiting", holder=me,
                                       holder_started=spawn_line.process_started(me), parent_run_id="lead", spawn=spawn,
                                       said="en pause : mémoire des agents à 103 % de leur plafond"))
    line.report_slow(now=now)
    line.report_slow(now=now + 30)
    assert sent == [] and not any(place.warned for place in line._places_seen())

    monkeypatch.setattr(reg.AgentRun, "working", lambda self: self.run_id == "lead")   # it works again
    line.report_slow(now=now + 60)
    line.report_slow(now=now + 90)
    assert sent == ["lead"]
