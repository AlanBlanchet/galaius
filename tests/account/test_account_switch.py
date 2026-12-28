"""One computer signed out of an account and signed in to another: what it kept for the first is out of the second's reach
(`galaius.account.holdings`), and back for the first when it signs in again. Everything runs on a throwaway home."""

import asyncio
import json
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from galaius_core import MACHINE_AGENT_REQUESTS, PROJECTS_ROOT, AgentRefused, MachineWorkspaceJob, PortSpec, ScreenPasskey
from pydantic import SecretStr

from galaius.account import login as account_login
from galaius import editor_hook
from galaius.account.holdings import WEB_SESSION, AccountHoldings
from galaius.agents import agent_queue, messaging
from galaius.agents import registry as reg
from galaius.agents.catalog.connection import CatalogConnection
from galaius.agents.conversations import ConversationAnswers
from galaius.agents.limits.subscriptions import Subscription
from galaius.agents.providers import PROJECT_SETTINGS_OFF
from galaius.agents.spawn_line import Place, Spawn, SpawnLine
from galaius.agents.turns import handback
from galaius.agents.turns.followup import FollowUps
from galaius.agents.turns.session_stops import SessionStops
from galaius.diagnostics.error_reports import MachineErrorReports
from galaius.desktop.screen.switch import ScreenSwitch
from galaius.desktop.screen.trust import ScreenTrustFile
from galaius.host.paths import UserPaths
from galaius.host.processes import process_started
from galaius.machine.agents import MachineAgents
from galaius.machine.connection import problems
from galaius.machine.connection.config import MachineConfig
from galaius.machine.connection.runner import MachineRunner
from galaius.machine.editors import claude_projects, inbox_beside
from galaius.machine.places.place_reviews import PlaceReviews
from galaius.machine.service import MACHINE_SERVICE
from galaius.machine.web_runs import WebRun, WebRuns
from galaius.server.tools import agents as agents_tools
from galaius.workflows.functions import FunctionEntry, FunctionRegistry

SERVER = "https://galaius.example.org"
COMPANY = uuid4()


