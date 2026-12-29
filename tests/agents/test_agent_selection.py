"""One ranked candidate list across every provider, walked in order until one can start.

"We rank based on all providers, we get the first one from the criteria, and if not available
we get the next one." Availability is a fact about THIS machine before anything runs — CLI on
PATH, provider switched on, logged in, the requested mode and attachments understood. A denial
or a failure once the child could act is the run's outcome, never a reason to try the next.
"""

from galaius_core import TokenCounts
import asyncio
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from galaius.agents import registry as reg
from galaius.agents.providers import PROVIDERS, PermissionMode, UnsupportedToolPolicy
from tests.support.agents import ScriptedProvider, register_run, use_policy
from galaius.agents.limits import quota
from galaius.agents.run import (
    ModelUnavailable,
    _quota_probe as quota_probe,
    _child_output,
    _quota_message,
    _answered_at_startup,
    rank,
    rank_candidates,
    run_agent,
)
from galaius.agents.policy import Policy
from galaius_core import ModelRelation
import galaius.agents.run as run_module
from galaius.agents import spawn_line
from galaius.machine.peer import overflow
from galaius.models.registry import Benchmark
import galaius.server.tools.agents as tools_agents
from galaius.cli.commands.agents import spawn as cli_spawn
from tests.support.models import catalog_of, model

CRITERION = "cap.vlm and price.in >= 0"


class _Cli(ScriptedProvider):
    """A provider whose availability facts are set by the test, running a real subprocess."""

    verified = True
    installed = True
    logged_in = True
    probes = 0
    last_timeout = None

    def available(self):
        return self.installed

    async def authenticated(self, env, *, timeout=10):
        type(self).probes += 1
        type(self).last_timeout = timeout
        return self.logged_in


class _Alpha(_Cli):
    name = "alpha"
    binary = "alpha-cli"
    native_providers = frozenset({"vendor-a"})


class _Beta(_Cli):
    name = "beta"
    binary = "beta-cli"
    native_providers = frozenset({"vendor-b"})


class _Crashing(_Alpha):
    def command(self, *a, **k):
        return [sys.executable, "-c", "import sys; sys.exit(3)"]


class _QuotaRefusing(_Beta):
    """A provider that refuses instantly with the vendor's own quota/rate-limit wording (#181)."""

    def command(self, *a, **k):
        return [sys.executable, "-c",
                "import sys; sys.stderr.write(\"You've reached your model limit. "
                "Switch to another model\\n\"); sys.exit(1)"]


@pytest.fixture
def team(monkeypatch, tmp_path):
    """Two CLIs, each running its own vendor; the cheapest clearing model sits with `beta`."""
    alpha, beta = _Alpha(), _Beta()
    for cls in (_Alpha, _Beta):
        cls.installed = True
        cls.logged_in = True
        cls.probes = 0
        cls.last_timeout = None
    monkeypatch.setattr("galaius.agents.providers.PROVIDERS", {"alpha": alpha, "beta": beta})
    monkeypatch.setattr("galaius.agents.run.PROVIDERS", {"alpha": alpha, "beta": beta})
    monkeypatch.setattr(reg, "PROVIDERS", {"alpha": alpha, "beta": beta})
    use_policy(monkeypatch, agents={"tester": CRITERION}, reasoning={"tester": "medium"})
    with catalog_of(
        model(id="b-strong", provider="vendor-b", score=90.0, input_cost=0.2, output_cost=0.2),
        model(id="a-mid", provider="vendor-a", score=60.0, input_cost=1.0, output_cost=1.0),
        model(id="a-weak", provider="vendor-a", score=20.0, input_cost=2.0, output_cost=2.0),
        model(id="unreachable", provider="vendor-c", score=99.0, input_cost=0.1, output_cost=0.1),
    ):
        yield alpha, beta


def _ids(candidates):
    return [(c.provider, c.model, c.rank) for c in candidates]


def test_the_list_is_ranked_across_providers_and_deterministic(team):
    alpha, beta = team
    ranked = rank_candidates(CRITERION, {}, providers=[alpha, beta])
    assert _ids(ranked) == [("beta", "b-strong", 0), ("alpha", "a-mid", 1), ("alpha", "a-weak", 2)]
    assert [c.catalog_id for c in ranked] == ["vendor-b/b-strong", "vendor-a/a-mid", "vendor-a/a-weak"]
    assert rank_candidates(CRITERION, {}, providers=[beta, alpha]) == ranked


def test_an_explicit_provider_is_a_filter_on_the_same_list(team):
    alpha, _ = team
    assert _ids(rank_candidates(CRITERION, {}, providers=[alpha])) == [("alpha", "a-mid", 1), ("alpha", "a-weak", 2)]


def test_no_model_is_switched_off_by_hand(team, monkeypatch, tmp_path):
    """Owner 2026-11-16: « no hardcoding / deactivating models »: a `models` map left in a policy file switches nothing
    off; the model it named keeps its place in the ranking and runs when asked by name."""
    alpha, beta = team
    path = tmp_path / "agents.json"
    path.write_text(json.dumps({"agents": {"tester": CRITERION}, "models": {"beta/b-strong": False, "vendor-b/b-strong": False}}))
    monkeypatch.setattr(run_module, "load_policy", lambda: Policy.load(path))
    assert _ids(rank_candidates(CRITERION, {}, providers=[alpha, beta]))[0] == ("beta", "b-strong", 0)
    assert [c.provider for c in rank_candidates("b-strong", {}, providers=[beta])] == ["beta"]


