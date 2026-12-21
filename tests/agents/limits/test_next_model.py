"""A model out of usage never stops an agent: the next one down takes over (owner 2026-11-20 « We should NEVER stop the user request and
instead use a fallback », 2026-11-25 « if top models aren't available, we select the ones under it until we find one »). 2026-12-21: every
role asking for the top scores had two models, one out for days on both logins, one its account is not served; starts waited nine hours
beside an open model, and each cut run grew several waiting copies of itself."""

import asyncio
import json
import sys
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from galaius.agents import agent_queue, messaging, registry as reg, run as run_module
from galaius.agents.catalog import relations
from galaius.agents.limits import fallback, quota, walk
from galaius.agents.limits.admission import Hold, Paused
from galaius.agents.limits.subscriptions import Subscription
from galaius.agents.run import _clearing, rank_below, rank_candidates, run_agent
from galaius.agents.spawn_line import Spawn, SpawnLine
from galaius.agents.spawn_wait import verdict
from tests.agents.limits.test_agent_subscriptions import _Claude, _Codex
from tests.support.agents import read_usage, register_run, setup_queue, use_policy
from tests.support.models import catalog_of, model

RULE = "aa.intelligence >= 85 and provider ~ claude"
TOP, NEXT, LOW, CODEX, CODEX_LOW = "claude-fable-x", "claude-opus-x", "claude-haiku-x", "gpt-astra-x", "gpt-low-x"
UNSUPPORTED = f"The '{CODEX}' model is not supported when using Codex with a ChatGPT account."


def _resets(days: int = 6) -> str:
    at = datetime.now(UTC) + timedelta(days=days)
    return f"resets {at:%b} {at.day}, {at.hour % 12 or 12}{'am' if at.hour < 12 else 'pm'} (UTC)"


#: The vendor's own line for each way a login refuses (read off this week's runs): one family's pool, the whole week.
SAID = {"pool": lambda: f"You've hit your Fable limit · {_resets()}. Switch to another model to continue.",
        "week": lambda: f"You've hit your weekly limit · {_resets()}"}


def _command(provider, *args, **kwargs):
    """A child that answers, or refuses the models `provider.refuses` names with the vendor's words and dies."""
    if (words := provider.refuses.get(kwargs.get("model"))) is not None:
        return [sys.executable, "-c", f"import json; print(json.dumps({{'type':'result','is_error':True,'result':{words!r}}})); raise SystemExit(1)"]
    return [sys.executable, "-c", provider.script]


class _ClaudeCli(_Claude):
    native_providers = frozenset({"anthropic-x"})
    refuses: dict = {}
    command = _command


class _CodexCli(_Codex):
    native_providers = frozenset({"openai-x"})
    refuses: dict = {}
    command = _command

    async def authenticated(self, env, *, timeout=10):
        return True

    def login(self, env):
        return "account-of-his"


@pytest.fixture
def computer(monkeypatch: pytest.MonkeyPatch, tmp_path):
    """A computer with this PC's own Claude login, his other one (`other`) and a Codex login, a role whose rule only `TOP` and `CODEX`
    clear, and the real ranking over five models."""
    clis = {"claude": _ClaudeCli(), "codex": _CodexCli()}
    for module in ("galaius.agents.providers", "galaius.agents.run", "galaius.agents.limits.walk"):
        monkeypatch.setattr(f"{module}.PROVIDERS", clis)
    monkeypatch.setattr(reg, "PROVIDERS", clis)
    definition = tmp_path / "tester.md"
    definition.write_text("---\nname: tester\n---\nTest.\n", encoding="utf-8")
    monkeypatch.setattr(_Codex, "definition_path", lambda self, agent: definition)
    for cli in (_ClaudeCli, _CodexCli):
        monkeypatch.setattr(cli, "refuses", {})
    use_policy(monkeypatch, agents={"tester": RULE}, reasoning={"tester": "medium"})
    quota.forget()
    other = Subscription.create(uuid4(), "claude")
    (other.folder / ".credentials.json").write_text(json.dumps({"stand-in": "other"}), encoding="utf-8")
    read_usage(other)
    read_usage(None)
    read_usage(None, provider="codex")
    with catalog_of(*(model(id=name, provider=vendor, score=score, input_cost=price, output_cost=price) for name, vendor, score, price in (
            (TOP, "anthropic-x", 95.0, 10.0), (NEXT, "anthropic-x", 80.0, 5.0), (LOW, "anthropic-x", 40.0, 1.0),
            (CODEX, "openai-x", 90.0, 5.0), (CODEX_LOW, "openai-x", 50.0, 1.0)))):
        yield SimpleNamespace(other=other, cwd=str(tmp_path), logins={"own": None, "other": other.id})


