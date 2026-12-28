"""The login a child starts on when it waited in line: its conversation's own, as the records say it when its turn comes, whichever process
carries out the start; what a login cannot start is refused at the ask, nothing put in line. 2026-12-27: a conversation moved to another
login while two of its children waited, and both were refused 33 minutes later for the folder their waiter still named; a third, asked on
another program than its conversation's, was answered « Queued » and refused at its turn."""

import os
import subprocess
import sys
import time
from uuid import uuid4

import pytest
from galaius_core import SubscriptionLimits

from galaius.account.caller import Caller
from galaius.agents import registry as reg
from galaius.agents import spawn_line
from galaius.agents.limits.subscriptions import RunSubscription, Subscription, SubscriptionRefused
from galaius.agents.providers import PROVIDERS
from galaius.agents.spawn_line import Spawn, SpawnLine
from tests.support.agents import ScriptedProvider, install_provider, register_run, use_policy

pytestmark = pytest.mark.timeout(240)
FOLDERS = {"claude": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME"}
#: The login each name stands for: two of one program, the PC's own (None).
LOGINS = {"x": "claude", "y": "claude"}


def _program(name: str) -> ScriptedProvider:
    """A program of that name whose run says the login folder it was started with."""
    return type(name, (ScriptedProvider,), {
        "name": name, "auth_home_env": (FOLDERS[name],), "first_files": PROVIDERS[name].first_files,
        "script": ('import json,os\n'
                   f'print(json.dumps({{"type":"assistant","message":{{"content":[{{"type":"text","text":"folder="+os.environ.get("{FOLDERS[name]}","")}}]}}}}), flush=True)\n'
                   'print(json.dumps({"type":"result","subtype":"success","is_error":False,"usage":{"output_tokens":1},"session_id":"SID"}), flush=True)\n')})()


class Conversation:
    """One run (`parent`) asking children on a PC whose only place is taken, and the processes that ask and start for it."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
        self.patch, self.cwd, self.parent = monkeypatch, str(tmp_path), str(uuid4())
        self.pins = {name: RunSubscription(subscription_id=Subscription.create(uuid4(), program).id, limits=SubscriptionLimits()) for name, program in LOGINS.items()}
        self.busy = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        self.line = SpawnLine(limit=1, waiting_flag_minutes=5, waiting_gap_seconds=60)
        register_run("busy", pid=self.busy.pid)

    def on(self, login: str | None) -> None:
        register_run(self.parent, pid=None, agent="tester", cwd=self.cwd, subscription=self.pins.get(login))

    def moved(self, login: str | None) -> None:
        """Its app's « Continue on … »."""
        pin = self.pins.get(login)
        with reg.record_lock(self.parent):
            assert reg._merge_record_locked(self.parent, {"subscription": pin.model_dump(mode="json") if pin is not None else None}) is not None

    def folder(self, login: str | None) -> str:
        return str(Subscription.of(self.pins[login].subscription_id).folder) if login in self.pins else ""

    def environment(self, login: str | None) -> dict[str, str]:
        """A process's of a run on `login`."""
        return {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], **({FOLDERS["claude"]: self.folder(login)} if login is not None else {})}

    def ask(self, named: str | None, provider: str | None = None) -> spawn_line.Admission:
        with Caller(environment=self.environment(named), cwd=self.cwd, pid=os.getpid()).bound():
            return self.line.enter(Spawn(task="t", cwd=self.cwd, agent="tester", provider=provider, parent_run_id=self.parent))

    def turn_comes(self, run_id: str, carried_by: str | None) -> None:
        """A place frees and the waiter starts `run_id`, in the environment of a process on `carried_by`: the real program (`spawn_line.main`)."""
        self.busy.kill()
        self.busy.wait()
        if carried_by is not None:
            self.patch.setenv(FOLDERS["claude"], self.folder(carried_by))
        self.patch.setattr(sys, "argv", ["spawn_line", run_id])
        with pytest.raises(SystemExit):
            spawn_line.main()

    def ran_in(self, run_id: str) -> str:
        """The login folder its program was started with."""
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if said := [event.text for event in reg.read_events(run_id) if event.kind == "text" and event.text.startswith("folder=")]:
                return said[0].removeprefix("folder=")
            time.sleep(0.05)
        raise AssertionError(f"{run_id} never said its folder: {self.places()}")

    @staticmethod
    def places() -> list[tuple[str, str]]:
        return [(place.state, place.said) for place in spawn_line._seen("spawn-line", spawn_line.Place)]


@pytest.fixture
def chat(monkeypatch: pytest.MonkeyPatch, tmp_path):
    use_policy(monkeypatch, agents={"tester": "fixture-model"}, reasoning={"tester": "medium"})
    for name in FOLDERS:
        install_provider(monkeypatch, _program(name))
        monkeypatch.delenv(FOLDERS[name], raising=False)
    monkeypatch.setattr(SpawnLine, "_hold", lambda self, run_id, spawn, asker: None)   # the waiter is run here, by `turn_comes`
    monkeypatch.setattr(Caller, "_for_no_run", False)
    conversation = Conversation(monkeypatch, tmp_path)
    yield conversation
    conversation.busy.kill()
    conversation.busy.wait()


