"""One computer signed out of an account and signed in to another: what it kept for the first is out of the second's reach
(`galaius.account.holdings`), and back for the first when it signs in again. Everything runs on a throwaway home."""

import asyncio
import json
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from galaius_core import MACHINE_AGENT_REQUESTS, PROJECTS_ROOT, AgentRefused, MachineWorkspaceJob, PortSpec, ScreenPasskey
from pydantic import SecretStr

from galaius.account import login as account_login
from galaius.account.holdings import AccountHoldings
from galaius.agents import registry as reg
from galaius.agents.catalog.connection import CatalogConnection
from galaius.agents.limits.subscriptions import Subscription
from galaius.agents.turns.followup import FollowUps
from galaius.diagnostics.error_reports import MachineErrorReports
from galaius.desktop.screen.switch import ScreenSwitch
from galaius.desktop.screen.trust import ScreenTrustFile
from galaius.host.paths import UserPaths
from galaius.host.processes import process_started
from galaius.machine.agents import MachineAgents
from galaius.machine.connection import problems
from galaius.machine.connection.config import MachineConfig
from galaius.machine.connection.runner import MachineRunner
from galaius.machine.places.place_reviews import PlaceReviews
from galaius.machine.service import MACHINE_SERVICE
from galaius.machine.web_runs import WebRun, WebRuns
from galaius.workflows.functions import FunctionEntry, FunctionRegistry

SERVER = "https://galaius.example.org"
COMPANY = uuid4()


class Computer:
    """A computer whose server lets in whoever `sign_in` names, and answers its sign-out as `names_him` says."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.approver, self.company, self.names_him, self.holds = "", COMPANY, False, True
        for name, value in {"skew": lambda _self, http: None, "start": lambda _self, http, runs, replaces=None: SimpleNamespace(
                                verification_uri_complete="https://x/link", user_code="ABCD-EFGH", expires_in=600, match="47"),
                            "wait": lambda _self, http, started, current=None: self.issued(), "online": lambda _self, http, machine, key: True,
                            "revoke": lambda _self, http, key: {"machine": True} | ({"approved_by": self.approver} if self.names_him else {}),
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
        return MachineRunner().load()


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
        working = {"pid": sleeper.pid, "process_started": process_started(sleeper.pid), "lifecycle_token": uuid4().hex}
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
        AccountHoldings().path.unlink()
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
