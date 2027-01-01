"""What a run's agents bring back to it once they end.

A parent that ends its turn while its agents still work hears nothing when they finish: their ending reaches its
record, never its conversation, and nobody writes the owner the result (owner 2026-10-16: « it said in the UI
that tasks were done... But i never got another report saying "DONE" forthe tasks... »). `hand_back` resumes such a
parent (or the run that asked an agent its latest work) as soon as its turn is over and a report is in, with every report
that came in since its turn ended and those of its other agents ending within `GROUPED_SECONDS`; the run mirror calls it
for each run `EndWatch` sees end (the machine service's loop, `machines.MachineRunner`). `wait` is the same reports for a caller still in its turn, in one call."""

import json
import logging
import math
import re
import time
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, computed_field

from galaius.agents import messaging
from galaius.agents import agent_queue
from galaius.agents.catalog import relations
from galaius.agents.transport.events import AgentEvent
from galaius.agents import registry as reg
from galaius.agents.catalog.community import CommunityAgent, gist, named, quote, visible
from galaius.agents.catalog.relations import live, one_read, owed
from galaius.agents.limits import quota
from galaius.agents.spawn_line import SpawnLine
from galaius.agents.turns import held_card
from galaius.machine.peer import overflow
from galaius.config.place_rules import PLACE_RULES
from galaius.config.settings import Config
from galaius.host.paths import UserPaths
from galaius.host.private_files import PRIVATE_FILES
from galaius.upgrade.handoff import Handoff
from galaius.upgrade.store import Addressed

log = logging.getLogger(__name__)

#: Seconds between two sweeps of every queue for a message no dispatcher holds (`EndWatch.queues_swept`).
QUEUES_SWEPT_SECONDS = 300.0
#: Each report's share of the hand-back message (`agent_queue.BRIEF_MAX` in all); the full one is `galaius agents events`.
REPORT_MAX = 12_000
#: How long a report that is ready (its asker's turn over, the report in) waits for the reports of that asker's other agents
#: still at work, so they come as one message; past it the report goes without them. Owner 2026-12-20: « un rapport part dès
#: que le tour du parent est fini, groupé avec ceux qui arrivent dans les 60 s ; il n'attend jamais le dernier agent » (a
#: critic's verdict of 12:59 had waited until 15:49 behind two agents of another conversation).
GROUPED_SECONDS = 60.0
#: The statuses of a parent whose turn ended on its own (a conversation's done turn reads "waiting"); a person's stop or a
#: failure is never resumed behind them.
_ENDED_ITS_TURN = frozenset({"done", "waiting"})


#: What in a report could pass for a line of the hand-back carrying it: the bracket opening a Galaius heading
#: (`relations.heading`), and a section heading of its own shape (`Report.section`: « ## <agent> <id> — <status> »). A
#: report's own headings are its words and stay as written.
_OURS = re.compile(r"\[(?=\s*galaius)|^(?=\s*##\s+\S.*\s[0-9a-f]{8}\s+[—–-]\s+\S+\s*$)", re.IGNORECASE)


def _plain(text: str) -> str:
    """A report's `text` with each line that reads (`visible`: a full-width bracket, a zero-width character inside the
    word) as one of ours (`_OURS`) made plain: `‹` for that bracket, `> ` before that heading. Every other line is kept
    as its run wrote it."""
    return "\n".join(_OURS.sub(lambda found: "> " if not found.group() else "‹", read) if _OURS.search(read := visible(line)) else line
                     for line in text.split("\n"))


class Report(BaseModel):
    """One run's final words, or that it is still at work."""

    run_id: str
    agent: str | None
    status: str
    pending: bool
    #: What it answered, oldest first (`relations.answer_of`): a clipped report drops its oldest first.
    parts: tuple[str, ...] = ()
    #: Seconds since its vendor last wrote, for a run still at work; None for an ended one or one with nothing written.
    silent_for: float | None = None
    #: The run whose brief it took, refused by its plan's limit before it started (`reg.Relaunch.line`), and why its own
    #: relaunch could not start; "" for neither.
    relaunched: str = ""
    #: The community entry it ran: its words are quoted to its reader (`community.quote`), never read as its own.
    community: CommunityAgent | None = None

    @computed_field
    @property
    def text(self) -> str:
        """Its parts joined by a blank line."""
        return "\n\n".join(self.parts)

    @classmethod
    def of(cls, run: reg.AgentRun, asker: str | None = None) -> "Report":
        """`run`'s report (to `asker`, when a run asked it: its turns are its person's, `relations.turn_opener`); a run its plan's limit refused before it did anything is still to end until its brief is
        relaunched or its relaunch refused (`registry.relaunch_pending`), never read as a failure meanwhile."""
        relaunched = "\n".join(line for line in (run.relaunched_from.line(run.agent) if run.relaunched_from is not None else "",
                                                  f"its brief could not be relaunched on another model: {run.relaunch_refused}"
                                                  if run.relaunch_refused else "") if line)
        if _pending(run) or reg.relaunch_pending(run):
            said = reg.vendor_said_at(run) if run.process_running() else None  # a queued item alone: no turn to be silent
            return cls(run_id=run.run_id, agent=run.agent, status=run.status, pending=True, relaunched=relaunched,
                       silent_for=None if said is None else max(0.0, time.time() - said), community=run.community)
        return cls(run_id=run.run_id, agent=run.agent, status=run.status, pending=False, relaunched=relaunched,
                   parts=relations.final_parts(run.run_id, askers=() if asker is None else (asker,)), community=run.community)

    @classmethod
    @one_read()
    def answering(cls, run: reg.AgentRun, asker: str) -> "Report":
        """`run`'s report to `asker`'s latest ask, never to another run's: what it wrote from the turn that read that ask
        (its queue item, `ask_message`; its start when the ask is its task) up to the turn the next ask from another run
        started (`relations.ask_lines`). 2026-10-25: a reviewer kept for several makers handed one maker's verdict to an earlier
        maker whose ask it had answered days before. Its latest report (`of`) when no later ask came, or this computer
        kept no turn start for the ask; for a run of another conversation than `asker`'s that latest report may answer
        someone else: where to read it then, never its text."""
        report = cls.of(run, asker)
        if report.pending:
            return report
        if (told := relations.told_meanwhile(run, asker)) is not None:
            # Given a report on this ask already, while agents of `run` still worked: only the turns since, never again the words it read.
            later = min((item.raw_index for item in agent_queue.items_seen(run.run_id)
                         if item.raw_index is not None and item.started_at is not None and item.started_at > told), default=None)
            said = None if later is None else relations.answer_of(run.run_id, askers=(asker,), start=later)
            return report if said is None or not said.parts else report.model_copy(update={"parts": said.parts})
        read = relations.ask_lines(run)
        message = relations.ask_message(run, asker)
        start = 0 if message is None else next((line for line, said in read if said == message), None)
        if start is None:
            asking = reg.get_run(asker)
            if asking is None or reg.same_conversation(run, asking):
                return report
            return report.model_copy(update={"parts": (f"Its answer to your ask is not kept apart from its other work: read it with `galaius run {run.run_id[:8]}`.",)})
        # An agent asked before that next ask that reported after it: what `run` concludes from it is this answer too, never cut there.
        asked = {event.event_id: event.at or 0.0 for event in relations._messages(run.run_id)}
        end = next((line for line, said in read if line > start and said != message and not relations.agent_reported_since(run, asked[said])), None)
        if end is None:
            return report
        said = relations.answer_of(run.run_id, askers=(asker,), start=start, end=end)
        return report if said is None else report.model_copy(update={"parts": said.parts})

    def section(self, limit: int | None = REPORT_MAX) -> str:
        if self.community is not None:
            text = quote(self.text or "(it ended without a final message)")
            return f"## {self.community.label()} {self.run_id[:8]} — {self.status}\n{text}"
        # A report is its run's own words, steered by what it read: no line of it passes for one of ours (`_plain`).
        text = _plain(self.text if limit is None or len(self.text) <= limit else self._clipped(limit))
        lead = f"{self.relaunched}\n" if self.relaunched else ""
        return f"## {self.agent or 'agent'} {self.run_id[:8]} — {self.status}\n{lead}{text or '(it ended without a final message)'}"

    def _clipped(self, limit: int) -> str:
        """`text` within `limit`: its newest parts that fit, the older ones named as dropped; the newest alone past it, its
        opening (its result comes first)."""
        clip = f"… (clipped; `galaius agents events {self.run_id}`)"
        kept: list[str] = []
        for part in reversed(self.parts):
            if sum(len(said) + 2 for said in (part, *kept)) + len(clip) > limit:
                break
            kept.insert(0, part)
        if kept:
            return "\n\n".join((clip, *kept))
        return f"{clip}\n\n{self.parts[-1][:max(0, limit - len(clip) - 2)]}" if self.parts else clip


