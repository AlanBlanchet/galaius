"""The PC's own loop (`MachineAgents.resume_paused`: schedule, claim, resume, the dispatcher's turn) on the stand-in vendor
(`tests/agents/limits/walking/standin_vendor.py`): a run cut in the middle of its work by a refusal that came after the launch's own probe
window comes back with NO hand, on the table's next unit, the turn a real subprocess. The runner's service loop that calls
`resume_paused` on a timer is not run here (its own tests); everything it calls is."""

import asyncio
import json
import os
import time
from pathlib import Path

import pytest

from galaius.agents import agent_queue, registry as reg
from galaius.agents.limits import quota
from galaius.agents import run as run_module
from galaius.agents.limits import walk
from galaius.agents.providers import CodexProvider
from galaius.agents.run import run_agent
from tests.agents.limits.walking.test_walk_living import _Standin, _out, standin   # noqa: F401 — the fixture
from tests.machine.test_machine_agents import _agents, base   # noqa: F401 — the fixture
from tests.support.agents import install_provider, read_usage, use_policy


async def _cut_midwork(standin_fixture, monkeypatch: pytest.MonkeyPatch, cause: str) -> tuple[str, Path]:
    plan, asked, tmp_path = standin_fixture
    plan(**_out(cause, 1))
    monkeypatch.setenv("STANDIN_WORK", "1")
    monkeypatch.setenv("STANDIN_DELAY", "1.2")   # past the launch's probe window (0.5 s): the run is committed to model-a when it is refused
    handle = await run_agent(None, "go", agent="tester", cwd=str(tmp_path), quota_window=0.5)
    await handle.wait()
    monkeypatch.delenv("STANDIN_DELAY")
    run = reg.get_run(handle.run_id)
    assert run.model == "model-a" and run.status == "failed", f"asked {asked()}, ended {run.status} on {run.model}"
    return run.run_id, tmp_path


@pytest.mark.parametrize("cause", ["overloaded", "pool"])
async def test_a_run_cut_mid_work_by_a_refusal_comes_back_on_the_next_model_with_no_hand(standin, base: Path, monkeypatch: pytest.MonkeyPatch, cause: str) -> None:
    plan, asked, tmp_path = standin
    reg.cut_resume_since(now=0.0)
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)
    run_id, _ = await _cut_midwork(standin, monkeypatch, cause)
    assert reg.cut_cause(reg.get_run(run_id)) in {"overloaded", "usage_limit"}
    agents = _agents(base, tmp_path)
    resumed = await agents.resume_paused()       # the PC's own pass: nothing sent by a person
    assert resumed == [run_id], f"the PC did not resume the cut run: {resumed}"
    await asyncio.to_thread(agent_queue.dispatch, run_id)   # its dispatcher takes the resume
    run = reg.get_run(run_id)
    assert (run.status, run.model) == ("done", "model-b"), f"asked {asked()}, ended {run.status} on {run.model}"
    assert [turn for turn in asked()][:2] == ["model-a", "model-b"], "the shut model is never asked again"
    assert quota.shut("claude", "model-a") is not None


