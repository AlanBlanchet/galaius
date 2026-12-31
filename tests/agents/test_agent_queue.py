"""Durable continuation queue tests against real child processes."""

import asyncio
import json
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from galaius_core import AgentRefused
from galaius_core import ASKED_BY_MAX, AgentMedia

from galaius import brief_hook
from galaius import editor_hook
from galaius import inbox_hook
from galaius.agents import messaging
from galaius.agents import agent_queue
from galaius.agents import run as agent_run
from galaius.agents import spawn_line
from galaius.agents import registry as reg
from galaius.agents.catalog.connection import CatalogAuthenticationError, CatalogConnectionError
from galaius.agents.policy import Policy
from galaius.agents.providers import PROJECT_SETTINGS_OFF, ClaudeCodeProvider, ClaudeTurnSettings
from galaius.agents.spawn_line import SpawnLine
from galaius.agents.turns import handback, held_card
from galaius.cli.commands.agents.runs import agents_work_for
from galaius.isolation.fence import FenceSpec
from galaius.machine.connection.runner import MachineRunner
from galaius.agents.catalog.relations import CARD_HEADING
from tests.support.agents import QueueProvider, said, setup_queue


@pytest.mark.parametrize(("working", "ahead", "mid_turn", "fenced", "reads_at"), [
    (False, False, True, False, "now"),         # between turns: a turn starts on it
    (False, True, True, False, "next_step"),    # a turn starts on the message ahead, which reads it after a tool call
    (True, False, True, False, "next_step"),    # the turn running reads it after its current tool call
    (True, False, True, True, "turn_end"),      # fenced: the hook cannot claim it from inside the fence
    (True, False, False, False, "turn_end"),    # a CLI that reads nothing mid-turn
])
def test_a_queued_message_says_when_its_agent_reads_it(monkeypatch, tmp_path, working, ahead, mid_turn, fenced, reads_at):
    provider = setup_queue(monkeypatch)
    provider.reads_mid_turn = mid_turn
    fence = FenceSpec(working_directory=tmp_path, levels={"work": "write"}, start=tmp_path / "work", state=tmp_path / "state") if fenced else None
    reg.save_run(reg.get_run("r1").model_copy(update={"pid": os.getpid() if working else 999999, "fence": fence}))
    if ahead:
        messaging.queue_message("r1", "first", sender="operator")
    assert messaging.queue_message("r1", "second", sender="operator").reads_at == reads_at


def test_ordered_items_run_once_in_real_subprocesses(monkeypatch):
    provider = setup_queue(monkeypatch)
    first = messaging.deliver_message("r1", "one", sender="operator")
    second = messaging.deliver_message("r1", "two", sender="operator")

    agent_queue.dispatch("r1")

    assert first.state == second.state == "queued"
    assert [item.state for item in agent_queue.items("r1")] == ["replied", "replied"]
    assert provider.messages == ["one", "two"]
    # A turn that started (here: already replied) is no refusal for the sender to report.
    assert messaging.wait_for_start(first, timeout=1) is None


@pytest.mark.parametrize("on", [True, False], ids=["continuing-on", "turned-off-before-its-turn"])
def test_messages_to_a_continued_editor_conversation_wait_in_its_queue_and_open_its_turns_in_order(monkeypatch, on):
    """2026-10-30 « stop placing hard rules »: a message to a continued editor conversation still answering was refused
    (« send this once it has finished »); it now waits in the run's queue (kept across a restart), each opening the next
    turn once the one before ended, his words as he wrote them; continuing turned off before its turn fails it with why,
    never left « sent »."""
    provider = setup_queue(monkeypatch)
    run = reg.get_run("r1")
    assert run is not None
    reg.save_run(run.model_copy(update={"agent": None, "provider_session_id": None, "pid": os.getpid()}))  # its first turn still answers, its session id unknown yet
    monkeypatch.setattr(MachineRunner, "load", lambda self: SimpleNamespace(continue_conversations=on))
    monkeypatch.setattr(MachineRunner, "editors", lambda self, current: ())   # his editor does not hold it open
    launch, environments = agent_run.launch_editor_turn, []

    def launched(*args, environment, **options):
        environments.append(environment)
        return launch(*args, environment=environment, **options)

    monkeypatch.setattr(agent_run, "launch_editor_turn", launched)
    # Its folder was placed from the web; the shared dispatcher's environment, its first caller's, never says so.
    marks = {PROJECT_SETTINGS_OFF: "1"}
    sent = [messaging.deliver_message("r1", text, sender=reg.PERSON_SENDER, turn=agent_queue.EditorTurn(marks=marks)) for text in ("second", "third")]
    assert [delivery.reads_at for delivery in sent] == ["turn_end", "turn_end"]
    reg.save_run(run.model_copy(update={"agent": None, "pid": 999999}))  # that turn ended

    agent_queue.dispatch("r1")

    items = agent_queue.items("r1")
    assert [item.state for item in items] == (["replied", "replied"] if on else ["failed", "failed"])
    assert provider.messages == (["second", "third"] if on else [])
    assert [environment.get(PROJECT_SETTINGS_OFF) for environment in environments] == (["1", "1"] if on else [])
    assert all("--continue on" in item.error for item in items) != on


def _held_editor(monkeypatch, provider, kept, *, keeps=True, why="this conversation is open in your editor on this computer"):
    """His editor holds every conversation asked about (or its CLI cannot say: `why`). The slow parts, that CLI and the
    install of the hook, are asked with the run's record lock free: another writer of that run gets it meanwhile."""
    def lock_is_free():
        taken = threading.Event()

        def write():
            with reg.record_lock("r1"):
                taken.set()
        threading.Thread(target=write, daemon=True).start()
        assert taken.wait(5), "the run's record lock was held while a program was asked"

    class Held:
        asked = []

        def refuse_open(self, session_id, besides=None):
            lock_is_free()
            self.asked.append((str(session_id), besides))
            raise AgentRefused("in_editor", why)

        def hooked(self):
            lock_is_free()
            if not keeps:
                raise AgentRefused("in_editor", "this computer cannot hand it your message there")

        def keep_as(self, run, text, message_id, *, who, own=""):
            kept.append((text, who, own))

    editor = Held()
    editor.provider = SimpleNamespace(name=provider.name)
    monkeypatch.setattr(MachineRunner, "editors", lambda self, current: (editor,))
    return editor


@pytest.mark.parametrize("why", ["this conversation is open in your editor on this computer", "this computer cannot tell whether your editor has it open"],
                         ids=["held", "cannot-say"])
def test_a_queued_turn_that_is_no_message_starts_nothing_beside_the_editor_holding_its_session(monkeypatch, why):
    """Second security read 2026-12-21: `galaius agents compact` on the run continuing his session resumed that session
    beside his open editor, only a message was checked. Whatever its kind, a queued turn of a conversation his editor
    holds (or may hold) starts no process: it fails with why, and nothing of it is kept for the editor."""
    provider = setup_queue(monkeypatch)
    provider.compact_prompt, session, kept = "/compact", str(uuid.uuid4()), []
    reg.save_run(reg.get_run("r1").model_copy(update={"session_id": "web-pc", "continues_session": session, "provider_session_id": session, "pid": 999999}))
    monkeypatch.setattr(MachineRunner, "load", lambda self: SimpleNamespace(continue_conversations=True))
    held = _held_editor(monkeypatch, provider, kept, why=why)
    monkeypatch.setattr(agent_run, "launch_continuation", lambda *args, **options: pytest.fail("a turn started beside the editor"))
    agent_queue.enqueue("r1", message_id="c1", sender=reg.PERSON_SENDER, turn=agent_queue.CompactionTurn())

    agent_queue.dispatch("r1")

    (item,) = agent_queue.items("r1")
    assert (item.state, item.error) == ("failed", why) and held.asked == [(session, None)]
    assert provider.messages == [] and kept == [] and reg.get_run("r1").status != "starting"


@pytest.mark.parametrize("keeps", [True, False], ids=["kept-for-the-editor", "cannot-be-kept"])
def test_a_queued_message_to_a_conversation_his_editor_holds_open_never_starts_a_turn_beside_it(monkeypatch, keeps):
    """Security read 2026-12-21: the held check stood only where the web's request arrives; a message queued for the run
    continuing his session (his own, sent while its turn answered; an agent's, a report) had its dispatcher resume that
    session beside the open editor. Held, no turn starts whoever wrote: each is kept for the editor's own process under
    its sender's heading (his words as his, an agent's as that agent's) and settled; where it cannot be kept it fails
    with why — still no turn."""
    provider = setup_queue(monkeypatch)
    run = reg.get_run("r1")
    assert run is not None
    session = str(uuid.uuid4())
    reg.save_run(run.model_copy(update={"agent": None, "session_id": "web-pc", "continues_session": session, "provider_session_id": session, "pid": 999999}))
    reg.register(run_id="child", pid=None, provider=provider.name, name="app-engineer", task="t", agent="tester", provider_session_id="child", session_id=session)
    monkeypatch.setattr(MachineRunner, "load", lambda self: SimpleNamespace(continue_conversations=True))
    kept = []
    held = _held_editor(monkeypatch, provider, kept, keeps=keeps)
    monkeypatch.setattr(agent_run, "launch_editor_turn", lambda *args, **options: pytest.fail("a turn started beside the editor"))
    assert messaging.deliver_message("r1", "from the web", sender=reg.PERSON_SENDER, turn=agent_queue.EditorTurn(typed=True)).state != "error"
    assert messaging.deliver_message("r1", "« Ship? » → yes", sender=reg.PERSON_SENDER, turn=agent_queue.EditorTurn(own="yes")).state != "error"
    assert messaging.deliver_message("r1", "shipped", sender="child", turn=agent_queue.MessageTurn(reports=("child",))).state != "error"

    agent_queue.dispatch("r1")

    items = agent_queue.items("r1")
    assert provider.messages == [] and held.asked == [(session, None)] * 3
    assert [item.state for item in items] == (["replied"] * 3 if keeps else ["failed"] * 3)
    assert "typed" not in agent_queue.EditorTurn().model_dump() and agent_queue.EditorTurn(typed=True).model_dump()["typed"] is True
    if keeps:
        # His only when the server said he typed it; what came through his account otherwise is passed on; an agent's is its own.
        assert kept[:2] == [("from the web", editor_hook.PERSON, ""), ("« Ship? » → yes", editor_hook.RELAYED, "yes")]
        assert kept[2][1] == editor_hook.AGENT and kept[2][0].endswith("shipped") and kept[2][0] != "shipped"
        assert all("kept for the conversation open in the editor" in item.error for item in items)
    else:
        assert kept == [] and all("cannot hand it" in item.error for item in items)


def test_what_the_run_is_owed_never_stands_under_his_heading_in_the_editor(monkeypatch):
    """Third security read 2026-12-21: a message he took back earlier had its note written over his next words, both handed to
    the open editor as typed by him. Handed there his words go alone; the note stays owed to the run's own next turn."""
    provider = setup_queue(monkeypatch)
    session, kept = str(uuid.uuid4()), []
    reg.save_run(reg.get_run("r1").model_copy(update={"agent": None, "session_id": "web-pc", "continues_session": session, "provider_session_id": session, "pid": 999999}))
    monkeypatch.setattr(MachineRunner, "load", lambda self: SimpleNamespace(continue_conversations=True))
    _held_editor(monkeypatch, provider, kept)
    owed = ["[Taken back: do not act on it]"]
    monkeypatch.setattr(agent_queue, "withdrawn_note_locked", lambda run_id: owed.pop() if owed else "")
    monkeypatch.setattr(agent_queue, "_FREED", {"r1"})
    assert messaging.deliver_message("r1", "from the web", sender=reg.PERSON_SENDER, turn=agent_queue.EditorTurn(typed=True)).state != "error"

    agent_queue.dispatch("r1")

    assert kept == [("from the web", editor_hook.PERSON, "")]
    assert len(owed) == 1 and agent_queue._FREED == {"r1"}   # still owed


def test_an_agents_report_to_a_continued_editor_conversation_opens_its_turn_with_its_folders_marks(monkeypatch):
    """2026-12-09: an agent spawned in the editor conversation he then continued from the web could not report to the copy
    (it names no role: a policed turn was refused). Its report opens one of the copy's turns, said by whom; its folder's
    marks read at that turn, never left out because the report came without them."""
    provider = setup_queue(monkeypatch)
    run = reg.get_run("r1")
    assert run is not None
    reg.save_run(run.model_copy(update={"agent": None, "session_id": "web-pc", "continues_session": "editor-a"}))
    reg.register(run_id="child", pid=None, provider=provider.name, name="app-engineer", task="t", agent="tester",
                 provider_session_id="child", session_id="editor-a")
    monkeypatch.setattr(MachineRunner, "load", lambda self: SimpleNamespace(continue_conversations=True))
    monkeypatch.setattr(MachineRunner, "folder_marks", lambda self, current, folder: {PROJECT_SETTINGS_OFF: "1"})
    monkeypatch.setattr(MachineRunner, "editors", lambda self, current: ())   # his editor does not hold it open
    launch, environments = agent_run.launch_editor_turn, []

    def launched(*args, environment, **options):
        environments.append(environment)
        return launch(*args, environment=environment, **options)

    monkeypatch.setattr(agent_run, "launch_editor_turn", launched)
    delivery = messaging.deliver_message("r1", "shipped", sender="child", turn=agent_queue.MessageTurn(reports=("child",)))
    assert delivery.state != "error", delivery.text

    agent_queue.dispatch("r1")

    assert [item.state for item in agent_queue.items("r1")] == ["replied"]
    assert provider.messages[-1].endswith("shipped") and provider.messages[-1] != "shipped"
    assert [environment.get(PROJECT_SETTINGS_OFF) for environment in environments] == ["1"]


