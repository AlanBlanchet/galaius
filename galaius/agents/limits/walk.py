"""The model walk: the ONE place that says which (model, login) a conversation's next turn runs on (owner 2026-11-25 « every agent
should have a dynamic table to refer to as to what model should be used, and if top models aren't available, we select the ones
under it until we find one »; 2026-11-20 « The harness should never dissalow if i have any form of usage »).

The table is the role's ranked list (`run.rank_candidates`), top row first; a unit is one row on one login. The walk takes the first
unit nothing shuts (`quota.shut`: a lost sign-in, a usage window, a pool, an overloaded API, whatever a refusal remembered), and
nothing waits while one can run. Start, resume, a refusal in the middle of work, an overload and a lost login all end here; a
step never goes by a second order. Nothing open: the unit that reopens first is returned as asking, and the vendor decides: a
request is never refused for what this PC remembers. A conversation stays on its own program while any login of his runs any row
of it there (`of_run`); the step to another provider is a successor carrying it on (`fallback.hand_on`), to another login the session carried (`registry.carry`), to another model a new turn on the same session.
"""

from __future__ import annotations

import functools
import logging
import math
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from contextlib import suppress
from itertools import groupby
from typing import TYPE_CHECKING, Literal, NamedTuple
from uuid import UUID

from galaius_core import ShutEntry, SubscriptionLimits

from galaius.account.caller import Caller
from galaius.agents.limits import login_names, quota
from galaius.agents.limits.subscriptions import RunSubscription, Subscription, SubscriptionRefused
from galaius.agents.limits.switch_policy import SwitchPolicy
from galaius.agents.providers import PROVIDERS

if TYPE_CHECKING:
    from galaius.agents import registry as reg
    from galaius.agents.policy import Policy
    from galaius.agents.providers import AgentProvider

log = logging.getLogger(__name__)

#: What a step is for the conversation: the same unit it was on, another model of its login's program, another login of it (the
#: session carried), another program (a successor).
How = Literal["same", "model", "login", "successor"]


class Unit(NamedTuple):
    provider: str
    model: str
    login: UUID | None


class Passed(NamedTuple):
    """A unit above the one taken, and what shut it."""

    unit: Unit
    shut: ShutEntry


class Step(NamedTuple):
    """Where the next turn goes. `shut` None: `unit` can run. Else nothing can: `unit` reopens first and is asked all the same.
    `off`: the run's own program is switched off (`Policy.provider_active`), so none of its units was walked."""

    unit: Unit
    shut: ShutEntry | None
    passed: tuple[Passed, ...]
    off: bool = False

    @property
    def open(self) -> bool:
        return self.shut is None

    def how(self, run: "reg.AgentRun") -> How:
        if self.unit.provider != run.provider:
            return "successor"
        if self.unit.login != run.subscription_id:
            return "login"
        return "model" if self.unit.model != (run.model or "") else "same"


def _reopens(entry: ShutEntry) -> float:
    return math.inf if entry.until is None else entry.until


def walk(units: Iterable[Unit], *, now: float | None = None, gate: Callable[[Unit], ShutEntry | None] | None = None) -> Step | None:
    """The first of `units` (the table's order, each row's logins in order) nothing shuts, neither what this PC remembers of its
    vendor (`quota.shut`) nor `gate` (his switch rule, `switch_shut`); none open: the one reopening first (the table's order
    breaks a tie; a lost login and a login never read reopen last). None when there is no unit at all."""
    passed: list[Passed] = []
    for unit in units:
        entry = quota.shut(unit.provider, unit.model, subscription=unit.login, now=now)
        if entry is None and gate is not None:
            entry = gate(unit)
        if entry is None:
            return Step(unit, None, tuple(passed))
        passed.append(Passed(unit, entry))
    if not passed:
        return None
    first = min(passed, key=lambda one: _reopens(one.shut))
    return Step(first.unit, first.shut, tuple(passed))


def not_listed(served: Collection[str] | None, model: str | None) -> bool:
    """Whether a program's own list for a login (`AgentProvider.served_models`; None: it keeps none) leaves `model` out."""
    return served is not None and bool(model) and model.rsplit("/", 1)[-1] not in served