#: (criterion, catalog rows as (vendor, id, score, input $, output $), CLIs given, expected order). Scores are the
#: criterion's first measure, set by the test; prices $/M; `ValueRule()` default: 3.5 points per doubling of price over
#: the pool's cheapest. `alpha` runs vendor-a, `beta` vendor-b. Every row must stay in the list (none left out).
VALUE_CASES = {
    "a small edge for a big price: the near-tie at a fraction of the price runs first, the other stays behind": (
        "aa.coding_index", [("vendor-a", "edge", 60.5, 10, 50), ("vendor-a", "near", 59, 2, 10)],
        ("alpha", "beta"), ["near", "edge"],
    ),
    "enough points per doubling: the pricier one leads": (
        "aa.coding_index", [("vendor-a", "strong", 70, 4, 20), ("vendor-a", "weak", 50, 1, 5)],
        ("alpha", "beta"), ["strong", "weak"],
    ),
    "weaker AND pricier ranks behind, still a fallback": (
        "aa.coding_index",
        [("vendor-a", "lead", 70, 4, 20), ("vendor-a", "pricier-weaker", 69, 10, 50), ("vendor-b", "cheap", 50, 1, 5)],
        ("alpha", "beta"), ["lead", "pricier-weaker", "cheap"],
    ),
    "a point is out of 100 of the measure's range, also on a 0-1 scale": (
        "aa.mmmu_pro", [("vendor-a", "edge", 0.705, 10, 50), ("vendor-a", "near", 0.69, 2, 10),
                        ("vendor-a", "far", 0.80, 10, 50)],
        ("alpha", "beta"), ["far", "near", "edge"],
    ),
    "a measure with no declared range keeps its own order": (
        "gui.screenspot", [("vendor-a", "edge", 0.705, 10, 50), ("vendor-a", "near", 0.69, 2, 10)],
        ("alpha", "beta"), ["edge", "near"],
    ),
    "a preferred CLI only reorders the relation's order": (
        "aa.coding_index and provider ~ alpha",
        [("vendor-a", "preferred-cheap", 50, 2, 10), ("vendor-a", "preferred-worse", 49, 3, 15),
         ("vendor-b", "better-deal", 60, 2, 10), ("vendor-b", "other-worse", 55, 4, 20)],
        ("alpha", "beta"), ["preferred-cheap", "preferred-worse", "better-deal", "other-worse"],
    ),
    "a bar-only criterion runs cheapest first": (
        "aa.coding_index >= 10",
        [("vendor-a", "pricier-weaker", 69, 10, 50), ("vendor-a", "lead", 70, 4, 20), ("vendor-a", "cheap", 50, 1, 5)],
        ("alpha", "beta"), ["cheap", "lead", "pricier-weaker"],
    ),
    "an exact twin is a second route": (
        "aa.coding_index", [("vendor-a", "twin-a", 70, 4, 20), ("vendor-a", "twin-b", 70, 4, 20)],
        ("alpha", "beta"), ["twin-a", "twin-b"],
    ),
    "an unpriced or catalog-$0 model keeps its place after the valued ones": (
        "aa.coding_index", [("vendor-a", "priced", 70, 4, 20), ("vendor-a", "unpriced", 60, None, None),
                            ("vendor-a", "placeholder-zero", 69, 0, 0)],
        ("alpha", "beta"), ["priced", "placeholder-zero", "unpriced"],
    ),
}


@pytest.fixture
def scored():
    """Set benchmark scores for one test, then put back whatever was measured before."""
    saved = {bench.id: dict(bench._measured) for bench in Benchmark.registry()}

    def score(criterion, rows):
        bench = next(item for item in Benchmark.registry() if item.variable == criterion.split()[0])
        bench._measured.update({row[1]: row[2] for row in rows if row[2] is not None})
        return catalog_of(*(model(id=name, provider=vendor, score=score, input_cost=cost_in, output_cost=cost_out)
                            for vendor, name, score, cost_in, cost_out in rows))
    yield score
    for bench in Benchmark.registry():
        bench._measured.clear()
        bench._measured.update(saved.get(bench.id, {}))


@pytest.mark.parametrize("criterion,rows,given,ranked", VALUE_CASES.values(), ids=VALUE_CASES.keys())
def test_the_cost_relation_orders_and_never_removes(team, scored, criterion, rows, given, ranked):
    """Owner 2026-10-05: « Fable should not even come out in the formula, because intelligence vs costs surpasses anyways
    this model »; 2026-11-16: « find the correct relations to make efficient models be chosen, so no hardcoding /
    deactivating models »."""
    by_name = {provider.name: provider for provider in team}
    with scored(criterion, rows):
        ranking = rank(criterion, {}, providers=[by_name[name] for name in given])
        alone = {name: rank_candidates(criterion, {}, providers=[by_name[name]])
                 for name in dict.fromkeys(c.provider for c in ranking.candidates)}
    assert [c.model for c in ranking.candidates] == ranked
    assert sorted(c.model for c in ranking.candidates) == sorted(row[1] for row in rows)  # none left out
    for name, candidates in alone.items():  # one CLI alone is the same list, filtered
        assert candidates == tuple(c for c in ranking.candidates if c.provider == name)


def test_the_policy_rate_decides_and_each_row_says_its_numbers(team, scored, monkeypatch):
    """The points per doubling come from the role's online record (`ModelRelation.cost`); prices are read at the one 3:1
    mix the server's agent page uses too, so both show the same order. Each valued row says its numbers, in launch order."""
    alpha, beta = team
    with scored("aa.coding_index", [("vendor-a", "edge", 60.5, 10, 50), ("vendor-a", "near", 59, 2, 10)]):
        use_policy(monkeypatch, model_relation={"tester": ModelRelation(cost=0)})
        assert [c.model for c in rank("aa.coding_index", {}, providers=[alpha, beta], role="tester").candidates] == ["edge", "near"]
        use_policy(monkeypatch)
        valued = rank("aa.coding_index", {}, providers=[alpha, beta]).valued
    assert [str(item) for item in valued] == ["near: score 59, $4.00 per M tokens, value 59.0",
                                              "edge: score 60.5, $20.00 per M tokens, value 52.4"]


def test_a_model_without_the_ranked_number_ranks_last_never_out(team, scored):
    """Tester 1ba7dda1: a bare ranking metric and a weighted score dropped every model with no number for them (Fable 5.2,
    Sonnet, Haiku under `aa.coding_agent_index`). A ranking orders; it never removes."""
    alpha, beta = team
    rows = [("vendor-a", "measured", 60, 4, 20), ("vendor-a", "unmeasured", None, 1, 5)]
    with scored("aa.coding_index", rows):
        assert [c.model for c in rank("aa.coding_index", {}, providers=[alpha, beta]).candidates] == ["measured", "unmeasured"]
        assert [c.model for c in rank("price.in >= 0", {}, providers=[alpha, beta], weights="aa.coding_index=1").candidates] == ["measured", "unmeasured"]


def test_nothing_runnable_names_every_pool(team):
    with pytest.raises(ModelUnavailable, match="alpha, beta"):
        rank_candidates("price.in > 100", {}, providers=list(team))