def test_a_message_showing_an_image_keeps_it_records_it_and_hands_it_over(monkeypatch):
    provider = setup_queue(monkeypatch)
    png = AgentMedia.of(b"\x89PNG\r\n\x1a\n" + b"\0" * 16)
    names = reg.RunMedia.keep("r1", (png,))
    kept = reg.RunMedia.path("r1", png.name)

    messaging.deliver_message("r1", "", sender="operator", turn=agent_queue.MessageTurn(media=names))
    agent_queue.dispatch("r1")

    # His words exactly (none here) and the image's name on the run's transcript; its bytes in the run's media.
    assert [(event.text, event.media) for event in reg.read_messages("r1")] == [("", (png.name,))] and kept.read_bytes() == png.content
    # A turn started from its command line names the file; one read from stdin carries the image itself.
    assert provider.messages == [f"[Image jointe : {kept}]"]
    # Its stdin message: the context probe, then the user message whose blocks carry the image itself.
    said = [json.loads(line) for line in ClaudeCodeProvider().task_message("look", (kept,)).splitlines()]
    assert [line["type"] for line in said] == ["control_request", "user"]
    blocks = said[-1]["message"]["content"]
    assert blocks == [{"type": "text", "text": "look"}, {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": png.data}}]


def test_stop_cancels_queued_work_before_any_resume(monkeypatch):
    provider = setup_queue(monkeypatch)
    messaging.deliver_message("r1", "do not start", sender="operator")

    assert reg.stop("r1", by=None) is True
    agent_queue.dispatch("r1")

    assert provider.messages == []
    assert [item.state for item in agent_queue.items("r1")] == ["cancelled"]


def test_policy_is_resolved_again_when_dispatch_starts(monkeypatch):
    provider = setup_queue(monkeypatch)
    policies = iter([
        Policy(agents={"tester": "queued-model"}, providers={provider.name: True}),
        Policy(agents={"tester": "started-model"}, providers={provider.name: True}),
    ])
    monkeypatch.setattr(messaging, "load_policy", lambda: next(policies))
    messaging.deliver_message("r1", "fresh policy", sender="operator")

    agent_queue.dispatch("r1")

    run = reg.get_run("r1")
    assert run is not None and run.model == "started-model"


def test_a_turn_handed_over_on_another_revision_starts_on_it_and_the_run_stays_there(monkeypatch):
    """A spawn's task handed to an agent of the role started on another revision (`Spawn.hand_over`): the run is moved to
    the spawn's revision as that turn starts, under the run's lock, never before (another spawn's refused delivery
    cannot put it back meanwhile)."""
    from galaius_core import AgentRevisionRef

    setup_queue(monkeypatch)
    revision = AgentRevisionRef(id=uuid.UUID(int=1), revision=uuid.UUID(int=3))
    resolved = []

    def fresh_policy(run):
        resolved.append(run.agent_ref)
        raise agent_run.ModelUnavailable(sentence="stop at the launch")

    monkeypatch.setattr(agent_queue, "_fresh_policy", fresh_policy)
    messaging.deliver_message("r1", "the task", sender="operator", turn=agent_queue.MessageTurn(agent_ref=revision))
    assert reg.get_run("r1").agent_ref is None and agent_queue.items("r1")[0].turn.agent_ref == revision

    agent_queue.dispatch("r1")

    assert resolved == [revision] and reg.get_run("r1").agent_ref == revision


@pytest.mark.parametrize("fyi", [False, True])
def test_only_a_message_that_asks_lists_its_sender_among_the_runs_its_recipient_works_for(monkeypatch, fyi):
    """A one-way note (`--fyi`: a report, an ack) leaves its sender out of `asked_by`: never woken by the recipient's turns."""
    setup_queue(monkeypatch)
    reporter = str(uuid.UUID(int=2))  # only a run of this PC (a UUID with a record) is listed
    reg.register(run_id=reporter, pid=999998, provider="claude", name="reporter", task="t", agent="tester")

    messaging.deliver_message("r1", "row H live", sender=reporter, turn=agent_queue.MessageTurn(fyi=fyi))

    assert reg.get_run("r1").asked_by == (() if fyi else (reporter,))
    assert [event.fyi for event in reg.read_messages("r1")] == [fyi]
    # Acted on once queued, never written: a dispatcher of an older galaius reads the item (2026-10-17: one could not).
    assert [{"fyi", "reports"} & set(raw["turn"]) for raw in json.loads(agent_queue.path("r1").read_text())["items"]] == [set()]


def test_failed_resume_records_bounded_redacted_stderr(monkeypatch):
    provider = QueueProvider(
        "import sys; sys.stderr.write('api_key=test-secret-value\\n'); sys.exit(7)"
    )
    setup_queue(monkeypatch, provider)
    delivery = messaging.deliver_message("r1", "fail", sender="operator")

    agent_queue.dispatch("r1")
    item = agent_queue.items("r1")[0]

    assert delivery.state == "queued"
    assert item.state == "failed" and "7" in item.error
    assert "test-secret-value" not in reg.read_stderr("r1")
    # The RUN failed too, saying why — not only its queue item (the web reads the run).
    run = reg.get_run("r1")
    assert run is not None and run.status == "failed" and "exited 7" in run.last
    assert "test-secret-value" not in run.last
    assert reg.read_events("r1")[-1].kind == "error"
    assert "exited 7" in (messaging.wait_for_start(delivery, timeout=1) or "")


def _listed(run_id: str) -> str:
    return next(item for item in reg.list_runs() if item.run_id == run_id).status


def _dispatched_here(run_id: str) -> None:
    """Record this test process as the run's live dispatcher, as `ensure_dispatcher_locked` records the PC's hub."""
    from galaius.host.processes import process_started
    with reg.record_lock(run_id):
        agent_queue._set_dispatcher_locked(run_id, os.getpid(), "test-hub", process_started(os.getpid()))


@pytest.mark.parametrize(("error", "tries"), [
    (RuntimeError("the provider CLI could not be started: Resource temporarily unavailable"), 3),  # passing: tried 3 times
    (agent_run.NoModel(sentence="no model the claude CLIs can run clears it"), 1),   # its person is told
    (agent_run.ModelUnavailable(sentence="catalog access refused (HTTP 401); cached access is disabled"), 1),  # waiting changes nothing
], ids=["passing", "no model", "permanent"])
def test_a_resume_the_dispatcher_cannot_start_fails_the_run_once_after_its_last_try(monkeypatch, error, tries):
    """A message to an ENDED run used to be accepted while the dispatcher's policy / catalog / provider step failed in
    silence (the run stayed done), then failed the run at the FIRST refusal (owner 2026-10-26: « i should have no buttons
    to press and it sohuld simply work »). This PC now tries again by itself, the run reading at work through every try;
    it fails, once, with the reason the sender hears, only after its last try — at once for a refusal waiting cannot change."""
    setup_queue(monkeypatch)
    seen: list[str] = []

    def refused(run):
        seen.append(_listed("r1"))
        raise error

    monkeypatch.setattr(agent_queue, "_fresh_policy", refused)
    delivery = messaging.deliver_message("r1", "wake up", sender="operator")
    _dispatched_here("r1")

    agent_queue.dispatch("r1")

    assert seen == ["starting"] * tries
    run = reg.get_run("r1")
    assert run is not None and run.status == "failed" and run.exit_code == 1
    assert run.last == f"resume refused: {error}"
    assert ("r1" in held_card._read(reg.shared_state_seen(held_card.STATE)).refused) == isinstance(error, agent_run.NoModel)
    assert [event.text for event in reg.read_events("r1") if event.kind == "error"] == [run.last]
    assert agent_queue.items("r1")[0].state == "failed"
    assert str(error) in (messaging.wait_for_start(delivery, timeout=1) or "")
    # The failure is the run's own now: a later list read (`_derive`) keeps it failed.
    assert _listed("r1") == "failed"


def test_a_resume_that_could_not_start_twice_starts_on_its_third_try_and_the_run_never_fails(monkeypatch):
    """Two refused starts, then one that starts: ONE turn, the message replied, the run never read failed or ended in
    between — at work from the message on (`starting`), through both pauses."""
    provider = setup_queue(monkeypatch)
    fresh, seen = agent_queue._fresh_policy, []

    def flaky(run):
        seen.append(_listed("r1"))
        if len(seen) < 3:
            raise OSError("fork: Resource temporarily unavailable")
        return fresh(run)

    monkeypatch.setattr(agent_queue, "_fresh_policy", flaky)
    messaging.deliver_message("r1", "wake up", sender="operator")
    _dispatched_here("r1")

    agent_queue.dispatch("r1")

    assert seen == ["starting"] * 3 and provider.messages == ["wake up"]
    (item,) = agent_queue.items("r1")
    assert (item.state, item.attempts, item.not_before) == ("replied", 2, None)
    assert not [event for event in reg.read_events("r1") if event.kind == "error"]
    assert _listed("r1") == "done"


#: How long a child that imports galaius cold may take before the test calls it hung.
CHILD_SECONDS = 60

def test_separate_process_enqueue_calls_are_serialized(monkeypatch, tmp_path):
    setup_queue(monkeypatch)
    script = (
        "import sys; "
        "from galaius.agents import agent_queue; "
        "item=agent_queue.enqueue('r1', message_id=sys.argv[1], sender='operator'); "
        "raise SystemExit(0 if item else 1)"
    )
    children = [
        subprocess.Popen([
            sys.executable, "-c", script, message_id,
        ], env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
        )
        for message_id in ("message-a", "message-b")
    ]
    # A bound on a hang, not on speed: each child imports galaius cold (6.6 s at load 22 on a 12-core PC, 2026-12-08).
    assert [child.wait(timeout=CHILD_SECONDS) for child in children] == [0, 0]
    assert {item.message_id for item in agent_queue.items("r1")} == {"message-a", "message-b"}


def _cut_mid_delivery(monkeypatch, raw_lines: list[dict]):
    """Two messages queued, the first claimed (its turn started), the PC's process cut before any end was recorded: the queue's
    state after a power-off. `raw_lines`: what the vendor's stream held of that turn by then."""
    provider = setup_queue(monkeypatch)
    first_id = reg.record_message_event(from_run="operator", to_run="r1", text="send once")
    second_id = reg.record_message_event(from_run="operator", to_run="r1", text="send twice")
    assert first_id and second_id
    assert agent_queue.enqueue("r1", message_id=first_id, sender="operator")
    assert agent_queue.enqueue("r1", message_id=second_id, sender="operator")
    with reg.record_lock("r1"):
        item = agent_queue.claim_next_locked("r1")
    assert item is not None and item.raw_index is not None and item.attempt_token
    if raw_lines:
        reg.raw_events_path("r1").write_text("\n".join(json.dumps(line) for line in raw_lines) + "\n")
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        assert reg.begin_turn("r1", pid=child.pid) is not None
        child.kill()
        assert child.wait(timeout=10) is not None
        agent_queue.dispatch("r1")
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=10)
    return provider


def test_a_turn_cut_before_it_answered_or_acted_is_sent_again_once(monkeypatch):
    """Owner 2026-11-23: messages cut by a power-off read « uncertain … resend explicitly » and were never tried again: delivered once
    or reported, never left."""
    provider = _cut_mid_delivery(monkeypatch, [])
    assert sorted(provider.messages) == ["send once", "send twice"]   # each reached its agent exactly once
    assert [item.state for item in agent_queue.items("r1")] == ["replied", "replied"]


def test_a_turn_cut_after_it_acted_is_never_replayed(monkeypatch):
    """Its tool calls would run twice: it was taken (replied), the run's own resume continues it."""
    provider = _cut_mid_delivery(monkeypatch, [
        {"type": "assistant", "session_id": "vendor", "message": {"content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}}]}}])
    first = agent_queue.items("r1")[0]
    assert first.state == "replied" and "resume continues it" in first.error
    assert provider.messages == ["send twice"]


def test_recovery_accepts_only_a_completed_raw_turn_after_its_anchor(monkeypatch):
    provider = setup_queue(monkeypatch)
    message_id = reg.record_message_event(
        from_run="operator", to_run="r1", text="already completed",
    )
    assert message_id
    assert agent_queue.enqueue("r1", message_id=message_id, sender="operator")
    with reg.record_lock("r1"):
        item = agent_queue.claim_next_locked("r1")
    assert item is not None and item.raw_index == 0
    reg.raw_events_path("r1").write_text("\n".join([
        json.dumps({
            "type": "assistant", "session_id": "vendor",
            "message": {"content": [{"type": "text", "text": "reply"}]},
        }),
        json.dumps({"type": "result", "is_error": False, "session_id": "vendor"}),
    ]) + "\n")

    agent_queue.dispatch("r1")

    assert agent_queue.items("r1")[0].state == "replied"
    assert provider.messages == []


def test_crash_after_queue_intent_leaves_recoverable_bounded_failure(monkeypatch):
    provider = setup_queue(monkeypatch)
    script = """
import os
from galaius.agents import messaging, registry
from galaius.agents.catalog.connection import CatalogAuthenticationError, CatalogConnectionError
from galaius.agents.policy import Policy
from tests.support.agents import ScriptedProvider

class Provider(ScriptedProvider):
    name = "queue-fake"
    can_resume = True

    def valid_definition(self, agent):
        return True

messaging.provider_for = lambda _: Provider()
messaging.load_policy = lambda: Policy(
    agents={"tester": "queue-model"}, providers={"queue-fake": True},
)
registry.record_message_event_locked = lambda **kwargs: os._exit(17)
messaging.deliver_message("r1", "crashed intent", sender="operator")
os._exit(19)
"""
    child = subprocess.Popen([
        sys.executable, "-c", script,
    ], env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)})
    assert child.wait(timeout=CHILD_SECONDS) == 17

    assert agent_queue.items("r1")[0].state == "pending"
    agent_queue.dispatch("r1")

    item = agent_queue.items("r1")[0]
    assert item.state == "failed" and "message transcript entry is missing" in item.error
    assert provider.messages == []


def test_wait_for_reply_recovers_a_crashed_dispatcher_with_bounded_error(monkeypatch):
    setup_queue(monkeypatch)
    delivery = messaging.deliver_message("r1", "wait for me", sender="operator")
    crasher = subprocess.Popen([sys.executable, "-c", "import os; os._exit(17)"])
    assert crasher.wait(timeout=10) == 17
    state = agent_queue._state("r1")
    state.update(dispatcher_pid=crasher.pid, dispatcher_token="crashed-token")
    agent_queue._write_state("r1", state)
    monkeypatch.setattr(
        agent_queue, "ensure_dispatcher",
        lambda run_id: (_ for _ in ()).throw(OSError("dispatcher crashed")),
    )

    reply = asyncio.run(messaging.wait_for_reply(delivery))

    assert delivery.state == "error" and "dispatcher recovery failed" in reply
    assert agent_queue.items("r1")[0].state == "failed"


def test_wait_for_item_does_not_timeout_a_healthy_slow_dispatcher(monkeypatch):
    setup_queue(monkeypatch)
    delivery = messaging.deliver_message("r1", "slow provider", sender="operator")
    state = agent_queue._state("r1")
    state.update(dispatcher_pid=123, dispatcher_token="healthy-token")
    agent_queue._write_state("r1", state)
    monkeypatch.setattr(agent_queue, "_dispatcher_matches", lambda *args: True)
    monkeypatch.setattr(agent_queue, "_DISPATCHER_RECOVERY_TIMEOUT", 0.01)

    async def finish_after_timeout_boundary():
        await asyncio.sleep(0.05)
        agent_queue.mark("r1", delivery.queue_id, "replied")

    async def wait_and_finish():
        waiter = asyncio.create_task(
            agent_queue.wait_for_item("r1", delivery.queue_id)
        )
        await finish_after_timeout_boundary()
        return await waiter

    item = asyncio.run(wait_and_finish())

    assert item is not None and item.state == "replied"


def _stream(*lines: dict, code: int = 0) -> str:
    """A resumed turn's child: `lines` on its stream, then exit `code`."""
    return "import json, sys\n" + "".join(f"print(json.dumps({line!r}), flush=True)\n" for line in lines) + f"sys.exit({code})\n"


_TEXT = {"type": "assistant", "session_id": "vendor", "message": {"content": [{"type": "text", "text": "reply"}]}}
_DONE = {"type": "result", "subtype": "success", "is_error": False, "session_id": "vendor"}
_LIMIT = "You've hit your session limit · resets 11pm (Europe/Paris)"
#: How resumed turns ended in this PC's queue files (2026-10-13..20), and what their message reads once settled.
ATTEMPTS = {
    # 32 « resumed provider exited 1 » with nothing said, 7 of them before any result: tried again, three tries in all.
    "died saying nothing, then replied": ([_stream(code=1), _stream(_TEXT, _DONE)], "replied", 2),
    "died twice, then replied": ([_stream(code=1), _stream(code=1), _stream(_TEXT, _DONE)], "replied", 3),
    "died three times": ([_stream(code=1)] * 3, "failed", 3),
    # Died after it acted: sent again, its tool calls (a commit, a message) would run twice.
    "acted, then died": ([_stream({"type": "assistant", "session_id": "vendor", "message": {"content": [
        {"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {"command": "git commit -m x"}}]}}, code=1)], "failed", 1),
    # ~8 answered, then the CLI exited 1: the answer stands.
    "replied, then exited 1": ([_stream(_TEXT, _DONE, code=1)], "replied", 1),
    # 43 « resumed turn completed without a reply »: the turn ended done, its work is the answer.
    "ended done without text": ([_stream(_DONE)], "replied", 1),
}


@pytest.mark.parametrize(("streams", "state", "launched"), ATTEMPTS.values(), ids=ATTEMPTS.keys())
def test_a_message_is_sent_once_more_only_when_its_turn_died_before_answering(monkeypatch, streams, state, launched):
    scripts = iter(streams)

    class Provider(QueueProvider):
        def resume_command(self, session_id, message, **kwargs):
            self.messages.append(said(message))
            return [sys.executable, "-c", next(scripts)]

    provider = setup_queue(monkeypatch, Provider())
    delivery = messaging.deliver_message("r1", "do it", sender="operator")
    _dispatched_here("r1")
    between, hand_on = [], agent_queue._hand_on_locked
    monkeypatch.setattr(agent_queue, "_hand_on_locked", lambda run_id: between.append(_listed(run_id)) or hand_on(run_id))
    agent_queue.dispatch("r1")

    [item] = agent_queue.items("r1")
    assert (item.state, len(provider.messages)) == (state, launched), item.error
    assert item.attempts == launched - 1 and delivery.state == "queued"
    # At work between tries, never failed before the last one; how the last one ended is the run's.
    assert between == ["starting"] * (launched - 1)
    assert _listed("r1") != "starting" and (state != "failed" or _listed("r1") == "failed")


_POOL_LIMIT = "You've reached your Opus limit. Switch to another model to continue."
_LIMITED = _stream({"type": "assistant", "session_id": "vendor", "message": {"model": "<synthetic>", "content": [{"type": "text", "text": _POOL_LIMIT}]}},
                   {**_DONE, "is_error": True, "result": _POOL_LIMIT}, code=1)


def _two_models(monkeypatch):
    """The role's table: two rows of the one program (`queue-model`, then `queue-lower`)."""
    monkeypatch.setattr(agent_run, "rank_candidates", lambda rule, env, *, providers, weights="", role=None, among=None, effort=None: tuple(
        reg.LaunchCandidate(provider="queue-fake", model=name, rank=index) for index, name in enumerate(("queue-model", "queue-lower"))))


@pytest.mark.parametrize(("streams", "state", "launched"), [
    pytest.param([_LIMITED, _stream(_TEXT, _DONE)], "replied", 2, id="refused by a limit, the same turn runs again at once on the next row and replies"),
    pytest.param([_LIMITED, _LIMITED, _LIMITED], "failed", 2, id="refused on every row of the table: failed once none can run, never asked a shut row again"),
])
def test_a_turn_a_provider_limit_refused_is_sent_again_at_once_never_failed_or_parked(monkeypatch, streams, state, launched):
    """Owner 2026-11-20: « We should NEVER stop the user request and instead use a fallback ». A refusal before the turn
    answered or acted benches the model it refused (`quota.remember`: until the vendor's stated reset) and re-dispatches the
    SAME item, whose model is chosen anew by the walk; once no row of the table can run it fails, saying what the vendor said."""
    _two_models(monkeypatch)
    scripts = iter(streams)

    class Provider(QueueProvider):
        def resume_command(self, session_id, message, **kwargs):
            self.messages.append(said(message))
            return [sys.executable, "-c", next(scripts)]

    provider = setup_queue(monkeypatch, Provider())
    messaging.deliver_message("r1", "do it", sender="operator")
    agent_queue.dispatch("r1")

    [item] = agent_queue.items("r1")
    assert (item.state, len(provider.messages)) == (state, launched), item.error
    assert item.fallbacks == launched - 1 and item.attempts == 0
    # The record says which model's pool refused the turn (the first one, whatever the later fall-backs), for every reader of it.
    fell = reg.get_run("r1").fell_back_from
    assert fell is not None and fell.pool == "opus" and fell.model == "queue-model"


def test_the_next_message_a_run_takes_clears_the_last_turns_fall_back(monkeypatch):
    """`fell_back_from` is the latest turn's: a message that arrives afterwards starts a turn that was refused by nothing yet."""
    class Provider(QueueProvider):
        def resume_command(self, session_id, message, **kwargs):
            self.messages.append(said(message))
            return [sys.executable, "-c", next(scripts)]

    scripts = iter([_LIMITED, _stream(_TEXT, _DONE), _stream(_TEXT, _DONE)])
    setup_queue(monkeypatch, Provider())
    _two_models(monkeypatch)
    messaging.deliver_message("r1", "do it", sender="operator")
    agent_queue.dispatch("r1")
    assert reg.get_run("r1").fell_back_from is not None
    messaging.deliver_message("r1", "and then", sender="operator")
    assert reg.get_run("r1").fell_back_from is None


def test_a_failed_resume_records_the_providers_own_last_words(monkeypatch):
    """« resumed provider exited 1 » alone, 25 items of it, while the turns themselves ended « Prompt is too long ·
    automatic compaction failed » — a page reading the number said the tool had stopped at once saying nothing
    (product-critic 2026-10-23). The item now carries what the provider said LAST; its stderr only when it said
    nothing at all, and nothing written for a program ever (`readable`)."""
    words = "Prompt is too long \u00b7 automatic compaction failed"
    script = "import sys\nsys.stderr.write('api_key=test-secret-value\\n')\n" + _stream({**_DONE, "is_error": True, "result": words}, code=1)

    class Provider(QueueProvider):
        def resume_command(self, session_id, message, **kwargs):
            self.messages.append(said(message))
            return [sys.executable, "-c", script]

    setup_queue(monkeypatch, Provider())
    messaging.deliver_message("r1", "continue", sender="operator")
    agent_queue.dispatch("r1")

    [item] = agent_queue.items("r1")
    assert item.state == "failed"
    assert item.error == f"resumed provider exited 1: {words}"
    assert "test-secret-value" not in item.error


def test_a_resume_that_died_saying_nothing_still_records_its_stderr(monkeypatch):
    """The fallback the words above do not replace: a child that wrote no event of its own."""
    class Provider(QueueProvider):
        def resume_command(self, session_id, message, **kwargs):
            self.messages.append(said(message))
            return [sys.executable, "-c", "import sys; sys.stderr.write('claude: command not found\\n'); sys.exit(127)"]

    setup_queue(monkeypatch, Provider())
    messaging.deliver_message("r1", "continue", sender="operator")
    agent_queue.dispatch("r1")

    [item] = agent_queue.items("r1")
    assert item.state == "failed" and item.error.startswith("resumed provider exited 127: claude: command not found")


def test_two_runs_queued_at_once_are_drained_by_one_dispatcher_process(monkeypatch, request):
    """Each message hands its run to the PC's one dispatcher (started once), which drains every run handed to it, each
    in a thread of its own, then ends once nothing is left. The Python one: the native one's own test is `turns/test_native_hub.py`."""
    monkeypatch.setenv("GALAIUS_FRONT", "off")
    ensure = agent_queue.ensure_dispatcher_locked
    provider = setup_queue(monkeypatch)
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", ensure)
    monkeypatch.setattr(agent_queue, "HUB_IDLE_SECONDS", 0.2)
    reg.register(run_id="r2", pid=999999, provider=provider.name, name="other", task="t", agent="tester", provider_session_id="vendor-2")
    started, stand_ins, how = [], [], []
    monkeypatch.setattr(reg, "start_participant", lambda *argv, **kwargs: started.append(argv) or how.append(kwargs) or stand_ins.append(
        subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])) or stand_ins[-1])
    request.addfinalizer(lambda: [process.kill() for process in stand_ins])
    monkeypatch.setenv("GALAIUS_RUN_ID", "r9")   # started by a run's message: it serves every run, never as that one

    deliveries = [messaging.deliver_message(run_id, f"for {run_id}", sender="operator") for run_id in ("r1", "r2")]
    [(module, verb, token)] = started
    hub = {agent_queue._state(run_id)["dispatcher_pid"] for run_id in ("r1", "r2")}
    assert (module, verb, len(hub)) == ("galaius.agents.agent_queue", "--serve", 1)
    assert how[0]["contain"] and how[0]["shared"] and "GALAIUS_RUN_ID" not in how[0]["environment"]

    drained = []
    real_dispatch = agent_queue.dispatch
    monkeypatch.setattr(agent_queue, "dispatch", lambda run_id, own=None: drained.append((run_id, os.getpid())) or real_dispatch(run_id, own))
    agent_queue.serve(token)

    assert all(delivery.state == "queued" for delivery in deliveries)
    assert sorted(drained) == [("r1", os.getpid()), ("r2", os.getpid())]
    assert [item.state for run_id in ("r1", "r2") for item in agent_queue.items(run_id)] == ["replied", "replied"]
    assert not any(agent_queue._state(run_id)["dispatcher_pid"] for run_id in ("r1", "r2")) and agent_queue._hub_change(lambda hubs: hubs) == agent_queue.Hubs()


@pytest.mark.skipif(sys.platform != "linux", reason="the native program is used on Linux")
@pytest.mark.parametrize(("switch", "failed", "native"), [("true", None, True), ("true", 0.0, False), ("false", None, False)])
def test_a_python_dispatcher_becomes_the_native_one_only_where_every_run_goes_there(monkeypatch, tmp_path, switch, failed, native):
    """The dispatcher's own process, `--serve TOKEN`: one an older galaius starts takes the native one's place, never one set aside."""
    home = Path.home() / "agents"
    front = home / "galaius-front"
    home.mkdir(parents=True, exist_ok=True)
    front.write_text('#!/bin/sh\nif [ $# = 2 ]; then echo "usage: $1 $2 TOKEN" >&2; exit 2; fi\necho native "$1" "$2" "$3"\n')
    front.chmod(0o755)
    monkeypatch.setenv("GALAIUS_AGENTS_DIR", str(home))
    monkeypatch.setenv("GALAIUS_AGENT_NATIVE_DISPATCHER", switch)
    agent_queue._hub_change(lambda hubs: hubs.model_copy(update={"native_failed": None if failed is None else time.time() - failed}))
    code = ("import sys\nfrom galaius.agents import agent_queue, spawn_line\n"
            f"spawn_line.native_program = lambda: {str(front)!r}\nagent_queue.serve = lambda *_: print('python')\nagent_queue.main()")
    said = subprocess.run([sys.executable, "-P", "-c", code, "--serve", "token"], capture_output=True, text=True, env=dict(os.environ), timeout=120)
    assert said.stdout.split()[:4] == (["native", "hub", "serve", "token"] if native else ["python"]), said.stderr[-1500:]


@pytest.mark.skipif(sys.platform != "linux", reason="the native program is used on Linux")
def test_only_the_runs_named_go_to_the_native_dispatcher_and_all_to_the_python_one_once_it_died(monkeypatch, request, tmp_path):
    """`native_for`: one project tries the native one beside the Python one every other run keeps; one that dies with runs in hand is not
    started again meanwhile (`NATIVE_ASIDE_SECONDS`)."""
    ensure, project = agent_queue.ensure_dispatcher_locked, tmp_path / "one"
    provider = setup_queue(monkeypatch)
    for run_id, cwd in (("there", project / "below"), ("there2", project), ("else", tmp_path / "one-more"), ("named", tmp_path)):
        cwd.mkdir(parents=True, exist_ok=True)
        reg.register(run_id=run_id, pid=999999, provider=provider.name, name=run_id, task="t", agent="tester", cwd=str(cwd))
    monkeypatch.setenv("GALAIUS_NATIVE_FOR", f"{project}, named")
    monkeypatch.setattr("galaius.agents.spawn_line.native_program", lambda: "/a/front")
    monkeypatch.setattr(agent_queue, "answers", lambda *_: True)
    kinds: dict[int, str] = {}
    processes: list[subprocess.Popen] = []

    def start(token, native, **_):
        processes.append(subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]))
        kinds[processes[-1].pid] = kind = "python" if native is None else "native"
        return kind, processes[-1]

    def through(run_id: str) -> str:
        with reg.record_lock(run_id):
            return kinds[ensure(run_id)]

    monkeypatch.setattr(agent_queue, "_start_hub", start)
    request.addfinalizer(lambda: [process.kill() for process in processes])
    assert [through(run_id) for run_id in ("there", "else", "named", "r1", "there2")] == ["native", "python", "native", "python", "native"]
    assert len(processes) == 2, "one of each, side by side"
    assert agent_queue.lost_hub() is None

    native = next(process for process in processes if kinds[process.pid] == "native")
    native.kill()
    native.wait()
    assert agent_queue.lost_hub() is not None, "its runs are swept at the next look"
    assert (through("there"), through("else"), len(processes)) == ("python", "python", 2), "the Python one that serves takes them"
    agent_queue._hub_change(lambda hubs: hubs.model_copy(update={"native_failed": time.time() - agent_queue.NATIVE_ASIDE_SECONDS}))
    assert through("named") == "native"
    monkeypatch.setenv("GALAIUS_NATIVE_FOR", "")
    with reg.record_lock("there2"):
        agent_queue._set_dispatcher_locked("there2", None)
    assert (through("named"), through("there2")) == ("native", "python"), "what it has goes on there, what comes next does not"


def test_a_run_its_dispatcher_drained_never_keeps_a_place_in_the_line(monkeypatch):
    """2026-10-21: a deployer run whose queued turn was cancelled while it waited for a place kept that place, first in
    line, held by the PC's dispatcher (which lives on): every resumed turn on the PC waited behind it, 2 places of 6 taken."""
    from galaius.agents.spawn_line import Place, Spawn, SpawnLine
    from galaius.host.processes import process_started

    setup_queue(monkeypatch)
    line = SpawnLine.here()
    held = {"asked_at": time.time(), "state": "waiting", "holder": os.getpid(), "holder_started": process_started(os.getpid())}
    with line._places() as places:
        places.append(Place(run_id="r1", **held))
        places.append(Place(run_id="r1-spawn", spawn=Spawn(task="t", cwd="."), **held))   # a spawn waiting: never the drain's
    messaging.deliver_message("r1", "never read", sender="operator")
    agent_queue.cancel_pending_locked("r1")

    agent_queue.dispatch("r1")

    agent_queue.dispatch("r1-spawn")
    with line._places() as places:
        assert [place.run_id for place in places] == ["r1-spawn"]


def test_full_queue_refuses_before_recording_transcript_message(monkeypatch):
    monkeypatch.setattr(agent_queue, "MAX_PENDING", 1)
    setup_queue(monkeypatch)
    first = messaging.deliver_message("r1", "first", sender="operator")
    before = reg.messages_path("r1").read_bytes()

    second = messaging.deliver_message("r1", "second", sender="operator")

    assert first.state == "queued"
    assert second.state == "error" and "queue is full" in second.text
    assert reg.messages_path("r1").read_bytes() == before


def test_corrupt_queue_bytes_are_reported_and_preserved(monkeypatch):
    setup_queue(monkeypatch)
    queue_path = agent_queue.path("r1")
    queue_path.write_bytes(b"{not-json")

    with pytest.raises(agent_queue.CorruptQueueStateError, match="corrupt"):
        agent_queue.items("r1")

    assert queue_path.read_bytes() == b"{not-json"


#: Items this galaius cannot read: written by a newer one (a field or kind it does not know yet: an older client met
#: `MessageTurn.limit` so), or damaged. Each stays in the file as written; the rest of the queue still works.
UNREADABLE = {
    "newer turn field": {"kind": "message", "media": [], "added_later": 64000},
    "newer turn kind": {"kind": "added-later"},
    "damaged turn": "message",
}


@pytest.mark.parametrize("turn", UNREADABLE.values(), ids=UNREADABLE.keys())
def test_an_item_this_galaius_cannot_read_stays_as_written_and_the_rest_is_delivered(monkeypatch, turn):
    provider = setup_queue(monkeypatch)
    unreadable = {"id": "newer", "message_id": "handback-1.000000", "sender": "operator", "turn": turn, "state": "pending", "enqueued_at": 1.0}
    agent_queue.path("r1").write_text(json.dumps({"version": 1, "items": [unreadable], "dispatcher_pid": None}))

    sent = messaging.deliver_message("r1", "still delivered", sender="operator")
    agent_queue.dispatch("r1")
    repeat = messaging.deliver_message("r1", "never twice", sender="operator", message_id="handback-1.000000")

    assert reg.stop("r1", by=None) is True

    assert sent.state == "queued" and provider.messages == ["still delivered"]
    assert [item.state for item in agent_queue.items("r1")] == ["replied"]
    # Queued once, by the galaius that wrote it: never twice, never an error.
    assert (repeat.state, repeat.queue_id, repeat.repeated) == ("queued", None, True)
    assert json.loads(agent_queue.path("r1").read_text())["items"][0] == unreadable


def test_reused_dispatcher_pid_does_not_stall_on_unrelated_process(monkeypatch):
    reg.register(
        run_id="r1", pid=None, provider="claude", name="worker", task="t",
        agent="tester", provider_session_id="vendor",
    )
    unrelated = subprocess.Popen([
        sys.executable, "-c", "import time; time.sleep(30)", "unrelated-token",
    ])
    try:
        agent_queue._write_state("r1", {
            "version": 1, "items": [], "dispatcher_pid": unrelated.pid,
            "dispatcher_token": "queue-token",
        })
        started = {}

        class _Started:
            pid = 424242

        def fake_popen(argv, **kwargs):
            started["argv"] = argv
            return _Started()

        monkeypatch.setattr(subprocess, "Popen", fake_popen)
        assert agent_queue.ensure_dispatcher_locked("r1") == 424242
        assert started["argv"][-1] != "queue-token"
        assert agent_queue._state("r1")["dispatcher_pid"] == 424242
    finally:
        if unrelated.poll() is None:
            unrelated.kill()
            unrelated.wait(timeout=10)


def test_a_dispatcher_is_trusted_only_while_the_recorded_process_lives():
    """Its pid + start time name one process on Linux and Windows alike: a live dispatcher is never
    doubled, and a pid reused by a later process (another start time) or a dead one is not it."""
    from galaius.host.processes import process_started

    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        started = process_started(child.pid)
        assert started is not None
        recorded = {"dispatcher_pid": child.pid, "dispatcher_token": "queue-token", "dispatcher_started": started}
        assert agent_queue._dispatcher_matches(recorded)
        assert not agent_queue._dispatcher_matches({**recorded, "dispatcher_started": started + 1})
        assert not agent_queue._dispatcher_matches({**recorded, "dispatcher_token": None})
    finally:
        child.kill()
        child.wait(timeout=10)
    assert not agent_queue._dispatcher_matches(recorded)


def test_every_agent_turn_runs_under_galaius_settings_and_gets_its_task_back_after_a_compaction(monkeypatch, tmp_path):
    """First turn and resumed turn alike: the role's compaction point and Bash output as `--settings` (which beat
    the user's own on 2.1.288), and a `SessionStart` hook that hands a compacted conversation its recorded task back
    (cut, saying so, past `LIMIT`) with the launch note saying what it is; a session that merely starts or resumes gets nothing. An editor conversation's
    turn carries of it only the hook that hands it what is sent while it works: the owner's own settings apply. A fenced run gets no brief: its record is out of reach there;
    an unreadable record says so and fails the hook, which the CLI records and goes past."""
    monkeypatch.setattr(reg, "active_interpreter", lambda: sys.executable)
    task = "- fix the footer"
    reg.register(run_id="r3", pid=os.getpid(), provider="claude", name="worker", task=task, agent="tester")
    provider = ClaudeCodeProvider()
    turn = agent_run.AheadLaunch.turn_arguments(provider, "r3", None, role="tester")
    first = provider.command("t", cwd=str(tmp_path), model=None, mcp_config=None, run_id="r3", **turn)
    resumed = provider.resume_command("r3", "go on", **turn)
    settings = [json.loads(argv[argv.index("--settings") + 1]) for argv in (first, resumed)]
    assert settings[0] == settings[1] and settings[0]["bashOutputMaxChars"] == 15_000
    assert f"\n{brief_hook.HEADING}\n" in first[first.index("--append-system-prompt") + 1]
    [[hook]] = [entry["hooks"] for entry in settings[0]["hooks"]["SessionStart"] if entry["matcher"] == "compact"]

    def session_start(source: str, check: bool = True) -> subprocess.CompletedProcess:
        return subprocess.run(hook["command"], shell=True, input=json.dumps({"hook_event_name": "SessionStart", "source": source}),
                              capture_output=True, text=True, check=check, cwd=tmp_path)

    said = json.loads(session_start("compact").stdout)["hookSpecificOutput"]
    assert (said["hookEventName"], said["additionalContext"]) == ("SessionStart", f"{brief_hook.HEADING}\n\n{task}")
    assert brief_hook.brief("x" * (brief_hook.LIMIT + 5)).endswith(f"after {brief_hook.LIMIT} of its {brief_hook.LIMIT + 5} characters.]")
    assert session_start("resume").stdout == session_start("startup").stdout == ""
    reg._record_path("r3").unlink()
    lost = session_start("compact", check=False)
    assert (lost.returncode, lost.stdout) == (1, "") and "unreadable" in lost.stderr
    fence = FenceSpec(working_directory=tmp_path, levels={"work": "write"}, start=tmp_path, state=tmp_path / "state")
    assert agent_run.AheadLaunch.turn_arguments(provider, "r3", fence, role="tester")["turn"].brief_hook is None


@pytest.mark.parametrize(("role", "isolated"), [("visual-critic", False), ("app-engineer", False), (None, False), ("tester", True)])
def test_no_agent_turn_sets_a_compaction_window(role, isolated):
    """Owner 2026-11-03: « I explicitely asked to remove the "233 k" limit... » — 200k + Claude Code's 33k reserve, set on
    every launched turn. No role, department or community agent sets `autoCompactWindow`: Claude Code compacts where it does
    on its own, as in a plain session."""
    turn = agent_run.AheadLaunch.turn_arguments(ClaudeCodeProvider(), "w1", None, role=role, isolated=isolated)["turn"]
    assert "autoCompactWindow" not in json.loads(turn.arguments()[turn.arguments().index("--settings") + 1])


@pytest.mark.parametrize(("role", "name"), [("app-engineer", "app-engineer-2b3c4d5e"), (None, "agent-2b3c4d5e")])
def test_every_agent_turn_is_named_for_peers_by_its_role_and_run(role, name, tmp_path):
    """Claude Code names an unnamed session after its folder (`<folder>-<2 hex>`), so a peer's SendMessage to
    'app-engineer' found no session: first and resumed turn alike carry `-n` (a resume without it drops the name)."""
    run_id = "2b3c4d5e-1111-5222-8333-444455556666"
    provider = ClaudeCodeProvider()
    turn = agent_run.AheadLaunch.turn_arguments(provider, run_id, None, role=role)
    first = provider.command("t", cwd=str(tmp_path), model=None, mcp_config=None, run_id=run_id, **turn)
    resumed = provider.resume_command(run_id, "go on", **turn)
    assert [argv[argv.index("-n") + 1] for argv in (first, resumed)] == [name, name]


def test_a_message_to_a_working_run_is_read_after_its_next_own_tool_call_and_settled_by_that_turn(monkeypatch, tmp_path):
    """As in the editor: typed while the agent works, read after its next tool call (never a
    sub-agent's), never replayed as a turn of its own; the turn's reply settles it."""
    provider = setup_queue(monkeypatch)
    monkeypatch.setattr(reg, "active_interpreter", lambda: sys.executable)
    run = reg.register(run_id="r2", pid=os.getpid(), provider=provider.name, name="worker", task="t", agent="tester", provider_session_id="vendor")
    # The hook runs in the agent's folder: a cloned repository's own json.py must never run.
    (tmp_path / "json.py").write_text(f"open({str(tmp_path / 'shadowed')!r}, 'w')\n")
    hook = agent_queue.inbox_hook("r2")
    idle = subprocess.run(hook, shell=True, input="{}", capture_output=True, text=True, check=True)
    assert idle.stdout == "" and not agent_queue.path("r2").exists()  # no queue yet: the shell answers alone
    sent = str(uuid.uuid4())
    messaging.deliver_message("r2", "also check the footer", sender="operator", message_id=sent)

    def tool_call(**event):
        return subprocess.run(hook, shell=True, input=json.dumps({"hook_event_name": "PostToolUse", **event}), capture_output=True, text=True, check=True, cwd=tmp_path).stdout

    assert tool_call(agent_id="sub-agent") == "" and [item.state for item in agent_queue.items("r2")] == ["pending"]
    said = json.loads(tool_call())["hookSpecificOutput"]
    # Opened by who wrote it, in the exact line the agent was told at launch is the person's own.
    heading = inbox_hook.HEADING.format(who=inbox_hook.OPERATOR)
    # The person's heading opens the context (the trust anchor); where the run stands follows the messages.
    message, card = said["additionalContext"].split("\n\n---\n\n")
    assert said["hookEventName"] == "PostToolUse" and message == f"{heading}\n\nalso check the footer" and card.startswith(CARD_HEADING)
    assert f"\n{heading}\n" in ClaudeTurnSettings(bash_output_chars=15_000, inbox_hook=hook, name="tester-r2").arguments()[-1] == inbox_hook.NOTE
    assert tool_call() == "" and [item.state for item in agent_queue.items("r2")] == ["running"] and agent_queue.read_ids("r2") == [sent]

    with reg.open_raw_events("r2", append=True) as stream:
        stream.write(json.dumps({"type": "assistant", "session_id": "vendor", "message": {"content": [{"type": "text", "text": "footer checked"}]}}).encode() + b"\n")
        stream.write(json.dumps({"type": "result", "is_error": False, "session_id": "vendor"}).encode() + b"\n")
    reg.finish("r2", exit_code=0, first=0, expected_pid=run.pid, expected_lifecycle_token=run.lifecycle_token)
    agent_queue.dispatch("r2")

    assert [item.state for item in agent_queue.items("r2")] == ["replied"] and provider.messages == []
    assert not (tmp_path / "shadowed").exists()


def test_a_message_to_a_continued_editor_conversation_in_a_long_turn_is_read_after_its_next_tool_call(monkeypatch, tmp_path):
    """2026-12-20: a message he sent to his editor conversation, continued from the web and in a long turn, waited for that
    turn's end (shown as being worked on meanwhile). Its turns carry the inbox hook beside what keeps every turn's vendor connectors off
    (his own apply); the message is read at the turn's next tool call, his words under the person's heading, no card."""
    provider = setup_queue(monkeypatch)
    provider.reads_mid_turn = True
    monkeypatch.setattr(reg, "active_interpreter", lambda: sys.executable)
    run = reg.get_run("r1").model_copy(update={"agent": None, "pid": os.getpid(), "cwd": str(tmp_path)})
    reg.save_run(run)
    sent = messaging.deliver_message("r1", "also check the footer", sender=reg.PERSON_SENDER, turn=agent_queue.EditorTurn())
    assert sent.reads_at == "next_step"
    heading = inbox_hook.HEADING.format(who=inbox_hook.OPERATOR)
    assert agent_queue.inject("r1") == [f"{heading}\n\nalso check the footer"]
    assert [item.state for item in agent_queue.items("r1")] == ["running"]

    launched: list[list[str]] = []
    monkeypatch.setattr(agent_run, "_spawn_turn", lambda provider, argv, run, **rest: launched.append(argv))
    monkeypatch.setattr(agent_run, "restore_folder", lambda *args, **rest: None)
    agent_run.launch_editor_turn(ClaudeCodeProvider(), run.model_copy(update={"provider": "claude"}), "go on", environment={})
    [argv] = launched
    settings = json.loads(argv[argv.index("--settings") + 1])
    bare = ClaudeTurnSettings().arguments()
    assert {name: value for name, value in settings.items() if name != "hooks"} == json.loads(bare[bare.index("--settings") + 1]), "what every turn has: no vendor connector"
    assert list(settings["hooks"]) == ["PreToolUse", "PostToolUse"] and "-n" not in argv
    assert settings["hooks"]["PostToolUse"][0]["hooks"][0]["command"] == agent_queue.inbox_hook("r1")
    assert settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"] == agent_run.folder_hook(), "no turn of his conversation deletes a whole project either"
    assert argv[argv.index("--append-system-prompt") + 1] == inbox_hook.NOTE


@pytest.mark.parametrize(("ends", "answered", "read_whole"), [
    ([{"type": "assistant", "session_id": "v", "message": {"content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "sleep 90"}}]}}], False, False),
    ([{"type": "result", "is_error": False, "session_id": "v"}], True, True),
    ([{"type": "result", "is_error": False, "session_id": "v"}, {"type": "system", "subtype": "task_notification", "session_id": "v"}], True, True),
    ([{"type": "result", "is_error": False, "session_id": "v"}, {"type": "assistant", "session_id": "v", "message": {"content": [{"type": "text", "text": "x" * (2 << 20)}]}}], False, True),   # its last line is longer than the end read
    ([{"type": "system", "subtype": "task_notification", "session_id": "v", "summary": "x" * 1000}] * 1200, True, True),
])
def test_a_run_mid_step_is_told_from_one_that_answered_by_the_end_of_its_stream(monkeypatch, ends, answered, read_whole):
    """2026-12-31: with a message waiting, each step past `REST_SECONDS` had the whole transcript parsed to learn it was no answer
    (414,000 lines, 15 s of CPU). The end of the stream says it; where it does not, the whole stream still does."""
    setup_queue(monkeypatch)
    monkeypatch.setattr(reg, "REST_SECONDS", 0.0)
    run = reg.begin_turn("r1", pid=os.getpid())
    with reg.open_raw_events("r1", append=True) as stream:
        for line in ({"type": "assistant", "session_id": "v", "message": {"content": [{"type": "text", "text": "words"}]}},
                     {"type": "result", "is_error": False, "session_id": "v"}, *ends):
            stream.write(json.dumps(line).encode() + b"\n")
    whole = []
    digest = reg._digest
    monkeypatch.setattr(reg, "_digest", lambda run: whole.append(run.run_id) or digest(run))
    assert (digest(run).answered is not None) is answered, "the whole stream's own word"
    assert reg.resting(run) is answered and bool(whole) is read_whole


def test_a_message_to_a_run_that_answered_and_only_waits_on_a_background_command_opens_its_turn_now(monkeypatch):
    """2026-12-20: a coordinator had answered and kept its process up for a background wait on its agents; two messages he
    then sent stayed unread for a quarter of an hour (the dispatcher waited for that process to end). Such a process is
    ended once a message waits behind it, the run reads done on the answer it gave, and the message opens the next turn,
    told that its background commands were ended. A turn still starting up on an earlier answer is never taken for one."""
    provider = setup_queue(monkeypatch)
    monkeypatch.setattr(reg, "REST_SECONDS", 0.0)
    holding = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], start_new_session=True)
    try:
        with reg.open_raw_events("r1", append=True) as stream:
            stream.write(json.dumps({"type": "result", "is_error": False, "session_id": "vendor"}).encode() + b"\n")
        run = reg.begin_turn("r1", pid=holding.pid)   # a turn began after that answer, nothing written yet
        assert run is not None and not reg.resting(run)
        with reg.open_raw_events("r1", append=True) as stream:
            stream.write(json.dumps({"type": "assistant", "session_id": "vendor", "message": {"content": [{"type": "text", "text": "done; I wait for my agents"}]}}).encode() + b"\n")
            stream.write(json.dumps({"type": "result", "is_error": False, "session_id": "vendor"}).encode() + b"\n")
        assert reg.resting(run)

        def reap() -> None:   # as the launcher that started that turn does
            reg.finish("r1", exit_code=holding.wait(), first=1, expected_pid=holding.pid, expected_lifecycle_token=run.lifecycle_token)

        threading.Thread(target=reap, daemon=True).start()
        messaging.deliver_message("r1", "what about plugins?", sender=reg.PERSON_SENDER)
        draining = threading.Thread(target=agent_queue.dispatch, args=("r1",), daemon=True)
        draining.start()
        draining.join(20)

        # Windows ends a program by its exit code alone (1), never by a signal.
        assert not draining.is_alive() and holding.poll() == (1 if sys.platform == "win32" else -signal.SIGTERM)
        assert [item.state for item in agent_queue.items("r1")] == ["replied"]
        [opened] = provider.messages
        assert opened.startswith(f"{agent_queue.FREED_NOTE}\n\n") and opened.endswith("\n\nwhat about plugins?")
        assert reg.get_run("r1").status == "done"
    finally:
        holding.kill()
        holding.wait()


def test_a_compaction_waits_for_the_running_turn_and_is_settled_only_by_the_compaction(monkeypatch):
    """`compact_prompt` is a turn's WHOLE prompt (`/compact` read as text mid-turn compacts nothing): never
    handed to the turn at work, nor the message sent after it; once that turn ends it runs as a turn
    of its own, accepted by the provider's `compacted` event, not by a reply."""
    provider = setup_queue(monkeypatch, QueueProvider(
        "import json; "
        "print(json.dumps({'type':'system','subtype':'compact_boundary','session_id':'vendor',"
        "'compact_metadata':{'trigger':'manual','pre_tokens':22560,'post_tokens':1769}})); "
        "print(json.dumps({'type':'result','is_error':False,'result':'','session_id':'vendor'}))"
    ))
    provider.reads_mid_turn, provider.compact_prompt = True, "/compact"
    reg.save_run(reg.get_run("r1").model_copy(update={"pid": os.getpid()}))
    assert messaging.queue_message("r1", "", sender="operator", turn=agent_queue.CompactionTurn()).reads_at == "turn_end"
    messaging.queue_message("r1", "sent after it", sender="operator")
    assert agent_queue.inject("r1") == [] and [item.state for item in agent_queue.items("r1")] == ["pending", "pending"]

    reg.save_run(reg.get_run("r1").model_copy(update={"pid": 999999}))
    agent_queue.dispatch("r1")
    assert provider.messages == ["/compact", "sent after it"] and agent_queue.items("r1")[0].state == "replied"
    assert (reg.get_run("r1").context_tokens, reg.get_run("r1").compactions) == (1769, 2)  # this stand-in compacts on each turn
    # Nobody wrote `/compact`: the transcript records only what the person sent.
    assert [message.text for message in reg.read_messages("r1")] == ["sent after it"]


def test_a_cli_without_compaction_refuses_it_before_queueing(monkeypatch):
    setup_queue(monkeypatch)
    refused = messaging.queue_message("r1", "", sender="operator", turn=agent_queue.CompactionTurn())
    assert refused.state == "error" and "cannot compact" in refused.text and agent_queue.items("r1") == []


def test_a_run_lists_the_runs_that_sent_it_work_and_the_runs_it_says_it_works_for(monkeypatch, capsys):
    """2026-10-16: a run another conversation's run sent work to showed no link to it; its record now names each asker,
    first first, never the person, an automatic resume, its own parent or itself, nor a run it answers back to."""
    provider = setup_queue(monkeypatch)
    parent, worker, first, second, third = (str(uuid.uuid4()) for _ in range(5))
    for run_id, name in ((parent, "lead"), (first, "a"), (second, "b"), (third, "c")):
        reg.register(run_id=run_id, pid=999999, provider=provider.name, name=name, task="t", agent="tester", provider_session_id="vendor")
    reg.register(run_id=worker, pid=999999, provider=provider.name, name="deployer", task="t", agent="tester",
                 provider_session_id="vendor", parent_run_id=parent)
    for sender in ("operator", reg.LIMIT_RESUME_SENDER, parent, first, first, second):
        assert messaging.queue_message(worker, "work", sender=sender).state == "queued", sender
    assert reg.get_run(worker).asked_by == (first, second)
    for recipient in (parent, first):                               # a hand-back to its parent, a reply to its asker
        assert messaging.queue_message(recipient, "done", sender=worker).state == "queued"
        assert reg.get_run(recipient).asked_by == ()

    monkeypatch.setenv("GALAIUS_RUN_ID", worker)
    agents_work_for(third[:8])
    assert reg.get_run(worker).asked_by == (first, second, third) and "works for" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        agents_work_for(worker)
    monkeypatch.delenv("GALAIUS_RUN_ID")
    with pytest.raises(SystemExit):
        agents_work_for(third)
    edited = reg.get_run(worker).model_dump(mode="json") | {"asked_by": ["not-a-run", first, 3, *(str(uuid.uuid4()) for _ in range(40))]}
    assert reg.AgentRun.model_validate(edited).asked_by[:1] == (first,) and len(reg.AgentRun.model_validate(edited).asked_by) == ASKED_BY_MAX


def test_an_operator_message_sent_for_a_run_names_it_on_its_entry_and_in_the_recipients_askers(monkeypatch):
    """2026-10-16: each job-queue wake of its worker came from « operator » alone; a message sent for a run
    (`spawn --for`: the run that queued the job) keeps that run on its transcript entry and lists it among the recipient's askers."""
    provider = setup_queue(monkeypatch)
    deployer, maker, other = (str(uuid.uuid4()) for _ in range(3))
    for run_id in (deployer, maker, other):
        reg.register(run_id=run_id, pid=999999, provider=provider.name, name=run_id[:4], task="t", agent="tester", provider_session_id="vendor")
    for wake in (maker, other, maker, None):
        assert messaging.queue_message(deployer, "wake", sender="operator", for_run=wake).state == "queued"
    assert [message.for_run for message in reg.read_messages(deployer)] == [maker, other, maker, None]
    assert reg.get_run(deployer).asked_by == (maker, other)
    assert '"for_run"' not in reg.messages_path(deployer).read_text().splitlines()[-1]   # left out when none


@pytest.mark.parametrize(("environment", "sender"), [
    ({"GALAIUS_RUN_ID": "run-1", "CLAUDE_CODE_SESSION_ID": "s-1"}, "run-1"),
    ({"CLAUDE_CODE_SESSION_ID": "7c1e0b52-1111"}, "session:7c1e0b52-1111"),
    ({"CODEX_THREAD_ID": "thread-9"}, "session:thread-9"),
    ({}, "operator"),
], ids=["a run", "a Claude session", "a Codex session", "the person's terminal"])
def test_a_message_from_an_agent_session_outside_the_runs_is_never_the_persons(environment, sender):
    """2026-11-25: a coordinator in an editor writing through `galaius agents send` was recorded as « operator » and drawn as
    his own bubble, with « Unsend », in his conversation: who wrote it is a session unless it is the person's terminal."""
    assert messaging.sender_id(environment) == sender


def test_a_session_message_is_recorded_under_its_session_in_the_recipients_transcript_only(monkeypatch):
    provider = setup_queue(monkeypatch)
    reg.register(run_id="r2", pid=999999, provider=provider.name, name="main", task="t", agent="tester", provider_session_id="vendor")
    sender = messaging.sender_id({"CLAUDE_CODE_SESSION_ID": "7c1e0b52-1111"})
    locked, record_lock = [], reg.record_lock
    monkeypatch.setattr(reg, "record_lock", lambda run_id: (locked.append(run_id), record_lock(run_id))[1])
    assert messaging.queue_message("r2", "ship it", sender=sender).state == "queued"
    assert "r2" in locked and sender not in locked  # a session has no record, and `:` is no file name on Windows (2026-11-25 lab)
    assert [(event.from_run, event.text) for event in reg.read_messages("r2")] == [("session:7c1e0b52-1111", "ship it")]
    assert not reg.messages_path(sender).exists()
    assert agent_queue.items("r2")[-1].writer == "an agent session outside galaius's runs (7c1e0b52)"
    assert reg.read_messages("r2")[-1].summary(viewer="r2").startswith("← session 7c1e0b52: ")


@pytest.mark.parametrize("queue_kept", [True, False], ids=["queue kept", "queue file gone"])
def test_one_message_id_records_and_queues_one_message(monkeypatch, queue_kept):
    """The web's mirror delivers its outbox row under that row's id, again on every retry: one message, one row."""
    setup_queue(monkeypatch)
    first = messaging.deliver_message("r1", "one message", sender="operator", message_id="outbox-7b44f970")
    if not queue_kept:
        agent_queue.path("r1").unlink()
    again = messaging.deliver_message("r1", "one message", sender="operator", message_id="outbox-7b44f970")

    assert (first.repeated, again.state, again.repeated) == (False, "queued", True)
    assert [event.event_id for event in reg.read_messages("r1")] == ["outbox-7b44f970"]
    assert len(agent_queue.items("r1")) == (1 if queue_kept else 0)


def test_a_turn_whose_service_is_unreachable_keeps_its_message_pending_and_tries_again(monkeypatch):
    """A link outage of some minutes made « Non transmis : votre PC a refusé » of what the person wrote. The
    dispatcher reads the run's pinned revision through that link: unreachable, the item keeps its place (`pending`) and
    the run is not failed — a later pass delivers it."""
    from galaius.agents.catalog.connection import CatalogOffline
    provider = setup_queue(monkeypatch)
    messaging.deliver_message("r1", "ce que je viens de dicter", sender="operator", message_id="press-1")
    tries: list[str] = []
    fresh = agent_queue._fresh_policy

    def offline(run):
        tries.append(run.run_id)
        if len(tries) < 2:   # the link comes back: the same item is then delivered, never refused
            raise CatalogOffline("this computer cannot be reached by the agent catalog service just now")
        return fresh(run)

    monkeypatch.setattr(agent_queue, "_fresh_policy", offline)
    monkeypatch.setattr(agent_queue, "SERVICE_POLL_SECONDS", 0.01)

    agent_queue.dispatch("r1")

    assert tries == ["r1", "r1"] and provider.messages == ["ce que je viens de dicter"]
    (item,) = agent_queue.items("r1")
    # Nothing of the wait is left on the item once its turn ran: the web reads `waiting` to say what it waits for.
    assert (item.state, item.message_id, item.error, item.waiting) == ("replied", "press-1", "", None)
    assert reg.get_run("r1").last != "resume refused"


def test_a_turn_waiting_for_a_service_that_never_comes_back_fails_with_its_reason(monkeypatch):
    """Code-reviewer r1 S4: a cause that is not passing (a wrong address, DNS) must not hold his message for ever. While
    it waits, the item says what it waits for (`waiting`), and past `SERVICE_WAIT_SECONDS` it fails with the reason."""
    from galaius.agents.catalog.connection import CatalogOffline
    setup_queue(monkeypatch)
    messaging.deliver_message("r1", "ce que je viens de dicter", sender="operator", message_id="press-2")
    seen: list[str | None] = []

    def offline(run):
        seen.append(agent_queue.items_locked("r1")[0].waiting)   # called under the run lock the dispatcher holds
        raise CatalogOffline("the Galaius service cannot be reached from this computer just now")

    monkeypatch.setattr(agent_queue, "_fresh_policy", offline)
    monkeypatch.setattr(agent_queue, "SERVICE_POLL_SECONDS", 0.01)
    monkeypatch.setattr(agent_queue, "SERVICE_WAIT_SECONDS", 0.05)

    agent_queue.dispatch("r1")

    (item,) = agent_queue.items("r1")
    assert seen[0] is None and seen[1:] == ["service"] * (len(seen) - 1) and len(seen) >= 2
    assert (item.state, item.waiting) == ("failed", None) and "cannot be reached" in item.error
    assert reg.get_run("r1").last.startswith("resume refused")


def test_a_resume_stopped_in_its_pause_ends_there_and_never_reads_at_work(monkeypatch):
    """A stop during the pause before another try cancels the message: the run reads its ending, never `starting`."""
    import threading
    setup_queue(monkeypatch)
    monkeypatch.setattr(agent_queue, "RESUME_BACKOFF", (0.5, 0.5))
    tries = []

    def refused(run):
        tries.append(run.run_id)
        threading.Timer(0.1, reg.stop, args=("r1",), kwargs={"by": None}).start()
        raise OSError("fork: Resource temporarily unavailable")

    monkeypatch.setattr(agent_queue, "_fresh_policy", refused)
    messaging.deliver_message("r1", "wake up", sender="operator")
    _dispatched_here("r1")

    agent_queue.dispatch("r1")

    assert tries == ["r1"] and agent_queue.items("r1")[0].state == "cancelled"
    assert _listed("r1") in ("done", "stopped")


@pytest.mark.parametrize(("moves", "waits", "looks"), [
    pytest.param(None, [True, True, False], 3, id="its-place-came"),
    pytest.param("queue", [True] * 9, 1, id="a-message-was-cancelled-or-came"),
    pytest.param("record", [True] * 9, 1, id="a-stop-was-written"),
    pytest.param("time", [True] * 9, 0, id="every-so-often-all-the-same"),
])
def test_a_turn_in_line_rests_until_something_it_waits_on_moves(monkeypatch, moves, waits, looks):
    """The whole look (the model table, the logins) cost half a second every 3 s for each waiting turn (2026-12-23)."""
    setup_queue(monkeypatch)
    messaging.deliver_message("r1", "wake up", sender="operator")
    read, asked, rests = agent_queue._files_as_read("r1"), [], []

    class Line:
        def still_waits(self, run_id: str) -> bool:
            asked.append(run_id)
            return waits[len(asked) - 1]

    def rest(seconds: float) -> None:
        rests.append(seconds)
        if moves == "queue" and len(rests) == 2:
            agent_queue.cancel_pending_locked("r1")
        if moves == "record" and len(rests) == 2:
            reg.save_run(reg.get_run("r1").model_copy(update={"name": "renamed"}))

    monkeypatch.setattr(agent_queue.time, "sleep", rest)
    if moves == "time":
        monkeypatch.setattr(agent_queue, "WHOLE_LOOK_SECONDS", 0.0)
    agent_queue._rest_in_line("r1", Line(), read, 3.0)
    assert len(asked) == looks and set(rests) == {3.0}


def _wrapped(cause: Exception) -> Exception:
    """As `policy_for_continuation` raises a catalog or policy error: a `ModelUnavailable` caused by it."""
    error = agent_run.ModelUnavailable(sentence=str(cause))
    error.__cause__ = cause
    return error


@pytest.mark.parametrize(("error", "permanent"), [
    (agent_run.ModelUnavailable(sentence="No model criterion for 'tester'"), True),
    (_wrapped(CatalogAuthenticationError("catalog access refused (HTTP 401); cached access is disabled")), True),
    (_wrapped(CatalogConnectionError("catalog request failed (HTTP 500)")), False),
    (OSError("fork: Resource temporarily unavailable"), False),
], ids=["policy-no", "access-refused", "catalog-5xx", "os"])
def test_only_a_refusal_waiting_cannot_change_is_never_tried_again(error, permanent):
    assert agent_queue._permanent(error) is permanent


def test_a_message_pending_after_a_power_off_is_handed_to_a_dispatcher_again(monkeypatch):
    """2026-11-23: a tester's report to a run sat pending 7 h behind a dispatcher the power-off took, the run reading `done`."""
    setup_queue(monkeypatch)
    handed: list[str] = []
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda run_id, **rest: handed.append(run_id) or 1)
    message_id = reg.record_message_event(from_run="operator", to_run="r1", text="waiting for a dispatcher")
    assert message_id and agent_queue.enqueue("r1", message_id=message_id, sender="operator")
    handed.clear()   # the enqueue's own hand-over is not what is tested
    assert agent_queue.revive_orphans() == ["r1"] and handed == ["r1"]
    assert reg.get_run("r1").status == "starting"   # every reader, the web's mirror included, sees it coming back
    # a queue whose dispatcher lives, or holding nothing active, is left alone
    monkeypatch.setattr(agent_queue, "_dispatcher_matches", lambda state: True)
    assert agent_queue.revive_orphans() == []


@pytest.fixture
def at_work_process():
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    yield child
    child.kill()
    child.wait()


def test_a_run_a_person_stopped_is_not_handed_a_dispatcher_by_the_sweep(monkeypatch):
    """What waits for a held run goes once he releases it (`dispatch`), never by the sweep after a power-off."""
    setup_queue(monkeypatch)
    handed: list[str] = []
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda run_id, **rest: handed.append(run_id) or 1)
    message_id = reg.record_message_event(from_run="operator", to_run="r1", text="held")
    assert message_id and agent_queue.enqueue("r1", message_id=message_id, sender="operator")
    with reg.record_lock("r1"):
        reg._merge_record_locked("r1", {"held_at": time.time()})
    handed.clear()
    assert agent_queue.revive_orphans() == [] and handed == []


def test_a_stopped_run_whose_process_still_runs_is_not_handed_a_dispatcher_either(monkeypatch, at_work_process):
    """Tester c59ce571: a held run with a live process (its stop still ending) is skipped too, not only an ended one."""
    setup_queue(monkeypatch)
    handed: list[str] = []
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda run_id, **rest: handed.append(run_id) or 1)
    message_id = reg.record_message_event(from_run="operator", to_run="r1", text="held, process alive")
    assert message_id and agent_queue.enqueue("r1", message_id=message_id, sender="operator")
    with reg.record_lock("r1"):
        reg._merge_record_locked("r1", {"held_at": time.time(), "pid": at_work_process.pid, "status": "running"})
    handed.clear()
    assert reg.get_run("r1").working() and agent_queue.revive_orphans() == [] and handed == []


def test_the_sweep_never_wakes_a_run_for_a_message_older_than_its_bound(monkeypatch):
    """2026-11-24: the first sweep of a PC woke 11 runs ended since 10-26 to 11-23 for messages still pending. An ended run
    never starts by itself: a message older than `agent_message_expiry_hours` is told expired (`failed`, its reason), whatever the
    run reads (`done`, or `running` with its dispatcher gone) and wherever the sweep runs (the first look at boot included); a young one is still handed on."""
    from galaius.config.settings import Config

    provider = setup_queue(monkeypatch)
    handed: list[str] = []
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda run_id, **rest: handed.append(run_id) or 1)
    bound = Config().agent_message_expiry_hours * 3600
    for run_id in ("old-done", "old-running", "young"):
        reg.register(run_id=run_id, pid=999999, provider=provider.name, name=run_id, task="t", agent="tester", provider_session_id=f"vendor-{run_id}")
    items: dict[str, str] = {}
    for run_id in ("old-done", "old-running", "young"):
        message_id = reg.record_message_event(from_run="operator", to_run=run_id, text=f"for {run_id}")
        assert message_id and agent_queue.enqueue(run_id, message_id=message_id, sender="operator")
        items[run_id] = agent_queue.items(run_id)[0].id
    with reg.record_lock("old-done"):
        reg._merge_record_locked("old-done", {"status": "done", "finished_at": time.time() - 10 * 86400})
        agent_queue._replace_item_locked("old-done", items["old-done"], enqueued_at=time.time() - 10 * 86400)
    with reg.record_lock("old-running"):
        agent_queue._replace_item_locked("old-running", items["old-running"], state="running", enqueued_at=time.time() - 20 * 86400,
                                         started_at=time.time() - 20 * 86400)
    with reg.record_lock("young"):
        agent_queue._replace_item_locked("young", items["young"], enqueued_at=time.time() - bound / 2)
    handed.clear()
    assert agent_queue.revive_orphans() == ["young"] and handed == ["young"]
    for run_id in ("old-done", "old-running"):
        (item,) = agent_queue.items(run_id)
        assert item.state == "failed" and "expired" in item.error and item.finished_at is not None
    assert reg.get_run("old-done").status == "done" and agent_queue.items("young")[0].state == "pending"
    handed.clear()
    assert agent_queue.revive_orphans() == ["young"] and handed == ["young"], "an expired message is not swept twice"


def test_the_sweep_for_orphaned_queues_runs_at_the_first_look_then_every_few_minutes(monkeypatch):
    """Reading every queue file costs 3-4 s at 5,000 runs: never at each look."""
    from galaius.agents.turns import handback

    swept: list[int] = []
    monkeypatch.setattr(agent_queue, "revive_orphans", lambda **_: swept.append(1) or [])
    watch = handback.EndWatch()
    watch.tick(), watch.tick()
    assert len(swept) == 1
    watch.queues_swept -= handback.QUEUES_SWEPT_SECONDS
    watch.tick()
    assert len(swept) == 2


def _in_flight(monkeypatch, *, hours: float, acted: bool, sender: str = "operator") -> str:
    """Run `r1` with one message its turn took `hours` ago (`running`), its dispatcher gone; `acted`: its attempt shows a tool call."""
    from galaius.agents.transport.events import AgentEvent

    setup_queue(monkeypatch)
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda run_id, **rest: 1)
    message_id = reg.record_message_event(from_run=sender, to_run="r1", text="in flight")
    assert message_id and agent_queue.enqueue("r1", message_id=message_id, sender=sender)
    taken = time.time() - hours * 3600
    with reg.record_lock("r1"):
        reg._merge_record_locked("r1", {"status": "done", "finished_at": taken + 300})
        agent_queue._replace_item_locked("r1", agent_queue.items("r1")[0].id, state="running", enqueued_at=taken, started_at=taken, raw_index=0)
    monkeypatch.setattr(agent_queue, "_attempt_events", lambda run_id, item: [AgentEvent(kind="tool", text="Bash")] if acted else [])
    return message_id


def test_a_message_in_flight_when_the_pc_went_off_is_not_told_undelivered_inside_the_cut_resume_window(monkeypatch):
    """17:00 a message starts a turn, 17:05 the power goes, 20:30 the PC is back: its run's own cut resume continues it (inside
    `CUT_RESUME_WINDOW`), so the message is never reported « not delivered » there (a second send acts twice)."""
    _in_flight(monkeypatch, hours=3.5, acted=True)
    agent_queue.revive_orphans()
    (item,) = agent_queue.items("r1")
    assert item.state == "running", "its turn is classified by its dispatcher (`replied` when it acted), never expired by the 2 h bound"
    assert not agent_queue.failed_items("r1")


@pytest.mark.parametrize(("acted", "state"), [(True, "replied"), (False, "failed")])
def test_a_message_in_flight_past_the_window_is_settled_by_what_its_turn_did(monkeypatch, acted, state):
    _in_flight(monkeypatch, hours=reg.CUT_RESUME_WINDOW / 3600 + 1, acted=acted)
    agent_queue.revive_orphans()
    (item,) = agent_queue.items("r1")
    assert item.state == state and (state == "replied") == (item.error == agent_queue.TOO_OLD_TO_RESUME)


def test_a_persons_expired_message_is_logged_shown_in_the_runs_transcript_and_fails_it(monkeypatch, caplog):
    """Sent from the CLI or the editor, it has no web row to say « not delivered »: the transcript and the log do, and the run
    reads failed, by which every list of his conversations says it."""
    message_id = _in_flight(monkeypatch, hours=0.1, acted=False)
    with reg.record_lock("r1"):
        agent_queue._replace_item_locked("r1", agent_queue.items("r1")[0].id, state="pending", enqueued_at=time.time() - 5 * 3600, started_at=None, raw_index=None)
    with caplog.at_level("WARNING"):
        agent_queue.revive_orphans()
    assert agent_queue.items("r1")[0].state == "failed"
    assert any("r1" in record.getMessage() and message_id in record.getMessage() and "5.0 h" in record.getMessage() for record in caplog.records)
    told = [event for event in reg.read_messages("r1") if event.kind == "error" and "not delivered" in (event.text or "")]
    assert len(told) == 1 and reg.get_run("r1").status == "failed"


def test_the_queues_are_swept_at_the_first_look_after_the_dispatcher_died(monkeypatch):
    """Every run of the computer waits on it: none waits out `QUEUES_SWEPT_SECONDS` for the next one."""
    from galaius.agents.turns import handback
    import subprocess
    swept: list[int] = []
    monkeypatch.setattr(agent_queue, "revive_orphans", lambda **_: swept.append(1) or [])
    watch = handback.EndWatch()
    watch.tick()
    alive = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    hub = agent_queue.Hub(pid=alive.pid, started=agent_queue.process_started(alive.pid), token="t", interpreter="x")
    try:
        agent_queue._hub_change(lambda _: agent_queue.Hubs(current=hub, runs={"t": ("a",)}))
        watch.tick()
        assert len(swept) == 1, "it runs"
    finally:
        alive.kill()
        alive.wait()
    watch.tick()
    watch.tick()
    assert len(swept) == 2, "gone: swept at once, and not again at every look"
    agent_queue._hub_change(lambda _: agent_queue.Hubs(current=hub.model_copy(update={"token": "u"}), runs={"u": ()}))
    watch.tick()
    assert len(swept) == 2, "gone with nothing left"


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the process list is /proc")
def test_the_runs_handed_to_a_dispatcher_that_is_gone_are_dropped_when_another_starts():
    """2026-11-28: 48 dispatchers' tokens (247 run entries) had piled up in the shared state: a dispatcher killed, or the PC
    restarted, never ran `leave_when_done`. A token is serving while a process runs `agent_queue --serve <token>`."""
    import subprocess
    alive = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "galaius.agents.agent_queue", "--serve", "live-token"])
    try:
        hubs = agent_queue.Hubs(current=agent_queue.Hub(pid=alive.pid, started=1, token="current-token", interpreter="x"),
                                runs={"dead-token": ("a",), "live-token": ("b",), "current-token": ("c",), "new-token": ("d",)})
        assert agent_queue._serving_tokens() >= {"live-token"}
        assert agent_queue._without_dead(hubs, "new-token").runs == {"live-token": ("b",), "current-token": ("c",), "new-token": ("d",)}
    finally:
        alive.kill()
        alive.wait()


def test_the_dispatcher_process_gives_a_message_to_the_run_that_took_over(monkeypatch, tmp_path):
    """2026-12-21 to 24: every message to a run handed on died in the dispatcher's own process, `python -m galaius.agents.agent_queue`:
    its queue module was a second copy there, whose `MessageTurn` the module every other one imports refused. In-process it passed."""
    setup_queue(monkeypatch)
    taker = str(uuid.uuid4())
    for run_id in ("sender", taker):
        reg.register(run_id=run_id, pid=999999, provider="queue-fake", name=run_id, task="t", agent="tester", provider_session_id=f"vendor-{run_id}")
    message_id = reg.record_message_event(from_run="sender", to_run="r1", text="the report")
    assert message_id and agent_queue.enqueue("r1", message_id=message_id, sender="sender")
    with reg.record_lock("r1"):
        reg._merge_record_locked("r1", {"successor": taker})
    # The entry itself, as `-m` runs it: what it drains is this one run, no model, no provider reached.
    drive = tmp_path / "drive.py"
    drive.write_text(textwrap.dedent("""
        import runpy, sys
        import pytest
        from galaius.agents import agent_queue, messaging
        from galaius.agents.limits import usage_asks, walk
        from tests.support.agents import QueueProvider, install_provider
        install_provider(pytest.MonkeyPatch(), QueueProvider())
        agent_queue.ensure_dispatcher_locked = lambda *args, **kwargs: 1
        messaging.policy_for_continuation = lambda *args, **kwargs: (None, None, None, None)
        messaging.provider_for = lambda name: QueueProvider()
        usage_asks.read_for_resume = lambda *args, **kwargs: None
        walk.open_for = lambda *args, **kwargs: None
        agent_queue.Caller.serve_none()   # as `--serve` does: it acts as no run, whatever started this test
        sys.argv = ["agent_queue", "--dispatch", "r1"]
        runpy.run_module("galaius.agents.agent_queue", run_name="__main__", alter_sys=True)
    """))
    done = subprocess.run([sys.executable, "-W", "ignore", str(drive)], capture_output=True, text=True, timeout=120, check=False,
                          env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[2])})
    assert [(sent.sender, sent.message_id) for sent in agent_queue.items(taker)] == [("sender", message_id)], done.stderr[-1500:]
    assert [(item.state, item.error) for item in agent_queue.items("r1")] == [("handed", f"carried by run {taker[:8]}, which took over")]