def unlisted(provider: str, model: str, served: Collection[str] | None, environment: Mapping[str, str], weights: str = "") -> bool:
    """Whether the program's own list for a login (`served_by`; None: it keeps none) leaves out the model a turn on `provider` would ask
    for. A model routed to another endpoint is none that list speaks of."""
    if served is None:
        return False
    from galaius.agents import run as run_module   # noqa: PLC0415 — circular: run imports this module
    routed, asked = run_module.resolve_model(model, dict(environment), provider=PROVIDERS[provider], weights=weights)
    return not routed and not_listed(served, asked)


def served_by(provider: str, login: UUID | None, environment: Mapping[str, str]) -> Collection[str] | None:
    """What `provider`'s program lists for `login` (None: this PC's own), read as a turn on it would read it; None when it lists nothing."""
    if (program := PROVIDERS.get(provider)) is None:
        return None
    own = Subscription.unpinned(environment)
    try:
        return program.served_models(own if login is None else {**own, **Subscription.of(login).overlay()})
    except SubscriptionRefused:   # a login signed in nowhere here: the walk's own reading of it says so, not this list
        return None


def login_lost(provider: str, login: UUID | None) -> bool:
    """Whether this login is paused as signed out: with his switch off, the one case a run still leaves its own."""
    pause = quota.login_pause(provider, subscription=login)
    return pause is not None and pause.reason == "login_lost"


def switch_shut(provider: str, login: UUID | None, rule: SwitchPolicy, *, current: bool, kept: bool = False, leaving: bool = False) -> ShutEntry | None:
    """What his switch rule says of a turn on `login`, or None when it may take it. A login walked to (`current` False) is
    spent only while his switch is on (or the run's own is signed out, `leaving`), its usage has been read, and it reads under
    every share of his: never one this PC cannot tell the usage of. The run's own is left at a share too, unless `kept` (it
    still answers and nothing else may take the turn) or his switch is off."""
    if (current and (kept or not rule.auto)) or (program := PROVIDERS.get(provider)) is None or not program.auth_home_env:
        return None   # its own login left to it, or a program no login runs: there is no login's usage to judge
    usage = Subscription.readings(provider, login)
    until: float | None = None   # a login never to be walked to now: no instant opens it
    if current or ((rule.auto or leaving) and rule.read(usage)):
        if (reached := rule.reached(usage)) is None:
            return None
        until = None if reached.resets_at is None else reached.resets_at.timestamp() + quota.RESET_SLACK
    return ShutEntry(provider=provider, login="" if login is None else str(login), reason="limit", until=until)


def _subscriptions(provider: str, *, besides: UUID | None) -> list[UUID]:
    """His subscription logins of `provider` signed in here, in his order, but `besides` and one at a cap he set."""
    found: list[UUID] = []
    for subscription in Subscription.all():
        if subscription.provider != provider or subscription.id == besides:
            continue
        try:
            RunSubscription(subscription_id=subscription.id, limits=subscription.limits() or SubscriptionLimits()).check()
        except SubscriptionRefused:
            continue
        found.append(subscription.id)
    return found


def start_order(candidates: Sequence["reg.LaunchCandidate"], offered: Mapping[str, Sequence[RunSubscription]],
                picked: UUID | None = None) -> tuple[tuple["reg.LaunchCandidate", ...], dict[str, list[RunSubscription]]]:
    """The order a start walks: `candidates` (the role's table) and each program's `offered` logins (his order). `picked`, a login he
    chose for this start: its program's rows first and it first among its program's logins, then his others of that program, then this
    PC's own login of it (`run._own_login_takes`), only then another program (owner 2026-12-09: same program first). None: as given."""
    logins = {provider: list(options) for provider, options in offered.items()}
    program = next((provider for provider, options in logins.items() if any(option.subscription_id == picked for option in options)), None) if picked else None
    if program is None:
        return tuple(candidates), logins
    logins[program].sort(key=lambda option: option.subscription_id != picked)
    return tuple(sorted(candidates, key=lambda row: row.provider != program)), logins


