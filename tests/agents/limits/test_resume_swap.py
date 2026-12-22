"""A resumed conversation never waits or refuses while a login or a model of his still has usage: it moves to his other
subscription login (the session carried, the same model), else to the next ranked model on its own login; a line that is no
quota (unknown model, a full context) holds nothing (owner 2026-11-20 « The harness should never dissalow if i have any form
of usage »)."""

import sys
import time
from types import SimpleNamespace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from galaius_core import SubscriptionLimits

from galaius.agents import agent_queue, messaging, registry as reg, run as run_module

from galaius.agents.limits import walk
from galaius.agents.limits import fallback, quota
from galaius.agents.limits.subscriptions import RunSubscription, Subscription
from galaius.agents.providers import PROVIDERS
from galaius.agents.transport.events import RunCut
from galaius.usage_dialects import CountedTokens
from tests.support.agents import QueueProvider, read_usage, register_run, setup_queue, use_policy

FABLE_POOL = "You've reached your Fable limit. Switch to another model."
WEEK = "You've hit your weekly limit · resets {at} (UTC)"


class _Claude(QueueProvider):
    """A resumable Claude-named CLI keeping each session in `<login folder>/<session>.jsonl`, the model it was asked for printed."""

    name = "claude"
    auth_home_env = ("CLAUDE_CONFIG_DIR",)

    def __init__(self) -> None:
        super().__init__("import json,os; print(json.dumps({'type':'assistant','session_id':'vendor','message':{'content':[{'type':'text','text':os.environ.get('CLAUDE_CONFIG_DIR','')}]}})); "
                         "print(json.dumps({'type':'result','is_error':False,'session_id':'vendor'}))")
        self.models: list[str | None] = []

    def resume_command(self, session_id, message, **kwargs):
        self.models.append(kwargs.get("model"))
        return super().resume_command(session_id, message, **kwargs)

    def session_files(self, home: Path, cwd: Path, session: str) -> tuple[Path, ...]:
        return (home / f"{session}.jsonl",)


def _week_line() -> str:
    reset = datetime.now(UTC) + timedelta(days=2)
    return WEEK.format(at=f"{reset:%b} {reset.day}, {reset.hour % 12 or 12}{'am' if reset.hour < 12 else 'pm'}")


def _stopped_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, model: str = "fable-fixture") -> tuple[_Claude, dict[str, Subscription], str]:
    """Run `r1` stopped on login `a`, its session held there; `b` is his other login; two models ranked, the first the run's own."""
    provider = setup_queue(monkeypatch, _Claude())
    monkeypatch.setattr(run_module, "rank_candidates", lambda rule, env, *, providers, weights="", role=None, among=None, effort=None: (
        reg.LaunchCandidate(provider="claude", model="fable-fixture", rank=0), reg.LaunchCandidate(provider="claude", model="lower-model", rank=1)))

    monkeypatch.setattr(run_module, "resolve_model", lambda model, env, *, provider, weights="": ({}, model))
    logins = {"a": Subscription.create(uuid4(), "claude"), "b": Subscription.create(uuid4(), "claude")}
    monkeypatch.setitem(PROVIDERS, "claude", provider)
    session = "vendor"
    for name, login in logins.items():
        (login.folder / ".credentials.json").write_text('{"token": "%s"}' % name, encoding="utf-8")
    (logins["a"].folder / f"{session}.jsonl").write_text('{"type":"user","message":"go"}\n', encoding="utf-8")
    for one in (*logins.values(), None):
        read_usage(one)   # his logins read well under every share: each one the walk may take
    run = reg.get_run("r1")
    assert run is not None
    reg.save_run(run.model_copy(update={"status": "done", "finished_at": time.time(), "model": model, "cwd": str(tmp_path), "provider_session_id": session,
                                        "subscription": RunSubscription(subscription_id=logins["a"].id, limits=SubscriptionLimits())}))
    return provider, logins, session


#: This PC's own login as a hold target (`id` None: no subscription): another rung of the walk, open unless a row shuts it too.
OWN = SimpleNamespace(id=None)