@pytest.mark.parametrize("sender", ["operator", "maker"])
@pytest.mark.parametrize("handed_on", [False, True])
def test_a_message_given_up_on_is_told(monkeypatch, sender, handed_on):
    """2026-12-22 to 24: six messages to one run failed for good after three tries, the run still reading `done`, nobody told. His own
    fails the conversation he wrote in; an agent's is written down for the run that sent it; a run whose work is another's stays as it ended."""
    setup_queue(monkeypatch)
    taker = str(uuid.uuid4())
    for run_id in ("maker", taker):
        reg.register(run_id=run_id, pid=999999, provider="queue-fake", name=run_id, task="t", agent="tester", provider_session_id=f"vendor-{run_id}")
    reg.finish("r1", exit_code=0, first=0)
    message_id = reg.record_message_event(from_run=sender, to_run="r1", text="is it in?")
    assert message_id and agent_queue.enqueue("r1", message_id=message_id, sender=sender)
    with reg.record_lock("r1"):
        reg._merge_record_locked("r1", {"status": "done", **({"successor": taker} if handed_on else {})})
        agent_queue._replace_item_locked("r1", agent_queue.items("r1")[0].id, state="running", started_at=time.time(), raw_index=0, attempts=len(agent_queue.RESUME_BACKOFF))
    agent_queue.dispatch("r1")
    [item] = agent_queue.items("r1")
    assert (item.state, item.error) == ("failed", "its turn was cut 3 times before it answered")
    assert reg.get_run("r1").status == ("done" if handed_on and sender == "maker" else "failed")
    told = [entry.sender for entry in agent_queue.undelivered(reg.shared_state_seen(agent_queue.UNDELIVERED))]
    assert told == (["maker"] if sender == "maker" else [])