def test_plain_model_unavailable_for_selected_provider_names_pool(team):
    alpha, beta = team
    with pytest.raises(ModelUnavailable, match="alpha.*b-strong"):
        rank_candidates("b-strong", {}, providers=[alpha])


@pytest.mark.parametrize(("asked", "candidates"), [
    pytest.param("beta/b-strong", [("beta", "b-strong", "vendor-b/b-strong")], id="a-catalogued-model-of-the-named-program"),
    pytest.param("alpha/not-in-the-catalogue", [("alpha", "not-in-the-catalogue", None)], id="a-model-the-catalogue-lacks"),
    pytest.param("alpha/alpha/a-mid", [("alpha", "a-mid", "vendor-a/a-mid")], id="the-prefix-twice-as-a-run-card-once-printed-it"),
    # A prefix naming no program here is an endpoint's or a vendor's own: untouched (`resolve_model`), offered to every CLI as before.
    pytest.param("ollama/some-model", [("alpha", "ollama/some-model", None), ("beta", "ollama/some-model", None)], id="another-prefix-untouched"),
    pytest.param("a-mid", [("alpha", "a-mid", "vendor-a/a-mid")], id="the-bare-id-as-before"),
])
def test_a_model_named_as_galaius_prints_it_is_its_programs_bare_id(team, asked, candidates):
    """Every line of galaius names a row `<program>/<model>` (a run card, a refusal: « claude/claude-opus-5-5 »). Asked back in
    that form it is that program's model, the prefix ours and never the vendor's: 2026-12-20, six starts asked so handed their CLI
    the whole string, the vendor answered the model may not exist, and that was remembered as its refusal of the login."""
    found = rank_candidates(asked, {}, providers=list(team))
    assert [(c.provider, c.model, c.catalog_id) for c in found] == candidates


def test_a_model_named_with_a_program_outside_the_pool_is_refused_as_its_bare_id_is(team):
    alpha, _ = team
    with pytest.raises(ModelUnavailable, match="alpha.*beta/b-strong"):
        rank_candidates("beta/b-strong", {}, providers=[alpha])


@pytest.mark.parametrize(("asked", "program", "goes_to"), [
    pytest.param("alpha/a-weak", "alpha", "a-weak", id="asked-with-its-program-the-bare-id-is-what-the-cli-hears"),
    pytest.param("a-weak", "alpha", "a-weak", id="asked-bare-as-before"),
    # Named for a program this turn is not on: its role's rule alone, never a resume refused for good (`agent_queue._permanent`).
    pytest.param("beta/b-strong", "alpha", "a-mid", id="asked-of-another-program-its-roles-rule"),
])
def test_a_resumed_turn_asks_the_vendor_the_bare_id_of_a_model_named_with_its_program(team, monkeypatch, asked, program, goes_to):
    """The guard of 2026-12-20: runs started « --model claude/claude-opus-5-5 » died at each resumed turn, their CLI handed
    `claude/claude-opus-5-5` (« There's an issue with the selected model »)."""
    from galaius.agents.limits import walk

    monkeypatch.setattr(walk, "PROVIDERS", run_module.PROVIDERS)
    policy = run_module.load_policy()
    run = register_run("named", pid=None, provider=program, agent="tester", model="a-mid", requested_model=asked, requested_criterion=CRITERION)
    assert run_module.resume_model(run, policy, {}, provider=run_module.PROVIDERS[program])[1] == goes_to


@pytest.mark.asyncio
async def test_failed_auth_probe_has_its_own_skip_reason(team, tmp_path):
    alpha, beta = team
    beta.logged_in = None
    run = await run_agent(None, "t", agent="tester", cwd=str(tmp_path), mesh=False)
    await asyncio.wait_for(run.wait(), 30)
    record = reg.get_run(run.run_id)
    assert record.provider == "alpha"
    assert [item.reason for item in record.skipped] == ["auth_check_failed"]
    assert record.skipped[0].message.startswith("login intent:")


@pytest.mark.asyncio
async def test_the_first_candidate_runs_when_available(team, tmp_path):
    run = await run_agent(None, "t", agent="tester", cwd=str(tmp_path), mesh=False)
    await asyncio.wait_for(run.wait(), 30)
    saved = reg.get_run(run.run_id)
    assert (saved.provider, saved.model, saved.reasoning) == ("beta", "b-strong", "medium")
    assert saved.skipped == () and [c.model for c in saved.candidates] == ["b-strong", "a-mid", "a-weak"]
    assert _Beta.last_timeout == 10


@pytest.mark.asyncio
async def test_machine_touch_default_reaches_the_spawned_run(team, tmp_path, monkeypatch):
    """A local shared touch intent is resolved before provider selection and recorded on the
    actual run, rather than leaving the child in the harness's read-only default."""
    use_policy(monkeypatch, agents={"tester": CRITERION}, reasoning={"tester": "medium"},
               defaults={"touch": "workspace_write"})
    for provider_type in (_Alpha, _Beta):
        monkeypatch.setattr(provider_type, "validate_permission_mode", lambda self, mode: None)
    run = await run_agent(None, "t", agent="tester", cwd=str(tmp_path), mesh=False)
    await asyncio.wait_for(run.wait(), 30)
    assert reg.get_run(run.run_id).permission_mode == "workspace_write"


@pytest.mark.asyncio
@pytest.mark.parametrize("fact,reason", [("installed", "cli_missing"), ("logged_in", "unauthenticated")])
async def test_an_unavailable_first_candidate_falls_through_to_the_next(team, tmp_path, fact, reason):
    _, beta = team
    setattr(_Beta, fact, False)
    run = await run_agent(None, "t", agent="tester", cwd=str(tmp_path), mesh=False)
    await asyncio.wait_for(run.wait(), 30)
    saved = reg.get_run(run.run_id)
    assert (saved.provider, saved.model) == ("alpha", "a-mid")
    assert [(s.candidate.provider, s.reason) for s in saved.skipped] == [("beta", reason)]