async def _start(computer) -> reg.AgentRun:
    handle = await run_agent(None, "go", agent="tester", cwd=computer.cwd, environment={"PATH": "/usr/bin:/bin"})
    await asyncio.wait_for(handle.wait(), timeout=30)
    return reg.get_run(handle.run_id)


@pytest.mark.parametrize(("held", "refuses", "runs", "login", "fell_from"), [
    pytest.param({}, {}, TOP, "own", None, id="nothing-out-the-first-choice"),
    pytest.param({"own": "pool"}, {}, TOP, "other", None, id="its-pool-out-on-one-login-the-same-model-on-the-other"),
    pytest.param({"own": "week"}, {}, TOP, "other", None, id="one-login-shut-the-same-model-on-the-other"),
    pytest.param({"own": "pool", "other": "pool"}, {}, CODEX, "own", TOP, id="its-pool-out-everywhere-the-other-model-clearing-the-rule"),
    pytest.param({"own": "pool", "other": "pool"}, {CODEX: UNSUPPORTED}, NEXT, "own", TOP, id="nothing-clears-the-rule-the-next-one-down"),
    pytest.param({"own": "pool", "other": "week"}, {CODEX: UNSUPPORTED}, NEXT, "own", TOP, id="the-next-one-down-on-the-login-left"),
    pytest.param({"own": "week", "other": "pool"}, {CODEX: UNSUPPORTED}, NEXT, "other", TOP, id="the-next-one-down-on-the-other-login"),
    pytest.param({}, {TOP: "pool", CODEX: UNSUPPORTED}, NEXT, "own", TOP, id="refused-at-the-start-itself"),
    pytest.param({"own": "week", "other": "week"}, {CODEX: UNSUPPORTED}, CODEX_LOW, "own", TOP, id="claude-shut-whole-the-other-program"),
])
async def test_what_a_start_runs_on_by_the_state_of_his_logins(computer, held, refuses, runs, login, fell_from) -> None:
    for name, how in held.items():
        quota.record_refusal("claude", TOP, said=SAID[how](), subscription=computer.logins[name])
    for name, words in refuses.items():
        (_CodexCli if name.startswith("gpt") else _ClaudeCli).refuses[name] = SAID[words]() if words in SAID else words
    run = await _start(computer)
    assert (run.model, run.subscription_id) == (runs, computer.logins[login])
    assert (run.fell_back_from.model if run.fell_back_from else None) == fell_from, "the run says which model a limit kept from it"
    if fell_from:
        assert run.fell_back_from.resets_at is not None


async def test_a_model_its_account_is_not_served_is_asked_once_and_the_start_waits_only_when_every_model_is_shut(computer) -> None:
    _CodexCli.refuses |= {CODEX: UNSUPPORTED, CODEX_LOW: UNSUPPORTED.replace(CODEX, CODEX_LOW)}
    for login in computer.logins.values():
        quota.record_refusal("claude", TOP, said=SAID["pool"](), subscription=login)
    assert (await _start(computer)).model == NEXT
    assert quota.shut("codex", CODEX) is not None and quota.shut("codex", CODEX, usage_only=True) is None, "no quota: the account is not served it"
    again = await _start(computer)
    assert again.model == NEXT and [entry.reason for entry in again.skipped if entry.candidate.model == CODEX] == ["model_capability_unsupported"]
    for login in computer.logins.values():
        quota.record_refusal("claude", NEXT, said=SAID["week"](), subscription=login)
    with pytest.raises(Paused):   # `CODEX_LOW`, never asked before, is asked here
        await _start(computer)
    known = {run.run_id for run in reg.list_runs()}
    with pytest.raises(Paused):
        await _start(computer)
    assert {run.run_id for run in reg.list_runs()} == known, "nothing asked again: the start waits"