def _hold(kind: str, login: Subscription | SimpleNamespace) -> None:
    if kind == "overload":   # the vendor's API overloaded twice in a row for the model on this login (`registry._remember_vendor_refusal`)
        quota.record_refusal("claude", "fable-fixture", subscription=login.id, bench=600.0)
    elif kind == "pool" or (kind == "stop" and login.id is None):   # the own login keeps no pool reading of its stop: only the refusal
        quota.record_refusal("claude", "fable-fixture", said=FABLE_POOL, subscription=login.id)
    elif kind == "stop":
        login.observe_pools((quota.ModelPool(pool="fable", used_percent=97, resets_at=datetime.now(UTC) + timedelta(days=2), observed_at=datetime.now(UTC)),))
    else:   # the login's own window
        quota.record_refusal("claude", "lower-model", said=_week_line(), subscription=login.id)


def _resume() -> tuple[str | None, object]:
    messaging.deliver_message("r1", "go on", sender="operator")
    agent_queue.dispatch("r1")
    return reg.get_run("r1").model, reg.get_run("r1").subscription_id


@pytest.mark.parametrize(("held_by", "shut_on", "runs_on", "model"), [
    ("pool", ("a",), "b", "fable-fixture"),        # (a) Fable refused on his first login, his second open: the same model on the second, the session carried
    ("stop", ("a",), "b", "fable-fixture"),        # (a) the pool read at his stop, no refusal yet
    ("window", ("a",), "b", "fable-fixture"),      # (b) the first login's whole usage window shut: his second takes it, a login-wide hold is no wait
    ("pool", ("a", "b", "own"), "a", "lower-model"),      # (c) the Fable pool shut on every login: the next ranked model on its own login, never a wait for the pool's reset
    ("stop", ("a", "b", "own"), "a", "lower-model"),
    ("overload", ("a",), "a", "lower-model"),      # (e) overloaded on his first login: the vendor's API is overloaded for the model whoever asks, the next row takes it
    ("overload", ("a", "b", "own"), "a", "lower-model"),   # (f) overloaded on every login: the next ranked model, never a wait
    ("pool", ("a", "b"), None, "fable-fixture"),   # (d) shut on both subscription logins, open on the PC's own: the same model there, the session carried
])
def test_a_resumed_conversation_goes_to_his_other_login_else_to_the_next_ranked_model(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                                                    held_by: str, shut_on: tuple[str, ...], runs_on: str, model: str) -> None:
    provider, logins, session = _stopped_run(monkeypatch, tmp_path)
    for name in shut_on:
        _hold(held_by, {**logins, "own": OWN}[name])
    if held_by == "window":
        assert quota.login_pause("claude", subscription=logins["a"].id) is not None
    resumed_model, login = _resume()
    assert (login, resumed_model) == (logins[runs_on].id if runs_on in logins else None, model)
    assert provider.messages == ["go on"]
    if runs_on == "b":
        assert (logins["b"].folder / f"{session}.jsonl").is_file(), "its session was carried to the login that took the turn"
        assert reg.get_run("r1").subscription_id == logins["b"].id


@pytest.mark.parametrize("sender", ["operator", reg.CUT_RESUME_SENDER])   # his message; the automatic resume of a cut run
def test_with_one_provider_and_every_login_overloaded_a_resume_takes_the_lower_model_and_the_bench_stands(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, sender: str) -> None:
    """No other login and no other provider can take the turn, so a resume (his message, a « Continuer »; the automatic one) forgets this login's notes (`AgentRun.prepare_continue`).
    An overload bench is the vendor's, never the login's: it stands, so the resume starts at once on the lower model, never on the overloaded one again.
    The rest of the file leaves another provider installed on this PC, which hid it."""
    provider, logins, _ = _stopped_run(monkeypatch, tmp_path)
    monkeypatch.setattr(walk, "PROVIDERS", {"claude": provider})   # the one provider installed, as on a clean runner
    for login in (*logins.values(), OWN):
        _hold("overload", login)
    messaging.deliver_message("r1", "go on", sender=sender)
    agent_queue.dispatch("r1")
    assert (reg.get_run("r1").subscription_id, reg.get_run("r1").model) == (logins["a"].id, "lower-model")
    for held in (logins["a"].id, logins["b"].id, None):
        assert quota.blocked_until("claude", "fable-fixture", subscription=held) is not None, "forgetting the login did not end the vendor's overload"


