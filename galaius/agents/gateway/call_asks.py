"""Whom a run works for as it calls a tool of the server, told when the server asks (`HEADER`, `ASKED`): only where it matters.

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
from typing import TYPE_CHECKING, NamedTuple
from uuid import UUID

from galaius.agents import registry as reg

if TYPE_CHECKING:
    from galaius.agents.agent_queue import QueueItem
    from galaius.agents.transport.events import AgentEvent

logger = logging.getLogger(__name__)
#: Askers named at most with one call; past it the call says nothing, and the server goes by its own records.
MAX_ASKS = 200
#: On a call that can be sent again with whom its run works for; a server that needs it did nothing and answers `ASKED`.
HEADER, ASKED = {"x-galaius-asks": "1"}, "say_asks"
#: Asks climbed at most: a run that asked twice worked for others in between.
MAX_CLIMBED = 5000
_TURN_END = re.compile(rb'"kind": ?"(?:done|error)"')


class Ask(NamedTuple):
    """A run this one works for, and when it asked (epoch s; None: not known)."""

    run_id: str
    at: float | None


class _Said(NamedTuple):
    #: The messages its turns read, in that order.
    opened: list[QueueItem]
    #: Every message sent to it, by id.
    messages: dict[str, AgentEvent]


def _get(run_id: str) -> reg.AgentRun | None:
    """Its record, read once for one call (`relations.one_read`)."""
    from galaius.agents.catalog import relations   # circular, as in `_above`
    return relations._get(run_id)


def _is_run(said: str) -> bool:
    """Not a person, an editor's session or this computer itself."""
    try:
        return bool(UUID(said))
    except ValueError:
        return False


def _under(run_id: str, top: str) -> bool:
    """`run_id` was started by `top`, or by a run under it."""
    seen = {run_id}
    while (run := _get(run_id)) is not None and (above := run.parent_run_id) and above not in seen:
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


def _read(run_id: str) -> _Said:
    """What `run_id` was sent, as it stands now."""
    # Circular: the queue and the relations import the launcher, which imports this module's callers.
    from galaius.agents.agent_queue import MessageTurn, items_seen
    from galaius.agents.catalog.relations import _messages

    opened = sorted((item for item in items_seen(run_id) if isinstance(item.turn, MessageTurn) and item.started_at is not None), key=lambda item: item.started_at)
    return _Said(opened, {event.event_id: event for event in _messages(run_id) if event.to_run == run_id})


def _above(run: reg.AgentRun, moment: float | None, sent: _Said) -> Iterator[Ask]:
    """Who `run` worked for at `moment` (None: now)."""

    start = run.started_at or None
    if run.parent_run_id:
        yield Ask(run.parent_run_id, start)
    said = sent.messages
    opened = [item for item in sent.opened if moment is None or item.started_at <= moment]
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
    """The body's `asked_by`: every run `run_id` works for now, those above them included, each once. None: it cannot be told here.
    `known`: this computer has its record, so who is above it is in the list too; one it has not is named with each time it asked."""
    from galaius.agents.catalog.relations import one_read   # circular, as in `_above`

    if run_id is None:
        return None
    seen, known, elsewhere = {Ask(run_id, None)}, dict[str, float | None](), dict[Ask, None]()
    sent: dict[str, _Said] = {}
    try:
        with one_read():
            if reg.get_run(run_id) is None:
                return None
            waiting = [Ask(run_id, None)]
            while waiting:
                each = waiting.pop()
                if (run := _get(each.run_id)) is None:
                    elsewhere[each] = None
                    continue
                if each.run_id != run_id:
                    known.setdefault(each.run_id, each.at)
                if len(seen) > MAX_CLIMBED:
                    return None
                if each.run_id not in sent:
                    sent[each.run_id] = _read(each.run_id)
                for ask in _above(run, each.at, sent[each.run_id]):
                    if ask.run_id != run_id and ask not in seen and _is_run(ask.run_id):
                        seen.add(ask)
                        waiting.append(ask)
    except (OSError, ValueError) as error:
        logger.warning("run %s: whom it works for could not be read for its call: %s", run_id[:8], error)
        return None
    if len(known) + len(elsewhere) > MAX_ASKS:
        return None
    return [*({"run_id": each, "at": at, "known": True} for each, at in known.items()), *({"run_id": ask.run_id, "at": ask.at, "known": False} for ask in elsewhere)]
