"""The web drives agents on a machine only where, and only on what, its owner allowed there."""

import ast
import json
import os
import re
import sys
from collections.abc import Iterable
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import galaius
import pytest
from pydantic import ValidationError

import asyncio
import base64
import subprocess
import hashlib
import hmac
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from galaius_core import refusal_of, MACHINE_AGENT_REQUESTS, PcFeature, PcFeatures, PROJECTS_ROOT, AgentDeclined, AgentProviderState, MachineAgentAnswer, WebFull, MachineAgentModel, MachineAgentRequest, MachineAgentSettingsUpdate, MachineWorkspaceJob, SubscriptionLimits, WebLoad, MachineRef, ScreenAssertion, ScreenOffRequest, ScreenOpenRequest, ScreenReadiness, ScreenStatusRequest, LentPlaces
from galaius.desktop.screen.desk import ScreenDesk
from galaius.isolation.fence import FenceSpec, FenceTrialUnanswered
from galaius.machine.programs import AgentPrograms
from galaius import editor_hook
from galaius.host import file_lock
from galaius.prompts import projection
from galaius.agents import messaging
from galaius.agents import agent_queue
from galaius.agents import registry as reg
from galaius.agents.host import ConversationRefused
from galaius.agents.run import ModelUnavailable
from galaius.agents.limits.subscriptions import RunSubscription, Subscription, SubscriptionRefused
from galaius.machine.editors import ClaudeEditor, KeptLooks
from galaius.machine.agents import LISTED_RUNS, NO_REPLAY, OLDER_RUNS, LogRing, MachineAgents, MachineSessions, interaction_digest
from galaius.machine.editors import EditorConversations
from galaius.machine import web_runs
from galaius.machine.web_runs import OlderRuns, WebRun, WebRuns
from galaius.diagnostics.redaction import redact
from galaius_core import AGENT_PROGRAMS, AgentRefused, GitRemote, file_key, key_suffix
from galaius.config.user import UserConfig
from galaius.machine.connection import faults as machines
from galaius.diagnostics.error_reports import MachineErrorReports
from galaius.machine.connection import signing
from galaius.machine.connection.config import MachineConfig
from galaius.machine.connection.runner import MachineRunner
from galaius.agents.limits import admission, quota
from galaius.agents.policy import PolicyError
from galaius.agents.providers import UnsupportedToolPolicy
from galaius.agents.limits.subscriptions import SubscriptionCapped
from galaius.machine.projects.workspaces import KeptJob, MachineWorkspaces, WorkspaceJobs
from galaius.machine.projects.workspace_git import CloneFailure, Git, WorkspaceRefused
from galaius.machine.projects.workspace_copy import WorkspaceTransfers
from galaius.agents.providers import PROJECT_SETTINGS_OFF, PROVIDERS, UNTRUSTED_FOLDERS, ClaudeCodeProvider, LoginStatus
from galaius.machine.places.place_reviews import PlaceReviews
from galaius.host.private_files import PRIVATE_FILES
from galaius.host.processes import detached_options
from galaius.machine.projects.project_secrets import MARKER, ProjectEnv
from galaius_core.identity.sealing import SecretsSeal
from tests.support.agents import read_usage


@pytest.fixture
def base(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("GALAIUS_AGENTS_DIR", str(tmp_path / "registry"))
    root = tmp_path / "dev"
    for folder in ("sandbox-files", "project/src/deep", "project/.secret", "other"):
        (root / folder).mkdir(parents=True)
    (root / "project" / "outside").symlink_to(tmp_path)
    return root


def _config(base: Path, **settings) -> MachineConfig:
    return MachineConfig(server_url="http://127.0.0.1:8817", workspace_id=uuid4(), machine_id=uuid4(), token="t" * 40, permission_ceiling="full_access",
                         working_directory=base, **{"agent_roots": ("project",), "run_agents": True, **settings})


def _agents(base: Path, tmp_path: Path, cli: tuple[str, ...] = ("false",), **settings) -> MachineAgents:
    config = _config(base, **settings)
    return MachineAgents(roots=config.agent_roots_by_name(), permission=config.agent_permission, run_agents=config.run_agents, session="web-test",
                         continue_conversations=config.continue_conversations, answer_approvals=config.answer_approvals,
                         runs=WebRuns(path=tmp_path / "web-runs.json"), environment={"PATH": os.environ["PATH"]}, cli=cli,
                         workspaces=MachineWorkspaces(machine_id=config.machine_id, roots=config.agent_roots_by_name(), origins=config.clone_origins, jobs=WorkspaceJobs(path=tmp_path / "workspaces.json"),
                                                      environment={"PATH": os.environ["PATH"]}, working_directory=base,
                                                      transfers=WorkspaceTransfers(endpoint=lambda path: f"http://server{path}", headers={})))


def _answer(agents: MachineAgents, request: MachineAgentRequest):
    return asyncio.run(agents.answer(request))


def _request(op: str, config: MachineConfig | None = None, **fields) -> MachineAgentRequest:
    machine, workspace = (config.machine_id, config.workspace_id) if config else (uuid4(), uuid4())
    return MACHINE_AGENT_REQUESTS.validate_python({"id": str(uuid4()), "machine": {"id": str(machine)}, "workspace_id": str(workspace), "op": op, "initiator_account": str(uuid4()),
                                                   "expires_at": (datetime.now(UTC) + timedelta(seconds=30)).isoformat(), "signature": "0" * 64, **fields})


def _launches(monkeypatch: pytest.MonkeyPatch, run_id: UUID | None = None) -> list[dict]:
    """Every agent the web starts, as handed to the launcher (no agent CLI runs)."""
    seen: list[dict] = []

    async def launch(provider, task, **options):
        seen.append({"provider": provider, "task": task, "session": reg.resolve_session_id(), **options})
        return SimpleNamespace(run_id=str(run_id or uuid4()))

    monkeypatch.setattr("galaius.machine.agents.run_agent", launch)
    return seen


def test_a_start_hands_its_project_to_its_first_card(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The server knows no run by its id yet when that card is drawn: the project the start names is what its team is read by."""
    seen, project = _launches(monkeypatch), uuid4()
    with suppress(AgentRefused):   # no record behind this stand-in's answer
        _answer(_agents(base, tmp_path), _request("start", root="project", role="reviewer", text="read it", project=str(project)))
    assert [launched["project_id"] for launched in seen] == [project]


@pytest.mark.parametrize("fenced", [False, True])
def test_a_start_carrying_files_names_each_where_its_run_reads_it_and_a_refused_start_keeps_none(
        base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fenced: bool) -> None:
    """A run is told where each file is before its first turn, whatever tools its role lists: beside its record, or for a fenced one,
    which sees none of galaius's own folder, in the one folder its fence shows. A start that never got a run leaves no file behind."""
    fence = FenceSpec(working_directory=tmp_path, start=tmp_path, state=tmp_path / "fence-state") if fenced else None
    seen = _launches(monkeypatch)
    body, bodies = b"%PDF-1.7 what he dropped", []
    key = file_key(body, ".pdf")
    monkeypatch.setattr(WorkspaceTransfers, "pull_file", lambda self, asked, target: target.write_bytes(body))
    if fenced:
        monkeypatch.setattr(MachineAgents, "_prepare_start", lambda self, request, pinned: (base / "project", 0, fence, None))
    agents = _agents(base, tmp_path)

    def start():
        return _answer(agents, _request("start", root="project", role="reviewer", text="read it", files=[{"key": key, "name": "Devis.pdf"}]))

    with suppress(AgentRefused):   # no record behind this stand-in's answer
        start()
    run_id, task = seen[0]["run_id"], seen[0]["task"]
    assert task.startswith("read it") and key in task and "Devis.pdf" in task
    assert reg.RunFiles.path(run_id, key).read_bytes() == body
    (named,) = map(Path, re.findall(r"here: (\S+)", task))
    assert named.read_bytes() == body and named.suffix == ".pdf" and named.parent == (fence.joined if fenced else reg.agents_dir()) and ("open_file" in task) is not fenced

    async def refused(*_args, **_options):
        raise ValueError("no model answers")

    monkeypatch.setattr("galaius.machine.agents.run_agent", refused)
    before = {path.name for path in reg.agents_dir().glob("*.file.*")}
    with pytest.raises(RuntimeError, match="no model answers"):
        start()
    assert {path.name for path in reg.agents_dir().glob("*.file.*")} == before and not (fenced and fence.joined.exists())


@pytest.mark.parametrize(("roots", "usable", "refused"), [
    (("project",), ["project"], []),
    (("sandbox-files",), [], ["sandbox-files"]),          # the same folder as a sandbox
    ((".",), [], ["."]),                                     # around the sandbox (and the working directory itself)
    (("project/.secret",), [], ["project/.secret"]),         # hidden
    (("../",), [], ["../"]),                                 # above the working directory
])
def test_agent_roots_never_touch_a_sandbox(base: Path, tmp_path: Path, roots, usable, refused) -> None:
    config = _config(base, places={"sandbox-files": "sandbox"}).model_copy(update={"agent_roots": roots})
    found, refusals = config.usable_agent_roots()
    assert [path.relative_to(base.resolve()).as_posix() for path in found] == usable
    assert list(refusals) == refused


@pytest.mark.parametrize(("path", "allowed"), [("", True), ("src/deep", True), ("src/../../other", False), (".secret", False), ("outside", False), ("missing", False)])
def test_start_folder_stays_beneath_a_root(base: Path, tmp_path: Path, path: str, allowed: bool) -> None:
    agents = _agents(base, tmp_path)
    if allowed:
        assert agents.folder("project", path) == base.resolve() / "project" / path
    else:
        with pytest.raises(PermissionError):
            agents.folder("project", path)


@pytest.mark.parametrize("layout", ["below_home", "home_itself", "apart"])
@pytest.mark.parametrize(("taken", "landed"), [((), "kite"), (("kite",), "kite-2"), ((), "Elise-Cafe")])
def test_a_project_put_here_from_the_web_lands_in_the_hidden_galaius_folder_of_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, layout: str, taken: tuple[str, ...], landed: str) -> None:
    """Owner 11-17: « We should natively be able to do things from the ~/.galaius official install folder ! ... Projects should be
    created in there !!!! » (11-11: « not inside the dev project »): the projects folder is never derived from the working directory:
    below home (`~/dev`), home itself, or apart (`/srv/work`)."""
    home = tmp_path / "home" / "ada"
    base = {"below_home": home / "dev", "home_itself": home, "apart": tmp_path / "srv" / "work"}[layout]
    (base / "project").mkdir(parents=True)
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(home)), monkeypatch.setenv("USERPROFILE", str(home))
    projects = home.resolve() / ".galaius" / "projects"
    for name in taken:
        (projects / name).mkdir(parents=True)
    agents = _agents(base, tmp_path)
    name = "Elise-Cafe" if landed == "Elise-Cafe" else "kite"   # the web's folder name for « Élise Café » (accents dropped)
    job = _answer(agents, _request("workspace_create", root=PROJECTS_ROOT, name=name)).workspaces[0]
    assert (job.root, job.name, job.state) == (PROJECTS_ROOT, landed, "ready")
    assert agents.folder(PROJECTS_ROOT, landed) == projects / landed
    assert base == home or not agents.folder(PROJECTS_ROOT, landed).is_relative_to(base.resolve())   # never in the working directory
    assert [entry.name for entry in _answer(agents, _request("folders", root=PROJECTS_ROOT)).entries] == sorted((*taken, landed))


@pytest.mark.parametrize("plant", ["root_link", "root_file", "root_swapped", "child_link", "climb", "hidden_child", "web_named"])
def test_the_projects_folder_never_reaches_the_runners_own(base: Path, tmp_path: Path, plant: str) -> None:
    """Credentials, subscriptions and run logs (`~/.galaius`) stay out of reach however the projects folder is planted or named."""
    own, projects = tmp_path / ".galaius" / "subscriptions", tmp_path / ".galaius" / "projects"
    own.mkdir(parents=True)
    if plant == "root_link":
        projects.symlink_to(own)
    elif plant == "root_file":
        projects.write_text("")
    else:
        (projects / "kite").mkdir(parents=True)
    if plant == "child_link":
        (projects / "keys").symlink_to(own)
    agents = _agents(base, tmp_path, agent_roots=("project", ".galaius/subscriptions") if plant == "web_named" else ("project",))
    if plant == "root_swapped":
        (projects / "kite").rmdir(), projects.rmdir(), projects.symlink_to(own)
    path = {"child_link": "keys", "climb": "../../.galaius/subscriptions", "hidden_child": ".git"}.get(plant, "")
    if plant in ("root_link", "root_file"):
        assert PROJECTS_ROOT not in agents.roots
    elif plant == "web_named":
        assert set(agents.roots) == {"project", PROJECTS_ROOT}
    with pytest.raises(PermissionError):
        agents.folder(".galaius/subscriptions" if plant == "web_named" else PROJECTS_ROOT, path)


@pytest.mark.parametrize("plant", ["link", "file", "link_after_start"])
def test_a_galaius_folder_moved_away_refuses_projects_typed(base: Path, tmp_path: Path, plant: str) -> None:
    """`~/.galaius` replaced by a link (moved to another disk) or a file: the projects folder is never reached through it,
    and a project asked there is refused typed (`folder_closed`), never an untyped crash."""
    galaius, elsewhere = tmp_path / ".galaius", tmp_path / "elsewhere"
    (elsewhere / "projects").mkdir(parents=True)
    plant_it = lambda: galaius.symlink_to(elsewhere) if plant.startswith("link") else galaius.write_text("")
    if plant != "link_after_start":
        plant_it()
    agents = _agents(base, tmp_path)
    if plant == "link_after_start":
        assert PROJECTS_ROOT in agents.roots
        plant_it()
    else:
        assert PROJECTS_ROOT not in agents.roots
    with pytest.raises(AgentRefused) as refused:
        _answer(agents, _request("workspace_create", root=PROJECTS_ROOT, name="kite"))
    assert refused.value.refusal.reason == "folder_closed" and not any((elsewhere / "projects").iterdir())


@pytest.mark.parametrize("terminals", [True, False])
def test_every_feature_a_runner_names_is_read_by_the_server(terminals: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    # A PC with no pseudo-terminal (Windows) signs a held login in too: only a program that draws on a terminal is refused
    # there (`AgentPrograms.install`), never the whole computer.
    monkeypatch.setattr(AgentPrograms, "TERMINALS", terminals)
    said = MachineRunner.features()
    assert PcFeatures.of(said).said() == said   # nothing it names is dropped as unknown
    named = PcFeatures.of(said).named
    assert {PcFeature.HELD_LOGINS, PcFeature.HELD_SIGN_IN} <= set(named)


def test_with_the_fence_on_an_agent_writes_its_own_project_folder_only(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("galaius.machine.agents.available", lambda: (True, ""))
    seen = _launches(monkeypatch)
    home = tmp_path.resolve()
    for name in ("kite", "other"):
        (home / ".galaius" / "projects" / name).mkdir(parents=True)
    agents = _fenced_agents(base, tmp_path, ("false",))
    _answer(agents, _request("start", root=PROJECTS_ROOT, path="kite", role="app-engineer", text="tidy"))
    spec = seen[-1]["fence"]
    binds = {(bind.target.relative_to(home).as_posix(), bind.writable) for bind in spec.build().binds if bind.target.is_relative_to(home)}
    assert spec.start == home / ".galaius" / "projects" / "kite" and (".galaius/projects/kite", True) in binds
    assert not any(target.startswith((".galaius/projects/other", ".galaius/subscriptions", ".galaius/config")) for target, _ in binds)
    with pytest.raises(PermissionError, match="inside one project folder"):
        _answer(agents, _request("start", root=PROJECTS_ROOT, role="app-engineer", text="tidy"))


@pytest.mark.parametrize(("said", "kept"), [
    ({"origin": "typed"}, "range mes fichiers"),
    ({"origin": "carried", "own_words": "range"}, "range"),
    ({"origin": "relayed"}, ""),
    ({}, ""),                       # a workflow step, a server that does not say: none of his words
])
def test_a_start_keeps_the_words_he_wrote_himself(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, said: dict, kept: str) -> None:
    """2026-12-21: a rewrite asked as a workflow step started a coordinator here, and its prompt was reviewed as his message."""
    from tests.support import register_run
    run_id = uuid4()
    register_run(str(run_id), agent="main", name="main")
    _launches(monkeypatch, run_id)
    _answer(_agents(base, tmp_path), _request("start", root="project", role="main", text="range mes fichiers", **said))
    assert reg.get_run(str(run_id)).own_task == kept


def test_folders_lists_plain_subfolders_only(base: Path, tmp_path: Path) -> None:
    agents = _agents(base, tmp_path)
    assert _answer(agents, _request("folders")).roots == (PROJECTS_ROOT, "project")
    listing = _answer(agents, _request("folders", root="project"))
    assert [entry.name for entry in listing.entries] == ["src"] and listing.permission == "workspace_write"


def test_runs_polls_at_once_share_one_scan_and_leave_the_loop_pool_free(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The web polls this PC's runs every few seconds; on a loaded PC one scan of every run outlasts the poll (2026-12-09, load 40-62:
    9-13 of the loop's 16 shared threads each scanned for one poll, and the link's heartbeat and reconnect waited behind them).
    Polls asking at once share one scan, each gets a scan begun after it asked, and the loop's pool keeps threads free."""
    agents = _agents(base, tmp_path)

    def run() -> str:
        run_id = str(uuid4())
        reg.save_run(reg.AgentRun(run_id=run_id, provider="claude", name="r", cwd=str(base / "project"), started_at=1.0, exit_code=0))
        agents.runs.add(WebRun(run_id=UUID(run_id), root="project"))
        return run_id

    first = run()
    scanning, release, scans, at_once, most = threading.Event(), threading.Event(), [], [0], [0]
    forest = WebRuns.forest

    def slow(runs: WebRuns) -> dict[str, list[reg.AgentRun]]:
        at_once[0] += 1
        most[0] = max(most[0], at_once[0])
        scans.append(time.monotonic())
        scanning.set()
        release.wait(10)
        try:
            return forest(runs)
        finally:
            at_once[0] -= 1

    monkeypatch.setattr(WebRuns, "forest", slow)

    async def polls() -> tuple[list[MachineAgentAnswer], list[MachineAgentAnswer], str]:
        asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=4))
        early = [asyncio.create_task(agents.answer(_request("runs"))) for _ in range(12)]
        await asyncio.to_thread(scanning.wait, 10)
        second = run()   # written while the first scan runs: every poll asking from now on sees it
        late = [asyncio.create_task(agents.answer(_request("runs"))) for _ in range(12)]
        await asyncio.sleep(0.1)
        # 24 polls in flight, a pool of 4: a thread is still free for the link (its heartbeat, its names to resolve).
        await asyncio.wait_for(asyncio.to_thread(lambda: None), 2)
        release.set()
        return await asyncio.gather(*early), await asyncio.gather(*late), second

    early, late, second = asyncio.run(polls())
    assert (most[0], len(scans)) == (1, 2)
    assert all({str(run.run_id) for run in answer.runs} >= {first} for answer in early)
    assert all({str(run.run_id) for run in answer.runs} == {first, second} for answer in late)


def test_only_runs_started_from_the_web_are_reachable(base: Path, tmp_path: Path) -> None:
    agents = _agents(base, tmp_path)
    mine, child, foreign = (str(uuid4()) for _ in range(3))
    for run_id, parent in ((mine, None), (child, mine), (foreign, None)):
        reg.save_run(reg.AgentRun(run_id=run_id, provider="claude", name=run_id[:8], cwd=str(base / "project"), parent_run_id=parent, started_at=1.0, exit_code=0))
    agents.runs.add(WebRun(run_id=mine, root="project"))
    listed = _answer(agents, _request("runs")).runs
    assert {str(run.run_id) for run in listed} == {mine, child}
    assert _answer(agents, _request("tail", run_id=child)).cursor == 0
    with pytest.raises(PermissionError, match="not started from the web"):
        _answer(agents, _request("stop", run_id=foreign))


def test_runs_say_which_ranked_candidates_were_passed_over_and_until_when(base: Path, tmp_path: Path) -> None:
    """A run that fell through to Codex because Claude was exhausted carries that fact to the web, with
    the instant Claude reopens — what lets the conversation say « Claude indisponible jusqu'à 22:01,
    lancé avec Codex » instead of showing Codex as the choice."""
    agents = _agents(base, tmp_path)
    run_id = str(uuid4())
    claude = reg.LaunchCandidate(provider="claude", model="claude-opus-5-5", rank=0)
    reg.save_run(reg.AgentRun(run_id=run_id, provider="codex", model="gpt-6-astra", name="r", cwd=str(base / "project"), started_at=1.0,
                              skipped=(reg.SkippedCandidate(candidate=claude, reason="quota_exceeded", message="exhausted", until=1791000000.0),
                                       reg.SkippedCandidate(candidate=reg.LaunchCandidate(provider="claude", model="claude-fable-5-1", rank=1), reason="cli_missing"))))
    agents.runs.add(WebRun(run_id=run_id, root="project"))
    listed = _answer(agents, _request("runs")).runs[0]
    assert listed.provider == "codex"
    assert [(item.provider, item.model, item.reason, item.until) for item in listed.passed_over] == [
        ("claude", "claude-opus-5-5", "quota_exceeded", 1791000000.0), ("claude", "claude-fable-5-1", "cli_missing", None)]


def test_a_community_child_is_listed_with_its_entry_never_its_text(base: Path, tmp_path: Path) -> None:
    """The web's agents panel marks a community agent by its entry (owner 2026-10-27 « they should show up like so in the
    agents panel »): the run list carries its title, author, licence and source, never the entry's text or delimiter."""
    from galaius.agents.catalog.community import CommunityAgent
    agents = _agents(base, tmp_path)
    mine, child = str(uuid4()), str(uuid4())
    started = CommunityAgent(entry=uuid4(), kind="skill", title="Frontend slides", author="someone/skills", licence="MIT",
                             origin_url="https://github.com/someone/skills/blob/" + "a" * 40 + "/SKILL.md", instructions="Make slides.", digest="0" * 64, nonce="n0nce")
    reg.save_run(reg.AgentRun(run_id=mine, provider="claude", name="main", cwd=str(base / "project"), started_at=1.0))
    reg.save_run(reg.AgentRun(run_id=child, provider="claude", name="c", cwd=str(base / "project"), parent_run_id=mine, started_at=2.0, community=started))
    agents.runs.add(WebRun(run_id=mine, root="project"))
    listed = {str(run.run_id): run.model_dump(mode="json") for run in _answer(agents, _request("runs")).runs}
    assert "community" not in listed[mine]
    assert listed[child]["community"] == {"entry": str(started.entry), "kind": "skill", "title": "Frontend slides", "author": "someone/skills",
                                          "licence": "MIT", "origin_url": started.origin_url}


@pytest.mark.parametrize(("kind", "recorded", "turned", "said"), [
    ("agent", "high", None, "high"),  # a start from the web or a spawn: the effort `register` recorded
    ("agent", "high", "xhigh", "xhigh"),  # a turn resumed at another effort: the one it runs at now
    ("session", None, None, None),  # an open conversation whose program does not say: not known
    ("agent", "turbo", None, None),  # a word outside the levels: not known, never guessed
])
def test_runs_say_the_reasoning_effort_the_pc_launched_them_at(base: Path, tmp_path: Path, kind: str, recorded: str | None, turned: str | None, said: str | None) -> None:
    """The web's model line says the effort the PC launched with (owner 2026-10-09 « at what reasoning effort »), read
    from the run's record: it read « inconnu » for every PC run while only the launch preview knew it."""
    agents = _agents(base, tmp_path)
    run_id = str(uuid4())
    reg.save_run(reg.AgentRun(run_id=run_id, provider="claude", model="claude-opus-5-5", name="r", cwd=str(base / "project"), started_at=1.0, exit_code=0, reasoning=recorded))
    if turned is not None:
        reg.begin_turn(run_id, pid=os.getpid(), reasoning=turned)
    agents.runs.add(WebRun(run_id=run_id, root="project", kind=kind))
    assert _answer(agents, _request("runs")).runs[0].reasoning == said


