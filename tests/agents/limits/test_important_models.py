"""The model an important conversation or agent runs on: its role's table read at the effort its turn thinks at, walked over his
logins with what is shut on each. Owner 2026-11-29 « Most agents run on Sonnet 5.5... They should be running on opus... For
important things... we need much intelligence ! »; 2026-11-20 « If fable is not available it should fallback. »; 2026-12-22 « why
do i have sonnet in the ... project ? »: a board lists one model at several efforts, the ranking read each at its best one, so a
cheap model's top-effort number outranked a stronger model at the effort the turn really ran at.

One engine: a field of models (`BOARD`, `PRICES`), a rule, an effort and a shut state in; the unit the walk takes out."""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from galaius_core import ModelRelation

import galaius.agents.run as run_module
from galaius.agents import registry as reg
from galaius.agents.limits import quota, walk
from galaius.agents.limits.walk import Unit
from galaius.agents.run import ModelUnavailable, RoleTable, rank
from galaius.catalog import models as model_catalog
from tests.agents.limits.test_start_logins import login, starts  # noqa: F401 — the start fixture
from tests.support.agents import ScriptedProvider, read_usage, use_policy
from tests.support.models import catalog_of, model

#: What a board measured, per (model, effort): « top » the strongest and dearest, « strong » the newest of the tier under it, measured
#: at one effort only, « prior » that tier's earlier model, « mid » the cheaper tier's newest, level with « strong » at its top effort.
BOARD: dict[tuple[str, str], float] = {
    ("top", "low"): 54, ("top", "medium"): 56, ("top", "high"): 62, ("top", "xhigh"): 62, ("top", "max"): 65,
    ("strong", "medium"): 59,
    ("prior", "low"): 35, ("prior", "medium"): 48, ("prior", "high"): 52, ("prior", "xhigh"): 57, ("prior", "max"): 58,
    ("mid", "low"): 46, ("mid", "max"): 59,
    ("small", "high"): 38,
}
#: $ per million tokens.
PRICES = {"top": 16.0, "strong": 8.0, "prior": 8.0, "mid": 4.0, "small": 1.0}

A, B = uuid4(), uuid4()
#: His logins, in the order a start walks them: this PC's own, then his two subscriptions.
LOGINS: tuple[UUID | None, ...] = (None, A, B)
OPEN_RULE, BAR_RULE = "aa.intelligence", "aa.intelligence >= 93%"


class _Cli(ScriptedProvider):
    name = "alpha"
    binary = "alpha-cli"
    native_providers = frozenset({"vendor-a"})
    verified = True

    def available(self):
        return True


@pytest.fixture
def field(monkeypatch: pytest.MonkeyPatch):
    """`field(rule, effort, cost)`: role `tester`'s rows, the ones clearing `rule` then the ones under it, read at `effort`."""
    cli = _Cli()
    monkeypatch.setattr("galaius.agents.providers.PROVIDERS", {"alpha": cli})
    monkeypatch.setattr("galaius.agents.run.PROVIDERS", {"alpha": cli})
    monkeypatch.setattr(reg, "PROVIDERS", {"alpha": cli})
    monkeypatch.setattr(model_catalog, "_measured", lambda path=None: dict(BOARD))
    monkeypatch.setattr(walk, "logins_from", lambda provider, first: list(LOGINS))
    monkeypatch.setattr(run_module.Subscription, "signed_in", staticmethod(lambda login: True))
    quota.forget()

    def rows(rule: str, effort: str, cost: float = 3.5) -> tuple[tuple[reg.LaunchCandidate, ...], tuple[reg.LaunchCandidate, ...]]:
        use_policy(monkeypatch, agents={"tester": rule}, reasoning={"tester": effort}, model_relation={"tester": ModelRelation(cost=cost)})
        return RoleTable(agent="tester", rule=rule, weights="", environment={}, providers=[cli], among={}, effort=effort).ranked

    best = {name: max(value for (row, _), value in BOARD.items() if row == name) for name in PRICES}
    with catalog_of(*(model(id=name, provider="vendor-a", score=best[name], input_cost=price, output_cost=price) for name, price in PRICES.items())):
        yield rows


def _shut(name: str, logins: tuple[UUID | None, ...]) -> None:
    """`name` cannot take a turn on `logins`: its vendor refused that model there (the login's other models still run)."""
    for login in logins:
        quota.record_refusal("alpha", name, subscription=login)


def _unit(ranked: tuple[tuple[reg.LaunchCandidate, ...], tuple[reg.LaunchCandidate, ...]]) -> tuple[str, UUID | None]:
    step = walk.walk(Unit(row.provider, row.model, login) for row in (*ranked[0], *ranked[1]) for login in LOGINS)
    assert step is not None and step.open
    return step.unit.model, step.unit.login