def logins_from(provider: str, first: UUID | None) -> list[UUID | None]:
    """Every login of this PC a turn of `provider`'s CLI may run on, `first` (None: this PC's own) ahead: then his other
    subscription logins, then this PC's own."""
    others = _subscriptions(provider, besides=first)
    return [first, *others] if first is None else [first, *others, None]


def logins_of(run: "reg.AgentRun", provider: str) -> list[UUID | None]:
    """The logins of this PC `provider`'s next turn of `run` may run on: on the run's own program the one it is pinned to first
    (None: this PC's own login), then his other subscription logins in his order, then this PC's own (a run pinned to a lost
    subscription never waits while the own login has usage); on another program his subscription logins, then this PC's own. A
    member's lent run runs on its one; a CLI no login runs (a key program, one with no login folder) has this PC's own; a
    subscription at one of his caps is no login to walk."""
    pinned = run.subscription_id if provider == run.provider else None
    if run.pending_move is not None or run.kind != "process" or run.foreign or run.origin == "workflow" \
            or (run.subscription is not None and run.subscription.lent):
        return [pinned]
    program = PROVIDERS.get(provider)
    if program is None or not program.auth_home_env:
        return [pinned]
    return logins_from(provider, pinned) if provider == run.provider else [*_subscriptions(provider, besides=None), None]


def units_of(table: Sequence["reg.LaunchCandidate"], logins: Mapping[str, Sequence[UUID | None]]) -> list[Unit]:
    """The table's rows, each on every login its program may run on, in the table's order."""
    return [Unit(row.provider, row.model, login) for row in table for login in logins.get(row.provider, ())]


def keyed(program: "AgentProvider") -> bool:
    """Whether `program` runs on a key rather than a login of his: it spends cash, and no walk moves a conversation to it."""
    return getattr(program, "program", None) is not None and program.program.keyed


def _programs(run: "reg.AgentRun", policy: "Policy", *, across: bool) -> list[str]:
    """The programs the run's table may name: its own, then (`across`) every other one a conversation can move to: installed, able
    to resume, switched on in his policy, taking no key (a key spends cash: it is drawn off until he says), none for a member's
    lent run, a run of no process, one the owner holds a move for."""
    names = [run.provider]
    if not across or run.pending_move is not None or run.kind != "process" or run.foreign or not run.agent or run.origin == "workflow":
        return names
    if run.subscription is not None and run.subscription.lent:
        return names
    for name, program in PROVIDERS.items():
        if name != run.provider and program.can_resume and program.available() and policy.provider_active(name) and not keyed(program):
            names.append(name)
    # Its own program switched off (owner 2026-12-09 « there must be no ways to not be able to use the subscriptions »): the
    # conversation goes on in another program, never refused; with none other, its own is asked all the same.
    return names[1:] if len(names) > 1 and not policy.provider_active(run.provider) else names