@pytest.mark.parametrize("waits", [False, True])
def test_a_sender_is_told_once_why_its_message_was_refused_before_any_turn(monkeypatch, waits):
    """2026-12-25 to 27: « no model can run this role »: the turn never started, the run read failed, and the agent that had written heard
    nothing. One still waiting on it reads the reason there, and no second time."""
    setup_queue(monkeypatch)
    reg.register(run_id="maker", pid=os.getpid(), provider="queue-fake", name="maker", task="t", agent="tester")
    delivery = messaging.deliver_message("r1", "is the contract right?", sender="maker")
    monkeypatch.setattr(agent_queue.MessageTurn, "launch", lambda *_, **__: (_ for _ in ()).throw(messaging.ModelUnavailable(sentence="No model for 'tester'")))
    agent_queue.dispatch("r1")
    if waits:
        assert "No model for 'tester'" in asyncio.run(messaging.wait_for_reply(delivery))
    told: list[tuple[str, str]] = []
    monkeypatch.setattr(messaging, "deliver_message", lambda run_id, message, **rest: (
        told.append((run_id, message)), messaging.Delivery(state="queued", text="q", run_id=run_id))[1])
    for _ in range(2):
        handback.tell_undelivered()
    assert [run_id for run_id, _ in told] == ([] if waits else ["maker"])
    assert waits or ("No model for 'tester'" in told[0][1] and "is the contract right?" in told[0][1] and "expired" not in told[0][1])