class Computer:
    """A computer whose server lets in whoever `sign_in` names, and answers its sign-out as `names_him` says."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.approver, self.company, self.names_him, self.holds, self.machine = "", COMPANY, False, True, None
        self.signs_out: dict | None = None   # what the server answers a sign-out, when not what an honest one does
        for name, value in {"skew": lambda _self, http: None, "start": lambda _self, http, runs, replaces=None: SimpleNamespace(
                                verification_uri_complete="https://x/link", user_code="ABCD-EFGH", expires_in=600, match="47"),
                            "wait": lambda _self, http, started, current=None: self.issued(), "online": lambda _self, http, machine, key: True,
                            "revoke": lambda _self, http, key: self.signs_out or {"machine": str(self.machine)} | ({"approved_by": self.approver} if self.names_him else {}),
                            "holds": lambda _self, machine: self.holds, "opened": staticmethod(lambda url: False)}.items():
            monkeypatch.setattr(account_login.AccountLogin, name, value)
        monkeypatch.setattr(account_login.AccountLogin, "synced", staticmethod(lambda connection: ""))
        monkeypatch.setattr(MachineConfig, "page", lambda _self, http: "")
        for name in ("install", "remove", "stop"):
            monkeypatch.setattr(type(MACHINE_SERVICE), name, lambda _self: None)
        monkeypatch.setattr(type(MACHINE_SERVICE), "after_logout", lambda _self: True)

    def issued(self) -> SimpleNamespace:
        return SimpleNamespace(workspace=SimpleNamespace(id=self.company, name="Company"), approved_by=self.approver, machine=SimpleNamespace(id=uuid4(), name="pc"),
                               machine_token=SecretStr(uuid4().hex * 2), **{"api_key": SimpleNamespace(**{"secret": SecretStr(uuid4().hex * 2)})})

    def sign_in(self, approver: str, company: UUID = COMPANY) -> MachineConfig:
        self.approver, self.company = approver, company
        account_login.login(SERVER, allow_runs=False, open_browser=False, agents=True)
        config = MachineRunner().load()
        self.machine = config.machine_id
        return config


@pytest.fixture
def computer(monkeypatch: pytest.MonkeyPatch) -> Computer:
    (Path.home() / "dev").mkdir()

    def queued(*_args, **_named) -> None:
        raise RuntimeError("the message reached the run")   # no agent program is started here
    monkeypatch.setattr(FollowUps, "send", queued)
    monkeypatch.setattr(MachineErrorReports, "_ask", lambda _self, config, kept: kept)   # nor any server asked
    return Computer(monkeypatch)


def _function() -> None:
    FunctionRegistry().save((FunctionEntry(name="price", description="Reads a price", version="0" * 64, kind="shell", command=("true",), permission="read_only",
                                           ports=(PortSpec(name="out", direction="output", value_type="any"),)),))


def _agents(config: MachineConfig) -> MachineAgents:
    """What answers the web for the account signed in now, as its link builds it."""
    return MachineRunner()._agents(config)


def _ask(config: MachineConfig, op: str, **fields):
    request = MACHINE_AGENT_REQUESTS.validate_python({
        "id": str(uuid4()), "machine": {"id": str(config.machine_id)}, "workspace_id": str(config.workspace_id), "op": op, "initiator_account": str(uuid4()),
        "expires_at": (datetime.now(UTC) + timedelta(seconds=30)).isoformat(), "signature": "0" * 64, **fields})
    return asyncio.run(_agents(config).answer(request))


class Left:
    """What an account did on this computer from the web: a conversation at work that went on in a second run, a file each kept,
    one more file an editor's run handed to a draft, a coding-agent login, a project, a write to review, a passkey, a function."""

    def __init__(self, config: MachineConfig, sleeper: subprocess.Popen) -> None:
        session = MachineAgents.web_session(str(config.machine_id))
        self.first, self.next, self.editor = (str(uuid4()) for _ in range(3))
        working = {"pid": sleeper.pid, "pid_started": process_started(sleeper.pid), "lifecycle_token": uuid4().hex}
        for run_id, under, more in ((self.first, session, {"successor": self.next, "exit_code": 0}), (self.next, session, working), (self.editor, str(uuid4()), {"exit_code": 0})):
            reg.save_run(reg.AgentRun(run_id=run_id, provider="claude", name="r", cwd=str(Path.home() / "dev"), session_id=under, started_at=time.time(), **more))
        self.runs = WebRuns.in_folder(UserPaths.config())
        self.runs.add(WebRun(run_id=self.first, root=PROJECTS_ROOT, path="offers"))
        self.files = {run_id: reg.RunFiles.keep(run_id, f"%PDF- {run_id}".encode(), ".pdf") for run_id in (self.first, self.next, self.editor)}
        reg.RunFiles.hand_over(self.editor, self.files[self.editor], config.machine_id)
        self.login = Subscription.create(uuid4(), "claude").id
        self.project = UserPaths.projects() / "offers"
        self.project.mkdir(parents=True)
        (self.project / "price.txt").write_text("12")
        self.job = MachineWorkspaceJob(id=uuid4(), root=PROJECTS_ROOT, name="offers", state="ready", source="copy", started_at=datetime.now(UTC))
        MachineRunner()._workspace_jobs.put(self.job)
        self.review = PlaceReviews.default().stage_file("dev", Path.home() / "dev", ("note.md",), b"hers", origin="agent", run_id=None)
        ScreenTrustFile().pin(ScreenPasskey(credential_id="a" * 24, public_key="b" * 88, algorithm=-7))
        ScreenSwitch().turn_on()
        _function()
        problems.drafts().prepare(config, "exception", "it failed", ("her log line",), ())

    def reached(self, config: MachineConfig) -> set[str]:
        """What the web gets of it from this computer, signed in as `config`; "message" and "stop": the run is found, whatever then keeps it."""
        got = {"list"} if self.first in {str(run.run_id) for run in _ask(config, "runs").runs} else set()
        for name, op, fields in (("read", "tail", {}), ("log", "logs", {}), ("message", "send", {"text": "go on"}), ("stop", "stop", {})):
            try:
                _ask(config, op, run_id=self.first, **fields)
                got.add(name)
            except Exception as error:   # noqa: BLE001 — refused as unknown, or found and refused further on
                if "not started from the web" not in str(error):
                    got.add(name)
        for name, run_id in (("file", self.first), ("file of the run that took over", self.next), ("file handed to a draft", self.editor)):
            try:
                _ask(config, "media", run_id=run_id, name=self.files[run_id])
                got.add(name)
            except AgentRefused:
                pass
        if self.login in {found.id for found in Subscription.all()} or Subscription.signed_in(self.login):
            got.add("coding-agent login")
        if "offers" in {entry.name for entry in _ask(config, "folders", root=PROJECTS_ROOT).entries} if UserPaths.projects().is_dir() else False:
            got.add("project")
        for name, op, fields in (("project's folder", "folders", {"root": PROJECTS_ROOT, "path": "offers"}), ("project's file", "file", {"root": PROJECTS_ROOT, "base": "offers", "path": "price.txt"})):
            try:
                _ask(config, op, **fields)
                got.add(name)
            except PermissionError:
                pass
        got |= {"project's job"} if _ask(config, "workspaces").workspaces else set()
        got |= {"review"} if PlaceReviews.default().list() else set()
        got |= {"passkey"} if ScreenTrustFile().read().trusted else set()
        got |= {"function"} if FunctionRegistry().load() else set()
        return got | ({"error report"} if problems.drafts().drafts() else set()) | ({"screen on"} if ScreenSwitch().live() else set())


#: What signing out drops for good, whoever signs in next: both are asked again on the computer.
ONCE = {"error report", "screen on"}


@pytest.fixture
def sleeper():
    """A real process of its own session, standing for a run at work: never a made-up number a stop would signal."""
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"], start_new_session=True)
    yield process
    process.kill()
    process.wait()