def test_off_switch_and_missing_roots_refuse_everything_but_reading_and_stopping(base: Path, tmp_path: Path) -> None:
    off = _agents(base, tmp_path, run_agents=False)
    with pytest.raises(PermissionError, match="agents are off"):
        _answer(off, _request("folders"))
    assert _answer(off, _request("runs")).runs == ()  # what the web started stays readable and stoppable
    with pytest.raises(PermissionError, match="not started from the web"):
        _answer(off, _request("stop", run_id=str(uuid4())))
    empty = _agents(base, tmp_path).model_copy(update={"roots": {}})
    with pytest.raises(PermissionError, match="no agent folders"):
        _answer(empty, _request("folders"))


def test_tail_reads_whole_lines_from_the_cursor(base: Path, tmp_path: Path) -> None:
    agents = _agents(base, tmp_path)
    run_id = str(uuid4())
    reg.save_run(reg.AgentRun(run_id=run_id, provider="claude", name="r", cwd=str(base / "project"), started_at=1.0))
    agents.runs.add(WebRun(run_id=run_id, root="project"))
    path = reg.events_path(run_id)
    path.write_bytes(b'{"kind":"text","text":"one"}\n{"kind":"text","te')
    first = _answer(agents, _request("tail", run_id=run_id, cursor=0))
    assert [json.loads(line)["text"] for line in first.lines] == ["one"] and first.cursor == len(b'{"kind":"text","text":"one"}\n')
    with path.open("ab") as handle:
        handle.write(b'xt":"two"}\n')
    assert [json.loads(line)["text"] for line in _answer(agents, _request("tail", run_id=run_id, cursor=first.cursor)).lines] == ["two"]


def test_tail_of_an_ended_run_carries_a_resume_refused_since(base: Path, tmp_path: Path) -> None:
    """A resume refused before its turn started was read by the web only once the NEXT turn ran (an
    ended run's mirror was rebuilt only while working): « Reprise refusée » never showed in time."""
    agents = _agents(base, tmp_path)
    run_id = str(uuid4())
    reg.save_run(reg.AgentRun(run_id=run_id, provider="claude", name="r", cwd=str(base / "project"), started_at=1.0, status="failed"))
    agents.runs.add(WebRun(run_id=run_id, root="project"))
    reg.raw_events_path(run_id).write_text('{"type":"assistant","message":{"id":"m1","content":[{"type":"text","text":"one"}]},"session_id":"s"}\n')
    reg.read_events(run_id)
    reg.fail_turn(run_id, "resume refused: Dossier introuvable : ~/w/x.")
    kinds = [json.loads(line)["kind"] for line in _answer(agents, _request("tail", run_id=run_id, cursor=0)).lines]
    assert kinds[-1] == "error", kinds