def _pending(run: reg.AgentRun) -> bool:
    """Still to end: its process is on a turn (or starting one), or a message waits for it that it reads (a run a stop
    holds, or another account's, reads none: `registry.held`)."""
    return (run.status in PLACE_RULES.at_work and run.process_running()) \
        or (any(item.state in {"pending", "running"} for item in agent_queue.items_seen(run.run_id)) and not reg.held(run))   # a look, never a wait on its lock


class Later(BaseModel):
    """A hand-back that waits for the reports arriving with its first one (`GROUPED_SECONDS`): when to look again."""

    at: float


class Handed(list[messaging.Delivery]):
    """What one look at an ended run queued or was refused, and when that run is to be looked at again for a hand-back
    still gathering its reports (`Later`); None: nothing waits."""

    again_at: float | None = None


def hand_back(run_id: str, *, overdue: bool = False) -> Handed:
    """Resume each run `run_id` owes its report (`owed`; the run that took over from it, `live`) with the reports of the
    agents that ended for it (`_resume`). `overdue`: a hand-back this computer refused or failed earlier and tries again
    (`EndWatch.failed`), never dropped as too old meanwhile. 2026-10-17: a continued instance's reports reached its
    parent, never the coordinator that had asked it the work."""
    handed = Handed()
    child = reg.get_run(run_id)
    if child is None:
        return handed
    # Its own turn ended too: the reports its agents left while it worked, a hand-back refused then (it was at work), are
    # carried now. 2026-10-22: a reviewer's verdict for its maker ended mid-turn and never reached it.
    # A hand-back an earlier look queued (or that ended undelivered) is that look's: said once, never again at each later look.
    for asker in (*_above(child), child.run_id):
        resumed = _resume(asker, overdue=overdue)
        if isinstance(resumed, Later):
            handed.again_at = resumed.at if handed.again_at is None else min(handed.again_at, resumed.at)
        elif resumed is not None and not resumed.repeated:
            handed.append(resumed)
    return handed


def _above(run: reg.AgentRun) -> list[str]:
    """The runs whose hand-back `run`'s end may release, nearest first, each reached through `live`: the runs it owes its
    report (`owed`), every other run it answers, and theirs up to the top. Any of them `_resume` held while `run` worked
    (`holds`: an agent at work, or one waiting on agents of its own), whether `run` owes it a report or not. 2026-11-07: a
    reflection the runtime asked at the coordinator's end (its report counted carried at once, `reviews.Ask.answered`)
    held the coordinator's hand-back while it started; it ended owing nothing, so nothing tried that hand-back again and
    the purchase comparison its agent finished never reached the person."""
    found: dict[str, None] = {}
    frontier = [run]
    while frontier:
        above = [live(asker) for current in frontier for asker in dict.fromkeys((*owed(current), *sorted(current.askers)))]
        fresh = [asker for asker in dict.fromkeys(above) if asker != run.run_id and asker not in found]
        found.update(dict.fromkeys(fresh))
        frontier = [asking for asker in fresh if (asking := reg.get_run(asker)) is not None]
    return list(found)


def _never_resumed(asker: reg.AgentRun) -> bool:
    """Its turn ended on a person's stop or a failure and no stop holds it: no report resumes it (`_resume`)."""
    return asker.finished_at is not None and asker.status not in _ENDED_ITS_TURN and asker.held_at is None


def owed_at_end(run: reg.AgentRun) -> tuple[str, ...]:
    """The runs a turn is coming for because `run`'s turn ends: each run that turn owes its report (`owed`), through the run
    that took over from it (`live`), that a hand-back resumes with it (`_resume`; one still on its own turn gets it as that
    turn ends). None while `run`'s work has not ended, as `_resume` reads it: a message waits for it (its next turn's
    report is the one owed), a cut stopped it and it comes back by itself (`registry.self_resuming`), or an agent it asked
    has no record yet (`overflow.without_record`: its words are interim, and no reader of the records sees that agent);
    never a run no report resumes (`_never_resumed`). Whether an agent of its own that has a record still works is not read
    here (it would list every record: 3.5 s and 118 MB in the process ending a turn, measured on 7,800 records): a reader
    holding the runs at work reads it beside this. Called as that end is written, under `run`'s lock
    (`registry._merge_record_locked`): `run` is the record being written, and nothing here takes another run's lock."""
    if not run.askers or reg.self_resuming(run) \
            or (any(item.state == "pending" for item in agent_queue.items_seen(run.run_id)) and not reg.held(run)) \
            or unstarted_for(run):
        return ()
    with one_read((run,)):
        return tuple(dict.fromkeys(asker for asking in owed(run) if (asker := live(asking)) != run.run_id
                                   and (resumed := reg.get_run(asker)) is not None and not _never_resumed(resumed)))


def owes_reports(asker_id: str, asked: "Asked") -> bool:
    """An agent ended with a report for run `asker_id` no hand-back carried yet: its hand-back is still to come (`_resume`)."""
    since = relations.handback_since()
    return any(_agents_answering(asker_id, asked, among=lambda run: run.finished_at is not None and run.finished_at >= since and not _pending(run)))