@pytest.mark.parametrize("then, company, back", [
    ("her", COMPANY, True), ("Her", COMPANY, True), ("him", COMPANY, False), ("him", uuid4(), False), ("her", uuid4(), False)],
    ids=["same account", "same account, its address written otherwise", "another account of the same company", "another account", "the same person, another company"])
@pytest.mark.parametrize("leaving", ["signed out", "removed on the web, never signed out", "enrolled by an older galaius", "older, its server naming her at sign-out"])
def test_the_next_account_reaches_nothing_of_the_one_before_and_the_same_one_finds_it_back(
        computer: Computer, monkeypatch: pytest.MonkeyPatch, sleeper: subprocess.Popen, leaving: str, then: str, company: UUID, back: bool) -> None:
    before = computer.sign_in("her")
    if "older" in leaving:   # no record of who was let in
        AccountHoldings()._file.drop()
    computer.names_him = "naming" in leaving
    left = Left(before, sleeper)
    everything = left.reached(before)
    assert len(everything) == 18, sorted(everything)
    left.runs.add(WebRun(run_id=left.first, root=PROJECTS_ROOT, path="offers"))
    if leaving == "removed on the web, never signed out":
        computer.holds = False
    else:
        account_login.logout()
        assert not MachineRunner.default_config_path().exists() and CatalogConnection.load() is None
    after = computer.sign_in(then, company)
    assert after.machine_id != before.machine_id
    known = back and leaving != "enrolled by an older galaius"   # nobody said who she was: closed to everyone, still on this computer
    dropped = set() if leaving == "removed on the web, never signed out" else ONCE   # her place here never ended: nothing was put away
    assert left.reached(after) == (everything - dropped if known else set())
    assert (reg.get_run(left.next).status == "running") == (dropped == set() and known), "its run at work was stopped as the account left"
    assert (left.project / "price.txt").read_text() == "12" and (Subscription.root() / str(left.login)).is_dir(), "nothing of hers is deleted or moved"
    if not known:
        kept = AccountHoldings().folder / "signed-out"
        assert [json.loads(found.read_text())[0]["run_id"] for found in kept.rglob("machine-agent-runs.json")] == [left.first]


def test_what_a_run_was_given_is_kept_for_no_one_once_its_account_leaves(computer: Computer) -> None:
    """The tools a person gave an agent, written for a run's first tool list (their names, what they do): another account
    signing in here found them on disk, for up to thirty days."""
    from galaius.mcp.announcement import GatewayServed, GatewayToolWire, McpAnnouncement

    computer.sign_in("her")
    run = str(uuid4())
    McpAnnouncement.record_gateway(GatewayServed(given_roles=("director",)))
    McpAnnouncement.record_given(run, (GatewayToolWire(name="ext__crm__find", description="Finds a customer of hers.", inputSchema={"type": "object"}),))
    assert McpAnnouncement.given_path(run).is_file() and McpAnnouncement.given_path(run).parent.parent == AccountHoldings().folder
    account_login.logout()
    assert not McpAnnouncement.given_path(run).parent.exists() and not McpAnnouncement.gateway_path().exists()


def test_the_first_account_finds_its_own_back_after_another_worked_here(computer: Computer, sleeper: subprocess.Popen) -> None:
    left = Left(before := computer.sign_in("her"), sleeper)
    everything = left.reached(before)
    account_login.logout()
    his = computer.sign_in("him")
    WebRuns.in_folder(UserPaths.config()).add(WebRun(run_id=(own := uuid4()), root="dev"))
    assert left.reached(his) == set()
    account_login.logout()
    hers = computer.sign_in("her")
    assert left.reached(hers) == everything - ONCE and str(own) not in {str(run.run_id) for run in left.runs.read()}


@pytest.mark.parametrize("then, resumed", [("her", True), ("him", False)])
def test_a_run_a_cut_stopped_goes_on_by_itself_only_for_the_account_it_worked_for(computer: Computer, monkeypatch: pytest.MonkeyPatch, then: str, resumed: bool) -> None:
    before = computer.sign_in("her")
    run = reg.AgentRun(run_id=str(uuid4()), provider="claude", name="r", cwd=str(Path.home()), session_id=MachineAgents.web_session(str(before.machine_id)), started_at=time.time())
    reg.save_run(run)
    account_login.logout()
    agents, claimed = _agents(computer.sign_in(then)), []
    monkeypatch.setattr(reg, "schedule_resumes", lambda: [(run, reg.CutOwed("process_gone", "itself", None))])
    monkeypatch.setattr(reg, "claim_resume", lambda run_id, **_: claimed.append(run_id))
    asyncio.run(agents.resume_paused())
    assert claimed == ([run.run_id] if resumed else [])