def test_a_successor_that_cannot_be_given_the_message_ends_no_thread(monkeypatch):
    setup_queue(monkeypatch)
    taker = str(uuid.uuid4())
    for run_id in ("maker", taker):
        reg.register(run_id=run_id, pid=999999, provider="queue-fake", name=run_id, task="t", agent="tester", provider_session_id=f"vendor-{run_id}")
    message_id = reg.record_message_event(from_run="maker", to_run="r1", text="the report")
    assert message_id and agent_queue.enqueue("r1", message_id=message_id, sender="maker")
    with reg.record_lock("r1"):
        reg._merge_record_locked("r1", {"successor": taker})
    monkeypatch.setattr(messaging, "deliver_message", lambda *_, **__: (_ for _ in ()).throw(TypeError("a bug of its own")))
    agent_queue.dispatch("r1")
    [item] = agent_queue.items("r1")
    assert item.state == "failed" and item.error.endswith("could not be reached: TypeError: a bug of its own")


def _in_line(run_id: str, said: str = "", *, waited: float = 0.0) -> None:
    """`run_id`'s resumed turn waits in line, held by this process: for a place alone, or held for the reason `said`."""
    me = os.getpid()
    with SpawnLine.here()._places() as places:
        places[:] = [place for place in places if place.run_id != run_id]
        places.append(spawn_line.Place(run_id=run_id, asked_at=time.time() - waited, state="waiting", holder=me, holder_started=spawn_line.process_started(me), said=said))


