"""What an agent held to one folder may learn from the other agents of this computer: nothing they read elsewhere.

The server refuses the calls (`call_asks`); a text another agent already read stands in that agent's conversation, on this computer. So a run
held to a folder (`limits_now`: its role, or the role of whoever it was started for, has an entry in the server's list where its
conversation is) reaches its own chain alone: itself, and the runs under it held to that folder from their first word, to which nobody outside the chain
wrote. Asking another agent opens a conversation of its own for it (`route`), and comes back to that one. Those it works for it still
writes to. Nobody held: nothing here applies, and nothing is read but the list.

Not a boundary against a run with a shell: it reads this computer's files (the fence is that boundary, `ConversationScope`)."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from galaius.agents import registry as reg
from galaius.agents.gateway.tool_gateway import AgentLimit, ToolGateway

if TYPE_CHECKING:
    from galaius.agents.providers import AgentProvider

logger = logging.getLogger(__name__)
#: What a conversation started again opens on, in place of what was said before (`at_turn`).
STARTED_AGAIN = ("[Galaius: what you may open was limited since your last turn, so this conversation starts again: what was said and read in it before is not "
                 "here any more. Go by the message that follows, with what you may open now. If it needs something from before, say so in your answer "
                 "to the person; never look for it elsewhere.]")
ELSEWHERE = "you are held to one folder, so you read only your own conversation and those of the agents you started for this work"


class CannotStartAgain(RuntimeError):
    """A run limited since its last turn whose CLI cannot leave what it read before."""


def _listed(*, online: bool = False) -> Mapping[str, tuple[AgentLimit, ...]]:
    """By role, whom the person holds: the list kept on this computer, `online` read again first (a turn, a start). A message waits on no server."""
    return ToolGateway.told(online=online).limited or {}


def _own(run: reg.AgentRun, listed: Mapping[str, tuple[AgentLimit, ...]]) -> frozenset[str]:
    """The folders its role is held to where its conversation is."""
    if not (entries := listed.get(run.agent or "")):
        return frozenset()
    top = (reg.get_run(reg.conversation_of(run.parent_run_id)) if run.parent_run_id else None) or run   # a run starting has no record yet
    return frozenset(f"{entry.connector} {entry.folder}" for entry in entries if entry.holds(top.run_id, top.cwd, top.agent))


def _launched_under(run: reg.AgentRun, listed: Mapping[str, tuple[AgentLimit, ...]]) -> frozenset[str]:
    """The folders it is held to for as long as it lives: its own, and those of whoever it was started for."""
    found, seen, waiting = frozenset(), set[str](), [run]
    while waiting:
        each = waiting.pop()
        if each.run_id in seen:
            continue
        seen.add(each.run_id)
        found |= _own(each, listed)
        waiting += [above for by in (each.parent_run_id, *each.launched_for) if by and (above := reg.get_run(by)) is not None]
    return found


def limits_now(run_id: str | None) -> frozenset[str]:
    """The folders run `run_id` is held to, its own and those of whoever it was started for; empty: none. One that a held run writes to
    is not held by that: a held run writes to its own chain, or to one it works for, who stays free to use the rest of its team."""
    if run_id is None or not (listed := _listed()) or (run := reg.get_run(run_id)) is None:
        return frozenset()
    return _launched_under(run, listed)


def _under(run: reg.AgentRun, limits: frozenset[str]) -> bool:
    """Its session was made held to every one of `limits`."""
    return run.held_to is not None and limits <= set(run.held_to.limits)


def carries_nothing(run: reg.AgentRun) -> bool:
    """What `run` said last was said before it was held as it is now: a run taking its place is not handed it."""
    if not (listed := _listed()) or not (limits := _launched_under(run, listed)):
        return False
    since = run.went_on_in   # it left that session, and may have said nothing in the one it went on in
    return not _under(run, limits) or since is not None and not any(event.kind == "text" for event in reg.events_from(run.run_id, since.line))


def held_at_launch(run: reg.AgentRun) -> reg.HeldTo | None:
    """What a run about to start is held to, kept on its record: its session is made under it from its first word."""
    listed = _listed(online=True)
    limits = _launched_under(run, listed) if listed else frozenset()
    return reg.HeldTo(limits=tuple(sorted(limits)), whole=True) if limits else None


def _others_wrote(run_id: str, chain: Iterable[str]) -> bool:
    """Somebody outside `chain` wrote to it, whatever they asked: the person, or an agent not of it. A press that makes it go on says nothing."""
    from galaius.agents.gateway.call_asks import _read   # circular, as in `may_reach`

    inside = {*chain, *reg.SYSTEM_SENDERS}
    return any(event.from_run not in inside and event.by != "program" and event.text.strip() not in reg.SYSTEM_BRIEFS for event in _read(run_id).messages.values())


def chain(run_id: str, limits: frozenset[str]) -> frozenset[str]:
    """The runs whose conversations run `run_id`, held to `limits`, may read and write to."""
    tree = {run.run_id: run for run in reg.trees(frozenset({run_id}))}
    if (own := reg.get_run(run_id)) is not None:
        tree[run_id] = own
    kept = {each for each, run in tree.items() if _under(run, limits) and run.held_to.whole}
    # One that took over from another run was handed what that one said.
    before: dict[str, set[str]] = {}
    for each, run in tree.items():
        for one, other in ((run.successor, each), (each, run.relaunched_from.run_id if run.relaunched_from is not None else None)):
            if one is not None and other is not None:
                before.setdefault(one, set()).add(other)
    while True:
        # Under a run that is out, a run is out too: it was told what that one knew.
        out = {each for each in kept if each != run_id and (tree[each].parent_run_id not in kept | {run_id} or not before.get(each, set()) <= kept | {run_id}
                                                       or _others_wrote(each, kept | {run_id}))}
        if not out:
            return frozenset(kept)
        kept -= out


def may_reach(caller: str, target: str, limits: frozenset[str]) -> bool:
    """Run `caller`, held to `limits`, may write to run `target`: one of its chain, or one it works for now."""
    from galaius.agents.gateway.call_asks import asks_of   # circular: it reads the relations, which import the launcher

    run = reg.get_run(caller)
    return target == caller or run is not None and target == run.parent_run_id or target in {ask["run_id"] for ask in asks_of(caller) or ()} or target in chain(caller, limits)


class Route(NamedTuple):
    """Where a message of a held run goes in place of the run it named: `to`, its own conversation with that agent, else a new one of `role`."""

    to: str | None
    role: str | None


def route(caller: str | None, target: str) -> Route | None:
    """None: the message goes where it was sent."""
    if caller is None or not (limits := limits_now(caller)) or may_reach(caller, target, limits):
        return None
    role = named.agent if (named := reg.get_run(target)) is not None and named.community is None else None   # a community agent wears its caller's role
    own = [run for each in chain(caller, limits) if (run := reg.get_run(each)) is not None and run.parent_run_id == caller and role is not None and run.agent == role]
    return Route(max(own, key=lambda run: run.started_at).run_id if own else None, role)


def refusal(caller: str | None, target: str) -> str | None:
    """Why run `caller` writes nothing to run `target`; None: it may."""
    if (away := route(caller, target)) is None:
        return None
    there = f"write to {away.to[:8]}, your own conversation with it" if away.to else \
        f"start one with agent_spawn(agent=\"{away.role}\"): it opens a conversation for your ask alone" if away.role else "ask the agent that started you"
    return f"you are held to one folder, and {target[:8]} works for others too: {there}"


def kept_here(caller: str | None) -> str | None:
    """Why run `caller` places no run on another PC, and reads and writes to none there; None: it may. Only this PC knows its chain."""
    return "you are held to one folder, and work on this computer only: leave `machine` out" if limits_now(caller) else None


def not_shared(caller: str | None, run: reg.AgentRun) -> str | None:
    """Why ended run `run` does not take the next task of `caller` (`spawn_line.Spawn._misfit`); None: nothing here says so."""
    limits = limits_now(caller)
    if limits:
        return None if run.run_id in chain(caller or "", limits) else "holds what others had it read"
    listed = _listed()
    # The other way round: a conversation opened for a held agent stays held, and nobody else is to lose by taking it over.
    return "was opened for an agent held to one folder" if listed and _launched_under(run, listed) - _own(run, listed) else None


def readable(caller: str | None) -> frozenset[str] | None:
    """The runs whose conversations `caller` may read; None: every one its project's rule allows. Its own only when all of it was made
    under what it is held to: one started again keeps what it read before."""
    if caller is None or not (limits := limits_now(caller)):
        return None
    run = reg.get_run(caller)
    return chain(caller, limits) - (frozenset() if run is not None and _under(run, limits) and run.held_to.whole else {caller})


def unread(caller: str | None, run_ids: Iterable[str]) -> frozenset[str]:
    """Those of `run_ids` whose words `caller` is not shown."""
    return frozenset() if (kept := readable(caller)) is None else frozenset(run_ids) - kept


def at_turn(run: reg.AgentRun) -> reg.AgentRun:
    """`run` as its next turn starts. Held since to a folder its session was not made under, that session is left for a new one, on the same
    record: what it read elsewhere is not carried into the turn. Its older lines stay on his screen, and out of every held run's reach."""
    from galaius.agents.providers import provider_for   # circular: the providers read the registry

    listed = _listed(online=True)
    limits = _launched_under(run, listed) if listed else frozenset()
    if not limits and run.held_to is None:
        return run
    with reg.record_lock(run.run_id):
        return _turn_under(limits, run, provider_for(run.provider))


