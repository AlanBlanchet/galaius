"""Whom a run works for as it calls a tool of the server, told with the call.

The server holds an agent to the narrower access of the one that asked it. What the run was asked reaches the server's own copy of its
record some seconds later, on a loaded computer; here it is written before its agent reads a word of it (`agent_queue.inject` and the
dispatcher mark a message started, then hand it over), whatever program the run is. So the call itself says it.

- The run that started this one asks it for as long as it lives.
- A message asks for the turn it opened or was read in, and for those that carry it on (a report of its own agents), until somebody else
  asks it something. A report handed back asks nothing.
- Each asker was itself working for somebody when it asked: climbed the same way, as of then. One this computer does not know is named, and
  climbed no further: the server knows it."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from typing import NamedTuple
from uuid import UUID

from galaius.agents import registry as reg

logger = logging.getLogger(__name__)
#: Askers named at most with one call; past it the call says nothing, and the server goes by its own records.
MAX_ASKS = 200
_TURN_END = re.compile(rb'"kind": ?"(?:done|error)"')


class Ask(NamedTuple):
    """A run this one works for, and when it asked (epoch s; None: not known)."""

    run_id: str
    at: float | None


def _is_run(said: str) -> bool:
    """Not a person, an editor's session or this computer itself."""
    try:
        return bool(UUID(said))
    except ValueError:
        return False


def _under(run_id: str, top: str) -> bool:
    """`run_id` was started by `top`, or by a run under it."""
    seen = {run_id}
    while (run := reg.get_run(run_id)) is not None and (above := run.parent_run_id) and above not in seen:
        if above == top:
            return True
        run_id = above
        seen.add(above)
    return False


def _first_turn_over(run: reg.AgentRun) -> bool:
    """Its stream says a turn ended: read up to that line, never whole."""
    try:
        with reg.events_path(run.run_id).open("rb") as stream:
            return any(_TURN_END.search(line) for line in stream)
    except FileNotFoundError:
        return False


def _above(run: reg.AgentRun, moment: float | None) -> Iterator[Ask]:
    """Who `run` worked for at `moment` (None: now)."""
    # Circular: the queue and the relations import the launcher, which imports this module's callers.
    from galaius.agents.agent_queue import MessageTurn, items_seen
    from galaius.agents.catalog.relations import _messages

    start = run.started_at or None
    if run.parent_run_id:
        yield Ask(run.parent_run_id, start)
    opened = sorted((item for item in items_seen(run.run_id) if isinstance(item.turn, MessageTurn) and item.started_at is not None and (moment is None or item.started_at <= moment)),
                    key=lambda item: item.started_at)
    said = {event.event_id: event for event in _messages(run.run_id) if event.to_run == run.run_id}
    asks = [item for item in opened if not ((event := said.get(item.message_id)) is not None and event.reports)]
    # Those it was launched for beside the run that launched it, for its first turn. A run that writes to it joins them as it sends
    # (`registry.note_asker`): that one asks from the turn that reads it.
    wrote = {by for event in said.values() for by in (event.from_run, event.for_run)}
    if (launched_for := [asker for asker in run.asked_by if asker not in wrote]) and (not asks or moment is None and not _first_turn_over(run)):
        yield from (Ask(asker, run.inherited_asks.get(asker, start)) for asker in launched_for)
    if not asks:
        return
    last = asks[-1].started_at
    for item in asks:
        over = item.finished_at is not None and (moment is None or item.finished_at <= moment)
        if over and item.finished_at <= last and item is not asks[-1]:
            continue   # somebody asked it something else since
        event = said.get(item.message_id)
        for by in (item.sender, None if event is None else event.for_run):
            if by and not (over and _under(by, run.run_id)):
                yield Ask(by, item.enqueued_at)


def asks_of(run_id: str | None) -> list[dict[str, object]] | None:
    """The body's `asked_by`: every run `run_id` works for now, those above them included. None: it cannot be told here. `known`: this
    computer has its record, so who is above it is in the list too."""
    if run_id is None:
        return None
    found: dict[Ask, bool] = {}
    try:
        waiting: list[tuple[str, float | None]] = [(run_id, None)]
        while waiting:
            each, moment = waiting.pop()
            if (run := reg.get_run(each)) is None:
                if each == run_id:
                    return None
                found[Ask(each, moment)] = False
                continue
            for ask in _above(run, moment):
                if ask.run_id == run_id or ask in found or not _is_run(ask.run_id):
                    continue
                if len(found) >= MAX_ASKS:
                    return None
                found[ask] = True
                waiting.append(ask)
    except (OSError, ValueError) as error:
        logger.warning("run %s: whom it works for could not be read for its call: %s", run_id[:8], error)
        return None
    return [{"run_id": ask.run_id, "at": ask.at, "known": known} for ask, known in found.items()]