def test_what_cannot_be_put_away_keeps_another_account_out(computer: Computer, monkeypatch: pytest.MonkeyPatch, sleeper: subprocess.Popen, capsys: pytest.CaptureFixture[str]) -> None:
    left = Left(computer.sign_in("her"), sleeper)
    from galaius.account import holdings
    replace = type(holdings.PRIVATE_FILES).replace

    def held_open(self, source: Path, target: Path) -> None:
        if "signed-out" in target.parts:
            raise PermissionError("held by another program")
        replace(self, source, target)

    monkeypatch.setattr(type(holdings.PRIVATE_FILES), "replace", held_open)
    account_login.logout()
    assert "held by another program" in capsys.readouterr().err
    with pytest.raises(account_login.LoginError, match="not signed in"):
        computer.sign_in("him")
    assert not MachineRunner.default_config_path().exists()
    monkeypatch.setattr(type(holdings.PRIVATE_FILES), "replace", replace)
    assert left.reached(computer.sign_in("him")) == set()


def test_a_first_sign_in_puts_nothing_away_and_a_moved_server_keeps_the_account(computer: Computer, sleeper: subprocess.Popen) -> None:
    _function()
    before = computer.sign_in("her")
    assert FunctionRegistry().load() and not (AccountHoldings().folder / "signed-out").exists()
    left = Left(before, sleeper)
    everything = left.reached(before)
    moved = MachineRunner().update(lambda current: current.model_copy(update={"server_url": "https://moved.example.org"}))
    assert left.reached(moved) == everything and AccountHoldings().read().held.server == "https://moved.example.org"


def _web_run(config: MachineConfig, sleeper: subprocess.Popen | None = None, **more) -> reg.AgentRun:
    """A run this computer started from the web while signed in as `config`: at work when it has a process, else ended."""
    if sleeper is not None:
        sleeper.poll()   # one an earlier sign-out ended is taken off the process table: macOS gives it a pid and no start
    state = {"finished_at": time.time() - 50, "exit_code": 0, "status": "done"} if sleeper is None else {
        "pid": sleeper.pid, "pid_started": process_started(sleeper.pid), "status": "running"}
    run = reg.AgentRun(**({"run_id": str(uuid4()), "provider": "claude", "name": "r", "agent": "tester", "definition_path": "x", "cwd": str(Path.home() / "dev"),
                           "provider_session_id": str(uuid4()), "session_id": MachineAgents.web_session(str(config.machine_id)),
                           "started_at": time.time() - 100, "lifecycle_token": uuid4().hex} | state | more))
    reg.save_run(run)
    return run


def _wait_for(run: reg.AgentRun) -> str:
    """A message queued for `run`, not delivered yet."""
    with reg.record_lock(run.run_id):
        return agent_queue.enqueue_locked(run.run_id, message_id=str(uuid4()), sender=reg.PERSON_SENDER, turn=agent_queue.MessageTurn()).id


def _reported(run: reg.AgentRun) -> None:
    watch = handback.EndWatch()
    watch.tick()
    watch.grouping = dict.fromkeys(watch.grouping, 0)
    watch.tick()


def _launched(run: reg.AgentRun) -> bool:
    """One more run recorded for `run`'s conversation, as its launch does once its program runs."""
    try:
        reg.register(run_id=str(uuid4()), pid=None, provider="claude", name="r", session_id=run.session_id)
        return True
    except PermissionError:
        return False


#: Everything that starts a turn, or a run, with nobody asking: what it does for `run`, whether that starts something.
STARTS = {
    "its agent's report wakes it": lambda run, started: _reported(run),
    "a message that waited": lambda run, started: agent_queue.revive_orphans(),
    "its dispatcher handed it again": lambda run, started: messaging.start_dispatcher(run.run_id, {}),
    "a dispatcher already on it": lambda run, started: started.extend(["claimed"] if _claims(run) else []),
    "a launch under way": lambda run, started: started.extend(["launched"] if _launched(run) else []),
}


def _claims(run: reg.AgentRun) -> bool:
    with reg.record_lock(run.run_id):
        return agent_queue.claim_next_locked(run.run_id) is not None


@pytest.mark.parametrize("taken", [False, True], ids=["started here", "an older galaius took it from another computer"])
@pytest.mark.parametrize("how", STARTS)
@pytest.mark.parametrize("then, starts", [("her", True), ("him", False), (None, False)], ids=["she is back", "he is here", "nobody is"])
def test_nothing_of_an_account_starts_by_itself_while_it_is_away(computer: Computer, monkeypatch: pytest.MonkeyPatch, sleeper: subprocess.Popen, how: str,
                                                                 then: str | None, starts: bool, taken: bool) -> None:
    before = computer.sign_in("her")
    under = {"session_id": None} if taken else {}   # its record named no session, nor its agent's
    run = _web_run(before, agent="tech-lead", **under)
    child = _web_run(before, sleeper, parent_run_id=run.run_id, asked_by=(run.run_id,), **under)
    WebRuns.in_folder(UserPaths.config()).add(WebRun(run_id=UUID(run.run_id), root="dev", carried_from="pc2" if taken else None))
    started: list[str] = []
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda run_id, **_: started.append(run_id) or 1)
    monkeypatch.setattr(messaging, "check_deliverable", lambda run_id, **_: (reg.get_run(run_id), None))   # its role is in the catalog, no server asked
    monkeypatch.setattr(messaging, "policy_for_continuation", lambda *_, **__: ("tech-lead", None, "m", None))
    handback.EndWatch().tick()
    if how != "its agent's report wakes it":
        _wait_for(run)
    account_login.logout()
    assert reg.get_run(child.run_id).status == "stopped"
    if then is not None:
        computer.sign_in(then)
    started.clear()
    STARTS[how](reg.get_run(run.run_id), started)
    assert bool(started) == starts, "what waited is lost" if starts else f"started for another account: {started}"