@pytest.mark.asyncio
async def test_a_quota_refusal_falls_through_to_the_next_candidate(team, tmp_path, monkeypatch):
    """#181: a provider answering "you've reached your <model> limit, switch to another model"
    is UNAVAILABLE for that candidate the same as a missing CLI — the run falls through under
    the SAME criterion and records which candidate it used and why the first was skipped."""
    alpha, beta = team
    refusing = _QuotaRefusing()
    monkeypatch.setattr("galaius.agents.run.PROVIDERS", {"alpha": alpha, "beta": refusing})
    monkeypatch.setattr("galaius.agents.providers.PROVIDERS", {"alpha": alpha, "beta": refusing})
    monkeypatch.setattr(reg, "PROVIDERS", {"alpha": alpha, "beta": refusing})
    run = await run_agent(None, "t", agent="tester", cwd=str(tmp_path), mesh=False)
    await asyncio.wait_for(run.wait(), 30)
    saved = reg.get_run(run.run_id)
    assert (saved.provider, saved.model) == ("alpha", "a-mid")
    assert [(s.candidate.provider, s.reason) for s in saved.skipped] == [("beta", "quota_exceeded")]
    assert "quota intent:" in saved.skipped[0].message
    assert "Retry" in saved.skipped[0].message
    assert saved.status == "done"


_QUOTED = "You've hit your weekly limit · resets 9pm (Europe/Paris)"
_ALLOWED_5H = {"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "rateLimitType": "five_hour"}}


def _turn(model: str, text: str = "on it") -> dict:
    return {"type": "assistant", "message": {"model": model, "content": [{"type": "text", "text": text}]}}


@pytest.mark.parametrize(("lines", "verdict", "answered"), [
    pytest.param([{"type": "user", "message": {"content": [{"type": "tool_result", "content": _QUOTED}]}}],
                 None, False, id="a tool's output quoting a refusal refused nothing"),
    pytest.param([_turn("claude-opus-5-5", _QUOTED)], None, True, id="the model's own words refused nothing"),
    pytest.param([{"type": "result", "is_error": False, "result": _QUOTED}], None, False, id="a healthy final answer"),
    pytest.param([_turn("<synthetic>", _QUOTED)], "quota_exceeded", False, id="the CLI's own synthetic notice"),
    # 59d1a39a: the five-hour pool allows, the next line refuses for the seven-day one.
    pytest.param([_ALLOWED_5H, {"type": "rate_limit_event", "rate_limit_info": {
        "status": "rejected", "rateLimitType": "seven_day_overage_included"}}],
                 "quota_exceeded", False, id="an allowed line before a refusal proves nothing"),
    pytest.param([{"type": "error", "message": "The 'gpt-6-astra' model is not supported when using Codex with a ChatGPT account."}],
                 "model_capability_unsupported", False, id="codex refusing the model for this login"),
    pytest.param([{"type": "rate_limit_event", "rate_limit_info": {"status": "allowed_warning", "rateLimitType": "seven_day",
                   "overageStatus": "rejected", "utilization": 0.99}}], None, False, id="a warning is no refusal"),
    pytest.param([{"type": "item.completed", "item": {"type": "agent_message", "text": _QUOTED}}], None, True,
                 id="a codex item is the model answering"),
    # Codex warns about the model as an `error` item, then refuses it (7b9198ba).
    pytest.param([{"type": "item.completed", "item": {"type": "error", "message": "Model metadata for `x` not found."}},
                  {"type": "error", "message": "The 'x' model is not supported when using Codex with a ChatGPT account."}],
                 "model_capability_unsupported", False, id="a codex warning item is not the model answering"),
])
def test_the_startup_probe_reads_only_what_the_vendor_says(tmp_path, monkeypatch, lines, verdict, answered):
    """A child that read the launcher's code or a brief must not be killed as « refused »; only a
    turn the model wrote ends the look early."""
    monkeypatch.setenv("GALAIUS_AGENTS_DIR", str(tmp_path / "agents"))
    path = reg.raw_events_path("probe")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(line, ensure_ascii=False) + "\n"
                            for line in [{"type": "system", "subtype": "init"}, *lines]))
    assert quota.classify(_child_output("probe")) == verdict
    assert _answered_at_startup("probe") is answered


@pytest.mark.asyncio
async def test_a_refusal_after_an_allowed_line_is_still_caught_by_a_live_probe(tmp_path, monkeypatch):
    monkeypatch.setenv("GALAIUS_AGENTS_DIR", str(tmp_path / "agents"))
    raw = reg.raw_events_path("probe-live")
    raw.parent.mkdir(parents=True, exist_ok=True)
    raw.write_text(json.dumps(_ALLOWED_5H) + "\n")

    async def refuse():
        await asyncio.sleep(0.5)
        with raw.open("a") as stream:
            stream.write(json.dumps(_turn("<synthetic>", _QUOTED), ensure_ascii=False) + "\n")

    writer = asyncio.create_task(refuse())
    reason = await quota_probe("probe-live", SimpleNamespace(returncode=None), window=2.0)
    await writer
    assert reason == "quota_exceeded"


def test_quota_skip_message_names_window_and_clear_time() -> None:
    now = 1_790_000_000.0
    said = '{"status":"rejected","rateLimitType":"seven_day","resetsAt":1790000900}'

    message = _quota_message("codex", "gpt-5.6-luna", said, quota.record_refusal("codex", "gpt-5.6-luna", said=said, now=now))

    assert "quota intent: codex/gpt-5.6-luna exhausted seven_day" in message
    assert "2026-09-21T14:29:20+00:00" in message
    assert "Retry then" in message


@pytest.mark.asyncio
async def test_a_refusal_that_reaches_disk_after_the_child_exits_is_still_seen(tmp_path, monkeypatch):
    """The vendor prints its quota refusal through the supervisor's reader, so the line can land
    a moment AFTER the child is gone. Reading the stream once, at the instant the process exits,
    sees an empty file and lets the run commit to a candidate that never ran (#181): the probe
    keeps looking for a short grace period once the child is dead."""
    raw = reg.raw_events_path("probe-run")
    raw.parent.mkdir(parents=True, exist_ok=True)
    raw.write_text("")

    async def refuse_late():
        await asyncio.sleep(0.3)
        raw.write_text(json.dumps({"type": "assistant", "message": {"model": "<synthetic>", "content": [
            {"type": "text", "text": "You've reached your Fable limit. Switch to another model, or manage usage credits"}]}}) + "\n")

    writer = asyncio.create_task(refuse_late())
    reason = await quota_probe("probe-run", SimpleNamespace(returncode=1), window=1.0)
    await writer
    assert reason == "quota_exceeded"