#: member: (rule, effort, points a doubling of price must buy, {model: logins it is shut on}, the unit its next turn takes).
MEMBERS = {
    # The two rows that fell to « mid » while every model was read at its best effort: « mid » 59 at max outranked « strong » 59.
    "a project's conversation, the top model shut on every login: the tier under it, never the cheaper one":
        (OPEN_RULE, "high", 3.5, {"top": LOGINS}, ("strong", None)),
    "a maker a manager started, its rule's one row shut everywhere: the strongest row under the rule":
        (BAR_RULE, "high", 3.5, {"top": LOGINS}, ("strong", None)),
    "his own conversation, the top model open on one login only: that login, whatever else is open":
        (OPEN_RULE, "high", 1.5, {"top": (None, A)}, ("top", B)),
    "another project's conversation, the top and the newest of the next tier shut: that tier's earlier model":
        (OPEN_RULE, "high", 3.5, {"top": LOGINS, "strong": LOGINS}, ("prior", None)),
    "a critic, its rule's row shut and the next one open on his second subscription alone: there":
        (BAR_RULE, "high", 3.5, {"top": LOGINS, "strong": (None, A)}, ("strong", B)),
    "nothing shut: the rule's own first row":
        (BAR_RULE, "high", 3.5, {}, ("top", None)),
}


@pytest.mark.parametrize(("rule", "effort", "cost", "shut", "unit"), MEMBERS.values(), ids=MEMBERS.keys())
def test_an_important_turn_takes_the_strongest_model_open_at_its_own_effort(field, rule, effort, cost, shut, unit) -> None:
    for name, logins in shut.items():
        _shut(name, logins)
    assert _unit(field(rule, effort, cost)) == unit


#: effort: the order of the rows under the bar. A model is read at the hardest effort it was measured at within the turn's own; one
#: measured only above it, at the least of those (never more than it was shown to reach).
ORDERS = {
    "low": ["strong", "mid", "small", "prior"],   # « strong » was measured at medium only: that number, the least it is known for
    "high": ["strong", "prior", "mid", "small"],
    "max": ["mid", "strong", "prior", "small"],   # level at their top effort: the cheaper one leads, as the cost relation says
    "": ["mid", "strong", "prior", "small"],      # no effort known: each at its best, as before
}


@pytest.mark.parametrize(("effort", "order"), ORDERS.items(), ids=[name or "unknown" for name in ORDERS])
def test_a_row_is_ranked_at_the_effort_the_turn_thinks_at(field, effort: str, order: list[str]) -> None:
    _, under = field(BAR_RULE, effort)
    assert [row.model for row in under] == order


def test_the_effort_a_role_runs_at_is_the_one_its_ranking_reads(field) -> None:
    """`rank` asked for a role and no effort reads the role's own (`Policy.effort_for`): the list a person is shown is the one that runs."""
    field(OPEN_RULE, "high")
    cli = run_module.PROVIDERS["alpha"]
    assert [c.model for c in rank(OPEN_RULE, {}, providers=[cli], role="tester").candidates][:2] == ["strong", "top"]
    assert [c.model for c in rank(OPEN_RULE, {}, providers=[cli], role="tester", effort="max").candidates][:2] == ["mid", "top"]


#: what is shut: (the model an agent names, whether its role's rule lets it start there).
NAMED = {
    "the rule's row open: a name under it is a step down": ({}, "strong", False),
    "the rule's row shut everywhere: the row the role itself would start on may be named": ({"top": LOGINS}, "strong", True),
    "…and one under that row may not": ({"top": LOGINS}, "prior", False),
    "…until the rows above it are shut too: the walk and the name read one order": ({"top": LOGINS, "strong": LOGINS}, "prior", True),
    "the rule's own row is always its own": ({"top": LOGINS}, "top", True),
}


@pytest.mark.parametrize(("shut", "named", "starts"), NAMED.values(), ids=NAMED.keys())
def test_an_agent_may_name_any_row_down_to_the_one_its_role_would_start_on(field, shut, named: str, starts: bool) -> None:
    """2026-12-22: an agent's `--model` naming the tier under the top was refused « below the rule » while the same rule, its rows shut,
    started the role twice on a model ranked under the one named."""
    for name, logins in shut.items():
        _shut(name, logins)
    clearing, under = field(BAR_RULE, "high")
    table = RoleTable(agent="tester", rule=BAR_RULE, weights="", environment={}, providers=[run_module.PROVIDERS["alpha"]], among={}, effort="high")
    if starts:
        assert [row.model for row in table.asked(named, by_agent=True)] == [named]
        assert table.walked(named, by_agent=True)[0].model == named
    else:
        with pytest.raises(ModelUnavailable, match="below the rule"):
            table.asked(named, by_agent=True)
    assert [row.model for row in table.asked(named, by_agent=False)] == [named], "a person's own choice is never second-guessed"
    assert run_module.rule_reach(clearing, under, opens=lambda row: True) == clearing