def test_the_rows_under_a_rule_keep_its_walls_and_never_widen_what_it_clears(computer) -> None:
    clis = [_ClaudeCli(), _CodexCli()]
    below = lambda rule: [row.model for row in rank_below(rule, {}, providers=clis, above=rank_candidates(rule, {}, providers=clis))]  # noqa: E731
    assert below(RULE) == [NEXT, LOW, CODEX_LOW], "the preferred program's rows first, best score first"
    assert below("aa.intelligence >= 85 and provider = codex") == [CODEX_LOW]
    assert below("aa.intelligence >= 85 and price.in <= 5") == [NEXT, CODEX_LOW, LOW], "a price cap stays a wall"
    assert below("cap.vlm and price.in < 5") == [] == below(NEXT), "no quality floor: nothing under it"
    alone = [_ClaudeCli()]   # the one model clearing the rule is of a program this computer has not: the next ones down, still
    assert [row.model for row in rank_below("aa.intelligence >= 85 and price.in <= 5", {}, providers=alone)] == [NEXT, LOW]
    assert rank_below("aa.intelligence > 999", {}, providers=clis) == (), "no model at all clears it: a mistake in the rule, refused"
    top = rank_candidates(RULE, {}, providers=clis)
    assert [row.model for row in top] == [TOP, CODEX]
    with pytest.raises(run_module.ModelUnavailable):   # an agent's --model names a model its role's rule clears, never one under it
        _clearing(rank_candidates(LOW, {}, providers=clis), top, agent="tester", asked=LOW)


def test_a_hold_an_older_galaius_took_for_one_familys_pool_holds_no_other_model(computer) -> None:
    quota.pause_login("claude", "usage_limit", said=SAID["pool"](), until=time.time() + 86400)
    assert quota.login_pause("claude") is None and quota.shut("claude", NEXT) is None
    quota.pause_login("claude", "usage_limit", said=SAID["week"](), until=time.time() + 86400)
    assert quota.login_pause("claude") is not None


@pytest.fixture
def line(monkeypatch: pytest.MonkeyPatch) -> SpawnLine:
    """This PC's line, a start in it held by a login's limit; no waiter process."""
    here = SpawnLine(limit=6, waiting_flag_minutes=5, waiting_gap_seconds=60, memory=None)
    monkeypatch.setattr(SpawnLine, "here", classmethod(lambda cls: here))
    monkeypatch.setattr(SpawnLine, "_hold", lambda self, run_id, spawn, asker: None)
    return here


@pytest.mark.parametrize(("said", "goes"), [("pool", True), ("week", False)])
@pytest.mark.parametrize("role", ["tester", "deployer"])
def test_a_start_already_paused_goes_on_once_its_login_answers_another_model(line, monkeypatch: pytest.MonkeyPatch, said: str, goes: bool, role: str) -> None:
    """The deploy owner waited nine hours, paused by an older galaius for one family's pool, while the same login ran another model."""
    until = time.time() + 86400
    quota.pause_login("claude", "usage_limit", said=SAID[said](), until=until)
    held = Hold(cause=quota.Pause(reason="usage_limit", at=time.time(), until=until, said=SAID[said]()), provider="claude")
    paused = line._defer(str(uuid4()), Spawn(task="go", cwd=".", agent=role), (held,), asker=None).run_id
    state = lambda: verdict(reg.shared_state_seen("spawn-line"), None, paused, now=time.time(), since=time.time())  # noqa: E731
    assert state() == "sleep"
    assert line.let_through() == ([paused] if goes else [])
    assert state() == ("wake" if goes else "sleep")
    turn = line._turn(paused)
    assert turn == "wait" if not goes else turn.state == "starting"


def _held_runner(started: list[str]):
    async def runner(provider, task, **kwargs):
        """A start whose tried candidate the vendor refused: its dead child is on record, then every login is held."""
        started.append(kwargs["run_id"])
        reg.register(run_id=kwargs["run_id"], pid=999998, provider="codex", name="tester", task=task, agent="tester")
        quota.record_refusal("claude", "queue-model", said=SAID["week"]())
        raise Paused((Hold.usage("claude", None),))
    return runner


async def test_a_start_held_after_a_refused_try_leaves_no_run_to_resume(line, tmp_path) -> None:
    reg.cut_resume_since(now=0.0)
    register_run("r1", pid=999999, agent="tester")
    waiting = await line.relaunch(reg.get_run("r1"), _held_runner(started := []))
    assert started == [waiting] and reg.in_line(waiting) and reg.get_run(waiting) is None
    assert reg.schedule_resumes() == [] or waiting not in {run.run_id for run, _ in reg.schedule_resumes()}
    register_run(waiting, pid=999998, agent="tester")   # the record an older galaius left there
    assert reg.cut_resume(reg.get_run(waiting)) is None, "its place in line starts it, never a resume beside it"