class Asked(BaseModel):
    """Who asks whom among one look's run records, read once (`of`): `_agents_answering` asked for each agent of a
    coordinator scanned every record again (2026-11-03: 126 agents x ~4,000 records at each end of one)."""

    model_config = ConfigDict(frozen=True)

    #: run id -> the ids of the runs naming it among their askers (`AgentRun.askers`).
    by_asker: Mapping[str, tuple[str, ...]]
    #: run id -> the runs it took over from, at any distance (`live`).
    took_over: Mapping[str, frozenset[str]]
    #: run id -> its record as this look read it.
    runs: Mapping[str, reg.AgentRun]
    #: run id -> the agents it asked that have no record here yet: in this computer's line, or placed on another
    #: (`overflow.without_record`).
    unstarted: Mapping[str, tuple[overflow.Unstarted, ...]] = Field(default_factory=dict)
    #: What this look already read of `coming`, by run id.
    _coming: dict[str, bool] = PrivateAttr(default_factory=dict)

    @classmethod
    def now(cls) -> Self:
        """This computer's records, and the agents that have none yet read before them: one leaves the line only once its
        record is written, so in this order it is never missed between the two."""
        unstarted = overflow.without_record()
        records = reg._stored_records()
        with one_read(records):   # who took over from whom is read from these records, never one file at a time
            return cls.of(records, unstarted)

    def unstarted_of(self, run_id: str) -> tuple[overflow.Unstarted, ...]:
        """The agents with no record yet that run `run_id` asked, or a run it took over from did."""
        return tuple(entry for asker in (run_id, *sorted(self.took_over.get(run_id, ()))) for entry in self.unstarted.get(asker, ()))

    def answering(self, asker_id: str, *, among: Callable[[reg.AgentRun], bool] = lambda _run: True) -> Iterator[reg.AgentRun]:
        """The runs that owe run `asker_id` their report, those passing `among` only (`_agents_answering`)."""
        return _agents_answering(asker_id, self, among=among)

    def coming(self, run: reg.AgentRun) -> bool:
        """`run`'s work has not ended for the runs it answers: it is on a turn or has one queued (`_pending`), a cut stopped
        it and it resumes by itself (`registry.self_resuming`), an agent it asked has no record yet (`unstarted_of`), or an
        agent that owes it its report is coming itself, however far below. What it said meanwhile is interim (« dispatched
        the tester; waiting »); its final report comes once they ended. Never an agent whose work was under way when `run` last
        reported (`_apart`). Each run's own state is read once per look, runs asking each other in a circle included (`_settle`)."""
        if run.run_id not in self._coming:
            self._settle(run)
        return self._coming[run.run_id]

    def goes_at(self, run: reg.AgentRun, asker_id: str) -> float | None:
        """When ended `run`'s report goes to run `asker_id` though agents of `run` still work: `Config.agent_report_hold_minutes` after the
        first of its agents' reports it read since `asker_id` waits on it (`relations.unanswered_since`), what it concluded from it being
        news. None while `run` read none (its words only say the work was given), or while its own work goes on (a turn, a message
        waiting for it, a cut it comes back from): its end is still to come. Owner 2026-12-20: a report never waits for the last agent.
        2026-12-31: one was held 28 h by agents on other parts of the work, a reviewer's PASS in it."""
        if _pending(run) or reg.self_resuming(run):
            return None
        first = min(relations.news(run, since=relations.unanswered_since(run, asker_id), to=asker_id), default=None)
        return None if first is None else first + Config().agent_report_hold_minutes * 60

    def _settle(self, top: reg.AgentRun) -> None:
        """`coming` for `top` and every run below it, kept for the look. Down first, through the agents that still owe a
        run its report (`answering`; an ask answered long ago leads nowhere), each run's own state read once, never below
        one that is coming by itself or was settled before. Then up: a run is coming once one that owes it its report is,
        until none is added. A walk asking each run about those below it read a circle of ten runs a million times."""
        reached: dict[str, reg.AgentRun] = {}
        owes: dict[str, list[str]] = {}
        coming: list[str] = []
        todo = [top]
        while todo:
            run = todo.pop()
            if run.run_id in reached:
                continue
            reached[run.run_id] = run
            known = self._coming.get(run.run_id)
            if known or (known is None and (self.unstarted_of(run.run_id) or _pending(run) or reg.self_resuming(run))):
                coming.append(run.run_id)
            elif known is None:
                for agent in self.answering(run.run_id):
                    if not self._apart(run, agent):
                        owes.setdefault(agent.run_id, []).append(run.run_id)
                        todo.append(agent)
        settled = set(coming)
        while coming:
            for asker in owes.get(coming.pop(), ()):
                if asker not in settled:
                    settled.add(asker)
                    coming.append(asker)
        self._coming.update((run_id, run_id in settled) for run_id in reached)

    def _apart(self, run: reg.AgentRun, agent: reg.AgentRun) -> bool:
        """What `run` is asked now does not wait on `agent`: every run still waiting on `run` was given a report of it since it
        asked `agent`, then asked it something new. 2026-12-28: a director's answer to its coordinator's new ask was held all day by
        an agent it had asked the day before, at work for others; the person read « just stopped ». What `run` says once that agent
        reported reaches them too (`relations._went_on`)."""
        waiting = relations.open_asks(run)
        asked = next((at for asker, at in relations.open_asks(agent).items() if live(asker) == run.run_id), None)
        return bool(waiting) and asked is not None and all(relations._reported(run.run_id, to=asker, since=asked) is not None for asker in waiting)

    def left_owed(self, coordinators: Collection[str], since: float) -> list[str]:
        """The ended runs whose report, from `since` on, no hand-back carried though the run waiting for it could read it now:
        a conversation the person talks to (a root run of a role of `coordinators`), or an agent whose own report is still to
        come to one. The newest one per waiting run, the deepest first: what an agent makes of it goes up after. Nothing below a
        run on a turn is read: its end hands it."""
        found: dict[str, tuple[int, str]] = {}
        todo = [(0, run) for run in self.runs.values() if run.parent_run_id is None and run.agent in coordinators and not _never_resumed(run)]
        seen: set[str] = set()
        while todo:
            depth, asker = todo.pop()
            if asker.run_id in seen or _never_resumed(asker) or live(asker.run_id) != asker.run_id or (_pending(asker) and not reg.resting(asker)):
                continue
            seen.add(asker.run_id)
            agents = list(self.answering(asker.run_id, among=lambda run: run.finished_at is None or run.finished_at >= since))
            todo.extend((depth + 1, agent) for agent in agents)
            now = time.time()
            if ended := [agent for agent in agents if agent.finished_at is not None
                         and (not self.coming(agent) or ((goes := self.goes_at(agent, asker.run_id)) is not None and goes <= now))]:
                found[asker.run_id] = depth, max(ended, key=lambda agent: agent.finished_at or 0.0).run_id
        return [run_id for _, run_id in sorted(found.values(), reverse=True)]

    def below(self, run_id: str, agents: Sequence[reg.AgentRun] | None = None) -> list[overflow.Unstarted]:
        """Every agent with no record yet that run `run_id` waits on: its own, and those of each agent coming for it.
        `agents`: the runs that owe it their report, read already."""
        found = list(self.unstarted_of(run_id))
        seen = {run_id}
        frontier = [agent for agent in (self.answering(run_id) if agents is None else agents) if self.coming(agent)]
        while frontier:
            if (current := frontier.pop().run_id) in seen:
                continue
            seen.add(current)
            found.extend(self.unstarted_of(current))
            frontier.extend(agent for agent in self.answering(current) if self.coming(agent))
        return found

    def resting(self, run_id: str, at_work: Collection[str]) -> list[reg.AgentRun]:
        """The agents of run `run_id` that rest on agents of their own still to come (`coming`), read without asking each
        of its agents (a coordinator's hundreds, at every turn it starts): only one that some run of `at_work` (the runs
        on a turn, which its caller holds) or an agent with no record yet answers, directly or through others, can be. One
        whose own next turn is only queued is not among them: a card names no queued message as work."""
        above = self._over(at_work)
        return [agent for agent in self.answering(run_id, among=lambda agent: agent.run_id in above and agent.run_id not in at_work) if self.coming(agent)]

    def going_on(self, run_id: str) -> list[reg.AgentRun]:
        """The ended agents of run `run_id` whose last report it was given while an agent they had asked before still worked
        (`_apart`): what they conclude from it still comes to it (`relations._went_on`), though they owe it nothing yet."""
        above = self._over([run.run_id for run in self.runs.values() if run.status in PLACE_RULES.at_work and run.process_running()])
        found = []
        for alias in (run_id, *self.took_over.get(run_id, ())):
            for run in (self.runs[agent_id] for agent_id in self.by_asker.get(alias, ()) if agent_id in above and agent_id in self.runs):
                told = None if _pending(run) else relations._reported(run.run_id, to=run_id, since=0.0)
                if told is not None and told[1].startswith((relations.GOING_ON, relations.COLLECTED)) and self.rests(run):
                    found.append(run)
        return found

    def rests(self, run: reg.AgentRun) -> bool:
        """An agent of ended `run` still to come (`coming`, or with no record yet) will resume it, whether it holds its report meanwhile or not (`_apart`)."""
        return bool(self.unstarted_of(run.run_id)) or any(self.coming(agent) for agent in self.answering(run.run_id))

    def _over(self, at_work: Collection[str]) -> set[str]:
        """The runs of `at_work`, those an agent with no record yet answers, and every run above them."""
        heirs = {before: heir for heir, taken in self.took_over.items() for before in taken}
        above: set[str] = set()
        todo = [*at_work, *(heirs.get(asker, asker) for asker in self.unstarted)]
        while todo:
            if (current := todo.pop()) in above:
                continue
            above.add(current)
            if (run := self.runs.get(current)) is not None:
                todo.extend(heirs.get(asker, asker) for asker in run.askers)
        return above

    @classmethod
    def of(cls, records: Sequence[reg.AgentRun], unstarted: Mapping[str, tuple[overflow.Unstarted, ...]] | None = None) -> Self:
        by_asker: dict[str, list[str]] = {}
        took_over: dict[str, set[str]] = {}
        for stored in records:
            for asker in stored.askers:
                by_asker.setdefault(asker, []).append(stored.run_id)
            if stored.taken_by:
                took_over.setdefault(live(stored.run_id), set()).add(stored.run_id)
        return cls(by_asker={asker: tuple(ids) for asker, ids in by_asker.items()}, took_over={run_id: frozenset(ids) for run_id, ids in took_over.items()},
                   runs={stored.run_id: stored for stored in reversed(records)}, unstarted=unstarted or {})


#: Per process, the ended runs that owe a run nothing (`_agents_answering`): by the run and the asking run with those it took
#: over from, what that was read from (`_owing_state`). Nothing owed stays so until one of those moves, as an ask answered
#: stays answered (`relations._ANSWERED`). 2026-12-20: each agent's end read `owed` for every run naming its asker, 16 to 66 s
#: for a conversation 578 runs name, on a computer holding 7,445 records.
_OWES_NOTHING: dict[tuple[str, frozenset[str]], str] = {}


def _queue_state(run_id: str) -> str:
    """Run `run_id`'s queue file as it stands: a hand-back to it that ends undelivered makes its reports owed again (`relations._reported`)."""
    try:
        stat = (reg.agents_dir() / f"{run_id}{reg.QUEUE_SUFFIX}").stat()
    except OSError:
        return ""
    return f"{stat.st_mtime_ns}:{stat.st_size}"


def _owing_state(run: reg.AgentRun, asking: str) -> str:
    """What decides that ended `run` owes nothing: its own ending, askers, stream and messages (a new ask, a new turn of it)
    and `asking`, the queues of the runs asking (`_queue_state`)."""
    return f"{run.finished_at}|{run.asked_by}|{run.parent_run_id}|{run.taken_by}|{reg._stream_source(run.run_id)}|{asking}"