def test_a_row_the_programs_own_list_leaves_out_is_as_closed_to_a_name_as_to_the_walk(field, monkeypatch: pytest.MonkeyPatch) -> None:
    """2026-12-22: the rule's second row was a model the program on the login a start takes does not list; the start passed it over
    and ran a lower row, while the name check counted it open (on another login, one with no list read) and refused that same
    lower row « below the rule »."""
    monkeypatch.setattr(walk, "served_by", lambda provider, login, environment: None if login else frozenset({"strong", "prior", "mid", "small"}))
    monkeypatch.setattr(run_module, "resolve_model", lambda model, env, *, provider, weights="": ({}, model))
    monkeypatch.setattr(walk, "PROVIDERS", run_module.PROVIDERS)
    field(BAR_RULE, "high")
    table = RoleTable(agent="tester", rule=BAR_RULE, weights="", environment={}, providers=[run_module.PROVIDERS["alpha"]], among={}, effort="high")
    assert [row.model for row in table.asked("strong", by_agent=True)] == ["strong"]
    with pytest.raises(ModelUnavailable, match="below the rule"):
        table.asked("prior", by_agent=True)


#: how the family's block was put: whether an answer of one of its models on that login ends it.
POOL_BLOCKS = {
    "the vendor refused the family and named its reopening: it answers again, the refusal is over": (False, True),
    "the family read at his stop: an answer under 100 % is no reading, his stop stands": (True, False),
}


@pytest.mark.parametrize(("at_his_stop", "ends"), POOL_BLOCKS.values(), ids=POOL_BLOCKS.keys())
def test_an_answer_ends_the_pool_refusal_it_disproves_and_never_his_stop(at_his_stop: bool, ends: bool) -> None:
    quota.forget()
    reopening = datetime.now(UTC) + timedelta(days=2)
    if at_his_stop:
        quota.hold_pool("claude", "fable", until=reopening.timestamp(), subscription=A)
    else:
        quota.record_refusal("claude", "claude-fable-fixture", said=f"You've hit your Fable limit · resets {reopening:%b} {reopening.day}, 8pm (UTC)", subscription=A)
    assert (entry := quota.shut("claude", "claude-fable-fixture", subscription=A)) is not None and entry.family == "fable"
    quota.served("claude", "claude-fable-fixture", subscription=A)
    assert (quota.shut("claude", "claude-fable-fixture", subscription=A) is None) is ends