def test_an_agent_dispatcher_already_running_leaves_her_message_waiting(computer: Computer) -> None:
    run = _web_run(computer.sign_in("her"))
    item = _wait_for(run)
    account_login.logout()
    computer.sign_in("him")
    agent_queue.dispatch(run.run_id)   # returns: it holds nothing of hers, and waits on nothing
    assert [(kept.id, kept.state) for kept in agent_queue.items_seen(run.run_id)] == [(item, "pending")] and reg.get_run(run.run_id).status == "done"


@pytest.mark.parametrize("when", ["waiting as she leaves", "put in line as she left"])
def test_a_spawn_waiting_in_line_leaves_it_with_its_account(computer: Computer, monkeypatch: pytest.MonkeyPatch, when: str) -> None:
    run = _web_run(computer.sign_in("her"))
    held: list[str] = []
    monkeypatch.setattr(SpawnLine, "_hold", lambda _self, run_id, spawn, asker: held.append(run_id))

    def queue() -> str:
        with SpawnLine.here()._places() as places:   # as its parent asked it: under its conversation, or under its parent alone
            places.append(Place(run_id=(run_id := str(uuid4())), asked_at=time.time(), state="waiting", parent_run_id=run.run_id, holder=0, holder_started=None,
                                spawn=Spawn(task="her brief", agent="tester", cwd=str(Path.home() / "dev"), parent_run_id=run.run_id)))
        return run_id
    waiting = queue() if when == "waiting as she leaves" else None
    account_login.logout()
    if waiting is not None:
        assert not SpawnLine.here()._places_seen()
    computer.sign_in("him")
    late = queue()
    assert SpawnLine.here()._turn(late) == "gone"   # its waiter looks
    queue()
    SpawnLine.here().revive()
    assert not held and not SpawnLine.here()._places_seen()


def test_her_run_on_no_list_is_stopped_and_one_that_cannot_be_keeps_another_account_out(
        computer: Computer, monkeypatch: pytest.MonkeyPatch, sleeper: subprocess.Popen, capsys: pytest.CaptureFixture[str]) -> None:
    run = _web_run(computer.sign_in("her"), sleeper)
    monkeypatch.setattr(WebRuns, "STOPPED_WITHIN", 0.2)
    with monkeypatch.context() as broken:
        broken.setattr(reg, "stop", lambda *_, **__: False)
        account_login.logout()
        assert f"still at work, though asked to stop: {run.run_id[:8]}" in capsys.readouterr().err
        with pytest.raises(account_login.LoginError, match="not signed in"):
            computer.sign_in("him")
        assert not MachineRunner.default_config_path().exists() and sleeper.poll() is None


@pytest.mark.skipif(sys.platform == "win32", reason="a forced end there: no process outlives its stop")
def test_an_agent_that_ignores_its_stop_keeps_him_out_at_every_try(computer: Computer, monkeypatch: pytest.MonkeyPatch) -> None:
    before = computer.sign_in("her")
    deaf = subprocess.Popen([sys.executable, "-c", "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print(1, flush=True); time.sleep(600)"],
                            start_new_session=True, stdout=subprocess.PIPE)
    try:
        deaf.stdout.read(1)
        run = _web_run(before, deaf)
        monkeypatch.setattr(WebRuns, "STOPPED_WITHIN", 0.2)
        account_login.logout()
        for _ in range(2):   # the first try left it recorded as stopped, its process alive
            with pytest.raises(account_login.LoginError, match=f"still at work, though asked to stop: {run.run_id[:8]}"):
                computer.sign_in("him")
    finally:
        deaf.kill()
        deaf.wait()
        deaf.stdout.close()
    computer.sign_in("him")


def test_what_her_ended_turn_left_running_is_stopped(computer: Computer, sleeper: subprocess.Popen) -> None:
    _web_run(computer.sign_in("her"), sleeper, status="done", finished_at=time.time())
    account_login.logout()
    computer.sign_in("him")
    assert sleeper.wait(timeout=5) is not None


def test_a_refused_switch_leaves_the_account_here_at_work(computer: Computer, monkeypatch: pytest.MonkeyPatch, sleeper: subprocess.Popen) -> None:
    left = Left(before := computer.sign_in("her"), sleeper)
    everything, computer.holds = left.reached(before), False   # removed on the web, never signed out here
    with monkeypatch.context() as broken:
        broken.setattr(WebRuns, "stop_every", lambda *_: ("still-at-work",))
        with pytest.raises(account_login.LoginError, match="still-at"):
            computer.sign_in("him")
    assert MachineRunner().load().machine_id == before.machine_id and not AccountHoldings().others(MachineAgents.web_session(str(before.machine_id)))
    assert left.reached(before) == everything
    assert left.reached(computer.sign_in("him")) == set()