class _ClaudeNamed(_Cli):
    """Two candidates of the SAME vendor: it is the vendor that owns the session id namespace."""

    name = "claude"
    binary = "claude-cli"
    native_providers = frozenset({"vendor-a", "vendor-b"})
    session_is_run = True  # a capability of its provider class (ClaudeProvider), never of its name
    sessions: list[str] = []

    def definition_path(self, agent):
        return Path(os.environ["HOME"]) / ".claude" / "agents" / f"{agent}.md"

    def command(self, task, *, cwd, model, mcp_config, run_id, agent=None,
                permission_mode=None, allowed_tools=None, reasoning=None, image_paths=(),
                coarse_accepted=False, **_ignored):
        type(self).sessions.append(run_id)
        if len(type(self).sessions) == 1:  # the first candidate, out of quota
            return [sys.executable, "-c",
                    "import sys; sys.stderr.write(\"You've reached your model limit\\n\"); sys.exit(1)"]
        return [sys.executable, "-c", self.script]


@pytest.mark.asyncio
async def test_a_terminal_launch_waits_longer_for_the_vendors_refusal(tmp_path, monkeypatch):
    """`run_agent` returns as soon as the child is alive — four seconds, less than a vendor takes
    to answer "you've reached your limit", so the fall-through never sees the refusal. A human
    watching `galaius agents spawn` can afford that wait; the supervisor cannot, so the longer
    window belongs to the CLI and the short one stays the default."""
    seen = {}

    async def capture(provider, task, **kwargs):
        seen["window"] = kwargs.get("quota_window")
        return SimpleNamespace(run_id="r")

    monkeypatch.setattr(cli_spawn, "run_agent", capture)
    await cli_spawn._run_agent_for_cli(None, "t", cwd=str(tmp_path))
    assert seen["window"] == cli_spawn.CLI_QUOTA_WINDOW and cli_spawn.CLI_QUOTA_WINDOW > 4.0


@pytest.mark.asyncio
async def test_the_launch_hands_its_window_to_the_probe(team, tmp_path, monkeypatch):
    """The knob is worth nothing unless it reaches the one place that waits."""
    seen = {}

    async def probe(run_id, process, *, window=4.0, **rest):
        seen["window"] = window
        return None

    monkeypatch.setattr("galaius.agents.run._quota_probe", probe)
    run = await run_agent(None, "t", agent="tester", cwd=str(tmp_path), mesh=False, quota_window=0.05)
    await asyncio.wait_for(run.wait(), 30)
    assert seen["window"] == 0.05


@pytest.mark.asyncio
async def test_a_second_candidate_of_the_same_vendor_gets_its_own_session_id(team, tmp_path, monkeypatch):
    """The vendor refuses a session id its dead first child already claimed ("Session ID ... is
    already in use"), so the run that falls through to another model of the SAME vendor asks the
    vendor for a fresh one instead of dying on arrival."""
    alpha, _ = team
    definitions = tmp_path / ".claude" / "agents"
    definitions.mkdir(parents=True, exist_ok=True)
    (definitions / "tester.md").write_text("---\nname: tester\n---\nBe skeptical.\n", encoding="utf-8")
    vendor = _ClaudeNamed()
    _ClaudeNamed.sessions = []
    monkeypatch.setattr("galaius.agents.run.PROVIDERS", {"claude": vendor})
    monkeypatch.setattr("galaius.agents.providers.PROVIDERS", {"claude": vendor})
    monkeypatch.setattr(reg, "PROVIDERS", {"claude": vendor})
    run = await run_agent(None, "t", agent="tester", cwd=str(tmp_path), mesh=False)
    await asyncio.wait_for(run.wait(), 30)
    saved = reg.get_run(run.run_id)
    assert [s.reason for s in saved.skipped] == ["quota_exceeded"]
    assert len(_ClaudeNamed.sessions) == 2 and len(set(_ClaudeNamed.sessions)) == 2
    assert _ClaudeNamed.sessions[0] == run.run_id
    assert _ClaudeNamed.sessions[1] != run.run_id  # the dead child owns the first one
    assert saved.status == "done"


@pytest.mark.asyncio
async def test_a_model_that_refused_a_moment_ago_is_passed_over_before_any_child_is_spawned(
    team, tmp_path, monkeypatch,
):
    """"Three research agents died on your Fable quota, twice each": a refusal is a fact about
    the account for a period, so the next launch must not spend another child discovering it."""
    alpha, beta = team
    top = rank_candidates(CRITERION, dict(os.environ), providers=[alpha, beta])[0]
    quota.record_refusal(top.provider, top.model)
    _Cli.probes = 0
    run = await run_agent(None, "t", agent="tester", cwd=str(tmp_path), mesh=False)
    await asyncio.wait_for(run.wait(), 30)
    saved = reg.get_run(run.run_id)
    assert (saved.provider, saved.model) != (top.provider, top.model)
    assert [(s.candidate.model, s.reason) for s in saved.skipped][0] == (top.model, "quota_exceeded")
    assert saved.status == "done"


@pytest.mark.asyncio
async def test_a_stale_memory_never_stops_every_candidate_from_running(team, tmp_path):
    """The note is a shortcut, never a veto: with every model remembered as refused, the walk
    tries them in rank order rather than telling the owner nothing can run."""
    alpha, beta = team
    for candidate in rank_candidates(CRITERION, dict(os.environ), providers=[alpha, beta]):
        quota.record_refusal(candidate.provider, candidate.model)
    run = await run_agent(None, "t", agent="tester", cwd=str(tmp_path), mesh=False)
    await asyncio.wait_for(run.wait(), 30)
    saved = reg.get_run(run.run_id)
    assert saved.status == "done" and saved.skipped == ()


@pytest.mark.asyncio
async def test_a_switched_off_provider_is_skipped_with_its_reason(team, tmp_path, monkeypatch):
    use_policy(monkeypatch, agents={"tester": CRITERION}, reasoning={"tester": "medium"}, providers={"beta": False})
    run = await run_agent(None, "t", agent="tester", cwd=str(tmp_path), mesh=False)
    await asyncio.wait_for(run.wait(), 30)
    saved = reg.get_run(run.run_id)
    assert saved.provider == "alpha" and [s.reason for s in saved.skipped] == ["provider_off"]


@pytest.mark.asyncio
async def test_every_candidate_unavailable_is_one_clear_failure(team, tmp_path):
    _Beta.installed = False
    _Alpha.logged_in = False
    with pytest.raises(ModelUnavailable) as caught:
        await run_agent(None, "t", agent="tester", cwd=str(tmp_path), mesh=False)
    text = str(caught.value)
    assert "1 cli_missing (beta/b-strong: " in text and "2 unauthenticated (alpha/a-mid, alpha/a-weak: " in text and "\n" not in text
    assert "install beta" in text and "sign in with its CLI" in text


