"""Spawn an agent CLI and supervise it: stream its events, persist them, record how it ended.

Child leads its own process tree (``process_group_options``): stopping a run must end the whole
tree, else killing just the parent orphans its spawned subprocesses. Same reason sandbox does it
(#92).
"""

import asyncio
from collections import deque
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
import functools
import hashlib
import itertools
import json
import logging
import math
import os
import re
import shutil
import sys
import threading
import time
import uuid
from uuid import UUID
import contextlib
from pathlib import Path
import subprocess
import tempfile
from collections.abc import Callable, Iterable
from types import EllipsisType
from typing import BinaryIO, ClassVar, Mapping, Sequence
from galaius.account.caller import Caller
from galaius.config.settings import Config
from galaius_core import IMAGE_TYPES, AgentRefusals, AgentRevisionRef, Coded, LaunchSkipReason, NoCandidate, PassedOverCandidate, ReasoningLevel, SubscriptionCap, SubscriptionChoices, SubscriptionLimits
from pydantic import BaseModel, ConfigDict

from galaius.agents.limits import admission
from galaius.agents import agent_queue
from galaius.agents.turns import deciding, parking
from galaius.agents import registry as reg
from galaius.agents.limits import usage_asks, walk
from galaius.agents.limits import quota
from galaius.agents.catalog import relations
from galaius.agents import run_folder
from galaius.agents.gateway.tool_gateway import ToolGateway
from galaius.agents.catalog.entries import AgentCatalog
from galaius.agents.catalog.connection import CatalogConnection, RoleAbsent
from galaius.agents.catalog import community as community_agents
from galaius.agents.catalog.community import LENT_TOOLS, REQUEST_TOOL, CommunityAgent
from galaius.agents.limits.ceiling import contained, settled_config
from galaius.agents.transport.events import model_spoke, stream_lines
from galaius.isolation.fence import TOOLS_PIPE, TOOLS_SOCKET, FenceSpec, available, fenced, inside_environment
from galaius.host.processes import process_group_options, spawnable
from galaius.agents.policy import TOOL_PREFIX, Policy
from galaius.agents.catalog.profiles import overlay_for, profiles_from
from galaius.agents.providers import EVERY_OWN_TOOL, PROJECT_SETTINGS_OFF, PROVIDERS, AgentProvider, program_providers, ClaudeTurnSettings, folder_hook, UnsupportedToolPolicy, fits_argv, validate_denied_tools, _safe_process_detail
from galaius.agents.catalog.vocabulary import TouchScope
from galaius.agents.model_family import listed_as
from galaius.agents.limits.subscriptions import RunSubscription, Subscription, SubscriptionCapped, SubscriptionRefused
from galaius.agents.limits.warm import WarmStart
from galaius.agents.catalog.server_ranking import ServerRanking, ServerRankingUnavailable
from galaius.catalog.criteria import Criteria, CriteriaError, Valued, ValueRule, Variables
from galaius.catalog.models import context_window_of, live_scores
from galaius.models.registry import Model
from galaius.models.capability import ModelCapability
from galaius.prompts.projection import coordinator_instructions, unloaded_rules
from galaius.runtime import config
from galaius.host.uploads import Sender, paced
from galaius.host.windowless import console_python
from galaius.mcp.announcement import GatewayServed, McpAnnouncement


log = logging.getLogger(__name__)


@dataclass(frozen=True)
class _SkipDecision:
    code: LaunchSkipReason
    message: str


def _skip(code: LaunchSkipReason, message: str) -> _SkipDecision:
    """Keep stable machine code and human sentence together at refusal point."""
    return _SkipDecision(code, message)


def _skip_record(
    candidate: reg.LaunchCandidate, decision: _SkipDecision, *, until: float | None = None,
) -> reg.SkippedCandidate:
    return reg.SkippedCandidate(candidate=candidate, reason=decision.code, message=decision.message, until=until)


def _vendor_words(said: str) -> str:
    """The vendor's own sentence about the refusal, one line, clipped."""
    found = quota.UNSUPPORTED.search(said)
    if found is None:
        return "no detail"
    start = said.rfind("\n", 0, found.start()) + 1
    line = said[start:said.find("\n", found.end()) if said.find("\n", found.end()) != -1 else len(said)]
    return " ".join(line.split())[:200]


def _unsupported_message(candidate: reg.LaunchCandidate, detail: str) -> str:
    """What the walk tells the run about a model the vendor refuses to this login."""
    return f"model intent: {candidate.provider}/{candidate.model} is refused for this login by the vendor ({detail})."


def _quota_message(provider: str, model: str, said: str, until: float) -> str:
    """What the walk tells the run about a refused candidate: the window the vendor named, if any,
    and when this machine tries the model again."""
    refusal = quota.Refusal.read(said, now=time.time()) if said else None
    window = (refusal.window if refusal is not None else "") or "usage-limit window"
    clears = datetime.fromtimestamp(until, UTC).isoformat(timespec="seconds")
    return (
        f"quota intent: {provider}/{model} exhausted {window}; tried again after {clears}. "
        "Retry then, or choose another provider/model."
    )



def resolve_model(
    model: str | None,
    env: dict[str, str],
    available_only: bool = True,
    provider: AgentProvider | None = None,
    weights: str = "",
) -> tuple[dict[str, str], str | None]:
    """Split a model id into (env overlay, what the vendor CLI should be asked for).

    A `provider/name` id says two things: WHERE to send the request, WHICH model to ask for. CLI
    understands only the second — hand it `ollama/deepseek-v4-pro:cloud` and it can't resolve
    anything; a company file doing exactly that once broke every researcher dispatch at startup,
    reverted and blamed elsewhere. Real cause: only a NAMED profile should ever go through this
    split.

    Unrecognised ids pass through untouched, deliberately: a bare `claude-sonnet-5` means the
    vendor's own endpoint; guessing an endpoint for an unknown prefix would send credentials
    somewhere unchosen.
    """
    if not model:
        return {}, None
    model = _resolve_criteria(model, available_only, env, provider, weights)
    overlay = overlay_for(model, env)
    if not overlay:
        return {}, model
    # ANTHROPIC_MODEL (Claude Code, native env read) or OPENAI_MODEL (routed through Codex's
    # argv, see providers.py) — whichever wire protocol this model's provider speaks; the prefix
    # is ours, never the CLI's, so either way the bare name is what reaches the vendor binary.
    return overlay, overlay.get("ANTHROPIC_MODEL") or overlay.get("OPENAI_MODEL") or model