def of_run(run: "reg.AgentRun", policy: "Policy | None", environment: Mapping[str, str], *, across: bool = True,
           context_tokens: int | None = None, now: float | None = None, own: "AgentProvider | None" = None) -> Step | None:
    """Where the next turn of stopped `run` goes: the walk over its role's table (`policy`'s rule for it). `across` False: its
    own program and the login it is pinned to alone, the model that turn is asked for (the move to another login or program is
    already made, `agent_queue.dispatch`). `own`: the program object `run` is on, when the caller holds it (a test double or a CLI not in the
    registry); else the registry's. A conversation of no role (his own, begun in an editor) has the table of its one model: only
    its logins are walked. A rule that cannot be read raises, as `rank` does."""
    from galaius.agents import run as run_module   # noqa: PLC0415 — circular: run imports the registry

    criterion = policy.criterion_for(run.agent) if policy is not None and run.agent else None
    rule = policy.switch if policy is not None else SwitchPolicy.current(online=False)
    lost = login_lost(run.provider, run.subscription_id)

    served = functools.cache(lambda provider, login: served_by(provider, login, environment))

    def gate(unit: Unit, *, kept: bool = run.origin != "pc") -> ShutEntry | None:
        current = (unit.provider, unit.login) == (run.provider, run.subscription_id)
        weights = policy.weights_for(run.agent) if policy is not None and run.agent else ""
        if unlisted(unit.provider, unit.model, served(unit.provider, unit.login), environment, weights):   # a start passes it over (`run_agent`), so no turn moves to it
            return ShutEntry(provider=unit.provider, login="" if unit.login is None else str(unit.login), reason="limit", model=unit.model)
        return switch_shut(unit.provider, unit.login, rule, current=current, kept=kept, leaving=lost)

    def taken(units: Sequence[Unit]) -> Step | None:
        """The walk of `units`. A conversation of his (whoever opened this turn: him, a report, another agent) stays on its login where
        nothing else may take it, a share of his being no refusal, but leaves it there for the same model on another login of his
        under his shares (owner 2026-12-31 « We are at 97% usage. Why isn't it switching on the other account ? »). One his editor
        holds the session of stays on that editor's login."""
        step = walk(units, now=now, gate=gate)
        if run.origin == "pc" or run.in_place or step is None or (step.unit.provider, step.unit.login) != (run.provider, run.subscription_id):
            return step
        # Only to a login his server knows as his on this PC: a folder it does not list (removed there, another account's) would be
        # pinned on a subscription that server refuses every later message for (2027-01-01: conversations dead at their second
        # resume). A server that never said which are his (`his` None) restricts nothing.
        his = login_names.AccountNames.his()
        left = walk([unit for unit in units if unit[:2] == step.unit[:2] and (unit.login in (None, run.subscription_id) or his is None or unit.login in his)],
                    now=now, gate=functools.partial(gate, kept=False))
        return left if left is not None and left.open else step

    if not criterion or policy is None:
        return taken([Unit(run.provider, run.model or "", login) for login in (logins_of(run, run.provider) if across else [run.subscription_id])])
    names = _programs(run, policy, across=across)
    off = run.provider not in names
    providers = [own if name == run.provider and own is not None else PROVIDERS[name] for name in names]
    # The effort its turns think at (the one he set on the conversation, else its role's): what each row's score is read at.
    effort = policy.effort_for(run.agent, chosen=run.reasoning_set)

    def ranked(rule: str) -> tuple["reg.LaunchCandidate", ...]:
        table = run_module.rank_candidates(rule, dict(environment), providers=providers, weights=policy.weights_for(run.agent), role=run.agent, effort=effort)
        return joined(table)

    def joined(table: tuple["reg.LaunchCandidate", ...]) -> tuple["reg.LaunchCandidate", ...]:
        # A row two programs can run shares one rank (`run.rank`), side by side: the conversation's own program takes it, its session
        # stays where it is. Only inside such a tie: the table's order (a preferred program's rows first, `_apply_provider_constraint`) stands.
        return tuple(row for _, tied in groupby(table, key=lambda row: row.rank) for row in sorted(tied, key=lambda row: row.provider != run.provider))

    # Its rule's threshold is its first choice, never a wall: the rows under it stand behind (`run.rank_below`).
    unmet: run_module.ModelUnavailable | None = None
    try:
        table = ranked(criterion)
    except run_module.ModelUnavailable as error:
        table, unmet = (), error
    under = joined(run_module.rank_below(criterion, dict(environment), providers=providers, weights=policy.weights_for(run.agent), above=table, effort=effort))
    if unmet is not None and not under:
        raise unmet
    if (asked := run.requested_model) and asked != criterion:
        # What its start asked by name goes first, its role's rule behind it, as `run_agent` walked it: a later turn never falls to the
        # role's rule alone (2026-11-29: runs spawned --model claude-opus-5-5 took every later turn on Sonnet, the rule's first row).
        # A name no program of this turn runs (asked of another program than the one its turn is on): the rule alone, never a resume
        # refused for good (`agent_queue._permanent`).
        with suppress(run_module.ModelUnavailable):
            first = ranked(asked)
            if run.parent_run_id is not None:   # an agent's choice narrows its role's list (`_clearing`); one it no longer ranks: the rule alone
                reach = run_module.rule_reach(table, under, opens=functools.partial(run_module._row_open, environment=environment,
                                                                                    weights=policy.weights_for(run.agent)))
                first = run_module._clearing(first, reach, agent=run.agent, asked=asked)
            table = tuple({(row.provider, row.model): row for row in (*first, *table)}.values())
    table = (*table, *(row for row in under if (row.provider, row.model) not in {(one.provider, one.model) for one in table}))
    if context_tokens:
        window = lambda row: run_module._context_of(row.model, table)   # noqa: E731
        fits = [row for row in table if (size := window(row)) is None or size >= context_tokens]
        # A model whose window is below the conversation's size goes behind every model that fits (2026-10-23: a 1M-token conversation
        # put on a 200k model that could not compact it); when none fits the largest window is asked, and it compacts.
        table = (*fits, *sorted((row for row in table if row not in fits), key=lambda row: -(window(row) or 0)))
    # Its own program's rows first, each on every login of his: leaving it is a new run that has to be told what this one knows, and
    # that says again what he already read (2026-12-21: a coordinator replaced at each report, four times in an hour, for a row of
    # another program ranked above the model it ran on).
    table = tuple(sorted(table, key=lambda row: row.provider != run.provider))
    logins = {name: logins_of(run, name) if across else [run.subscription_id] for name in names}
    step = taken(units_of(table, logins))
    return step._replace(off=True) if step is not None and off else step