def _agents_answering(asker_id: str, asked: Asked, *, among: Callable[[reg.AgentRun], bool] = lambda _run: True) -> Iterator[reg.AgentRun]:
    """The runs `asked` names that owe run `asker_id`, or a run it took over from (`live`), their report (`owed`); with
    `among`, only those passing it, tested first; one at a time, so asking whether any does stops at the first. `owed` reads each run's messages and its askers' (2026-11-03: a
    coordinator's 126 agents, ~7 s; asking which of them still worked read every one, and each of THEIR agents, at each
    end of one: this PC's service at 130 % CPU, the server's requests unanswered); an ended run found owing nothing is not
    read again while nothing it was read from moved (`_OWES_NOTHING`)."""
    aliases = frozenset({asker_id} | asked.took_over.get(asker_id, frozenset()))
    found = dict.fromkeys(run_id for alias in aliases for run_id in asked.by_asker.get(alias, ()))
    asking = "|".join(f"{alias}:{_queue_state(alias)}" for alias in sorted(aliases)) if found else ""
    for run_id in found:
        if (run := asked.runs.get(run_id)) is None or not among(run):
            continue
        state = _owing_state(run, asking) if run.finished_at is not None and run.status not in PLACE_RULES.at_work else None
        if state is not None and _OWES_NOTHING.get((run_id, aliases)) == state:
            continue
        if aliases.intersection(owed(run)):
            yield run
        elif state is not None:
            _OWES_NOTHING[run_id, aliases] = state


def unstarted_for(run: reg.AgentRun, unstarted: Mapping[str, tuple[overflow.Unstarted, ...]] | None = None) -> tuple[overflow.Unstarted, ...]:
    """The agents with no record yet that `run` asked, or a run whose work it continues did (`relations.lineage`): what a
    reader holding one record reads (`Asked.unstarted_of`, for one holding them all). `unstarted`: read already
    (`overflow.without_record`)."""
    unstarted = overflow.without_record() if unstarted is None else unstarted
    return tuple(entry for link in relations.lineage(run) for entry in unstarted.get(link.run_id, ())) if unstarted else ()


class Reporting(BaseModel):
    """What will still resume a run (`reporting`)."""

    model_config = ConfigDict(frozen=True)

    #: The agents whose report is still to come to it: not ended for it (`Asked.coming`), or ended with a report no
    #: hand-back carried yet (`owed`).
    runs: tuple[reg.AgentRun, ...]
    #: The agents with no record yet it waits on, its own and those below `runs` (`Asked.below`).
    unstarted: tuple[overflow.Unstarted, ...]


def reporting(run_id: str) -> Reporting:
    """What will still resume run `run_id` (`_resume`): what a « RUNNING » close of it stands on (`running_claim.refusal`)."""
    asked = Asked.now()
    with one_read(asked.runs.values()):
        since = relations.handback_since()
        runs = tuple(_agents_answering(run_id, asked, among=lambda run: (run.finished_at or 0.0) >= since or asked.coming(run)))
        runs = tuple({run.run_id: run for run in (*runs, *asked.going_on(run_id))}.values())
        return Reporting(runs=runs, unstarted=tuple(asked.below(run_id, runs)))


def _unstarted(asker: reg.AgentRun) -> agent_queue.QueueItem | None:
    """The hand-back queued for `asker` that no turn took yet while it is on none: its dispatcher did not start
    (`messaging.deliver_message(keep_unstarted=True)`), or went away before starting its turn."""
    if asker.working():
        return None
    return next((item for item in agent_queue.items_seen(asker.run_id)
                 if item.state == "pending" and item.started_at is None and item.message_id.startswith(HAND_BACK_ID)), None)


def _resume(asker_id: str, *, overdue: bool = False) -> messaging.Delivery | Later | None:
    """Resume run `asker_id` with the reports of the agents that owe it one (`owed`) and have ended: the reports
    alone, its turn opening on where it stands (`relations.card`) and on whose reports they are (`relations.heading`).

    Only a run whose own turn ended (`_ENDED_ITS_TURN`, or resting on its answer, `registry.resting`); every report not carried yet (`owed`), whenever its agent
    ended (`relations.handback_since` on): one that ended while it worked was never handed to it. A report
    goes as soon as it is ready; while other agents of `asker_id` still work it waits for theirs up to `GROUPED_SECONDS`
    (`Later`), never for the last of them. One message per ended turn and newest report (its `message_id`), so every reader
    of the same ending queues it once. An agent still waiting on agents of its own, started or not, is not ended yet
    (`Asked.coming`): its interim words (« dispatched the tester; waiting ») would answer the ask (`owed`) and cost
    `asker_id` a turn, its final report comes once they end; what it concluded from a report of theirs goes without the others
    after a bounded wait (`Asked.goes_at`). 2026-12-27: a director's two agents were in line, with no
    record; its « RUNNING » was handed as its report, and its final one reached nobody.
    A hand-back queued earlier whose dispatcher never started is handed to one again (`_unstarted`), the refusal told when
    it still cannot start. `overdue`: never dropped as too old (`hand_back`), as one the person waits on (`_awaited`)."""
    asker = reg.get_run(asker_id)
    if asker is None:
        return None
    if (waiting := _unstarted(asker)) is not None:
        refused = messaging.start_dispatcher(asker.run_id, messaging.Caller.environ(None))
        return None if refused is None else messaging.Delivery(state="error", text=f"ERROR: {refused}", run_id=asker.run_id, queue_id=waiting.id)
    # Its answer given, its process kept by what that turn left running (`registry.resting`): its turn is over too; its
    # dispatcher ends that process to open the turn reading them (`agent_queue._free_resting`).
    resting = reg.resting(asker)
    if resting:
        if any(item.state in {"pending", "running"} for item in agent_queue.items_seen(asker.run_id)):
            return None
        turn_end = reg.raw_events_path(asker.run_id).stat().st_mtime
    # One a stop holds gets them too: queued, read once a person releases it (`registry.AgentRun.held_at`).
    elif asker.finished_at is None or _never_resumed(asker) or _pending(asker):
        return None
    else:
        turn_end = asker.finished_at
    asked, now = Asked.now(), time.time()
    with one_read(asked.runs.values()):
        coming = asked.coming
        # Right after its own turn's end, one agent still at work holds it without reading what each ended one owes (`owed`,
        # its messages and its askers'): 2026-11-03, 126 agents each read at each end of one, this PC's service at 130 % CPU.
        if now < turn_end + GROUPED_SECONDS and any(_agents_answering(asker_id, asked, among=coming)):
            return Later(at=turn_end + GROUPED_SECONDS)
        agents = list(_agents_answering(asker_id, asked))
        held = {run.run_id: asked.goes_at(run, asker_id) for run in agents if coming(run)}
        awaited = {run_id for run_id, at in held.items() if at is None or at > now}
    floor = relations.handback_since()
    ended = [run for run in agents if run.run_id not in awaited and run.finished_at is not None and run.finished_at >= floor]
    if not ended:
        due = min((at for at in held.values() if at is not None and at > now), default=None)
        return None if due is None else Later(at=due)
    ended.sort(key=lambda run: run.finished_at or 0.0)
    # Nothing new for longer than a queued message waits (`Config.agent_message_expiry_hours`): an ended run is not woken for an
    # old message (`agent_queue.EXPIRED_ERROR`). 2026-12-01..07: 04e207c3's hand-back of 11-27 had expired, and each later look
    # asked it again, 29 refusals (136 for 33 runs).
    # What the person waits on is handed however late (`owed_since`): 2026-12-28, two directors' reports were still owed to his
    # conversation the next day. One dropped is written in the log and said to the run it was for, once.
    newest = ended[-1]
    # Those hours are this computer's on (`reg.awake_since`): switched off for a day, it hands what was owed when it stopped.
    if not overdue and reg.awake_since(max(turn_end, newest.finished_at or 0.0), now=now) > Config().agent_message_expiry_hours * 3600:
        recent = [run for run in ended if (run.finished_at or 0.0) >= owed_since()]   # an older one was dropped before this computer said so
        if not recent or not _awaited(asker):
            if recent and say_undelivered(newest.run_id, [asker.run_id]):
                log.warning("the reports of %s are not handed to run %s: the newest ended %.1f h ago, an ended run is not woken for it",
                            ", ".join(run.run_id[:8] for run in ended), asker.run_id[:8], (now - (newest.finished_at or 0.0)) / 3600)
            return None
        ended = recent
    ready = max(turn_end, ended[0].finished_at or 0.0)
    if awaited and now < ready + GROUPED_SECONDS:
        return Later(at=ready + GROUPED_SECONDS)
    reports = [Report.answering(run, asker_id) for run in ended]
    # One message per ended turn and newest report's ending: every reader of the same ending queues it once, and a report that ends
    # after that turn's hand-back expired is a message of its own, the same child ending again too (11-27: 8b35f2f3's verdict met
    # 04e207c3's expired one and was refused).
    with one_read(asked.runs.values()):   # one carried while an agent of its run still works says so: what it concludes then comes too
        opens = relations.GOING_ON if any(asked.rests(run) for run in ended) else HAND_BACK_ID
    message_id = f"{opens}{turn_end:.6f}-{newest.run_id}-{newest.finished_at:.6f}"
    # One that waited in the queue past its hours (this computer off, its login shut) is queued anew for what the person waits on.
    lost = sum(item.message_id.startswith(message_id) and item.state == "failed" and item.started_at is None and (item.error or "").startswith("expired")
               for item in agent_queue.items_seen(asker.run_id))
    if 0 < lost < HAND_BACK_TRIES and _awaited(asker):
        message_id += f"-{lost}"
    delivery = messaging.deliver_message(
        asker.run_id, "\n\n".join(report.section() for report in reports), sender=newest.run_id,
        message_id=message_id, only_if_idle=not resting,
        turn=agent_queue.MessageTurn(reports=tuple(report.run_id for report in reports)),
        # Its recipient is the run these reports are owed (`owed`: an ask it made, checked when it asked), never an id the
        # sender names: not held to the newest reporter's conversation. 2026-12-20: that reporter was a role's one run,
        # started by another conversation; « belongs to a different session », and a critic's verdict beside it never came back.
        across_conversations=True,
        # One whose dispatcher cannot start stays queued and is started again (`_unstarted`), never cancelled behind its reader.
        keep_unstarted=True,
    )
    if delivery.repeated and delivery.state == "error":
        # Queued at an earlier look and ended before any turn took it (expired, cancelled): its id answers so for good and no
        # look sends it again, so its reader's conversation says it, once (`say_undelivered`).
        say_undelivered(newest.run_id, [asker.run_id])
    if delivery.state != "error":
        # Handed: its asker's own queue says its turn is coming from here on (`registry.AgentRun.report_owed_to`).
        _settled(ended, {asker.run_id} | asked.took_over.get(asker.run_id, frozenset()))
    return delivery