def _turn_under(limits: frozenset[str], run: reg.AgentRun, program: AgentProvider) -> reg.AgentRun:
    if (kept := reg.get_run(run.run_id)) is not None:   # another start of this turn may have done it
        run = run.model_copy(update={"held_to": kept.held_to, "went_on_in": kept.went_on_in, "provider_session_id": kept.provider_session_id})
    if not limits:
        reg._update_fields(run.run_id, {"held_to": None})   # a turn made under no limit: a limit set later starts it again
        return run.model_copy(update={"held_to": None})
    if _under(run, limits):
        return run
    session = str(uuid.uuid4())
    if not program.start_session(reg.session_home(program, run), Path(run.cwd or "."), session, STARTED_AGAIN):
        raise CannotStartAgain("Ce que cet agent peut ouvrir a été limité depuis son dernier message, et cette conversation contient encore ce qu'il a lu avant. "
                               "Ouvrez une nouvelle conversation avec lui.")
    left = {"held_to": reg.HeldTo(limits=tuple(sorted(limits)), whole=False), "went_on_in": reg.NewSession(session=session, line=reg.raw_line_count(run.run_id)),
            "provider_session_id": session}
    reg._update_fields(run.run_id, {name: value if isinstance(value, str) else value.model_dump(mode="json") for name, value in left.items()})
    logger.info("run %s: limited since its last turn, it goes on in a new session", run.run_id[:8])
    return run.model_copy(update=left)