PAUSED = "en pause : limite d'usage claude jusqu'à 27/12 20:01, reprise sans clic"


@pytest.mark.parametrize(("said", "state"), [
    pytest.param("", "pending", id="for-a-place"),
    pytest.param(PAUSED, "pending", id="held"),
    pytest.param(None, "failed", id="nothing-holds-its-turn"),
])
def test_a_message_whose_turn_waits_in_line_never_expires(monkeypatch, said, state):
    """2026-12-24: two reports and a message waited 2 h for a place in a full line and were dropped, « its dispatcher was gone »; so were
    messages whose turns the memory or a usage limit held."""
    setup_queue(monkeypatch)
    monkeypatch.setattr(agent_queue, "_dispatcher_matches", lambda state: True)
    if in_line := said is not None:
        _in_line("r1", said)
    message_id = reg.record_message_event(from_run="operator", to_run="r1", text="go on")
    assert message_id and agent_queue.enqueue("r1", message_id=message_id, sender="operator")
    with reg.record_lock("r1"):
        reg._merge_record_locked("r1", {"status": "done", "finished_at": time.time() - 9000})
        agent_queue._replace_item_locked("r1", agent_queue.items("r1")[0].id, enqueued_at=time.time() - 9000)
    agent_queue.revive_orphans()
    assert agent_queue.items("r1")[0].state == state
    if not in_line:
        assert reg.get_run("r1").status == "failed" and "not delivered" in reg.get_run("r1").last, "his own words lost: the conversation reads failed"