@pytest.mark.parametrize("line", [
    "There's an issue with the selected model (claude-nonexistent-9). It may not exist or you may not have access to it.",
    "Prompt is too long",
    "Prompt is too long · automatic compaction failed: context window exceeded",
])
def test_an_unrecognised_model_or_a_full_context_holds_no_login_and_benches_no_model(line: str) -> None:
    kind = quota.classify(line)
    assert kind in {None, "context_exhausted", "model_capability_unsupported"}
    quota.remember(kind, "claude", "fable-fixture", login="", said=line) if kind is not None else None
    assert quota.blocked_until("claude", "fable-fixture") is None and quota.login_pause("claude") is None
    assert quota.shut("claude", "fable-fixture") is None


def test_every_part_of_a_logins_usage_is_one_record_in_one_file() -> None:
    """The blocks, the pauses and the lift of one login are read from and written to ONE typed record (`LoginUsage`)."""
    login = uuid4()
    quota.record_refusal("claude", "fable-fixture", said=FABLE_POOL, subscription=login)
    quota.record_refusal("claude", "lower-model", said=_week_line(), subscription=login)
    record = quota._read(time.time())[f"claude#{login}"]
    assert set(record.blocks) == {"~fable", "lower-model"}   # one key per (login, pool): the Fable pool is not noted again under a model id
    assert record.blocks["~fable"].window == "seven_day_overage_included"
    assert record.pauses["usage_limit"].until is not None
    assert sorted(path.name for path in quota._path().parent.glob("quota-*.json")) == ["quota-usage.json"]


@pytest.mark.parametrize(("other_open", "at_once"), [(True, True), (False, False)])
def test_a_turn_cut_by_one_logins_window_resumes_at_once_on_his_other_login_else_at_the_reopening(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                                                                 other_open: bool, at_once: bool) -> None:
    """The account's own window (not a model pool) shut the run's login: with another login open its automatic resume is due now, never
    at the reset the refusal named (owner 2026-11-20: never stop the request, use the fallback)."""
    provider, logins, _ = _stopped_run(monkeypatch, tmp_path)
    monkeypatch.setattr(walk, "PROVIDERS", {"claude": provider})   # no other provider installed here: only the login rung
    line = _week_line()
    for name in ("a", *(() if other_open else ("b", "own"))):
        quota.record_refusal("claude", "fable-fixture", said=line, subscription=({**logins, "own": OWN}[name]).id)
    run = reg.get_run("r1")
    digest = reg.StreamDigest(source="x", ending="error", ending_text=line, cut=RunCut.usage_limit, usage=CountedTokens())
    failed = run.model_copy(update={"status": "failed", "finished_at": time.time(), "stream_digest": digest})
    due = reg.limit_resume_at(failed)
    assert due is not None and (due == failed.finished_at) is at_once


class _Other(QueueProvider):
    """Another installed CLI, one that can resume: the provider a conversation moves to."""

    name = "other"


def _table_with_other(monkeypatch: pytest.MonkeyPatch) -> None:
    """The role's table over every program asked: Claude's two rows, then the other program's one (the union the real ranking gives)."""
    def rank(rule, env, *, providers, weights="", role=None, among=None, effort=None):
        rows = [("claude", "fable-fixture"), ("claude", "lower-model"), ("other", "other-model")]
        names = {provider.name for provider in providers}
        return tuple(reg.LaunchCandidate(provider=provider, model=model, rank=index) for index, (provider, model) in enumerate(rows) if provider in names)
    monkeypatch.setattr(run_module, "rank_candidates", rank)