async def test_a_run_cut_mid_work_on_every_model_of_its_login_waits_for_the_reopening_and_says_so(standin, base: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing of the table can run on the one login (its whole window shut): no resume is made into it, the run's record names the cut and
    when its resume comes (the named reset), never a loop of turns."""
    plan, asked, tmp_path = standin
    reg.cut_resume_since(now=0.0)
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)
    plan(**_out("week", 1))
    monkeypatch.setenv("STANDIN_WORK", "1")
    monkeypatch.setenv("STANDIN_DELAY", "1.2")
    handle = await run_agent(None, "go", agent="tester", cwd=str(tmp_path), quota_window=0.5)
    await handle.wait()
    monkeypatch.delenv("STANDIN_DELAY")
    run_id = handle.run_id
    owed = reg.schedule_resumes()
    [(_, cut)] = [item for item in owed if item[0].run_id == run_id]
    assert cut.cause == "usage_limit" and cut.at is not None and cut.at > reg.get_run(run_id).finished_at + 3600, "the resume is due at the named reset"
    assert await _agents(base, tmp_path).resume_paused() == [], "nothing is asked of a login whose window is shut"
    assert asked() == ["model-a"], f"the shut login was asked again: {asked()}"


async def test_member_3_claude_shut_on_every_login_the_conversation_is_continued_by_another_program_on_the_stand_in(standin, monkeypatch: pytest.MonkeyPatch) -> None:
    """Member 3 (owner 2026-11-20 « any form of usage »): the run's program refuses every model with its login's whole window; another signed-in
    program is in the table: his message to the run is answered by a successor run there, a real subprocess, with no hand."""
    from galaius.agents import messaging
    from galaius.agents.limits import walk
    from galaius.agents.run import run_agent as launch
    from tests.support.agents import install_provider, use_policy
    from tests.agents.limits.walking.test_walk_living import _Standin, _continue
    from galaius.agents import run as run_module

    class _OtherStandin(_Standin):
        name = "other"

    plan, asked, tmp_path = standin
    other = _OtherStandin()
    install_provider(monkeypatch, other)
    monkeypatch.setattr(walk, "PROVIDERS", {"claude": walk.PROVIDERS["claude"], "other": other})
    use_policy(monkeypatch, messaging, run_module, agents={"tester": "queue-model"}, reasoning={"tester": "medium"}, providers={"claude": True, "other": True})
    rows = (("claude", "model-a"), ("claude", "model-b"), ("other", "model-c"))
    monkeypatch.setattr(run_module, "rank_candidates", lambda rule, env, *, providers, weights="", role=None, among=None, effort=None: tuple(
        reg.LaunchCandidate(provider=provider, model=model, rank=index) for index, (provider, model) in enumerate(rows) if provider in {one.name for one in providers}))
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)
    shut = {str(turn): "week" for turn in range(2, 30)}   # every Claude model, from its second turn on, hits the login's window
    plan(model_a=shut, model_b=shut)
    first = await launch(walk.PROVIDERS["claude"], "go", agent="tester", cwd=str(tmp_path), quota_window=0.5)
    await first.wait()
    run = reg.get_run(first.run_id)
    assert (run.provider, run.model, run.status) == ("claude", "model-a", "done")
    state = await asyncio.to_thread(_continue, run.run_id, "operator")   # his message: refused by the login's window, then handed on
    assert state.successor is not None or reg.get_run(run.run_id).successor is not None, f"asked {asked()}, run {state.status}: no successor took the conversation"
    successor = reg.get_run(reg.get_run(run.run_id).successor)
    assert successor.provider == "other", f"continued on {successor.provider}"
    assert successor.model == "model-c" and "model-c" in asked(), f"asked {asked()}"


async def test_member_6_a_lent_run_steps_down_models_of_its_one_program_on_the_stand_in_and_is_never_handed_on(standin, monkeypatch: pytest.MonkeyPatch) -> None:
    """Member 6: a run lent to a member (it runs on none of this PC's logins). Its model is refused, a lower row of its own program answers; another
    program is in the table and open, yet the lent run is never handed on to it, and its login never moves."""
    from galaius.agents import messaging, run as run_module
    from galaius.agents.limits import walk
    from galaius.agents.limits.subscriptions import RunSubscription
    from galaius.agents.run import run_agent as launch
    from tests.agents.limits.walking.test_walk_living import _Standin, _continue
    from tests.support.agents import install_provider, use_policy

    class _OtherStandin(_Standin):
        name = "other"

    plan, asked, tmp_path = standin
    other = _OtherStandin()
    install_provider(monkeypatch, other)
    monkeypatch.setattr(walk, "PROVIDERS", {"claude": walk.PROVIDERS["claude"], "other": other})
    use_policy(monkeypatch, messaging, run_module, agents={"tester": "queue-model"}, reasoning={"tester": "medium"}, providers={"claude": True, "other": True})
    rows = (("claude", "model-a"), ("other", "model-c"), ("claude", "model-b"))   # the other program sits between the two Claude rows
    monkeypatch.setattr(run_module, "rank_candidates", lambda rule, env, *, providers, weights="", role=None, among=None, effort=None: tuple(
        reg.LaunchCandidate(provider=provider, model=model, rank=index) for index, (provider, model) in enumerate(rows) if provider in {one.name for one in providers}))
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)
    plan(model_a={str(turn): "pool" for turn in range(2, 30)})
    first = await launch(walk.PROVIDERS["claude"], "go", agent="tester", cwd=str(tmp_path), quota_window=0.5)
    await first.wait()
    reg.save_run(reg.get_run(first.run_id).model_copy(update={"subscription": RunSubscription(lent=True)}))
    state = await asyncio.to_thread(_continue, first.run_id, "operator")
    assert (state.status, state.provider, state.model, state.successor) == ("done", "claude", "model-b", None), f"asked {asked()}"
    assert "model-c" not in asked() and state.subscription is not None and state.subscription.lent


# A subscription is handed only a model it serves, and a model its vendor refuses steps down with no hand (owner 2026-12-09 « there
# must be no ways to not be able to use the subscriptions »; 2026-11-25 « if top models aren't available, we select the ones under it
# until we find one »). RED on 2d85b41e: the walk handed a login a model its own program's list did not name (Codex on ChatGPT, the
# switch from Claude to Codex), a first turn refused for its model after the probe window ended the conversation there (Codex, a
# Claude plan), and Mistral's « Invalid model » read as no refusal at all.
class _Listing(_Standin):
    """A program that lists the models its login is served, as Codex does (`CodexProvider.served_models`, its own cache)."""

    name = "other"
    auth_home_env = ("STANDIN_HOME",)
    MODELS_CACHE = "models_cache.json"

    def served_models(self, environment):
        return CodexProvider.served_models(self, environment)


def _signed_in_with_chatgpt(home: Path, *served: str) -> None:
    """Its login folder as Codex leaves it signed in with ChatGPT: `auth.json`, and the cache of the models that account is served."""
    home.mkdir(parents=True, exist_ok=True)
    (home / "auth.json").write_text(json.dumps({"auth_mode": "chatgpt"}), encoding="utf-8")
    rows = [{"slug": slug, "visibility": "list"} for slug in served] + [{"slug": "hidden-model", "visibility": "hide"}]
    (home / "models_cache.json").write_text(json.dumps({"models": rows}), encoding="utf-8")


def _table(monkeypatch: pytest.MonkeyPatch, rows: tuple[tuple[str, str], ...], *providers) -> None:
    for provider in providers:
        install_provider(monkeypatch, provider)
    monkeypatch.setattr(walk, "PROVIDERS", {**walk.PROVIDERS, **{provider.name: provider for provider in providers}})
    from galaius.agents import messaging
    use_policy(monkeypatch, messaging, run_module, agents={"tester": "queue-model"}, reasoning={"tester": "medium"},
               providers={name: True for name in walk.PROVIDERS})
    monkeypatch.setattr(run_module, "rank_candidates", lambda rule, env, *, providers, weights="", role=None, among=None, effort=None: tuple(
        reg.LaunchCandidate(provider=provider, model=model, rank=index) for index, (provider, model) in enumerate(rows)
        if provider in {one.name for one in providers}))


async def test_codex_on_a_chatgpt_account_starts_on_a_model_its_own_list_names(standin, monkeypatch: pytest.MonkeyPatch) -> None:
    plan, asked, tmp_path = standin
    listing = _Listing()
    _signed_in_with_chatgpt(tmp_path / "codex-home", "model-b")
    monkeypatch.setenv("STANDIN_HOME", str(tmp_path / "codex-home"))
    _table(monkeypatch, (("other", "model-a"), ("other", "model-b")), listing)
    plan()
    handle = await run_agent(listing, "go", agent="tester", cwd=str(tmp_path), quota_window=0.5)
    await handle.wait()
    run = reg.get_run(handle.run_id)
    assert (run.provider, run.model, run.status) == ("other", "model-b", "done"), f"asked {asked()}"
    assert asked() == ["model-b"], f"a model its login's list does not name was asked: {asked()}"
    assert any(entry.reason == "model_capability_unsupported" and "model-b" in (entry.message or "") for entry in run.skipped), run.skipped


async def test_claude_at_its_limit_switches_to_codex_on_a_model_codex_serves(standin, monkeypatch: pytest.MonkeyPatch) -> None:
    """« Claude indisponible …, lancé avec Codex »: the switch lands on the Codex model his ChatGPT account is served, never its top row."""
    plan, asked, tmp_path = standin
    listing = _Listing()
    _signed_in_with_chatgpt(tmp_path / "codex-home", "model-y")
    monkeypatch.setenv("STANDIN_HOME", str(tmp_path / "codex-home"))
    _table(monkeypatch, (("claude", "model-a"), ("other", "model-x"), ("other", "model-y")), listing)
    read_usage(None, provider="other")   # its usage read (10 % of its week), as his PC's usage pass leaves it
    plan(model_a={str(turn): "pool" for turn in range(1, 9)})
    handle = await run_agent(None, "go", agent="tester", cwd=str(tmp_path), quota_window=0.5)
    await handle.wait()
    run = reg.get_run(handle.run_id)
    assert (run.provider, run.model, run.status) == ("other", "model-y", "done"), f"asked {asked()}"
    assert "model-x" not in asked(), f"asked {asked()}"


async def _successor_done(run_id: str, timeout: float = 20.0) -> reg.AgentRun | None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        successor = reg.get_run(run_id).successor
        if successor is not None and (run := reg.get_run(successor)) is not None and run.status not in ("running", "starting"):
            return run
        await asyncio.sleep(0.2)
    return None


@pytest.mark.parametrize("cause", ["codex_model", "plan_model", "invalid_model"],
                         ids=["codex-chatgpt", "claude-plan-lacks-it", "mistral-free-or-student"])
async def test_a_first_turn_whose_model_its_vendor_refuses_late_ends_on_the_next_model_with_no_hand(
        standin, base: Path, monkeypatch: pytest.MonkeyPatch, cause: str) -> None:
    plan, asked, tmp_path = standin
    reg.cut_resume_since(now=0.0)
    plan(model_a={str(turn): cause for turn in range(1, 9)})
    monkeypatch.setenv("STANDIN_DELAY", "3")   # well past the launch's probe window (0.5 s) on a loaded PC too, as Codex's 32 s on 2026-12-09
    handle = await run_agent(None, "go", agent="tester", cwd=str(tmp_path), quota_window=0.5)
    await handle.wait()
    monkeypatch.delenv("STANDIN_DELAY")
    refused = reg.get_run(handle.run_id)
    assert (refused.model, refused.status) == ("model-a", "failed"), f"asked {asked()}"
    assert reg.cut_cause(refused) == "model_refused"
    agents = _agents(base, tmp_path)
    monkeypatch.setattr(type(agents), "launcher_environment_in", lambda self, folder: dict(os.environ))   # the stand-in's plan reaches the relaunch
    assert await agents.resume_paused() == [handle.run_id], "the PC did not take the refused turn on by itself"
    successor = await _successor_done(handle.run_id)
    assert successor is not None and (successor.model, successor.status) == ("model-b", "done"), f"asked {asked()}, successor {successor}"
    assert asked() == ["model-a", "model-b"], f"asked {asked()}"