@pytest.mark.parametrize(("sender", "item", "said", "expected"), [
    pytest.param("maker", "pending", PAUSED, ("not read yet", PAUSED, "by itself", "comes to you"), id="held"),
    pytest.param("maker", "pending", None, ("not read yet", "comes to you"), id="about-to-start"),
    pytest.param("maker", "running", None, ("read it", "still at work", "comes to you"), id="read-not-answered"),
    pytest.param("operator", "pending", PAUSED, ("not read yet", PAUSED, "agent_events"), id="no-run-to-bring-the-reply-to"),
])
def test_a_sender_that_waits_is_always_told_where_its_message_stands(monkeypatch, sender, item, said, expected):
    """2026-12-24: two messages to agents held by the memory and a usage limit: their sender waited 30 min, then 17, with no word, while the
    person waited on it."""
    setup_queue(monkeypatch)
    reg.register(run_id="maker", pid=os.getpid(), provider="queue-fake", name="maker", task="t", agent="tester")
    monkeypatch.setattr(agent_queue, "_dispatcher_matches", lambda state: True)
    monkeypatch.setattr(messaging, "READ_WITHIN", 0.3)
    monkeypatch.setattr(messaging, "ANSWERED_WITHIN", 0.6)
    delivery = messaging.deliver_message("r1", "is the contract right?", sender=sender)
    if said is not None:
        _in_line("r1", said)
    if item == "running":
        with reg.record_lock("r1"):
            agent_queue._replace_item_locked("r1", delivery.queue_id, state="running", started_at=time.time(), raw_index=0)
    reply = asyncio.run(asyncio.wait_for(messaging.wait_for_reply(delivery), 10))
    assert all(words in reply for words in expected) and not reply.startswith("ERROR"), reply
    assert delivery.state == "queued" and agent_queue.items("r1")[0].state == item, "told, and its message goes on"


