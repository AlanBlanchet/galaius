"""A turn one of his logins refuses goes on on his next one, same program first, and its conversation says so in one line (owner
2026-12-09 « there must be no ways to not be able to use the subscriptions »). One row per refusal: a login refused before the
turn and in the middle of it, a usage limit, the program switched off, a start passed over a login at his stop, his pick first."""

from pathlib import Path
from uuid import uuid4

import pytest
from galaius_core import SubscriptionCap, SubscriptionLimits
from galaius_core.identity.subscriptions import LoginIdentity

from galaius.agents import agent_queue, registry as reg, run as run_module
from galaius.agents.limits import quota, walk
from galaius.agents.limits.subscriptions import RunSubscription, Subscription, SubscriptionCapped
from galaius.agents.providers import ClaudeCodeProvider
from tests.agents.limits.test_resume_swap import _Claude, _hold, _resume, _stopped_run
from tests.support.agents import use_policy

LOST = "Failed to authenticate: OAuth session expired and could not be refreshed"


def _lines(run_id: str = "r1") -> list[str]:
    """The hand-over lines its conversation holds."""
    return [event.text for event in reg.read_events(run_id) if event.kind == "message" and event.from_run == reg.HANDOVER_SENDER]


def _named(logins: dict[str, Subscription]) -> None:
    for name, login in logins.items():
        login.identify(LoginIdentity(account=f"{name}@example.org", login=f"{ord(name):016x}"))