def step_of(run: "reg.AgentRun", *, now: float | None = None) -> Step | None:
    """The step of `run` (`of_run` over the policy as it reads now): open, or asking when nothing is. None when its rule cannot be read
    now: nothing is claimed open, the turn is asked as before."""
    from galaius.agents import run as run_module   # noqa: PLC0415

    try:
        policy = run_module.load_policy().for_launch(run.agent, reference=run.agent_ref)[0] if run.agent else None
        return of_run(run, policy, dict(Caller.environ()), context_tokens=run.context_tokens or None, now=now)
    except Exception as error:   # noqa: BLE001 — a rule that cannot be read is no reason to move a conversation
        log.info("run %s: its model table could not be read for a step: %s", run.run_id[:8], error)
        return None


def open_for(run: "reg.AgentRun", *, now: float | None = None) -> Step | None:
    """`step_of(run)` when a unit can take its next turn, None when nothing can or its table cannot be read."""
    step = step_of(run, now=now)
    return step if step is not None and step.open else None


def cannot_step(run: "reg.AgentRun") -> bool:
    """Whether `run`'s turn, just refused, has nowhere else to go: every unit of its table shut, or the first open one the very unit that
    refused it (a refusal nothing recorded: asking it again at once would loop). A table that cannot be read is no proof: False."""
    step = step_of(run)
    return step is not None and (not step.open or step.how(run) == "same")


def elsewhere(run: "reg.AgentRun") -> Step | None:
    """A unit other than the one `run` is on that can take its next turn at once (another model, login or program), else None. The one it
    is on, open again, is no step: a refusal that shut nothing leaves it open, and an at-once resume into it would repeat for ever."""
    step = open_for(run)
    return step if step is not None and step.how(run) != "same" else None


#: Why a turn left the login it was on for another of his (`left_why`), the way its conversation's line says it.
LeftWhy = Literal["login_lost", "limit", "share", "overloaded", "program_off", "not_served"]
#: Each reason as the conversation's line words it (French, as `run_folder.FolderRestored`: the reader's language).
LEFT_WORDS: dict[str, str] = {"login_lost": "connexion expirée", "limit": "limite d’usage atteinte", "overloaded": "service surchargé",
                              "program_off": "programme désactivé", "not_served": "modèle non proposé à ce compte"}
#: How that line opens and joins its two sides; the page reads it whole (`HANDOVER_SENDER`).
HANDOVER_SHAPE = "{source} refusé : {why} — suite sur {target}"
#: The same line for a login that still answers, left at a share of his (`SwitchPolicy`), and each window as it says it.
SHARE_SHAPE = "{source} à {used:.0f}\u00a0% {window}, votre seuil est de {share}\u00a0% — suite sur {target}"
SHARE_WINDOWS: dict[str, str] = {"five_hour": "des 5\u00a0heures", "weekly": "de la semaine", "monthly": "du mois"}