def _settled(runs: Sequence[reg.AgentRun], askers: Collection[str]) -> None:
    """Each of `runs` no longer owes the runs `askers` the report of the turn it ended (`registry.report_settled`): only
    the records that name one are written."""
    for run in runs:
        if not askers.isdisjoint(run.report_owed_to):
            reg.report_settled(run.run_id, askers, ended_at=run.finished_at)


#: What the message id of every hand-back opens on (`_resume`): how a queue item is read as one (`tell_undelivered`).
HAND_BACK_ID = "handback-"
#: The longest quote of a message that expired unread, in the line telling who sent it (`tell_undelivered`).
UNDELIVERED_QUOTE = 160


def _told_of(entry: agent_queue.Undelivered) -> str | None:
    """The run told that `entry` expired unread, as a lost spawn's asker is (`SpawnLine._asker_of`): the run that sent it
    while at work, else the top of its tree (its coordinator), else itself, woken for it. Never the run it was for (an ended
    run is not woken for an old message), and never the sender of a hand-back when it is not at work: its report stays in
    its record and whoever else it answers got its own copy. None: no run to tell."""
    chain = reg.ancestors(entry.sender)
    runs = [run for run_id in dict.fromkeys((entry.sender, chain[-1])) if run_id != entry.run_id and (run := reg.get_run(run_id)) is not None]
    working = next((run.run_id for run in runs if run.working()), None)
    if working is not None or not runs:
        return working
    last = runs[-1].run_id
    return None if entry.message_id.startswith(HAND_BACK_ID) and last == entry.sender else last


def _undelivered_line(entry: agent_queue.Undelivered, told: str) -> str:
    """One line saying which message, to which run, and why it was dropped."""
    to, sender = reg.get_run(entry.run_id), reg.get_run(entry.sender)
    recipient = f"{named(to.agent, to.community, to.name) if to is not None else 'a run'} (run {entry.run_id[:8]})"
    whose = "your" if told == entry.sender else f"{named(sender.agent, sender.community, sender.name) if sender is not None else 'a run'} (run {entry.sender[:8]})'s"
    sent = f"sent {datetime.fromtimestamp(entry.enqueued_at):%m-%d %H:%M}"
    if entry.message_id.startswith(HAND_BACK_ID):
        what = f"{whose} report to {recipient}, {sent}"
        after = f"The report itself stays readable: `galaius run {entry.sender[:8]}`."
    else:
        said = reg.message_for(entry.run_id, entry.message_id)
        what = f"{whose} message to {recipient}, {sent}: « {gist(relations.content(said.text) if said is not None else '', UNDELIVERED_QUOTE)} »"
        after = "Send it again if it still holds."
    if not entry.error.startswith("expired"):
        return f"Not delivered: {what}. No turn of that run could read it: {entry.error}. {after}"
    return (f"Not delivered, dropped after {(entry.expired_at - entry.enqueued_at) / 3600:.1f} h: {what}. That run had ended and nothing "
            f"started a turn of it to read it ({entry.error.split(';')[0] or 'expired'}). {after}")


def tell_undelivered() -> list[messaging.Delivery]:
    """Tell, for each message of a run that ended unread (`agent_queue.UNDELIVERED`: expired, refused, given up), the run `_told_of` names: one message
    per run told, one line per message (`_undelivered_line`). Called at the look that expired them (`EndWatch.tick`); one that
    could not be delivered stays written and is tried again at the next sweep, one with no run to tell is dropped (its expiry
    is in the log). One message id per first message told makes a look replayed tell nothing twice."""
    entries = agent_queue.undelivered(reg.shared_state_seen(agent_queue.UNDELIVERED))
    by_told: dict[str | None, list[agent_queue.Undelivered]] = {}
    for entry in entries:
        by_told.setdefault(_told_of(entry), []).append(entry)
    deliveries: list[messaging.Delivery] = []
    settled = {entry.message_id for entry in by_told.pop(None, [])}
    for told, theirs in by_told.items():
        try:
            delivery = messaging.deliver_message(
                told, "\n".join(_undelivered_line(entry, told) for entry in theirs), sender=reg.UNDELIVERED_SENDER,
                message_id=f"undelivered-{theirs[0].message_id}"[:160], turn=agent_queue.MessageTurn(fyi=True))
        except Exception:  # one run that cannot be told never stops the others; tried again at the next sweep
            log.exception("telling run %s of its message that expired unread failed", told[:8])
            continue
        deliveries.append(delivery)
        if delivery.state != "error":
            settled |= {entry.message_id for entry in theirs}
        else:
            log.warning("run %s not told of its message that expired unread: %s", told[:8], delivery.text)
    if settled:
        with reg.shared_state(agent_queue.UNDELIVERED) as (raw, write, _keep):
            write(json.dumps([entry.model_dump() for entry in agent_queue.undelivered(raw) if entry.message_id not in settled]).encode())
    return deliveries


#: Where the hand-back watcher keeps when it last looked (`EndWatch`), across its restarts.
_LOOKED = "handback-looked"


def _last_look() -> float:
    """When the previous watcher on this computer last looked; else now, kept as this watcher's first look: none ever did
    here, or its note is not a past time (kept aside as evidence). 2026-11-12: the machine service re-exec'd into a new
    runtime at 14:58 and its new watcher first looked at 15:03, from then on: a child that ended at 14:59 and its parent
    that ended a second before were never seen, and the parent waited 1 h 53 min for a report that had come back."""
    now = time.time()
    with reg.shared_state(_LOOKED) as (raw, write, keep):
        try:
            at = float(raw) if raw else math.nan
        except ValueError:
            at = math.nan
        if math.isfinite(at) and at <= now:
            return at
        if raw:
            keep()
        write(repr(now).encode())
        return now


#: The pause before a failed hand-back's next try: doubled at each, so a bug raising every time is met a few times an hour, not at every look
#: (2026-11-22: ~200 identical tracebacks an hour per run for a day).
HAND_BACK_FIRST_PAUSE = 30.0
HAND_BACK_LAST_PAUSE = 3600.0
#: Tries before a hand-back is given up (logged once more, then left to `registry` / the person: the run's report stays readable).
HAND_BACK_TRIES = 8


class HandBackFailure(BaseModel):
    """One ended run's hand-back that raised: how many times, and when it is tried again."""

    tries: int = 1
    next_at: float

    @classmethod
    def after(cls, before: "HandBackFailure | None", now: float) -> "HandBackFailure":
        tries = before.tries + 1 if before is not None else 1
        return cls(tries=tries, next_at=now + min(HAND_BACK_FIRST_PAUSE * 2 ** (tries - 1), HAND_BACK_LAST_PAUSE))

    @classmethod
    def until(cls, before: "HandBackFailure | None", reopens: float) -> "HandBackFailure":
        """Waiting for its reader's login to take turns again at `reopens`: tried then, and no try counted for the wait."""
        return cls(tries=before.tries if before is not None else 0, next_at=reopens)