async def test_one_cut_run_has_one_successor_however_many_messages_reach_it(line, monkeypatch: pytest.MonkeyPatch) -> None:
    """Three messages to one cut run made three copies of it; each now reaches the one that waits, and none reads « replied » before
    its turn ran."""
    setup_queue(monkeypatch)
    register_run("boss", agent="tester")
    started: list[str] = []
    monkeypatch.setattr(run_module, "run_agent", _held_runner(started))
    monkeypatch.setattr(walk, "open_for", lambda run, now=None: walk.Step(walk.Unit("other", "m", None), None, ()))
    for text, sender in (("first", "boss"), ("second", "session:abc"), ("third", "boss")):
        assert messaging.deliver_message("r1", text, sender=sender).state == "queued"
        await asyncio.to_thread(agent_queue.dispatch, "r1")
    assert len(started) == 1 and reg.get_run("r1").successor == started[0]
    [place] = [place for place in line._places_seen() if place.spawn is not None]
    assert place.run_id == started[0] and all(text in place.spawn.task for text in ("first", "second", "third"))
    states = lambda: [item.state for item in agent_queue.items("r1")]  # noqa: E731
    assert states() == ["handed"] * 3 and agent_queue.revive_orphans() == [] and states() == ["handed"] * 3, "still owed while it waits"
    register_run(started[0], agent="tester")   # its turn came: at work, its model not heard yet
    agent_queue.revive_orphans()
    assert states() == ["handed"] * 3
    reg.raw_events_path(started[0]).write_text(json.dumps({"type": "assistant", "message": {"model": NEXT, "content": [{"type": "text", "text": "on it"}]}}) + "\n", encoding="utf-8")
    agent_queue.revive_orphans()
    assert states() == ["replied"] * 3


async def test_of_several_starts_an_older_galaius_left_for_one_job_one_goes(line) -> None:
    """Two starts took over from two copies of one cut run: the one its record names goes, the other leaves the line; a third whose
    job's successor ended goes, nobody else doing it."""
    ids = {name: str(uuid4()) for name in ("cut", "copy", "ended", "after")}
    for name in ids:
        run = register_run(ids[name], pid=999999, agent="tester").model_copy(update={"status": "failed", "finished_at": time.time()})
        reg.save_run(run.model_copy(update={"relaunched_from": reg.Relaunch.of(reg.get_run(ids["cut"]))}) if name == "copy" else run)
    over = Hold(cause=quota.Pause(reason="usage_limit", at=time.time(), until=time.time() + 60), provider="claude")   # its login answers again
    waits = {name: line._defer(str(uuid4()), Spawn.relaunching(reg.get_run(ids[name])), (over,), asker=None).run_id for name in ("cut", "copy", "after")}
    for before, taker in ((ids["cut"], waits["cut"]), (ids["copy"], waits["copy"]), (ids["after"], ids["ended"])):
        assert relations.succeed(before, taker)
    assert line._turn(waits["copy"]) == "gone" and not reg.in_line(waits["copy"])
    assert line._turn(waits["cut"]).state == "starting"
    assert line._turn(waits["after"]).state == "starting"


async def test_a_message_whose_carrier_never_ran_is_owed_again(line, monkeypatch: pytest.MonkeyPatch) -> None:
    setup_queue(monkeypatch)
    monkeypatch.setattr(run_module, "run_agent", _held_runner(started := []))
    monkeypatch.setattr(walk, "open_for", lambda run, now=None: walk.Step(walk.Unit("other", "m", None), None, ()))
    messaging.deliver_message("r1", "go on", sender="operator")
    await asyncio.to_thread(agent_queue.dispatch, "r1")
    assert line.cancel(started[0]) == started[0] and not relations.exists(started[0])
    agent_queue.revive_orphans()
    [item] = agent_queue.items("r1")
    assert item.state == "pending" and item.fallbacks == 1
    await asyncio.to_thread(agent_queue.dispatch, "r1")
    assert len(started) == 2 and reg.get_run("r1").successor == started[1], "a successor taken out of the line is none: one more carries it"


async def test_a_message_joins_a_successor_already_at_work(line, monkeypatch: pytest.MonkeyPatch) -> None:
    setup_queue(monkeypatch)
    register_run("boss", agent="tester")
    messaging.deliver_message("r1", "go on", sender="boss")   # queued before the hand-off
    register_run(taker := str(uuid4()), agent="tester", provider="queue-fake", provider_session_id="its-own")
    assert relations.succeed("r1", taker)
    monkeypatch.setattr(fallback, "hand_on", lambda *_: pytest.fail("one more copy"))
    await asyncio.to_thread(agent_queue.dispatch, "r1")
    assert [(item.state, item.error) for item in agent_queue.items("r1")] == [("handed", f"carried by run {taker[:8]}, which took over")]
    [sent] = agent_queue.items(taker)
    assert sent.sender == "boss" and "go on" in reg.message_for(taker, sent.message_id).text
    agent_queue.mark(taker, sent.id, "replied")
    agent_queue.revive_orphans()
    assert [item.state for item in agent_queue.items("r1")] == ["replied"]