def left_why(run: "reg.AgentRun", step: Step) -> LeftWhy | None:
    """Why `step` takes `run`'s next turn to another login or program than the one it is on: that login shut (signed out, a usage
    window or pool, its API overloaded), at a share of his while it still answers (`share`), or its program switched off. None when it
    stays on its login, or moves for no refusal of it."""
    if step.how(run) not in ("login", "successor"):
        return None
    if step.off:
        return "program_off"
    passed = next((one for one in step.passed if (one.unit.provider, one.unit.login) == (run.provider, run.subscription_id)), None)
    if passed is None:
        return None
    own = passed.shut
    if own.reason == "limit" and own.model is None and quota.shut(run.provider, passed.unit.model, subscription=run.subscription_id) is None:
        return "share"   # nothing its vendor said holds it: his switch rule does (`switch_shut`)
    if own.model is not None and quota.shut(run.provider, own.model, subscription=run.subscription_id, usage_only=True) is None:
        return "not_served"   # no usage holds it: the vendor refused it to this account, or its program does not list it
    return {"login_lost": "login_lost", "overload": "overloaded"}.get(own.reason, "limit")


def fell_from(run: "reg.AgentRun", step: Step) -> "reg.FellBack | None":
    """The model `step` passed over for a limit of it when it takes `run`'s next turn on another model of its login: what the run
    says it fell back from. None when the model stays, or nothing of a limit moved it."""
    from galaius.agents import registry as reg   # noqa: PLC0415 — circular: the registry imports this package

    if step.how(run) != "model":
        return None
    first = next((one for one in step.passed if one.shut is not None and one.shut.reason != "login_lost" and one.unit.model != step.unit.model
                  and quota.shut(one.unit.provider, one.unit.model, subscription=one.unit.login, usage_only=True) is not None), None)
    return None if first is None else reg.FellBack(model=first.unit.model, pool=first.shut.family or None, resets_at=first.shut.until)


def login_label(provider: str, login: UUID | None, *, named: bool = True) -> str:
    """« Claude (alan@example.org) »: the program as every screen names it, and the account its login is (`login_names.account`:
    as his Accounts page names it). One nothing names: « ce PC » for this PC's own login (so is one with `named` False), « un autre
    abonnement » for a subscription; never an id."""
    program = getattr(PROVIDERS.get(provider), "program", None)
    name = program.short if program is not None else provider.capitalize()
    account = login_names.account(provider, login) if named else ""
    return f"{name} ({account or ('ce PC' if login is None else 'un autre abonnement')})"


def _sides(run: "reg.AgentRun", provider: str, login: UUID | None) -> tuple[str, str]:
    """The login `run` leaves and the one it goes on on, as its line names them. One account in this PC's own login and in a
    subscription's folder reads the same on both sides: the own login is then said as this PC's."""
    there, to = (run.provider, run.subscription_id), (provider, login)
    source, target = login_label(*there), login_label(*to)
    return (login_label(*there, named=there[1] is not None), login_label(*to, named=to[1] is not None)) if source == target else (source, target)


def handover_line(run: "reg.AgentRun", why: LeftWhy, provider: str, login: UUID | None) -> str:
    """The one line its conversation shows when its turn goes on elsewhere: « Claude (a@x) refusé : connexion expirée — suite sur
    Claude (b@x) », or, at a share of his, « Claude (a@x) à 96 % de la semaine, votre seuil est de 95 % — suite sur Claude (b@x) »."""
    source, target = _sides(run, provider, login)
    if why == "share":
        rule = SwitchPolicy.current(online=False)
        if (reached := rule.reached(Subscription.readings(run.provider, run.subscription_id))) is not None:
            return SHARE_SHAPE.format(source=source, used=reached.used_percent, window=SHARE_WINDOWS[reached.window], share=rule.share(reached.window), target=target)
        why = "limit"   # read again since, under his share now
    return HANDOVER_SHAPE.format(source=source, why=LEFT_WORDS[why], target=target)