def _reopens_at(run_id: str, now: float) -> float | None:
    """When the login run `run_id` resumes on takes a turn again (`quota.shut`: its usage window, its model's block); None
    when nothing holds it at `now`, or no instant brings it back (a lost login: a sign-in does)."""
    run = reg.get_run(run_id)
    held = quota.shut(run.provider, run.model, subscription=run.subscription_id, now=now) if run is not None else None
    return held.until if held is not None and held.until is not None and held.until > now else None


#: Where the hand-backs to try again and those gathering their reports are kept for the watcher after this one (`_Waiting`).
_WAITING = "handback-waiting"


class _Waiting(BaseModel):
    """What a watcher still has to do for runs that ended before its last look (`EndWatch.failed`, `EndWatch.grouping`, `EndWatch.closing`,
    `EndWatch.unstarted`), kept beside that look: a watcher waiting hours for a login to reopen keeps its look all the same, and a restart loses none."""

    failed: dict[str, HandBackFailure] = Field(default_factory=dict)
    grouping: dict[str, float] = Field(default_factory=dict)
    closing: frozenset[str] = frozenset()
    unstarted: dict[str, str] = Field(default_factory=dict)

    @classmethod
    def kept(cls) -> Self:
        raw = reg.shared_state_seen(_WAITING)
        try:
            return cls.model_validate_json(raw) if raw else cls()
        except ValueError:
            return cls()


#: From when this computer hands every report still owed to a conversation the person talks to (`owed_since`). Its name is that of
#: the one hand-back of owed reports earlier versions made: what ended before that one was its own to hand.
_OWED_SINCE = "handback-owed-handed"
#: How far back a computer that never kept one starts.
OWED_HOURS = 24.0


def owed_since() -> float:
    """From when a report still owed to a conversation the person talks to is handed however late (`EndWatch.left_owed`, `_resume`),
    written once: `OWED_HOURS` before this computer's first look, so taking this up never hands weeks of old reports."""
    raw = reg.shared_state_seen(_OWED_SINCE)
    if not raw:
        with reg.shared_state(_OWED_SINCE) as (raw, write, _keep):
            if not raw:
                raw = repr(time.time() - OWED_HOURS * 3600).encode()
                write(raw)
    return max(float(raw), relations.handback_since())


def _awaited(run: reg.AgentRun) -> bool:
    """The person waits on what `run` reads next: it is a conversation they talk to (a root run of a coordinator role,
    `TurnReviews.coordinators`), or it still owes its report to one, itself or through the runs above it."""
    coordinators, seen, todo = Config().agent_turn_reviews.coordinators, set[str](), [run]
    while todo:
        if (current := todo.pop()).run_id in seen:
            continue
        seen.add(current.run_id)
        if current.parent_run_id is None and current.agent in coordinators:
            return True
        todo.extend(above for asker in owed(current) if (above := reg.get_run(live(asker))) is not None)
    return False


def say_undelivered(child_id: str, asker_ids: Sequence[str]) -> list[str]:
    """One line in the conversation of each run of `asker_ids`, said once per ending of run `child_id`: its report could not
    be handed to it, and what brings it (the person's next word there ends a turn, whose end hands every report still owed).
    No turn of that run is started for it: a line of its transcript alone (`registry.UNDELIVERED_SENDER`). The runs it was said
    to, those told before left out."""
    child, told = reg.get_run(child_id), list[str]()
    if child is None:
        return told
    who = named(child.agent, child.community, child.name)
    for asker_id in dict.fromkeys(asker_ids):
        event_id = f"{HAND_BACK_ID}undelivered-{child_id}-{child.finished_at or 0.0:.6f}"
        if reg.get_run(asker_id) is None or reg.message_for(asker_id, event_id) is not None:
            continue
        reg.record_message_event(from_run=reg.UNDELIVERED_SENDER, to_run=asker_id, event_id=event_id, fyi=True,
                                 text=f"Le rapport de {who} n'a pas pu être remis à cette conversation. Votre prochain message ici le fera remettre.")
        told.append(asker_id)
    return told