def test_a_login_refused_before_the_turn_goes_on_on_his_other_login_and_says_so(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _, logins, _ = _stopped_run(monkeypatch, tmp_path)
    _named(logins)
    quota.pause_login("claude", "login_lost", subscription=logins["a"].id, said=LOST)
    _, login = _resume()
    assert login == logins["b"].id
    assert _lines() == ["Claude (a@example.org) refusé : connexion expirée — suite sur Claude (b@example.org)"]


def test_a_usage_limit_goes_on_on_his_other_login_and_says_so(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _, logins, _ = _stopped_run(monkeypatch, tmp_path)
    _named(logins)
    _hold("window", logins["a"])
    _, login = _resume()
    assert login == logins["b"].id
    assert _lines() == ["Claude (a@example.org) refusé : limite d’usage atteinte — suite sur Claude (b@example.org)"]


def test_a_turn_staying_on_its_login_writes_no_line(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _, logins, _ = _stopped_run(monkeypatch, tmp_path)
    _, login = _resume()
    assert login == logins["a"].id and _lines() == []


def test_a_login_refused_in_the_middle_of_the_turn_is_asked_of_his_other_login_at_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """His message reaches login `a`, whose vendor refuses it (« OAuth session expired »): the same message is sent again at once on `b`,
    answered there, never a « no answer » under it nor a 5 s retry on the dead login."""
    provider, logins, _ = _stopped_run(monkeypatch, tmp_path)
    _named(logins)
    dead = str(logins["a"].folder)
    provider.script = (
        "import json,os,sys\n"
        f"if os.environ.get('CLAUDE_CONFIG_DIR','') == {dead!r}:\n"
        f"    print(json.dumps({{'type':'result','is_error':True,'session_id':'vendor','result':{LOST!r}}})); sys.exit(1)\n"
        "print(json.dumps({'type':'assistant','session_id':'vendor','message':{'content':[{'type':'text','text':'answered'}]}}))\n"
        "print(json.dumps({'type':'result','is_error':False,'session_id':'vendor'}))\n")
    monkeypatch.setattr(type(provider), "cut_words", ClaudeCodeProvider.cut_words)   # Claude's own words for a refused login
    _resume()
    for _ in range(3):   # the item sent again goes to the dispatcher in-process (`setup_queue`)
        if reg.get_run("r1").subscription_id == logins["b"].id:
            break
        agent_queue.dispatch("r1")
    run = reg.get_run("r1")
    assert run.subscription_id == logins["b"].id, f"stayed on {run.subscription_id}, status {run.status}"
    assert quota.login_pause("claude", subscription=logins["a"].id) is not None
    [item] = [one for one in agent_queue.items("r1") if one.state == "replied"]
    assert (item.fallbacks, item.attempts) == (1, 0), "sent again at once as a refusal, never retried on the dead login after a pause"
    assert provider.messages[-1] == "go on" and _lines() == ["Claude (a@example.org) refusé : connexion expirée — suite sur Claude (b@example.org)"]


def test_its_program_switched_off_hands_the_conversation_to_another_program(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Codex `program_off` as his workspace switch says it: the run's own program walks none of its units, the next program of the
    table takes the turn, and the line says « programme désactivé »."""
    from galaius.agents import messaging

    class _Other(_Claude):
        name = "other"

    provider, logins, _ = _stopped_run(monkeypatch, tmp_path)
    other = _Other()
    monkeypatch.setattr(walk, "PROVIDERS", {"claude": provider, "other": other})
    monkeypatch.setattr(other, "available", lambda: True, raising=False)
    use_policy(monkeypatch, messaging, run_module, agents={"tester": "rule"}, reasoning={"tester": "medium"}, providers={"claude": False, "other": True})
    monkeypatch.setattr(run_module, "rank_candidates", lambda rule, env, *, providers, weights="", role=None, among=None, effort=None: tuple(
        reg.LaunchCandidate(provider=one.name, model=f"{one.name}-model", rank=index) for index, one in enumerate(providers)))
    run = reg.get_run("r1").model_copy(update={"agent": "tester", "kind": "process"})
    step = walk.of_run(run, run_module.load_policy().for_launch("tester")[0], {})
    assert step is not None and step.unit.provider == "other" and step.off
    assert walk.left_why(run, step) == "program_off"
    assert walk.handover_line(run, "program_off", "other", None).endswith("programme désactivé — suite sur Other (ce PC)")


def test_a_start_passing_over_his_login_at_his_stop_runs_on_this_pcs_own_login_of_the_same_program(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The tester's jump to Codex: his one Claude subscription offered sat at a cap he set; this PC's own Claude login (another account)
    answers, so the start stays on Claude. The same account behind both: his stop holds, the own login is no way round it."""
    provider, logins, _ = _stopped_run(monkeypatch, tmp_path)
    capped = RunSubscription(subscription_id=logins["a"].id, limits=SubscriptionLimits(weekly_percent=50))
    cap = SubscriptionCap(window="weekly", cap_percent=50, used_percent=60.0, at_cap="finish")

    def check(self: RunSubscription) -> None:
        if self.subscription_id == logins["a"].id:
            raise SubscriptionCapped(cap)
    monkeypatch.setattr(RunSubscription, "check", check)
    quota.note_login("claude", "1" * 16, subscription=logins["a"].id)
    quota.note_login("claude", "2" * 16)
    assert run_module._own_login_takes(provider, "fable-fixture", [capped])
    quota.note_login("claude", "1" * 16)   # this PC's own login is that same account
    assert not run_module._own_login_takes(provider, "fable-fixture", [capped])


def test_his_pick_goes_first_then_his_others_of_its_program_before_any_other_program() -> None:
    first, second, third = uuid4(), uuid4(), uuid4()
    options = {"codex": [RunSubscription(subscription_id=third, limits=SubscriptionLimits())],
               "claude": [RunSubscription(subscription_id=first, limits=SubscriptionLimits()), RunSubscription(subscription_id=second, limits=SubscriptionLimits())]}
    table = (reg.LaunchCandidate(provider="codex", model="x", rank=0), reg.LaunchCandidate(provider="claude", model="y", rank=1))
    rows, logins = walk.start_order(table, options, picked=second)
    assert [row.provider for row in rows] == ["claude", "codex"]
    assert [option.subscription_id for option in logins["claude"]] == [second, first]
    assert walk.start_order(table, options) == (table, {name: list(value) for name, value in options.items()})