async def test_a_start_takes_no_login_its_model_is_shut_on_while_a_lower_row_can_run(starts, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """The rule's row shut on every login of his: the start runs the next row, on a login that row is open on; with that one shut
    too, the first row is asked all the same (what this PC remembers is never why nothing runs)."""
    spare = login("b")
    read_usage(None, 10)
    monkeypatch.setattr(run_module, "resolve_model", lambda model, env, *, provider, weights="": ({}, model))
    monkeypatch.setattr(run_module, "rank_candidates", lambda rule, env, *, providers, weights="", role=None, among=None, effort=None: (
        reg.LaunchCandidate(provider="claude", model="fixture-model", rank=0), reg.LaunchCandidate(provider="claude", model="lower-model", rank=1)))
    for subscription in (None, spare.id):
        quota.record_refusal("claude", "fixture-model", subscription=subscription)
    quota.record_refusal("claude", "lower-model", subscription=None)
    run, folder = await starts()
    assert (run.model, run.subscription_id, folder) == ("lower-model", spare.id, str(spare.folder))
    assert [(skip.candidate.model, skip.reason) for skip in run.skipped] == [("fixture-model", "quota_exceeded")]
    quota.record_refusal("claude", "lower-model", subscription=spare.id)
    run, _ = await starts()
    assert run.model == "fixture-model", "every row shut on every login: the first is asked, never a start refused for a note"


#: The board as read 2026-12-22, per (model, effort): the figures his conversations are really ranked on. One cheaper tier level with a
#: stronger one at its top effort, one model measured at a single effort, one earlier model no row measures (its catalogue score alone).
FABLE, OPUS, OPUS_BEFORE, SONNET = "claude-fable-5-2", "claude-opus-5-6", "claude-opus-5-5", "claude-sonnet-5-6"
READ_BOARD: dict[tuple[str, str], float] = {
    **{(FABLE, effort): score for effort, score in {"low": 54, "medium": 54, "high": 62, "xhigh": 62, "max": 65}.items()},
    (OPUS, "medium"): 59,
    **{(OPUS_BEFORE, effort): score for effort, score in {"low": 35, "medium": 48, "high": 52, "xhigh": 57, "max": 55}.items()},
    (SONNET, "low"): 46, (SONNET, "max"): 59,
}
#: Its price ($ per million tokens, in and out: 16, 8, 8, 4 and 10 blended) and the score its catalogue row carries.
READ_ROWS = {FABLE: ((8.0, 40.0), 65), OPUS: ((4.0, 20.0), 59), OPUS_BEFORE: ((4.0, 20.0), 57), SONNET: ((2.0, 10.0), 59), "claude-opus-4-7": ((5.0, 25.0), 57.3)}
#: The rules those roles hold: a price floor names the tier they run on, the cheaper ones standing last (`Criteria.fallbacks`).
RULES = {"conversation": "aa.intelligence and price.in >= 4", "maker": "aa.intelligence >= 93% and price.in >= 4 and provider ~ alpha"}
#: what he meets: ({model: logins it is shut on}, models the catalogue lacks, the unit owed by kind of run, or by kind and effort). A
#: conversation takes the best of the two strong tiers by his formula (2026-10-05 « intelligence vs costs ») at its effort: the newest
#: Opus ahead of an open Fable, but at « max », where Fable's points are worth their price.
STATES = {
    "fable open on one login": ({FABLE: (None, A)}, (), {"maker": (FABLE, B), "conversation": (OPUS, None), ("conversation", "max"): (FABLE, B)}),
    "fable shut everywhere": ({FABLE: LOGINS}, (), {"maker": (OPUS, None), "conversation": (OPUS, None)}),
    "fable shut, opus open on one login": ({FABLE: LOGINS, OPUS: (None, A)}, (), {"maker": (OPUS, B), "conversation": (OPUS, B)}),
    "fable shut, no opus 5.6 listed": ({FABLE: LOGINS}, (OPUS,), {"maker": (OPUS_BEFORE, None), "conversation": (OPUS_BEFORE, None)}),
    "nothing shut": ({}, (), {"maker": (FABLE, None), "conversation": (OPUS, None), ("conversation", "max"): (FABLE, None)}),
}
CELLS = [(kind, effort, state) for state in STATES for kind in RULES for effort in ("low", "medium", "high", "xhigh", "max")]


@pytest.fixture
def read_field(field, monkeypatch: pytest.MonkeyPatch):
    """`read_field(kind, effort, state)`: the table of that kind of run on the figures read, what the state shuts being shut."""
    monkeypatch.setattr(model_catalog, "_measured", lambda path=None: dict(READ_BOARD))

    def table(kind: str, effort: str, state: str) -> RoleTable:
        shut, absent, _ = STATES[state]
        for name, logins in shut.items():
            _shut(name, logins)
        rule = RULES[kind]
        with catalog_of(*(model(id=name, provider="vendor-a", score=score, input_cost=cost_in, output_cost=cost_out)
                          for name, ((cost_in, cost_out), score) in READ_ROWS.items() if name not in absent)):
            field(rule, effort)
            read = RoleTable(agent="tester", rule=rule, weights="", environment={}, providers=[run_module.PROVIDERS["alpha"]], among={}, effort=effort)
            read.ranked  # noqa: B018 — read while this catalogue stands
        return read
    return table


@pytest.mark.parametrize(("kind", "effort", "state"), CELLS)
def test_never_the_cheaper_tier_unless_named_and_the_unit_owed(read_field, kind: str, effort: str, state: str) -> None:
    unit = _unit(read_field(kind, effort, state).ranked)
    assert "sonnet" not in unit[0], "a stronger model is open"
    owed = STATES[state][2]
    assert unit == owed.get((kind, effort), owed[kind])


@pytest.mark.parametrize("effort", ("low", "medium", "high", "xhigh", "max"))
@pytest.mark.parametrize("kind", RULES)
def test_the_cheaper_tier_stands_last_and_still_runs_once_nothing_dearer_can(read_field, kind: str, effort: str) -> None:
    """Owner 2026-11-20 « The harness should never dissalow if i have any form of usage »: the floor is an order, never a wall."""
    for name in READ_ROWS:
        if name != SONNET:
            _shut(name, LOGINS)
    clearing, under = read_field(kind, effort, "nothing shut").ranked
    assert [row.model for row in (*clearing, *under)][-1] == SONNET and _unit((clearing, under)) == (SONNET, None)


@pytest.mark.parametrize(("kind", "effort", "state"), CELLS)
def test_a_model_the_walk_takes_is_never_refused_by_name(read_field, kind: str, effort: str, state: str) -> None:
    table = read_field(kind, effort, state)
    taken = next(row for row in table.walked(None, by_agent=True) if run_module._row_open(row, environment={}))
    reach = run_module.rule_reach(*table.ranked, opens=lambda row: run_module._row_open(row, environment={}))
    assert run_module._clearing((taken,), reach, agent="tester", asked=taken.model) == (taken,)