async def _tools(*runs: reg.AgentRun) -> list[str]:
    """What an agent's tools answer: this computer's agents, then each of `runs`' events."""
    return [await agents_tools.agent_list(all_sessions=True), *[await agents_tools.agent_events(run.run_id) for run in runs]]


def test_the_conversation_search_finds_only_the_web_conversations_of_the_account_here(computer: Computer, sleeper: subprocess.Popen) -> None:
    def talk(config: MachineConfig, word: str) -> reg.AgentRun:
        run = _web_run(config, task=f"zebra {word}")
        (reg.agents_dir() / f"{run.run_id}.jsonl").write_text(json.dumps({"kind": "text", "text": f"zebra answer {word}", "at": time.time()}) + "\n")
        return run

    def found(config: MachineConfig, *runs: reg.AgentRun) -> list[bool]:
        """Whether an agent of the account here (then this computer's user himself) finds and reads each, and lists it."""
        asking = _web_run(config, sleeper)
        seen = []
        listed, *told = asyncio.run(_tools(*runs))
        assert [run.run_id[:8] in listed for run in runs] == ["no agent run" not in said for said in told]
        seen_listed = [run.run_id[:8] in listed for run in runs]
        for environment in ({"GALAIUS_PARENT_RUN_ID": asking.run_id}, {}):
            answers = ConversationAnswers(environment=environment, cwd=str(Path.home() / "dev"))
            search = answers.search("zebra", every_project=not environment)
            for run in runs:
                read = run.run_id[:8] in search
                assert ("no conversation" not in answers.read(run.run_id)) == read
                seen.append(read)
        assert seen[:len(runs)] == seen[len(runs):] == seen_listed
        return seen[:len(runs)]
    hers = talk(before := computer.sign_in("her"), "hers")
    assert found(before, hers) == [True]
    account_login.logout()
    his = talk(after := computer.sign_in("him"), "his")
    assert found(after, hers, his) == [False, True]
    account_login.logout()
    assert found(computer.sign_in("her"), hers, his) == [True, False]


@pytest.mark.parametrize("change, approver, kept", [
    ({}, None, True), ({}, "her", True), ({}, "him", False), ({"server_url": "https://other.example.org"}, None, False), ({"workspace_id": uuid4()}, None, False)],
    ids=["written again", "hers again", "another approver", "another server", "another company"])
def test_the_computers_id_alone_makes_no_account_the_same(computer: Computer, change: dict, approver: str | None, kept: bool) -> None:
    run = _web_run(before := computer.sign_in("her"))
    (runs := WebRuns.in_folder(UserPaths.config())).add(WebRun(run_id=UUID(run.run_id), root="dev"))
    MachineRunner().save(before.model_copy(update=change), approved_by=approver)
    assert [str(entry.run_id) for entry in runs.read()] == ([run.run_id] if kept else [])


@pytest.mark.parametrize("answer, known", [
    ({"approved_by": "her"}, True), ({"approved_by": ""}, False), ({"approved_by": {"x": 1}}, False), ({"approved_by": "her", "machine": str(uuid4())}, False),
    ({"approved_by": "her", "machine": None}, False)], ids=["hers", "empty", "not a name", "another computer's key", "no computer"])
def test_a_sign_out_names_its_account_only_for_this_very_computer(computer: Computer, answer: dict, known: bool) -> None:
    run = _web_run(before := computer.sign_in("her"))
    WebRuns.in_folder(UserPaths.config()).add(WebRun(run_id=UUID(run.run_id), root="dev"))
    AccountHoldings()._file.drop()   # enrolled by an older galaius
    computer.signs_out = {"machine": str(before.machine_id)} | answer
    account_login.logout()
    computer.sign_in("her")
    assert bool(WebRuns.in_folder(UserPaths.config()).read()) == known


@pytest.mark.parametrize("record, why", [("damaged", "record of the accounts .* cannot be read"), ("gone", "machine-accounts.json is gone")])
def test_a_record_that_does_not_read_or_is_gone_opens_nothing(computer: Computer, record: str, why: str) -> None:
    run = _web_run(computer.sign_in("her"))
    AccountHoldings().path.write_text("{") if record == "damaged" else AccountHoldings().path.unlink()
    assert AccountHoldings().others(run.session_id) and not AccountHoldings().others(str(uuid4()))
    computer.holds = False
    with pytest.raises(account_login.LoginError, match=why):
        computer.sign_in("him")