@pytest.mark.asyncio
async def test_an_explicit_provider_filters_the_same_auth_checked_path(team, tmp_path):
    alpha, beta = team
    _Beta.installed = False
    with pytest.raises(RuntimeError, match="not installed"):
        await run_agent(beta, "t", agent="tester", cwd=str(tmp_path), mesh=False)
    run = await run_agent(alpha, "t", agent="tester", cwd=str(tmp_path), mesh=False)
    await asyncio.wait_for(run.wait(), 30)
    saved = reg.get_run(run.run_id)
    assert saved.provider == "alpha" and saved.skipped == ()
    assert [c.provider for c in saved.candidates] == ["alpha", "alpha"]
    assert _Alpha.probes == 1 and _Beta.probes == 0


@pytest.mark.asyncio
async def test_explicit_provider_logged_out_is_refused_without_running_another(team, tmp_path):
    alpha, _ = team
    _Alpha.logged_in = False
    with pytest.raises(ModelUnavailable, match="unauthenticated"):
        await run_agent(alpha, "t", agent="tester", cwd=str(tmp_path), mesh=False)
    assert _Alpha.probes == 1 and _Beta.probes == 0


@pytest.mark.asyncio
async def test_unenforceable_role_tools_skip_candidate_without_weakening_role(team, tmp_path, monkeypatch):
    def reject(self, allowed_tools, denied_tools, *, coarse_accepted=False):
        if not coarse_accepted:
            raise UnsupportedToolPolicy("cannot enforce")
    monkeypatch.setattr(_Beta, "validate_tool_policy", reject)
    run = await run_agent(None, "t", agent="tester", cwd=str(tmp_path), mesh=False)
    await asyncio.wait_for(run.wait(), 30)
    saved = reg.get_run(run.run_id)
    assert saved.provider == "alpha"
    assert [item.reason for item in saved.skipped] == ["tool_policy_unsupported"]


@pytest.mark.asyncio
async def test_coarse_tool_policy_acceptance_is_per_role_per_provider_never_a_default(
    team, tmp_path, monkeypatch,
):
    """A provider a role did NOT explicitly accept stays refused (the unmodified assertion
    above); once the OPERATOR names `role -> provider` in policy, that SAME provider — which
    still cannot enforce the role's tool list, only its own coarser sandbox — is no longer
    skipped, and no OTHER role or provider is affected by naming it."""
    def reject(self, allowed_tools, denied_tools, *, coarse_accepted=False):
        if not coarse_accepted:
            raise UnsupportedToolPolicy("cannot enforce")
    monkeypatch.setattr(_Beta, "validate_tool_policy", reject)
    monkeypatch.setattr(_Alpha, "installed", False)  # force the walk onto beta
    use_policy(monkeypatch, agents={"tester": CRITERION}, providers={"alpha": True, "beta": True},
              coarse_tool_policy={"tester": ["beta"]})
    run = await run_agent(None, "t", agent="tester", cwd=str(tmp_path), mesh=False)
    await asyncio.wait_for(run.wait(), 30)
    saved = reg.get_run(run.run_id)
    assert saved.provider == "beta" and saved.skipped == ()


