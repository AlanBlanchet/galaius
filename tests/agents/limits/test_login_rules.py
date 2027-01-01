"""Which of his logins a run may move to, and what its fence binds there (2026-11-28 threat review and tester round of the
login walk): a workflow step never leaves its login; a login walked to must have a usage reading under his switch rule, the
one his app holds, read once before it is refused (his server's, else its program's); a window past its reset counts from
zero; a conversation of his leaves a login at his share for another of his under it, whatever opened its turn; a run started
again walks from the login it was on; a fence follows the login it runs on."""

import asyncio
import functools
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from galaius_core import (
    AgentRevisionRef,
    SubscriptionChoice,
    SubscriptionChoices,
    SubscriptionLimits,
    UsageWindow,
)
from galaius_core.identity.subscriptions import LoginIdentity

from galaius.agents import agent_queue, messaging
from galaius.agents import registry as reg
from galaius.agents import run as run_module
from galaius.agents.catalog.connection import CatalogConnection
from galaius.agents.catalog.vocabulary import TouchScope
from galaius.agents.limits import quota, usage_asks, walk
from galaius.agents.limits.admission import Paused
from galaius.agents.limits.subscriptions import RunSubscription, SubscriptionRefused
from galaius.agents.limits.switch_policy import SwitchPolicy
from galaius.agents.providers import PROVIDERS
from galaius.agents.run import ModelUnavailable
from galaius.agents.transport.events import RunCut
from galaius.agents.spawn_line import Spawn, SpawnLine
from galaius.cli.commands.agents import spawn as spawn_command
from galaius.host.processes import ask_process
from galaius.isolation.fence import FenceSpec, FenceTrialUnanswered
from galaius.machine.connection import runs as machine_runs
from galaius.usage_dialects import CountedTokens
from tests.agents.limits.test_agent_subscriptions import _Claude, _Codex
from tests.agents.limits.test_resume_swap import FABLE_POOL, _stopped_run, _week_line
from tests.agents.limits.test_start_logins import login, starts
from tests.support import register_run
from tests.support.agents import install_provider, read_usage

_ = starts   # the fixture `starts`: a start of role `tester` on one Claude model, its child saying its login folder


def _shut(subscription) -> None:
    quota.record_refusal("claude", "fixture-model", said=_week_line(), subscription=None if subscription is None else subscription.id)


def _pin(subscription) -> RunSubscription:
    return RunSubscription(subscription_id=subscription.id, limits=SubscriptionLimits())


# ───────────────────────── a workflow step stays on its login ─────────────────────────

async def test_a_workflow_step_and_its_children_never_leave_their_login(starts) -> None:
    spare = login("b", used=10)
    _shut(None)
    with pytest.raises(Paused) as paused:
        await starts(origin="workflow")
    assert {hold.subscription for hold in paused.value.holds} == {None}
    register_run("step", pid=None, agent="tester", origin="workflow")
    with pytest.raises(Paused):
        await starts(parent_run_id="step")
    run, _ = await starts()
    assert run.subscription_id == spare.id and run.origin == "pc"