def test_projects_put_here_whose_list_is_gone_start_nothing(computer: Computer) -> None:
    """Without the list, a project from the web would read as one its owner wrote: its own agent settings would load."""
    config = computer.sign_in("her")
    folder = UserPaths.projects() / "offers"
    folder.mkdir(parents=True)
    runner = MachineRunner()
    assert _agents(config).folder_marks(folder) == {}, "never had one: as today"
    runner._workspace_jobs.put(MachineWorkspaceJob(id=uuid4(), root=PROJECTS_ROOT, name="offers", state="ready", source="copy", started_at=datetime.now(UTC)))
    assert _agents(config).folder_marks(folder)[PROJECT_SETTINGS_OFF] == "1"
    runner._workspace_jobs.path.unlink()
    for asked in (lambda: _agents(config).folder_marks(folder), lambda: _agents(config).environment_in(Path.home() / "dev"), lambda: _ask(config, "workspaces")):
        with pytest.raises(ValueError, match="machine-workspaces.json is gone.*no agent starts from the web"):
            asked()


@pytest.mark.parametrize("state", ["gone", "{", "null"])
@pytest.mark.parametrize("name", ["machine-accounts.json", "machine-workspaces.json"])
def test_the_link_comes_up_at_each_start_whichever_record_does_not_read(computer: Computer, monkeypatch: pytest.MonkeyPatch, name: str, state: str) -> None:
    """Else the PC is only offline to its owner, and nothing tells him why. An earlier Galaius's projects wait where they are:
    moved while their record does not read, they would come back unmarked once it does."""
    config = computer.sign_in("her")
    MachineRunner()._workspace_jobs.put(MachineWorkspaceJob(id=uuid4(), root=PROJECTS_ROOT, name="offers", state="ready", source="copy", started_at=datetime.now(UTC)))
    earlier = Path.home() / "galaius" / "projects" / "older"
    earlier.mkdir(parents=True)
    config = MachineRunner().update(lambda current: current.model_copy(update={"agent_roots": (*current.agent_roots, "galaius/projects")}))
    record = UserPaths.config() / name
    record.unlink() if state == "gone" else record.write_text(state)
    reached = []

    async def linked(_self, enrolled: MachineConfig) -> None:
        reached.append(enrolled.machine_id)
    monkeypatch.setattr(MachineRunner, "public_enrollment", lambda _self, enrolled: enrolled)
    monkeypatch.setattr(MachineRunner, "_connect", linked)
    monkeypatch.setattr(SessionStops, "install", lambda _self: "written")
    for _ in range(2):
        asyncio.run(MachineRunner().connect(config))
    assert reached == [config.machine_id] * 2 and earlier.is_dir()


def test_every_id_an_older_galaius_had_for_her_stays_hers_and_one_it_gives_him_later_is_his(computer: Computer) -> None:
    before = computer.sign_in("her")
    AccountHoldings()._file.drop()   # an older galaius keeps no record, and had signed her in once before under another id
    older = _web_run(before, session_id=f"{WEB_SESSION}{uuid4()}").session_id
    computer.names_him, session = True, MachineAgents.web_session(str(before.machine_id))
    account_login.logout()
    his = computer.sign_in("him")
    assert AccountHoldings().others(session) and AccountHoldings().others(older)
    relinked = his.model_copy(update={"machine_id": uuid4()})
    MachineRunner()._save(relinked)   # as an older galaius put back here signs him in
    assert not AccountHoldings().others(MachineAgents.web_session(str(relinked.machine_id)))
    account_login.logout()
    computer.sign_in("her")
    assert not AccountHoldings().others(session) and not AccountHoldings().others(older)


def test_a_closed_project_is_known_by_its_folder_until_one_is_made_anew(computer: Computer, sleeper: subprocess.Popen) -> None:
    left = Left(computer.sign_in("her"), sleeper)
    account_login.logout()
    agents = _agents(after := computer.sign_in("him"))
    (alias := Path.home() / "OFFERS").symlink_to(left.project)   # its name written otherwise, as a file system that ignores case takes it
    closed = AccountHoldings().closed_projects()
    assert AccountHoldings.within(alias, closed) and AccountHoldings.within(alias / "price.txt", closed) and not AccountHoldings.within(UserPaths.projects(), closed)
    assert agents.place(str(left.project)) == agents.place(str(left.project / "deep")) == ("", ""), "her editor conversations there are not listed"
    left.project.rename(Path.home() / "gone")
    assert agents.place(str(left.project)) == ("", ""), "her editor conversations there stay unlisted once it is gone"
    agents._workspaces()._placed(PROJECTS_ROOT, "offers", lambda folder, name: left.project.mkdir())
    assert agents.place(str(left.project)) == (PROJECTS_ROOT, "offers") and [entry.name for entry in _ask(after, "folders", root=PROJECTS_ROOT).entries] == ["offers"]
    account_login.logout()
    assert "project" not in left.reached(computer.sign_in("her")), "his, made after hers was gone"


def test_what_she_wrote_to_an_editor_session_is_taken_back(computer: Computer) -> None:
    run, session = _web_run(computer.sign_in("her")), str(uuid4())
    inbox = inbox_beside(claude_projects())
    inbox.parent.mkdir(parents=True, exist_ok=True)
    editor_hook.keep(inbox, session, str(uuid4()), "her words", who=editor_hook.PERSON, run=run.run_id)
    account_login.logout()
    assert not editor_hook.waiting(inbox, session) and not editor_hook.take(inbox, session)