class Ranking(BaseModel):
    """A launch's ordered candidates, and each ranked model's numbers under the cost relation (`ValueRule`)."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    candidates: tuple[reg.LaunchCandidate, ...]
    #: Score, price and value of each model the relation ordered, in launch order; empty for a plain model id or a rule
    #: the relation cannot read (`Criteria.value_score`).
    valued: tuple[Valued, ...] = ()


def rank_candidates(
    model: str, env: dict[str, str], *, providers: Sequence[AgentProvider], weights: str = "",
    role: str | None = None, among: Mapping[str, Sequence[UUID]] | None = None, effort: str | None = None,
) -> tuple[reg.LaunchCandidate, ...]:
    """The ordered (CLI, model) list a launch walks — see :func:`rank`."""
    return rank(model, env, providers=providers, weights=weights, role=role, among=among, effort=effort).candidates


def rank_below(
    model: str, env: dict[str, str], *, providers: Sequence[AgentProvider], weights: str = "",
    among: Mapping[str, Sequence[UUID]] | None = None, above: Sequence[reg.LaunchCandidate] = (), effort: str = "",
) -> tuple[reg.LaunchCandidate, ...]:
    """The rows a launch walks once none of `above`, the ones clearing the rule `model`, can take it: the rule without its quality
    floors, best score first, its price caps, capabilities and program clauses kept, then without its price floor, step by step
    (`Criteria.fallbacks`); () for a rule with none or a plain model id. The floor is the role's first choice, never a wall (owner 2026-11-25 « if top models aren't available, we select
    the ones under it until we find one »; 2026-12-21: every start asking for the top 7 % waited nine hours for Fable, Opus open).
    A rule no model of the whole catalogue clears is a mistake in the rule, said as such: nothing stands under it.
    `effort`: the effort the run thinks at, the one each row's score is read at (`rank`).
    A list apart: what a role's rule clears is still what the screens count and what an agent's `--model` may name (`_clearing`)."""
    policy = load_policy() if model.startswith("@") else None
    rule = policy.rule(model) if policy is not None else model
    if not is_criterion(rule):
        return ()
    try:
        criteria = Criteria.parse(rule)
        steps = criteria.fallbacks()
        if not steps or (not above and not criteria.qualifying(available_only=False)):
            return ()
    except CriteriaError as error:
        log.info("no row under %r: %s", rule, error)
        return ()
    listed = {(row.provider, row.model) for row in above}
    after = max((row.rank for row in above), default=-1) + 1
    found: list[reg.LaunchCandidate] = []
    for lower in steps:
        try:
            rows, _ = _ranked_candidates(str(lower), env, providers=providers, weights=weights, policy=policy, among=among, value=None, effort=effort)
        except (CriteriaError, ModelUnavailable) as error:   # this step holds none: the next one may
            log.info("no row under %r at %r: %s", rule, str(lower), error)
            continue
        fresh = [row.model_copy(update={"rank": row.rank + after}) for row in rows if (row.provider, row.model) not in listed]
        found.extend(fresh)
        listed |= {(row.provider, row.model) for row in fresh}
        after = max((row.rank for row in fresh), default=after - 1) + 1
    return tuple(found)


def rank(
    model: str, env: dict[str, str], *, providers: Sequence[AgentProvider], weights: str = "",
    role: str | None = None, policy: Policy | None = None, among: Mapping[str, Sequence[UUID]] | None = None,
    effort: str | None = None,
) -> Ranking:
    """ONE ordered list across every given CLI — "we rank based on all providers, we get the
    first one from the criteria, and if not available we get the next one".

    `Criteria.ranked` runs once over the UNION of what the given CLIs can run, so a criterion has
    one answer whatever binary ends up running it; one provider given alone is that same list
    filtered, never a different ranking. A row two CLIs can run yields one candidate per CLI,
    in registry order, sharing the row's rank. A plain model id yields the CLIs that can run it,
    or every given CLI when the id is outside the catalog — passed through untouched, as
    :func:`resolve_model` does. The criterion itself is never relaxed: an empty list raises,
    naming the pools that were searched.

    A criterion's list is ordered by `role`'s relation (`ValueRule` of its online record's `ModelRelation`) — score against
    price at the one `TokenMix()` the server's agent page prices at too —
    over that union pool: the best value runs first and every other model stays behind it as a fallback, none left
    out by name or by switch (owner 2026-11-16 « no hardcoding / deactivating models »). A plain model id is the
    caller's own choice, never second-guessed.
    `policy` is the one already loaded by a caller ranking many roles; otherwise it is read here.

    Each model's score is read at the effort the run thinks at (`effort`; None: `role`'s own, `Policy.effort_for`; no role:
    each model's best), never at the model's best one: his conversations run at High, where Fable 5.2 reads 62 and Sonnet 5.6
    54, while their best efforts (65, 59) put Sonnet first by one point of value (owner 2026-12-22 « why do i have sonnet in
    <one of his projects> ? »).
    """
    policy = policy if policy is not None else load_policy()
    if effort is None:
        effort = policy.effort_for(role) if role else ""
    providers = _asked(providers, policy.rule(model) if model.startswith("@") else model)
    candidates, valued = _ranked_candidates(model, env, providers=providers, weights=weights, policy=policy, among=among,
                                            value=ValueRule(relation=policy.relation_for(role)), effort=effort)
    # The numbers in the order a launch walks them: a model no CLI here runs, or a preferred program reorders, is never
    # shown above the one that runs first (tester 1ba7dda1: Fable printed first while Ministral launched).
    numbers = {item.model.catalog_id: item for item in valued}
    return Ranking(candidates=candidates, valued=tuple({c.catalog_id: numbers[c.catalog_id] for c in candidates if c.catalog_id in numbers}.values()))


def _keyed(provider: AgentProvider) -> bool:
    return (program := getattr(provider, "program", None)) is not None and program.keyed  # a test double may declare none


def _asked(providers: Sequence[AgentProvider], rule: str = "") -> list[AgentProvider]:
    """The CLIs a ranking draws on: a key program (core `Provider.key_program`, a pasted key run through Vibe) only when
    the run names key programs alone (its subscription picked), or when its rule names that program (`provider ~
    mistral`: owner 2026-11-14 « des agents où on voudra favoriser l'écriture … un Mistral »). Beside the CLIs it never
    joins the pool otherwise: any held key would take every role whose rule its cheapest model clears (visual-critic's
    `@eyes` ranked a Gemini image model)."""
    if all(_keyed(p) for p in providers):
        return list(providers)
    named = _named_programs(rule)
    return [p for p in providers if not _keyed(p) or p.name in named]


def _named_programs(rule: str) -> frozenset[str]:
    """The programs `rule`'s provider clause requires or prefers; none for a model id or a rule this galaius cannot read."""
    if not is_criterion(rule):
        return frozenset()
    try:
        criteria = Criteria.parse(rule)
    except CriteriaError:
        return frozenset()
    return frozenset(name for name in (criteria.provider_require(), criteria.provider_prefer()) if name)


def _of_program(model: str, programs: Iterable[str]) -> tuple[str | None, str]:
    """A plain model id asked the way galaius prints a row, `<program>/<id>` (« claude/claude-opus-5-5 » on a run card, in a
    refusal): that program and its bare id, the prefix ours and never the vendor's (2026-12-20: handed whole to its CLI, « the
    selected model may not exist », remembered as the vendor refusing that login). (None, `model`) for any other id: the catalogue's
    own, an endpoint's (`ollama/…`, `resolve_model`'s), a namespace no program here is named after."""
    program, _, rest = model.partition("/")
    if not rest or program not in programs or Model.by_id(model) is not None:
        return None, model
    while rest.startswith(f"{program}/") and Model.by_id(rest) is None:   # the prefix twice, as a card of such a start printed it
        rest = rest[len(program) + 1:]
    return program, rest


def _held_keys(pinned: RunSubscription, rule: str) -> dict[str, list[RunSubscription]]:
    """Per key program `rule` names (`_named_programs`) other than the program `pinned` runs, the subscriptions on this
    PC holding his key of it, under the caps a start from the server last named for each (`Subscription.limits`; none
    named: not taken, never uncapped): a run pinned to his Claude login still runs a writing role on his Mistral key (main
    2026-11-14 on his words « je m'attends à ce que ce soit un Mistral »). None for a lent run: a member's run never
    reaches the owner's keys."""
    if pinned.lent:
        return {}
    own = Subscription.of(pinned.subscription_id).program.name if pinned.subscription_id is not None else None
    named = {name for name in _named_programs(rule) if name != own and name in PROVIDERS and _keyed(PROVIDERS[name])}
    keys: dict[str, list[RunSubscription]] = {}
    for one in Subscription.all():
        if one.program.name in named and one.held is not None and (limits := one.limits()) is not None:
            keys.setdefault(one.program.name, []).append(RunSubscription(subscription_id=one.id, limits=limits))
    return keys


def _ranked_candidates(
    model: str, env: dict[str, str], *, providers: Sequence[AgentProvider], weights: str, policy: Policy | None,
    among: Mapping[str, Sequence[UUID]] | None = None, value: ValueRule | None = ValueRule(), effort: str = "",
) -> tuple[tuple[reg.LaunchCandidate, ...], tuple[Valued, ...]]:
    """Candidates in the order `value` (the role's relation; None: none, the rule's own order) sets over the runnable pool (prices at the one `TokenMix()`), and each
    valued model's numbers (none for a plain model id or a server-ranked list). `among`: per key program, the subscriptions a launch may run it on (their vendor lists
    bound its ids); None: every key held here (a ranking no launch follows)."""
    if model.startswith("@"):
        model = policy.rule(model)
    providers = _asked(providers, model)
    universe = [p for p in PROVIDERS.values() if not _keyed(p) or p in providers] + [p for p in providers if p.name not in PROVIDERS]
    allowed = {p.name for p in providers}
    if not is_criterion(model):
        program, name = _of_program(model, {*PROVIDERS, *allowed})
        row = Model.by_id(name)
        candidates = tuple(
            reg.LaunchCandidate(provider=p.name, model=name, rank=0,
                                catalog_id=row.catalog_id if row is not None else None)
            for p in universe if p.name in allowed and program in (None, p.name) and (row is None or p.can_run(row, env))
        )
        if not candidates:
            names = ", ".join(sorted(allowed)) or "none"
            raise ModelUnavailable(sentence=f"The {names} CLIs cannot run model {model!r}")
        return candidates, ()
    try:
        criteria = Criteria.parse(model)
    except CriteriaError as err:
        raise ModelUnavailable(sentence=f"{model!r} is not a usable model criterion: {err}") from err
    # A key program runs only an id its vendor lists for one of his keys here (`Subscription.listed`; unknown: any).
    listed = {p.name: Subscription.listed(p.name, None if among is None else among.get(p.name, ())) for p in universe if p.name in allowed and _keyed(p)}

    def launched(p: AgentProvider, row: Model) -> str | None:
        """The id `p` launches `row` under: its own; for a key program, the id its vendor lists for it (`listed_as`: the
        row's own or its family's `-latest`); None when its vendor lists neither."""
        own = p.model_id_for(row)
        if (known := listed.get(p.name)) is None:
            return own
        bare = p.model_name(own)
        found = listed_as(bare, known)
        return None if found is None else own[: len(own) - len(bare)] + found
    runs = lambda p, row: p.can_run(row, env) and launched(p, row) is not None  # noqa: E731
    pool = lambda m: any(p.can_run(m, env) for p in universe if p.name in allowed)
    ranked, valued = criteria.frontier(runnable=lambda m: any(p.can_run(m, env) for p in universe), weights=weights,
                                       value=value, effort=effort)
    if (not ranked or not criteria.measured(ranked[0])) and any(term.source_only or term.ranking for term in criteria.terms) and not live_scores():
        # No board here (it is fetched with its reader's own key), so nothing ranks on a measured score: the server ranked this rule on its
        # own and its order is the launch order, its rows named here even when the bundled catalog
        # lacks them; no score came with it, so no relation numbers go with it.
        server = ServerRanking.linked()
        try:
            named = [Model.named(catalog_id) for catalog_id in (server.ranked(model, weights) if server is not None else ())]
        except ServerRankingUnavailable as error:
            raise NoModel(sentence=f"no model the {', '.join(sorted(allowed)) or 'none'} CLIs can run clears {criteria} here: this PC has no "
                                   f"benchmark board of its own, and {error}") from error
        served = tuple(
            reg.LaunchCandidate(provider=p.name, model=launched(p, row), catalog_id=row.catalog_id, rank=rank)
            for rank, row in enumerate(named) for p in universe if p.name in allowed and runs(p, row)
        )
        if served:
            return _apply_provider_constraint(criteria, _without_withdrawn(served)), ()
    candidates = tuple(
        reg.LaunchCandidate(provider=p.name, model=launched(p, row),
                            catalog_id=row.catalog_id, rank=rank)
        for rank, row in enumerate(ranked) for p in universe
        if p.name in allowed and runs(p, row)
    )
    if not candidates:
        names = ", ".join(sorted(allowed)) or "none"
        raise NoModel(
            sentence=f"no model the {names} CLIs can run clears {criteria}:\n{criteria.explain(True, pool)}"
        )
    return _apply_provider_constraint(criteria, _without_withdrawn(candidates)), tuple(valued)


def _clearing(first: tuple[reg.LaunchCandidate, ...], role_list: tuple[reg.LaunchCandidate, ...], *, agent: str,
              asked: str) -> tuple[reg.LaunchCandidate, ...]:
    """The candidates of `asked`, a model an AGENT asked for by name (`--model`), that its role's own rule ranks (`role_list`): an agent's
    choice narrows its role's list, never widens it (owner 2026-11-29 « Most agents run on Sonnet 5.5... They should be running on
    opus »: probes launched « role=backend-engineer; model=haiku »). A person's own `--model` is never second-guessed: only an
    agent run's start comes here. Nothing of it ranked: refused, naming what the rule ranks first."""
    cleared = {(c.provider, c.model) for c in role_list} | {(c.provider, c.catalog_id) for c in role_list if c.catalog_id}
    kept = tuple(c for c in first if (c.provider, c.model) in cleared or (c.catalog_id and (c.provider, c.catalog_id) in cleared))
    if not kept:
        top = ", ".join(dict.fromkeys(f"{c.provider}/{c.model}" for c in role_list[:3]))
        raise ModelUnavailable(sentence=f"{asked!r} is below the rule of role {agent!r}, which ranks {top} first: an agent "
                                        f"starts a role only on a model its rule ranks; leave --model out to run its first one")
    return kept


def _row_open(row: reg.LaunchCandidate, *, environment: Mapping[str, str], weights: str = "") -> bool:
    """Whether a start would run this row now, on the login it takes for it: the first signed-in one of his nothing this PC
    remembers shuts its model on (`quota.shut`), whose program lists the model (`walk.unlisted`)."""
    for login in walk.logins_from(row.provider, None):
        if (login is None or Subscription.signed_in(login)) and quota.shut(row.provider, row.model, subscription=login) is None:
            return not walk.unlisted(row.provider, row.model, walk.served_by(row.provider, login, environment), environment, weights)
    return False


def rule_reach(clearing: tuple[reg.LaunchCandidate, ...], under: tuple[reg.LaunchCandidate, ...], *,
               opens: Callable[[reg.LaunchCandidate], bool]) -> tuple[reg.LaunchCandidate, ...]:
    """The rows an AGENT may name for its role (`_clearing`): the ones clearing its rule, and, while none of those can run, the rows
    under it down to the one the role's own start takes now — the first a login of his can run (`opens`). ONE ordering for the name
    and the walk: a rule whose first rows are all shut starts the role on a lower row, so a name ranked at or above that row is no step
    down (2026-12-22: `--model claude-opus-5-6` refused « below the rule » while the same rule started Sonnet, ranked under Opus,
    twice). A rule nothing clears ranks its rows under it alone, as before."""
    if not clearing:
        return under
    if any(opens(row) for row in clearing):
        return clearing
    taken = next((index for index, row in enumerate(under) if opens(row)), None)
    return clearing if taken is None else (*clearing, *under[: taken + 1])


@dataclass(frozen=True)
class RoleTable:
    """The rows a start of role `agent` walks under its `rule`, over the programs and keys it may run on. One reading for the call that
    asks the start (`refuse_model`) and the start itself (`run_agent`): a model refused there is refused here, in the same words."""

    agent: str
    rule: str
    weights: str
    environment: dict[str, str]
    providers: Sequence[AgentProvider]
    among: Mapping[str, Sequence[UUID]]
    #: The effort the start thinks at: the one its rows' scores are read at (`rank`).
    effort: str = ""

    @functools.cached_property
    def ranked(self) -> tuple[tuple[reg.LaunchCandidate, ...], tuple[reg.LaunchCandidate, ...]]:
        """The rows clearing the rule, and the ones under it (`rank_below`). Nothing in either: refused with what the rule says."""
        refused: ModelUnavailable | None = None
        try:
            clearing = rank_candidates(self.rule, self.environment, providers=self.providers, weights=self.weights, role=self.agent, among=self.among,
                                       effort=self.effort)
        except ModelUnavailable as error:   # nothing clears the rule here: the rows under it, else what it says
            clearing, refused = (), error
        under = rank_below(self.rule, self.environment, providers=self.providers, weights=self.weights, among=self.among, above=clearing, effort=self.effort)
        if refused is not None and not under:
            raise refused
        return clearing, under

    def asked(self, model: str | None, *, by_agent: bool) -> tuple[reg.LaunchCandidate, ...]:
        """The rows of `model`, asked for by name, () for none; asked by an agent (`by_agent`), only those the rule ranks (`_clearing`)."""
        if not model or model == self.rule:
            return ()
        clearing, under = self.ranked
        first = rank_candidates(model, self.environment, providers=self.providers, weights=self.weights, role=self.agent, among=self.among)
        if not by_agent:
            return first
        reach = rule_reach(clearing, under, opens=functools.partial(_row_open, environment=self.environment, weights=self.weights))
        return _clearing(first, reach, agent=self.agent, asked=model)

    def walked(self, model: str | None, *, by_agent: bool) -> tuple[reg.LaunchCandidate, ...]:
        """Every row a start walks, in order. An explicit model is honoured while it has usage; its role's own list follows it, so a model
        with none falls back (the walk passes a cooled candidate over and records it in `skipped`) — owner 2026-11-20 « If fable is not
        available it should fallback »."""
        clearing, under = self.ranked
        rows = {(c.provider, c.model): c for c in (*self.asked(model, by_agent=by_agent), *clearing)}
        return (*rows.values(), *(row for row in under if (row.provider, row.model) not in rows))


def _pin(subscription: RunSubscription | None, holder: reg.AgentRun | None, environment: Mapping[str, str], *, child: bool) -> RunSubscription | None:
    """What a start is pinned to (`RunSubscription.resolve`), `holder` the run whose subscription holds it. A parent running on a key
    beside its own login lends its children that login (`AgentRun.lends`), never the key."""
    return RunSubscription.resolve(subscription, parent=(holder.lends or holder.subscription) if holder is not None else None,
                                   child=child, environment=environment,
                                   parent_own=holder.subscription if holder is not None and holder.lends is not None else None)


def _speaks(environment: Mapping[str, str] | None) -> dict[str, str]:
    """The environment a start is made in: `environment` when its caller passes one, else the current caller's. A process working for every
    run (`Caller.serve_none`: a start's waiter, a dispatcher) speaks for no login: the folder it names is the one of whichever run it was
    started from, as that run was then."""
    found = dict(Caller.environ(environment))
    return Subscription.unpinned(found) if environment is None and Caller.serves_none() else found


def _asked_from(parent_run_id: str | None, environment: Mapping[str, str], subscription: RunSubscription | None) -> tuple[str | None, reg.AgentRun | None, reg.AgentRun | None, RunSubscription | None]:
    """A start's parent, that run's record, the run its process descends from, and what it is pinned to (`_pin`). The run this process descends
    from holds it to its subscription whatever the environment says."""
    parent = parent_run_id or environment.get("GALAIUS_PARENT_RUN_ID") or None
    parent_run, ancestor = reg.get_run(parent) if parent is not None else None, reg.ancestor_run()
    holder = ancestor if ancestor is not None and ancestor.subscription is not None else parent_run
    return parent, parent_run, ancestor, _pin(subscription, holder, environment, child=parent is not None or ancestor is not None)


def login_asked(provider: str | None, *, parent_run_id: str | None = None, subscription: RunSubscription | None = None) -> RunSubscription | None:
    """The login a start asked now runs on, as `run_agent` finds it; raised now (`SubscriptionRefused`) when that login cannot start it (an
    environment naming a folder no record explains, `provider` another program than the login's): its asker hears it before it holds an id,
    never from the line (2026-12-27: asked on Codex in a conversation on a Claude login, answered « Queued », refused at its turn)."""
    pinned = _asked_from(parent_run_id, _speaks(None), subscription)[-1]
    if provider is not None and pinned is not None and pinned.subscription_id is not None and (held := Subscription.of(pinned.subscription_id).provider) != provider:
        raise SubscriptionRefused("pinned_elsewhere", f"this conversation is on a {held} login, which never starts a {provider} agent: ask it again without a provider, it starts on {held}")
    return pinned


def _pinned_program(pinned: RunSubscription, provider: AgentProvider | None) -> AgentProvider | None:
    """The program a start pinned to `pinned` runs: its subscription's, refused when `provider` is another; `provider` when it names none."""
    if pinned.subscription_id is None:
        return provider
    held = Subscription.of(pinned.subscription_id)
    return (held.runs(provider.name) if provider is not None else held).program


def _confining(provider: AgentProvider | None) -> AgentProvider:
    """The CLI a community agent runs on: `provider`, else the first here, that switches off its tools one by one."""
    if provider is not None and not provider.confines_tools:
        raise ModelUnavailable(sentence=f"A community agent runs only on a CLI that switches off its tools one by one: {provider.name} cannot switch off its shell, web search and MCP servers")
    provider = provider or next((cli for cli in program_providers() if cli.confines_tools), None)
    if provider is None:
        raise ModelUnavailable(sentence="A community agent runs only on a CLI that switches off its tools one by one, and none is on this PC")
    return provider


def _community_role(community: CommunityAgent, caller: reg.AgentRun) -> tuple[str | None, AgentRevisionRef | None]:
    """The role and revision a community agent runs as: the role holding its member (`CommunityAgent.holding`), else its caller's."""
    return (community.role, None) if community.role else (caller.agent, caller.agent_ref)


def _drawn_on(provider: AgentProvider | None, pinned: RunSubscription | None, rule: str, *,
              beside: bool) -> tuple[list[AgentProvider], dict[str, list[RunSubscription]], dict[str, list[UUID]]]:
    """The programs a start ranks over; his keys it may run on beside its pin (`_held_keys`, asked when `beside`); and the keys each key
    program may run on: those and its own pin's. A lent run has none, so no vendor is asked with the owner's key."""
    keys = _held_keys(pinned, rule) if beside and pinned is not None else {}
    pool = [provider] if provider is not None else list(PROVIDERS.values())
    pool += [PROVIDERS[name] for name in keys if PROVIDERS[name] not in pool]
    among = {name: [option.subscription_id for option in options if option.subscription_id is not None] for name, options in keys.items()}
    if pinned is not None and pinned.subscription_id is not None:
        among.setdefault(Subscription.of(pinned.subscription_id).program.name, []).append(pinned.subscription_id)
    return pool, keys, among


def refuse_model(model: str | None, *, provider: AgentProvider | None = None, agent: str | None = None, agent_ref: AgentRevisionRef | None = None,
                 delegate: str | None = None, parent_run_id: str | None = None, community: CommunityAgent | None = None) -> None:
    """Raise now what `run_agent` would say of `model`, asked by name for this start: its caller hears it before it holds an id, never
    minutes later from the line (2026-12-21: two spawns answered an id, refused 100 seconds after, « spawned » already told). Only the
    model is judged: whatever else keeps the start from being ranked is the start's own to say."""
    if not model:
        return
    environment = _speaks(None)
    try:
        parent, parent_run, ancestor, pinned = _asked_from(parent_run_id, environment, None)
        free = provider is None
        if pinned is not None:
            environment, provider = pinned.within(environment), _pinned_program(pinned, provider)
        if community is not None and parent_run is not None:
            provider, (agent, agent_ref), delegate = _confining(provider), _community_role(community, parent_run), None
        policy, role, _ = resolve_role(load_policy(), agent, reference=agent_ref, parent=parent, delegate=delegate)
        rule = policy.criterion_for(role)
        if not rule:
            return
        pool, _, among = _drawn_on(provider, pinned, rule, beside=free and community is None)
        table = RoleTable(agent=role, rule=rule, weights=policy.weights_for(role), environment=environment, providers=pool, among=among,
                          effort=policy.effort_for(role))
        table.ranked  # noqa: B018 — read here: a rule nothing clears is not the model's fault
    except (RuntimeError, OSError, ValueError) as error:
        log.info("model %r not judged before its start: %s", model, error)
        return
    table.asked(model, by_agent=parent is not None or ancestor is not None)


def _passed_for_a_limit(candidates: Sequence[reg.LaunchCandidate], skipped: Sequence[reg.SkippedCandidate], chosen: int) -> reg.FellBack | None:
    """The first model ranked above the `chosen` one that a limit kept from this start: what the run says it fell back from, and
    until when. None when a limit passed none over."""
    limited = {entry.candidate: entry for entry in reversed(skipped) if entry.reason in ("quota_exceeded", "overloaded")}
    first = next((limited[one] for one in candidates[:chosen] if one in limited and one.model != candidates[chosen].model), None)
    return None if first is None else reg.FellBack(model=first.candidate.model, resets_at=first.until)


def _without_withdrawn(candidates: tuple[reg.LaunchCandidate, ...]) -> tuple[reg.LaunchCandidate, ...]:
    """A criterion's list less every model the vendor said may not exist, while its catalogue entry is the one it said it of
    (`quota.withdrawn`): such a model is no fallback, it only costs a refused start per walk (claude-opus-4-7-20260416,
    2026-09-22). The memory is never why nothing runs: were every candidate withdrawn, the list stays whole."""
    gone = quota.withdrawn()
    kept = tuple(c for c in candidates if (c.provider, c.model) not in gone)
    return kept or candidates


def _apply_provider_constraint(
    criteria: Criteria, candidates: tuple[reg.LaunchCandidate, ...],
) -> tuple[reg.LaunchCandidate, ...]:
    """REQUIRE/EXCLUDE filter the ranked (model, CLI) list; PREFER only reorders it — the hard
    capability/price terms already decided WHICH models qualify (`Criteria.ranked`, above); this
    only decides WHICH CLI tries them first, never resurrects a candidate a hard term dropped.

    REQUIRE and EXCLUDE never fall through: an empty result names the constraint as written, so a
    'codex only' role that cannot run says exactly why rather than silently landing on Claude.
    """
    require = criteria.provider_require()
    exclude = criteria.provider_exclude()
    prefer = criteria.provider_prefer()
    if require is None and not exclude and prefer is None:
        return candidates
    filtered = tuple(
        c for c in candidates
        if (require is None or c.provider == require) and c.provider not in exclude
    )
    if not filtered:
        available = ", ".join(sorted({c.provider for c in candidates})) or "none"
        if require is not None:
            raise NoModel(
                sentence=f"no model: {criteria} REQUIRE provider {require!r}, but no model clearing it runs there "
                f"— only {available} does"
            )
        raise NoModel(
            sentence=f"no model: {criteria} excludes {', '.join(sorted(exclude))}, leaving no candidate "
            f"(only {available} cleared the criterion)"
        )
    if prefer is None:
        return filtered
    # Stable: within "preferred" and "everything else" each keeps its existing (rank, registry)
    # order — PREFER only promotes, it never re-ranks by anything but "is this the named CLI".
    return tuple(sorted(filtered, key=lambda c: c.provider != prefer))


def _noted_until(provider: str, model: str, logins: Sequence[UUID | None]) -> float | None:
    """When a model the walk may put on one of `logins` is free to try again: its quota block READ AGAINST EACH login whose usage
    window is open (`admission.Hold.usage`), the earliest one, None when any of them holds none (a model refused on one login
    runs on the next: a model noted on the first login was ranked last while the second one served it). Every
    login held: the first's note stands, as it did."""
    open_logins = [login for login in logins if admission.Hold.usage(provider, login) is None] or list(logins[:1])
    entries = [quota.shut(provider, model, subscription=login, usage_only=True) for login in open_logins]
    if not entries or any(entry is None for entry in entries):
        return None
    return min((entry.until for entry in entries if entry is not None and entry.until is not None), default=None)


def _own_login_takes(provider: AgentProvider, model: str, options: Sequence[RunSubscription]) -> bool:
    """Whether a start offered only logins of `provider` that take no turn (`_takes_no_turn`) runs on this PC's own login instead: a
    CLI login that answers (no hold, no refusal of `model` there), same program before any other (a subscription
    at its stop sent the start to another program while this PC's own login answered). Owner 2026-11-20 « The harness should
    never dissalow if i have any form of usage »: a start never waits or fails while a login of his has usage."""
    return (bool(options) and not _keyed(provider) and bool(provider.auth_home_env)
            and all(_takes_no_turn(provider.name, option) for option in options)
            and quota.shut(provider.name, model) is None)


def _takes_no_turn(provider: str, option: RunSubscription) -> bool:
    """Whether offered login `option` of `provider` takes no turn now: held at its usage limit or signed out (`quota.login_pause`), or
    at a cap he set — that last one only while this PC's own login is known to be
    another account than it (`quota.noted_login`; decisions 2026-11-01: « else that PC's own login of another account of his »): his
    stop on an account is never walked round through the same account, nor through one never identified."""
    if quota.login_pause(provider, subscription=option.subscription_id) is not None:
        return True
    try:
        option.check()
    except SubscriptionCapped:
        own, there = quota.noted_login(provider, None), quota.noted_login(provider, option.subscription_id)
        return bool(own) and bool(there) and own != there
    return False   # one not signed in here keeps its own refusal: which account it is, nobody knows


def _context_of(model: str, candidates: Sequence[reg.LaunchCandidate]) -> int | None:
    """The catalog's context window for `model`, read through the candidate list that names its catalog id; None when it names none."""
    named = next((entry.catalog_id for entry in candidates if entry.model == model and entry.catalog_id), None)
    row = Model.named(named) if named else Model.by_id(model)
    return None if row is None else context_window_of(row.catalog_id)


def resume_model(run: reg.AgentRun, policy: Policy, env: dict[str, str], *, provider: AgentProvider) -> tuple[dict[str, str], str]:
    """The model `run`'s next turn is asked for, as its role's table gives it (`walk.of_run` over its own program and the login it is
    pinned to; the move to another login or program is made before, `agent_queue.dispatch`): the first row nothing shuts, every row shut
    the one reopening first, asked all the same (the vendor decides, the request is never refused for what this PC remembers: owner
    2026-11-20 « The harness should never dissalow if i have any form of usage »). A model whose window is below the conversation's
    size goes behind every one that fits."""
    step = walk.of_run(run, policy, env, across=False, context_tokens=run.context_tokens or None, own=provider)
    if step is None:
        raise NoModel(sentence=f"no model {provider.name!r} can run for {run.agent!r}")
    return resolve_model(step.unit.model, env, provider=provider, weights=policy.weights_for(run.agent))


#: How long one login check gets, then its second try when the first did not complete: a loaded PC answers late (2026-11-28: load
#: 51 on 12 cores, every Claude start refused while six runs worked on the same login).
_LOGIN_CHECK_SECONDS = (10, 30)


async def _unavailable(
    provider: AgentProvider, policy: Policy, *, permission_mode: str | None, images: bool,
    allowed_tools: list[str] | None, denied_tools: tuple[str, ...], env: dict[str, str],
    auth_cache: dict[tuple[str, str], tuple[bool | None, str]], route_key: str,
    coarse_accepted: bool = False,
) -> _SkipDecision | None:
    """The machine-local fact stopping this candidate BEFORE anything runs, or None.

    Every check here is answerable without starting the task. Authentication runs the CLI's own
    auth-status command (no credential is read). Failed checks are distinct from logged-out
    status. Adapters without a status command leave authentication to their own launcher.
    """
    if not provider.available():
        return _skip(
            "cli_missing",
            f"runner intent: {provider.name} cannot start because its CLI is not installed; "
            f"install {provider.binary} or choose another enabled provider.",
        )
    if not policy.provider_active(provider.name):
        return _skip(
            "provider_off",
            f"provider intent: {policy.off_sentence(provider.name)}, or choose another enabled provider.",
        )
    try:
        provider.validate_permission_mode(permission_mode)
    except ValueError as error:
        intent = permission_mode or "the requested"
        return _skip(
            "permission_mode_unsupported",
            f"touch/approval intent {intent!r} cannot be expressed by {provider.name}; {error}. "
            "Choose a supported shared intent or let the ranked launch use another provider.",
        )
    if images and not provider.image_attachment_support():
        return _skip(
            "images_unsupported",
            f"tool intent: {provider.name} cannot accept image attachments; remove the images "
            "or choose a vision-capable provider.",
        )
    try:
        provider.validate_tool_policy(allowed_tools, denied_tools, coarse_accepted=coarse_accepted)
    except UnsupportedToolPolicy as error:
        return _skip(
            "tool_policy_unsupported",
            f"tool intent: {provider.name} cannot enforce this role's tool restrictions; {error}. "
            "Choose another provider or explicitly accept its documented coarse policy.",
        )
    if refusal := provider.sandbox_refusal():
        return _skip(
            "sandbox_unavailable",
            f"sandbox intent: {provider.name} cannot run any command on this PC because {refusal}.",
        )
    key = (provider.name, route_key)
    if key not in auth_cache:
        checked = provider.subscription_env(env)
        try:
            # Claude Code's local auth check can take several seconds on a cold CLI start;
            # keep the provider's bounded probe budget instead of dropping a usable candidate.
            for patience in _LOGIN_CHECK_SECONDS:
                if (signed_in := await provider.authenticated(checked, timeout=patience)) is not None:
                    break
            auth_cache[key] = (signed_in, provider.login(checked))
        except NotImplementedError:
            auth_cache[key] = (True, "")
    if auth_cache[key][0] is None:
        return _skip(
            "auth_check_failed",
            f"login intent: {provider.name} could not complete its login check; inspect the "
            "provider CLI, then retry or choose another provider.",
        )
    if not auth_cache[key][0]:
        return _skip(
            "unauthenticated",
            f"login intent: {provider.name} is not authenticated; sign in with its CLI, then retry.",
        )
    return None


def load_policy() -> Policy:
    """Refresh server roles when configured; otherwise read the local policy file."""
    return Policy.load()


def model_for_agent(agent: str | None) -> str | None:
    """What this agent runs on, per policy — a profile's criterion, its own criterion, or a plain
    model id. None when policy doesn't mention it: leaves the caller's own choice (and ultimately
    the vendor's default) untouched."""
    if not agent:
        return None
    return load_policy().criterion_for(agent)


def tools_for_agent(agent: str | None) -> list[str] | None:
    """Tools this agent may use, expanded from its toolsets and fully prefixed (`Policy.tools_for`)."""
    if not agent:
        return None
    return load_policy().tools_for(agent)


class TaskNotHanded(RuntimeError):
    """A child started before its task (`AgentProvider.starts_ahead`) could not be given it: its stdin was gone.

    Raised instead of swallowed, and the child is ended first. A child that keeps running having heard only its
    role prompt and its card answers « no task given » — one whole run spent, its caller told nothing and shown
    a record whose task field looks right (2026-10-23).
    """


class ModelUnavailable(Coded[AgentRefusals], RuntimeError, reason="model_unavailable"):
    """An agent this PC cannot run as asked: a criterion nothing currently clears (`model_unavailable`), or no candidate
    of the ranked list could start (`no_candidate`, each one's reason in `NoCandidate.skips`). Raised rather than falling
    back: silently resolving to some other model is worse than none — it looks like it worked."""


class NoModel(ModelUnavailable, reason="model_unavailable"):
    """No model this PC can run now is one the agent's rule or its program takes: its turn cannot start, whatever is asked of it."""


#: Raw stream lines in which the VENDOR speaks about the request itself. Everything else — the
#: model's words, a tool's output — can quote anything (this file, a brief, a skip message) and
#: once killed a healthy child as "refused".
_VENDOR_LINES = frozenset({"rate_limit_event", "error", "turn.failed"})


def _vendor_says(line: dict) -> bool:
    kind = line.get("type")
    if kind in _VENDOR_LINES:
        return True
    if kind == "result":
        return bool(line.get("is_error"))  # a healthy result is the model's own final answer
    message = line.get("message")
    # Claude Code's own notice ("You've hit your limit · resets …") wears an assistant turn
    # written by the CLI, never the model: its model is "<synthetic>".
    return kind == "assistant" and isinstance(message, dict) and message.get("model") == "<synthetic>"


def _raw_tail(run_id: str) -> list[dict]:
    """The parsed lines of the last 4 KB of the child's raw stream; a line the cut tore is dropped:
    it is no evidence either way."""
    lines: list[dict] = []
    with suppress(Exception):
        raw = reg.raw_events_path(run_id)
        if raw.exists():
            for line in stream_lines(raw.read_bytes()[-4000:].decode(errors="replace")):
                with suppress(ValueError):
                    if isinstance(parsed := json.loads(line), dict):
                        lines.append(parsed)
    return lines


def _child_output(run_id: str) -> str:
    """What the vendor has said about this child so far — its stderr, plus the raw-stream lines
    where the vendor itself speaks (`_vendor_says`)."""
    text = ""
    with suppress(Exception):
        text += reg.read_stderr(run_id)
    for line in _raw_tail(run_id):
        if _vendor_says(line):
            text += "\n" + json.dumps(line, ensure_ascii=False)
    return text


def _answered_at_startup(run_id: str) -> bool:
    """The MODEL has answered (`model_spoke`) in the stream's last lines."""
    return any(model_spoke(line) for line in _raw_tail(run_id))


async def _quota_probe(run_id: str, process: "asyncio.subprocess.Process", *,
                        window: float = 4.0, interval: float = 0.2,
                        grace: float = 1.5) -> quota.RefusalKind | None:
    """Give a just-spawned child a short window to refuse for quota/rate-limit before this run
    commits to it. Such a refusal prints in the child's own stream and it exits almost
    immediately — the run "dies at $0.00" (#181) — while a genuinely working agent is still
    writing its first turn well past this window. Returns what those words refuse
    (`quota.classify`) when the refusal is seen, else ``None``.

    ``window`` is what a LIVE child gets, and it is short on purpose: `run_agent` returns a
    handle to a running child, so every second here is spawn latency for every healthy agent. A
    DEAD child gets ``grace`` seconds more of looking instead, costing nothing — its refusal
    travels to disk through the supervisor's reader, so reading once at the instant the process
    exits can find an empty stream and hand the run a candidate that never ran.

    A refusal that arrives after ``window`` on a child still alive is NOT caught here: that run
    keeps the candidate and reports its own failure. The model's first turn ends the look at once
    (`_answered_at_startup`) — a probation launch's long window costs nothing then.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + window
    while process.returncode is None and loop.time() < deadline:
        await asyncio.sleep(interval)
        if (reason := quota.classify(_child_output(run_id))) is not None:
            return reason
        if _answered_at_startup(run_id):
            return None
    if (reason := quota.classify(_child_output(run_id))) is not None:
        return reason
    if process.returncode is None:
        return None
    grace_deadline = loop.time() + grace
    while loop.time() < grace_deadline:
        await asyncio.sleep(interval)
        if (reason := quota.classify(_child_output(run_id))) is not None:
            return reason
    return None


_IMAGE_EXTENSIONS = frozenset(suffix for suffixes, _, _ in IMAGE_TYPES for suffix in suffixes)
_MAX_IMAGE_ATTACHMENTS = 8
_MAX_IMAGE_BYTES = 20 * 1024 * 1024


def validate_image_paths(
    image_paths: Sequence[str | Path] | None,
) -> tuple[Path, ...]:
    """Validate bounded, absolute raster paths without reading or logging their contents."""
    paths = tuple(Path(path) for path in (image_paths or ()))
    if len(paths) > _MAX_IMAGE_ATTACHMENTS:
        raise ValueError(
            f"at most {_MAX_IMAGE_ATTACHMENTS} image attachments are allowed; got {len(paths)}"
        )
    validated: list[Path] = []
    for path in paths:
        if not path.is_absolute():
            raise ValueError(f"image attachment path must be absolute: {path}")
        if path.suffix.lower() not in _IMAGE_EXTENSIONS:
            allowed = ", ".join(sorted(_IMAGE_EXTENSIONS))
            raise ValueError(f"unsupported image attachment type for {path}; use {allowed}")
        try:
            stat = path.stat()
            if not path.is_file():
                raise ValueError(f"image attachment is not a regular file: {path}")
            with path.open("rb"):
                pass
        except OSError as err:
            raise ValueError(f"image attachment is not readable: {path}") from err
        if stat.st_size <= 0:
            raise ValueError(f"image attachment is empty: {path}")
        if stat.st_size > _MAX_IMAGE_BYTES:
            raise ValueError(
                f"image attachment exceeds {_MAX_IMAGE_BYTES} bytes: {path}"
            )
        validated.append(path)
    return tuple(validated)


def _require_vlm_model(model: str | None) -> None:
    """Require catalog evidence that the resolved model accepts image input."""
    if not model:
        raise ModelUnavailable(sentence="image attachments require a resolved model with cap.vlm")
    Model.catalog()
    candidate = Model.match_published(model)
    if candidate is None:
        raise ModelUnavailable(
            sentence=f"model {model!r} is not known to the model catalog; image attachments require cap.vlm"
        )
    if not candidate.can(ModelCapability.VLM):
        raise ModelUnavailable(
            sentence=f"model {model!r} does not meet cap.vlm; image attachments were refused"
        )


def is_criterion(text: str) -> bool:
    """A model CRITERION vs a model id, told apart by SHAPE: a comparison operator, an `and`, or
    a lone variable name (`cap.vlm`) — no model id is spelled like a variable. Same shape test the
    spawn and the `agents policy` display share, so they cannot disagree."""
    return (
        any(op in text for op in ("<", ">", "="))
        or " and " in text
        or text.strip() in {v.name for v in Variables.all()}
    )


def _resolve_criteria(
    model: str, available_only: bool, env: dict[str, str] | None = None,
    provider: AgentProvider | None = None,
    weights: str = "",
) -> str:
    """A CRITERION where a model id goes.

    "we could say agent: 'MMLU > 0.8' to use a model that has MMLU above a criteria for a
    benchmark... Or also control price". A pin freezes at typing time; a criterion re-resolves
    every spawn, so a better or cheaper model shipping tomorrow is used tomorrow.

    Told apart by SHAPE, not a flag: a model id has no comparison operator or spaces, so
    `claude-sonnet-5` is an id and `gui.screenspot > 0.85 and price.in < 10` is a requirement.
    Vendor CLI never learns criteria exist — by invocation time this is a model name.

    With a `provider`, the pool is what THAT vendor CLI can be pointed at (`AgentProvider.can_run`)
    — its own models through its login, a routed one when its key is here — never the cheapest
    model in the whole catalog handed to a binary that cannot run it.
    """
    if model.startswith("@"):
        # A profile: a NAME for a criterion (`"profiles": {"eyes": "cap.vlm and ..."}`), honoured
        # wherever a model may be named — resolved to its rule here, read like any criterion.
        model = load_policy().rule(model)
    if not is_criterion(model):
        return model
    try:
        criteria = Criteria.parse(model)
    except CriteriaError as err:
        raise ModelUnavailable(sentence=f"{model!r} is not a usable model criterion: {err}") from err
    runnable = (lambda m: provider.can_run(m, env or {})) if provider is not None else None
    chosen = criteria.choose(available_only=available_only, runnable=runnable, weights=weights)
    if chosen is None:
        who = f"model the {provider.name} CLI can run" if provider is not None else "configured model"
        raise NoModel(
            sentence=f"no {who} clears {criteria}:\n{criteria.explain(available_only, runnable)}"
        )
    return provider.model_id_for(chosen) if provider is not None else chosen.id


def _galaius_command() -> tuple[str, list[str]]:
    """How a spawned agent launches galaius's MCP server. Prefer the installed console script;
    fall back to this interpreter so a checkout without one still meshes."""
    exe = shutil.which("galaius")
    if exe:
        return exe, ["mcp"]
    return console_python(), ["-m", "galaius", "mcp"]


def _fenced(argv: list[str], fence: FenceSpec | None, provider: AgentProvider, sender: Sender) -> list[str]:
    """`argv`, a turn of `provider`, inside `fence` with the galaius its server starts (`mesh_config`, or its CLI's own
    entry) as this process finds it now, and every image `sender`'s run was shown readable (`RunMedia.held`: the paths its
    messages name, in a folder the fence otherwise hides) (`fenced`). Outside a fence, its uploads within the runs'
    budget (`paced`)."""
    if fence is None:
        settled = settled_config()
        return paced(argv, sender, settled.agent_upload_kbit, settled.agent_upload_for)
    return fenced(argv, fence, provider, (_galaius_command()[0],), reg.RunMedia.held(sender.run_id))


#: How every brief the launcher hands a role begins: a session that opens with it is agent work
#: the launcher started, whatever registry still records it.
LAUNCH_STAMP = "Launch policy: role="


def mesh_config(*, run_id: str, role: str | None, fence: FenceSpec | None = None) -> str:
    """The ``--mcp-config`` payload handed to a spawned agent so it can reach back into galaius.

    Makes cross-provider teamwork work with no bespoke protocol: child is an MCP client, galaius
    is an MCP server, so a Claude agent and a Codex agent call the same tools.
    ``GALAIUS_PARENT_RUN_ID`` travels with it so anything the child spawns attributes to it,
    keeping the team tree connected; the run's `role` (`GatewayServed.ROLE`) so galaius serves it
    its own gateway tools, never another role's.

    Carries NO credential — the child's own CLI authenticates itself. Inside a `fence` the server gets the fence's
    variables (`inside_environment`: Codex hands its servers no other) and its media relay (`GatewayServed.MEDIA_RELAY`:
    its vision calls run outside, where the keys are; a member's on a lent PC reads why it has none), and with a scratch folder (a
    read-only run's) is told it (`GatewayServed.SCRATCH`, `Config.scratch`): it serves that run's tools alone and writes
    nowhere else.
    """
    if fence is not None and fence.lends:
        # A community agent's fence (`galaius.agents.lending`): the server outside, as its run, reached through its socket.
        return json.dumps({"mcpServers": {"galaius": {"command": sys.executable, "args": ["-I", "-c", TOOLS_PIPE, TOOLS_SOCKET]}}})
    command, args = _galaius_command()
    scratch = {} if fence is None else {**inside_environment(), GatewayServed.MEDIA_RELAY: fence.media_relay,
                                        **({GatewayServed.SCRATCH: str(fence.scratch)} if fence.scratch is not None else {})}
    return json.dumps({
        "mcpServers": {
            "galaius": {
                "command": command,
                "args": args,
                "env": GatewayServed.environment({"GALAIUS_PARENT_RUN_ID": run_id, **scratch}, role),
            }
        }
    })


def mesh_handed(provider: AgentProvider, environment: Mapping[str, str], *, mesh: bool, alone: bool) -> bool:
    """Whether a run is handed galaius's own MCP server (`mesh_config`): asked (`mesh`), and either `alone` (its fence decides:
    the person's entry starts a program the fence does not hold; or isolated, `--strict-mcp-config` drops every entry of
    his) or its CLI's config, the one `environment` makes it read, registers none (`AgentProvider.meshed`). Once, never
    twice: a doubled registration is what this skips."""
    return mesh and (alone or not provider.meshed(environment))


def grants_galaius(tools: list[str] | None) -> bool:
    """Whether a role's tools (`Policy.tools_for`) include galaius's: unrestricted (None: every tool is its own) or naming one.
    Such a role's every turn reaches galaius's server, whatever its record says of the launcher's mesh."""
    return tools is None or any(tool.startswith(TOOL_PREFIX) for tool in tools)


class RoleToolMissing(RuntimeError):
    """A role whose tools name galaius's (`AgentRevision.harness_tools`, `mcp__galaius__…`: a browser, an app, a gateway
    tool) launched where its run would reach no galaius server: refused, never a run that cannot do its job while its
    parent says it works (2026-11-07: a scraper started with no browser on a held login)."""


def tools_of(policy: Policy, role: str, community: bool, holding: tuple[str, ...] = ()) -> list[str] | None:
    """The tools a run of `role` may use (`Policy.tools_for`): a community agent's are its caller role's minus galaius's,
    which no MCP server hands it (`ClaudeTurnSettings.isolated`) — never a refusal to start (`require_galaius`, 2026-11-11:
    every community spawn from a role naming galaius's tools was refused). ModelUnavailable when that leaves it none: a
    community agent with no tool could not even read what it was handed. A member's holder (`holding`: its member's
    gateway tools, `CommunityAgent.member_tools`) gets its role's own tools and those, nothing lent: every one listed exactly,
    whatever its role's list (None: every tool) says."""
    tools = policy.tools_for(role)
    if holding:
        own = [tool for tool in tools or () if not tool.startswith(TOOL_PREFIX)]
        return [*own, *(f"{TOOL_PREFIX}{name}" for name in holding)]
    if not community or tools is None:
        return tools
    if not (own := [tool for tool in tools if not tool.startswith(TOOL_PREFIX)]):
        raise ModelUnavailable(sentence=f"A community agent gets its caller's tools but galaius's: {role} has none besides galaius's, so it would have none")
    # galaius's it may be lent (`galaius.agents.lending`): listed from its start, each call decided by the server.
    return [*own, *(f"{TOOL_PREFIX}{name}" for name in (REQUEST_TOOL, *LENT_TOOLS))]


def beside_given(policy: Policy, role: str | None, tools: list[str] | None, denied: tuple[str, ...]) -> tuple[list[str] | None, tuple[str, ...]]:
    """The two tool lists the CLI of a run of `role` is started with, so that it shows what its person gave that very run. Those
    names are read on the run's own pass, so after its start (`ToolGateway.ahead`), and a CLI hides every tool its list does not
    name. The list of a role holding a gift opens galaius's server whole (`EVERY_OWN_TOOL`), and each tool that server announces
    which the role does not have is denied by name: a name in no list at all is one given to this run. Any other role's lists,
    and those of a galaius that announces nothing (what to deny is not known), are returned as they are."""
    if not tools or role not in policy.gateway.given_roles or not (announced := McpAnnouncement.own_tools()):
        return tools, denied
    others = (f"{TOOL_PREFIX}{name}" for name in announced)
    return [*tools, EVERY_OWN_TOOL], tuple(dict.fromkeys((*denied, *(tool for tool in others if tool not in tools))))


def served_tools(provider: AgentProvider, tools: list[str] | None) -> tuple[str, ...] | None:
    """What a run's record keeps of `tools` (`AgentRun.served_tools`): the role's list, when `provider` serves exactly it (what the
    run was given stands in no list: `beside_given`); else None."""
    return tuple(tool for tool in tools if tool != EVERY_OWN_TOOL) if tools is not None and provider.exact_tools else None


def require_galaius(role: str | None, tools: list[str] | None, provider: AgentProvider, environment: Mapping[str, str], *,
                    handed: bool, alone: bool) -> None:
    """Raises `RoleToolMissing` when `tools` (a role's, None: unrestricted, so it declares none) name galaius's and the
    run reaches no galaius server: none `handed` (`mesh_handed`) and, `alone` or not, none its CLI's own config registers."""
    needed = [tool for tool in tools or () if tool.startswith(TOOL_PREFIX)]
    if needed and not handed and (alone or not provider.meshed(environment)):
        raise RoleToolMissing(f"{role or 'this agent'} needs galaius's tools ({', '.join(needed[:3])}{', …' if len(needed) > 3 else ''}) "
                              f"and its {provider.name} run would reach no galaius MCP server: not started")


def bare_settings(fence: FenceSpec | None) -> dict[str, str]:
    """A `bare` fence's run loads none of its working folder's own settings (`PROJECT_SETTINGS_OFF`): a hook planted there
    is a command no permission rule binds."""
    return {PROJECT_SETTINGS_OFF: "1"} if fence is not None and fence.bare else {}


def fence_decides(provider: AgentProvider, fence: FenceSpec | None, permission_mode: str | None) -> bool:
    """Whether a turn's writes are the fence's to refuse, not its CLI's: a read-only run inside a fence that writes
    nothing but its scratch folder (`FenceSpec.writes_nothing`), or a run that writes its workspace inside a fence (the
    kernel opens it its project folder alone). Its CLI then runs every tool its role has (`fence_decides` on the
    provider's command) — galaius's app tools and its shell included (`git commit` there), a write elsewhere refused by
    the kernel. 2026-11-17: a conversation moved to another PC, `workspace_write` there, ran as Claude's `acceptEdits`,
    which refuses every command no one is there to approve: its `git`, `python` and `node` were refused."""
    if fence is None:
        return False
    touch = provider.touch_of(permission_mode)
    return touch is TouchScope.READ_ONLY and fence.writes_nothing() or touch is TouchScope.WORKSPACE_WRITE


def read_only_fence(cwd: str, run_id: str) -> FenceSpec | None:
    """The fence a read-only run starts in (`FenceSpec.reading`): its folder read, its outputs in its own scratch
    folder beside its record. None where none can be built (no fence on this PC, a hidden or too large folder): it
    runs on its CLI's own read-only mode, which reads the whole PC, and the log says why."""
    ready, reason = available()
    if ready:
        try:
            return FenceSpec.reading(program_providers(), Path(cwd), scratch=reg.agents_dir() / f"{run_id}.scratch",
                                     state=reg.agents_dir() / f"{run_id}.fence")
        except (ValueError, OSError) as refused:  # OSError: a folder gone or unreadable while it is scanned
            reason = str(refused)
    log.warning("read-only run %s is not fenced (its CLI's read-only mode reads the whole PC): %s", run_id, reason)
    return None


def _folder_identity(folder: str) -> str:
    """Which folder `folder` is right now: one removed and made again at the same path is another
    (a child started ahead in the removed one works in nothing)."""
    try:
        status = os.stat(folder)
    except OSError:
        return "absent"
    return f"{status.st_dev}:{status.st_ino}"


class AheadLaunch(BaseModel):
    """How a child of one provider starts in one folder and fence, possibly before what it is to do
    is known (`start(..., ahead=True)`, then `hand`): a run's first turn (`ChildLaunch`) or its next
    one (`ResumeLaunch`). A child started ahead is used only while `digest` still holds."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    provider: AgentProvider
    cwd: str
    fence: FenceSpec | None = None
    #: Whose uploads these are, its run id apart (`AgentRun.sender`).
    sender: Sender = Sender()
    #: The run's role holds a tool its person gave it: its turn waits longer for its tools (`mcp_wait`).
    given: bool = False

    @staticmethod
    def mcp_wait(settings: Config, given: bool) -> float:
        """Seconds a turn waits for its MCP servers before it starts without them."""
        return max(settings.agent_mcp_startup_wait_seconds, settings.agent_mcp_given_wait_seconds) if given else settings.agent_mcp_startup_wait_seconds

    @staticmethod
    def turn_arguments(provider: AgentProvider, run_id: str, fence: FenceSpec | None, *, role: str | None,
                       isolated: bool = False, unloaded: tuple[str, ...] = (), coordinator: bool = False) -> dict[str, ClaudeTurnSettings]:
        """What each turn of agent run `run_id` playing `role` runs under where `provider` takes it (`takes_turn_settings`): the
        name peers message it by, its role then the id `galaius agents list` prints (`app-engineer-2b3c4d5e`: unique on the
        machine; a peer naming only the role gets each running one back to pick from) and its Bash output (its conversation compacts where Claude Code's own default puts it); the messages sent to it while it works where it reads them
        (`agent_queue.inbox_hook`); its launch task once a compaction replaced its conversation (`reg.brief_hook`); a RUNNING
        close no run reports back to refused (`reg.close_hook`); a command deleting a whole project refused (`folder_hook`),
        except inside a `fence`, where the run's record and galaius's interpreter are out of reach (its home is empty). `isolated`:
        a community agent's (`ClaudeTurnSettings.isolated`), named `community-<short id>` so no peer takes it for its caller's role.
        `unloaded`: the rules files it must not load (`ClaudeTurnSettings.unloaded`, `unloaded_rules`). A `bare` fence's
        folders its file tools are refused (`FenceSpec.refused`). `coordinator`: no run launched it, so it is the one that may ask the
        person (`registry.may_ask`): a close that makes the work wait for them is sent back (`ClaudeTurnSettings.waits_check`), in a fence too."""
        if not provider.takes_turn_settings:
            return {}
        return {"turn": ClaudeTurnSettings(bash_output_chars=config.claude_bash_output_chars,
                                     inbox_hook=agent_queue.inbox_hook(run_id) if provider.reads_mid_turn else None,
                                     brief_hook=None if fence else reg.brief_hook(run_id),
                                     close_hook=None if fence else reg.close_hook(run_id), folder_hook=None if fence else folder_hook(), isolated=isolated, unloaded=unloaded,
                                     waits_check=coordinator and not isolated,
                                     refused=() if fence is None else fence.refused(),
                                     name=f"{'community' if isolated else role or 'agent'}-{reg.short_id(run_id)}")}

    def digest(self, environment: Mapping[str, str], *parts: str) -> str:
        """`parts`, today's date (the one a prompt states), which folder it is (`_folder_identity`) and
        the content of each file the CLI reads at its start here (a rewrite with unchanged content keeps the same digest)."""
        digest = hashlib.sha256("\0".join((*parts, date.today().isoformat(), _folder_identity(self.cwd))).encode())
        for path in self.provider.startup_files(Path(self.cwd), environment):
            try:
                content = path.read_bytes()
            except OSError:
                content = b"\0absent"
            digest.update(f"\0{path}\0{len(content)}\0".encode())
            digest.update(content)
        return digest.hexdigest()

    async def start(self, run_id: str, argv: list[str], *, env: dict[str, str], ahead: bool = False, stderr: BinaryIO | None = None) -> asyncio.subprocess.Process:
        """`argv` started as run `run_id`'s child, its OWN stream written straight to disk (after the
        run's earlier turns when `stderr` is given, the caller's: a later turn's): piping it through
        a coroutine tied events to the caller's event loop, and a caller that spawned and returned
        lost every event. At OS level the stream survives the caller, or galaius, dying. `ahead`: it
        reads what it is to do from its stdin, written later (`hand`)."""
        later, env = stderr is not None, self.provider.child_environment(
            reg.participant_environment(env), mcp_wait_seconds=self.mcp_wait(settings := Config(), self.given),
            mcp_connect_seconds=settings.agent_mcp_connect_seconds)
        sink = reg.open_raw_events(run_id, append=later)
        stderr = stderr if later else reg.open_stderr(run_id, append=False)
        try:
            return await asyncio.create_subprocess_exec(
                *contained(_fenced(spawnable(argv, env), self.fence, self.provider, self.sender._replace(run_id=run_id)), run_id=run_id), cwd=self.cwd, env=env,
                # Never the launcher's own stdin: Claude Code waits 3 s for input on one that is no
                # terminal, and an MCP server's stdin carries its protocol.
                stdin=asyncio.subprocess.PIPE if ahead else asyncio.subprocess.DEVNULL,
                stdout=sink, stderr=stderr,
                **process_group_options(),  # own process tree, so stop() can end the whole of it
            )
        finally:
            sink.close()  # the child holds its own dup of the fd
            if not later:
                stderr.close()

    async def hand_or_end(self, process: asyncio.subprocess.Process, text: str, images: tuple[Path, ...] = ()) -> None:
        """`hand`, and END the child when its stdin is gone (`TaskNotHanded`): a child that heard no task is never
        left running — it answers « no task given » and spends a whole run while its caller is told nothing."""
        try:
            await self.hand(process, text, images)
        except (BrokenPipeError, ConnectionResetError) as error:
            with suppress(ProcessLookupError):
                process.kill()
            with suppress(Exception):
                await process.wait()
            raise TaskNotHanded(f"{self.provider.name} child {process.pid} could not be given its task ({error}); "
                                "it was ended — spawn it again") from error

    async def hand(self, process: asyncio.subprocess.Process, text: str, images: tuple[Path, ...] = ()) -> None:
        """Give a child started ahead what it is to do: its first and only stdin message (with `images`, for a CLI
        whose stdin message carries them: `AgentProvider.stdin_images`)."""
        process.stdin.write(self.provider.task_message(text, images))
        await process.stdin.drain()
        process.stdin.close()


class ChildLaunch(AheadLaunch):
    """How one ranked candidate's child starts, whichever run id it starts as: its provider's
    command and environment, its folder, its fence. A run's own child and a child started ahead of
    the next start (`WarmStart`) are the same launch."""

    #: The child's environment before its run id joins it.
    environment: dict[str, str]
    #: `provider.command`'s arguments that do not name the run.
    arguments: dict[str, object]
    #: Whether the child gets galaius's MCP server from `mesh_config` (its CLI registers none itself).
    meshed: bool
    #: The role the child plays (`GatewayServed.ROLE`); None: none, even one its parent's environment holds.
    role: str | None
    #: A community agent's child (`ClaudeTurnSettings.isolated`).
    isolated: bool = False
    #: The rules files it must not load (`ClaudeTurnSettings.unloaded`).
    unloaded: tuple[str, ...] = ()
    #: No run launched it (`ClaudeTurnSettings.waits_check`).
    coordinator: bool = False

    #: The run id launches are compared under (`key`).
    _ANY_RUN: ClassVar[str] = str(uuid.UUID(int=0))

    def env(self, run_id: str) -> dict[str, str]:
        """The environment MINUS any parent tag, set explicitly: a grandchild would otherwise inherit
        its grandparent's id and the tree would be wrong."""
        return {**GatewayServed.environment(self.environment, self.role), "GALAIUS_RUN_ID": run_id, "GALAIUS_PARENT_RUN_ID": run_id}

    def command_arguments(self, run_id: str, session: str) -> dict[str, object]:
        arguments = {**self.arguments, "run_id": session, "environment": self.env(run_id),
                     "mcp_config": mesh_config(run_id=run_id, role=self.role, fence=self.fence) if self.meshed else None}
        return arguments | self.turn_arguments(self.provider, run_id, self.fence, role=self.role, isolated=self.isolated, unloaded=self.unloaded, coordinator=self.coordinator)

    async def launch(self, run_id: str, session: str, task: str) -> asyncio.subprocess.Process:
        """Run `run_id`'s child doing `task` (as vendor session `session`): handed on its stdin as to a child started
        ahead when its CLI reads it there (with what it asks its CLI before the turn: `task_message`), else on its
        command line, or on its stdin when it does not fit one argument (`AgentProvider.on_stdin`)."""
        if not self.provider.starts_ahead:
            argv, stdin = self.provider.on_stdin(self.provider.command(task, **self.command_arguments(run_id, session)))
            process = await self.start(run_id, argv, env=self.env(run_id), ahead=stdin is not None)
            if stdin is not None:
                with suppress(BrokenPipeError, ConnectionResetError):   # it ended before reading its task: its stream says how
                    process.stdin.write(stdin)
                    await process.stdin.drain()
                    process.stdin.close()
            return process
        process = await self._ahead(run_id, session)
        await self.hand_or_end(process, task)
        return process

    async def _ahead(self, run_id: str, session: str) -> asyncio.subprocess.Process:
        return await self.start(run_id, self.provider.ahead_command(**self.command_arguments(run_id, session)), env=self.env(run_id), ahead=True)

    def slot(self) -> str:
        """Which launch this is, whatever run it serves: its command, environment, folder and fence."""
        argv = self.provider.ahead_command(**self.command_arguments(self._ANY_RUN, self._ANY_RUN))
        fence = self.fence.model_dump(mode="json") if self.fence is not None else None
        return hashlib.sha256(json.dumps([argv, self.env(self._ANY_RUN), self.cwd, fence], sort_keys=True).encode()).hexdigest()

    def key(self) -> str:
        """Whether a child started ahead for this launch is still fresh: each file its CLI reads at
        start holds the same content, and the date its prompt states is still today's."""
        return self.digest(self.environment, self.slot())

    async def start_ahead(self, run_id: str, session: str | None = None) -> asyncio.subprocess.Process:
        """A child started as run `run_id` (its vendor session `session`, the run id when None) before its
        task, reading it from its stdin."""
        return await self._ahead(run_id, session or run_id)


class ResumeLaunch(AheadLaunch):
    """How the next turn of run `run_id` starts: its provider's resume command (the message aside),
    environment, folder and fence, and the model, criterion and reasoning the current policy gives
    it. `launch_continuation` passes the message on the command line; a long-lived launcher starts
    the child before the message exists (`start_ahead`) and hands it later (`hand`)."""

    run_id: str
    session_id: str
    env: dict[str, str]
    #: `provider.resume_command`'s arguments besides the session and the message.
    arguments: dict[str, object]
    model: str | None
    criterion: str | None
    reasoning: str | None
    #: The revision of the run's role it was built on.
    agent_ref: AgentRevisionRef | None = None

    @classmethod
    def of(cls, provider: AgentProvider, run: reg.AgentRun, session_id: str, *, model: str | None, criterion: str | None, reasoning: str | None,
           environment: Mapping[str, str] | None = None) -> "ResumeLaunch":
        """The current policy's next turn of `run`, run in `environment` (this process's own when None),
        on the subscription `run` is pinned to (refused while it is at a cap), else this PC's own login, its session
        found there first (`registry.resumable`)."""
        environment = reg.resumable(provider, run, session_id, Caller.environ(environment))
        policy = load_policy()
        policy, _ = policy.for_launch(run.agent, reference=run.agent_ref)
        catalog = policy.catalog
        routed: dict[str, str] = {}
        if catalog is not None:
            if not run.agent:
                raise ModelUnavailable(sentence="Server catalog continuation requires a named role")
            criterion = policy.criterion_for(run.agent)
            if not criterion:
                raise ModelUnavailable(sentence=f"No model criterion for {run.agent!r}")
            routed, model = resume_model(run, policy, environment, provider=provider)
            reasoning = policy.effort_for(run.agent, f"{provider.name}/{model}" if model else None, chosen=run.reasoning_set)
        coarse_accepted = policy.accepts_coarse_tool_policy(run.agent, provider.name) if run.agent else False
        tools = tools_of(policy, run.agent, run.community is not None, run.community.member_tools if run.community is not None else ())
        provider.validate_tool_policy(tools, run.denied_tools, coarse_accepted=coarse_accepted)
        listed, denied = (tools, run.denied_tools) if run.community is not None else beside_given(policy, run.agent, tools, run.denied_tools)
        if refusal := provider.sandbox_refusal():
            raise ModelUnavailable(sentence=f"{provider.name} cannot continue this run on this PC: {refusal}")
        env = {**GatewayServed.environment(environment, None if run.community else run.agent), **routed, "GALAIUS_RUN_ID": run.run_id,
               "GALAIUS_PARENT_RUN_ID": run.run_id, **bare_settings(run.fence)}
        decides = fence_decides(provider, run.fence, run.permission_mode)
        arguments = dict(
            model=model, permission_mode=run.permission_mode, fence_decides=decides,
            reasoning=reasoning, agent=run.agent,
            allowed_tools=listed, denied_tools=denied,
            agent_prompt=(run.community.prompt(run.agent, run.parent_run_id or "") if run.community is not None
                          else _role_prompt(catalog, run.agent, provider, env) if catalog is not None else None),
            mcp_config=mesh_config(run_id=run.run_id, role=run.agent, fence=run.fence)
            if mesh_handed(provider, environment, mesh=run.mesh_enabled or grants_galaius(tools), alone=decides or run.community is not None) else None,
            coarse_accepted=coarse_accepted, base_url=routed.get("OPENAI_BASE_URL"),
            **AheadLaunch.turn_arguments(provider, run.run_id, run.fence, role=run.agent,
                                         isolated=run.community is not None, coordinator=run.parent_run_id is None,
                                         unloaded=_unloaded_rules(catalog, None if run.community else run.agent, provider, env)),
        )
        env.update(provider.effort_environment(reasoning))
        return cls(provider=provider, run_id=run.run_id, session_id=session_id, cwd=run.cwd or ".", env=env, arguments=arguments,
                   model=model, criterion=criterion, reasoning=reasoning, agent_ref=run.agent_ref, fence=run.fence, sender=run.sender,
                   given=run.community is None and run.agent in policy.gateway.given_roles)

    @property
    def served_tools(self) -> tuple[str, ...] | None:
        """What the run's record keeps of this turn's tools."""
        return served_tools(self.provider, self.arguments["allowed_tools"])

    def command(self, message: str) -> list[str]:
        return self.provider.resume_command(self.session_id, message, **self.arguments)

    def key(self, run: reg.AgentRun) -> str:
        """Whether a child started ahead for this turn still holds: the same command, environment and
        folder, the files its CLI reads at start unchanged, the same date, and no turn of `run`
        begun since (`lifecycle_token`: a turn another sender started wrote the session on)."""
        argv = self.provider.resume_ahead_command(self.session_id, **self.arguments)
        slot = json.dumps([argv, self.env, self.cwd, self.fence.model_dump(mode="json") if self.fence is not None else None], sort_keys=True)
        told = McpAnnouncement.told(self.run_id) if self.given else None
        return self.digest(self.env, slot, run.lifecycle_token or "", *(tool.model_dump_json() for tool in told or ()))

    async def start_ahead(self, stderr: BinaryIO) -> asyncio.subprocess.Process:
        """The turn's child, started now, reading its message from its stdin; its stream follows the
        run's earlier turns (before its message it writes only bookkeeping lines readers skip), its
        error output goes to `stderr` (kept only redacted, when the turn fails: `record_turn_stderr`)."""
        argv = self.provider.resume_ahead_command(self.session_id, **self.arguments)
        return await self.start(self.run_id, argv, env=self.env, ahead=True, stderr=stderr)


def _role_prompt(catalog: AgentCatalog, role: str, provider: AgentProvider, environment: Mapping[str, str]) -> str:
    """`role`'s prompt for `provider`, without the body its user instructions file already loads."""
    return catalog.role_prompt(role, loaded_from=coordinator_instructions(
        catalog, role, provider.user_instructions(environment)))


def _unloaded_rules(catalog: AgentCatalog | None, role: str | None, provider: AgentProvider, environment: Mapping[str, str]) -> tuple[str, ...]:
    """The coordinator's rules files `role`'s run must not load: its CLI's start reads them beside the role prompt (`_role_prompt`)."""
    if catalog is None or not provider.takes_turn_settings:
        return ()
    return tuple(str(path) for path in unloaded_rules(catalog, role, provider.user_instructions(environment), Path.home()))


@dataclass
class RunHandle:
    """A live run: its id, its process, and the task draining its output."""

    run_id: str
    process: asyncio.subprocess.Process
    pump: asyncio.Task = field(repr=False)
    model: str | None = None
    criterion: str | None = None
    reasoning: str | None = None

    async def wait(self) -> int:
        """Block until the run has ended AND every event has been persisted."""
        await self.pump
        return await self.process.wait()


class ContinuationHandle:
    """The launcher-owned lifecycle for a synchronous provider resume.

    The CLI and MCP surfaces both hand this same object around. Its daemon reaper survives either
    caller returning immediately, records the exit, and drains bounded stderr without leaving a
    child zombie behind.
    """

    def __init__(
        self, run_id: str, process: subprocess.Popen | deciding.Hosted, raw_index: int,
        stderr_file: BinaryIO, lifecycle_token: str,
    ) -> None:
        self.run_id = run_id
        self.process = process
        self.raw_index = raw_index
        self.stderr_file = stderr_file
        self.lifecycle_token = lifecycle_token
        self.completed = threading.Event()
        self.reaper: threading.Thread | None = None
        self.exit_code: int | None = None

    def wait(self) -> int:
        """Wait for the child and the recorder, so the registry is current before reading it."""
        # The reaper is the sole owner of waitpid. Calling process.wait() here as well races it:
        # one waiter consumes the child and the other can block forever on the already-reaped pid.
        self.completed.wait()
        return self.exit_code if self.exit_code is not None else -1


_CONTINUATION_LOCKS: dict[str, threading.Lock] = {}
_CONTINUATION_LOCKS_GUARD = threading.Lock()


def continuation_lock(run_id: str) -> threading.Lock:
    """One lock per run; callers re-read the registry after acquiring it."""
    with _CONTINUATION_LOCKS_GUARD:
        return _CONTINUATION_LOCKS.setdefault(run_id, threading.Lock())


def record_turn_stderr(run_id: str, stderr_file: BinaryIO) -> None:
    """A failed turn's error output (`stderr_file`'s last 8 KiB), bounded and redacted, as run
    `run_id`'s; a successful turn's is never kept."""
    try:
        stderr_file.seek(0, os.SEEK_END)
        size = min(stderr_file.tell(), 8192)
        stderr_file.seek(-size, os.SEEK_END) if size else None
        payload = stderr_file.read(size) if size else b""
    except (OSError, ValueError):
        payload = b""
    if not payload:
        return
    # Keep only a bounded, redacted diagnostic. It is never included in a normal successful reply.
    detail = _safe_process_detail(payload.decode(errors="replace"))
    with suppress(OSError):
        sink = reg.open_stderr(run_id, append=False)
        try:
            sink.write(detail.encode())
            sink.flush()
        finally:
            sink.close()


def _reap_continuation(lifecycle: ContinuationHandle) -> None:
    run_id = lifecycle.run_id
    process = lifecycle.process
    stderr_file = lifecycle.stderr_file
    code: int | None = None
    # A dispatcher is never parked between its child's collection and its record (`parking`).
    with parking.PARKING.reaping(process.pid):
        try:
            code = process.wait()
            if code:
                record_turn_stderr(run_id, stderr_file)
            # Its stream's mirror is the run-mirror holder's (`_mirror_pass` settles a run leaving the live set): a reaper
            # reads only its own turn.
            with suppress(Exception):
                reg.finish(
                    run_id, exit_code=code, first=lifecycle.raw_index, expected_pid=process.pid,
                    expected_lifecycle_token=lifecycle.lifecycle_token,
                )
        except Exception:
            with suppress(Exception):
                reg.finish(
                    run_id, exit_code=None, first=lifecycle.raw_index, expected_pid=process.pid,
                    expected_lifecycle_token=lifecycle.lifecycle_token,
                )
        finally:
            with suppress(Exception):
                stderr_file.close()
            lifecycle.exit_code = code
            lifecycle.completed.set()


def _reaped(lifecycle: ContinuationHandle) -> ContinuationHandle:
    """`lifecycle` with the reaper that collects its child started; the native dispatcher collects its own (`deciding.Host`)."""
    if isinstance(lifecycle.process, deciding.Hosted):
        return lifecycle
    lifecycle.reaper = threading.Thread(target=_reap_continuation, args=(lifecycle,),
                                        name=f"galaius-agent-reaper-{lifecycle.run_id[:8]}", daemon=True)
    lifecycle.reaper.start()
    return lifecycle


class Adopted:
    """A turn's child this process started before it was parked (`parking`): still its child, waited on again."""

    def __init__(self, pid: int) -> None:
        self.pid, self.returncode = pid, None

    def wait(self) -> int:
        """Its exit code as `Popen` says it (negative: the signal that ended it)."""
        if self.returncode is None:
            _, status = os.waitpid(self.pid, 0)
            self.returncode = os.waitstatus_to_exitcode(status)
        return self.returncode


def adopt_continuation(turn: parking.Turn) -> ContinuationHandle:
    """The lifecycle of a turn this process kept while parked, its reaper started again."""
    os.set_inheritable(turn.stderr_fd, False)
    return _reaped(ContinuationHandle(turn.run_id, Adopted(turn.pid), turn.raw_index, os.fdopen(turn.stderr_fd, "r+b"), turn.lifecycle_token))


def ended_continuation(turn: deciding.Turn, code: int | None, stderr: str) -> ContinuationHandle:
    """The turn the native dispatcher started and collected, recorded as its reaper records one."""
    lifecycle = ContinuationHandle(turn.run_id, deciding.Collected(turn.pid, code), turn.raw_index, deciding.ended_output(stderr), turn.lifecycle_token)
    _reap_continuation(lifecycle)
    return lifecycle


def restore_folder(run: reg.AgentRun, provider: AgentProvider, session_id: str, environment: Mapping[str, str], *, record_locked: bool = False) -> None:
    """Put `run`'s folder back before a turn resumes vendor session `session_id` in it, when it was
    removed (`run_folder.restore`), and say so in the run; raises `run_folder.FolderUnrecoverable`.
    Before anything reads the folder: a CLI's configuration lookup runs in it too."""
    if (restored := run_folder.restore(run.cwd, provider, environment, session_id)) is not None:
        record = reg.record_message_event_locked if record_locked else reg.record_message_event
        record(from_run=reg.FOLDER_RESTORED_SENDER, to_run=run.run_id, text=restored.sentence())


def launch_continuation(
    provider: AgentProvider,
    run: reg.AgentRun,
    session_id: str,
    message: str,
    *,
    model: str | None,
    criterion: str | None,
    reasoning: str | None,
    raw_index: int,
    record_locked: bool = False,
) -> ContinuationHandle:
    """Spawn one resumed turn and start its reaper before returning to a caller; a move held for `run` while its last
    turn worked (`registry.hold_move`) is made first."""
    run = reg.carry_held(run.run_id) or run
    restore_folder(run, provider, session_id, {**Caller.environ(), **(run.subscription.overlay() if run.subscription is not None else {})}, record_locked=record_locked)
    launch = ResumeLaunch.of(provider, run, session_id, model=model, criterion=criterion, reasoning=reasoning)
    argv, stdin = carried(provider, message, launch.command, lambda: provider.resume_ahead_command(session_id, **launch.arguments))
    return _spawn_turn(provider, argv, run, env=launch.env, raw_index=raw_index, model=launch.model, criterion=launch.criterion,
                       reasoning=launch.reasoning, served_tools=launch.served_tools, record_locked=record_locked, stdin=stdin, given=launch.given)


def carried(provider: AgentProvider, message: str, on_line: Callable[[str], list[str]],
            ahead: Callable[[], list[str]]) -> tuple[list[str], bytes | None]:
    """How a resumed turn's `message` reaches its child, whatever its length: on its command line when it fits one
    argument (`fits_argv`), else on its stdin — as the stdin message of a CLI started ahead (`starts_ahead`: `ahead()`'s
    command and `task_message`), or behind another CLI's `stdin_prompt` (`AgentProvider.on_stdin`)."""
    if not provider.starts_ahead:
        return provider.on_stdin(on_line(message))
    return (on_line(message), None) if fits_argv(message) else (ahead(), provider.task_message(message))


def launch_editor_turn(
    provider: AgentProvider, run: reg.AgentRun, message: str, *, environment: Mapping[str, str], raw_index: int | None = None,
    record_locked: bool = False,
) -> ContinuationHandle:
    """One turn of a conversation the owner began in his editor, continued elsewhere (the machine serving the web): it
    resumes the run's provider session — his editor's own session for a run continuing it (one conversation, one
    coordinator), a copy's for a copy made before. No role, so no peer name (`AheadLaunch.turn_arguments`): the session
    keeps the model and instructions it was begun with, and of galaius's turn settings only the hook that hands it what is
    sent while it works (`agent_queue.inbox_hook`, where its CLI reads mid-turn: 2026-12-20, a message sent to one in a long
    turn waited for that turn's end); the permission is the run's recorded one,
    the environment exactly `environment` (never this process's). `raw_index`: where its attempt's events begin (its queue
    item's, `EditorTurn`), the stream's end when None; `record_locked`: the caller holds `record_lock`."""
    session = run.provider_session_id or run.run_id
    restore_folder(run, provider, session, environment, record_locked=record_locked)
    decides = fence_decides(provider, run.fence, run.permission_mode)
    reads = provider.takes_turn_settings and agent_queue.reads_next_step(run)
    options = {"permission_mode": run.permission_mode, "fence_decides": decides,
               **({"turn": ClaudeTurnSettings(inbox_hook=agent_queue.inbox_hook(run.run_id), folder_hook=None if run.fence else folder_hook())} if reads else {}),
               # Inside its fence the editor's own galaius entry cannot start: the run's own, alone.
               **({"mcp_config": mesh_config(run_id=run.run_id, role=run.agent, fence=run.fence)} if decides and run.mesh_enabled else {})}
    argv, stdin = carried(provider, message, lambda text: provider.resume_command(session, text, **options), lambda: provider.resume_ahead_command(session, **options))
    env = {**GatewayServed.environment(environment, run.agent), "GALAIUS_RUN_ID": run.run_id}
    return _spawn_turn(provider, argv, run, env=env, raw_index=reg.raw_line_count(run.run_id) if raw_index is None else raw_index, model=run.model,
                       criterion=None, reasoning=None, record_locked=record_locked, stdin=stdin)


def _spawn_turn(
    provider: AgentProvider, argv: list[str], run: reg.AgentRun, *, env: Mapping[str, str], raw_index: int,
    model: str | None, criterion: str | None, reasoning: str | None, served_tools: tuple[str, ...] | None | EllipsisType = ...,
    record_locked: bool = False, stdin: bytes | None = None, given: bool = False,
) -> ContinuationHandle:
    """Start one resumed turn of `run` from `argv` and its reaper, before returning; `stdin`: its turn, written to the
    child's stdin then closed (`carried`)."""
    settings = Config()
    env = provider.child_environment(reg.participant_environment(env), mcp_wait_seconds=AheadLaunch.mcp_wait(settings, given),
                                     mcp_connect_seconds=settings.agent_mcp_connect_seconds)
    command, cwd = contained(_fenced(spawnable(argv, env), run.fence, provider, run.sender), run_id=run.run_id), run.cwd or "."
    McpAnnouncement.forget_given(run.run_id)   # what its first start was given: read again below, never told again from then
    stderr_file = tempfile.TemporaryFile()
    try:
        if deciding.Host.here is not None:
            process = deciding.Host.here.start(run.run_id, command, cwd=cwd, env=env, stdin=stdin)
        else:
            with reg.open_raw_events(run.run_id, append=True) as sink:   # the child holds its own descriptor of it
                process = subprocess.Popen(
                    command, cwd=cwd, env=env,
                    stdin=subprocess.DEVNULL if stdin is None else subprocess.PIPE, stdout=sink, stderr=stderr_file,  # never the launcher's stdin (`AheadLaunch.start`)
                    **process_group_options(),
                )
            if stdin is not None:
                with suppress(BrokenPipeError):   # it ended before reading its turn: its stream and exit status say how
                    process.stdin.write(stdin)
                with suppress(BrokenPipeError):
                    process.stdin.close()
    except BaseException:
        stderr_file.close()
        raise
    begin_turn = reg.begin_turn_locked if record_locked else reg.begin_turn
    current = begin_turn(
        run.run_id, pid=process.pid, model=model,
        requested_criterion=criterion, reasoning=reasoning, served_tools=served_tools,
    )
    if current is None:
        with suppress(Exception):
            process.terminate()
        with suppress(Exception):
            process.wait(timeout=5)
        stderr_file.close()
        raise RuntimeError(f"agent run {run.run_id!r} disappeared during continuation")
    ToolGateway.ahead(run.run_id)   # beside the turn, as at its first start: its pass, and what it is given now
    return _reaped(ContinuationHandle(run.run_id, process, raw_index, stderr_file, current.lifecycle_token))


async def mirror_while_alive(run_id: str, alive, *, interval: float = 1.0) -> None:
    """Keep the NORMALISED stream current while a run works.

    The child writes only the vendor's RAW stream; the provider-agnostic copy the VS Code panel
    reads is produced by ``read_events``. Nothing called it during a run, so a working agent
    looked idle its whole life and "watch the responses arrive" was impossible.

    Read only once its raw stream or messages moved (`stream_signature`), and then only what was appended
    (`StreamMirror`, as `_mirror_pass`): a whole re-parse each second of every working run was the PC service's
    largest cost left (2026-11-03). Failures are swallowed — this runs beside a live agent, and a transient read must
    never take its stream down; the failed run is read whole on its next tick.
    """
    stream, seen = reg.StreamMirror(run_id), None
    while alive():
        try:
            signature = reg.stream_signature(run_id)
            if signature != seen:
                stream.refresh()
                seen = signature
        except Exception:
            stream, seen = reg.StreamMirror(run_id), None
        await asyncio.sleep(interval)
    with suppress(Exception):
        reg.read_events(run_id)  # last pass so the final turn is not left unmirrored


async def _mirror_running_runs(alive, *, interval: float = 1.0, standby_scan: float = 15.0) -> None:
    """Keep EVERY live run's normalised stream current, not only the ones this process spawned.

    `agents spawn` detaches, so the pump started beside a run dies with its parent. The child
    keeps writing its raw stream, but the copy the VS Code panel reads is produced on demand — so
    a detached agent's activity froze on screen until something happened to call Python. Runs in
    the MCP server, alive whenever the user is working.

    Only stored records are considered, so sessions galaius did not start are never read, and
    settled runs are skipped by pid before any transcript is opened. One MCP server per computer
    does it (`registry.sole_holder`); the others wait their turn, reading the records every
    `standby_scan` seconds so that taking over costs one tick, not a cold read of every record
    (16 s at load 51).
    """
    mirrored: dict[str, tuple] = {}
    streams: dict[str, reg.StreamMirror] = {}
    failing: set[str] = set()
    scanned = float("-inf")
    with reg.sole_holder("run-mirror") as sole:
        while alive():
            try:
                holds = sole.holds()
            except OSError as error:
                if scanned == float("-inf"):
                    log.warning("agent run mirror cannot take its lock, live runs are not mirrored here: %s", error)
                holds, scanned = False, time.monotonic()
            if holds:
                try:
                    runs = reg.running_runs()
                except OSError:
                    runs = []
                mirrored = _mirror_pass(runs, mirrored, streams, failing)
            elif time.monotonic() - scanned >= standby_scan:
                with suppress(OSError):
                    reg.running_runs()
                scanned = time.monotonic()
            await asyncio.sleep(interval)


def _mirror_pass(runs: list[reg.AgentRun], mirrored: dict[str, tuple], streams: dict[str, reg.StreamMirror],
                 failing: set[str]) -> dict[str, tuple]:
    """One tick of `_mirror_running_runs`: bring each changed stream's mirror up to date from what it
    appended, settle each run that left. A run whose mirror fails is logged once (`failing`)."""
    for run in runs:
        signature = reg.stream_signature(run.run_id)
        if mirrored.get(run.run_id) == signature:
            continue  # nothing written since the last rebuild
        if run.run_id not in mirrored and run.run_id not in streams and reg.mirror_is_current(run.run_id):
            mirrored[run.run_id] = signature  # mirrored by the previous holder: parsed once it moves
            continue
        try:
            streams.setdefault(run.run_id, reg.StreamMirror(run.run_id)).refresh()
        except Exception:
            streams.pop(run.run_id, None)  # rebuilt whole on its next change
            if run.run_id not in failing:
                failing.add(run.run_id)
                log.warning("agent run %s: its live mirror failed, retried on its next change", run.run_id, exc_info=True)
            continue  # one half-written stream must not stop the rest
        mirrored[run.run_id] = signature
    live = {run.run_id for run in runs}
    # A run that LEFT the live set has exited. Nobody else notices: `agents spawn` detaches, so
    # its reaper died with the spawning CLI and `finish()` is never called — the record stays
    # "running" for good and every surface reading it shows a dead agent as still working
    # (2026-09-30, eight of them). Deriving it once here settles it on disk within one tick:
    # done / failed when its own stream reported an ending, interrupted when nothing did. Its last
    # lines (written as its process ended, after the previous tick) are mirrored first.
    for run_id in mirrored.keys() - live:
        with suppress(Exception):
            (streams.pop(run_id, None) or reg.StreamMirror(run_id)).refresh()
        with suppress(Exception):
            record = reg.get_run(run_id)
            if record is not None:
                reg.reconcile(record)
    for run_id in streams.keys() - live:
        streams.pop(run_id)
    return {run_id: sig for run_id, sig in mirrored.items() if run_id in live}


async def _reap(run_id: str, process, lifecycle_token: str) -> None:
    """Record how the run ended. EVENTS do not depend on this coroutine — the child writes them
    to disk itself (see :func:`run_agent`) — losing this task costs an exit code, never the
    stream."""
    try:
        code = await process.wait()
    except Exception:
        return
    with suppress(Exception):
        reg.read_events(run_id)
    reg.finish(
        run_id, exit_code=code, first=0, expected_pid=process.pid,  # a new run: its whole stream is this turn
        expected_lifecycle_token=lifecycle_token,
    )



def _require_known_intent(mode: str | None) -> None:
    """Refuse an intent NO registered CLI knows. One only SOME CLIs know is legal and narrows the
    ranked walk (`permission_mode_unsupported`)."""
    if mode is None:
        return
    accepted = {m.id for p in PROVIDERS.values() for m in p.permission_modes()}
    accepted.update(scope.value for scope in TouchScope)
    if mode not in accepted:
        known = "; ".join(
            f"{p.name}: {', '.join(m.id for m in p.permission_modes()) or 'none'}"
            for p in PROVIDERS.values()
        )
        raise ValueError(f"{mode!r} is not a permission intent any registered CLI accepts (known: {known})")


def effective_permission_mode(asked: str | None, provider_modes: Mapping[str, str] | None, policy: Policy, provider: str) -> str | None:
    """The permission a run on `provider` gets, and records: the one asked, else the workspace's for that
    provider, else the policy's default."""
    return asked or (provider_modes or {}).get(provider) or policy.default_touch_intent()


def _parent_pin(policy: Policy, parent: str | None, delegate: str | None) -> AgentRevisionRef | None:
    """The revision run `parent` delegates from: its record's, else its role's head. A ROLE launch under a catalog needs
    it, and says which of the two facts is missing; one naming a `delegate` capability resolves from the catalog itself
    (`CatalogSnapshot.delegated`), so an unreadable parent record never costs a run its critic."""
    parent_run = reg.get_run(parent) if parent is not None else None
    parent_ref = parent_run.agent_ref if parent_run is not None else None
    if parent_ref is None and parent_run is not None and parent_run.agent and policy.catalog is not None:
        # A conversation begun before its role was pinned (the editor's, forked into the app) runs the role's latest revision
        # at each turn (`ResumeLaunch.of`): its children resolve from that one, never from nothing.
        try:
            latest = policy.catalog.snapshot.role(parent_run.agent)
            parent_ref = AgentRevisionRef(id=latest.id, revision=latest.revision)
        except RoleAbsent:
            pass
    if policy.catalog is not None and parent is not None and delegate is None:
        if parent_run is None:
            raise ModelUnavailable(
                sentence=f"Parent run {parent} is not among this computer's run records ({reg.agents_dir()}); "
                "launch with `--delegate ask_<role>` (agent_spawn: `delegate=ask_<role>`), which needs no parent record")
        if parent_ref is None:
            raise ModelUnavailable(sentence=f"Parent run {parent} ran without a server revision, so a role cannot resolve from it; "
                "launch with `--delegate ask_<role>` (agent_spawn: `delegate=ask_<role>`), which needs none")
    return parent_ref


def launch_pin(policy: Policy, agent: str | None, *, reference: AgentRevisionRef | None, parent: str | None,
               delegate: str | None) -> tuple[str, AgentRevisionRef | None]:
    """The role and the exact revision a launch under run `parent` starts (`Policy.launch_pin`; no revision: the role's
    head), read as `resolve_role` reads them and without building the launch's policy: what a start is judged by before
    anything starts (`spawn_line.Spawn.reach`)."""
    return policy.launch_pin(agent, reference=reference, parent=_parent_pin(policy, parent, delegate), capability=delegate)


def resolve_role(policy: Policy, agent: str | None, *, reference: AgentRevisionRef | None, parent: str | None,
                 delegate: str | None) -> tuple[Policy, str, AgentRevisionRef | None]:
    """The policy, role and catalog revision a launch runs as (`Policy.for_launch`), its parent the run
    `parent` (`_parent_pin`). A role absent from the catalog this process holds is looked for once in the
    server's own: an agent made a moment ago is not in it before the next renewal (`CatalogConnection.renew_every`)."""
    def chosen(held: Policy) -> tuple[Policy, str]:
        return held.for_launch(agent, reference=reference, parent=_parent_pin(held, parent, delegate), capability=delegate)

    try:
        policy, role = chosen(policy)
    except RoleAbsent:
        if policy.catalog is None:
            raise
        with CatalogConnection.renewing():
            fresh = load_policy()
        if fresh.catalog is None or fresh.catalog.snapshot.cursor == policy.catalog.snapshot.cursor:
            raise
        policy, role = chosen(fresh)
    if not role:
        raise ModelUnavailable(sentence="Choose a named agent role; anonymous delegation bypasses role criteria")
    if policy.catalog is None:
        return policy, role, None
    selected = policy.catalog.role(role)
    return policy, role, AgentRevisionRef(id=selected.id, revision=selected.revision)


def _held(provider: str, logins: Iterable[UUID | None]) -> tuple[admission.Hold, ...]:
    """The usage-limit holds among `provider`'s `logins`, the one reopening first ahead; empty when none is held."""
    holds = (hold for login in logins if (hold := admission.Hold.usage(provider, login)) is not None)
    return tuple(sorted(holds, key=lambda hold: hold.until if hold.until is not None else math.inf))


def _next_login_takes(spares: Mapping[str, Sequence[UUID | None]], candidate: reg.LaunchCandidate, shut: UUID | None) -> bool:
    """Whether walked `candidate`, its login `shut` just now, has another nothing shuts for it. True only while `shut` reads shut,
    and the walk takes an unshut one first, so each login is asked once."""
    unshut = lambda login: quota.shut(candidate.provider, candidate.model, subscription=login) is None   # noqa: E731
    return candidate.provider in spares and not unshut(shut) and any(unshut(login) for login in spares[candidate.provider])


#: The most candidates a `no_candidate` refusal's record carries (`NoCandidate.skips`).
_SKIPS_KEPT: int = next(bound.max_length for bound in NoCandidate.model_fields["skips"].metadata if hasattr(bound, "max_length"))
#: What a `no_candidate` line says, in the characters a spawn's place keeps (`spawn_line.Place.said`): its first reasons (the table's
#: order), the first candidates of each and the first one's words, cut in their middle to fit (a vendor's own run to kilobytes; what
#: to do closes them).
_LINE_MAX, _REASONS_SAID, _NAMES_SAID = 500, 3, 2


def _no_candidate(agent: str, skipped: Sequence[reg.SkippedCandidate]) -> ModelUnavailable:
    """The refusal of a start none of `skipped` could take, whatever the table's length: its record keeps the first candidate of
    every reason, then the others in the table's order up to its bound; its words are one line."""
    reasons: dict[str, list[int]] = {}
    for index, entry in enumerate(skipped):
        reasons.setdefault(entry.reason, []).append(index)
    firsts = {indexes[0] for indexes in reasons.values()}
    kept = sorted(firsts | set(itertools.islice((index for index in range(len(skipped)) if index not in firsts), max(_SKIPS_KEPT - len(firsts), 0))))
    shown = []   # per reason said: its heading and its first candidate's words
    for reason, indexes in itertools.islice(reasons.items(), _REASONS_SAID):
        names = [f"{skipped[index].candidate.provider}/{skipped[index].candidate.model}" for index in indexes[:_NAMES_SAID]]
        if more := len(indexes) - len(names):
            names.append(f"+{more}")
        shown.append((f"{len(indexes)} {reason} ({', '.join(names)}: ", " ".join((skipped[indexes[0]].message or "no details recorded").split())))
    head = f"No candidate for {agent!r} can start on this machine: "
    tail = f"; +{left} other reasons" if (left := len(reasons) - len(shown)) else ""
    # The words' room, shared evenly: what the headings, their closing « ) » and the separators leave.
    room = max((_LINE_MAX - len(head) - len(tail) - sum(len(heading) + 3 for heading, _ in shown)) // max(len(shown), 1), 20)
    said = [f"{heading}{why if len(why) <= room else f'{why[:room // 2]}…{why[len(why) - (room - room // 2 - 1):]}'})" for heading, why in shown]
    return ModelUnavailable(
        NoCandidate(skips=tuple(PassedOverCandidate(provider=entry.candidate.provider, model=entry.candidate.model, reason=entry.reason, until=entry.until)
                                for entry in (skipped[index] for index in kept))),
        f"{head}{'; '.join(said) or 'the ranked list is empty'}{tail}"[:_LINE_MAX],
    )


async def run_agent(
    provider: AgentProvider | None,
    task: str,
    *,
    name: str | None = None,
    cwd: str,
    agent: str | None = None,
    agent_ref: AgentRevisionRef | None = None,
    revision_chosen: bool | None = None,
    delegate: str | None = None,
    model: str | None = None,
    parent_run_id: str | None = None,
    permission_mode: str | None = None,
    profile: str | None = None,
    mesh: bool = True,
    image_paths: tuple[Path, ...] = (),
    denied_tools: tuple[str, ...] = (),
    provider_modes: dict[str, str] | None = None,
    quota_window: float | None = None,
    fence: FenceSpec | None = None,
    environment: Mapping[str, str] | None = None,
    warm: WarmStart | None = None,
    subscription: RunSubscription | None = None,
    choices: SubscriptionChoices | None = None,
    run_id: str | None = None,
    asked_by: tuple[str, ...] = (),
    inherited_asks: Mapping[str, float] | None = None,
    passed_over: tuple[tuple[str, str | None], ...] = (),
    community: CommunityAgent | None = None,
    reasoning: ReasoningLevel | None = None,
    registered: Callable[[str], None] | None = None,
    origin: reg.RunOrigin | None = None,
    asked_on: tuple[str, UUID | None] | None = None,
    own_task: str = "",
    beside: str = "",
    title: str = "",
    project_id: UUID | None = None,
) -> RunHandle:
    """Spawn an agent run and register it, returning as soon as it is alive. `reasoning`: the effort a person set on this
    conversation, over its role's.

    Returns immediately by design: the supervisor's whole value is watching work in flight, so
    the run must be visible in the registry before it finishes.

    ``quota_window`` buys that promise back for a caller that can afford to wait: a vendor takes
    several seconds to answer "you've reached your limit", and a caller returning in four cannot
    fall through to the next candidate for a refusal that has not arrived yet. A human launching
    from the terminal waits; a supervisor watching in-flight work does not, so the default stays
    the short one (:func:`_quota_probe`).

    ``registered`` is called with the run's id the moment its first candidate's record exists, before that candidate's quota window
    (`_quota_probe`) is looked through: a caller that has the run to show answers there, and what follows (a refused candidate
    giving way to the next ranked one, the end of the walk, a start that fails) is the run's own, read on its record. Called under
    the caller's own `run_id` only (`named`): a child started ahead brings an id of its own, so no id is promised before the walk ends.

    ``project_id`` is the project the start names (`AgentStartSpec.project`): its team is on the first card (`relations.card`),
    drawn before the server hears of the run.

    ``profile`` names one of the OPERATOR's own profiles (``GALAIUS_PROFILE_*`` in config),
    deciding what this agent runs on — so the critic can sit on a local model while the reviewer
    stays frontier. Resolves through :mod:`galaius.agents.catalog.profiles` to a fixed, allow-listed
    overlay; a caller cannot hand over an environment, because a model that can set
    ``LD_PRELOAD`` or ``PATH`` on the process it spawns has escaped every other guard here.

    ``environment`` is the one the run's CLI starts in and its candidates are judged against
    (credentials, the folder-settings switch, a parent run's tag); this process's own when None.
    A long-lived caller serving others (the machine runner) passes the scrubbed one it owns.

    ``community`` starts a community agent (`galaius.agents.catalog.community`) as the child of the run asking: as that run's role,
    revision, permission mode and denied tools (plus `community.DENIED_TOOLS`), with no MCP server, inside its own fence
    working in its own folder, its prompt the entry's delimited text, named after the entry. Refused for a caller that is
    not an agent run playing a role, and where this PC cannot build the fence.

    ``origin`` says who starts it (`registry.RunOrigin`): None is a web start when it carries ``choices``, else this PC's
    own (a terminal, an agent); a child of a workflow step is one whatever it says. A start the web offered
    logins walks those; any other walks his, and leaves one at a share of his switch rule (`Policy.switch`). ``asked_on`` is the login (program, subscription;
    None this PC's own) a run started again was on: the walk's own, as the first ranked program's or the pin is at a start;
    every other login is taken only read under his shares. A run started again keeps its recorded ``origin``, None included.

    ``passed_over`` names candidates (provider, model) it never starts on: each model whose limit refused the brief it
    relaunches (`registry.Relaunch.passed_over`). Skipped in the ranked walk as refused for quota, never re-ranked.

    ``asked_by`` and ``inherited_asks`` are recorded as it starts (`AgentRun`): the card its brief carries
    (`relations.card`) names every run it works for, a maker a critic is spawned for and a hand-off's askers included.

    ``fence`` starts every turn of the run inside the OS fence that spec builds (:mod:`galaius.isolation.fence`),
    recorded on the run and built again at each turn from the machine's levels as they are then.

    ``parent_run_id`` defaults to ``GALAIUS_PARENT_RUN_ID`` — set on a spawned agent's own MCP
    server by :func:`mesh_config` — so an agent spawning an agent produces a connected tree with
    nobody passing the id by hand.

    ``subscription`` pins the run to one subscription signed in here (`RunSubscription`): its CLI
    alone, its login folder alone, its caps checked before the start; a child asking none runs on its
    parent run's (`RunSubscription.resolve`). None: this PC's default login.

    ``choices`` (a web start's, never a child's) names one subscription per provider: the walk runs each
    candidate on its provider's, its caps checked first (a capped one is passed over, saying so), a
    provider named none on this PC's default login; the run is pinned to the one its candidate started on.

    ``run_id`` is the id a caller already handed out for it (`spawn_line`: a spawn that waited its
    turn); a new one when None. A child started ahead (`warm`) brings its own, so none is taken for it.

    ``image_paths`` is an optional tuple of existing absolute PNG, JPEG, or WebP paths. The
    provider and resolved model are checked before any child process is created.

    ``provider`` None means the ranked choice: the role's criterion is ranked ONCE across every
    registered CLI (:func:`rank_candidates`) and the list is walked in order until a candidate
    can start here — installed, switched on, logged in, honouring the requested mode and
    attachments, AND not refused for quota or rate limit in the few seconds after it starts
    (:func:`_quota_probe`, #181) — the one failure only the provider itself can report, so it is
    checked moments after start rather than before. A named provider is the same list filtered
    to it and never falls through, quota included: the caller chose, so its failure is reported
    as such. Every other fall-through happens only BEFORE the child exists; whatever else
    happens once it can act — a denial, a crash, a stop — is that run's outcome and is never
    replayed on another candidate. Falling through never relaxes the criterion: the next
    candidate is still ranked under it, and every skip (quota included) is recorded on the run
    that finally started, naming which candidate ran and why each earlier one was passed over.
    """
    environment = _speaks(environment)
    parent, parent_run, ancestor, pinned = _asked_from(parent_run_id, environment, subscription)
    for choice in (choices.subscriptions if choices is not None and not (pinned is not None and pinned.lent) else ()):
        # The caps the server names for each of his subscriptions here, kept for a run taking one beside its login (`_held_keys`).
        with contextlib.suppress(SubscriptionRefused, OSError, ValueError):
            Subscription.of(choice.subscription_id).remember_limits(choice.limits)
    if choices is not None and not (pinned is not None and pinned.lent):
        # A key of a program this start names others of, and not it, is no longer one the server offers here.
        named = {choice.subscription_id for choice in choices.subscriptions}
        offered_programs = {choice.provider for choice in choices.subscriptions}
        for one in Subscription.all():
            if one.provider in offered_programs and one.id not in named and _keyed(one.program):
                one.forget_limits()
    origin = "workflow" if any(one is not None and one.origin == "workflow" for one in (ancestor, parent_run)) else \
        origin or (None if asked_on is not None else "web" if choices is not None else "pc")
    if parent is not None or ancestor is not None:
        own_task = ""   # a start made from inside a run carries that run's words, never the person's, whatever it says
    ranked_freely = provider is None  # no CLI named by the caller: the rule may reach a key program beside the pin
    if pinned is not None:
        environment = pinned.bound(environment)
        provider = _pinned_program(pinned, provider)
    if community is not None:
        if parent_run is None or not parent_run.agent:
            raise ModelUnavailable(sentence="A community agent works for the agent run that starts it: start it from an agent run playing a role (one launched with `--delegate ask_<role>` is)")
        provider = _confining(provider)
        # Less than its caller: its role, revision and permission mode, its denials and ours, no MCP server but its lent tools
        # (`isolated`, `mesh_config`: request_tool, `galaius.agents.lending`), in
        # the community fence (`CommunityAgent.fence`), working in its own folder.
        # A member's holder (`CommunityAgent.holding`) plays the role holding it, the one the gateway serves its tools to.
        agent, agent_ref = _community_role(community, parent_run)
        delegate, mesh, name = None, True, community.label()
        permission_mode, denied_tools = parent_run.permission_mode, tuple(dict.fromkeys((*parent_run.denied_tools, *denied_tools, *community_agents.DENIED_TOOLS)))
        tools_of(load_policy(), agent, community=True, holding=community.member_tools)   # refused before its folder and the files handed to it are made
        community, fence = community.fence(cwd, pinned, provider)
        cwd = str(community.work)
    validated_images = validate_image_paths(image_paths)
    validate_denied_tools(denied_tools)
    for provider_name, mode in (provider_modes or {}).items():
        if provider_name not in PROVIDERS:
            raise ValueError(f"Unknown provider in workspace permissions: {provider_name!r}")
        PROVIDERS[provider_name].validate_permission_mode(mode)
    if provider is None:
        # A caller's own mistake is refused before any policy or catalog is read.
        _require_known_intent(permission_mode)
    policy = load_policy()
    default_permission_mode = policy.default_touch_intent()
    if provider is None and permission_mode is None:
        _require_known_intent(default_permission_mode)
    if provider is not None:
        provider.validate_permission_mode(effective_permission_mode(permission_mode, provider_modes, policy, provider.name))
        if not provider.available():
            raise RuntimeError(
                f"the {provider.name!r} CLI is not installed (looked for {provider.binary!r} on PATH). "
                "galaius drives the vendor's own binary with your own login; install and sign into "
                "it first."
            )
        if validated_images and not provider.image_attachment_support():
            raise RuntimeError(
                f"the {provider.name!r} provider does not support image attachments"
            )
    policy, agent, selected_ref = resolve_role(policy, agent, reference=agent_ref, parent=parent, delegate=delegate)
    # Named by whoever asked, never by the parent's own revision: that one may name another later (`turns.revision`).
    if revision_chosen is None:
        revision_chosen = agent_ref is not None and policy.catalog is not None and policy.catalog.superseded(agent)
    if provider is not None and not policy.provider_active(provider.name):
        raise ModelUnavailable(sentence=policy.off_sentence(provider.name))
    named = run_id is not None
    run_id = run_id or str(uuid.uuid4())
    # The brief's images are the run's own from here (`RunMedia`): what its agent is handed, what its record names.
    shown = reg.RunMedia.keep_files(run_id, validated_images)
    kept = tuple(reg.RunMedia.path(run_id, name) for name in shown)
    definition_path = policy.catalog.definition_path(agent) if policy.catalog is not None else None
    # Policy speaks for an agent with no own model: a profile is written once, worn by many —
    # the reason it exists.
    required_model = policy.criterion_for(agent)
    if profile:
        known = profiles_from(environment)
        if profile not in known:
            raise RuntimeError(
                f"no such profile {profile!r}. Define it in ~/.galaius/config.env as "
                f"GALAIUS_PROFILE_{profile.upper()}=<provider>/<model>; "
                f"known: {', '.join(sorted(known)) or 'none'}"
            )
    if not required_model:
        raise ModelUnavailable(sentence=f"No model criterion for {agent!r}; configure it in the agent policy UI")
    if required_model and profile:
        raise ModelUnavailable(
            sentence="A named agent's model policy cannot be bypassed with a provider profile. "
            "Change the agent's rule in the policy UI instead."
        )
    asked_model, model = model, required_model   # a model asked for by name goes first below, its role's rule behind it
    weights = policy.weights_for(agent)
    # Explicit provider only narrows the pool; every candidate uses the same preflight.
    # His keys of the programs its rule names, beside the login it is pinned to (`_held_keys`): each such candidate runs on
    # the first of them under its caps, as a web start's offered subscriptions do.
    pool, keys, among = _drawn_on(provider, pinned, model, beside=ranked_freely and community is None)
    by_name = {p.name: p for p in pool}
    for choice in (choices.subscriptions if choices is not None and pinned is None else ()):
        among.setdefault(choice.provider, []).append(choice.subscription_id)   # a web start's offered ones
    table = RoleTable(agent=agent, rule=model, weights=weights, environment=environment, providers=pool, among=among,
                      effort=policy.effort_for(agent, chosen=reasoning))
    # An agent's start: it names a parent (recorded here or not) or descends from a run.
    candidates = table.walked(asked_model, by_agent=parent is not None or ancestor is not None)
    skipped: list[reg.SkippedCandidate] = []
    #: How many children this run has already handed to the vendor that owns session ids.
    #: The first gets the run id itself, so `claude --resume <run_id>` works; a later one
    #: gets a fresh id, because the vendor refuses an id a dead child already claimed
    #: ("Session ID ... is already in use") and the fall-through would die on arrival.
    vendor_sessions = 0
    reading = functools.cache(lambda: read_only_fence(cwd, run_id))  # built once, for the first read-only candidate
    chosen: reg.LaunchCandidate | None = None
    copied: dict[str, Path] | None = None   # the login folders the fence state's private copies were last taken from
    chosen_ahead: ChildLaunch | None = None
    chosen_provider: AgentProvider | None = None
    chosen_login = ""
    process: "asyncio.subprocess.Process | None" = None
    model: str | None = None
    effort = policy.effort_for(agent, chosen=reasoning)
    auth_cache: dict[tuple[str, str], tuple[bool | None, str]] = {}
    allowed_tools = tools_of(policy, agent, community is not None, community.member_tools if community is not None else ())
    listed_tools, unlisted_tools = (allowed_tools, denied_tools) if community is not None else beside_given(policy, agent, allowed_tools, denied_tools)
    # A model that refused for quota a moment ago refuses again: passing it over BEFORE the spawn
    # is what stops every launch paying the same dead-child tax. It goes to the END of the walk, never
    # out of it: tried once every other candidate refused or could not start — a stale note must never
    # be why nothing can run (16ed211e: two Codex models refused for the login, then the run failed
    # with the noted model never asked).
    # A web start's subscriptions per provider, in his order (none when the run is pinned already): each candidate runs
    # on the first of its provider's under its caps, in a fence binding that login alone (every other offered one
    # closed); a provider offered none runs on this PC's default login. Never two in one run.
    offered = {} if choices is None or pinned is not None else \
        {provider: [RunSubscription.of(choice) for choice in choices.of(provider)] for provider in dict.fromkeys(choice.provider for choice in choices.subscriptions)}
    candidates, offered = walk.start_order(candidates, {**keys, **offered})
    caps: list[SubscriptionCap] = []
    pinned_id = pinned.subscription_id if pinned is not None else None
    lends: RunSubscription | None = None  # set once a candidate runs on a key beside its login (`_held_keys`)
    # A start no one offered logins (this PC's terminal, an agent: no web `choices`) walks every login of his a candidate's CLI may
    # run on, the run's own first, as a resume does (`walk.logins_from`), each under his switch rule (`walk.switch_shut`): one held
    # or at his share hands it to the next at once. A workflow step, a member's lent run and a community agent keep their one;
    # a key spends cash and is no login walked.
    walking = choices is None and community is None and origin != "workflow" and not (pinned is not None and pinned.lent)
    named_login = subscription is not None   # a login named for this start stays while its vendor runs it
    # A program that cannot run here (off, not installed) has no login to walk or wait on: its candidates say why.
    walked_clis = [cli for cli, each in by_name.items() if walking and cli not in offered and each.auth_home_env and not _keyed(each)
                   and policy.provider_active(cli) and each.available()]
    # The walk's own login, exempt from the reading a login walked to needs: the one a run started again was on, else the pin
    # or this PC's own of the first ranked program that can run here. Another program's own login is walked to.
    own_program = Subscription.of(pinned.subscription_id).program.name if pinned is not None and pinned.subscription_id is not None else \
        next((each.provider for each in candidates if each.provider in by_name and by_name[each.provider].available() and policy.provider_active(each.provider)), None)
    current = asked_on if asked_on is not None else (own_program, pinned_id)
    walkable = {cli: [login for login in walk.logins_from(cli, current[1] if cli == current[0] else pinned_id)
                      if login is None or Subscription.signed_in(login)] for cli in walked_clis}
    leaving = current[0] is not None and walk.login_lost(*current)
    spares: dict[str, list[UUID | None]] = {}
    at_share: dict[str, tuple[admission.Hold, ...]] = {}   # per CLI, the logins his rule left out: waited on beside the held ones
    read_for: set[str] = set()   # the CLIs whose unread logins this start has read

    def judge(cli: str) -> None:
        """`cli`'s walked logins under his rule now: the ones a turn may take, and the holds of the ones it may not."""
        entries = {login: walk.switch_shut(cli, login, policy.switch, current=(cli, login) == current, kept=named_login, leaving=leaving)
                   for login in walkable[cli]}
        if origin != "pc" and cli == current[0] and current[1] in entries and not any(entry is None and quota.shut(cli, None, subscription=login) is None for login, entry in entries.items()):
            entries[current[1]] = None   # a conversation of his started again: its login still answers and no other may take it (`walk.of_run`)
        spares[cli] = [login for login, entry in entries.items() if entry is None]
        left = tuple(hold for login, entry in entries.items() if entry is not None and (hold := admission.Hold.switch_rule(
            cli, login, policy.switch, walked=(cli, login) != current, leaving=leaving)) is not None)
        # Beside them, its own login signed out: signed in again, it starts there.
        lost = admission.Hold.of_login(cli, current[1]) if left and leaving and cli == current[0] else None
        at_share[cli] = (*left, *((lost,) if lost is not None else ()))
        if cli in logins:
            logins[cli] = spares[cli]

    logins: dict[str, list[UUID | None]] = {}
    for cli in walkable:
        judge(cli)

    async def read_unless_open(cli: str, model: str) -> None:
        """Nothing a turn may take on `cli` is open for `model`: the logins never read are read once and judged again, never
        before (a start on an open login waits for no reading)."""
        if cli in walkable and cli not in read_for and not any(quota.shut(cli, model, subscription=login) is None for login in spares[cli]):
            read_for.add(cli)
            await usage_asks.read_unread([(cli, login) for login in walkable[cli] if (cli, login) != current], environment, policy.switch)
            judge(cli)

    # The logins a candidate may run on: its provider's offered ones, in his order, else its walked ones, else the run's own.
    logins |= {provider: [option.subscription_id for option in options] for provider, options in offered.items()} | spares
    # A quota note is read against the login a candidate would first run on: the first one whose window is open.
    noted = {index: until for index, candidate in enumerate(candidates)
             if (until := _noted_until(candidate.provider, candidate.model, logins.get(candidate.provider, [pinned_id]))) is not None}
    # A login whose usage window refused a turn and named its reopening is out of the walk until then (`admission`),
    # asked afresh before each candidate: a refusal heard from one model pauses its login's others, and a provider
    # offered several runs on the next of them (`first_under_cap`). Every login of every candidate held: the spawn waits
    # in line (`admission.Paused`) for the one reopening first, never refused for it.
    waits: dict[int, tuple[admission.Hold, ...]] = {}
    chosen_index = -1
    pending = deque([index for index in range(len(candidates)) if index not in noted] + sorted(noted, key=noted.__getitem__))   # every unit shut: the one reopening first is asked first
    #: Candidates passed over only because this login was refused them before, or because its check did not complete: asked again,
    #: once, when nothing else started — the same never-a-veto rule as a quota note, at the cost of one refused start.
    remembered: list[int] = []
    not_served: set[int] = set()   # of them, the models the vendor or the program does not serve this account
    asking_again = False
    while pending or (chosen is None and remembered and not asking_again):
        if not pending:
            asking_again = True
            if waits:   # a login reopens: what this account is not served is no candidate, never asked again instead of waiting
                remembered = [index for index in remembered if index not in not_served]
                if not remembered:
                    break
            pending.extend(remembered)
            skipped = [entry for entry in skipped if entry.candidate not in (candidates[index] for index in remembered)]
        index = pending.popleft()
        candidate = candidates[index]
        if (candidate.provider, candidate.model) in passed_over:
            skipped.append(_skip_record(candidate, _skip("quota_exceeded", f"{candidate.provider}/{candidate.model} refused this brief before it started; relaunched on the next ranked model")))
            continue
        candidate_provider = by_name[candidate.provider]
        candidate_pin, candidate_env = pinned, environment
        own_login = False   # runs on this PC's own login though logins were offered (`_own_login_takes`)
        if candidate.provider not in offered:
            await read_unless_open(candidate.provider, candidate.model)
            walked = spares.get(candidate.provider, logins.get(candidate.provider, [pinned_id]))
            ready = [login for login in walked if admission.Hold.usage(candidate.provider, login) is None]
            if not ready:
                waits[index] = holds = (*_held(candidate.provider, walked), *at_share.get(candidate.provider, ()))
                skipped.append(_skip_record(candidate, _skip("quota_exceeded", admission.Hold.said(holds)),
                                            until=min((hold.until for hold in holds if hold.until is not None), default=None)))
                continue
            # The first nothing shuts for this model.
            taken = min(ready, key=lambda login: quota.shut(candidate.provider, candidate.model, subscription=login) is not None)
            if taken != pinned_id:   # runs on another of his logins than the one it was asked on (`spares`)
                candidate_pin = None if taken is None else RunSubscription(subscription_id=taken, limits=Subscription.of(taken).limits() or SubscriptionLimits())
                own = Subscription.unpinned(environment)
                candidate_env = own if candidate_pin is None else candidate_pin.bound(own, candidate.provider)
                log.warning("run %s: %s/%s starts on %s, not on %s", (run_id or "-")[:8], candidate.provider, candidate.model,
                            taken or "this PC's own login", pinned_id or "this PC's own login")
        else:
            options = offered[candidate.provider]
            if _keyed(candidate_provider):  # each key runs only an id its own vendor list names
                options = [option for option in options if option.subscription_id is None or (known := Subscription.of(option.subscription_id).vendor_models()) is None
                           or candidate_provider.model_name(candidate.model) in known]
            own_login = _own_login_takes(candidate_provider, candidate.model, options)
            barred: tuple[admission.Hold, ...] = ()   # this PC's own login left out by his rule, waited on beside the offered ones
            if own_login:
                await usage_asks.read_unread([(candidate.provider, None)], environment, policy.switch)
                all_lost = all(walk.login_lost(candidate.provider, option.subscription_id) for option in options)
                if walk.switch_shut(candidate.provider, None, policy.switch, current=False, leaving=all_lost) is not None:
                    own_login = False
                    if hold := admission.Hold.switch_rule(candidate.provider, None, policy.switch, walked=True, leaving=all_lost):
                        barred = (hold,)
            if own_login:   # every login he offered is held or signed out, this PC's own answers
                log.warning("run %s: every %s login offered is held or signed out: %s runs on this PC's own login", (run_id or "-")[:8], candidate.provider, candidate.model)
            else:
                candidate_pin, candidate_env, passed = RunSubscription.first_under_cap(options, environment, candidate.provider, candidate.model)
                # With every offered one held or signed out, this PC's own login was looked at too (`_own_login_takes`): held, it is waited on beside them.
                own_held = (None,) if candidate_pin is None and not _keyed(candidate_provider) \
                    and all(quota.login_pause(candidate.provider, subscription=option.subscription_id) is not None for option in options) else ()
                if holds := (*_held(candidate.provider, (*passed.held, *own_held)), *(barred if candidate_pin is None else ())):
                    waits[index] = holds  # waited on should this candidate not start on another of his logins
                if candidate_pin is None:
                    caps.extend(passed.caps)
                    skipped.append(_skip_record(candidate, _skip("quota_exceeded", admission.Hold.said(holds)),
                                                until=min((hold.until for hold in holds if hold.until is not None), default=None)) if holds and not passed.said
                                   else _skip_record(candidate, _skip("subscription_capped" if passed.caps else "subscription_missing", passed.said)))
                    continue
        candidate_pin_id = candidate_pin.subscription_id if candidate_pin is not None else None
        # Named once per role, per provider (`accepts_coarse_tool_policy`) — a provider that can
        # only enforce a SANDBOX, not this role's specific tool names, runs it anyway only when
        # the operator recorded that tradeoff for THIS role; never a default, never widened by
        # naming it for a sibling role or a different provider.
        candidate_coarse_accepted = policy.accepts_coarse_tool_policy(agent, candidate.provider)
        routed, resolved_model = resolve_model(candidate.model, candidate_env, provider=candidate_provider, weights=weights)
        # The auth cache is keyed on the CONNECTION (base URL, credential), never the model
        # name riding along on the same overlay — two candidates on the same routed endpoint
        # share one auth check regardless of which wire protocol's "bare model name" key
        # (ANTHROPIC_MODEL, OPENAI_MODEL) produced them.
        route_key = json.dumps(
            [str(candidate_pin_id), {k: v for k, v in routed.items() if k not in ("ANTHROPIC_MODEL", "OPENAI_MODEL")}],
            sort_keys=True,
        )
        reason = await _unavailable(
            candidate_provider, policy,
            permission_mode=effective_permission_mode(permission_mode, provider_modes, policy, candidate.provider),
            images=bool(validated_images), allowed_tools=allowed_tools, denied_tools=denied_tools,
            env={**candidate_env, **routed}, auth_cache=auth_cache, route_key=route_key,
            coarse_accepted=candidate_coarse_accepted,
        )
        login = auth_cache.get((candidate_provider.name, route_key), (None, ""))[1]
        # Its login as just checked (`_unavailable`): signed in ends a lost-login pause, signed out pauses its resumed turns.
        # Which ACCOUNT it is signed in as is noted here too: another one than the last launch saw voids what the
        # vendor refused the old one (`quota.note_login` — the walk's own cooled set was read before this loop, so a
        # change noticed here clears from the next candidate on, and wholly for every later launch).
        if reason is None:
            quota.note_login(candidate.provider, login, subscription=candidate_pin_id)
            quota.login_back(candidate.provider, subscription=candidate_pin_id)
        elif reason.code == "unauthenticated":
            quota.pause_login(candidate.provider, "login_lost", subscription=candidate_pin_id, said=reason.message)
        elif reason.code == "auth_check_failed" and asking_again:
            reason = None   # nothing else started and its login reads neither way: the vendor is asked, never « no candidate »
        elif reason.code == "auth_check_failed":
            remembered.append(index)
        if reason is None and not asking_again \
                and (asked_again := quota.unsupported_until(candidate.provider, candidate.model, login=login)):
            remembered.append(index)
            not_served.add(index)
            skipped.append(_skip_record(candidate, _skip("model_capability_unsupported", _unsupported_message(
                candidate, f"remembered; asked again after "
                           f"{datetime.fromtimestamp(asked_again, UTC).isoformat(timespec='seconds')}")), until=asked_again))
            continue
        # A model its login is not served, as its own program lists them (`served_models`): the next row, never a turn the vendor
        # refuses. Asked once when nothing else started (`remembered`): a list read stale vetoes nothing.
        if reason is None and not asking_again and not routed and resolved_model \
                and walk.not_listed(served := candidate_provider.served_models(candidate_env), resolved_model):
            remembered.append(index)
            not_served.add(index)
            skipped.append(_skip_record(candidate, _skip("model_capability_unsupported", _unsupported_message(
                candidate, f"its program lists {', '.join(sorted(served))} for this login"))))
            continue
        if reason is None and validated_images:
            try:
                _require_vlm_model(resolved_model)
            except ModelUnavailable:
                reason = _skip(
                    "model_capability_unsupported",
                    f"model capability intent: {candidate.provider}/{resolved_model} cannot accept "
                    "image input; choose a vision-capable model or remove the images.",
                )
        if reason is not None:
            skipped.append(_skip_record(candidate, reason))
            if reason.code == "unauthenticated" and candidate.provider in walkable:
                leaving = leaving or (candidate.provider, candidate_pin_id) == current
                judge(candidate.provider)
                await read_unless_open(candidate.provider, candidate.model)
                if _next_login_takes(spares, candidate, candidate_pin_id):
                    pending.appendleft(index)  # this login is paused as lost now: the same model on his next one
            continue
        candidate_effort = policy.effort_for(agent, f"{candidate.provider}/{resolved_model}", chosen=reasoning)
        # Preflight cleared what's knowable BEFORE the child starts. Spawn it and give it a
        # short window to refuse for quota/rate-limit — the one failure only the provider itself
        # can report, discovered a moment after start rather than before (#181) — before this
        # run commits to this candidate. A refusal here falls through to the next ranked
        # candidate under the SAME criterion, same as any other skip; anything else the child
        # does past this point is that run's outcome, never replayed on another candidate.
        candidate_permission_mode = effective_permission_mode(permission_mode, provider_modes, policy, candidate_provider.name)
        # A run named after its agent DEFINITION ("visual-critic") self-describes in the panel;
        # falling back to the provider ("claude") says nothing about what it's for.
        label = name or agent or candidate_provider.name
        # The agent's policy is authoritative; caller profiles were rejected above. Its model id
        # can still carry a provider prefix resolved through the operator's allowed routing.
        candidate_routed, candidate_model = resolve_model(candidate.model, candidate_env, provider=candidate_provider, weights=weights)
        env = {**candidate_env, **candidate_routed, **bare_settings(fence)}
        if validated_images:
            _require_vlm_model(candidate_model)
        env.update(candidate_provider.effort_environment(candidate_effort))
        if candidate_provider.runs_definitions and policy.catalog is None:
            definition = candidate_provider.definition_path(agent)
            if definition is None:
                raise RoleAbsent(sentence=f"No installed definition for {agent!r}")
            raw = definition.read_text(encoding="utf-8")
            if not raw.startswith("---\n") or "\n---" not in raw[4:]:
                raise ModelUnavailable(sentence=f"Malformed agent definition for {agent!r}")
            frontmatter = raw[4:].split("\n---", 1)[0]
            pin = re.search(r"^model:\s*([^\n]+)$", frontmatter, re.MULTILINE)
            if pin and pin.group(1).strip().strip("\"'") not in {"inherit", candidate_model}:
                raise ModelUnavailable(
                    sentence=f"Agent definition {agent!r} has a model pin conflicting with its resolved policy; "
                    "remove the source pin and regenerate instead of bypassing the criterion"
                )
        # Said in the brief, never in the role prompt: a line that changes between starts there makes
        # the vendor write the whole system prompt to its cache again.
        stale = (f"Agent catalog: stale (the server did not answer; snapshot fetched {policy.catalog.fetched_at.isoformat(timespec='seconds')}).\n"
                 if policy.catalog is not None and policy.catalog.stale else "")
        brief = (
            f"{LAUNCH_STAMP}{agent}; model={candidate_model}; reasoning={candidate_effort}; criterion={required_model}.\n{stale}"
            f"First progress message: [{'community' if community else agent}] followed by your concrete task; then start immediately.\n"
            "You run headless: ending your turn ends this run, and a background job's completion notice never "
            "reaches it. Run your own job (tests, build, generation) in the foreground; only one outlasting a "
            "10-minute call goes to the background, waited on by one foreground loop per call (at most 10 minutes), "
            "never by repeated short reads of its output. Waiting on another agent (its run, a file it writes): send "
            "your request and end your turn; its reply or final report resumes this run (`handback`), so never poll "
            "another agent's run. End your turn when your own work is finished or handed to an agent.\n\n"
        )

        def brief_as(child_id: str) -> str:
            """The brief run `child_id` starts on: where it stands (`relations.card`) ahead of its task. A child started
            ahead (`warm`) is handed it under its own id."""
            child = reg.AgentRun(run_id=child_id, provider=candidate_provider.name, name=label, agent=agent, task=task,
                                 parent_run_id=parent, asked_by=asked_by, inherited_asks=dict(inherited_asks or {}),
                                 started_at=time.time())
            return f"{brief}{relations.card(child, project_id=project_id)}\n\n{task}"
        # argv built AFTER the model is decided: used to build first with raw text, so a criterion,
        # a `@profile` or a routed `ollama/x` id reached the binary unresolved while the resolved
        # name went only into the env and run record.
        if candidate_provider.session_is_run:
            vendor_session = run_id if vendor_sessions == 0 else str(uuid.uuid4())
            vendor_sessions += 1
        else:
            vendor_session = run_id
        candidate_fence = fence
        reads = candidate_provider.touch_of(candidate_permission_mode) is TouchScope.READ_ONLY
        if candidate_fence is None and community is None and reads:
            # A read-only run reads its folder alone and writes in its scratch alone, the kernel refusing the rest.
            candidate_fence = reading()
        elif candidate_fence is not None and community is None and reads:
            # Its PC's places or project fence at read (`FenceSpec.touched`): the kernel refuses its writes, not its CLI's
            # read-only mode, which leaves it no agent to start and no question to put (Claude's plan, 2026-12-09).
            candidate_fence = candidate_fence.touched(True)
        if candidate_fence is not None:
            # Its fence binds the login this candidate runs on, never another: the pin's whenever it has one, every offered one
            # closed beside this PC's own; the private copies a CLI rewrites follow it (`FenceSpec.rehomed`).
            homes = candidate_pin.homes() if candidate_pin is not None else \
                RunSubscription.closed(name for name in offered if name != candidate.provider or not own_login)
            held_for = candidate_fence if copied is None else candidate_fence.model_copy(update={"homes": copied})   # whose copies its state holds
            candidate_fence = held_for.rehomed(homes)
        command_kwargs: dict[str, object] = dict(
            cwd=cwd, model=candidate_model, agent=agent, permission_mode=candidate_permission_mode,
            fence_decides=fence_decides(candidate_provider, candidate_fence, candidate_permission_mode),
            allowed_tools=listed_tools, reasoning=candidate_effort, coarse_accepted=candidate_coarse_accepted,
        )
        if command_kwargs["fence_decides"] and candidate_provider.touch_of(candidate_permission_mode) is TouchScope.READ_ONLY:
            brief += (f"Read-only run: {cwd} and everything you see are read-only (the system refuses a write); " +
                      (f"write files only in {candidate_fence.scratch}, where your galaius tools save theirs (a relative `path` lands there).\n\n"
                       if candidate_fence.scratch is not None else "write no file.\n\n"))
        elif command_kwargs["fence_decides"]:   # threat review 2026-11-17 F2: a fenced write run is told what it may write
            brief += (f"Fenced run: you write in {cwd} alone (the system refuses a write elsewhere); the git hooks and config "
                      f"already there are read-only.\n\n")
        if candidate_routed.get("OPENAI_BASE_URL"):
            command_kwargs["base_url"] = candidate_routed["OPENAI_BASE_URL"]
        if community is not None:
            command_kwargs["agent_prompt"] = community.prompt(parent_run.agent if parent_run is not None and parent_run.agent else agent, parent or "")
        elif policy.catalog is not None:
            command_kwargs["agent_prompt"] = _role_prompt(policy.catalog, agent, candidate_provider, env)
        if unlisted_tools:
            command_kwargs["denied_tools"] = unlisted_tools
        # A CLI whose stdin message carries images starts reading it (`ahead_command`) and is handed them whole.
        stdin_images = bool(kept) and candidate_provider.stdin_images
        if kept and not stdin_images:
            command_kwargs["image_paths"] = kept
        alone = bool(command_kwargs["fence_decides"]) or community is not None
        handed = mesh_handed(candidate_provider, env, mesh=mesh, alone=alone)
        require_galaius(agent, None if allowed_tools is None else [tool for tool in allowed_tools if tool not in denied_tools],
                        candidate_provider, env, handed=handed, alone=alone)
        launch = ChildLaunch(
            provider=candidate_provider, cwd=cwd, environment=env, arguments=command_kwargs, meshed=handed, fence=candidate_fence,
            role=None if community else agent,
            given=not community and agent in policy.gateway.given_roles,
            isolated=community is not None, coordinator=parent is None,
            unloaded=_unloaded_rules(policy.catalog, None if community else agent, candidate_provider, env),
            sender=reg.AgentRun(run_id="", provider=candidate_provider.name, name=label, cwd=cwd, parent_run_id=parent, community=community, origin=origin,
                                session_id=reg.resolve_session_id(parent_run_id=parent)).sender,
        )
        # A child started ahead for this very launch skips its CLI's own startup. Its run id is the
        # vendor session id, so it serves only the first child handed to that vendor.
        ahead = (warm is not None and candidate_provider.starts_ahead and not validated_images
                 and candidate_fence is None and vendor_session == run_id and not named
                 and not launch.given)   # what it was given is read of a run at work alone (`ToolGateway.tell`)
        held = warm.claim(launch.slot(), launch.key()) if warm is not None and ahead else None
        candidate_process = None
        if held is not None:
            try:
                await launch.hand(held.process, brief_as(held.run_id))
            except (BrokenPipeError, ConnectionResetError):
                held.end()
            else:
                run_id = vendor_session = held.run_id
                candidate_process = held.process
        if candidate_process is None and stdin_images:
            candidate_process = await launch.start_ahead(run_id, vendor_session)
            await launch.hand_or_end(candidate_process, brief_as(run_id), kept)
        if candidate_process is None:
            candidate_process = await launch.launch(run_id, vendor_session, brief_as(run_id))
        # The child resolves its owning conversation from this run's record, so the record must
        # exist before it can ask — the probe otherwise sits between spawn and register and the
        # child reads a stale owner. Registering here also means a candidate skipped for quota
        # leaves a record saying so, instead of vanishing.
        reg.register(
            run_id=run_id, pid=candidate_process.pid, provider=candidate_provider.name, name=label,
            task=task, cwd=cwd, model=candidate_model, parent_run_id=parent, agent=agent,
            permission_mode=candidate_permission_mode, requested_criterion=required_model,
            requested_model=asked_model, mesh_enabled=mesh, reasoning=candidate_effort, reasoning_set=reasoning,
            candidates=candidates, skipped=tuple(skipped), denied_tools=denied_tools,
            served_tools=served_tools(candidate_provider, allowed_tools),
            provider_session_id=vendor_session if candidate_provider.session_is_run else None,
            agent_ref=selected_ref, revision_chosen=revision_chosen, definition_path=definition_path, fence=candidate_fence, subscription=candidate_pin,
            lends=pinned if candidate.provider in keys else None, media=shown,
            login=login, asked_by=asked_by, inherited_asks=inherited_asks, community=community, origin=origin, own_task=own_task, beside=beside, title=title, first_word=True,
        )
        ToolGateway.ahead(run_id)   # its pass, and what its person gave its agent
        if registered is not None and named:
            registered(run_id)
        # A model coming off a block is the re-check: it gets long enough to say "still refused"
        # that the answer falls through to the next candidate instead of killing this run.
        probe_window = max(quota_window or 0.0, quota.PROBATION_WINDOW) \
            if index in noted or quota.on_probation(candidate.provider, candidate.model, subscription=candidate_pin_id) else quota_window
        copied = None if candidate_fence is None else candidate_fence.homes
        quota_reason = await _quota_probe(
            run_id, candidate_process,
            **({} if probe_window is None else {"window": probe_window}),
        )
        if quota_reason is not None:
            if candidate_process.returncode is None:
                with suppress(ProcessLookupError):
                    candidate_process.kill()
            with suppress(Exception):
                await candidate_process.wait()
            # The child's own stream, not just the fact that it refused: it carries the
            # window the vendor named and the instant that window reopens, which is what decides
            # how long this candidate is passed over. A model the vendor refuses for this login is
            # remembered against that login: nothing about it clears in minutes.
            said = _child_output(run_id)
            until = quota.remember(quota_reason, candidate.provider, candidate.model, said=said,
                                   subscription=candidate_pin_id, login=login)
            message = _quota_message(candidate.provider, candidate.model, said, until) if quota_reason == "quota_exceeded" \
                else f"overload intent: {candidate.provider}/{candidate.model} is overloaded at its vendor; passed over until {datetime.fromtimestamp(until, UTC).isoformat(timespec='seconds')}." if quota_reason == "overloaded" \
                else _unsupported_message(candidate, f"{_vendor_words(said)}; passed over for the next ranked model")
            skipped.append(_skip_record(candidate, _skip(quota_reason, message), until=until))
            if candidate.provider in offered and admission.Hold.usage(candidate.provider, candidate_pin_id) is not None \
                    and any(admission.Hold.usage(candidate.provider, login) is None for login in logins[candidate.provider]):
                pending.appendleft(index)  # its login just reached its limit: the same model on his next one, before any lower one
            else:
                await read_unless_open(candidate.provider, candidate.model)
                if _next_login_takes(spares, candidate, candidate_pin_id):
                    pending.appendleft(index)  # its login just shut this model: the same model on his next one, before any lower one
            continue
        chosen = candidate
        chosen_index = index
        chosen_provider = candidate_provider
        chosen_login = login
        if candidate.provider in keys:  # logged per call: which of his keys a run pinned to another login took
            log.info("run %s (%s) runs %s/%s on his held key %s beside its pinned login %s", run_id, agent, candidate.provider, candidate.model,
                     candidate_pin_id, pinned_id)
        if candidate.provider in keys:
            lends = pinned  # its children run on the login it was pinned to, never on this key
        pinned, fence = candidate_pin, candidate_fence
        chosen_ahead = launch if ahead else None
        process = candidate_process
        permission_mode = candidate_permission_mode
        model = candidate_model
        effort = candidate_effort
        break
    # A noted model ranked above the one that runs was passed over for its note alone; one ranked below,
    # or one whose turn came, was not (its own attempt is on record).
    skipped = [_skip_record(candidates[index], _skip(
        "quota_exceeded",
        f"quota intent: {candidates[index].provider}/{candidates[index].model} is still exhausted; the recorded "
        f"window clears after {datetime.fromtimestamp(until, UTC).isoformat(timespec='seconds')}. "
        "Retry then or choose another provider/model.",
    ), until=until) for index, until in noted.items()
        if index < chosen_index and chosen_index not in noted and not asking_again] + skipped
    if chosen is None or process is None or chosen_provider is None or model is None:
        # Nothing else could start: it starts once a held login reopens, never refused for it — one whose launch was just
        # refused naming its reopening included (`quota.record_refusal` paused it).
        # A login of his refused it (signed out, its limit) while another is only left out by his rule: waited on, never refused.
        refused_login = {entry.candidate.provider for entry in skipped if entry.reason in ("unauthenticated", "quota_exceeded")}
        waits = waits or {index: holds for index, candidate in enumerate(candidates)
                          if (held := _held(candidate.provider, logins.get(candidate.provider, [pinned_id]))) or candidate.provider in refused_login
                          if (holds := (*held, *at_share.get(candidate.provider, ())))}
        if waits:
            raise admission.Paused(tuple(dict.fromkeys(hold for holds in waits.values() for hold in holds)))
        if caps:
            # A cap is what stood in the way: said as such, the window reopening first (an allowance or a wait opens it).
            raise SubscriptionCapped(min(caps, key=lambda cap: cap.resets_at or datetime.max.replace(tzinfo=UTC)))
        if skipped and all(entry.reason == "subscription_missing" for entry in skipped):
            raise SubscriptionRefused("not_signed_in", skipped[0].message or "its subscription is not signed in on this PC")
        raise _no_candidate(agent, skipped)
    provider = chosen_provider
    registered = reg.register(
        run_id=run_id, pid=process.pid, provider=provider.name, name=label,
        task=task, cwd=cwd, model=model, parent_run_id=parent, agent=agent,
        permission_mode=permission_mode, requested_criterion=required_model,
        requested_model=asked_model, mesh_enabled=mesh,
        reasoning=effort, reasoning_set=reasoning,
        candidates=candidates, skipped=tuple(skipped), denied_tools=denied_tools, served_tools=served_tools(provider, allowed_tools),
        provider_session_id=provider.session_named(run_id),
        agent_ref=selected_ref, revision_chosen=revision_chosen, definition_path=definition_path, fence=fence, subscription=pinned, lends=lends, media=shown,
        login=chosen_login, asked_by=asked_by, inherited_asks=inherited_asks, community=community, origin=origin, own_task=own_task, beside=beside, title=title, first_word=True,
    )
    if (passed := _passed_for_a_limit(candidates, skipped, chosen_index)) is not None:
        with reg.record_lock(run_id):
            reg.note_fell_back_locked(run_id, passed)
    # This launch takes over its role's earlier ones under the same launcher that its vendor refused before a turn.
    reg.take_over_refused(registered)
    pump = asyncio.create_task(_reap(run_id, process, registered.lifecycle_token))
    # Keep the panel's copy of the stream current WHILE it works: a running agent can be watched,
    # not only read afterwards.
    asyncio.create_task(
        mirror_while_alive(run_id, lambda: process.returncode is None)
    )
    if warm is not None and chosen_ahead is not None:
        # The next start of this same launch finds its child already started.
        warm.prepare(chosen_ahead.slot(), chosen_ahead.key, chosen_ahead.start_ahead)
    return RunHandle(run_id=run_id, process=process, pump=pump,
                     model=model, criterion=required_model, reasoning=effort)