class EndWatch(BaseModel):
    """The runs that ended between two looks: left the live set, or recorded an end since the last look (a run that
    started and ended between looks, or one settled late with its observed end)."""

    live: frozenset[str] = Field(default_factory=lambda: frozenset(run.run_id for run in reg.running_runs()))
    #: Its last look: the previous watcher's on this computer at start (`_last_look`), so the runs that ended while none
    #: watched (a restart, an upgrade) end on its first look.
    looked: float = Field(default_factory=_last_look)
    #: Ended runs a cut stopped that resume by themselves (`registry.self_resuming`): their launcher was not woken with the
    #: cut (`_resume`). Each ends again here once that no longer holds and nothing resumed it (cut again by the same cause
    #: right after its resume). Read from the store at start, every run a cut ended (`registry.recently_cut`): one that
    #: stopped coming back while this watcher was down ends on its first look (a report already carried is never carried twice).
    held: frozenset[str] = Field(default_factory=lambda: frozenset(run.run_id for run in reg.recently_cut() if run.askers))
    #: Ended runs whose hand-back raised or was refused, each with its tries and when the next one is due (`tick`); kept with
    #: the look for the watcher after this one (`_Waiting`).
    failed: dict[str, "HandBackFailure"] = Field(default_factory=lambda: _Waiting.kept().failed)
    #: Ended runs whose hand-back gathers the reports arriving with its first one (`Later`), each with when it goes; kept
    #: with the look too.
    grouping: dict[str, float] = Field(default_factory=lambda: _Waiting.kept().grouping)
    #: When the reports still owed to the person's own conversations were last looked for (`left_owed`): at this watcher's first
    #: look, then every `QUEUES_SWEPT_SECONDS`.
    owed_tried: float = 0.0
    #: The spawn line's own look (`SpawnLine.revive`, `report_lost`) raised at the last look: said once, not at every look.
    line_failed: bool = False
    queues_failed: bool = False
    #: When the queues were last swept for a message no dispatcher holds (`agent_queue.revive_orphans`): reading every queue file costs
    #: seconds at 5,000 runs, so once at the first look (a boot) and then every `QUEUES_SWEPT_SECONDS`, never at each look.
    queues_swept: float = 0.0
    #: The dispatcher that was gone at the last sweep (`agent_queue.lost_hub`): another one gone has them swept at the next look, as
    #: every run of the computer waited on it.
    lost_hub: str | None = None
    #: The ended runs whose record named, as this look read it, runs their report is still owed (`AgentRun.report_owed_to`):
    #: each with that ending and those runs, settled once the look's hand-backs were tried (`_settle_owed`).
    owing: dict[str, tuple[float, tuple[str, ...]]] = Field(default_factory=dict)
    #: Of `owing`, those whose own turn's queue item was still open as this look read it: the record says the turn ended, its
    #: dispatcher closes the item a moment later, and until then the report is not ready to hand (`_pending`). Each keeps
    #: its names (`_settle_owed`) and is looked at again at the next look. Before, a look landing in between
    #: dropped the name and nothing looked again until another end.
    closing: frozenset[str] = Field(default_factory=lambda: _Waiting.kept().closing)
    #: The agents with no record yet as the last look read them (`overflow.without_record`), each with the run that asked
    #: it. One gone since with no record never started (it failed in line, or was withdrawn): the run that asked it waits
    #: on it no more, which is an end for the runs that run answers (`_resume` held its words while it waited); kept with
    #: the look too.
    unstarted: dict[str, str] = Field(default_factory=lambda: _Waiting.kept().unstarted)
    #: The runs this look found waiting on such an agent no more (`unstarted`): their words may be older than a queued
    #: message waits (the line held their agent for hours), and are handed all the same (`hand_back(overdue=True)`).
    released: frozenset[str] = frozenset()

    def model_post_init(self, _context) -> None:
        relations.handback_since()   # from its first look on, a report its asker was at work for is carried (`_resume`)

    def ended(self) -> list[str]:
        # The records before the live set: a run read ended here has left that set by then, so its end is this look's or an
        # earlier one's, never a later one's (`_settle_owed` drops what this look settled, nothing a later look still owes).
        unstarted = {entry.ref: asker for asker, entries in overflow.without_record().items() for entry in entries}
        now, records = time.time(), reg._stored_records()
        live = frozenset(run.run_id for run in reg.running_runs())
        self.released = frozenset(asker for spawn, asker in self.unstarted.items() if spawn not in unstarted and reg.get_run(spawn) is None) - live
        self.unstarted = unstarted
        named, self.owing = self.owing, {run.run_id: (run.finished_at, run.report_owed_to) for run in records if run.report_owed_to and run.finished_at is not None}
        # An ending the last look did not read as owed, whatever its time: another process may write it seconds after the moment it
        # gives. A look falling between the two missed it, and the next one dropped its names untried: the report reached nobody.
        late = {run_id for run_id, (ended_at, _) in self.owing.items() if named.get(run_id, (None,))[0] != ended_at} - self.failed.keys() - self.grouping.keys()
        recorded = {run.run_id for run in records
                    if run.finished_at is not None and self.looked <= run.finished_at <= now and run.askers}
        again = self.closing & self.owing.keys()   # one whose record names no one any more was handed or works again
        self.closing = frozenset(run_id for run_id in self.owing if run_id not in live
                                 and any(item.state == "running" for item in agent_queue.items_seen(run_id)))
        fresh = (self.live - live) | (recorded - live) | ((again | late) - live) | self.released
        cut = frozenset(run_id for run_id in (self.held | fresh) - live if (run := reg.get_run(run_id)) is not None and reg.self_resuming(run, now=now))
        ended = sorted(fresh | (self.held - live - cut))
        self.live, self.looked, self.held = live, now, cut
        return ended

    def left_owed(self, now: float) -> list[str]:
        """Every `QUEUES_SWEPT_SECONDS`, whatever a look missed: the runs whose report the person still waits on (`Asked.left_owed`,
        from `owed_since` on), but for those waiting for their next try or gathering their reports already. 2026-12-29:
        a person's conversation said it had things to do, then just stopped: it had
        been owed two directors' reports since the day before, and nothing looked again. One handed is owed no more, so
        nothing is said twice."""
        if now - self.owed_tried < QUEUES_SWEPT_SECONDS:
            return []
        self.owed_tried = now
        try:
            asked = Asked.now()
            with one_read(asked.runs.values()):
                left = asked.left_owed(Config().agent_turn_reviews.coordinators, owed_since())
        except Exception:  # never stops the look's own hand-backs
            log.exception("reading the reports still owed to the person's conversations failed")
            return []
        return [run_id for run_id in left if run_id not in self.failed and run_id not in self.grouping]

    def _try_again(self, run_id: str, now: float, *, why: str, raised: BaseException | None = None, askers: Sequence[str] = ()) -> None:
        """Run `run_id`'s hand-back raised or was refused (`why`; to the runs `askers`): tried again after a growing pause
        (`HandBackFailure`), said at its first failure. While the login of a run of `askers` takes no turn (`_reopens_at`), it
        waits for that reopening, however long, and counts no try. Given up after `HAND_BACK_TRIES`: said in the log and in
        the conversation of each of `askers` (`say_undelivered`), never dropped without a word."""
        before = self.failed.get(run_id)
        reopens = max((at for asker in askers if (at := _reopens_at(asker, now)) is not None), default=None)
        failure = HandBackFailure.until(before, reopens) if reopens is not None else HandBackFailure.after(before, now)
        if before is None:
            log.error("handing back the reports of run %s failed; tried again with growing pauses: %s", run_id[:8], why, exc_info=raised)
        if failure.tries >= HAND_BACK_TRIES:
            log.error("handing back the reports of run %s failed %d times (%s): given up", run_id[:8], failure.tries, why)
            self.failed.pop(run_id, None)
            try:
                child = reg.get_run(run_id)
                say_undelivered(run_id, list(askers) or ([live(asker) for asker in owed(child)] if child is not None else []))
            except Exception:  # the log holds it then
                log.exception("telling the conversations run %s reports to that its report was not handed failed", run_id[:8])
        else:
            self.failed[run_id] = failure

    def _settle_owed(self) -> None:
        """Once this look's hand-backs were tried: a report a record says is owed (`owing`) stays so only to a run whose own
        turn is under way or queued (its end is a later look's, which hands it) or while its hand-back gathers the reports
        arriving with it (`grouping`). Every other one this look settled: queued (handed, `_resume` dropped it), not owed
        after all, or refused and tried again later; so no record keeps naming a run no turn is coming for. One whose own
        turn's item was still closing (`closing`) was not ready to hand at this look: its names stay for the next one."""
        def turn_to_end(asker: str) -> bool:
            return asker in self.live or asker in self.grouping or any(item.state in agent_queue.ACTIVE for item in agent_queue.items_seen(asker))
        for run_id, (ended_at, askers) in self.owing.items():
            try:
                if run_id in self.closing:
                    continue
                # Read as cut after its end was written (set aside for a place, its stream's own word): it comes back by
                # itself, so no report is coming from this end, a hand-back still gathering included.
                if (ended := reg.get_run(run_id)) is not None and reg.self_resuming(ended):
                    reg.report_settled(run_id, askers, ended_at=ended_at)
                elif run_id not in self.grouping and (settled := [asker for asker in askers if not turn_to_end(asker)]):
                    reg.report_settled(run_id, settled, ended_at=ended_at)
            except Exception:  # one record held or unreadable never stops the look; the next one settles it
                log.exception("settling the report run %s was said to owe failed", run_id[:8])

    def tick(self) -> list[messaging.Delivery]:
        """`hand_back` for every run that ended since the last look, each whose hand-back raised or was refused at an earlier
        look (`failed`) and each whose hand-back gathered its reports long enough (`grouping`); the deliveries it queued. The
        look is kept for the next watcher once its hand-backs were tried, with those still to try (`_Waiting`): tester
        c7160575, a look kept before its hand-backs lost their endings for good to a re-exec or one raising between the
        two. A look replayed queues nothing twice (one message per ended turn, `_resume`)."""
        deliveries: list[messaging.Delivery] = []
        now = time.time()
        reg.looked_awake(now)   # before anything a wait decides is read: what this computer's time off is not counted against
        left = self.left_owed(now)
        due = {run_id for run_id, failure in self.failed.items() if failure.next_at <= now} | {run_id for run_id, at in self.grouping.items() if at <= now}
        for run_id in dict.fromkeys((*left, *sorted(set(self.ended()) | due))):
            self.grouping.pop(run_id, None)
            try:
                handed = hand_back(run_id, overdue=run_id in self.failed or run_id in self.released)
            except Exception as error:  # noqa: BLE001 — logged with its traceback by `_try_again`; one unreadable record never stops the others
                self._try_again(run_id, now, why=f"{type(error).__name__}: {error}", raised=error)
                continue
            deliveries.extend(handed)
            if (again := getattr(handed, "again_at", None)) is not None:
                self.grouping[run_id] = again
            # One this computer refused (state `error`) carried nothing, and no later look asks it again by itself: tried again
            # as one that raised. 2026-12-18..20: 44 of 89 hand-backs ended « error », their reason never written.
            if refused := [delivery for delivery in handed if delivery.state == "error"]:
                self._try_again(run_id, now, why="; ".join(f"to {delivery.run_id[:8]}: {delivery.text}" for delivery in refused),
                                askers=[delivery.run_id for delivery in refused])
            else:
                self.failed.pop(run_id, None)
        self._settle_owed()
        try:   # a spawn in line whose holder went away is held again; one that could not be is told to the run that asked it (`SpawnLine`)
            line = SpawnLine.here()
            line.revive()
            line.let_through()   # a start paused for usage goes on once a login of it answers, never kept to the hour it was told
            overflow.revive()   # a run placed on another PC whose follower went away is followed again
            deliveries.extend(line.report_lost())
            deliveries.extend(line.report_slow())
            line.tell_held()   # his cards, on his conversations: no agent's turn carries them
            held_card.tell_refused()
            self.line_failed = False
        except Exception:  # never stops the look's own hand-backs; tried again at the next look, reported once while it keeps failing
            if not self.line_failed:
                log.exception("holding or reporting the spawns in line failed; tried again at every look, reported once")
            self.line_failed = True
        try:   # a message pending in a queue whose dispatcher a power-off took is handed to one again (`agent_queue.revive_orphans`)
            lost = agent_queue.lost_hub()
            if now - self.queues_swept >= QUEUES_SWEPT_SECONDS or lost not in (None, self.lost_hub):
                expired: set[str] = set()
                agent_queue.revive_orphans(expired=expired)
                self.held |= expired   # read again at the next look: its askers no longer wait on the message that expired
                deliveries.extend(tell_undelivered())   # who sent each is told it was dropped, at the look that dropped it
                self.queues_swept, self.lost_hub = now, lost   # after it went through: one that raised is tried again at every look, as said below
            self.queues_failed = False
        except Exception:
            if not self.queues_failed:
                log.exception("handing the waiting messages to a dispatcher failed; tried again at every look, reported once while it keeps failing")
            self.queues_failed = True
        # What still waits first, then the look: a watcher ending between the two replays that look, and queues nothing twice.
        waiting = _Waiting(failed=self.failed, grouping=self.grouping, closing=self.closing, unstarted=self.unstarted).model_dump_json().encode()
        with reg.shared_state(_WAITING) as (raw, write, _keep):
            if raw != waiting:
                write(waiting)
        with reg.shared_state(_LOOKED) as (_raw, write, _keep):
            write(repr(self.looked).encode())
        return deliveries