@pytest.mark.parametrize("when", ["as she leaves", "once she has left"])
def test_a_project_her_link_still_makes_is_closed_to_him(computer: Computer, monkeypatch: pytest.MonkeyPatch, when: str) -> None:
    link = _agents(computer.sign_in("her"))._workspaces()   # kept: a link left running in a terminal
    UserPaths.projects().mkdir(parents=True)

    def make() -> None:
        link._placed(PROJECTS_ROOT, "late", lambda folder, name: (UserPaths.projects() / name).mkdir())
    making, stop = threading.Thread(target=make), WebRuns.stop_every
    if when == "as she leaves":   # her folder is there while her runs are stopped, its maker waiting for the sign-out to end
        monkeypatch.setattr(WebRuns, "stop_every", lambda self, session: (making.start(), time.sleep(0.5), stop(self, session))[-1])
    account_login.logout()
    monkeypatch.setattr(WebRuns, "stop_every", stop)
    if when == "once she has left":
        making.start()
    making.join(30)
    his = _ask(computer.sign_in("him"), "folders", root=PROJECTS_ROOT).entries
    assert not his and (UserPaths.projects() / "late").is_dir()
    account_login.logout()
    assert [entry.name for entry in _ask(computer.sign_in("her"), "folders", root=PROJECTS_ROOT).entries] == ["late"]


def test_a_file_handed_over_under_an_id_nobody_recorded_is_given_to_nobody(computer: Computer) -> None:
    """An older galaius switched this computer from her to him: her receipt names an id only her runs still show."""
    his = computer.sign_in("him")
    AccountHoldings()._file.drop()
    hers = uuid4()
    run = _web_run(his, session_id=MachineAgents.web_session(str(hers)))
    name = reg.RunFiles.keep(run.run_id, b"%PDF- hers", ".pdf")
    reg.RunFiles.hand_over(run.run_id, name, hers)
    computer.names_him = True
    account_login.logout()
    with pytest.raises(AgentRefused):
        _ask(again := computer.sign_in("him"), "media", run_id=run.run_id, name=name)
    assert hers not in AccountHoldings().linked_as(again.machine_id)


@pytest.mark.parametrize("fails", [False, True], ids=["", "a record held meanwhile"])
@pytest.mark.parametrize("listed", [True, False], ids=["its list read", "its list unreadable"])
@pytest.mark.parametrize("how", ["moved on to another computer", "handed on, at work", "handed on, a message waiting", "handed on by one an account names", "handed on, waiting in line"])
def test_what_followed_a_run_recorded_under_no_session_is_closed_with_it(computer: Computer, monkeypatch: pytest.MonkeyPatch, sleeper: subprocess.Popen,
                                                                         how: str, listed: bool, fails: bool) -> None:
    """What an older galaius took from another computer names no session, and neither does the run that took over from it."""
    before = computer.sign_in("her")
    after = str(uuid4())
    moved = how.startswith("moved")
    first = _web_run(before, **({} if "names" in how else {"session_id": None}), successor=None if moved else after, task="zebra hers")
    runs = WebRuns.in_folder(UserPaths.config())
    runs.add(WebRun(run_id=UUID(first.run_id), root="dev", carried_from="pc2", **({"moved_to": uuid4(), "moved_at": time.time()} if moved else {})))
    monkeypatch.setattr(SpawnLine, "_hold", lambda _self, run_id, spawn, asker: started.append(run_id))
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda run_id, **_: started.append(run_id) or 1)
    started: list[str] = []
    last = first
    if how == "handed on, waiting in line":
        with SpawnLine.here()._places() as places:
            places.append(Place(run_id=after, asked_at=time.time(), state="waiting", holder=0, holder_started=None, spawn=Spawn.relaunching(first)))
    elif not moved:
        last = _web_run(before, sleeper if "at work" in how else None, run_id=after, session_id=None, task="zebra hers")
    if "at work" not in how:
        _wait_for(last)
    if not listed:
        runs.path.write_text("{")
    with monkeypatch.context() as broken:
        if fails:
            broken.setattr(reg, "name_session", lambda *_: (_ for _ in ()).throw(OSError("record held")))
        account_login.logout()
        assert reg.get_run(last.run_id).status != "running"
        if fails:
            with pytest.raises(account_login.LoginError, match="record held"):
                computer.sign_in("him")
    computer.sign_in("him")
    started.clear()
    agent_queue.revive_orphans()
    messaging.start_dispatcher(last.run_id, {})
    SpawnLine.here().revive()
    assert not started and not SpawnLine.here()._places_seen() and not _claims(last)
    assert Spawn.relaunching(reg.get_run(first.run_id)).closed() and Spawn(task="t", cwd=".", continues=first.run_id)._session() == reg.get_run(first.run_id).session_id
    listing, *told = asyncio.run(_tools(first, last))
    assert last.run_id[:8] not in listing and all("no agent run" in said for said in told)
    assert "no conversation" in ConversationAnswers(environment={}, cwd=str(Path.home() / "dev")).read(last.run_id)