@pytest.mark.asyncio
async def test_a_failure_after_launch_is_the_runs_outcome_not_a_retry(team, tmp_path, monkeypatch):
    crashing = _Crashing()
    monkeypatch.setitem(PROVIDERS, "alpha", crashing)
    monkeypatch.setattr("galaius.agents.run.PROVIDERS", {"alpha": crashing})
    monkeypatch.setitem(reg.PROVIDERS, "alpha", crashing)
    spawned = []
    original = asyncio.create_subprocess_exec

    async def counting(*argv, **kwargs):
        spawned.append(argv)
        return await original(*argv, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", counting)
    run = await run_agent(None, "t", agent="tester", cwd=str(tmp_path), mesh=False)
    await asyncio.wait_for(run.wait(), 30)
    saved = reg.get_run(run.run_id)
    assert saved.status == "failed" and saved.provider == "alpha" and saved.skipped == ()
    assert len(spawned) == 1


@pytest.mark.asyncio
async def test_a_permission_mode_the_candidate_cannot_honour_skips_it(team, tmp_path, monkeypatch):
    monkeypatch.setattr(_Alpha, "permission_modes", lambda self: [PermissionMode("careful", "Careful", "asks")])
    run = await run_agent(None, "t", agent="tester", cwd=str(tmp_path), mesh=False, permission_mode="careful")
    await asyncio.wait_for(run.wait(), 30)
    saved = reg.get_run(run.run_id)
    assert saved.provider == "alpha" and [s.reason for s in saved.skipped] == ["permission_mode_unsupported"]
    assert "touch/approval intent" in saved.skipped[0].message


@pytest.mark.asyncio
async def test_ranked_launch_preserves_workspace_permissions_for_the_chosen_provider(team, tmp_path, monkeypatch):
    monkeypatch.setattr(_Beta, "permission_modes", lambda self: [PermissionMode("careful", "Careful", "asks")])
    run = await run_agent(None, "t", agent="tester", cwd=str(tmp_path), mesh=False, provider_modes={"beta": "careful"})
    await asyncio.wait_for(run.wait(), 30)
    saved = reg.get_run(run.run_id)
    assert saved.provider == "beta" and saved.permission_mode == "careful"


def test_a_historical_record_loads_with_no_candidates():
    run = reg.AgentRun(run_id="old", provider="claude", name="old")
    assert run.candidates == () and run.skipped == ()


def _capture(seen):
    async def capture(provider, task, **kwargs):
        seen.append(provider)
        raise RuntimeError("stop here")
    return capture


@pytest.mark.asyncio
async def test_mcp_spawn_defaults_to_the_ranked_choice(monkeypatch):

    seen = []
    monkeypatch.setattr(tools_agents, "run_agent", _capture(seen))
    out = await tools_agents.agent_spawn("do it", session_id="fixture-conversation")
    assert out.startswith("ERROR") and "stop here" in out
    assert seen == [None]


def test_cli_spawn_defaults_to_the_ranked_choice(monkeypatch):
    seen = []
    monkeypatch.setattr(cli_spawn, "_run_agent_for_cli", _capture(seen))
    with pytest.raises(SystemExit):
        cli_spawn.agents_spawn("do it", agent="tester", session_id="fixture-conversation")
    assert seen == [None]


class TestProviderConstraintOnTheRankedList:
    """A role's criterion can require, prefer, or exclude a provider — the same "and"-joined
    criteria language, applied over the ranked (model, CLI) list. A hard capability or price term
    is unaffected: the provider constraint only filters/orders what already qualifies."""

    def test_require_drops_every_other_providers_candidates(self, team):
        alpha, beta = team
        # b-strong (vendor-b/beta) is the top-ranked candidate; REQUIRE alpha removes it, never
        # falls through silently to it.
        assert _ids(rank_candidates(f"{CRITERION} and provider = alpha", {}, providers=[alpha, beta])) == [
            ("alpha", "a-mid", 1), ("alpha", "a-weak", 2),
        ]

    def test_require_names_itself_in_the_refusal(self, team):
        alpha, beta = team
        with pytest.raises(ModelUnavailable, match=r"REQUIRE"):
            rank_candidates(f"{CRITERION} and provider = alpha and price.in < 0.5",
                            {}, providers=[alpha, beta])

    def test_exclude_drops_only_that_provider(self, team):
        alpha, beta = team
        assert _ids(rank_candidates(f"{CRITERION} and provider != beta", {}, providers=[alpha, beta])) == [
            ("alpha", "a-mid", 1), ("alpha", "a-weak", 2),
        ]

    def test_prefer_reorders_but_never_drops_the_rest(self, team):
        alpha, beta = team
        # b-strong outranks everything on raw score; PREFER alpha still brings alpha's candidates
        # first, but beta stays reachable as a fallback rather than disappearing.
        candidates = rank_candidates(f"{CRITERION} and provider ~ alpha", {}, providers=[alpha, beta])
        assert _ids(candidates) == [("alpha", "a-mid", 1), ("alpha", "a-weak", 2), ("beta", "b-strong", 0)]

    def test_no_provider_constraint_is_unaffected(self, team):
        alpha, beta = team
        assert _ids(rank_candidates(CRITERION, {}, providers=[alpha, beta])) == [
            ("beta", "b-strong", 0), ("alpha", "a-mid", 1), ("alpha", "a-weak", 2),
        ]

    @pytest.mark.asyncio
    async def test_a_required_provider_actually_runs_the_agent(self, team, tmp_path, monkeypatch):
        alpha, beta = team
        use_policy(monkeypatch, agents={"tester": f"{CRITERION} and provider = alpha"},
                   reasoning={"tester": "medium"})
        run = await run_agent(None, "t", agent="tester", cwd=str(tmp_path), mesh=False)
        await asyncio.wait_for(run.wait(), 30)
        saved = reg.get_run(run.run_id)
        assert saved.provider == "alpha"

    @pytest.mark.asyncio
    async def test_a_required_provider_that_cannot_run_refuses_naming_require(self, team, tmp_path, monkeypatch):
        alpha, beta = team
        use_policy(monkeypatch, agents={"tester": f"{CRITERION} and provider = alpha and price.in < 0.5"},
                   reasoning={"tester": "medium"})
        with pytest.raises(ModelUnavailable, match=r"REQUIRE"):
            await run_agent(None, "t", agent="tester", cwd=str(tmp_path), mesh=False)


#: (role's relation, expected winner): « strong » 60 points at $16/M, « mid » 55 at $4/M, « cheap » 30 at $0.2/M.
RELATION_WEIGHTS = {
    "cost ignored: the best score": (ModelRelation(cost=0), "strong"),
    "the default trade": (ModelRelation(), "mid"),
    "leaning cost: the cheapest model within its points per doubling": (ModelRelation(cost=6), "cheap"),
}


@pytest.mark.parametrize(("relation", "winner"), RELATION_WEIGHTS.values(), ids=RELATION_WEIGHTS.keys())
def test_the_roles_weights_pick_the_model_never_a_name(team, scored, monkeypatch, relation, winner):
    """Owner 2026-11-16: « find the correct relations to make efficient models be chosen, so no hardcoding / deactivating
    models » and « the rules should be online, not local ! »: the role's online weights alone move the pick."""
    alpha, beta = team
    rows = [("vendor-a", "strong", 60, 8, 40), ("vendor-a", "mid", 55, 2, 10), ("vendor-a", "cheap", 30, 0.1, 0.5)]
    with scored("aa.coding_index", rows):
        use_policy(monkeypatch, model_relation={"tester": relation})
        ranking = rank("aa.coding_index", {}, providers=[alpha, beta], role="tester")
    assert ranking.candidates[0].model == winner
    assert sorted(c.model for c in ranking.candidates) == sorted(row[1] for row in rows)


def test_a_further_criterion_adds_its_weighted_points(team, scored, monkeypatch):
    """A measure beyond the ranked one (`ModelRelation.criteria`, a future slider) adds weight × its points out of 100."""
    alpha, beta = team
    with scored("aa.coding_index", [("vendor-a", "a", 50, 2, 10), ("vendor-a", "b", 49, 2, 10)]):
        Benchmark.by_id("mmmu_pro")._measured.update({"b": 0.9, "a": 0.1})
        use_policy(monkeypatch, model_relation={"tester": ModelRelation(cost=3.5, criteria=({"name": "aa.mmmu_pro", "weight": 0.5},))})
        ranking = rank("aa.coding_index", {}, providers=[alpha, beta], role="tester")
    assert [c.model for c in ranking.candidates] == ["b", "a"]


#: A tier (`ModelTier`, a profile of the catalog) only `b-strong` clears, and one `a-weak` falls below.
TIER = "cap.vlm and price.in < 0.5"
TIER_WIDE = "cap.vlm and price.in <= 1"


@pytest.mark.asyncio
async def test_a_tier_role_never_starts_below_its_rule_when_every_clearing_model_is_unavailable(team, tmp_path, monkeypatch):
    """Owner 2026-11-29 « They should be running on opus... haiku popping up »: the one model the role's tier clears cannot start
    here (its CLI is missing); the alpha CLI is signed in and runs the models below the rule, and none of them is started: the
    start is refused naming the model that clears it."""
    use_policy(monkeypatch, agents={"tester": "@critical"}, profiles={"critical": TIER})
    _Beta.installed = False
    with pytest.raises(ModelUnavailable) as caught:
        await run_agent(None, "t", agent="tester", cwd=str(tmp_path), mesh=False)
    assert "beta/b-strong" in str(caught.value) and "alpha/" not in str(caught.value)
    assert not [run for run in reg.list_runs() if run.provider == "alpha"]


@pytest.mark.asyncio
async def test_an_agents_model_below_its_roles_rule_is_refused_a_persons_is_honoured(team, tmp_path, monkeypatch):
    """`--model a-weak` from an agent run (a parent) for a role whose tier `a-weak` does not clear: refused, nothing starts; one it
    clears is honoured first. The same `--model` typed by a person (no run above the start) runs as asked."""
    use_policy(monkeypatch, agents={"tester": "@critical"}, profiles={"critical": TIER_WIDE})
    parent = register_run("parent-run", agent="main")
    with pytest.raises(ModelUnavailable, match="below the rule of role 'tester'"):
        await run_agent(None, "t", agent="tester", cwd=str(tmp_path), mesh=False, model="a-weak", parent_run_id=parent.run_id)
    assert not [run for run in reg.list_runs() if run.run_id != parent.run_id]
    with pytest.raises(ModelUnavailable, match="below the rule"):   # a parent this computer holds no record of is still an agent's start
        await run_agent(None, "t", agent="tester", cwd=str(tmp_path), mesh=False, model="a-weak", parent_run_id="no-such-run")
    cleared = await run_agent(None, "t", agent="tester", cwd=str(tmp_path), mesh=False, model="a-mid", parent_run_id=parent.run_id)
    await asyncio.wait_for(cleared.wait(), 30)
    assert reg.get_run(cleared.run_id).model == "a-mid"
    typed = await run_agent(None, "t", agent="tester", cwd=str(tmp_path), mesh=False, model="a-weak")
    await asyncio.wait_for(typed.wait(), 30)
    assert reg.get_run(typed.run_id).model == "a-weak"


#: Every door an agent asks a start through -> what its caller reads: (exit code or None, stdout / the tool's answer, stderr).
async def _by_cli(capsys, **asked):
    try:
        await asyncio.to_thread(cli_spawn.agents_spawn, "t", session_id="s1", **asked)   # its own loop, as a terminal's
        code = 0
    except SystemExit as stopped:
        code = stopped.code
    said = capsys.readouterr()
    return code, said.out, said.err


async def _by_tool(capsys, **asked):
    said = await tools_agents.agent_spawn("t", session_id="s1", **asked)
    return (2, "", said) if said.startswith("ERROR") else (0, said, "")


@pytest.mark.asyncio
@pytest.mark.parametrize("door", [_by_cli, _by_tool])
@pytest.mark.parametrize(("model", "rule", "refused"), [
    pytest.param("a-weak", TIER_WIDE, "'a-weak' is below the rule of role 'tester', which ranks beta/b-strong, alpha/a-mid first: an agent starts "
                 "a role only on a model its rule ranks; leave --model out to run its first one", id="below-the-rule"),
    pytest.param("a-mid", TIER_WIDE, None, id="ranked"),
    pytest.param(None, TIER_WIDE, None, id="none-asked"),
    pytest.param("a-mid", "cap.vlm and price.in < 0.01", None, id="a-rule-nothing-clears-is-the-starts-to-say"),
])
async def test_a_model_below_the_rule_is_refused_at_the_call_with_every_place_taken(team, tmp_path, monkeypatch, capsys, door, model, rule, refused):
    """2026-12-21: with no place free, two spawns printed an id and exited 0, then the line refused their `--model` 100 seconds later, their
    caller having said « spawned ». The call itself refuses, in the words the start says: no id, no place, no record; any other
    spawn waits in line under its id as before."""
    use_policy(monkeypatch, run_module, spawn_line, agents={"tester": rule})
    parent = register_run("parent-run", agent="main", cwd=str(tmp_path), session_id="s1")
    monkeypatch.setenv("GALAIUS_PARENT_RUN_ID", parent.run_id)
    monkeypatch.setattr(spawn_line.SpawnLine, "_admits", lambda self, places, parent, first, behind: False)
    monkeypatch.setattr(spawn_line.SpawnLine, "_hold", lambda self, run_id, spawn, asker: None)
    monkeypatch.setattr(overflow, "take", lambda line, admission, spawn: (admission, None))
    monkeypatch.setattr(_Alpha, "valid_definition", lambda self, agent: True)
    code, out, err = await door(capsys, agent="tester", cwd=str(tmp_path), **({"model": model} if model else {}))
    places = spawn_line.SpawnLine.here()._places_seen()
    assert [run.run_id for run in reg.list_runs()] == [parent.run_id]
    if refused is None:
        assert code == 0 and [place.spawn.model for place in places] == [model] and places[0].run_id in out
        return
    assert (code, out, places) == (2, "", []) and refused in err
    with pytest.raises(ModelUnavailable) as started:   # word for word what its start says
        await run_agent(None, "t", agent="tester", cwd=str(tmp_path), mesh=False, model=model, parent_run_id=parent.run_id)
    assert str(started.value) == refused


def test_a_persons_own_model_is_never_judged_at_the_call(team, monkeypatch):
    use_policy(monkeypatch, agents={"tester": TIER_WIDE})
    monkeypatch.delenv("GALAIUS_PARENT_RUN_ID", raising=False)
    run_module.refuse_model("a-weak", agent="tester")
    with pytest.raises(ModelUnavailable, match="below the rule of role 'tester'"):
        run_module.refuse_model("a-weak", agent="tester", parent_run_id="no-such-run")


def test_a_community_agents_model_is_held_to_its_callers_role(team, tmp_path, monkeypatch):
    use_policy(monkeypatch, agents={"tester": TIER_WIDE})
    alpha, _ = team
    monkeypatch.setattr(_Alpha, "confines_tools", True, raising=False)
    monkeypatch.setattr(run_module, "program_providers", lambda: [alpha])
    parent, entry = register_run("parent-run", agent="tester", cwd=str(tmp_path)), SimpleNamespace(role=None)
    run_module.refuse_model("a-mid", parent_run_id=parent.run_id, community=entry)
    with pytest.raises(ModelUnavailable, match="'a-weak' is below the rule of role 'tester', which ranks alpha/a-mid first"):
        run_module.refuse_model("a-weak", parent_run_id=parent.run_id, community=entry)