class SilenceWatch(BaseModel):
    """Each run on a turn whose vendor wrote nothing for `Config.silent_seconds` (`silent_command_seconds` while its last
    word is a command it started, a build or a test suite), named once to the run that asked it — its launcher, else the
    first run it works for — while that run is at work: one message per asking run per look, every silent run it asked in
    it, from the watch (`reg.SILENCE_SENDER`), never from the silent run. An asking run not at work is never woken for it
    (its own turn reads « silent N min », `Waited.still_at_work`); it is told once it works again. A silence is the run and
    its last write: told once (`told`, kept beside the runs, so a restarted watch never tells it again); a new write starts
    a new one. A run nobody asked (the person's own) has no run to tell here."""

    @staticmethod
    def told_path() -> Path:
        return UserPaths.agents() / "silences-told.json"

    def tick(self, config: Config) -> list[messaging.Delivery]:
        now, told = time.time(), self._told()
        silent: dict[str, list[tuple[str, str]]] = {}
        standing: set[str] = set()
        for run in reg.running_runs():
            said, asker = reg.vendor_said_at(run), run.parent_run_id or next(iter(run.asked_by), None)
            if run.status != "running" or said is None or now - said < config.silent_seconds or asker in (None, run.run_id):
                continue
            silence = f"{run.run_id}-{said:.0f}"
            standing.add(silence)
            if silence in told or (asking := reg.get_run(asker)) is None or not asking.working():
                continue
            # Its own last word, never a message another run sent it meanwhile (one sent during a long command hid it).
            last = next((event for event in reversed(reg.events_from(run.run_id, max(0, reg.raw_line_count(run.run_id) - 50))) if event.kind != "message"), None)
            if last is not None and last.kind == "tool" and now - said < config.silent_command_seconds:
                continue  # it runs one command it started: a long build is not silence
            silent.setdefault(asker, []).append((silence, f"- {run.run_id} ({named(run.agent, run.community, run.name)}): nothing written for {int((now - said) // 60)} min "
                                                         f"while at work; last event {last.kind if last else 'none'} at {datetime.fromtimestamp(said, UTC):%H:%M} UTC. "
                                                         f"Look: galaius agents events {run.run_id}"))
        deliveries = []
        for asker, found in silent.items():
            delivery = messaging.deliver_message(asker, "Silent at work, among the runs you asked:\n" + "\n".join(line for _, line in found),
                                                 sender=reg.SILENCE_SENDER, message_id=f"silent-{asker}-{now:.0f}", turn=agent_queue.MessageTurn(fyi=True))
            deliveries.append(delivery)
            if delivery.state != "error":
                told |= {silence for silence, _ in found}
        PRIVATE_FILES.write_text(self.told_path(), json.dumps(sorted(told & standing)))  # an ended or spoken-again silence is forgotten
        return deliveries

    def _told(self) -> set[str]:
        try:
            return set(json.loads(PRIVATE_FILES.read_text(self.told_path())))
        except (OSError, ValueError):
            return set()


def collected(asker: str | None, reports: Sequence[Report]) -> None:
    """Record each ended report in `reports` as carried to run `asker`, the run that read it inline (`agents wait`, a send
    waiting on its reply), as a hand-back records the reports it carries: the ask it answered is answered (`owed`), its
    next turn hands back nothing to `asker` (2026-10-17: a reviewer whose verdict was read through `agents wait` woke
    that reader again when it ended its next round). Once per ended turn, however often it is read."""
    if asker is None or reg.get_run(asker) is None:
        return
    for report in reports:
        if report.pending or (run := reg.get_run(report.run_id)) is None or run.finished_at is None:
            continue
        message_id = f"{relations.COLLECTED}{run.run_id}-{run.finished_at:.6f}"
        if reg.message_for(asker, message_id) is None:
            reg.record_message_event(from_run=run.run_id, to_run=asker, text=report.section(), event_id=message_id,
                                     reports=(run.run_id,), fyi=True)
        _settled([run], {asker})   # read: no turn of `asker` is coming for it


def read_inline(run_id: str, shown: Sequence[AgentEvent]) -> str:
    """What the run asking from this process (`messaging.asking_run`) reads after `shown`, run `run_id`'s events (each cut
    short), when they hold its ending and it owes that run its report: the whole report, as a hand-back carries it, then
    counted as read (`collected`), never handed back to it again. "" otherwise."""
    run = reg.get_run(run_id)
    asker = messaging.asking_run()
    if (run is None or asker is None or run.finished_at is None or _pending(run)
            or not any(event.kind in ("done", "error") for event in shown) or live(asker) not in {live(other) for other in owed(run)}):
        return ""
    report = Report.of(run)
    collected(asker, [report])
    return report.section(limit=None)


class Waited(BaseModel):
    """What `wait` saw: each run's report, and the message that cut the wait short (None: all ended, or the timeout)."""

    reports: list[Report]
    message: agent_queue.QueueItem | None = None

    def still_at_work(self) -> list[str]:
        """Each pending run's id, with how long it has written nothing once that passes `Config.silent_seconds`."""
        silent = Config().silent_seconds
        return [report.run_id + (f" (silent {report.silent_for / 60:.0f} min)" if (report.silent_for or 0) >= silent else "")
                for report in self.reports if report.pending]


class FrontWait(BaseModel):
    """What the native front (`rust/front`) hands the `agents wait` it turns into, in `Handoff.front_wait`, once its own
    waiting ends: the timeout that was asked (`--timeout` is then what is left of it), and whether it gave the asking
    run's place back, which this wait then ends as its own (`wait(stepped_aside=True)`)."""

    model_config = ConfigDict(frozen=True)

    timeout: float
    stepped_aside: bool

    @classmethod
    def taken(cls) -> Self | None:
        """What this process was handed; None for a wait no front began."""
        said = Addressed.get(Handoff.front_wait)
        return None if said is None else cls.model_validate_json(said)


def wait(run_ids: Sequence[str], *, timeout: float, interval: float = PLACE_RULES.wait_interval_seconds, asker: str | None = None,
         stepped_aside: bool = False) -> Waited:
    """Each run's report once none of them is pending, or at `timeout` with the pending ones marked; for a run whose brief
    was relaunched on another model (`registry.relaunch_owed`), the run that took it (`live`). A short id is resolved;
    a run still waiting in this computer's line (`SpawnLine`) is pending; an id naming no run is refused (`LookupError`).
    A message `asker` (the run waiting, `GALAIUS_RUN_ID`) reads at its next step (`agent_queue.next_step_read`) ends the
    wait at once, never after a 10-minute wait (2026-10-16: the owner's words reached the coordinator 9.4 min late); one
    it reads only once its turn ends leaves the wait running. While one is pending, `asker`'s place on this computer is
    free for the line; it counts again as soon as the wait returns (`SpawnLine.aside`). `stepped_aside`: that place was
    given back already, by the front this wait began in (`FrontWait`)."""
    line = SpawnLine.here()
    waiting = reg.get_run(asker) if asker is not None else None
    deadline = time.monotonic() + timeout
    with ExitStack() as aside:
        if stepped_aside and asker is not None:
            aside.enter_context(line.leaving(asker))
        while True:
            reports: list[Report] = []
            for asked in run_ids:
                if (run := reg.get_run(reg.resolve_run_id(asked) or asked)) is not None and run.relaunched_at is not None \
                        and (taken := live(run.run_id)) != run.run_id \
                        and ((started := reg.get_run(taken)) is not None or line.describe(taken) is not None):
                    # Its brief relaunched on another model: that run's report, or it waits in line.
                    reports.append(Report.of(started) if started is not None else
                                   Report(run_id=taken, agent=run.agent, status="queued", pending=True))
                elif run is not None:
                    reports.append(Report.of(run))
                elif line.describe(asked) is not None:
                    reports.append(Report(run_id=asked, agent=None, status="queued", pending=True))
                else:
                    raise LookupError(f"no agent run {asked!r}")
            if not any(report.pending for report in reports) or time.monotonic() >= deadline:
                collected(asker, reports)
                return Waited(reports=reports)
            if waiting is not None and (message := agent_queue.next_step_read(waiting)) is not None:
                collected(asker, reports)
                return Waited(reports=reports, message=message)
            if not stepped_aside:
                aside.enter_context(line.aside(asker, waits_on=[report.run_id for report in reports if report.pending]))
                stepped_aside = True
            time.sleep(interval)