@pytest.mark.parametrize(("shut_models", "open_login", "other_provider", "moves", "switched_on"), [
    (("fable-fixture", "lower-model"), False, True, True, True),        # every model shut on every login, another provider installed
    (("fable-fixture", "lower-model"), True, True, False, True),        # his other login can take it
    (("fable-fixture",), False, True, False, True),                      # one model still answers on its own login
    (("fable-fixture", "lower-model"), False, False, False, True),       # no other provider to go to
    (("fable-fixture", "lower-model"), False, True, False, False),       # another provider installed but switched off in his policy
])
def test_a_conversation_moves_to_another_provider_only_when_nothing_of_its_own_can_answer(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, shut_models: tuple[str, ...],
                                                                                         open_login: bool, other_provider: bool, moves: bool, switched_on: bool) -> None:
    provider, logins, _ = _stopped_run(monkeypatch, tmp_path)
    monkeypatch.setattr(walk, "PROVIDERS", {"claude": provider, **({"other": _Other()} if other_provider else {})})
    use_policy(monkeypatch, messaging, run_module, agents={"tester": "queue-model"}, providers={"claude": True, "other": switched_on})
    _table_with_other(monkeypatch)
    for name, login in {**logins, "own": OWN}.items():
        if open_login and name == "b":
            continue
        for model in shut_models:
            quota.record_refusal("claude", model, said="You've hit your weekly limit", subscription=login.id)
    step = walk.step_of(reg.get_run("r1"))
    assert step is not None and (step.open and step.unit.provider == "other") is moves


@pytest.mark.parametrize("spawn_answers", [True, False])
def test_an_exhausted_providers_waiting_message_goes_to_a_successor_on_another_provider_else_to_its_own_provider(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, spawn_answers: bool) -> None:
    provider, logins, _ = _stopped_run(monkeypatch, tmp_path)
    monkeypatch.setattr(walk, "PROVIDERS", {"claude": provider, "other": _Other()})
    _table_with_other(monkeypatch)
    monkeypatch.setattr(agent_queue, "_HANDOFF_REFUSED", set())
    for login in (*logins.values(), OWN):
        for model in ("fable-fixture", "lower-model"):
            quota.record_refusal("claude", model, said="You've hit your weekly limit", subscription=login.id)
    made: list[tuple[str, str]] = []
    monkeypatch.setattr(fallback, "hand_on", lambda run, message: (made.append((run.run_id, message)), "successor1" if spawn_answers else None)[1])
    messaging.deliver_message("r1", "go on", sender="operator")
    agent_queue.dispatch("r1")
    [(stopped, task)] = made
    assert stopped == "r1" and "go on" in task
    item = agent_queue.items("r1")[0]
    assert item.state == ("handed" if spawn_answers else "replied"), "carried, not replied: its successor has not read it yet"
    assert (provider.messages == []) is spawn_answers, "a refused hand-off asks the run's own provider after all, a made one spends no turn on it"