async def test_the_machine_says_a_workflow_step_is_one(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    asked: dict[str, object] = {}

    async def stand_in(provider, task, **options):
        asked.update(options)
        raise RuntimeError("asked")

    class _Runner(machine_runs.Runs):
        def __init__(self) -> None:
            pass

        def _agent_fence(self, config):
            return None

    monkeypatch.setattr(machine_runs, "run_agent", stand_in)
    config = type("Config", (), {"working_directory": tmp_path, "permission_ceiling": "read_only"})()
    with pytest.raises(RuntimeError, match="asked"):
        await _Runner()._run_agent(AgentRevisionRef(id=uuid4(), revision=uuid4()), "go", config, None, uuid4())
    assert asked["origin"] == "workflow"


def test_a_resumed_workflow_step_walks_no_other_login(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _, logins, _ = _stopped_run(monkeypatch, tmp_path)
    run = reg.get_run("r1").model_copy(update={"origin": "workflow"})
    assert walk.logins_of(run, "claude") == [logins["a"].id]


def test_a_lent_run_started_again_stays_lent(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    run = register_run("lent", pid=None, agent="tester", subscription=RunSubscription(lent=True), origin="web")
    spawn = Spawn.relaunching(run)
    assert (spawn.subscription, spawn.origin) == (RunSubscription(lent=True), "web")
    assert Spawn.relaunching(register_run("own", pid=None, agent="tester", origin="pc")).subscription is None


# ───────────────────────── his switch rule on every login walked to ─────────────────────────

@pytest.mark.parametrize(("used", "taken"), [
    pytest.param(10, True, id="read-under-his-share"),
    pytest.param(95, False, id="at-his-weekly-share"),
    pytest.param(None, False, id="usage-never-read"),
])
async def test_a_login_walked_to_is_read_and_under_his_share(starts, used: int | None, taken: bool) -> None:
    spare = login("b", used=used)
    _shut(None)
    if taken:
        run, _ = await starts()
        assert run.subscription_id == spare.id
        return
    with pytest.raises(Paused) as paused:
        await starts()
    assert {hold.subscription for hold in paused.value.holds} == {None, spare.id}, "waited on beside the held one: a reading under his share wakes the start"
    assert ("usage claude non lu" in str(paused.value)) is (used is None)


async def test_every_login_at_his_share_waits_named_until_a_window_reopens(starts) -> None:
    spare = login("b", used=96)
    read_usage(None, 97)
    with pytest.raises(Paused) as paused:
        await starts()
    said = str(paused.value)
    assert "ce PC" in said and "un autre abonnement" in said and str(spare.id)[:8] not in said
    assert all(hold.holding(None) for hold in paused.value.holds)
    read_usage(spare, 4)
    assert not all(hold.holding(None) for hold in paused.value.holds), "a lower reading ends the wait"


@pytest.mark.parametrize(("policy", "used", "moves"), [
    pytest.param(SwitchPolicy(weekly_pct=50), 60, True, id="his-lower-share"),
    pytest.param(SwitchPolicy(weekly_pct=99), 97, False, id="his-higher-share"),
    pytest.param(SwitchPolicy(auto=False), 99, False, id="his-switch-off"),
])
async def test_a_start_reads_the_share_his_app_holds(starts, policy: SwitchPolicy, used: int, moves: bool) -> None:
    spare = login("b", used=1)
    read_usage(None, used)
    starts.policy(policy)
    run, _ = await starts()
    assert run.subscription_id == (spare.id if moves else None)


async def test_with_his_switch_off_a_held_login_waits_whatever_the_others_hold(starts) -> None:
    login("b", used=1)
    _shut(None)
    starts.policy(SwitchPolicy(auto=False))
    with pytest.raises(Paused):
        await starts()


@pytest.mark.parametrize("origin", ["pc", "web", None])
def test_a_resume_leaves_a_login_at_his_share_whoever_started_the_conversation(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, origin: str | None) -> None:
    _, logins, _ = _stopped_run(monkeypatch, tmp_path)
    read_usage(logins["a"], 96)
    read_usage(logins["b"], 2)
    run = reg.save_run(reg.get_run("r1").model_copy(update={"origin": origin})) or reg.get_run("r1")
    step = walk.open_for(run)
    assert step is not None and step.unit == walk.Unit("claude", "fable-fixture", logins["b"].id)


#: What opened the next turn of a conversation of his: (its sender, whether the login it sits on is his explicit pick there).
OPENED = [pytest.param("child", False, id="woken by its child's report"), pytest.param("peer", False, id="woken by a peer's message"),
          pytest.param("operator", False, id="a message he typed"), pytest.param("child", True, id="his explicit pick, woken by a report")]


@pytest.mark.parametrize(("sender", "picked"), OPENED)
@pytest.mark.parametrize("origin", ["web", None])
def test_whatever_opens_a_turn_of_his_conversation_it_leaves_a_login_at_his_share_and_says_so(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, origin: str | None, sender: str, picked: bool) -> None:
    """Owner 2026-12-31 « We are at 97% usage. Why isn't it switching on the other account ? »: conversations started from the app stayed
    on an account past his 95 %, turn after turn, each turn opened by a report rather than by him."""
    _, logins, session = _stopped_run(monkeypatch, tmp_path)
    for name, one in logins.items():
        one.identify(LoginIdentity(account=f"{name}@example.org", login=f"{ord(name):016x}"))
    read_usage(logins["a"], 96)
    reg.save_run(reg.get_run("r1").model_copy(update={"origin": "pc" if picked else origin}))
    if picked:
        reg.steered_by_server("r1")   # his server placed it on this login (`AgentMoveRequest`)
    if sender == "child":
        register_run("child", pid=None, agent="tester", parent_run_id="r1", origin="pc")
    elif sender == "peer":
        register_run("peer", pid=None, agent="tester", origin="web")
    messaging.deliver_message("r1", "the report", sender=sender)
    agent_queue.dispatch("r1")
    run = reg.get_run("r1")
    assert (run.subscription_id, run.model, run.provider_session_id) == (logins["b"].id, "fable-fixture", session), "the same conversation, resumed on his other login"
    assert (logins["b"].folder / f"{session}.jsonl").exists()
    assert [event.text for event in reg.read_events("r1") if event.kind == "message" and event.from_run == reg.HANDOVER_SENDER] == \
        ["Claude (a@example.org) à 96\u00a0% de la semaine, votre seuil est de 95\u00a0% — suite sur Claude (b@example.org)"]


@pytest.mark.parametrize(("others", "origin", "changed"), [
    pytest.param(99, "web", {}, id="no other login of his under his share"),
    pytest.param(None, "web", {}, id="the others never read"),
    pytest.param(2, "workflow", {}, id="a workflow step"),
    pytest.param(2, "web", {"subscription": RunSubscription(lent=True)}, id="a run lent to a member"),
    pytest.param(2, None, {"continues_session": "vendor", "agent": None}, id="his editor's own conversation"),
])
def test_a_turn_with_no_login_of_his_to_go_to_still_runs_where_it_is(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, others: float | None, origin: str | None, changed: dict) -> None:
    """Never a wait nor another program for a share: the login still answers."""
    _, logins, _ = _stopped_run(monkeypatch, tmp_path)
    read_usage(logins["a"], 96)
    read_usage(None, 96)
    if others is None:
        logins["b"].observe((), whole=True)
    else:
        read_usage(logins["b"], others)
    run = reg.get_run("r1").model_copy(update={"origin": origin, **changed})
    reg.save_run(run)
    step = walk.open_for(run)
    assert step is not None and step.how(run) == "same"
    with SpawnLine(limit=6, waiting_flag_minutes=5, waiting_gap_seconds=60, memory=None).resuming(run) as admitted:
        assert admitted


def test_a_conversation_never_loses_its_model_to_leave_a_login_at_his_share(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _, logins, _ = _stopped_run(monkeypatch, tmp_path)
    read_usage(logins["a"], 96)
    read_usage(None, 96)
    quota.record_refusal("claude", "fable-fixture", said=FABLE_POOL, subscription=logins["b"].id)
    run = reg.save_run(reg.get_run("r1").model_copy(update={"origin": "web"})) or reg.get_run("r1")
    step = walk.open_for(run)
    assert step is not None and step.unit == walk.Unit("claude", "fable-fixture", logins["a"].id)


def test_a_resume_with_every_login_at_his_share_waits(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _, logins, _ = _stopped_run(monkeypatch, tmp_path)
    for one in (*logins.values(), None):
        read_usage(one, 99)
    run = reg.get_run("r1").model_copy(update={"origin": "pc"})
    reg.save_run(run)
    line = SpawnLine(limit=6, waiting_flag_minutes=5, waiting_gap_seconds=60, memory=None)
    with line.resuming(run) as admitted:
        assert not admitted
    assert line.waiting_said()[run.run_id].count("jusqu'à") == 3


# ───────────────────────── the share his app holds ─────────────────────────

@pytest.mark.parametrize(("answers", "read_as"), [
    pytest.param([(200, {"auto": True, "session_pct": 70, "weekly_pct": 80, "monthly_pct": 90})], (70, 80), id="his-own"),
    pytest.param([(200, {"auto": True, "session_pct": 70, "weekly_pct": 80, "monthly_pct": 90}), (503, {})], (70, 80), id="server-down-keeps-the-last"),
    pytest.param([(404, {})], (90, 95), id="older-server"),
])
def test_the_pc_reads_his_switch_rule_from_its_server_and_keeps_the_last(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                                        answers: list[tuple[int, dict]], read_as: tuple[int, int]) -> None:
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        status, body = answers[len(asked)]
        asked.append(request.url.path)
        return httpx.Response(status, json=body)

    connection = CatalogConnection(endpoint="https://server.test", workspace_id=uuid4(), auth_mode="machine")
    monkeypatch.setattr(CatalogConnection, "linked", classmethod(lambda cls: connection))
    monkeypatch.setattr(CatalogConnection, "load", classmethod(lambda cls, path=None: connection))
    monkeypatch.setattr(CatalogConnection, "connect", lambda self, **_: httpx.Client(base_url="https://server.test", transport=httpx.MockTransport(answer)))
    monkeypatch.setattr(CatalogConnection, "REUSE_SECONDS", 0.0)
    for _ in answers:
        policy = SwitchPolicy.current(online=True)
    assert (policy.session_pct, policy.weekly_pct) == read_as and set(asked) == {"/v1/machines/subscription-policy"}
    assert SwitchPolicy.current(online=False) == policy


# ───────────────────────── the fence follows the login ─────────────────────────

def _fence(tmp_path: Path) -> FenceSpec:
    spec = FenceSpec(working_directory=tmp_path, start=tmp_path, state=tmp_path / "state", providers=("claude",))
    kept = spec.state / "claude" / ".claude.json"
    kept.parent.mkdir(parents=True)
    kept.write_text('{"account": "the first login"}', encoding="utf-8")
    return spec


@pytest.fixture
def unfenced(monkeypatch: pytest.MonkeyPatch) -> None:
    """The child runs bare (no bubblewrap): what is judged is the fence the run records."""
    monkeypatch.setattr(run_module, "_fenced", lambda argv, *_, **_k: argv)


@pytest.mark.usefixtures("unfenced")
async def test_a_fenced_start_on_another_login_drops_the_first_logins_account_file(starts, tmp_path: Path) -> None:
    spare = login("b", used=1)
    _shut(None)
    fence = _fence(tmp_path)
    run, _ = await starts(fence=fence)
    assert run.fence.homes["claude"] == spare.folder
    assert not (fence.state / "claude" / ".claude.json").exists(), "its next turn copies it from the new login's folder"


@pytest.mark.usefixtures("unfenced")
async def test_a_read_only_child_of_a_pinned_run_binds_that_login_never_the_pcs_own(starts, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    held = login("a", used=1)
    register_run("parent", pid=None, agent="tester", subscription=_pin(held), origin="pc")
    spec = _fence(tmp_path)
    monkeypatch.setattr(run_module, "read_only_fence", lambda cwd, run_id: spec)
    monkeypatch.setattr(_Claude, "touch_of", lambda self, mode: TouchScope.READ_ONLY)
    run, _ = await starts(parent_run_id="parent")
    assert run.fence is not None and run.fence.homes.get("claude") == held.folder


def test_a_terminal_start_whose_fence_trial_never_ends_prints_one_line_not_a_traceback(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    async def stand_in(*_, **__):
        raise FenceTrialUnanswered("this PC is too busy to check that it can isolate a run: ask again in a minute")

    monkeypatch.setattr(spawn_command, "run_agent", stand_in)
    with pytest.raises(SystemExit) as stopped:
        spawn_command.agents_run("go", agent="tester")
    assert stopped.value.code == 2 and "ERROR: this PC is too busy" in capsys.readouterr().err


@pytest.mark.parametrize(("origin", "after"), [("pc", "web"), ("web", "web"), ("workflow", "workflow"), (None, None)])
def test_a_run_the_server_moves_is_the_servers_from_then_on(origin: str | None, after: str | None) -> None:
    run = register_run("moved", pid=None, agent="tester", origin=origin)
    reg.steered_by_server(run.run_id)
    assert reg.get_run(run.run_id).origin == after


# ───────────────────────── a run started again walks from the login it was on ─────────────────────────

async def _again(run: reg.AgentRun, tmp_path: Path) -> reg.AgentRun:
    spawn = Spawn.relaunching(run).model_copy(update={"relaunches": None, "continues": None, "cwd": str(tmp_path)})
    handle = await spawn.start(str(uuid4()), functools.partial(run_module.run_agent, environment={"PATH": "/usr/bin:/bin"}))
    await asyncio.wait_for(handle.wait(), 30)
    return reg.get_run(handle.run_id)


def _on(subscription, origin: str | None, **fields) -> reg.AgentRun:
    quota.record_refusal("claude", "fixture-model", said=_week_line(), subscription=subscription.id)
    return register_run("old", pid=None, agent="tester", subscription=_pin(subscription), origin=origin, model="fixture-model", **fields)


@pytest.mark.parametrize("origin", ["web", "pc", None])
@pytest.mark.parametrize("own", [99, None])
async def test_a_run_started_again_never_takes_an_own_login_at_his_share_or_unread(starts, tmp_path: Path, origin: str | None, own: int | None) -> None:
    held = login("x")
    if own is not None:
        read_usage(None, own)
    old = _on(held, origin)
    with pytest.raises(Paused):
        await _again(old, tmp_path)
    free = login("y", used=5)
    run = await _again(old, tmp_path)
    assert (run.subscription_id, run.origin) == (free.id, origin), "his free login takes it; who started it stays as recorded"


@pytest.mark.parametrize("free", [True, False])
async def test_a_conversation_started_again_leaves_a_login_at_his_share_only_for_another_under_it(starts, tmp_path: Path, free: bool) -> None:
    held, other = login("x", used=96), login("y", used=5 if free else 97)
    read_usage(None, 97)
    old = register_run("old", pid=None, agent="tester", subscription=_pin(held), origin="web", model="fixture-model")
    assert (await _again(old, tmp_path)).subscription_id == (other.id if free else held.id)


@pytest.mark.usefixtures("unfenced")
async def test_a_fenced_run_started_again_on_his_own_login_binds_it(starts, tmp_path: Path) -> None:
    held = login("x")
    read_usage(None, 10)
    fence = _fence(tmp_path).model_copy(update={"homes": _pin(held).homes()})
    run = await _again(_on(held, "web", fence=fence), tmp_path)
    assert run.subscription_id is None and "claude" not in run.fence.homes
    assert not (fence.state / "claude" / ".claude.json").exists()


@pytest.mark.parametrize("own", [99, None])
async def test_a_web_start_with_every_offered_login_held_takes_the_own_one_only_read_under_his_share(starts, own: int | None) -> None:
    held = login("x")
    _shut(held)
    if own is not None:
        read_usage(None, own)
    choices = SubscriptionChoices(subscriptions=(SubscriptionChoice(provider="claude", subscription_id=held.id, limits=SubscriptionLimits()),))
    with pytest.raises(Paused) as paused:
        await starts(choices=choices)
    assert {hold.subscription for hold in paused.value.holds} == {held.id, None}
    read_usage(None, 10)
    run, _ = await starts(choices=choices)
    assert run.subscription_id is None


@pytest.mark.parametrize(("codex_used", "runs"), [(None, False), (99, False), (10, True)])
async def test_a_start_moving_to_another_program_reads_its_own_login_first(starts, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                                          codex_used: int | None, runs: bool) -> None:
    install_provider(monkeypatch, _Codex())
    monkeypatch.setattr(_Codex, "definition_path", lambda self, agent: tmp_path / "tester.md")
    monkeypatch.setattr(run_module, "rank_candidates", lambda rule, env, *, providers, weights="", role=None, among=None, effort=None: (
        reg.LaunchCandidate(provider="claude", model="fixture-model", rank=0), reg.LaunchCandidate(provider="codex", model="codex-model", rank=1)))
    read_usage(None, 99)
    if codex_used is not None:
        read_usage(None, codex_used, "codex")
    if runs:
        run, _ = await starts()
        assert (run.provider, run.subscription_id) == ("codex", None)
        return
    with pytest.raises(Paused):
        await starts()


# ───────────────────────── a waiting start wakes ─────────────────────────

def _waiting(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[SpawnLine, Spawn]:
    monkeypatch.setattr(SpawnLine, "_hold", lambda self, *_: None)
    return SpawnLine(limit=6, waiting_flag_minutes=5, waiting_gap_seconds=60, memory=None), Spawn(task="go", cwd=str(tmp_path), agent="tester")


async def _queued(line: SpawnLine, spawn: Spawn) -> str:
    admission = line.enter(spawn)
    launched = await line.launch(admission, spawn, functools.partial(run_module.run_agent, environment={"PATH": "/usr/bin:/bin"}))
    assert getattr(launched, "held", ""), "it waits"
    return admission.run_id


async def test_a_waiting_start_wakes_once_an_unread_login_reads_under_his_share(starts, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    spare = login("b", used=None)
    read_usage(None, 97)
    line, spawn = _waiting(monkeypatch, tmp_path)
    run_id = await _queued(line, spawn)
    assert line._turn(run_id) == "wait"
    read_usage(spare, 4)
    assert line._turn(run_id) != "wait"


@pytest.mark.parametrize("held_by", ["share", "vendor"])
async def test_a_login_whose_window_reopened_takes_the_waiting_start(starts, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, held_by: str) -> None:
    spare = login("b", used=None)
    now = datetime.now(UTC)
    soon = now + timedelta(seconds=2)
    spare.observe((UsageWindow(window="weekly", used_percent=100 if held_by == "vendor" else 97, resets_at=soon, observed_at=now),), whole=True)
    if held_by == "vendor":
        quota.pause_login("claude", "usage_limit", subscription=spare.id, until=soon.timestamp(), said="weekly limit")
    _shut(None)
    line, spawn = _waiting(monkeypatch, tmp_path)
    run_id = await _queued(line, spawn)
    end = time.time() + 20
    while (turn := line._turn(run_id)) == "wait" and time.time() < end:
        await asyncio.sleep(0.5)
    assert turn != "wait"
    handle = await turn.spawn.start(run_id, functools.partial(run_module.run_agent, environment={"PATH": "/usr/bin:/bin"}))
    await asyncio.wait_for(handle.wait(), 30)
    assert reg.get_run(run_id).subscription_id == spare.id


def test_an_unqueued_roles_resume_never_spends_a_login_at_his_share(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _, logins, _ = _stopped_run(monkeypatch, tmp_path)
    for one in (*logins.values(), None):
        read_usage(one, 99)
    run = reg.save_run(reg.get_run("r1").model_copy(update={"origin": "pc", "agent": "deployer"})) or reg.get_run("r1")
    line = SpawnLine(limit=6, waiting_flag_minutes=5, waiting_gap_seconds=60, memory=None, unqueued_roles=frozenset({"deployer"}))
    with line.resuming(run) as admitted:
        assert not admitted
    for one in (logins["a"],):
        read_usage(one, 5)
    with line.resuming(run) as admitted:
        assert admitted


# ───────────────────────── read once before it is refused ─────────────────────────

def _server(monkeypatch: pytest.MonkeyPatch, answer: dict) -> list[str]:
    asked: list[str] = []

    def reply(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return httpx.Response(200, json=answer) if request.url.path.endswith("subscription-usage") else httpx.Response(404)

    connection = CatalogConnection(endpoint="https://server.test", workspace_id=uuid4(), auth_mode="machine")
    monkeypatch.setattr(CatalogConnection, "linked", classmethod(lambda cls: connection))
    monkeypatch.setattr(CatalogConnection, "connect", lambda self, **_: httpx.Client(base_url="https://server.test", transport=httpx.MockTransport(reply)))
    return asked


def _windows(used: float) -> list[dict]:
    now = datetime.now(UTC)
    return [{"window": "weekly", "used_percent": used, "resets_at": (now + timedelta(days=2)).isoformat(), "observed_at": now.isoformat()}]


def _vendor(monkeypatch: pytest.MonkeyPatch, used: float | None) -> list[str]:
    asked: list[str] = []

    async def current_usage(self, env, *, timeout=30):
        asked.append(env.get("CLAUDE_CONFIG_DIR", ""))
        return None if used is None else tuple(UsageWindow.model_validate(window) for window in _windows(used))

    monkeypatch.setattr(_Claude, "current_usage", current_usage)
    return asked


@pytest.mark.parametrize(("server", "vendor", "taken", "vendor_asks"), [
    pytest.param(3, None, True, 0, id="the-servers-reading"),
    pytest.param(None, 79, True, 1, id="else-one-vendor-read"),
    pytest.param(99, 1, False, 0, id="the-servers-at-his-share-refuses"),
    pytest.param(None, None, False, 1, id="neither-refuses"),
])
async def test_a_login_never_read_here_is_read_once_before_it_is_refused(starts, monkeypatch: pytest.MonkeyPatch, server: float | None,
                                                                        vendor: float | None, taken: bool, vendor_asks: int) -> None:
    spare = login("b", used=None)
    _shut(None)
    served = _server(monkeypatch, {"subscriptions": {} if server is None else {str(spare.id): _windows(server)}, "logins": {}})
    asks = _vendor(monkeypatch, vendor)
    for _ in range(2):   # a second start reads nothing again
        try:
            run, _folder = await starts()
        except Paused:
            assert not taken
        else:
            assert taken and run.subscription_id == spare.id
    assert len(asks) == vendor_asks and asks in ([], [str(spare.folder)])
    assert served.count("/v1/machines/subscription-usage") <= 1


def test_a_resumed_run_reads_the_logins_it_never_read_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _, logins, _ = _stopped_run(monkeypatch, tmp_path)
    logins["b"].observe((), whole=True)
    quota.record_refusal("claude", "fable-fixture", said=_week_line(), subscription=logins["a"].id)
    served = _server(monkeypatch, {"subscriptions": {str(logins["b"].id): _windows(3)}, "logins": {}})
    run = reg.get_run("r1")
    for _ in range(2):
        usage_asks.read_for_resume(run)
    step = walk.open_for(run)
    assert step is not None and step.unit.login == logins["b"].id
    assert served.count("/v1/machines/subscription-usage") == 1


@pytest.mark.parametrize("signed_in_again", [True, False])
async def test_a_login_signed_in_again_since_its_reading_is_read_again_before_it_is_refused(starts, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                                                            signed_in_again: bool) -> None:
    """The member: an editor signs `~/.claude` into another account; this PC's own login still holds the reading
    of the first account, so a run whose subscription was at its limit waited for that week's reset instead of running there."""
    pinned = login("a")
    _shut(pinned)
    hour_ago = datetime.now(UTC) - timedelta(hours=1)
    quota.usage_heard("claude", (UsageWindow(window="weekly", used_percent=96, resets_at=hour_ago + timedelta(days=2), observed_at=hour_ago),),
                      asked=hour_ago.timestamp())
    if signed_in_again:
        home = PROVIDERS["claude"].auth_home({})   # `~/.claude` for his CLI, the home for this stand-in
        home.mkdir(parents=True, exist_ok=True)
        (home / ".credentials.json").write_text('{"stand-in": "his other account"}', encoding="utf-8")
    asked = _vendor_says(monkeypatch, 1)
    parent = register_run("parent", pid=None, agent="tester", subscription=_pin(pinned))
    for _ in range(2):   # a second start asks nothing again: the reading now postdates the sign-in
        if signed_in_again:
            run, folder = await starts(parent_run_id=parent.run_id)
            assert run.subscription_id is None and folder == ""
        else:
            with pytest.raises(Paused):
                await starts(parent_run_id=parent.run_id)
    assert asked == ([""] if signed_in_again else [])


# ───────────────────────── a login removed, signed out, or read late ─────────────────────────

@pytest.mark.parametrize("origin", ["pc", "web", None])
async def test_a_run_started_again_from_a_removed_login_takes_a_free_one(starts, tmp_path: Path, origin: str | None) -> None:
    gone, free = login("x"), login("y", used=5)
    read_usage(None, 99)
    old = register_run("old", pid=None, agent="tester", subscription=_pin(gone), origin=origin, model="fixture-model")
    gone.remove()
    assert (await _again(old, tmp_path)).subscription_id == free.id


@pytest.mark.parametrize("origin", ["pc", "web"])
def test_a_message_to_a_run_whose_login_was_removed_fails_saying_so(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, origin: str) -> None:
    _, logins, _ = _stopped_run(monkeypatch, tmp_path)
    reg.save_run(reg.get_run("r1").model_copy(update={"origin": origin}))
    messaging.deliver_message("r1", "go on", sender="operator")
    logins["a"].remove()
    agent_queue.dispatch("r1")
    [item] = agent_queue._items(agent_queue._state("r1"))
    assert item.state in {"failed", "replied"}, "settled one way or the other, never raised and left pending"


async def test_a_waiting_start_survives_a_login_removed_while_it_waits(starts, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    spare = login("b", used=97)
    _shut(None)
    line, spawn = _waiting(monkeypatch, tmp_path)
    run_id = await _queued(line, spawn)
    spare.remove()
    assert line._turn(run_id) != "wait", "the removed login holds nothing: judged again without it"


@pytest.mark.parametrize("sender_origin", ["pc", "web"])
def test_his_message_to_a_refused_login_goes_to_a_spare_read_first(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, sender_origin: str) -> None:
    _, logins, _ = _stopped_run(monkeypatch, tmp_path)
    logins["b"].observe((), whole=True)
    _vendor_says(monkeypatch, 3)
    quota.record_refusal("claude", "fable-fixture", said=_week_line(), subscription=logins["a"].id)
    reg.save_run(reg.get_run("r1").model_copy(update={"origin": sender_origin}))
    messaging.deliver_message("r1", "go on", sender="operator")
    agent_queue.dispatch("r1")
    assert reg.get_run("r1").subscription_id == logins["b"].id


def test_a_run_cut_by_a_limit_with_an_unread_spare_is_due_at_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    provider, logins, _ = _stopped_run(monkeypatch, tmp_path)
    monkeypatch.setattr(walk, "PROVIDERS", {"claude": provider})
    logins["b"].observe((), whole=True)
    _vendor_says(monkeypatch, 3)
    reg.cut_resume_since(now=0.0)
    said = _week_line()
    quota.record_refusal("claude", "fable-fixture", said=said, subscription=logins["a"].id)
    digest = reg.StreamDigest(source="x", ending="error", ending_text=said, cut=RunCut.usage_limit, usage=CountedTokens())
    cut = reg.get_run("r1").model_copy(update={"status": "failed", "finished_at": time.time(), "stream_digest": digest, "origin": "pc"})
    reg.save_run(cut)
    [(_, owed)] = reg.schedule_resumes()
    assert owed.at == cut.finished_at


@pytest.mark.parametrize("spare", [97, None])
async def test_a_signed_out_own_login_waits_on_the_ones_his_rule_leaves_out(starts, monkeypatch: pytest.MonkeyPatch, spare: float | None) -> None:
    held = login("b", used=spare)

    async def authenticated(self, env, *, timeout):
        return bool(env.get("CLAUDE_CONFIG_DIR"))

    monkeypatch.setattr(_Claude, "authenticated", authenticated)
    with pytest.raises(Paused) as paused:
        await starts()
    assert held.id in {hold.subscription for hold in paused.value.holds} and "un autre abonnement" in str(paused.value)


async def test_a_waiting_start_reads_an_unread_login_again_once_due(starts, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    login("b", used=None)
    _shut(None)
    asked = _vendor_says(monkeypatch, None, 5)
    monkeypatch.setattr(usage_asks, "ASK_AGAIN_SECONDS", 1)
    line, spawn = _waiting(monkeypatch, tmp_path)
    run_id = await _queued(line, spawn)
    end = time.time() + 20
    while (turn := line._turn(run_id)) == "wait" and time.time() < end:
        await asyncio.sleep(0.3)
    assert turn != "wait" and len(asked) == 2


async def test_a_start_on_an_open_login_reads_nothing_and_unread_ones_are_asked_side_by_side(starts, monkeypatch: pytest.MonkeyPatch) -> None:
    spares = [login(name, used=None) for name in ("b", "c", "d")]
    slow: list[float] = []

    async def current_usage(self, env, *, timeout=30):
        slow.append(time.time())
        await asyncio.sleep(1.5)
        return None

    monkeypatch.setattr(_Claude, "current_usage", current_usage)
    run, _ = await starts()
    assert run.subscription_id is None and slow == [], "its own login is open: no reading is waited for"
    _shut(None)
    began = time.time()
    with pytest.raises(Paused):
        await starts()
    assert len(slow) == len(spares) and max(slow) - min(slow) < 1 and time.time() - began < 4


async def test_the_runners_server_pass_never_takes_a_starts_own_read(starts, monkeypatch: pytest.MonkeyPatch) -> None:
    spare = login("b", used=None)
    _shut(None)
    asked = _vendor_says(monkeypatch, 5)
    await usage_asks.read_unread([("claude", spare.id)], {}, SwitchPolicy(), vendor=False)
    assert asked == []
    run, _ = await starts()
    assert run.subscription_id == spare.id and len(asked) == 1


async def test_an_unreadable_server_token_never_fails_a_start(starts, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    spare = login("b", used=None)
    _shut(None)
    _vendor_says(monkeypatch, 5)
    connection = CatalogConnection(endpoint="https://server.test", workspace_id=uuid4(), auth_mode="token", token_file=tmp_path / "missing")
    monkeypatch.setattr(CatalogConnection, "linked", classmethod(lambda cls: connection))
    run, _ = await starts()
    assert run.subscription_id == spare.id


def _vendor_says(monkeypatch: pytest.MonkeyPatch, *answers: float | None) -> list[str]:
    """Each program's usage ask answers the next of `answers` (the last repeats; None: it could not be asked)."""
    asked: list[str] = []

    async def current_usage(self, env, *, timeout=30):
        asked.append(env.get("CLAUDE_CONFIG_DIR", ""))
        used = answers[min(len(asked), len(answers)) - 1]
        return None if used is None else tuple(UsageWindow.model_validate(window) for window in _windows(used))

    for provider in (_Claude, type(PROVIDERS["claude"])):
        monkeypatch.setattr(provider, "current_usage", current_usage)
    return asked


# ───────────────────────── a held start waits quietly; a reading that fails returns ─────────────────────────

def _signed_out_own(monkeypatch: pytest.MonkeyPatch) -> None:
    async def authenticated(self, env, *, timeout):
        return bool(env.get("CLAUDE_CONFIG_DIR"))

    monkeypatch.setattr(_Claude, "authenticated", authenticated)
    quota.pause_login("claude", "login_lost", said="signed out")


@pytest.mark.parametrize("own", ["signed-out", "vendor-held", "at-share"])
@pytest.mark.parametrize("spare", [97, "97-no-reset", None])
@pytest.mark.parametrize("auto", [True, False])
@pytest.mark.parametrize("asked", ["terminal", "web-offering-a-held-login", "child-of-a-held-pin", "started-again"])
async def test_every_hold_a_start_waits_on_holds_so_its_waiter_never_retries_at_once(starts, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                                                     own: str, spare: object, auto: bool, asked: str) -> None:
    """The member: switch off, own login signed out, spare at 97 %: 40 starts in 4 s, each hold read as lifted the moment it was made."""
    held = login("b", used=97 if spare == 97 else None)
    if spare == "97-no-reset":
        held.observe((UsageWindow(window="weekly", used_percent=97, observed_at=datetime.now(UTC)),), whole=True)
    if own == "signed-out":
        _signed_out_own(monkeypatch)
    elif own == "vendor-held":
        _shut(None)
    else:
        read_usage(None, 99)
    rule = SwitchPolicy(auto=auto)
    starts.policy(rule)
    monkeypatch.setattr(SwitchPolicy, "current", classmethod(lambda cls, **_: rule))
    _vendor_says(monkeypatch, None)
    options: dict[str, object] = {}
    if asked != "terminal":
        pinned = login("pin")
        _shut(pinned)
        if asked == "web-offering-a-held-login":
            options = {"choices": SubscriptionChoices(subscriptions=(SubscriptionChoice(provider="claude", subscription_id=pinned.id, limits=SubscriptionLimits()),))}
        elif asked == "child-of-a-held-pin":
            register_run("parent", pid=None, agent="tester", subscription=_pin(pinned), origin="pc")
            options = {"parent_run_id": "parent"}
        else:
            options = {"asked_on": ("claude", pinned.id)}
    try:
        await starts(**options)
    except Paused as paused:
        assert paused.holds and all(hold.holding(None) for hold in paused.holds), [(hold.login_name, hold.switch, hold.reason) for hold in paused.holds]
    except (ModelUnavailable, SubscriptionRefused):
        pass   # refused outright: nothing waits


async def test_a_start_held_with_the_switch_off_is_started_once_while_nothing_changes(starts, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    login("b", used=97)
    _signed_out_own(monkeypatch)
    rule = SwitchPolicy(auto=False)
    starts.policy(rule)
    monkeypatch.setattr(SwitchPolicy, "current", classmethod(lambda cls, **_: rule))
    line, spawn = _waiting(monkeypatch, tmp_path)
    run_id = await _queued(line, spawn)
    attempts: list[float] = []
    original = Spawn.start

    async def counted(self, run_id, *args, **kwargs):
        attempts.append(time.time())
        if len(attempts) > 5:
            raise RuntimeError("a retry loop")
        return await original(self, run_id, functools.partial(run_module.run_agent, environment={"PATH": "/usr/bin:/bin"}))

    monkeypatch.setattr(Spawn, "start", counted)
    waiter = threading.Thread(target=line.wait, args=(run_id,), daemon=True)
    waiter.start()
    await asyncio.to_thread(waiter.join, 6)
    line.leave(run_id)
    await asyncio.to_thread(waiter.join, 8)
    assert not waiter.is_alive() and len(attempts) <= 1


@pytest.mark.parametrize("broken", ["state-file-unparsed", "the-ask-raises"])
def test_a_reading_that_raises_beside_a_starting_program_returns(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, broken: str) -> None:
    """The member: one login's read raised while another's program was starting, and `read_now` never returned."""
    _, logins, _ = _stopped_run(monkeypatch, tmp_path)
    logins["b"].observe((), whole=True)
    quota._own_readings_path().unlink(missing_ok=True)

    async def current_usage(self, env, *, timeout=30):
        if broken == "the-ask-raises" and env.get("CLAUDE_CONFIG_DIR"):
            raise RuntimeError("unexpected")
        return await ask_process([sys.executable, "-c", "import time; time.sleep(3)"], cwd=tmp_path, env={}, lines=({"ask": 1},), answer=lambda line: None, timeout=5)

    monkeypatch.setattr(type(PROVIDERS["claude"]), "current_usage", current_usage)
    if broken == "state-file-unparsed":
        logins["b"].state_path.write_text("{not json")
    for _ in range(3):
        monkeypatch.setattr(usage_asks, "ASK_AGAIN_SECONDS", 0)
        worker = threading.Thread(target=usage_asks.read_now, args=([("claude", logins["b"].id), ("claude", None)], {}, SwitchPolicy()), daemon=True)
        worker.start()
        worker.join(20)
        assert not worker.is_alive()