def test_tail_of_an_ended_run_whose_last_line_says_nothing_reads_it_once(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A run that ended on a raw line no parser keeps (a hook's own notice) left its mirror older than its
    stream for good: every look of the web would re-parse the whole stream (code-reviewer r3)."""
    agents = _agents(base, tmp_path)
    run_id = str(uuid4())
    reg.save_run(reg.AgentRun(run_id=run_id, provider="claude", name="r", cwd=str(base / "project"), started_at=1.0, status="done"))
    agents.runs.add(WebRun(run_id=run_id, root="project"))
    raw = reg.raw_events_path(run_id)
    raw.write_text('{"type":"assistant","message":{"id":"m1","content":[{"type":"text","text":"one"}]},"session_id":"s"}\n')
    reg.read_events(run_id)
    os.utime(raw, ns=(reg.events_path(run_id).stat().st_mtime_ns + 10**9,) * 2)  # a later line the parser drops
    with raw.open("a") as handle:
        handle.write('{"type":"system","subtype":"hook_response"}\n')
    reads = []
    real = reg.read_events
    monkeypatch.setattr(reg, "read_events", lambda run: reads.append(run) or real(run))
    for _ in range(3):
        _answer(agents, _request("tail", run_id=run_id, cursor=0))
    assert len(reads) == 1, reads


@pytest.mark.parametrize("mirrored_elsewhere", [True, False], ids=["mirror-process-holds-it", "no-mirror-process"])
def test_tail_of_a_running_run_leaves_its_mirror_to_the_process_that_keeps_it(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mirrored_elsewhere: bool) -> None:
    """Each look at a running run re-parsed its whole stream (1.1-1.6 s a second for a 14 MB stream, 2026-11-02) though
    the process holding « run-mirror » keeps it current within a second; with no such process the tail still rebuilds it."""
    agents = _agents(base, tmp_path)
    run_id = str(uuid4())
    reg.save_run(reg.AgentRun(run_id=run_id, provider="claude", name="r", cwd=str(base / "project"), started_at=1.0))
    reg.begin_turn(run_id, pid=os.getpid())
    agents.runs.add(WebRun(run_id=run_id, root="project"))
    reg.raw_events_path(run_id).write_text('{"type":"assistant","message":{"id":"m1","content":[{"type":"text","text":"one"}]},"session_id":"s"}\n')
    reads = []
    real = reg.read_events
    monkeypatch.setattr(reg, "read_events", lambda run: reads.append(run) or real(run))
    with reg.sole_holder("run-mirror") as holder:  # its own open of the lock file: the lock tells it apart like another process's
        if mirrored_elsewhere:
            assert holder.holds()
        _answer(agents, _request("tail", run_id=run_id, cursor=0))
    assert reads == ([] if mirrored_elsewhere else [run_id])


def test_a_run_stays_on_its_subscription_and_a_lent_pc_lends_no_login(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A start runs on the subscription it names, refused at its cap; a message never moves a run to
    another login; a member's run on a lent PC runs only inside the fence, with every CLI login closed
    (refused when nothing else runs it), and no session or continued conversation either."""
    agents, seen = _agents(base, tmp_path), _launches(monkeypatch)
    mine, other = Subscription.create(uuid4(), "claude"), Subscription.create(uuid4(), "claude")
    start = lambda **fields: _answer(agents, _request("start", root="project", role="tester", text="go", **fields))
    start(subscriptions=[{"provider": "claude", "subscription_id": str(mine.id), "limits": {"weekly_percent": 80}}])
    assert (seen[-1]["subscription"], seen[-1]["choices"].subscriptions[0].subscription_id) == (None, mine.id)  # the walk pins it (`run_agent`)
    for pinned, asked in ((mine.id, other.id), (None, mine.id)):
        run_id = str(uuid4())
        reg.save_run(reg.AgentRun(run_id=run_id, provider="claude", name="w", cwd=str(base / "project"), started_at=1.0,
                                  subscription=RunSubscription(subscription_id=pinned, limits=SubscriptionLimits()) if pinned else None))
        agents.runs.add(WebRun(run_id=run_id, root="project"))
        # A message naming another login runs where the run is (89628510): its pin never moves.
        assert agents._pinned_run(_request("send", run_id=run_id, text="next", subscription_id=str(asked))).subscription_id == pinned
    with pytest.raises(SubscriptionRefused, match="never lent.*fence is off"):
        start(**LOAN)
    fenced = agents.model_copy(update={"fence_agents": True})
    lent = fenced.pinned(_request("start", root="project", role="tester", text="go", **LOAN))
    closed = Subscription.root() / Subscription.CLOSED
    assert lent == RunSubscription(lent=True) and lent.homes() == {name: closed / name for name in PROVIDERS}
    assert lent.overlay() == {provider.auth_home_env[0]: str(closed / name) for name, provider in PROVIDERS.items()}

    async def nothing_runs(provider, task, **options):
        raise RuntimeError("No candidate for 'tester' can start on this machine")

    monkeypatch.setattr("galaius.machine.agents.run_agent", nothing_runs)
    for asked in ({"op": "start", "root": "project", "role": "tester"}, {"op": "start", "root": "project", "kind": "session"},
                  {"op": "continue", "session_id": str(uuid4())}):
        with pytest.raises(SubscriptionRefused, match="never lent"):
            _answer(agents, _request(text="go", **LOAN, **asked))


def test_a_subscriptions_token_never_shows_in_a_runs_output(base: Path, tmp_path: Path) -> None:
    subscription = Subscription.create(uuid4(), "codex")
    token = "eyJhbGciOiJSUzI1NiJ9." + "t" * 64
    (subscription.folder / "auth.json").write_text(json.dumps({"auth_mode": "chatgpt", "tokens": {"access_token": token, "account_id": "acct"}}))
    agents, run_id = _agents(base, tmp_path), str(uuid4())
    reg.save_run(reg.AgentRun(run_id=run_id, provider="codex", name="r", cwd=str(base / "project"), started_at=1.0, last=f"printed {token}"))
    agents.runs.add(WebRun(run_id=run_id, root="project"))
    reg.events_path(run_id).write_text(json.dumps({"kind": "tool_result", "text": f"cat auth.json -> {token}"}) + "\n")
    shown = (*_answer(agents, _request("tail", run_id=run_id, cursor=0)).lines, _answer(agents, _request("runs")).runs[0].last)
    assert shown[0] and not any(token in line for line in shown)


PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32


@pytest.mark.parametrize(("case", "served"), [
    pytest.param("named png", "image/png", marks=pytest.mark.xfail(
        sys.platform == "win32", strict=True, raises=PermissionError,
        reason="galaius_core.MEDIA_PATH names only `/` and `~/` image paths: a Windows step's `C:\\…` path is never named")),
    ("named under ~", "image/png"), ("never named", None), ("named link", None), ("named text as .png", None),
    ("named but too large", None), ("named by another run", None),
    pytest.param("named fifo", None, marks=pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="a FIFO is a POSIX file type; no Windows path names one")),
])
def test_a_run_image_is_served_only_when_its_own_step_names_a_plain_image(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str, served: str | None) -> None:
    """Deny by default: the web asks by key, never by path; the PC serves only an image file a tool step
    of THAT web run wrote down — with agents switched off too (reading what ran stays possible)."""
    import galaius.machine.agents as machine_agents
    from galaius_core import media_key
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(machine_agents, "MACHINE_AGENT_MEDIA", 64)
    agents = _agents(base, tmp_path, run_agents=False)
    mine, foreign = str(uuid4()), str(uuid4())
    for run_id in (mine, foreign):
        reg.save_run(reg.AgentRun(run_id=run_id, provider="claude", name="r", cwd=str(base / "project"), started_at=1.0))
    agents.runs.add(WebRun(run_id=mine, root="project"))
    image = tmp_path / "shot.png"
    image.write_bytes(PNG + (b"\0" * 64 if case == "named but too large" else b"") if case != "named text as .png" else b"not an image")
    if case == "named link":
        (tmp_path / "link.png").symlink_to(image)
    if case == "named fifo":
        os.mkfifo(tmp_path / "pipe.png")  # a FIFO would block a plain open for ever
    written = {"named under ~": "~/shot.png", "named link": str(tmp_path / "link.png"), "named fifo": str(tmp_path / "pipe.png")}.get(case, str(image))
    step = json.dumps({"kind": "tool", "tool": "Read", "tool_input": json.dumps({"file_path": written})}) + "\n"
    reg.events_path(foreign if case == "named by another run" else mine).write_text(step if case != "never named" else "")
    request = _request("media", run_id=mine, name=media_key(written))
    if served is None:
        with pytest.raises(PermissionError):
            _answer(agents, request)
        return
    media = _answer(agents, request).media
    assert media.content_type == served and base64.b64decode(media.data) == PNG


@pytest.mark.parametrize(("case", "served"), [("kept", True), ("only named by a step", False), ("kept for another run", False), ("kept, larger than one part", True)])
def test_a_created_file_is_served_only_from_the_copy_create_file_kept_for_that_run(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str, served: bool) -> None:
    """Threat-modeler W2 r1: deny by default, never a path. The web downloads a document only when create_file kept it
    for THAT web run (`RunFiles`, keyed on its bytes); a step naming a file (a refused `create_file(path=".env")`, a read
    of his taxes) makes nothing reachable. A file larger than one answer comes in full parts, the last shorter, each
    naming its place in the whole (a video edit_video kept)."""
    from galaius_core import FILE_CONTENT_TYPES, FileStory, HandedFile, MACHINE_AGENT_MEDIA, file_key
    agents = _agents(base, tmp_path, run_agents=False)
    mine, foreign = str(uuid4()), str(uuid4())
    for run_id in (mine, foreign):
        reg.save_run(reg.AgentRun(run_id=run_id, provider="claude", name="r", cwd=str(base / "project"), started_at=1.0))
    agents.runs.add(WebRun(run_id=mine, root="project"))
    content = b"PK\x03\x04" + bytes(range(256)) * ((2 * MACHINE_AGENT_MEDIA) // 256 if case == "kept, larger than one part" else 1)
    key = file_key(content, ".docx")
    if case == "only named by a step":
        (base / "project" / "summary.docx").write_bytes(content)
        reg.events_path(mine).write_text(json.dumps({"kind": "tool", "tool": "mcp__galaius__create_file", "tool_input": json.dumps({"path": "summary.docx"})}) + "\n")
    else:
        entry = HandedFile(key=key, name="Devis.docx", story=FileStory(maker=mine, kept_from="clients/annexe.docx"))
        assert reg.RunFiles.keep(foreign if case == "kept for another run" else mine, content, ".docx", entry=entry) == key
    request = _request("media", run_id=mine, name=key)
    if not served:
        with pytest.raises(PermissionError):
            _answer(agents, request)
        return
    parts = [_answer(agents, request).file]
    while parts[-1].end < parts[-1].size:
        parts.append(_answer(agents, _request("media", run_id=mine, name=key, offset=parts[-1].end)).file)
    assert [len(part.content) for part in parts] == ([MACHINE_AGENT_MEDIA, MACHINE_AGENT_MEDIA, 4] if len(content) > MACHINE_AGENT_MEDIA else [len(content)])
    assert [part.story and part.story.kept_from for part in parts] == ["clients/annexe.docx", *[None] * (len(parts) - 1)], "where it was found comes with the first part"
    assert {part.content_type for part in parts} == {FILE_CONTENT_TYPES[".docx"]} and b"".join(part.content for part in parts) == content
    with pytest.raises(PermissionError, match="ends before"):
        _answer(agents, _request("media", run_id=mine, name=key, offset=len(content)))


@pytest.mark.parametrize(("case", "served"), [
    ("took over", True), ("launched by the one that took over", True), ("larger than one part", True), ("kept long ago", True),
    ("on another PC's session", False), ("in an editor conversation", False), ("nothing links it", False), ("conversation let go to another PC", False)])
def test_a_file_kept_by_the_run_that_took_over_a_web_conversation_is_served(base: Path, tmp_path: Path, case: str, served: bool) -> None:
    """2026-12-23: a conversation started from the web had gone on in new runs (its context full, another login: `AgentRun.successor`),
    none of them in this PC's list, so the PC refused both files of a mail the last one wrote. The file of any run of that
    conversation is served, whole, with where it was found, whatever its size and age; never a run recorded under another
    session (another PC's, an editor's), nor one no link leads to; and it is read
    and stopped by the same rule as its files (2026-12-24: an agent listed at work, launched by the run that took over, opened
    on « not started from the web on this computer »)."""
    from galaius_core import FileStory, HandedFile, MACHINE_AGENT_MEDIA, file_key
    agents = _agents(base, tmp_path, run_agents=False)
    first, second, last, child = (str(uuid4()) for _ in range(4))
    session = {"on another PC's session": "web-other", "in an editor conversation": str(uuid4())}.get(case, agents.session)
    for run_id, after, under, parent in ((first, second, agents.session, None), (second, None if case == "nothing links it" else last, agents.session, None),
                                         (last, None, session, None), (child, None, session, last)):
        reg.save_run(reg.AgentRun(run_id=run_id, provider="claude", name="r", cwd=str(base / "project"), session_id=under, parent_run_id=parent, successor=after, started_at=1.0, exit_code=0))
    agents.runs.add(WebRun(run_id=first, root="project", **({"moved_to": uuid4()} if case == "conversation let go to another PC" else {})))
    maker = child if case == "launched by the one that took over" else last
    content = b"%PDF-" + bytes(MACHINE_AGENT_MEDIA + 4 if case == "larger than one part" else 64)
    key = reg.RunFiles.keep(maker, content, ".pdf", entry=HandedFile(key=file_key(content, ".pdf"), name="Devis.pdf", story=FileStory(maker=maker, kept_from="clients/devis.pdf")))
    if case == "kept long ago":
        os.utime(reg.RunFiles.path(maker, key), (1.0, 1.0))
    if served:
        parts = [_answer(agents, _request("media", run_id=maker, name=key)).file]
        while parts[-1].end < parts[-1].size:
            parts.append(_answer(agents, _request("media", run_id=maker, name=key, offset=parts[-1].end)).file)
        assert b"".join(part.content for part in parts) == content and parts[0].story.kept_from == "clients/devis.pdf"
    else:
        with pytest.raises(PermissionError, match="not started from the web"):
            _answer(agents, _request("media", run_id=maker, name=key))
    for act in ("tail", "logs", "stop"):
        if served:
            assert _answer(agents, _request(act, run_id=maker)) is not None
        else:
            with pytest.raises(PermissionError, match="not started from the web"):
                _answer(agents, _request(act, run_id=maker))


@pytest.mark.parametrize(("case", "served"), [
    ("handed", True), ("handed, larger than one part", True), ("kept, never handed", False), ("this computer linked anew since", False),
    ("not a file the run holds", False), ("named by another run's process", False), ("handed to another tool", False), ("the server refused the draft", True)])
def test_a_file_a_run_of_any_start_joined_to_a_draft_is_served_and_nothing_else_of_it(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str, served: bool) -> None:
    """A run started in his editor or terminal joins a file to a mail: the card reads it here, through the receipt this computer
    writes as the draft leaves (`tool_gateway.hand_over_files`). Threat-modeler 6f47debb: that file alone, only from the run that
    handed it, only while this computer is linked as it was; nothing else of such a run is read, listed, messaged or stopped."""
    from galaius.agents.gateway.tool_gateway import DRAFT_TOOL, AgentToolList, GatewayCallFailed, ServedGateway, ToolGateway
    from galaius.host.paths import UserPaths
    from mcp.server.fastmcp.exceptions import ToolError
    from galaius_core import AgentMedia, MACHINE_AGENT_MEDIA, file_key
    config, agents = _config(base), _agents(base, tmp_path, run_agents=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    MachineRunner(config_path=UserPaths.config() / "machine.json").save(config)
    mine, other = str(uuid4()), str(uuid4())
    for run_id in (mine, other):
        reg.save_run(reg.AgentRun(run_id=run_id, provider="claude", name="r", cwd=str(base / "project"), session_id=str(uuid4()), started_at=1.0, exit_code=0))
    content = b"%PDF-" + bytes(MACHINE_AGENT_MEDIA + 4 if case == "handed, larger than one part" else 64)
    key = file_key(content, ".pdf") if case == "not a file the run holds" else reg.RunFiles.keep(mine, content, ".pdf")
    unhanded = reg.RunFiles.keep(mine, b"%PDF- another", ".pdf")
    left: list[dict] = []

    def call(_name, arguments, **_options) -> str:
        left.append(arguments)
        if case == "the server refused the draft":
            raise GatewayCallFailed("refused")
        return "kept"

    monkeypatch.setattr(ToolGateway, "linked", classmethod(lambda cls: SimpleNamespace(call=call)))
    monkeypatch.setattr(messaging, "asking_run", lambda: other if case == "named by another run's process" else mine)
    monkeypatch.setenv("GALAIUS_RUN_ID", mine)
    joined = {"title": "Devis", "files": [{"key": unhanded if case == "kept, never handed" else key, "name": "Devis.pdf"}, {"name": "no key"}, "no file"]}
    calling = ServedGateway(listing=AgentToolList()).call("ext__other__draft_save" if case == "handed to another tool" else DRAFT_TOOL, joined)
    if case == "the server refused the draft":
        with pytest.raises(ToolError):
            asyncio.run(calling)
    else:
        asyncio.run(calling)
    assert left == [joined], "the draft leaves whatever is recorded here"
    asked = _config(base) if case == "this computer linked anew since" else config
    if served:
        parts = [_answer(agents, _request("media", asked, run_id=mine, name=key)).file]
        while parts[-1].end < parts[-1].size:
            parts.append(_answer(agents, _request("media", asked, run_id=mine, name=key, offset=parts[-1].end)).file)
        assert b"".join(part.content for part in parts) == content
    else:
        with pytest.raises(PermissionError, match="not started from the web"):
            _answer(agents, _request("media", asked, run_id=mine, name=key))
    image = reg.RunMedia.keep(mine, (AgentMedia(content_type="image/png", data=base64.b64encode(PNG).decode()),))[0]
    for op, fields in (("media", {"name": image}), ("tail", {}), ("stop", {}), ("send", {"text": "go on"})):
        with pytest.raises(PermissionError):
            _answer(agents, _request(op, asked, run_id=mine, **fields))
    assert not _answer(agents, _request("runs", asked)).runs


@pytest.mark.parametrize(("said", "by", "own"), [
    ({"origin": "typed"}, "person", ""),
    ({"origin": "carried", "own_words": "and the footer"}, "person", "and the footer"),   # the code he selected is around his words
    ({"origin": "relayed"}, "program", ""),                                               # a prompt his server composed, a meeting's lines
    ({}, None, ""),                                                                       # a sender that does not say: recorded as before
], ids=["typed", "carried", "relayed", "unsaid"])
def test_a_message_from_the_web_records_who_wrote_it(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, said: dict, by: str | None, own: str) -> None:
    """2026-12-22: wording of a prompt galaius itself sends was read as the person's own, and started the frustration analysis."""
    agents = _agents(base, tmp_path)
    run_id = str(uuid4())
    reg.save_run(reg.AgentRun(run_id=run_id, provider="claude", agent="main", name="r", cwd=str(base / "project"), started_at=1.0, exit_code=0))
    agents.runs.add(WebRun(run_id=run_id, root="project"))
    monkeypatch.setattr(messaging, "policy_for_continuation", lambda run, provider, environment: (None, "criterion", "model", "high"))
    monkeypatch.setattr(reg.subprocess, "Popen", lambda argv, **options: SimpleNamespace(pid=os.getpid()))
    _answer(agents, _request("send", run_id=run_id, text="<file a.py>\nand the footer", **said))
    [event] = [event for event in reg.read_messages(run_id) if event.from_run == reg.PERSON_SENDER]
    assert (event.by, event.own) == (by, own)
    assert event.his_words == (None if by == "program" else own or event.text)


def test_a_message_is_answered_once_durably_queued_and_its_dispatcher_gets_the_machine_environment(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No CLI child and no wait for the resumed turn: the answer leaves as soon as the message is in
    the run's durable queue, and the dispatcher resuming it runs in the scrubbed machine environment."""
    agents = _agents(base, tmp_path)
    run_id = str(uuid4())
    reg.save_run(reg.AgentRun(run_id=run_id, provider="claude", agent="tester", name="r", cwd=str(base / "project"), started_at=1.0, exit_code=0))
    agents.runs.add(WebRun(run_id=run_id, root="project"))
    monkeypatch.setattr(messaging, "policy_for_continuation", lambda run, provider, environment: (None, "criterion", "model", "high"))
    started: dict = {}

    class Dispatcher:
        def __init__(self, argv, **options) -> None:
            started.update(options, argv=argv)
            self.pid = os.getpid()

    monkeypatch.setattr(reg.subprocess, "Popen", Dispatcher)
    request = _request("send", run_id=run_id, text="- and one more thing")
    # The server sends it again when the first answer never came (a frozen PC, a runner restart):
    # the same request id is the same message, queued once.
    answer, again = _answer(agents, request), _answer(agents, request)
    assert answer.detail.startswith("Queued for r") and again.detail == answer.detail
    # The runner's environment is scrubbed: the dispatcher still reads the runner's own registry, its PATH extended to
    # every agent program's folder (`participant_environment`).
    env, path = dict(started["env"]), started["env"]["PATH"]
    assert {**env, "PATH": None} == {**agents.environment, "GALAIUS_AGENTS_DIR": str(reg.agents_dir()), "PATH": None}
    kept = list(dict.fromkeys(entry for entry in agents.environment["PATH"].split(os.pathsep) if entry))  # once each, in order
    assert path.split(os.pathsep)[:len(kept)] == kept
    assert started["argv"][-2] == "--serve" and detached_options().items() <= started.items() and agent_queue._hub_change(lambda hubs: hubs).runs == {started["argv"][-1]: (run_id,)}
    assert [(item.state, item.message_id) for item in agent_queue.items(run_id)] == [("pending", str(request.id))]
    assert [event.text for event in reg.read_messages(run_id)] == ["- and one more thing"]
    # One that was never delivered says so when asked again, never "queued".
    agent_queue.mark(run_id, agent_queue.items(run_id)[0].id, "failed", error="resume refused: no model")
    with pytest.raises(RuntimeError, match="resume refused: no model"):
        _answer(agents, request)


#: How a message he sent never reached its agent (owner 2026-11-11, his « The price changed... » sent twice to an ended
#: conversation whose resume was refused, lost without a word): its resume refused before the turn started, its turn ended in
#: an error before it replied (a provider's session limit), or it never reached this PC (off past the server's wait).
NOT_DELIVERED = {
    "resume refused": lambda run_id: agent_queue.mark_locked(run_id, agent_queue.items_locked(run_id)[0].id, "failed",
                                                             error="session s of run r is in none of this PC's 17 login folders"),
    "turn ended in error": lambda run_id: agent_queue.mark_locked(run_id, agent_queue.claim_next_locked(run_id).id, "failed",
                                                                  error="You've hit your session limit"),
    "never reached this PC": None,
}


@pytest.mark.parametrize("how", NOT_DELIVERED)
def test_a_message_that_never_reached_its_agent_is_said_failed_and_goes_first_with_the_next(how: str, base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Never silently dropped: a message whose turn this PC could not open is named in `tail` with why, and the next send
    carrying it (`AgentSendRequest.earlier`) queues it again, verbatim, ahead of itself; an editor conversation refuses it."""
    agents = _agents(base, tmp_path)
    run_id = str(uuid4())
    reg.save_run(reg.AgentRun(run_id=run_id, provider="claude", agent="tester", name="r", cwd=str(base / "project"), started_at=1.0, exit_code=0))
    agents.runs.add(WebRun(run_id=run_id, root="project"))
    monkeypatch.setattr(messaging, "policy_for_continuation", lambda run, provider, environment: (None, "criterion", "model", "high"))
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)
    lost = _request("send", run_id=run_id, text="The price changed... Can you still find some others ?")
    if (fail := NOT_DELIVERED[how]) is not None:
        _answer(agents, lost)
        with reg.record_lock(run_id):
            fail(run_id)
        said = _answer(agents, _request("tail", run_id=run_id, cursor=0)).failed_messages
        assert [message.id for message in said] == [lost.id] and said[0].detail
    nudge = _request("send", run_id=run_id, text="plz", earlier=[{"id": str(lost.id), "text": lost.text}])
    assert not _answer(agents, nudge).failed_messages
    assert [(item.state, item.message_id) for item in agent_queue.items(run_id)] == [("pending", str(lost.id)), ("pending", str(nudge.id))]
    assert [event.text for event in reg.read_messages(run_id)] == [lost.text, "plz"]
    assert not _answer(agents, _request("tail", run_id=run_id, cursor=0)).failed_messages
    agents.runs.add(WebRun(run_id=run_id, root="project", kind="continued"))
    monkeypatch.setattr(MachineAgents, "continue_turn", lambda self, run, text, **options: MachineAgentAnswer(request_id=options["request_id"]))
    refused = _answer(agents, _request("send", run_id=run_id, text="again", earlier=[{"id": str(uuid4()), "text": "older"}])).failed_messages
    assert [message.detail for message in refused] == [NO_REPLAY]


def test_a_message_taken_back_from_the_web_before_it_is_read_never_reaches_its_agent(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """« Retirer » on his message (owner 2026-11-04): the web's retract of a message still waiting answers `unread`, the
    item is cancelled, asked again the same; a run the web did not start stays unreachable."""
    agents = _agents(base, tmp_path)
    run_id, foreign = str(uuid4()), str(uuid4())
    for run in (run_id, foreign):
        reg.save_run(reg.AgentRun(run_id=run, provider="claude", agent="tester", name="r", cwd=str(base / "project"), started_at=1.0, exit_code=0))
    agents.runs.add(WebRun(run_id=run_id, root="project"))
    monkeypatch.setattr(messaging, "policy_for_continuation", lambda run, provider, environment: (None, "criterion", "model", "high"))
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)
    sent = _request("send", run_id=run_id, text="wrong conversation")
    _answer(agents, sent)
    retract = _request("retract", run_id=run_id, message_id=str(sent.id), by={"kind": "person", "name": "Alan"})
    assert _answer(agents, retract).retracted == "unread" and _answer(agents, retract).retracted == "unread"
    assert [item.state for item in agent_queue.items(run_id)] == ["cancelled"]
    with pytest.raises(PermissionError, match="not started from the web"):
        _answer(agents, _request("retract", run_id=foreign, message_id=str(sent.id)))


def test_a_message_setting_its_conversation_s_effort_holds_for_the_agent_s_next_turns(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Owner 2026-10-26 « Can we chose the effort ? »: a message naming an effort records it on the agent's run, which its
    next turns run at over its role's; an editor's continued conversation runs at its editor's, refused rather than ignored."""
    agents = _agents(base, tmp_path)
    run_id, continued = str(uuid4()), str(uuid4())
    for identity, kind in ((run_id, "agent"), (continued, "continued")):
        reg.save_run(reg.AgentRun(run_id=identity, provider="claude", agent="tester" if kind == "agent" else None, name="r",
                                  cwd=str(base / "project"), started_at=1.0, exit_code=0, reasoning="high"))
        agents.runs.add(WebRun(run_id=identity, root="project", kind=kind))
    monkeypatch.setattr(messaging, "policy_for_continuation", lambda run, provider, environment: (None, "criterion", "model", "high"))
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)
    _answer(agents, _request("send", run_id=run_id, text="- go on, lighter", reasoning="medium"))
    assert (reg.get_run(run_id).reasoning_set, reg.get_run(run_id).reasoning) == ("medium", "high")
    with pytest.raises(PermissionError, match="editor"):
        _answer(agents, _request("send", run_id=continued, text="- go on", reasoning="low"))
    assert reg.get_run(continued).reasoning_set is None


def test_the_web_reads_a_runs_context_gauge_and_whether_it_compacts_by_the_rule_its_compaction_obeys(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The runs list carries the gauge as the run's record has it, and whether the run compacts before any press: a
    Claude run compacts as a queued turn under the request's id; a Codex run of its CLI cannot (only its app-server
    compacts: a session) and is refused by that same rule; an editor's continued conversation compacts in its editor."""
    agents = _agents(base, tmp_path)
    claude, codex, session, continued = (str(uuid4()) for _ in range(4))
    reg.save_run(reg.AgentRun(run_id=claude, provider="claude", agent="tester", name="r", cwd=str(base / "project"), started_at=1.0, exit_code=0,
                              provider_session_id=claude, context_tokens=63_028, context_window=1_000_000))
    reg.save_run(reg.AgentRun(run_id=codex, provider="codex", agent="tester", name="c", cwd=str(base / "project"), started_at=1.0, exit_code=0,
                              provider_session_id="thread"))
    reg.save_run(reg.AgentRun(run_id=session, provider="codex", name="s", cwd=str(base / "project"), started_at=1.0, connection="local_session"))
    reg.save_run(reg.AgentRun(run_id=continued, provider="claude", name="e", cwd=str(base / "project"), started_at=1.0, exit_code=0))
    for identity, kind in ((claude, "agent"), (codex, "agent"), (session, "session"), (continued, "continued")):
        agents.runs.add(WebRun(run_id=identity, root="project", kind=kind))
    monkeypatch.setattr(messaging, "policy_for_continuation", lambda run, provider, environment: (None, "criterion", "model", "high"))
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)
    listed = {str(run.run_id): run for run in _answer(agents, _request("runs")).runs}
    assert (listed[claude].context_tokens, listed[claude].context_window) == (63_028, 1_000_000)
    assert {identity: listed[identity].compacts for identity in (claude, codex, session, continued)} == {claude: True, codex: False, session: True, continued: False}
    request = _request("compact", run_id=claude)
    assert _answer(agents, request).detail == "compacting"
    assert [(item.turn.kind, item.message_id) for item in agent_queue.items(claude)] == [("compact", str(request.id))]
    for refused, words in ((codex, "cannot compact"), (continued, "in its editor")):
        with pytest.raises(PermissionError, match=words):
            _answer(agents, _request("compact", run_id=refused))
    assert agent_queue.items(codex) == []


def _signed(config: MachineConfig, request: MachineAgentRequest) -> dict:
    unsigned = request.model_dump(mode="json", exclude={"signature"})
    key = hashlib.sha256(config.token.get_secret_value().encode()).digest()
    return {**unsigned, "signature": hmac.new(key, json.dumps(unsigned, sort_keys=True, separators=(",", ":")).encode(), hashlib.sha256).hexdigest()}


class _Socket:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send(self, text: str) -> None:
        self.sent.append(json.loads(text)["result"])


@pytest.mark.parametrize("cut_off", [False, True])
def test_a_send_asked_again_while_the_first_is_under_way_is_answered_once(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut_off: bool) -> None:
    """The server asks again when the first answer never came: a first still working gives its
    answer to both; a first cut off with the connection leaves the repeat to deliver it."""
    runner = MachineRunner(config_path=tmp_path / "machine.json")
    config = _config(base)
    runner.save(config)
    monkeypatch.setattr(MachineRunner, "audit", staticmethod(lambda log, entry: None))
    calls: list[int] = []

    async def answer(self, request):
        calls.append(1)
        if len(calls) == 1:
            await asyncio.sleep(0.2 if not cut_off else 60)
        return MachineAgentAnswer(request_id=request.id, detail=f"delivery {len(calls)}", reads_at="next_step")

    monkeypatch.setattr(MachineAgents, "answer", answer)
    signed, socket = _signed(config, _request("send", config, run_id=str(uuid4()), text="hi")), _Socket()

    async def scenario() -> None:
        first = asyncio.create_task(runner._answer_agent_request(socket, config, signed))
        await asyncio.sleep(0.05)
        again = asyncio.create_task(runner._answer_agent_request(socket, config, signed))
        await asyncio.sleep(0.05)
        if cut_off:
            first.cancel()
        await asyncio.gather(first, again, return_exceptions=True)
    asyncio.run(scenario())
    assert [answer["detail"] for answer in socket.sent] == (["delivery 2"] if cut_off else ["delivery 1", "delivery 1"])
    assert len(calls) == (2 if cut_off else 1)


@pytest.mark.parametrize(("raised", "reported"), [
    (OSError(206, "Nom de fichier ou extension trop long"), True),   # 2026-11-09: every start on a Windows PC, one warning line
    (RuntimeError("boom"), False),                                    # a sentence written for a reader: a refusal
    (PermissionError("agents are off on this computer"), False),
    (AgentRefused("folder_closed", "kite/src does not exist"), False),
    (KeyError("token"), True),                                        # nothing here words it: a fault
    (AttributeError("'Model' object has no attribute 'context_length'"), True),   # 2026-11-22: a send into a run whose resume path raised
])
def test_a_start_this_computer_failed_asks_its_owner_to_send_a_report(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raised, reported) -> None:
    """A start this PC failed by its own fault is answered with its words AND keeps an error report its owner is asked
    about on the PC's page (« Envoyer le rapport ? »), with the traceback; a refusal asks nothing."""
    runner = MachineRunner(config_path=tmp_path / "machine.json")
    config = _config(base)
    runner.save(config)
    monkeypatch.setattr(MachineRunner, "audit", staticmethod(lambda log, entry: None))
    asked: list[tuple[str, str]] = []
    monkeypatch.setattr(MachineErrorReports, "prepare", lambda self, endpoint, kind, message, lines, secrets=(): asked.append((message, "\n".join(lines))))

    async def answer(self, request):
        raise raised

    monkeypatch.setattr(MachineAgents, "answer", answer)
    socket = _Socket()
    asyncio.run(runner._answer_agent_request(socket, config, _signed(config, _request("start", config, root="project", path="", text="hi", role="main"))))
    assert socket.sent[0]["error"]
    assert [message for message, _ in asked] == ([f"agent start failed: {socket.sent[0]['error']}"] if reported else [])
    assert not reported or type(raised).__name__ in asked[0][1]


@pytest.mark.parametrize(("op", "again"), [
    ("stop", "agent request was already used"),
    ("send", "not started from the web"),  # asked again (`idempotent_feature`): the first answer, never a second delivery
])
def test_an_action_is_accepted_once(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, op: str, again: str) -> None:
    runner = MachineRunner(config_path=tmp_path / "machine.json")
    config = _config(base)
    runner.save(config)
    monkeypatch.setattr(MachineRunner, "audit", staticmethod(lambda log, entry: None))
    signed = _signed(config, _request(op, config, run_id=str(uuid4()), **({"text": "hi"} if op == "send" else {})))
    socket = _Socket()
    asyncio.run(runner._answer_agent_request(socket, config, signed))
    asyncio.run(runner._answer_agent_request(socket, config, signed))
    assert "not started from the web" in socket.sent[0]["error"] and again in socket.sent[1]["error"]
    asyncio.run(runner._answer_agent_request(socket, config, {**signed, "signature": "0" * 64}))
    assert socket.sent[2]["error"] == "agent request signature is invalid"


def test_a_run_that_finished_unwatched_reads_done_not_lost(base: Path, tmp_path: Path) -> None:
    """Its process is gone and no exit was recorded, but its own stream says it finished."""
    agents = _agents(base, tmp_path)
    run_id = str(uuid4())
    reg.save_run(reg.AgentRun(run_id=run_id, provider="claude", name="r", cwd=str(base / "project"), started_at=1.0, pid=None))
    reg.events_path(run_id).write_text('{"kind":"text","text":"ok","at":2}\n{"kind":"done","text":"ok","at":3,"final_text":true}\n')
    agents.runs.add(WebRun(run_id=run_id, root="project"))
    assert [run.status for run in _answer(agents, _request("runs")).runs] == ["done"]


@pytest.mark.parametrize("exit_code", [143, -15, 1])
def test_a_stopped_run_stays_stopped_when_its_process_exits(base: Path, exit_code: int) -> None:
    """Stop records "stopped"; the killed turn's reaper then reports its exit (143 through a shell)."""
    run_id = str(uuid4())
    reg.save_run(reg.AgentRun(run_id=run_id, provider="claude", name="r", cwd=str(base / "project"), started_at=1.0, pid=None, lifecycle_token="t" * 32))
    assert reg.stop(run_id, by=None)
    reg.finish(run_id, exit_code=exit_code, first=0, expected_lifecycle_token="t" * 32)
    assert reg.get_run(run_id).status == "stopped"


def test_logs_and_run_output_never_show_credentials() -> None:
    address = "https://" + ":".join(("user", "hunter22")) + "@host/x"  # a password in a URL, built so no scanner mistakes the fixture for one
    line = f"GET {address} Authorization: Bearer abc.def token iwm_0123456789abcdef sk-ABCDEFGHIJKLMNOP and MYSECRETVALUE"
    shown = redact(line, ("MYSECRETVALUE",))
    assert not any(secret in shown for secret in ("hunter22", "abc.def", "0123456789abcdef", "ABCDEFGHIJKLMNOP", "MYSECRETVALUE"))
    ring = LogRing(keep=2)
    for index in range(3):
        logging.getLogger("galaius.machine.connection").addHandler(ring)
        logging.getLogger("galaius.machine.connection").warning("line %d with iwk_0123456789abcdef", index)
        logging.getLogger("websockets.client").warning("header Authorization: Bearer leaked")
    assert len(ring.lines) == 2 and all("0123456789abcdef" not in line and "leaked" not in line for line in ring.lines)


def _editor(tmp_path: Path, base: Path, cwd: Path, age: float = 3600) -> tuple[Path, UUID]:
    session_id = uuid4()
    folder = tmp_path / "projects" / "-dev-project"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{session_id}.jsonl"
    path.write_text("\n".join(json.dumps(line) for line in (
        {"type": "user", "cwd": str(cwd), "message": {"role": "user", "content": "<command-name>clear</command-name>"}},
        {"type": "user", "cwd": str(cwd), "message": {"role": "user", "content": "Fix the header"}},
        {"type": "assistant", "cwd": str(cwd), "message": {"role": "assistant", "content": [{"type": "text", "text": "Header fixed."}]}},
    )) + "\n")
    os.utime(path, (time.time() - age, time.time() - age))
    return path, session_id


@pytest.fixture(autouse=True)
def _no_live_claude(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """No Claude process holds any session open (`ClaudeCodeProvider.live_sessions`); a test adds one to the list."""
    live: list[dict] = []
    monkeypatch.setattr(ClaudeCodeProvider, "live_sessions", lambda self: live)
    return live


def test_editor_conversations_are_listed_only_inside_agent_roots_and_continue_in_place(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """12-09: a web message to his editor conversation forked a copy, and the copy and his editor then coordinated one
    backlog. It continues that very session now: one run, still listed as his, the same run for his next words."""
    agents = _agents(base, tmp_path, continue_conversations=True).model_copy(update={"editor_projects": tmp_path / "projects"})
    _, inside = _editor(tmp_path, base, base / "project" / "src")
    _editor(tmp_path, base, base / "other")
    listed = _answer(agents, _request("sessions")).sessions
    assert [(item.session_id, item.root, item.path, item.title, item.last, item.live) for item in listed] == [(inside, "project", "src", "Fix the header", "Header fixed.", False)]
    turns = []
    monkeypatch.setattr("galaius.machine.agents.launch_editor_turn", lambda provider, run, text, *, environment: turns.append((run.cwd, text, run.provider_session_id, run.permission_mode)))
    started = _answer(agents, _request("continue", session_id=str(inside), text="- and the footer"))
    assert turns == [(str(base.resolve() / "project" / "src"), "- and the footer", str(inside), "workspace_write")]
    assert agents.runs.read()[-1].kind == "continued" and agents.runs.read()[-1].run_id == started.run_id
    assert reg.get_run(str(started.run_id)).continues_session == str(inside)   # its editor agents stay its own
    assert [item.session_id for item in _answer(agents, _request("sessions")).sessions] == [inside]
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)
    again = _answer(agents, _request("continue", session_id=str(inside), text="- and the menu"))
    assert again.run_id == started.run_id and len(agents.runs.read()) == 1
    assert [event.text for event in reg.read_messages(str(started.run_id))] == ["- and the footer", "- and the menu"]


def _hook_reads(tmp_path: Path, session: UUID, event: str = "PostToolUse") -> str:
    """What the editor session `session` is handed by its own hook at `event` (`galaius.editor_hook`), "" when nothing."""
    said = editor_hook.answer({"hook_event_name": event, "session_id": str(session)}, tmp_path / "galaius" / "editor-inbox")
    return "" if said is None else said.get("reason") or said["hookSpecificOutput"]["additionalContext"]


def test_a_web_message_to_a_conversation_open_in_his_editor_is_kept_for_that_session_never_written_beside_it(
        base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _no_live_claude: list[dict]) -> None:
    """12-21 « I would like to have both.... Right now i couldn't type my message in galaius »: open in his editor (a live
    Claude process holds it), a second writer would split it, and the send was refused. Nothing is started beside it and
    nothing refused: his words are kept, recorded once on the one run continuing that session (made at rest), and handed
    to the session by its own hook, in the order sent, once. The same request again keeps nothing more. Closed there, his
    next words open a turn of that same run; its own run's turn holding it is no other process."""
    agents = _agents(base, tmp_path, continue_conversations=True).model_copy(update={"editor_projects": tmp_path / "projects"})
    transcript, editor = _editor(tmp_path, base, base / "project")
    turns = []
    monkeypatch.setattr("galaius.machine.agents.launch_editor_turn", lambda provider, run, text, *, environment: turns.append(text))
    _no_live_claude.append({"pid": 4242, "sessionId": str(editor), "kind": "interactive", "status": "busy"})
    request = _request("continue", session_id=str(editor), text="go", origin="typed")
    kept = _answer(agents, request)
    run = reg.get_run(str(kept.run_id))
    assert turns == [] and kept.reads_at == "editor" and "editor" in kept.detail
    assert (run.status, run.pid, run.provider_session_id, run.continues_session) == ("done", None, str(editor), str(editor))
    assert [(item.kind, item.source, item.run_id) for item in agents.runs.read()] == [("continued", editor, kept.run_id)]
    assert _answer(agents, request).run_id == kept.run_id                                   # asked again: once
    again = _answer(agents, _request("continue", session_id=str(editor), text="and this", origin="carried", own_words="this"))   # the run already continuing it
    sent = _answer(agents, _request("send", run_id=str(kept.run_id), text="a third", origin="typed"))         # written in that run's own pane
    assert again.run_id == sent.run_id == kept.run_id and len(agents.runs.read()) == 1 and turns == [] and sent.reads_at == "editor"
    assert [event.text for event in reg.read_messages(str(kept.run_id))] == ["go", "and this", "a third"]                 # each once
    regretted = _answer(agents, _request("send", run_id=str(kept.run_id), text="forget it", origin="typed"))
    back = _request("retract", run_id=str(kept.run_id), message_id=str(regretted.request_id), by={"kind": "person", "name": "Alan"})
    assert _answer(agents, back).retracted == "unread"                                       # taken back before it was handed over
    assert _hook_reads(tmp_path, uuid4()) == ""                                              # another session's hook: not its words
    assert agents._read_messages(kept.run_id) == ()                                         # kept is not read: said read once handed over
    read = _hook_reads(tmp_path, editor)
    assert agents._read_messages(kept.run_id) == ()                                         # handed by a hook is not read either
    with transcript.open("a", encoding="utf-8") as handle:                                   # read: the session's own transcript holds it
        handle.write(json.dumps({"type": "attachment", "attachment": {"type": "hook_additional_context", "content": [read]}}, ensure_ascii=False) + "\n")
    assert agents._read_messages(kept.run_id) == (sent.request_id, again.request_id, request.id)
    # Only what the server's signed request said he typed is his; words it carried along are passed on as information.
    assert read == editor_hook.handed([editor_hook.Kept(who, text, str(answer.request_id), own) for who, text, answer, own in (
        (editor_hook.PERSON, "go", kept, ""), (editor_hook.RELAYED, "and this", again, "this"), (editor_hook.PERSON, "a third", sent, ""))])
    assert _hook_reads(tmp_path, editor, "Stop") == ""
    _no_live_claude.clear()
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)
    later = _answer(agents, _request("continue", session_id=str(editor), text="closed there now"))
    assert later.run_id == kept.run_id and _hook_reads(tmp_path, editor) == ""                 # a turn of its own, not kept
    assert [event.text for event in reg.read_messages(str(kept.run_id))][-1] == "closed there now"
    _no_live_claude[:] = [{"pid": 4343, "sessionId": str(editor)}]
    agents.continue_turn(run.model_copy(update={"pid": 4343}), "more", request_id=uuid4())    # its own turn's process
    assert _hook_reads(tmp_path, editor) == ""


def test_a_message_kept_for_his_editor_names_its_picture_and_a_cli_that_cannot_say_keeps_it_too(
        base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _no_live_claude: list[dict]) -> None:
    """A picture sent with it is the run's own file, named to the session that opens it itself. A CLI that cannot say
    whether the editor holds the conversation starts nothing beside it either: kept, read when that session next runs."""
    agents = _agents(base, tmp_path, continue_conversations=True).model_copy(update={"editor_projects": tmp_path / "projects"})
    _, editor = _editor(tmp_path, base, base / "project")
    turns = []
    monkeypatch.setattr("galaius.machine.agents.launch_editor_turn", lambda provider, run, text, *, environment: turns.append(text))
    shot = "a" * 20 + ".png"
    monkeypatch.setattr(reg.RunMedia, "keep", classmethod(lambda cls, run_id, images: (shot,)))
    _no_live_claude.append({"pid": 4242, "sessionId": str(editor)})
    kept = _answer(agents, _request("continue", session_id=str(editor), text="look"))
    assert kept.reads_at == "turn_end"   # at rest in his editor: read when its next turn opens, never said « next step »
    _no_live_claude[0]["status"] = "busy"
    assert ClaudeEditor._read_there(reg.get_run(str(kept.run_id))) == "next_step"   # neither says « editor »: a server that names no author cannot read it
    named = reg.RunMedia.mentioned("look", [reg.RunMedia.path(str(kept.run_id), shot)])
    assert _hook_reads(tmp_path, editor) == editor_hook.handed([editor_hook.Kept(editor_hook.RELAYED, named, str(kept.request_id))])

    def unknown(self):
        raise subprocess.CalledProcessError(1, "claude")
    monkeypatch.setattr(ClaudeCodeProvider, "live_sessions", unknown)
    monkeypatch.setattr(reg.RunMedia, "keep", classmethod(lambda cls, run_id, images: ()))
    asked = _answer(agents, _request("continue", session_id=str(editor), text="still there?"))
    assert asked.run_id == kept.run_id and turns == []
    assert _hook_reads(tmp_path, editor, "UserPromptSubmit") == editor_hook.handed([editor_hook.Kept(editor_hook.RELAYED, "still there?", str(asked.request_id))])


def test_the_hook_that_hands_a_kept_message_is_installed_in_claude_s_settings_beside_what_is_there(
        base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _no_live_claude: list[dict]) -> None:
    """His editor sessions read Claude's own settings: this installation's one group per event, every other group and
    setting as found, written once (a second keep, a listing, rewrite nothing), a stale command of its own replaced; a
    group holding a hook of his beside one of these is his and stays whole (security read 12-21: it was dropped); the
    hook runs isolated (`-I`: a `json.py` on the PYTHONPATH of the shell his editor started from ran in it).
    Continuing turned off, or settings that cannot be read: nothing kept that no hook would hand over — refused, said."""
    settings, mine = tmp_path / "settings.json", {"hooks": [{"type": "command", "command": "python3 ~/.claude/hooks/close-gate.py"}]}
    stale = {"hooks": [{"type": "command", "command": "/old/python -P -m galaius.editor_hook /old/inbox"}]}
    mixed = {"hooks": [mine["hooks"][0], stale["hooks"][0]]}
    settings.write_text(json.dumps({"model": "opus", "hooks": {"Stop": [mine, stale, mixed], "PreToolUse": [mine]}}))
    off = _agents(base, tmp_path).model_copy(update={"editor_projects": tmp_path / "projects"})
    _, editor = _editor(tmp_path, base, base / "project")
    _no_live_claude.append({"pid": 4242, "sessionId": str(editor)})
    before = settings.read_text()
    with pytest.raises(AgentRefused) as refused:
        _answer(off, _request("continue", session_id=str(editor), text="go"))
    assert refused.value.refusal.reason == "continue_off" and settings.read_text() == before and off.runs.read() == ()
    agents = _agents(base, tmp_path, continue_conversations=True).model_copy(update={"editor_projects": tmp_path / "projects"})
    _answer(agents, _request("sessions"))                                                      # offered to continue: its sessions hooked from now
    written = json.loads(settings.read_text())
    inbox = tmp_path / "galaius" / "editor-inbox"
    argv = [reg.active_interpreter(), "-I", "-m", "galaius.editor_hook", str(inbox)]
    ours, start = ({"hooks": [{"type": "command", "command": editor_hook.command(argv, inbox, always=always)}]} for always in (False, True))
    wakes = {"hooks": [{**ours["hooks"][0], "asyncRewake": True, "timeout": 60}]}                # in the background, and it may open a turn
    assert [written["hooks"][event] for event in sorted(editor_hook.WAKE_EVENTS)] == [[wakes], [wakes]]
    assert written["model"] == "opus" and written["hooks"]["PreToolUse"] == [mine] and written["hooks"]["Stop"] == [mine, mixed, ours]
    assert written["hooks"]["PostToolUse"] == [{"matcher": "*", **ours}] and written["hooks"]["UserPromptSubmit"] == [ours]
    assert written["hooks"]["SessionStart"] == [start]                                          # a start says whose words these are
    assert start != ours or sys.platform == "win32"                                            # where no shell checks first, every hook runs
    stamp = settings.stat().st_ino   # a write puts another file in its place; a touch, which wakes a session at rest, does not
    went = _answer(agents, _request("continue", session_id=str(editor), text="go"))
    _answer(agents, _request("sessions"))
    assert settings.stat().st_ino == stamp and not list(tmp_path.glob(".settings.json.galaius-*"))
    settings.write_text("{ not json")
    with pytest.raises(AgentRefused, match="cannot hand it your message") as refused:
        _answer(agents, _request("continue", session_id=str(editor), text="lost?"))
    assert refused.value.refusal.reason == "in_editor" and _hook_reads(tmp_path, editor) == editor_hook.handed([editor_hook.Kept(editor_hook.RELAYED, "go", str(went.request_id))])
    assert _answer(agents, _request("sessions")).sessions                                      # still listed; the fault is logged


def test_the_hook_is_there_before_his_first_message_and_leaves_with_the_account(base: Path, tmp_path: Path) -> None:
    """12-21 20:16: the hook went in at the first message kept, so his open editor had none. In place as the client starts, only
    where Claude Code has been used and he lets the web continue his conversations; signed out, only ours goes."""
    projects, settings = tmp_path / ".claude" / "projects", tmp_path / ".claude" / "settings.json"

    def start(**opted: bool) -> None:
        for editor in EditorConversations.every(_agents(base, tmp_path, **opted).model_copy(update={"editor_projects": projects})):
            editor.ready()

    start(continue_conversations=True)
    assert not projects.parent.exists()                                                       # no Claude Code here: nothing made
    projects.mkdir(parents=True)
    start()
    assert not settings.exists()
    mine = {"model": "opus", "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "mine"}]}]}}
    settings.write_text(json.dumps(mine))
    start(continue_conversations=True)
    assert set(json.loads(settings.read_text())["hooks"]) == set(editor_hook.EVENTS)
    ClaudeEditor.unhook(settings)
    assert json.loads(settings.read_text()) == mine
    ClaudeEditor.unhook(tmp_path / "none.json")
    assert not (tmp_path / "none.json").exists()


def test_a_kept_message_wakes_a_session_at_rest_and_goes_on_here_once_its_editor_stays_closed(
        base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _no_live_claude: list[dict]) -> None:
    """« It's pending. Horrible for a user »: a message kept for an editor was read at the next prompt typed there, or never.
    At rest its session is woken at once: its watched file, or, opened before the hook was there, the settings' time; at work
    it is left alone. Unheard, it is woken once more, once. Its editor closed (this PC restarted), what waits opens turns here
    in the order sent, each as who wrote it, once: not while a reloading window may still open it again, nor when the CLI
    cannot say, nor one already read there."""
    agents = _agents(base, tmp_path, continue_conversations=True).model_copy(update={"editor_projects": tmp_path / "projects"})
    settings = tmp_path / "settings.json"
    _, session = _editor(tmp_path, base, base / "project")
    editor = next(kind for kind in EditorConversations.every(agents) if kind.provider.name == "claude")
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)
    _no_live_claude.append({"pid": 4242, "sessionId": str(session), "status": "busy"})

    def touched() -> bool:
        moved = settings.stat().st_mtime > 1.0
        os.utime(settings, (1.0, 1.0))
        return moved

    editor.hooked()
    touched()
    first = _answer(agents, _request("continue", session_id=str(session), text="one", origin="typed"))
    assert not touched()                                                                      # at work: read at its next step
    _no_live_claude[0]["status"] = "idle"
    second = _answer(agents, _request("continue", session_id=str(session), text="two"))
    assert touched()
    file = editor_hook.watched(editor.inbox, str(session))
    file.write_text("told")
    third = _answer(agents, _request("continue", session_id=str(session), text="three", origin="typed"))
    assert not touched() and file.read_text() != "told"                                       # it watches its own file: that one alone
    closed: dict[str, float] = {}
    now = time.time()
    assert editor.carry_on(closed, now + 1) == [] and not touched()
    assert editor.carry_on(closed, now + 10) == [] and settings.stat().st_mtime > 1.0         # not heard: once more
    os.utime(settings, (now + 10, now + 10))
    editor.carry_on(closed, now + 20)
    assert settings.stat().st_mtime == now + 10                                               # and only once

    path = next((tmp_path / "projects").glob(f"*/{session}.jsonl"))
    with path.open("a") as transcript:
        transcript.write(json.dumps({"content": editor_hook.handed([editor_hook.Kept("person", "one", str(first.request_id))])}) + "\n")
    inbox_first = next(editor.inbox.glob(f"*.{first.request_id}{editor_hook.PENDING}"))
    inbox_first.rename(inbox_first.with_suffix(editor_hook.READ))                             # handed there, and shown by its transcript
    _no_live_claude.clear()
    assert editor.carry_on(closed, now + 30) == [] and closed
    _no_live_claude.append({"pid": 4343, "sessionId": str(session), "status": "busy"})        # its window reloaded
    assert editor.carry_on(closed, now + 60) == [] and not closed
    _no_live_claude.clear()
    assert editor.carry_on(closed, now + 70) == []
    with monkeypatch.context() as unknown:
        unknown.setattr(ClaudeCodeProvider, "live_sessions", lambda self: json.loads("not json"))
        with pytest.raises(ValueError):
            editor.carry_on(closed, now + 200)
    run = str(first.run_id)
    assert agent_queue.items(run) == [] and editor.carry_on(closed, now + 200) == [run, run]
    assert [(item.message_id, item.state, item.turn.typed) for item in agent_queue.items(run)] == [
        (str(second.request_id), "pending", False), (str(third.request_id), "pending", True)]
    # Asked again by a client that died half-way, or once its turn ended: never a second turn of the same words.
    assert agent_queue.queue_kept(run, str(second.request_id), typed=False, own="")
    agent_queue.mark(run, agent_queue.items(run)[0].id, "replied")
    assert agent_queue.queue_kept(run, str(second.request_id), typed=False, own="") and [item.state for item in agent_queue.items(run)] == ["replied", "pending"]
    # One handed to that editor from the queue comes back to its place there.
    agent_queue.mark(run, agent_queue.items(run)[1].id, "replied", error=agent_queue.KEPT_THERE)
    assert agent_queue.queue_kept(run, str(third.request_id), typed=True, own="") and [item.state for item in agent_queue.items(run)] == ["replied", "pending"]
    assert editor.carry_on(closed, now + 300) == [] and [event.text for event in reg.read_messages(run)] == ["one", "two", "three"]


def test_a_message_his_open_editor_read_is_settled_by_the_clients_own_pass_which_then_starts_nothing(
        base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _no_live_claude: list[dict]) -> None:
    """Four messages handed to an open session stayed « handed » for days, its CLI started every 10 s for them: only a page
    reading that conversation settled them. The pass settles them, however far back a long session wrote them."""
    agents = _agents(base, tmp_path, continue_conversations=True).model_copy(update={"editor_projects": tmp_path / "projects"})
    path, session = _editor(tmp_path, base, base / "project")
    editor = next(kind for kind in EditorConversations.every(agents) if kind.provider.name == "claude")
    _no_live_claude.append({"pid": 4242, "sessionId": str(session), "status": "busy"})
    monkeypatch.setattr(editor_hook, "TRANSCRIPT_TAIL", 64)
    starts = []
    monkeypatch.setattr(ClaudeCodeProvider, "live_sessions", lambda self: starts.append(1) or _no_live_claude)
    editor_hook.keep(editor.inbox, str(session), "far", "read long ago")
    editor_hook.keep(editor.inbox, str(session), "gone", "its hook's answer was lost")
    far, gone = editor_hook.take(editor.inbox, str(session))
    with path.open("a") as transcript:
        transcript.write(json.dumps({"content": editor_hook.handed([far])}) + "\n" + json.dumps({"content": "x" * 500}) + "\n")
    handed = time.time() - editor_hook.SEEN_WITHIN_SECONDS - 60
    for file in editor.inbox.glob(f"*{editor_hook.READ}"):
        os.utime(file, (handed, handed))
    assert editor.carry_on({}, time.time()) == [] and starts == []
    assert [file.name.split(".")[2:] for file in sorted(editor.inbox.glob("*.*.*.*"))] == [["far", "seen"], ["gone", "lost"]]
    # Read minutes ago, far back already, and its editor closes: never sent again as a turn.
    editor_hook.keep(editor.inbox, str(session), "just", "read just now")
    with path.open("a") as transcript:
        transcript.write(json.dumps({"content": editor_hook.handed(editor_hook.take(editor.inbox, str(session)))}) + "\n" + json.dumps({"content": "x" * 500}) + "\n")
    run = reg.AgentRun(run_id=str(uuid4()), provider="claude", name="r", cwd=str(tmp_path), started_at=1.0, provider_session_id=str(session))
    assert editor.go_on(run) == [] and not editor_hook.unread(editor.inbox)


def test_looks_at_a_kept_message_nothing_happens_to_are_spaced_and_one_that_moved_is_looked_at_again_at_once() -> None:
    looks, kept = KeptLooks(), {"one": 0.0}
    at = [now for now in range(10, 610, 10) if looks.due(kept, float(now))]
    assert at[:4] == [10, 30, 60, 120] and len(at) == 12                       # one a minute at most, of 60 passes
    assert looks.due({**kept, "two": 611.0}, 612.0) and looks.due({**kept, "two": 611.0}, 622.0)   # new: again once it can be unheard
    assert not looks.due({**kept, "two": 611.0}, 632.0)
    looks.closed["session"] = 640.0
    assert looks.due({**kept, "two": 611.0}, 642.0) and not looks.due({**kept, "two": 611.0}, 652.0)
    assert [now for now in range(662, 702, 10) if looks.due({**kept, "two": 611.0}, float(now))] == [662, 692]   # its messages are due at 685
    looks.closed.clear()
    assert not looks.due({}, 1000.0)


def test_words_sent_after_his_editor_closed_go_behind_those_still_waiting_for_it(
        base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _no_live_claude: list[dict]) -> None:
    agents = _agents(base, tmp_path, continue_conversations=True).model_copy(update={"editor_projects": tmp_path / "projects"})
    _, session = _editor(tmp_path, base, base / "project")
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)
    _no_live_claude.append({"pid": 4242, "sessionId": str(session)})
    kept = _answer(agents, _request("continue", session_id=str(session), text="one"))
    _no_live_claude.clear()
    sent = _answer(agents, _request("continue", session_id=str(session), text="two"))
    assert [item.message_id for item in agent_queue.items(str(kept.run_id))] == [str(kept.request_id), str(sent.request_id)]


@pytest.mark.skipif(sys.platform == "win32", reason="links and advisory locks as POSIX has them")
def test_the_hook_install_keeps_a_linked_settings_file_a_link_and_waits_for_the_other_writer(
        base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Security read 12-21: a settings file that is a link became a plain file; and the prompt install, which merges its
    own hooks into the same file under no shared lock, lost one side's hooks. The link's target is what is written; both
    writers take the one lock of that file (`file_lock.writing`): while the other holds it, nothing is read or written,
    and past its patience the install is refused, never forced."""
    agents = _agents(base, tmp_path, continue_conversations=True).model_copy(update={"editor_projects": tmp_path / "projects"})
    real = tmp_path / "dotfiles" / "claude-settings.json"
    real.parent.mkdir()
    real.write_text(json.dumps({"model": "opus"}))
    settings = tmp_path / "settings.json"
    settings.symlink_to(real)
    editor = next(kind for kind in EditorConversations.every(agents) if kind.provider.name == "claude")
    editor.hooked()
    assert settings.is_symlink() and json.loads(real.read_text())["model"] == "opus" and "Stop" in json.loads(real.read_text())["hooks"]
    monkeypatch.setattr("galaius.machine.editors.SETTINGS_PATIENCE", 0.2)
    real.write_text(json.dumps({"model": "opus"}))
    with file_lock.writing(settings):                                  # the prompt install is merging its hooks
        with pytest.raises(AgentRefused, match="cannot hand it your message"):
            editor.hooked()
        assert json.loads(real.read_text()) == {"model": "opus"}       # nothing written over what it holds
    editor.hooked()
    assert "Stop" in json.loads(real.read_text())["hooks"]
    assert "writing(settings)" in Path(projection.__file__).read_text()  # the other writer takes the same lock
    assert not list(tmp_path.glob(".settings*")) and not list(real.parent.glob(".*"))   # and nothing is added beside his settings


@pytest.mark.parametrize("name", ["Devis été.pdf", "plan.docx", "notes.json", "tout.zip", "Makefile"])
def test_a_file_sent_to_a_conversation_of_his_editor_is_named_to_it_by_a_path_it_can_read(
        base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _no_live_claude: list[dict], name: str) -> None:
    """12-23 « I'm not even able to drop files in the main chat.... Such as pdfs, or basically anything »: open in his editor, at
    rest, or answering, the conversation is told where the file is, under a name ending as the file's does; its transcript holds
    the file; one the server no longer holds refuses the message, and no run is made for it."""
    agents = _agents(base, tmp_path, continue_conversations=True).model_copy(update={"editor_projects": tmp_path / "projects"})
    body = b"%PDF-1.7 what he dropped"
    key = file_key(body, key_suffix(name))
    held = {key: body}

    def pull(self, asked: str, target: Path) -> int:
        if asked not in held:
            raise WorkspaceRefused("source_missing", "the server does not hold this file")
        return target.write_bytes(held[asked])

    monkeypatch.setattr(WorkspaceTransfers, "pull_file", pull)
    turns: list[str] = []

    def launched(provider, run, text, *, environment):
        turns.append(text)
        reg.begin_turn(run.run_id, pid=os.getpid())

    monkeypatch.setattr("galaius.machine.agents.launch_editor_turn", launched)
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)
    files = [{"key": key, "name": name}]

    def told(text: str) -> None:
        (path,) = re.findall(re.escape(f"[Fichier joint « {name} » : ") + r"(.+)\]", text)
        ending = Path(key).suffix
        assert Path(path).read_bytes() == body and Path(path).suffix == (".txt" if ending == ".json" else ending or ".open")
        Path(path).write_bytes(b"changed by the agent")   # its own copy: what the run keeps for the web is not touched
        Path(path).unlink()

    _, editor = _editor(tmp_path, base, base / "project")
    with pytest.raises(AgentRefused):
        _answer(agents, _request("continue", session_id=str(editor), text="read", files=[{"key": file_key(b"gone", ".pdf"), "name": "gone.pdf"}]))
    assert agents.runs.read() == () and turns == []
    # At rest: a turn of its own opens on it; the next, sent while it answers, waits in the queue, the file alone.
    run_id = str(_answer(agents, _request("continue", session_id=str(editor), text="read this", files=files, origin="typed")).run_id)
    told(turns[0])
    sent = _request("send", run_id=run_id, text="", files=files, origin="typed")
    _answer(agents, sent)
    run = reg.get_run(run_id)
    told(agent_queue.items(run_id)[0].turn.prompt(run, str(sent.id)))
    assert [[(file.key, file.name, file.story.size) for file in event.files] for event in reg.read_messages(run_id)] == [[(key, name, len(body))]] * 2
    assert reg.RunFiles.path(run_id, key).read_bytes() == body
    # Open in his editor: kept for that very process, which its hook hands it to.
    _, open_there = _editor(tmp_path, base, base / "project")
    _no_live_claude.append({"pid": 4242, "sessionId": str(open_there), "kind": "interactive", "status": "busy"})
    kept = _answer(agents, _request("continue", session_id=str(open_there), text="and this", files=files, origin="typed"))
    assert kept.reads_at == "editor"
    told(_hook_reads(tmp_path, open_there))
    # Neither copy is taken for a run's record.
    assert {run.run_id for run in reg.list_runs()} == {run_id, str(kept.run_id)}


def test_a_message_sent_while_a_continued_conversation_answers_waits_in_its_queue_for_the_next_turn(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """2026-10-30 « stop placing hard rules »: a message to a continued conversation still answering was refused (« send this
    once it has finished »); it is now queued durably, in its order: read by that turn after its next tool call (its CLI
    reads mid-turn, 2026-12-20), else opened by the run's dispatcher once that turn ends
    (`test_messages_to_a_continued_editor_conversation_wait_in_its_queue_and_open_its_turns_in_order`)."""
    agents = _agents(base, tmp_path, continue_conversations=True).model_copy(update={"editor_projects": tmp_path / "projects"})
    _, inside = _editor(tmp_path, base, base / "project" / "src")
    turns: list[str] = []

    def launched(provider, run, text, *, environment):  # as `launch_editor_turn`: its turn runs once it returns
        turns.append(text)
        reg.begin_turn(run.run_id, pid=os.getpid())

    monkeypatch.setattr("galaius.machine.agents.launch_editor_turn", launched)
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)
    monkeypatch.setattr(MachineAgents, "folder_marks", lambda self, folder: {PROJECT_SETTINGS_OFF: "1"})  # a folder placed from the web
    started = _answer(agents, _request("continue", session_id=str(inside), text="first"))
    run = reg.get_run(str(started.run_id))
    assert run is not None
    answers = [agents.continue_turn(run, text, request_id=uuid4()) for text in ("second", "third")]
    assert [answer.reads_at for answer in answers] == ["next_step", "next_step"] and turns == ["first"]
    # Each carries its folder's marks to the dispatcher, whose environment is its first caller's.
    assert [(item.turn.kind, item.state, getattr(item.turn, "marks", None)) for item in agent_queue.items(run.run_id)] == [("editor", "pending", {PROJECT_SETTINGS_OFF: "1"})] * 2
    assert [event.text for event in reg.read_messages(run.run_id)] == ["first", "second", "third"]


@pytest.mark.parametrize(("pinned", "asked", "allowed"), [
    (None, 95, None),
    ({}, 95, None),
    ({"capped": {"window": "weekly", "used_percent": 81, "cap_percent": 80, "at_cap": "finish"}}, 95, 95),
], ids=["no-subscription", "no-cap", "past-its-cap"])
def test_an_allowance_for_a_run_no_cap_holds_changes_nothing_and_one_past_its_cap_is_given(base: Path, tmp_path: Path, pinned: dict | None, asked: int, allowed: int | None) -> None:
    """2026-10-30 « stop placing hard rules »: an allowance on a run no cap holds (released since the server read it) was
    refused (« no cap holds this run »); it changes nothing and says so. The share past the cap is the server's rule."""
    agents = _agents(base, tmp_path)
    run_id = str(uuid4())
    subscription = None if pinned is None else RunSubscription.model_validate({"subscription_id": str(UUID(int=7)), "limits": {}, **pinned})
    reg.save_run(reg.AgentRun(run_id=run_id, provider="claude", name="r", cwd=str(base / "project"), started_at=1.0, pid=os.getpid(), status="running", subscription=subscription))
    agents.runs.add(WebRun(run_id=UUID(run_id), root="project"))
    answer = _answer(agents, _request("allowance", run_id=run_id, up_to_percent=asked))
    stored = reg.get_run(run_id)
    assert stored is not None
    given = stored.subscription.allowance if stored.subscription is not None else None
    assert (given.up_to_percent if given is not None else None, answer.detail.startswith("nothing to allow")) == (allowed, allowed is None)


def test_editor_conversations_need_their_own_opt_in(base: Path, tmp_path: Path) -> None:
    with pytest.raises(PermissionError, match="continuing your editor conversations"):
        _answer(_agents(base, tmp_path), _request("sessions"))


def test_an_approval_answer_must_match_what_is_waiting(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    agents = _agents(base, tmp_path, answer_approvals=True).model_copy(update={"sessions": MachineSessions(base)})
    run_id = str(uuid4())
    reg.save_run(reg.AgentRun(run_id=run_id, kind="conversation", provider="codex", name="s", cwd=str(base / "project"), started_at=1.0, status="waiting", pid=os.getpid()))
    agents.runs.add(WebRun(run_id=run_id, root="project", kind="session"))
    asked = {"id": "i1", "kind": "file_change_approval", "title": "Apply?", "fields": [{"key": "decision", "kind": "choice", "label": "Allow?", "options": ["accept", "decline"]}], "disclosure": ["edit a.py"]}
    reg.events_path(run_id).write_text(json.dumps({"kind": "interaction", "at": 1, "event_id": "i1", "interaction": asked}) + "\n")
    monkeypatch.setattr(reg, "read_events", lambda rid: [reg.AgentEvent.model_validate({"kind": "interaction", "event_id": "i1", "interaction": asked})])
    answered = []

    class Host:
        async def answer(self, rid, interaction, values):
            answered.append((interaction, values))

    async def host(self):
        return Host()
    monkeypatch.setattr(MachineSessions, "host", host)
    pending = _answer(agents, _request("runs")).runs[0].pending
    assert [item.id for item in pending] == ["i1"] and pending[0].digest == interaction_digest(pending[0].model_dump(mode="json"))
    with pytest.raises(AgentRefused, match="no longer the one waiting") as refused:
        _answer(agents, _request("answer", run_id=run_id, interaction_id="i1", digest="0" * 64, values={"decision": "decline"}))
    assert refused.value.refusal.reason == "not_here"
    with pytest.raises(AgentRefused, match="accepted in the editor") as refused:
        _answer(agents, _request("answer", run_id=run_id, interaction_id="i1", digest=pending[0].digest, values={"decision": "accept"}))
    assert refused.value.refusal.reason == "in_editor"
    _answer(agents, _request("answer", run_id=run_id, interaction_id="i1", digest=pending[0].digest, values={"decision": "decline"}))
    assert answered == [("i1", {"decision": "decline"})]


def test_sessions_and_unknown_models_are_refused_without_their_setting(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    agents = _agents(base, tmp_path)
    with pytest.raises(PermissionError, match="approvals from the web is off"):
        _answer(agents, _request("start", root="project", kind="session", text="hi"))
    with pytest.raises(AgentRefused, match="runs on the model its rule picks") as refused:
        _answer(agents, _request("start", root="project", role="app-engineer", provider="claude", model="claude-sonnet-5", text="go"))
    assert refused.value.refusal.reason == "model_by_policy"


def test_a_message_to_a_session_on_its_turn_waits_for_the_turn_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    delivered, busy = [], [True, True, False]

    class Host:
        async def send(self, run_id, text, media=()):
            if busy and busy.pop(0):
                raise ConversationRefused("conflict", "Conversation already has an active turn.")
            await asyncio.sleep(0.05)
            delivered.append(text)

    sessions = MachineSessions(tmp_path)
    async def host(self):
        return Host()
    monkeypatch.setattr(MachineSessions, "host", host)

    one, two = uuid4(), uuid4()

    async def scenario():
        first = await sessions.send("r", "one", one)
        second = await sessions.send("r", "two", two)
        unread = sessions.read("r")
        await asyncio.wait_for(sessions._deliveries["r"], 20)
        return first, second, unread
    assert asyncio.run(scenario()) == ("queued", "queued", ()) and delivered == ["one", "two"]
    assert sessions.read("r") == (two, one)  # each read once its turn opened on it, the latest first

    async def cut_off():  # the web asks again after the first send was cut off mid-hand-over: one turn
        first = asyncio.create_task(sessions.send("s", "three", three))
        await asyncio.sleep(0)
        first.cancel()
        return await sessions.send("s", "three", three)
    three = uuid4()
    assert asyncio.run(cut_off()) == "sent" and delivered == ["one", "two", "three"] and asyncio.run(sessions.send("r", "two", two)) == "sent"


def test_a_continued_copy_stops_taking_turns_once_the_opt_in_is_off(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    on = _agents(base, tmp_path, continue_conversations=True).model_copy(update={"editor_projects": tmp_path / "projects"})
    _, editor = _editor(tmp_path, base, base / "project")
    monkeypatch.setattr("galaius.machine.agents.launch_editor_turn", lambda *args, **kwargs: None)
    copy = _answer(on, _request("continue", session_id=str(editor), text="go"))
    reg.finish(str(copy.run_id), exit_code=0, first=0)
    off = on.model_copy(update={"continue_conversations": False})
    with pytest.raises(PermissionError, match="continuing your editor conversations"):
        _answer(off, _request("send", run_id=str(copy.run_id), text="and more"))


def test_a_failed_first_turn_never_leaves_the_copy_running(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    agents = _agents(base, tmp_path, continue_conversations=True).model_copy(update={"editor_projects": tmp_path / "projects"})
    _, editor = _editor(tmp_path, base, base / "project")
    def refuse(*args, **kwargs):
        raise OSError("claude is not installed")
    monkeypatch.setattr("galaius.machine.agents.launch_editor_turn", refuse)
    with pytest.raises(OSError):
        _answer(agents, _request("continue", session_id=str(editor), text="go"))
    assert [run.status for run in _answer(agents, _request("runs")).runs] == ["failed"]


def test_questions_of_a_turn_that_ended_are_no_longer_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = {"id": "i1", "kind": "command_approval", "title": "Run?", "fields": [{"key": "decision", "kind": "choice", "label": "Allow?", "options": ["accept", "decline"]}], "disclosure": ["ls"]}
    events = [{"kind": "interaction", "event_id": "i1", "interaction": asked}, {"kind": "cancelled", "event_id": "t1"},
              {"kind": "interaction", "event_id": "i2", "interaction": {**asked, "id": "i2"}}, {"kind": "interaction_resolved", "event_id": "i2:closed:declined"},
              {"kind": "interaction", "event_id": "i3", "interaction": {**asked, "id": "i3"}}]
    monkeypatch.setattr(reg, "read_events", lambda run_id: [reg.AgentEvent.model_validate(event) for event in events])
    assert [item.id for item in MachineAgents.pending("r")] == ["i3"]


def test_a_continued_conversation_opens_with_the_editor_history_before_its_run(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Its own turns are in the same transcript once it continued in place: the history ahead of its lines stops at its
    start (the transcript's UTC times read as UTC), so none is shown twice."""
    agents = _agents(base, tmp_path, continue_conversations=True).model_copy(update={"editor_projects": tmp_path / "projects"})
    path, editor = _editor(tmp_path, base, base / "project")
    monkeypatch.setattr("galaius.machine.agents.launch_editor_turn", lambda *args, **kwargs: None)
    run = _answer(agents, _request("continue", session_id=str(editor), text="go"))
    begun = reg.get_run(str(run.run_id)).started_at

    def stamp(at: float) -> str:
        return datetime.fromtimestamp(at, UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")

    with path.open("a") as out:
        out.write(json.dumps({"type": "user", "timestamp": stamp(begun - 60), "message": {"role": "user", "content": "Also the logo"}}) + "\n")
        out.write(json.dumps({"type": "user", "timestamp": stamp(begun + 2), "message": {"role": "user", "content": "go"}}) + "\n")
    lines = [json.loads(line) for line in _answer(agents, _request("tail", run_id=str(run.run_id))).lines]
    assert [(line["kind"], line["text"]) for line in lines] == [("prompt", "Fix the header"), ("text", "Header fixed."), ("prompt", "Also the logo")]
    assert abs(lines[-1]["at"] - (begun - 60)) < 2


def test_codex_conversations_of_the_owner_continue_as_a_session_copy(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    agents = _agents(base, tmp_path, continue_conversations=True, answer_approvals=True).model_copy(
        update={"sessions": MachineSessions(base), "editor_projects": tmp_path / "projects"})
    owners, ours = str(uuid4()), str(uuid4())
    forked = []

    class Host:
        async def threads(self, route):
            return [{"id": owners, "preview": "Plan the page", "cwd": str(base / "project"), "originator": "codex_vscode", "updatedAt": 100},
                    {"id": ours, "preview": "Run ls", "cwd": str(base / "project"), "originator": "galaius", "updatedAt": 200},
                    {"id": str(uuid4()), "preview": "elsewhere", "cwd": str(base / "other"), "originator": "codex_cli_rs", "updatedAt": 300}]

        async def fork(self, thread_id, prompt, workspace, *, route_id, model, media=()):
            forked.append((thread_id, prompt, workspace))
            return reg.AgentRun(run_id=str(uuid4()), provider="codex", name="copy", cwd=str(workspace))

    async def host(self):
        return Host()

    async def route(self):
        return "codex:local_session", ("gpt-6-luna",), ""
    monkeypatch.setattr(MachineSessions, "host", host)
    monkeypatch.setattr(MachineSessions, "route", route)
    listed = _answer(agents, _request("sessions")).sessions
    assert [(str(item.session_id), item.provider, item.title) for item in listed] == [(owners, "codex", "Plan the page")]
    started = _answer(agents, _request("continue", session_id=owners, text="- go on"))
    assert forked == [(owners, "- go on", base.resolve() / "project")] and agents.runs.read()[-1].kind == "session"
    assert agents.runs.read()[-1].run_id == started.run_id
    # The turns of the copies made before it come apart from his words (`AgentContinueRequest.preface`): a copy reads them first.
    _answer(agents, _request("continue", session_id=owners, text="- and then", origin="typed", preface="Earlier:\n- go on\n\n"))
    assert forked[-1][1] == "Earlier:\n- go on\n\n- and then"


def test_options_for_a_role_ask_the_pc_what_its_rule_picks(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    agents = _agents(base, tmp_path)
    monkeypatch.setattr(MachineAgents, "role_models", lambda self, role: (MachineAgentModel(provider="claude", model="claude-sonnet-5"),) if role == "source-validator" else ())
    assert [(item.provider, item.model) for item in _answer(agents, _request("options", role="source-validator")).models] == [("claude", "claude-sonnet-5")]


def test_a_roles_models_are_the_first_of_the_one_list_a_start_walks(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The box's model is the start's first candidate: ONE ranking over every CLI (a rank only compares inside one list: a list
    per CLI put each CLI's best at rank 0 and the CLI listed first won — box « Codex », start « Claude »), each CLI's first
    candidate in that order, a CLI refusing the role's tool rules left out."""
    from types import SimpleNamespace
    from galaius.machine import agents as module

    asked: list[list[str]] = []
    def provider(name: str, refuses: bool = False):
        def validate(*_args, **_kwargs):
            if refuses:
                raise ValueError("tools")
        return SimpleNamespace(name=name, available=lambda: True, validate_tool_policy=validate)
    cli = [provider("codex"), provider("claude"), provider("gemini", refuses=True)]
    walk = [SimpleNamespace(provider=name, model=model, rank=rank) for name, model, rank in
            (("claude", "claude-haiku-5-5", 4), ("gemini", "gemini-x", 5), ("codex", "gpt-5-nano", 6), ("claude", "claude-sonnet-5-5", 7))]
    policy = SimpleNamespace(criterion_for=lambda role: "provider ~ claude and price.in < 2", provider_active=lambda name: True, weights_for=lambda role: "",
                             tools_for=lambda role: (), accepts_coarse_tool_policy=lambda role, name: False)
    def rank(criterion, environment, *, providers, **_kwargs):
        asked.append([item.name for item in providers])
        return tuple(walk)
    monkeypatch.setattr(module, "load_policy", lambda: policy)
    monkeypatch.setattr(module, "program_providers", lambda: cli)
    monkeypatch.setattr(module, "rank_candidates", rank)
    models = _agents(base, tmp_path).role_models("main")
    assert asked == [["codex", "claude", "gemini"]]  # one ranking, not one per CLI
    assert [(item.provider, item.model) for item in models] == [("claude", "claude-haiku-5-5"), ("codex", "gpt-5-nano")]


def test_settings_survive_a_bad_answer_and_no_pc_takes_a_program_switch(base: Path, tmp_path: Path) -> None:
    """A PC whose model read fails still answers with its providers, and says why the models are missing. Programs are
    switched for every PC of the workspace (its agent catalog, owner 2026-11-16 « the rules should be online, not local ! »):
    no request switches one on a PC."""
    seen = tmp_path / "argv.json"
    recorder = ("python3", "-c", f"import json,sys; json.dump(sys.argv[1:], open({str(seen)!r}, 'w')); print('not json')")
    agents = _agents(base, tmp_path, cli=recorder)
    with pytest.raises(ValidationError):  # no request switches a program on one PC
        _request("provider", provider="codex", active=False)
    settings = _answer(agents, _request("settings"))
    assert json.loads(seen.read_text()) == ["config", "models", "--json-out"]
    assert settings.tool_models == () and settings.detail.startswith("models not read here")
    assert {item.provider for item in settings.providers} == set(AGENT_PROGRAMS)


def test_settings_carry_each_tool_rule_as_the_pc_resolves_it(base: Path, tmp_path: Path) -> None:
    payload = {"ok": True, "roles": [{"role": "image", "criterion": "cap.vlm", "configured": False, "models": [{"provider": "gemini", "model": "gemini/x"}], "reason": ""},
                                     {"role": "audio", "criterion": "cap.nope", "configured": True, "models": [], "reason": "unknown capability"}]}
    agents = _agents(base, tmp_path, cli=("python3", "-c", f"print({json.dumps(json.dumps(payload))})"))
    settings = _answer(agents, _request("settings"))
    assert [(role.role, role.configured, [m.model for m in role.models], role.reason) for role in settings.tool_models] == [
        ("image", False, ["gemini/x"], ""), ("audio", True, [], "unknown capability")]


def test_a_rule_that_cannot_be_read_says_why_instead_of_resolving(monkeypatch: pytest.MonkeyPatch) -> None:
    from galaius.cli.commands import config as cli_config
    from galaius.config.settings import Config

    class Settings:  # the runtime proxy's surface, without reading this computer's account
        inner = Config(audio_criteria="cap.not_a_capability")
        def refresh(self): return self
        def __getattr__(self, name): return getattr(self.inner, name)

    monkeypatch.setattr(cli_config, "config", Settings())
    roles = {role["role"]: role for role in cli_config._tool_models()["roles"]}
    assert roles["audio"]["configured"] and roles["audio"]["models"] == [] and roles["audio"]["reason"]
    assert not roles["sovereign"]["configured"] and roles["sovereign"]["criterion"] == "cap.vlm"
    assert set(roles) == {"image", "component", "video", "audio", "sovereign"}


def _signed_settings(config: MachineConfig, version: int, based_on: int, **settings) -> dict:
    update = MachineAgentSettingsUpdate(machine={"id": config.machine_id}, workspace_id=config.workspace_id, version=version, based_on=based_on,
                                        settings=settings, changed_by=uuid4(), changed_at=datetime.now(UTC), signature="0" * 64)
    return {**update.model_dump(mode="json"), "signature": signing.signature(config.token.get_secret_value(), update)}


def test_web_settings_apply_once_from_the_revision_the_page_read(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A web version applies only newer than the last, built from this PC's current revision, signed
    for this machine, below full access, while web control is on here; every outcome is reported."""
    runner = MachineRunner(config_path=tmp_path / "machine.json")
    config = _config(base, run_agents=False, agent_roots=())
    runner.save(config)
    monkeypatch.setattr(MachineRunner, "audit", staticmethod(lambda log, entry: None))

    class Socket:
        sent: list[dict] = []
        async def send(self, text: str) -> None:
            self.sent.append(json.loads(text)["state"])

    def apply(payload: dict) -> dict:
        asyncio.run(runner._apply_web_settings(Socket(), config, payload))
        return Socket.sent[-1]

    first = _signed_settings(config, 1, 0, run_agents=True, agent_roots=("project", "workspaces/new"), agent_permission="read_only")
    state = apply(first)
    assert (base / "workspaces" / "new").is_dir()  # a folder the web names is created on the PC
    runner.update(lambda current: current.model_copy(update={"agent_roots": ("project",)}))
    assert (state["revision"], state["version"], state["detail"], state["settings"]["agent_roots"]) == (1, 1, "", ["project", "workspaces/new"])
    assert apply(first)["detail"].startswith("version 1 is not newer") and Socket.sent[-1]["refused_version"] == 1
    runner.update(lambda current: current.model_copy(update={"agent_permission": "workspace_write"}))  # a change made on the PC
    assert "changed on this computer" in apply(_signed_settings(config, 2, 1, run_agents=True, agent_roots=("project", "other")))["detail"]
    full = _signed_settings(config, 2, 2, run_agents=True)
    full["settings"]["agent_permission"] = "full_access"
    sent = len(Socket.sent)
    asyncio.run(runner._apply_web_settings(Socket(), config, full))  # not even a valid web version: dropped
    assert len(Socket.sent) == sent and runner.load().agent_permission == "workspace_write"
    assert "signature" in apply({**_signed_settings(config, 2, 2), "signature": "0" * 64})["detail"]
    # Taking power away applies even when built from an older revision (the web's stop).
    assert apply(_signed_settings(config, 2, 1, run_agents=False, agent_roots=("project",)))["detail"] == ""
    runner.update(lambda current: current.model_copy(update={"remote_settings": False}))
    assert "web control" in apply(_signed_settings(config, 3, 3))["detail"]
    held = runner.load()
    assert (held.run_agents, held.agent_roots, held.agent_permission, held.settings_revision, held.web_settings_version) == (False, ("project",), "workspace_write", 4, 2)


def test_a_start_asks_less_never_more_and_a_cloned_workspace_loads_no_project_settings(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Launched in this process, in the scrubbed machine environment with this PC's persisted
    settings applied (as the CLI child had it), never this process's own: not even the identity of
    a run whose shell started the runner."""
    seen = _launches(monkeypatch)
    UserConfig.PATH.parent.mkdir(parents=True, exist_ok=True)
    UserConfig.PATH.write_text("OLLAMA_HOST=http://gpu-box:11434\n")
    runner_parent = str(uuid4())
    reg.save_run(reg.AgentRun(run_id=runner_parent, provider="claude", name="p", cwd=str(base), started_at=1.0, session_id="another-conversation"))
    monkeypatch.setenv("GALAIUS_PARENT_RUN_ID", runner_parent)
    agents = _agents(base, tmp_path, agent_permission="workspace_write")
    agents.workspaces.jobs.put(MachineWorkspaceJob(id=uuid4(), root="project", name="src", origin="github.com/o/r", state="ready", started_at=datetime.now(UTC)))
    for asked, path, scope, untrusted in ((None, "", "workspace_write", None), ("read_only", "src/deep", "read_only", "1"), ("full_access", "", "workspace_write", None)):
        _answer(agents, _request("start", root="project", path=path, role="tester", text="- go", **({"permission": asked} if asked else {})))
        launched = seen[-1]
        assert (launched["permission_mode"], launched["environment"].get(PROJECT_SETTINGS_OFF), launched["task"]) == (scope, untrusted, "- go")
        assert launched["environment"].keys() <= {"PATH", PROJECT_SETTINGS_OFF, UNTRUSTED_FOLDERS, "OLLAMA_HOST"} and launched["environment"]["OLLAMA_HOST"] == "http://gpu-box:11434"
        assert launched["session"] == "web-test" and launched["quota_window"] == 4.0


@pytest.mark.parametrize("cut", ["joined", "cancelled", "restarted", "outlived"])
def test_a_start_asked_again_under_its_id_is_never_a_second_agent(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut: str) -> None:
    """visual-critic launch r1: the line cut while a start was on its way (its PC frozen 30 s), the server asked again, and
    one press made two runs. Asked again under the same id (`agent_start_once`) while the first still launches (`joined`),
    after the request that carried it was cancelled with its line (`cancelled`), or after this runner restarted
    (`restarted`: a new answerer, the runs file kept), or after the first asker gave up waiting while the agent still
    launched (`outlived`, visual-critic launch r2: the PC frozen 170 s, past `START_SECONDS`): the one run that id started,
    its agent launched once."""
    if cut == "outlived":
        monkeypatch.setattr("galaius.machine.agents.START_SECONDS", 0.05)
    seen: list[str] = []
    run_id = uuid4()

    async def launch(provider, task, **options):
        seen.append(task)
        await asyncio.sleep(0.3)
        return SimpleNamespace(run_id=str(run_id))

    monkeypatch.setattr("galaius.machine.agents.run_agent", launch)
    request = _request("start", root="project", role="main", text="the footer")

    async def asked() -> tuple[MachineAgentAnswer, ...]:
        first = asyncio.ensure_future(_agents(base, tmp_path).answer(request))
        await asyncio.sleep(0.1)
        if cut == "cancelled":
            first.cancel()
            return (await _agents(base, tmp_path).answer(request),)
        if cut == "outlived":
            with pytest.raises(AgentRefused, match="still starting"):
                await first
            monkeypatch.setattr("galaius.machine.agents.START_SECONDS", 5.0)  # asked again while its agent still launches
            return (await _agents(base, tmp_path).answer(request),)
        if cut == "joined":
            return tuple(await asyncio.gather(first, _agents(base, tmp_path).answer(request)))
        return (await first,)

    answers = asyncio.run(asked())
    if cut == "restarted":
        answers = (*answers, _answer(_agents(base, tmp_path), request))
    assert seen == ["the footer"] and {answer.run_id for answer in answers} == {run_id} and all(answer.error is None for answer in answers)
    assert [run.run_id for run in WebRuns(path=tmp_path / "web-runs.json").read()] == [run_id]


def test_a_start_is_answered_once_its_run_exists_not_when_its_quota_window_ends(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Owner 2026-11-25: a send took 5.9 s to read « working » (24 s under load) because the start waited for the run's quota
    window: the answer comes at `registered`, the run is the web's by then (asked again under its id it is the same run), and the
    walk goes on after it."""
    walked: list[str] = []

    async def launch(provider, task, *, run_id, registered, **options):
        reg.register(run_id=run_id, pid=None, provider="claude", name="w", agent="main", model="m", cwd=options["cwd"], task=task)
        registered(run_id)
        await asyncio.sleep(1.5)  # the quota window of its first candidate
        walked.append(run_id)
        return SimpleNamespace(run_id=run_id)

    monkeypatch.setattr("galaius.machine.agents.run_agent", launch)
    request = _request("start", root="project", role="main", text="the footer")

    async def asked() -> tuple[float, MachineAgentAnswer, MachineAgentAnswer]:
        agents = _agents(base, tmp_path)
        began = time.monotonic()
        first = await agents.answer(request)
        waited = time.monotonic() - began
        assert walked == [], "answered while its walk still runs"
        again = await _agents(base, tmp_path).answer(request)
        await asyncio.sleep(1.8)
        return waited, first, again

    waited, first, again = asyncio.run(asked())
    assert waited < 1.0 and first.error is None and again.run_id == first.run_id
    assert walked == [str(first.run_id)] and [run.run_id for run in WebRuns(path=tmp_path / "web-runs.json").read()] == [first.run_id]


@pytest.mark.parametrize("server", ["answers", "is slow", "fails"])
def test_a_start_reads_what_he_gave_its_agent_a_moment_ago_and_never_waits_long_for_it(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, server: str) -> None:
    """2026-12-28: a tool given, then a message at once: the PC reads its list every 15 s, so the agent started without the tool."""
    read: list[str] = []
    release = threading.Event()

    def renewed() -> None:
        if server == "is slow":
            release.wait(20)
        if server == "fails":
            raise OSError("no route")
        read.append("list")

    async def launch(provider, task, *, run_id, registered, **options):
        read.append("start")
        reg.register(run_id=run_id, pid=None, provider="claude", name="w", agent="main", model="m", cwd=options["cwd"], task=task)
        registered(run_id)
        return SimpleNamespace(run_id=run_id)
    monkeypatch.setattr("galaius.machine.agents.ToolGateway.renewed", renewed)
    monkeypatch.setattr("galaius.machine.agents.TOLD_WITHIN", 0.3)
    monkeypatch.setattr("galaius.machine.agents.run_agent", launch)

    async def asked() -> MachineAgentAnswer:
        try:
            return await asyncio.wait_for(_agents(base, tmp_path).answer(_request("start", root="project", role="main", text="the crate")), 10)
        finally:
            release.set()
    assert asyncio.run(asked()).error is None
    assert read[:2] == (["list", "start"] if server == "answers" else ["start", "list"] if server == "is slow" else ["start"])


def test_a_walk_that_fails_after_its_start_was_answered_ends_the_run_failed_with_why(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def launch(provider, task, *, run_id, registered, **options):
        reg.register(run_id=run_id, pid=None, provider="claude", name="w", agent="main", model="m", cwd=options["cwd"], task=task)
        registered(run_id)
        await asyncio.sleep(0.2)
        raise ModelUnavailable(sentence="No candidate for 'main' can start on this machine")

    monkeypatch.setattr("galaius.machine.agents.run_agent", launch)

    async def asked() -> MachineAgentAnswer:
        answer = await _agents(base, tmp_path).answer(_request("start", root="project", role="main", text="hi"))
        assert reg.get_run(str(answer.run_id)).status == "running", "answered before the walk failed"
        await asyncio.sleep(0.6)
        return answer

    answer = asyncio.run(asked())
    failed = reg.get_run(str(answer.run_id))
    assert answer.error is None and failed.status == "failed" and "No candidate for 'main'" in failed.last


def test_a_walk_that_fails_before_any_run_exists_is_still_the_starts_own_refusal(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def launch(provider, task, **options):
        raise ModelUnavailable(sentence="No candidate for 'main' can start on this machine")

    monkeypatch.setattr("galaius.machine.agents.run_agent", launch)
    with pytest.raises(RuntimeError, match="No candidate"):
        _answer(_agents(base, tmp_path), _request("start", root="project", role="main", text="hi"))


def test_a_cloned_workspace_start_tells_the_agent_cli_to_load_no_folder_settings() -> None:
    """The switch travels in the run's own environment, not this process's: a runner launching
    in-process for an untrusted clone still starts its CLI with the folder's settings off."""
    assert PROJECT_SETTINGS_OFF not in os.environ
    options = dict(cwd=".", model="m", mcp_config=None, run_id=str(uuid4()))
    trusted = ClaudeCodeProvider().command("go", **options, environment={})
    untrusted = ClaudeCodeProvider().command("go", **options, environment={PROJECT_SETTINGS_OFF: "1"})
    assert [flag for flag in untrusted if flag not in trusted] == list(ClaudeCodeProvider.folder_settings_off)


@pytest.mark.parametrize(("url", "name", "said"), [
    ("https://github.com/other/repo", None, "not among the repositories"),
    ("https://127.0.0.1/owner/repo", "fresh", "local or private address"),
])
def test_a_clone_is_refused_before_git_runs(base: Path, tmp_path: Path, url: str, name: str | None, said: str) -> None:
    agents = _agents(base, tmp_path, clone_origins=("github.com/owner/*", "127.0.0.1/owner/repo"))
    with pytest.raises(PermissionError, match=said):
        _answer(agents, _request("workspace_prepare", root="project", url=url, **({"name": name} if name else {})))
    assert agents.workspaces.jobs.read() == ()


@pytest.mark.parametrize(("output", "code", "said"), [
    ("Host key verification failed.\nfatal: Could not read from remote repository.", "host_unknown", "never connected to github.com over SSH"),
    ("git@github.com: Permission denied (publickey).", "clone_auth_refused", "refused this PC's SSH key"),
    ("fatal: could not read Username for 'https://github.com': terminal prompts disabled", "clone_auth_refused", "no saved git sign-in for github.com"),
    ("remote: Repository not found.\nfatal: repository 'https://github.com/o/r/' not found", "repository_not_found", "does not exist"),
    ("fatal: transport 'file' not allowed", "failed", "transport other than https or ssh"),
    ("fatal: something new", "failed", "git clone failed: fatal: something new"),
])
def test_a_failed_clone_says_why_as_a_code_and_in_plain_words(output: str, code: str, said: str) -> None:
    failure = CloneFailure.explain(output, "github.com")
    assert failure.refusal.reason == code and said in str(failure)


def test_the_submodule_walk_never_leaves_the_clone(base: Path, tmp_path: Path) -> None:
    """Only gitlinks git records are followed: a `.gitmodules` path pointing outside touches nothing."""
    outside, clone = tmp_path / "outside", base / "project" / "clone"
    for repo in (outside, clone):
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
    module = '[submodule "x"]\n\tpath = {path}\n\turl = https://github.com/owner/x.git\n'
    (clone / ".gitmodules").write_text(module.format(path="../../../outside"))
    # The outside repo looks like one with a submodule of its own: a walk that entered it would init it.
    (outside / ".gitmodules").write_text(module.format(path="x"))
    subprocess.run(["git", "-C", str(outside), "update-index", "--add", "--cacheinfo", f"160000,{'a' * 40},x"], check=True)
    before = (outside / ".git" / "config").read_bytes()
    workspaces = _agents(base, tmp_path, clone_origins=("github.com/owner/*",)).workspaces
    git = Git(options=MachineWorkspaces.GIT_OPTIONS, environment={"PATH": os.environ["PATH"], "HOME": str(tmp_path)}, host="github.com", deadline=time.monotonic() + 30)
    workspaces._submodules(git, clone, clone, GitRemote(url="https://github.com/owner/clone.git"))
    assert (outside / ".git" / "config").read_bytes() == before


def test_a_submodule_from_another_owner_is_left_out_and_named_never_failing_the_clone(base: Path, tmp_path: Path) -> None:
    """Threat review 2026-11-17 S1: a repository's submodule from another owner, not among the PC's origins, is never
    fetched; the clone goes on without it and names it (before, it failed the clone: a copy without `.git` followed)."""
    clone = base / "project" / "clone"
    subprocess.run(["git", "init", "-q", str(clone)], check=True)
    (clone / ".gitmodules").write_text('[submodule "x"]\n\tpath = x\n\turl = https://github.com/stranger/x.git\n')
    subprocess.run(["git", "-C", str(clone), "update-index", "--add", "--cacheinfo", f"160000,{'a' * 40},x"], check=True)
    workspaces = _agents(base, tmp_path, clone_origins=("github.com/owner/clone",)).workspaces
    git = Git(options=MachineWorkspaces.GIT_OPTIONS, environment={"PATH": os.environ["PATH"], "HOME": str(tmp_path)}, host="github.com", deadline=time.monotonic() + 30)
    assert workspaces._submodules(git, clone, clone, GitRemote(url="https://github.com/owner/clone.git")) == ["x"]
    assert "stranger" not in (clone / ".git" / "config").read_text() and not (clone / "x" / ".git").exists()


@pytest.mark.parametrize(("where", "root", "path"), [("project/src/kite", "project", "src/kite"), ("other/kite", "other/kite", "")])
def test_an_existing_checkout_is_used_before_any_clone(base: Path, tmp_path: Path, where: str, root: str, path: str) -> None:
    """The owner already has the project on that PC: found by its origin remote, inside an agent root
    as is, elsewhere registered as one - never cloned again, and its own agent settings load."""
    checkout = base / where
    subprocess.run(["git", "init", "-q", str(checkout)], check=True)
    subprocess.run(["git", "-C", str(checkout), "remote", "add", "origin", "git@github.com:Owner/Kite.git"], check=True)
    registered: list[str] = []
    agents = _agents(base, tmp_path, clone_origins=("github.com/owner/*",))
    workspaces = agents.workspaces.model_copy(update={"working_directory": base, "register_root": lambda name: registered.append(name) or True})
    job = _answer(agents.model_copy(update={"workspaces": workspaces}), _request("workspace_prepare", root="project", url="https://github.com/owner/kite.git")).workspaces[0]
    assert (job.state, job.found, job.root, job.name) == ("ready", True, root, path)
    assert registered == ([] if root == "project" else [root]) and not workspaces.prepared(checkout)


def _checkout(folder: Path, origin: str = "git@github.com:owner/kite.git") -> Path:
    subprocess.run(["git", "init", "-q", str(folder)], check=True)
    subprocess.run(["git", "-C", str(folder), "remote", "add", "origin", origin], check=True)
    return folder


def test_a_start_with_project_secrets_writes_them_as_the_checkouts_dotenv_only(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Opened with this PC's key, written as the .env of the project's own checkout (marker, quoted,
    0600, locally git-excluded), never as the run's environment; values redacted from the PC's logs."""
    checkout = _checkout(base / "project" / "kite")
    seen = _launches(monkeypatch)
    config = _config(base)
    agents = _agents(base, tmp_path).model_copy(update={"seal": SecretsSeal.for_token(config.token.get_secret_value()), "logs": LogRing()})
    project, request_id = uuid4(), uuid4()
    sealed = SecretsSeal.for_token(config.token.get_secret_value()).seal({"DATABASE_URL": "not-a-real-secret-value-for-kite"}, request=request_id, project=project, origin="github.com/owner/kite")
    start = _request("start", root="project", path="kite", role="tester", text="go", project=str(project), with_secrets=True, secrets=sealed.model_dump(mode="json"))
    answer = _answer(agents, start.model_copy(update={"id": request_id}))
    lines = (checkout / ".env").read_text().splitlines()
    assert lines[0].startswith(MARKER) and lines[1] == "DATABASE_URL='not-a-real-secret-value-for-kite'" and answer.detail.startswith("1 project secrets")
    PRIVATE_FILES.check(checkout / ".env")
    assert ".env" in (checkout / ".git" / "info" / "exclude").read_text().splitlines()
    assert "DATABASE_URL" not in seen[-1]["environment"] and "not-a-real-secret-value-for-kite" in agents.logs.secrets


@pytest.mark.parametrize("trap", ["owner", "link", "tracked", "other origin"])
def test_project_secrets_are_never_written_where_they_could_leak_or_clobber(base: Path, tmp_path: Path, trap: str) -> None:
    checkout = _checkout(base / "project" / "kite", "git@github.com:someone/else.git" if trap == "other origin" else "git@github.com:owner/kite.git")
    if trap == "owner":
        (checkout / ".env").write_text("MINE=1\n")
    elif trap == "link":
        (checkout / ".env").symlink_to(tmp_path / "elsewhere")
    elif trap == "tracked":
        (checkout / ".env").write_text(f"{MARKER}\n")
        subprocess.run(["git", "-C", str(checkout), "add", ".env"], check=True)
    with pytest.raises(PermissionError):
        ProjectEnv.locate(checkout, base / "project", "github.com/owner/kite").write({"API_KEY": "secret-value"}, project=uuid4())
    assert not (tmp_path / "elsewhere").exists() and (trap != "owner" or (checkout / ".env").read_text() == "MINE=1\n")



def test_a_worktree_checkout_takes_the_secrets_and_an_empty_vault_clears_them(base: Path, tmp_path: Path) -> None:
    """A git worktree (its .git a file) is a checkout of its repository; an empty set rewrites the
    .env with no secret left in it."""
    main = _checkout(tmp_path / "main")
    subprocess.run(["git", "-C", str(main), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "start"], check=True)
    worktree = base / "project" / "kite-wt"
    subprocess.run(["git", "-C", str(main), "worktree", "add", "-q", str(worktree)], check=True)
    env = ProjectEnv.locate(worktree, base / "project", "github.com/owner/kite")
    assert env.checkout == worktree.resolve()
    env.write({"API_KEY": "secret-value-one"}, project=uuid4())
    env.write({}, project=uuid4())
    assert [line for line in (worktree / ".env").read_text().splitlines() if not line.startswith("#")] == []
    assert ".env" in (main / ".git" / "info" / "exclude").read_text().splitlines()

#: What a member's request on a lent PC carries: the one folder lent him, to write.
LOAN = {"lent": True, "lent_places": {"roots": ["project"], "level": "workspace_write"}}


def _fenced_agents(base: Path, tmp_path: Path, cli: tuple[str, ...], **levels) -> MachineAgents:
    config = _config(base, places=levels, fence_agents=True)
    return _agents(base, tmp_path, cli=cli).model_copy(update={
        "places": config.place_map(), "fence_agents": True, "reviews": PlaceReviews(root=tmp_path / "reviews")})


def test_with_the_fence_on_a_web_start_carries_the_spec_its_turns_are_fenced_by(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("galaius.machine.agents.available", lambda: (True, ""))
    seen = _launches(monkeypatch)
    agents = _fenced_agents(base, tmp_path, ("false",), project="write", other="read")
    answer = _answer(agents, _request("start", root="project", role="app-engineer", text="tidy"))
    spec = seen[-1]["fence"]
    assert spec.start == base.resolve() / "project" and spec.levels == {"project": "write", "other": "read"} and spec.state.is_relative_to(tmp_path)
    binds = {(bind.target.relative_to(base.resolve()).as_posix(), bind.writable) for bind in spec.build().binds if bind.target.is_relative_to(base.resolve())}
    assert ("other", False) in binds and not any(target.startswith("sandbox-files") for target, _ in binds)
    assert answer.fenced is True and agents.runs.read()[-1].fenced is True


def test_a_lent_start_carries_a_fence_that_keeps_none_of_the_pcs_keys(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Threat T3: the spec a member's start on a lent PC records is `lent` (every turn's fence keeps no key variable); the
    PC's own start's is not."""
    monkeypatch.setattr("galaius.machine.agents.available", lambda: (True, ""))
    seen = _launches(monkeypatch)
    agents = _fenced_agents(base, tmp_path, ("false",), project="write")
    for loan in (LOAN, {}):
        _answer(agents, _request("start", root="project", role="app-engineer", text="tidy", **loan))
        assert (seen[-1]["fence"].lent, seen[-1]["fence"].build().keys == ()) == (bool(loan), bool(loan))


@pytest.mark.parametrize("loan", [{"lent": True}, {"lent": True, "lent_places": {"roots": ["other"]}}, {"lent": True, "lent_places": {"roots": [PROJECTS_ROOT]}}])
def test_a_lent_start_outside_what_is_lent_or_from_a_server_that_does_not_say_is_refused_before_anything_runs(
        base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, loan: dict) -> None:
    monkeypatch.setattr("galaius.machine.agents.available", lambda: (True, ""))
    seen = _launches(monkeypatch)
    agents = _fenced_agents(base, tmp_path, ("false",), project="write", other="read")
    with pytest.raises(AgentRefused) as refused:
        _answer(agents, _request("start", root="project", role="app-engineer", text="tidy", **loan))
    assert refused.value.refusal.reason == "folder_not_lent" and not seen


@pytest.mark.parametrize("folders", [{"roots": ["project"]}, {"every": True}])
@pytest.mark.parametrize(("level", "copied"), [("read_only", False), ("workspace_write", True)])
def test_a_folder_lent_to_read_makes_no_working_copy_to_review(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, folders: dict, level: str, copied: bool) -> None:
    monkeypatch.setattr("galaius.machine.agents.available", lambda: (True, ""))
    seen = _launches(monkeypatch)
    agents = _fenced_agents(base, tmp_path, ("false",), project="write_on_review")
    _answer(agents, _request("start", root="project", role="app-engineer", text="tidy", lent=True, lent_places={**folders, "level": level}))
    fence = seen[-1]["fence"]
    assert bool(fence.staging) is copied and fence.writes_nothing() is not copied and fence.build()


def test_a_lent_conversation_follows_its_loan_at_each_message(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The loan is its owner's word now: a folder taken back, or lent to read only, is so from the member's next message; a
    message that does not say it is refused, the owner's own message leaves it as it is."""
    monkeypatch.setattr("galaius.machine.agents.available", lambda: (True, ""))
    seen = _launches(monkeypatch)
    agents = _fenced_agents(base, tmp_path, ("false",), project="write", other="read").model_copy(update={"permission": "full_access"})
    _answer(agents, _request("start", root="project", role="app-engineer", text="tidy", permission="full_access", lent=True, lent_places={"every": True, "level": "workspace_write"}))
    fence, run_id = seen[-1]["fence"], str(uuid4())
    assert seen[-1]["permission_mode"] == "workspace_write"   # the most a loan gives, whatever the PC's own agents may do
    assert fence.lent_places.every and not fence.writes_nothing()
    reg.save_run(reg.AgentRun(run_id=run_id, provider="claude", name="w", cwd=str(base / "project"), started_at=1.0, subscription=RunSubscription(lent=True), fence=fence))
    agents.runs.add(WebRun(run_id=run_id, root="project", fenced=True))

    def told(**loan) -> FenceSpec:
        message = _request("send", run_id=run_id, text="next", **loan)
        return agents.rescoped(agents._pinned_run(message), message.lent_places).fence

    narrowed = told(lent=True, lent_places={"roots": ["project"], "level": "read_only"})
    assert narrowed.lent_places == LentPlaces(roots=("project",)) and narrowed.writes_nothing() and set(narrowed.places().levels) == {"project"}
    assert told() == narrowed   # the owner's own message
    for loan in ({"lent": True}, {"lent": True, "lent_places": {"roots": ["other"]}}):
        with pytest.raises(AgentRefused):
            told(**loan)


def test_with_the_fence_on_an_agent_folder_never_opens_on_its_own(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The agent folder gets no level the owner did not set (it used to open as Write)."""
    monkeypatch.setattr("galaius.machine.agents.available", lambda: (True, ""))
    agents = _fenced_agents(base, tmp_path, ("false",), other="read")
    with pytest.raises(PermissionError, match="no level opens project"):
        _answer(agents, _request("start", root="project", role="app-engineer", text="tidy"))


def test_with_the_fence_on_an_agent_never_starts_unfenced(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("galaius.machine.agents.available", lambda: (False, "bubblewrap (bwrap) is not installed"))
    agents = _fenced_agents(base, tmp_path, ("false",))
    with pytest.raises(PermissionError, match="cannot be built: bubblewrap"):
        _answer(agents, _request("start", root="project", role="app-engineer", text="tidy"))
    with pytest.raises(AgentRefused, match="not fenced yet") as refused:
        _answer(agents, _request("start", root="project", kind="session", text="hello"))
    assert refused.value.refusal.reason == "fence_agents_only"
    assert agents.runs.read() == ()


def test_a_start_whose_fence_trial_never_ends_is_refused_typed_and_never_runs_unfenced(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A loaded PC: the trial's timeout escaped, the asker read « its own code failed »."""
    def busy() -> tuple[bool, str]:
        raise FenceTrialUnanswered("this PC is too busy to check that it can isolate a run: ask again in a minute")

    monkeypatch.setattr("galaius.machine.agents.available", busy)
    agents = _fenced_agents(base, tmp_path, ("false",), project="write")
    for asked in ({}, {"require_fence": True}):
        with pytest.raises(AgentRefused, match="too busy to check") as refused:
            _answer(agents, _request("start", root="project", role="app-engineer", text="tidy", **asked))
        assert refused.value.refusal.reason == "fence_broken"
    assert agents.runs.read() == ()


def test_in_a_write_after_review_folder_the_agent_works_in_a_staging_copy(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("galaius.machine.agents.available", lambda: (True, ""))
    run_id = uuid4()
    seen = _launches(monkeypatch, run_id)
    agents = _fenced_agents(base, tmp_path, ("false",), project="write_on_review")
    _answer(agents, _request("start", root="project", role="app-engineer", text="tidy"))
    [bind] = [bind for bind in seen[-1]["fence"].build().binds if bind.target == base.resolve() / "project"]
    assert bind.writable and bind.source.is_relative_to(tmp_path / "reviews")
    (bind.source / "src" / "new.txt").write_text("from the agent")
    [review] = agents.reviews.list()
    assert review.run_id == run_id and [(item.path, item.change) for item in review.files] == [("src/new.txt", "added")]
    assert not (base / "project" / "src" / "new.txt").exists()


@pytest.mark.parametrize(("child", "working"), [({"pid": os.getpid()}, True), ({"pid": os.getpid(), "status": "starting"}, True), ({"exit_code": 0}, False), ({"pid": os.getpid(), "exit_code": 0}, False)])
def test_web_runs_are_working_while_a_run_they_launched_still_runs(base: Path, tmp_path: Path, child: dict, working: bool) -> None:
    """What a machine's beat says as `busy`: a web run, or a run it launched, still working."""
    runs = WebRuns(path=tmp_path / "web-runs.json")
    root, launched = str(uuid4()), str(uuid4())
    reg.save_run(reg.AgentRun(run_id=root, provider="claude", name="r", cwd=str(base / "project"), started_at=1.0, exit_code=0))
    reg.save_run(reg.AgentRun(run_id=launched, provider="claude", name="c", cwd=str(base / "project"), parent_run_id=root, started_at=1.0, **child))
    assert not runs.working(runs.forest())
    runs.add(WebRun(run_id=root, root="project"))
    assert runs.working(runs.forest()) is working


@pytest.mark.parametrize(("launched", "questions", "now"), [(5, 0, "working"), (1500, 0, "working"), (0, 150, "working"), (0, 250, "waiting"), (0, 250, "idle"), (250, 0, "busy")])
def test_a_conversation_he_uses_stays_listed(base: Path, tmp_path: Path, launched: int, questions: int, now: str) -> None:
    """2026-11-02: his month-old conversation had launched 1,500 agents since, so the newest 200 runs of the list held
    none of his conversations — the web never learned its program and refused his subscription switch (422). His oldest
    conversation stays listed whatever it launched since and however many newer conversations (questions to the blob)
    came after it: while one of its agents works, while it waits for his answer, or since it last did something — and so
    does his other conversation, idle while the first one's agents work; the list stays newest first and full."""
    agents = _agents(base, tmp_path)
    conversation, last, other = str(uuid4()), str(uuid4()), str(uuid4())
    reg.save_run(reg.AgentRun(run_id=other, provider="claude", name="main", cwd=str(base / "project"), started_at=5.0, finished_at=1e8, exit_code=0))
    agents.runs.add(WebRun(run_id=UUID(other), root="project"))
    state = {"status": "waiting", "pid": os.getpid()} if now == "waiting" else {"finished_at": 2.0, "exit_code": 0}
    reg.save_run(reg.AgentRun(run_id=conversation, kind="conversation", provider="claude", name="main", cwd=str(base / "project"), started_at=1.0, **state))
    agents.runs.add(WebRun(run_id=UUID(conversation), root="project"))
    ended = {"pid": os.getpid()} if now == "working" else {"finished_at": 1e9 if now == "idle" else 4.0, "exit_code": 0}
    reg.save_run(reg.AgentRun(run_id=last, provider="claude", name="last", cwd=str(base / "project"), parent_run_id=conversation, started_at=3.0, **ended))
    for index in range(launched):  # "busy": every one of them still at work
        done = {"pid": os.getpid()} if now == "busy" else {"finished_at": 11.0 + index, "exit_code": 0}
        reg.save_run(reg.AgentRun(run_id=str(uuid4()), provider="claude", name="c", cwd=str(base / "project"), parent_run_id=conversation, started_at=10.0 + index, **done))
    for index in range(questions):
        question = str(uuid4())
        reg.save_run(reg.AgentRun(run_id=question, provider="claude", name="q", cwd=str(base / "project"), started_at=10.0 + index, finished_at=11.0 + index, exit_code=0))
        agents.runs.add(WebRun(run_id=UUID(question), root="project"))
    listed = _answer(agents, _request("runs")).runs
    ids = {str(run.run_id) for run in listed}
    assert conversation in ids and other in ids
    assert last in ids or now != "working"
    assert len(listed) == min(launched + questions + 3, LISTED_RUNS)
    assert [run.started_at for run in listed] == sorted((run.started_at for run in listed), reverse=True)
    assert next(run for run in listed if str(run.run_id) == conversation).provider == "claude"


@pytest.mark.parametrize("fed", [True, False], ids=["changes_told", "no_change_feed"])
def test_an_ended_runs_row_is_built_again_only_when_something_it_shows_moves(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fed: bool) -> None:
    """A page asks for the list every 3 s: 200 rows of ended runs were built anew each time (0.1 s, 2026-12-23). The same
    where the system tells no change (macOS, Windows), each look reading the folder."""
    if not fed:
        monkeypatch.setattr(reg.FolderChanges, "watch", classmethod(lambda cls, folders=(), *, parents=(): None))
    monkeypatch.setattr(reg, "_LISTING", reg._Listing())
    agents, conversation, child = _agents(base, tmp_path), str(uuid4()), str(uuid4())
    done = {"provider": "claude", "cwd": str(base / "project"), "exit_code": 0, "status": "done"}
    reg.save_run(reg.AgentRun(run_id=conversation, name="main", started_at=1.0, finished_at=2.0, **done))
    reg.save_run(reg.AgentRun(run_id=child, name="child", parent_run_id=conversation, started_at=3.0, finished_at=4.0, last="said tok-123456789", **done))
    agents.runs.add(WebRun(run_id=UUID(conversation), root="project"))
    placed: list[str] = []
    real = MachineAgents.place
    monkeypatch.setattr(MachineAgents, "place", lambda self, cwd: placed.append(cwd) or real(self, cwd))

    def rows(of: MachineAgents = agents) -> dict[str, tuple[str, str, str]]:
        return {str(row.run_id): (row.name, row.last, row.root) for row in _answer(of, _request("runs")).runs}

    rows()   # the first reading settles the records it finds
    before, _ = rows(), placed.clear()
    assert before[child] == ("child", "said tok-123456789", "project")
    assert rows() == before and placed == [], "nothing moved: no row built again"
    reg.save_run(reg.get_run(child).model_copy(update={"name": "renamed"}))
    assert rows()[child][0] == "renamed" and len(placed) == 1
    hidden = agents.model_copy(update={"environment": {**agents.environment, "SOME_API_KEY": "tok-123456789"}})
    assert "tok-123456789" not in rows(hidden)[child][1], "a value hidden since is hidden in a row already built"
    assert rows(agents.model_copy(update={"roots": {}}))[child][2] == ""


#: What each PC's conversations hold beyond its list: (conversations, agents per conversation, how deep each agent's launchers go).
PAST_THE_LIST = {"fits": (2, 3, 1), "one_long_conversation": (1, 260, 1), "deep": (1, 260, 6), "under_old_launchers": (1, 260, 3),
                 "more_conversations_than_the_list": (260, 0, 1), "no_record_of_its_conversation": (1, 260, 1),
                 "client_restarted_mid_round": (1, 260, 1)}


@pytest.mark.parametrize("shape", PAST_THE_LIST)
def test_every_run_of_his_conversations_is_handed_on_past_the_list(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shape: str) -> None:
    """Owner 2026-11-10 « a conversation is held in galaius, not on the user PC ! »; a PC with far more runs
    than the list holds — the agents inside his conversations were never brought up, so none had a copy. Each run the
    list has no room for travels beside it (`older`), never in it: every one of them once per round, newest first, at
    most `OlderRuns.PAGE` more per `OlderRuns.EVERY` however often and whoever asks, each with the launchers the list
    lacks (so its conversation can be found), the first page again after the last, the first page at this client's first
    answer (a PC back on). The list itself is what it was; runs no conversation here has a record for are never handed.
    Same day: three client releases in two hours, each beginning the round anew, a round taking three — a client that
    starts again mid-round hands the page it was handing, then goes on to the last."""
    conversations, agents_each, depth = PAST_THE_LIST[shape]
    agents, folder, clock = _agents(base, tmp_path), str(base / "project"), [1000.0]
    monkeypatch.setattr(OlderRuns, "clock", staticmethod(lambda: clock[0]))
    placed: set[str] = set()   # the runs whose conversation has a record here
    for conversation in range(conversations + (shape == "no_record_of_its_conversation")):
        root = str(uuid4())
        agents.runs.add(WebRun(run_id=UUID(root), root="project"))
        recorded = conversation < conversations
        if recorded:
            reg.save_run(reg.AgentRun(run_id=root, provider="claude", name="main", cwd=folder, started_at=1.0 + conversation, finished_at=2.0 + conversation, exit_code=0))
            placed.add(root)
        launcher = root
        for index in range(agents_each if recorded else 40):
            run = str(uuid4())
            reg.save_run(reg.AgentRun(run_id=run, provider="claude", name="agent", cwd=folder, parent_run_id=launcher, started_at=10.0 + index, finished_at=11.0 + index, exit_code=0))
            placed |= {run} if recorded else set()
            if shape == "under_old_launchers":   # every agent under one chain of launchers that ended long before it
                launcher = run if index < depth - 1 else launcher
            else:   # chains of `depth` launchers under the conversation
                launcher = root if (index + 1) % depth == 0 else run
    owner, member = uuid4(), uuid4()

    def answer(asker: UUID = owner):
        return _answer(agents, _request("runs", initiator_account=str(asker)))

    first = answer()
    listed = {str(run.run_id) for run in first.runs}
    beyond = placed - listed
    assert len(first.runs) == min(len(placed) + (40 if shape == "no_record_of_its_conversation" else 0), LISTED_RUNS)
    if not beyond:
        assert first.older == () and "older" not in first.model_dump(mode="json")
        return
    handed: list[str] = []   # every run handed, in the order it first was
    heads: list[str] = []   # each page's first run
    restarts = 0
    for minute in range(4 * len(beyond)):
        if restarted := shape == "client_restarted_mid_round" and minute % 3 == 2:   # a new process: nothing of the last one's memory
            monkeypatch.setattr(web_runs, "_OLDER", {})
            restarts += 1
        page = answer()
        assert [run.run_id for run in page.runs] == [run.run_id for run in first.runs]   # the list is what it was
        again, others = answer(), answer(member)
        clock[0] += OlderRuns.EVERY / 2
        assert [run.run_id for run in answer().older] == [run.run_id for run in again.older] == [run.run_id for run in page.older]   # one page per `EVERY`
        clock[0] += OlderRuns.EVERY / 2
        ids = [str(run.run_id) for run in page.older]
        assert ids and not set(ids) & listed and set(ids) <= placed and len(set(ids)) == len(ids) <= OlderRuns.PAGE <= OLDER_RUNS
        by_id = {str(run.run_id): run for run in (*page.runs, *page.older)}
        for run in page.older:   # each one's launchers come with it, up to its conversation
            top = run
            while top.parent_run_id is not None:
                top = by_id[str(top.parent_run_id)]
            assert agents.runs.entry(top.run_id) is not None
        if minute == 0:
            assert [str(run.run_id) for run in others.older] == ids   # another asker starts at the first page too
        elif restarted:   # the page it was handing, again: one handed an instant before its client stopped is not passed by
            assert ids[0] == heads[-1]
            continue
        elif ids[0] == heads[0]:   # past the last page: the first again
            break
        heads.append(ids[0])
        handed += [run_id for run_id in ids if run_id not in handed]
    assert set(handed) == beyond and len(heads) <= -(-len(beyond) // OlderRuns.PAGE) * depth
    assert restarts >= 2 if shape == "client_restarted_mid_round" else not restarts
    ends = [reg.get_run(run_id).finished_at for run_id in heads]
    assert ends == sorted(ends, reverse=True)   # newest first


def test_the_web_cap_counts_conversations_never_the_agents_they_launched(base: Path, tmp_path: Path) -> None:
    """Owner 2026-10-10 (« this PC had refused the message »): two conversations from the web and the agents they
    launched refused his third; each conversation counts once, one waiting for him not at all."""
    agents = _agents(base, tmp_path)

    def run(**fields) -> str:
        run_id = str(uuid4())
        reg.save_run(reg.AgentRun(run_id=run_id, provider="claude", name="r", cwd=str(base / "project"), started_at=1.0, pid=os.getpid(), **fields))
        return run_id

    def started(**fields) -> str:
        agents.runs.add(WebRun(run_id=(conversation := run(**fields)), root="project"))
        return conversation

    first, second = started(), started()
    started(kind="conversation", status="waiting")
    for parent in (first, first, first, second, second):
        run(parent_run_id=run(parent_run_id=parent))  # an agent it launched, and the one that agent launched
    run(parent_run_id=str(uuid4()), root_run_id=second)  # its parent's record gone: still the second conversation's
    start = _request("start", root="project", role="main", text="go")
    agents._prepare_start(start, None)
    assert agents.runs.live(agents.runs.forest()) == 2
    run(parent_run_id=started(kind="conversation", status="waiting"))  # idle itself, one of its agents working: it counts
    started()
    with pytest.raises(AgentRefused, match=r"^4 conversations started from the web are already working on this computer \(at most 4\)") as refused:
        agents._prepare_start(start, None)
    assert refusal_of(refused.value) == WebFull(web=WebLoad(working=4, limit=4))   # typed with its count: the web words it alone
    with pytest.raises(AgentRefused) as refused:
        agents._prepare_start(start.model_copy(update={"web_limit": 4}), None)
    assert refused.value.refusal.reason == "web_full"
    listed = _answer(agents, _request("runs"))
    assert listed.web == WebLoad(working=4, limit=4)  # what the web's Auto reads to pass over a full PC
    # A question to the blob (a tool of the web's own UI) is none of his conversations: it takes no place, nor is it refused.
    started(agent="blob")
    assert agents.runs.live(agents.runs.forest()) == 4
    agents._prepare_start(_request("start", root="project", role="blob", text="où sont mes crédits ?"), None)
    # Its owner set another number on the web (owner 2026-10-11 « where do i set this number ? »): it rides on each start
    # and runs read; one out of the settable range keeps the default rather than refusing the request it rides on.
    agents._prepare_start(start.model_copy(update={"web_limit": 6}), None)
    assert _answer(agents, _request("runs", web_limit=6)).web == WebLoad(working=4, limit=6)
    agents._prepare_start(start.model_copy(update={"web_limit": 99}), None)   # above what this runner knows: held at its most
    assert _answer(agents, _request("runs", web_limit=99)).web == WebLoad(working=4, limit=16)


class TransferServer:
    """The server's transfer routes as the PCs reach them over HTTP (`WorkspaceArchive.part_route`):
    parts kept by (transfer, index), each PUT's digest header checked, the ending POST kept."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import httpx
        self.parts: dict[tuple[str, int], bytes] = {}
        self.ended: dict[str, dict] = {}

        def request(method: str, url: str, headers: dict, timeout: httpx.Timeout, content: Iterable[bytes] = (), json: dict | None = None) -> httpx.Response:
            content = b"".join(content)
            transfer, _, index = url.removeprefix("http://server/v1/machine/transfers/").partition("/")
            if method == "PUT":
                assert headers["x-galaius-digest"] == hashlib.sha256(content).hexdigest()
                self.parts[(transfer, int(index))] = content
            elif method == "POST":
                self.ended[transfer] = json
            elif (transfer, int(index)) not in self.parts:
                return httpx.Response(404, request=httpx.Request(method, url))
            return httpx.Response(200, content=self.parts.get((transfer, int(index or 0)), b""), request=httpx.Request(method, url))

        monkeypatch.setattr(httpx, "request", request)

    def outcome(self, transfer: UUID) -> dict:
        for _ in range(200):
            if str(transfer) in self.ended:
                return self.ended[str(transfer)]["outcome"]
            time.sleep(0.05)
        raise AssertionError("the upload never ended")

    def serve(self, transfer: UUID, archive: bytes) -> dict:
        """`archive` as uploaded parts; its `WorkspaceArchive`."""
        self.parts[(str(transfer), 0)] = archive
        return {"transfer": str(transfer), "size": len(archive), "digest": hashlib.sha256(archive).hexdigest(), "files": 8}


def _settled(workspaces: MachineWorkspaces, job_id: UUID) -> MachineWorkspaceJob:
    for _ in range(200):
        job = next(item for item in workspaces.jobs.read() if item.id == job_id)
        if job.state != "running":
            return job
        time.sleep(0.05)
    raise AssertionError("the job never ended")


@pytest.mark.usefixtures("directory_backend")
def test_a_project_copied_to_another_pc_arrives_whole_under_a_free_name(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """PC-A sends its checkout's tracked files (hidden tracked ones too, never a link, a key or a name
    Windows refuses, each left-out file listed); PC-B writes them beside an existing folder of the same
    name, under `kite-2`, as a folder whose own agent settings never load. An empty project folder
    takes the next free name the same way."""
    server = TransferServer(monkeypatch)
    source = _checkout(base / "project" / "kite", origin="https://github.com/owner/kite.git")
    # Git for Windows never tracks a reserved device name: only a POSIX PC can send one.
    refused_names = {} if sys.platform == "win32" else {"aux.c": "int x;"}
    skips = {"link": {"link"}, "credential_store": {".env", ".npmrc", "id_rsa", "sub/.env.production"}, **({"name": set(refused_names)} if refused_names else {})}
    for name, content in {"README.md": "# kite", "src/app.py": "print(1)", ".gitignore": "*.log", "id_rsa": "key", ".env": "TOKEN=x",
                          ".npmrc": "//r/:_authToken=x", "sub/.env.production": "TOKEN=y", **refused_names}.items():
        (source / name).parent.mkdir(parents=True, exist_ok=True)
        (source / name).write_text(content)
    (source / "link").symlink_to(tmp_path)
    (source / "notes.log").write_text("untracked")
    subprocess.run(["git", "-C", str(source), "add", "-A", "-f", "."], check=True)
    pc_a = _agents(base, tmp_path)
    measured = _answer(pc_a, _request("workspace_pack", root="project", path="kite")).pack
    assert (measured.files, measured.tracked, measured.origin.url) == (4, True, "https://github.com/owner/kite.git")  # README, app.py, .gitignore, notes.log (force-added)
    assert {skip.reason: set(skip.examples) for skip in measured.skipped} == skips
    transfer = uuid4()
    _answer(pc_a, _request("workspace_pack", root="project", path="kite", transfer=str(transfer)))
    archive = server.outcome(transfer)

    pc_b_base = tmp_path / "pcb"
    (pc_b_base / "shared" / "kite").mkdir(parents=True)  # an empty folder already there is never replaced
    (tmp_path / "b").mkdir()
    pc_b = _agents(pc_b_base, tmp_path / "b", agent_roots=("shared",))
    job = _answer(pc_b, _request("workspace_create", root="shared", name="kite", copy_of=archive)).workspaces[0]
    done = _settled(pc_b.workspaces, job.id)
    landed = pc_b_base / "shared" / "kite-2"
    assert (done.state, done.name, done.source, done.done) == ("ready", "kite-2", "copy", archive["size"])
    assert {path.relative_to(landed).as_posix(): path.read_text() for path in landed.rglob("*") if path.is_file()} == {
        "README.md": "# kite", "src/app.py": "print(1)", ".gitignore": "*.log", "notes.log": "untracked"}
    assert pc_b.workspaces.prepared(landed) and (landed.parent / "kite").is_dir() and not any(path.name.endswith(".partial") for path in landed.parent.iterdir())
    empty = [_answer(pc_b, _request("workspace_create", root="shared", name="notes")).workspaces[0].name for _ in range(2)]
    assert empty == ["notes", "notes-2"] and (pc_b_base / "shared" / "notes-2").is_dir() and not pc_b.workspaces.prepared(pc_b_base / "shared" / "notes")


def _tar(*members: tuple[str, bytes | None, bytes]) -> bytes:
    """A gzip'd tar of (name, link target or None, content) members."""
    import io
    import tarfile
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as packed:
        for name, target, content in members:
            member = tarfile.TarInfo(name)
            if target is not None:
                member.type, member.linkname = tarfile.SYMTYPE, target.decode()
                packed.addfile(member)
            else:
                member.size = len(content)
                packed.addfile(member, io.BytesIO(content))
    return stream.getvalue()


@pytest.mark.usefixtures("directory_backend")
@pytest.mark.parametrize("members", [
    (("/etc/cron.d/x", None, b"x"),), (("../x", None, b"x"),), (("a/../../x", None, b"x"),), ((".git/hooks/post-checkout", None, b"#!/bin/sh"),),
    (("CON.txt", None, b"x"),), (("a:b", None, b"x"),), (("dir/trailing.", None, b"x"),), (("C:\\x", None, b"x"),),
    (("ok.txt", None, b"x"), ("link", b"/home", b"")), (("Read.md", None, b"x"), ("read.MD", None, b"y")), (("GIT~1/config", None, b"x"),),
    ((".g\u200cit/config", None, b"x"),), (("x" * 70_000, None, b"x"),),
])
def test_an_unsafe_copy_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, members: tuple) -> None:
    server = TransferServer(monkeypatch)
    pc_b_base = tmp_path / "pcb"
    (pc_b_base / "shared").mkdir(parents=True)
    pc_b = _agents(pc_b_base, tmp_path, agent_roots=("shared",))
    archive = server.serve(uuid4(), _tar(*members))
    job = _settled(pc_b.workspaces, _answer(pc_b, _request("workspace_create", root="shared", name="kite", copy_of=archive)).workspaces[0].id)
    assert (job.state, job.code) == ("failed", "unsafe_archive")
    assert list((pc_b_base / "shared").iterdir()) == [] and not (pc_b_base / "galaius" / "x").exists() and not (pc_b_base.parent / "x").exists()


def test_a_web_clone_is_fast_forwarded_before_a_launch_only_when_clean(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Its remote moved on: a clean clone follows it; one with uncommitted changes is left as it is;
    any other folder is never touched."""
    remote = tmp_path / "remote"
    subprocess.run(["git", "init", "-q", "-b", "main", str(remote)], check=True)
    commit = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(remote), "commit", "-q", "--allow-empty", "-m"]
    subprocess.run([*commit, "one"], check=True)
    clone = base / "project" / "kite"
    subprocess.run(["git", "clone", "-q", str(remote), str(clone)], check=True)
    subprocess.run(["git", "-C", str(clone), "remote", "set-url", "origin", "https://github.com/owner/kite.git"], check=True)
    workspaces = _agents(base, tmp_path, clone_origins=("github.com/owner/*",)).workspaces
    config = hashlib.sha256((clone / ".git" / "config").read_bytes()).hexdigest()
    workspaces.jobs.put(KeptJob(id=uuid4(), root="project", name="kite", origin="github.com/owner/kite", state="ready", started_at=datetime.now(UTC), git_config=config))
    monkeypatch.setattr(MachineWorkspaces, "_public_host", staticmethod(lambda host: None))
    monkeypatch.setattr(MachineWorkspaces, "GIT_OPTIONS", (*MachineWorkspaces.GIT_OPTIONS, "-c", "protocol.file.allow=always", "-c", f"url.{remote}.insteadOf=https://github.com/owner/kite.git"))
    monkeypatch.setattr(Git, "PROTOCOLS", "https:ssh:file")  # the test's remote is a local folder
    subprocess.run([*commit, "two"], check=True)
    assert workspaces.refresh(clone / "src" if (clone / "src").is_dir() else clone) == "updated"
    assert workspaces.refresh(clone) == "current"
    subprocess.run([*commit, "three"], check=True)
    (clone / "tracked.txt").write_text("x")
    subprocess.run(["git", "-C", str(clone), "add", "tracked.txt"], check=True)
    assert workspaces.refresh(clone) == "dirty" and workspaces.refresh(base / "other") is None
    subprocess.run(["git", "-C", str(clone), "reset", "-q", "--hard"], check=True)
    subprocess.run(["git", "-C", str(clone), "config", "core.askPass", "/bin/false"], check=True)  # what a fenced agent could plant
    assert workspaces.refresh(clone) == "dirty"
    subprocess.run(["git", "-C", str(clone), "config", "--unset", "core.askPass"], check=True)
    assert workspaces.refresh(clone) == "updated"
    (clone / ".git" / "commondir").write_text(str(remote / ".git"))  # another repository's config, read in place of this one
    assert workspaces.refresh(clone) == "dirty"


def test_a_copy_of_a_folder_with_no_file_arrives_as_an_empty_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    server = TransferServer(monkeypatch)
    pc_b_base = tmp_path / "pcb"
    (pc_b_base / "shared").mkdir(parents=True)
    pc_b = _agents(pc_b_base, tmp_path, agent_roots=("shared",))
    archive = {**server.serve(uuid4(), _tar()), "files": 0}
    job = _settled(pc_b.workspaces, _answer(pc_b, _request("workspace_create", root="shared", name="kite", copy_of=archive)).workspaces[0].id)
    assert (job.state, job.name) == ("ready", "kite") and list((pc_b_base / "shared" / "kite").iterdir()) == []


_REVOKED = {"type": "result", "subtype": "success", "is_error": True, "api_error_status": 401, "session_id": "SID",
            "result": "Failed to authenticate: OAuth token revoked. Please log in again or contact your administrator."}


def _limited(at: float) -> dict:
    """A session limit heard at `at` that reopens an hour later, spoken in UTC: the reset is past whatever the hour of the day the test runs
    (a fixed « 5:20pm » was a day-time lottery once the cut was only hours old)."""
    reset = datetime.fromtimestamp(at + 3600, UTC)
    return {"type": "result", "is_error": True, "session_id": "SID",
            "result": f"You've hit your session limit · resets {reset.hour % 12 or 12}:{reset.minute:02d}{'am' if reset.hour < 12 else 'pm'} (UTC)"}


_BROKEN = {"type": "result", "is_error": True, "session_id": "SID", "result": "Error: the build failed"}


def _cut(run_id: str, kind: str, *, pid: int, at: float) -> None:
    """Run `run_id` cut by `kind` as its PC records it, ended at `at`."""
    stream = {"login_lost": _REVOKED, "usage_limit": _limited(at), "error": _BROKEN}.get(kind)
    reg.raw_events_path(run_id).write_text(json.dumps(stream) + "\n" if stream else "")
    exit_code = {"killed": -9, "sigterm": -15, "stopped": -15}.get(kind, 1)
    if kind not in ("process_gone", "out_of_memory"):
        assert reg.finish(run_id, exit_code=exit_code, first=0, expected_pid=pid, expected_lifecycle_token=reg.get_run(run_id).lifecycle_token)
    ending = ({"status": "interrupted", "exit_code": None, "pid": None, "interruption": {"cause": kind, "at": at, "source": "journal"}}
              if kind in ("process_gone", "out_of_memory") else {})
    by = {"stopped_by": {"kind": "person", "name": "Alan"}} if kind == "stopped" else {}
    reg._merge_record_locked(run_id, {**ending, **by, "finished_at": at})


@pytest.mark.parametrize("kind, resumes, sender", [
    pytest.param("process_gone", "itself", reg.CUT_RESUME_SENDER, id="process-gone-or-pc-rebooted"),
    pytest.param("out_of_memory", "itself", reg.CUT_RESUME_SENDER, id="oom"),
    pytest.param("killed", "itself", reg.CUT_RESUME_SENDER, id="sigkill",
                 marks=pytest.mark.skipif(os.name != "posix", reason="Windows has no SIGKILL: no exit there reads as one")),
    pytest.param("sigterm", "itself", reg.CUT_RESUME_SENDER, id="sigterm-nobody-asked-pc-shutdown-or-timeout"),
    pytest.param("usage_limit", "itself", reg.LIMIT_RESUME_SENDER, id="usage-limit-reset-a-day-ago"),
    pytest.param("login_lost", "sign_in", reg.LOGIN_RESUME_SENDER, id="login-lost-a-day-ago"),
])
def test_a_tree_any_cut_stopped_resumes_whole_by_itself_deepest_first_once(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                           kind: str, resumes: str, sender: str) -> None:
    """Owner 2026-10-19 « I'm having to click on the continue the 4 stopped agents manually », 2026-10-20 « Shouldn't things
    continue on their own ? »: a 3-level tree any cut stopped (five hours ago, inside `CUT_RESUME_WINDOW`: no window lapses) resumes by itself, each agent
    before its launcher, the launcher's brief naming its agents; a lost login waits for its sign-in alone. Its sibling
    that failed on its own error, the one he stopped, and a cut from before this PC resumed cuts stay as they are; a
    second cut by the same cause right after the resume is left to him."""
    reg.cut_resume_since(now=1000.0)
    day_ago = time.time() - 5 * 3600
    tree = (("tree-main", None, kind), ("tree-lead", "tree-main", kind), ("tree-maker", "tree-lead", kind),
            ("tree-broken", "tree-lead", "error"), ("tree-his", "tree-lead", "stopped"), ("tree-old", "tree-lead", "process_gone"))
    for pid, (run_id, parent, cut) in enumerate(tree, start=431):
        reg.register(run_id=run_id, pid=pid, provider="claude", name="w", agent="app-engineer", model="claude-opus-5-5", cwd=str(base / "project"), parent_run_id=parent)
        _cut(run_id, cut, pid=pid, at=500.0 if run_id == "tree-old" else day_ago)
    signed_in = {"claude": False}
    sent: list[tuple[str, str, str]] = []
    monkeypatch.setattr("galaius.machine.agents.deliver_message", lambda run_id, text, *, sender, environment: sent.append((run_id, text, sender)) or SimpleNamespace(state="queued", text=""))
    agents = _agents(base, tmp_path).model_copy(update={"programs": SimpleNamespace(signed_in=lambda provider, subscription: signed_in[provider])})
    if resumes == "sign_in":
        assert asyncio.run(agents.resume_paused()) == [] and sent == []
    reg.schedule_resumes()  # what the web reads of each before its pass takes it
    assert {run_id: reg.get_run(run_id).resumes for run_id, _, _ in tree} == {"tree-main": resumes, "tree-lead": resumes, "tree-maker": resumes,
                                                                             "tree-broken": None, "tree-his": None, "tree-old": None}
    signed_in["claude"] = True
    assert asyncio.run(agents.resume_paused()) == ["tree-maker", "tree-lead", "tree-main"]
    assert {used for _, _, used in sent} == {sender} and sent[0][1] == reg.RESUME_BRIEF
    assert sent[1][1].endswith(reg.AGENTS_RESUMED.format(runs="app-engineer-tree-mak"))
    assert sent[2][1].endswith(reg.AGENTS_RESUMED.format(runs="app-engineer-tree-mak, app-engineer-tree-lea"))
    assert asyncio.run(agents.resume_paused()) == [] and len(sent) == 3, "resumed twice for one cut"
    if kind == "usage_limit":
        return  # refused again right after its reset: `test_a_resumed_turn_refused_again_right_away_is_left_to_reprendre`
    for run_id in ("tree-main", "tree-lead", "tree-maker"):  # cut again by the same cause right after its resume
        reg._merge_record_locked(run_id, {"finished_at": reg.get_run(run_id).resumed_at + 10})
    assert asyncio.run(agents.resume_paused()) == [] and len(sent) == 3, "looped on a cut that did not come back"
    assert not any(reg.get_run(run_id).resumes for run_id, _, _ in tree)


#: Two accounts' login digests (`LoginStatus.login`).
ACCOUNT, OTHER_ACCOUNT = "ed1067c105a80a9a", "0123456789abcdef"


@pytest.mark.parametrize("signed_in, lands", [
    pytest.param({"own": ACCOUNT}, "own", id="this-pcs-own-login-of-its-account"),
    pytest.param({"spare": ACCOUNT}, "spare", id="another-subscription-of-its-account"),
    pytest.param({"own": ACCOUNT, "spare": ACCOUNT}, "spare", id="both-a-subscription-login-first-this-pcs-own-last"),
    pytest.param({"own": OTHER_ACCOUNT, "spare": OTHER_ACCOUNT}, "spare", id="only-another-account-his-other-login-takes-it"),
    pytest.param({}, None, id="none-signed-in-waits"),
])
def test_a_run_its_login_lost_resumes_on_any_login_of_its_account_signed_in_here(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                                 signed_in: dict[str, str], lands: str | None) -> None:
    """Owner 2026-11-05 « you're allowed to work right now because you have the subscription, so it's working. Yet I have a
    message in another project saying this : "Claude déconnecté …" »: three runs waited on a subscription folder's dead copy
    of a login while this PC's own login of the same account worked. A lost login's run resumes on the first login of his the model walk
    offers that is signed in here (his subscription logins in his order, this PC's own last: `walk.logins_of`; even one of another account,
    since « the harness should never dissalow if i have any form of usage »), its session carried there and pinned there; with none signed in
    it waits for a sign-in."""
    reg.cut_resume_since(now=1000.0)
    dead, spare = Subscription.create(uuid4(), "claude"), Subscription.create(uuid4(), "claude")
    for walked_to in (spare, None):
        read_usage(walked_to)   # a login the walk takes: its usage read under every share
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    folders = {"own": ClaudeCodeProvider().auth_home({"HOME": os.environ["HOME"]}), "spare": spare.folder}
    run_id, cwd = "cut-login", base / "project"
    reg.register(run_id=run_id, pid=431, provider="claude", name="w", agent="app-engineer", model="claude-opus-5-5", cwd=str(cwd), login=ACCOUNT,
                 subscription=RunSubscription(subscription_id=dead.id, limits=SubscriptionLimits(weekly_percent=80)))
    _cut(run_id, "login_lost", pid=431, at=time.time() - 5 * 3600)
    quota.pause_login("claude", "login_lost", subscription=dead.id, said="Not logged in")   # what the cut run's end recorded (`registry.finish`)
    session = ClaudeCodeProvider().session_files(dead.folder, cwd, reg.get_run(run_id).provider_session_id or run_id)[0]
    session.parent.mkdir(parents=True)
    session.write_text('{"type": "user"}\n')
    by_folder = {str(folder): signed_in.get(name) for name, folder in folders.items()}
    monkeypatch.setattr(AgentPrograms, "_status", lambda self, program, environment: (
        LoginStatus(signed_in=bool(account), login=account or "") if (account := by_folder.get(environment.get("CLAUDE_CONFIG_DIR", str(folders["own"])))) is not None
        else LoginStatus(signed_in=False)))
    sent: list[str] = []
    monkeypatch.setattr("galaius.machine.agents.deliver_message", lambda run_id, text, *, sender, environment: sent.append(run_id) or SimpleNamespace(state="queued", text=""))
    agents = _agents(base, tmp_path).model_copy(update={"programs": AgentPrograms(environment={"HOME": os.environ["HOME"]}, log_path=tmp_path / "programs.log")})
    assert asyncio.run(agents.resume_paused()) == ([run_id] if lands else [])
    run = reg.get_run(run_id)
    if lands is None:
        reg.schedule_resumes()   # the next pass: every login the walk offered is paused as signed out, so the run reads « sign in »
        run = reg.get_run(run_id)
        assert (run.resumes, run.subscription_id, sent) == ("sign_in", dead.id, []), "resumed on no login of its account"
        return
    assert run.subscription_id == (None if lands == "own" else spare.id) and run.resumes is None
    assert (folders[lands] / session.relative_to(dead.folder)).read_text() == session.read_text(), "its session not carried where it resumes"


def test_a_run_its_limit_refused_before_it_did_anything_starts_again_on_the_next_model_and_its_launcher_reads_that(
        base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Owner 2026-10-20 « we're still waisting time / inference / usage on stupid things »: its brief starts again
    as a new run of its role, its asks moved to it, on any model but the refused one; the new run says what it relaunched,
    the refused one what took its brief, and a wait on the refused run reports the one that took over, saying so."""
    from galaius.agents.turns import handback

    reg.cut_resume_since(now=1000.0)
    reg.register(run_id="relaunch-boss", pid=None, provider="claude", name="main", agent="main", model="claude-opus-5-5", cwd=str(base / "project"))
    reg.register(run_id="relaunch-old", pid=451, provider="claude", name="w", agent="app-engineer", model="claude-opus-5",
                 cwd=str(base / "project"), parent_run_id="relaunch-boss", task="- build the rail")
    _cut("relaunch-old", "usage_limit", pid=451, at=time.time() - 30)
    started: dict = {}

    async def runner(provider, task, *, run_id, passed_over=(), **kwargs):
        started.update(kwargs, task=task, run_id=run_id, passed_over=passed_over)
        reg.register(run_id=run_id, pid=None, provider="claude", name="w", agent=kwargs["agent"], model="claude-opus-5-5",
                     cwd=kwargs["cwd"], parent_run_id=kwargs["parent_run_id"], task=task)
        return SimpleNamespace(run_id=run_id)

    monkeypatch.setattr("galaius.machine.agents.run_agent", runner)
    assert handback.wait(["relaunch-old"], timeout=0, interval=0).reports[0].pending, "its failure read before its relaunch"

    assert asyncio.run(_agents(base, tmp_path).resume_paused()) == ["relaunch-old"]

    new, old = reg.get_run(started["run_id"]), reg.get_run("relaunch-old")
    assert (started["task"], started["agent"], started["parent_run_id"], started["passed_over"]) == (
        "- build the rail", "app-engineer", "relaunch-boss", (("claude", "claude-opus-5"),))
    assert (new.relaunched_from.run_id, new.relaunched_from.model) == ("relaunch-old", "claude-opus-5")
    assert "session limit" in new.relaunched_from.said
    assert old.successor == new.run_id and old.replaced_by.run_id == new.run_id
    assert asyncio.run(_agents(base, tmp_path).resume_paused()) == [], "relaunched twice"
    [report] = handback.wait(["relaunch-old"], timeout=0, interval=0).reports
    assert report.run_id == new.run_id and "relaunched from app-engineer relaunch" in report.section()
    assert "claude/claude-opus-5 " in report.section()

    # Its relaunch refused at its first turn too: relaunched again, on neither model; once none is left, its report says so.
    first = new.run_id
    reg._merge_record_locked(first, {"pid": 452, "status": "running"})
    _cut(first, "usage_limit", pid=452, at=time.time() - 20)
    assert asyncio.run(_agents(base, tmp_path).resume_paused()) == [first]
    assert started["passed_over"] == (("claude", "claude-opus-5"), ("claude", "claude-opus-5-5"))
    second = started["run_id"]
    reg._merge_record_locked(second, {"pid": 453, "status": "running"})
    _cut(second, "usage_limit", pid=453, at=time.time() - 10)

    async def nothing_left(provider, task, **kwargs):
        raise ModelUnavailable(sentence="No candidate for 'app-engineer' can start on this machine")

    monkeypatch.setattr("galaius.machine.agents.run_agent", nothing_left)
    assert asyncio.run(_agents(base, tmp_path).resume_paused()) == []
    [report] = handback.wait([second], timeout=0, interval=0).reports
    assert report.run_id == second and "could not be relaunched on another model: No candidate" in report.section()


def test_a_pasted_code_reaches_its_sign_in_through_the_web_request(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The web's `sign_in_code` request hands its sealed code, its attempt and its login to that program's sign-in here,
    agents off or on (a program is not an agent)."""
    agents = _agents(base, tmp_path, run_agents=False).model_copy(update={"programs": AgentPrograms(environment={}, log_path=tmp_path / "programs.log")})
    handed: list[tuple] = []
    monkeypatch.setattr(AgentPrograms, "paste", lambda self, *given: handed.append(given) or AgentProviderState(provider="claude", active=True, available=True, step="signing_in"))
    attempt, subscription, sealed = uuid4(), uuid4(), "Q" * 342 + "=="
    answer = _answer(agents, _request("sign_in_code", provider="claude", subscription_id=str(subscription), attempt=str(attempt), sealed=sealed))
    assert (handed, answer.providers[0].step) == ([("claude", subscription, attempt, sealed)], "signing_in")


# ── Every refusal a launch raises is one the machine channel ANSWERS ───────────────────────────
# A new conversation was sent to this PC and the server recorded
# `held_code=start_unanswered` — « n'a pas confirmé le lancement ». The PC had answered nothing
# because `run_agent` raised `admission.Paused` (« en pause : limite d'usage claude jusqu'à … »)
# and that class derived from bare `Exception`, outside the refusals `machine/connection/faults.py` turns into an
# answer. An unanswered start is the worst of the two: the server cannot tell a refusal from a
# frozen PC, and he is told to look at the list instead of being told why.


@pytest.mark.parametrize("refusal", [
    admission.Paused,            # every login this spawn could run on is held
    SubscriptionCapped,          # the run's own subscription is at one of HIS caps
    SubscriptionRefused,         # its subscription is not signed in here
    ModelUnavailable,            # no ranked candidate can start on this PC
    UnsupportedToolPolicy,       # this CLI cannot express the role's tool restrictions
    PolicyError,                 # the agent policy itself refuses it
    AgentRefused,                # web_full, under_way, a project folder's failure (WorkspaceRefused)
])
def test_every_refusal_a_launch_raises_is_one_the_machine_channel_answers(refusal):
    """`machine/connection/` answers an agent request it could not perform by catching this one tuple; a
    refusal outside it leaves the asker with no answer at all."""
    assert issubclass(refusal, machines.ANSWERED_REFUSALS)


def test_every_cut_has_a_resume_sender_and_words():
    """`MachineAgents.resume_paused` reads this map by the cut's own name: a cut missing a row raises `KeyError`
    mid-pass, which would leave every OTHER run that pass claimed unresumed with nothing said: swept, not read once,
    because its sibling (`machines.ANSWERED_REFUSALS`) failed exactly that way."""
    from typing import get_args

    from galaius.machine.agents import _RESUMED_AFTER

    assert set(_RESUMED_AFTER) == set(get_args(reg.CutCause))
    assert all(sender in reg.SYSTEM_SENDERS and words for sender, words in _RESUMED_AFTER.values())


def test_a_screen_request_rides_the_signed_channel_and_its_passkey_decides(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The server's signature lets a screen request in; only the owner's passkey opens a view (`ScreenDesk`)."""
    runner = MachineRunner(config_path=tmp_path / "machine.json")
    config = _config(base)
    runner.save(config)
    monkeypatch.setattr(ScreenDesk, "readiness", lambda self: ScreenReadiness(origin=self.gate.origin))
    asked = dict(machine=MachineRef(id=config.machine_id), workspace_id=config.workspace_id, initiator_account=uuid4(),
                 expires_at=datetime.now(UTC) + timedelta(seconds=20), signature="0" * 64)
    socket = _Socket()
    asyncio.run(runner._answer_agent_request(socket, config, _signed(config, ScreenStatusRequest(id=uuid4(), **asked))))
    assert socket.sent[0]["screen"]["origin"] == "http://127.0.0.1:8817"
    offer = '{"version":1}'
    stranger = ScreenAssertion(credential_id="AAAA", authenticator_data="AAAA", client_data_json="AAAA", signature="AAAA")
    asyncio.run(runner._answer_agent_request(socket, config, _signed(config, ScreenOpenRequest(id=uuid4(), offer=offer, assertion=stranger, **asked))))
    assert socket.sent[1]["error"] == "the session offer is malformed" and runner._screen_desk.live is None
    assert socket.sent[1]["refusal"] == {"kind": "screen", "reason": "refused"}, "the runner's one handler answers a screen refusal typed"
    asyncio.run(runner._answer_agent_request(socket, config, _signed(config, ScreenOffRequest(id=uuid4(), **asked))))
    assert socket.sent[2]["error"] is None and socket.sent[2]["screen"]["origin"] == "http://127.0.0.1:8817"


@pytest.mark.parametrize(("installed", "opened", "refused"), [
    (True, "after", None),               # stopped: the hook in that session ends its turn
    (False, "after", "hook_missing"),    # no hook on this computer: refused, nothing promised
    (True, "before", "opened_before"),   # Claude Code read its hooks before the hook was there: reopened, it can be
    (True, "after", "unwritable"),       # the stop file cannot be written: the press still has its line
], ids=["stopped", "no-hook", "opened-before-the-hook", "stop-unwritable"])
def test_his_editor_session_is_stopped_through_its_hook_never_typed_into(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                         caplog: pytest.LogCaptureFixture,
                                                                         installed: bool, opened: str, refused: str | None) -> None:
    """The web's stop for one of HIS editor sessions (a session galaius did not start, so not a run of the web's): the
    PC leaves the stop for the hook every Claude Code session runs (`SessionStops`) — it never types into his session."""
    from galaius.agents.turns.session_stops import SessionStops

    agents = _agents(base, tmp_path)
    session = uuid4()
    stops = SessionStops()
    if installed:
        assert stops.install() == "written"
    since = stops.installed_at() or time.time()
    his = reg.AgentRun.from_foreign({"sessionId": str(session), "cwd": str(base / "project"), "kind": "interactive",
                                     "startedAt": (since + (60 if opened == "after" else -60)) * 1000})
    monkeypatch.setattr(reg, "foreign_runs", lambda: [his])
    stop = _request("stop", run_id=str(session), by={"kind": "person", "name": "Alan"})
    caplog.set_level(logging.INFO, logger="galaius.machine.agents")
    # One machine-log line per press, its outcome named, whatever it is (product-critic 2607ed0f).
    def said() -> list[str]:
        return [record.getMessage() for record in caplog.records if str(session) in record.getMessage()]

    if refused == "unwritable":
        def read_only(*_arguments) -> None:
            raise PermissionError("read-only")

        monkeypatch.setattr(SessionStops, "ask", read_only)
        with pytest.raises(OSError):
            _answer(agents, stop)
        assert said() == [f"editor session {session} not stopped: its stop could not be written (PermissionError)"]
        return
    if refused is not None:
        with pytest.raises(AgentRefused) as raised:
            _answer(agents, stop)
        assert raised.value.refusal == AgentDeclined(reason=refused) and not (stops.folder / f"{session}.json").exists()
        assert said() == [f"editor session {session} not stopped: {refused}"]
        return
    assert _answer(agents, stop).detail == "stopping"
    assert said() == [f"editor session {session} stop left for its hook (by person)"]
    assert json.loads((stops.folder / f"{session}.json").read_text())["by"]["name"] == "Alan"


def test_each_cli_offers_its_editor_conversations_once_in_its_program_order(base: Path, tmp_path: Path) -> None:
    """Every CLI with editor conversations is asked by one kind of its own (`EditorConversations`), in its program's order
    (`AGENT_PROGRAMS`), each naming its conversations by its own provider."""
    named = [kind.provider.name for kind in EditorConversations.every(_agents(base, tmp_path))]
    assert named == [program for program in AGENT_PROGRAMS if program in named]  # a CLI with none stays legal
    assert set(named) == {"claude", "codex"}


#: The web controls a refusal may send its reader to: each exists in the web app today, the file that builds it beside it. A page
#: or switch nobody built is never named (2026-11-19: « allow runs without isolation on its page », a control that does not exist).
BUILT_WEB_CONTROLS = {
    "on its page on the web": "its computer page: the agent switch and its folders (computers/agentSettings.tsx)",
    "Agents page": "the role's model rule (agents/ModelWhy.tsx)",
}
_NAMES_A_CONTROL = re.compile(r"\b(?:page|screen|tab|button|press(?:ed)?|click|toggle|switch(?:es|ed)?|allow(?:s|ed|ance)?|turns? [^.]*? on)\b", re.I)


def _refusal_sentences() -> list[tuple[str, int, str]]:
    """Every sentence a `galaius` module hands a person as a refusal (`AgentRefused`, `PeerRefusal`): its text constants, its file and line."""
    found = []
    for path in sorted(Path(galaius.__file__).parent.rglob("*.py")):
        for call in ast.walk(ast.parse(path.read_text())):
            if isinstance(call, ast.Call) and getattr(call.func, "id", getattr(call.func, "attr", "")) in {"AgentRefused", "PeerRefusal"}:
                words = "".join(part.value for argument in call.args[1:] for part in ast.walk(argument) if isinstance(part, ast.Constant) and isinstance(part.value, str))
                found.append((path.name, call.lineno, words))
    return found


def test_a_refusal_names_only_an_act_that_exists():
    """A sentence naming a page, a switch or an allowance gives the command that does it, names a web control built today
    (`BUILT_WEB_CONTROLS`), or says it is not built in the web app."""
    sentences = _refusal_sentences()
    assert len(sentences) > 20
    unbuilt = [f"{name}:{line}: {words}" for name, line, words in sentences
               if _NAMES_A_CONTROL.search(words) and not re.search(r"`galaius [^`]+`|not built (?:into|in) the web app", words)
               and not any(built in words for built in BUILT_WEB_CONTROLS)]
    assert not unbuilt


@pytest.mark.parametrize(("asked", "level"), [("read_only", "read_only"), (None, "workspace_write")])
def test_a_message_never_widens_what_a_conversations_start_asked_in_the_runs_it_goes_on_in(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                                         asked: str | None, level: str) -> None:
    """A conversation started read only goes on in a new run (its context full, another login) that is in no list of web starts, and
    launches agents: a message to either keeps the start's ask; a start that asked nothing follows the PC."""
    first, second, child, grandchild = (str(uuid4()) for _ in range(4))
    session = str(uuid4())
    common = {"provider": "claude", "agent": "main", "name": "main", "cwd": str(base / "project"), "started_at": 1.0, "exit_code": 0, "permission_mode": "read_only", "session_id": session}
    reg.save_run(reg.AgentRun(run_id=first, successor=second, **common))
    reg.save_run(reg.AgentRun(run_id=second, **common))
    reg.save_run(reg.AgentRun(run_id=child, parent_run_id=second, **common))
    reg.save_run(reg.AgentRun(run_id=grandchild, parent_run_id=child, **common))
    web = WebRuns(path=tmp_path / "web-runs.json")
    web.add(WebRun(run_id=first, root="project", permission=asked))
    monkeypatch.setattr(messaging, "policy_for_continuation", lambda run, provider, environment: (None, "criterion", "model", "high"))
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)
    monkeypatch.setattr(MachineAgents, "continue_turn", lambda self, run, text, **kwargs: MachineAgentAnswer(request_id=kwargs["request_id"], run_id=UUID(run.run_id)))
    agents = _agents(base, tmp_path, agent_permission="workspace_write", continue_conversations=True).model_copy(update={"runs": web})
    for run_id in (second, child, grandchild):
        _answer(agents, _request("send", run_id=run_id, text="write a file"))
        assert reg.get_run(run_id).permission_mode == level


def test_a_turn_sent_from_the_web_runs_at_its_pcs_level_now_its_starts_narrower_ask_kept(base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Owner 2026-12-09 « i can use galaius and interact from there only »: a conversation begun on a read-only PC was
    resumed at its launch's `plan` after he switched the PC to « Modifier les fichiers » from the web. Each turn sent
    now runs at the PC's level as it is then, widened or narrowed, its own folder fence opened to match (its state, and
    so its session, kept); a start that asked narrower (`WebRun.permission`) keeps its ask; a fence the PC's places
    decide gets its levels back widened, capped at read narrowed (`FenceSpec.touched`: the fence decides, never Claude's plan),
    a read-only one recorded uncapped capped at its next turn; an editor's continued copy follows the PC as well."""
    from galaius.agents.run import fence_decides
    from galaius.isolation.fence import FenceSpec

    claude = PROVIDERS["claude"]
    project = base / "project"
    own = FenceSpec(working_directory=base, levels={"project": "read"}, start=project, state=tmp_path / "own.fence", scratch=tmp_path / "own.scratch")
    places = FenceSpec(working_directory=base, levels_file=tmp_path / "machine.json", start=project, state=tmp_path / "places.fence")
    runs = {"own": (own, None, "agent"), "asked": (None, "read_only", "agent"), "places": (places, None, "agent"), "copy": (None, None, "continued"),
            "stale": (places, "read_only", "agent")}
    ids = {name: str(uuid4()) for name in runs}
    web = WebRuns(path=tmp_path / "web-runs.json")
    for name, (fence, asked, kind) in runs.items():
        reg.save_run(reg.AgentRun(run_id=ids[name], provider="claude", agent="main" if kind == "agent" else None, name=name, cwd=str(project),
                                  started_at=1.0, exit_code=0, permission_mode="read_only", fence=fence))
        web.add(WebRun(run_id=ids[name], root="project", kind=kind, permission=asked))
    monkeypatch.setattr(messaging, "policy_for_continuation", lambda run, provider, environment: (None, "criterion", "model", "high"))
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)
    monkeypatch.setattr(MachineAgents, "continue_turn", lambda self, run, text, **kwargs: MachineAgentAnswer(request_id=kwargs["request_id"], run_id=UUID(run.run_id)))

    def sent(level: str) -> dict[str, reg.AgentRun]:
        agents = _agents(base, tmp_path, agent_permission=level, continue_conversations=True).model_copy(update={"runs": web})
        for name in runs:
            _answer(agents, _request("send", run_id=ids[name], text="- lance un agent"))
        return {name: reg.get_run(ids[name]) for name in runs}

    widened = sent("workspace_write")
    assert {name: run.permission_mode for name, run in widened.items()} == {"own": "workspace_write", "asked": "read_only", "places": "workspace_write", "copy": "workspace_write",
                                                                            "stale": "read_only"}
    assert widened["own"].fence.levels == {"project": "write"} and widened["own"].fence.state == own.state
    assert widened["places"].fence == places
    assert widened["stale"].fence == places.model_copy(update={"reads_only": True}) and fence_decides(claude, widened["stale"].fence, "read_only")
    flag = claude._permission_flag(widened["copy"].permission_mode, fence_decides(claude, None, widened["copy"].permission_mode))
    assert "plan" not in flag and fence_decides(claude, widened["own"].fence, "workspace_write")

    narrowed = sent("read_only")
    assert {name: run.permission_mode for name, run in narrowed.items()} == dict.fromkeys(runs, "read_only")
    assert narrowed["own"].fence.levels == {"project": "read"} and narrowed["own"].fence.writes_nothing()
    assert narrowed["places"].fence == places.model_copy(update={"reads_only": True}) and fence_decides(claude, narrowed["places"].fence, "read_only")