def test_a_hand_on_starts_a_successor_through_the_ranked_walk_and_takes_over_the_runs_asks(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The real `SpawnLine.hand_on` (no stub but the CLI start): its provider and model unpinned so the walk chooses, its task the waiting message
    with where to read the conversation, the stopped run's successor recorded (`relations.succeed`)."""
    import asyncio
    from types import SimpleNamespace

    from galaius.agents.spawn_line import SpawnLine

    _stopped_run(monkeypatch, tmp_path)
    started: dict = {}

    async def runner(provider, task, **kwargs):
        started.update(provider=provider, task=task, **kwargs)
        reg.register(run_id=kwargs["run_id"], pid=999998, provider="other", name="w", task=task, agent="tester")
        return SimpleNamespace(run_id=kwargs["run_id"])

    successor = asyncio.run(SpawnLine.here().hand_on(reg.get_run("r1"), "go on please", runner))
    assert started["provider"] is None and started.get("model") is None and "go on please" in started["task"]
    assert reg.get_run("r1").successor == successor


#: What the vendor CLI really prints on a limit (read from recorded runs: the result line `is_error` true, `api_error_status` 429, the process exit 1).
_REFUSAL = ("import json,sys; print(json.dumps({'type':'result','subtype':'success','is_error':True,'api_error_status':429,'session_id':'vendor','result':%r})); sys.exit(%%d)" % FABLE_POOL)


@pytest.mark.parametrize("exit_code", [1, 0])
def test_a_limit_refusal_mid_turn_resends_the_same_turn_on_the_next_model(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, exit_code: int) -> None:
    """The vendor refuses the resumed turn on Fable's pool («Switch to another model»): that message goes out again at once on the next model,
    never a failed turn left for him (owner 2026-11-20 « We should NEVER stop the user request and instead use a fallback »)."""
    provider, logins, _ = _stopped_run(monkeypatch, tmp_path)
    ok = provider.script
    provider.resume_command = lambda session_id, message, **kwargs: (  # type: ignore[method-assign]
        provider.models.append(kwargs.get("model")), provider.messages.append(str(message)), [sys.executable, "-c", _REFUSAL % exit_code if kwargs.get("model") == "fable-fixture" else ok])[2]
    messaging.deliver_message("r1", "go on", sender="operator")
    agent_queue.dispatch("r1")
    deadline = time.time() + 15   # the refusal is read when the child ends: the re-send follows it
    while time.time() < deadline and provider.models[-1:] != ["lower-model"]:
        agent_queue.dispatch("r1")
        time.sleep(0.2)
    final = reg.get_run("r1")
    assert provider.models[0] == "fable-fixture" and provider.models[-1] == "lower-model", provider.models
    assert final.status == "done" and final.model == "lower-model", (final.status, final.model, final.last)
    assert set(provider.messages) == {"go on"} or all("go on" in m for m in provider.messages)


def test_a_resume_never_lands_on_a_login_that_is_not_signed_in_while_the_pcs_own_login_has_usage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Both subscription logins lost (`login_lost`): the turn goes to the PC's own login (no subscription pin), never to a lost one."""
    provider, logins, _ = _stopped_run(monkeypatch, tmp_path)
    for login in logins.values():
        quota.pause_login("claude", "login_lost", subscription=login.id, said="Not logged in · Please run /login")
    _, pinned = _resume()
    assert pinned is None, f"resumed on {pinned}, not on the PC's own login"


class _OtherProgram(QueueProvider):
    """A second program signed in here, ranked between the two Claude rows; `served`: what its own list names for this account."""

    name = "other"
    served: frozenset[str] | None = None

    def served_models(self, environment):
        return self.served


def _wake(sender: str) -> None:
    """A message to ended `r1` as each of its four sorts reaches it: his, a child's report, a reflection's (to read, no reply), another session's."""
    turn = agent_queue.MessageTurn(fyi=True) if sender == "reflection" else None
    who = {"person": "operator", "session": "session:4d5e6f7a-1111-4222-8333-444455556666"}.get(sender, sender)
    if who == sender:
        register_run(run_id=sender, pid=None, agent=sender, parent_run_id="r1")
    messaging.deliver_message("r1", "news", sender=who, **({"turn": turn} if turn else {}))
    agent_queue.dispatch("r1")


@pytest.fixture
def two_programs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """`r1` ended its turn on login `a` with the lower Claude row, the top one's pool out on every login; the other program ranks between."""
    provider, logins, _ = _stopped_run(monkeypatch, tmp_path, model="lower-model")
    other = _OtherProgram()
    monkeypatch.setattr(walk, "PROVIDERS", {"claude": provider, "other": other})
    use_policy(monkeypatch, run_module, agents={"tester": "table"}, providers={"claude": True, "other": True})
    monkeypatch.setattr(run_module, "rank_candidates", lambda rule, env, *, providers, weights="", role=None, among=None, effort=None: tuple(
        reg.LaunchCandidate(provider=name, model=model, rank=rank) for rank, (name, model) in enumerate(
            (("claude", "fable-fixture"), ("other", "other-model"), ("claude", "lower-model"))) if name in {one.name for one in providers}))
    monkeypatch.setattr(run_module, "rank_below", lambda *_, **__: ())
    for login in (*logins.values(), OWN):
        _hold("pool", login)
    handed: list[str] = []
    monkeypatch.setattr(fallback, "_successor", lambda run, task, relaunches: handed.append(task))
    return SimpleNamespace(provider=provider, logins=logins, other=other, handed=handed)


@pytest.mark.parametrize("served", [None, frozenset({"unlisted-elsewhere"})], ids=["other-program-open", "other-program-does-not-serve-it"])
@pytest.mark.parametrize(("shut", "login"), [((), "a"), (("a",), "b")], ids=["its-login-answers", "its-login-used-up"])
@pytest.mark.parametrize("sender", ["person", "code-reviewer", "reflection", "session"])
def test_a_run_woken_goes_on_itself_while_its_own_program_has_a_model(two_programs, sender: str, shut: tuple[str, ...], login: str, served) -> None:
    """2026-12-21: a coordinator that had answered was replaced at each report (four runs in an hour, the same answer written to him four times):
    the walk took a row of another program ranked above the model it ran on, one that program did not even serve his account."""
    two_programs.other.served = served
    for name in shut:
        _hold("window", two_programs.logins[name])
    _wake(sender)
    run = reg.get_run("r1")
    assert (run.model, run.subscription_id, run.successor) == ("lower-model", two_programs.logins[login].id, None)
    assert len(two_programs.provider.messages) == 1 and two_programs.handed == []


@pytest.mark.parametrize(("served", "moves"), [(None, True), (frozenset({"other-model"}), True), (frozenset({"unlisted-elsewhere"}), False)])
def test_another_program_takes_over_only_with_no_model_left_and_a_model_it_serves(two_programs, served, moves: bool) -> None:
    two_programs.other.served = served
    for login in (*two_programs.logins.values(), OWN):
        _hold("window", login)
    step = walk.step_of(reg.get_run("r1"))
    assert (step.unit.provider == "other" and step.open) is moves
    assert not step.open or walk.left_why(reg.get_run("r1"), step) == "limit"


def test_a_successor_is_told_what_the_person_already_read(two_programs, monkeypatch: pytest.MonkeyPatch) -> None:
    from galaius.agents.catalog import relations

    monkeypatch.setattr(relations, "final_parts", lambda run_id, **_: ("The slides are ready.",))
    fallback.hand_on(reg.get_run("r1"), "a report")
    assert "The slides are ready." in two_programs.handed[0] and "already has" in two_programs.handed[0]


@pytest.mark.parametrize(("handed_on", "claimed", "reads"), [(False, False, "done"), (True, True, "done"), (False, True, "interrupted")],
                         ids=["a-note-after-its-answer", "its-message-is-its-successors", "a-turn-begun-after-its-answer"])
def test_a_run_that_had_answered_reads_cut_only_when_a_turn_began_since(two_programs, handed_on: bool, claimed: bool, reads: str) -> None:
    """2026-12-21: a note put on an ended run after its answer made it read « process gone », so the runtime woke it to go on with work it had
    finished: 13 of a day's 24 automatic resumes, his coordinator among them."""
    _wake("person")   # a turn of its own, answered
    reg.save_run(reg.get_run("r1").model_copy(update={"status": "interrupted", "exit_code": None, "stream_digest": None}))
    reg.record_message_event(from_run="code-reviewer", to_run="r1", text="reviewed: nothing to do")
    if claimed:
        messaging.deliver_message("r1", "go on", sender="operator")
        with reg.record_lock("r1"):
            waiting = next(item for item in agent_queue.items_locked("r1") if item.state == "pending")
            agent_queue._replace_item_locked("r1", waiting.id, state="failed", started_at=time.time(), finished_at=time.time(), raw_index=5)
    if handed_on:
        reg._update_fields("r1", {"successor": str(uuid4())})
    run = next(run for run in reg.list_runs() if run.run_id == "r1")
    assert (run.status, reg.cut_cause(run)) == (reads, "process_gone" if reads == "interrupted" else None)