@pytest.mark.parametrize(("asked_on", "moved_to", "carried_by", "starts_on"), [
    pytest.param(None, ..., None, None, id="on the PC's own login"),
    pytest.param("x", ..., "x", "x", id="pinned"),
    pytest.param("x", None, "x", None, id="pinned, moved to the PC's own login while it waits (27 Dec, twice)"),
    pytest.param("x", "y", "x", "y", id="pinned, moved to another while it waits"),
    pytest.param(None, "x", None, "x", id="on the PC's own, pinned while it waits"),
    pytest.param("x", ..., None, "x", id="pinned, started again after a PC restart by a process naming no folder"),
    pytest.param(None, ..., "y", None, id="on the PC's own, started by a process of another conversation"),
    pytest.param("x", ..., "y", "x", id="pinned, started by a process of another conversation"),
    pytest.param(None, ..., "below y", None, id="on the PC's own, started below another conversation's process, no folder named"),
])
def test_a_child_that_waited_starts_on_its_conversations_own_login(chat: Conversation, asked_on, moved_to, carried_by, starts_on) -> None:
    chat.on(asked_on)
    admission = chat.ask(asked_on)
    assert admission.ahead == 0, "it waits for a place"
    if moved_to is not ...:
        chat.moved(moved_to)
    if carried_by in ("y", "below y"):
        register_run("other", pid=os.getpid(), subscription=chat.pins["y"])   # the waiter descends from the other conversation's run, at work
        chat.patch.setattr(SpawnLine, "_judged", lambda self, places, parent, *, first: True)
    chat.turn_comes(admission.run_id, None if carried_by == "below y" else carried_by)
    assert chat.ran_in(admission.run_id) == chat.folder(starts_on), chat.places()
    assert reg.get_run(admission.run_id).subscription_id == (chat.pins[starts_on].subscription_id if starts_on else None)


def test_a_child_whose_parents_record_is_gone_at_its_turn_keeps_the_login_it_was_asked_on(chat: Conversation) -> None:
    chat.on("x")
    admission = chat.ask("x")
    reg.forget(chat.parent)
    assert reg.get_run(chat.parent) is None
    chat.turn_comes(admission.run_id, "x")
    assert chat.ran_in(admission.run_id) == chat.folder("x")


def test_a_guests_start_keeps_the_guests_closed_folder_whatever_run_it_names_as_its_parent(chat: Conversation) -> None:
    chat.on(None)   # the owner's run, on the PC's own login, at work
    register_run("guest", pid=os.getppid(), agent="tester", cwd=chat.cwd, subscription=RunSubscription(lent=True), parent_run_id=chat.parent)
    closed = str(Subscription.closed_overlay()[FOLDERS["claude"]])
    with Caller(environment={**chat.environment(None), FOLDERS["claude"]: closed}, cwd=chat.cwd, pid=os.getpid()).bound():   # asked from the guest's run
        admission = chat.line.enter(Spawn(task="t", cwd=chat.cwd, agent="tester", parent_run_id=chat.parent))
    chat.patch.setattr(SpawnLine, "_judged", lambda self, places, parent, *, first: True)
    chat.turn_comes(admission.run_id, None)
    assert chat.ran_in(admission.run_id) == closed and reg.get_run(admission.run_id).subscription.lent, "never on the owner's login, his run's record there or not"


def test_a_start_put_back_in_line_keeps_the_login_it_noted_as_it_first_took_its_place(chat: Conversation) -> None:
    chat.on("x")
    first = chat.ask("x")
    waiting = next(place.spawn for place in spawn_line._seen("spawn-line", spawn_line.Place) if place.run_id == first.run_id)
    reg.forget(chat.parent)
    with Caller(environment=chat.environment(None), cwd=chat.cwd, pid=os.getpid()).bound():   # put back by a process naming no folder
        again = chat.line.enter(waiting)
    chat.patch.setattr(SpawnLine, "_judged", lambda self, places, parent, *, first: True)
    chat.turn_comes(again.run_id, None)
    assert chat.ran_in(again.run_id) == chat.folder("x")


@pytest.mark.parametrize(("pinned", "named", "provider", "says"), [
    pytest.param("x", "x", "codex", "without a provider", id="another program than its conversation's login (27 Dec)"),
    pytest.param(None, "y", None, "another subscription's folder", id="a folder no record explains, on the PC's own login"),
    pytest.param("x", "y", None, "another subscription's folder", id="a folder no record explains, pinned"),
])
def test_what_its_conversations_login_cannot_start_is_refused_at_the_ask_and_nothing_waits(chat: Conversation, pinned, named, provider, says) -> None:
    chat.on(pinned)
    with pytest.raises(SubscriptionRefused, match=says) as refused:
        chat.ask(named, provider)
    assert refused.value.refusal.reason == "pinned_elsewhere" and chat.places() == []


def test_a_conversation_on_the_pcs_own_login_asks_a_child_of_another_program(chat: Conversation) -> None:
    chat.on(None)
    admission = chat.ask(None, "codex")
    chat.turn_comes(admission.run_id, None)
    assert chat.ran_in(admission.run_id) == "" and reg.get_run(admission.run_id).provider == "codex"


def test_a_start_its_conversations_move_refuses_in_line_is_told_to_its_asker_once(chat: Conversation, monkeypatch: pytest.MonkeyPatch) -> None:
    """The one refusal a login can still make in line: asked on another program while on the PC's own login, pinned meanwhile."""
    sent: list[tuple[str, str]] = []

    def deliver(run_id, message, **_said):
        sent.append((run_id, message))
        return spawn_line.messaging.Delivery(state="queued", text="Queued.", run_id=run_id)

    monkeypatch.setattr(spawn_line.messaging, "deliver_message", deliver)
    chat.on(None)
    admission = chat.ask(None, "codex")
    chat.moved("x")
    chat.turn_comes(admission.run_id, None)
    for _ in range(2):
        chat.line.report_lost()
    assert reg.get_run(admission.run_id) is None and [run_id for run_id, _ in sent] == [chat.parent]
    assert "claude login" in sent[0][1]