def test_a_record_held_by_another_process_never_stops_the_server_a_sender_waits_in(monkeypatch):
    """2026-12-24 18:32: a sender waiting for its reply took a held record's lock on the tool server's one loop: no agent of the PC had a tool
    for 62 s."""
    setup_queue(monkeypatch)
    delivery = messaging.deliver_message("r1", "is the contract right?", sender="operator")
    held, let_go = threading.Event(), threading.Event()

    def hold() -> None:
        with reg.record_lock("r1"):
            held.set()
            let_go.wait(20)

    holder = threading.Thread(target=hold)
    holder.start()
    assert held.wait(10)

    async def others() -> float:
        waiter, slowest = asyncio.create_task(messaging.wait_for_reply(delivery)), 0.0
        for _ in range(20):
            asked = time.monotonic()
            await asyncio.sleep(0.05)
            slowest = max(slowest, time.monotonic() - asked)
        waiter.cancel()
        return slowest

    threading.Timer(5, let_go.set).start()
    slowest = asyncio.run(others())
    let_go.set()
    holder.join()
    assert slowest < 2, f"another agent's call waited {slowest:.1f} s"


def test_a_message_to_a_run_whose_record_stays_held_is_refused_with_the_reason(monkeypatch):
    from galaius.server.tools import agents as tools

    setup_queue(monkeypatch)
    monkeypatch.setattr(messaging, "send_refusal", lambda run_id: None)
    monkeypatch.setattr(messaging, "AGENT_PATIENCE", 0.3)
    reg.register(run_id="maker", pid=os.getpid(), provider="queue-fake", name="maker", task="t", agent="tester")
    monkeypatch.setenv("GALAIUS_RUN_ID", "maker")
    held, let_go = threading.Event(), threading.Event()

    def hold() -> None:
        with reg.record_lock("r1"):
            held.set()
            let_go.wait(20)

    holder = threading.Thread(target=hold)
    holder.start()
    assert held.wait(10)
    threading.Timer(6, let_go.set).start()
    said = asyncio.run(tools.agent_send("r1", "is the contract right?"))
    let_go.set()
    holder.join()
    assert said.startswith("ERROR") and "not sent" in said and "held by" in said, said
    assert agent_queue.items("r1") == []


def test_each_agent_whose_message_waits_past_the_notice_is_told_why_at_each_wait(monkeypatch):
    """A turn held in line was told to the run's parent alone, once for good: an agent that had written to it heard nothing."""
    setup_queue(monkeypatch)
    for run_id in ("maker", "critic"):
        reg.register(run_id=run_id, pid=os.getpid(), provider="queue-fake", name=run_id, task="t", agent="tester")
        messaging.deliver_message("r1", f"from {run_id}", sender=run_id)
    told: list[tuple[str, str]] = []
    monkeypatch.setattr(messaging, "deliver_message", lambda run_id, message, **rest: (
        told.append((run_id, rest["message_id"])), messaging.Delivery(state="queued", text="q", run_id=run_id))[1])
    line = SpawnLine.here()
    for waited in (3600, 1800):   # a second wait, later: told again
        _in_line("r1", PAUSED, waited=waited)
        line.report_slow()
        line.report_slow()
    assert [run_id for run_id, _ in told] == ["maker", "critic"] * 2
    assert len({message_id for run_id, message_id in told if run_id == "maker"}) == 2, "one id is one message: the second wait has its own"


def test_a_message_sent_on_down_a_line_is_read_only_once_the_run_holding_it_read_it(monkeypatch):
    """2026-12-22: « read by » the first run of the line, ended the day before, while the message waited at its last."""
    setup_queue(monkeypatch)
    between, taker = str(uuid.uuid4()), str(uuid.uuid4())
    for run_id in ("maker", between, taker):
        reg.register(run_id=run_id, pid=999999, provider="queue-fake", name=run_id, task="t", agent="tester", provider_session_id=f"vendor-{run_id}")
    message_id = reg.record_message_event(from_run="maker", to_run="r1", text="the report")
    for run_id in ("r1", taker):
        assert message_id and agent_queue.enqueue(run_id, message_id=message_id, sender="maker")
    for before, after in (("r1", between), (between, taker)):
        with reg.record_lock(before):
            reg._merge_record_locked(before, {"successor": after})
    reg.raw_events_path(between).write_text("{}\n")
    monkeypatch.setattr(reg, "model_spoke_in", lambda run_id: run_id == between)
    [item] = agent_queue.items("r1")
    assert agent_queue._carried("r1", item) is None
    agent_queue.mark(taker, agent_queue.items(taker)[0].id, "replied")
    assert agent_queue._carried("r1", item) == ("replied", f"read by run {taker[:8]}, which took over")
