"""The reviews a coordinator's answer to the person gets, asked by the runtime, never left to the coordinator's memory
(`Config.agent_turn_reviews`; 2026-10-21: reflection and the frustration analysis lived only as prompt text and were
skipped on nearly every turn).

Once a root run of a coordinator role has ended the turns that answered the person (his messages, or his words that
started it, to it or to a run it took over from), its agents back too, each review whose signal his message carries (`TurnReview.signal`; none: every
answer) asks an instance of its role in the conversation about those turns (`galaius agents spawn`, which continues the
instance already there). The ask is answered at once on the coordinator's side, so the report wakes no one: the rows it
says this answer still owes are on the coordinator's card on the first turn it starts after (`relations.card`). The
rows naming a durable change (a prompt, a hook, code) go to the prompts' owner role in the same conversation. Each ask
and each forward is written down before it is made (`turn_review_marks`): a watcher started again never asks twice, and
never asks about turns that ended before it.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import time
from collections.abc import Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field

from galaius.agents.turns import handback
from galaius.agents.catalog import relations
from galaius.agents.turns import review_marks as turn_review_marks
from galaius.agents import registry as reg
from galaius.agents.catalog.relations import report_of, report_section
from galaius.agents.turns.review_marks import Marks
from galaius.account.caller import RUN_VARIABLES
from galaius.config.settings import TurnReview, TurnReviews
from galaius.machine.peer import overflow

log = logging.getLogger(__name__)

#: What the coordinator reads where the review's report would have come back (`Ask.answered`).
ANSWERED = ("{role} {run} was asked about your answer to the person by the runtime: its open rows reach your next turn "
            "(never a report waking you).")
#: How long one ask may take to be handed over (`galaius agents spawn` returns once its run is in line).
ASK_SECONDS = 120
#: How much of each thing the person said a review is handed; the rest is in the transcript it is pointed to.
QUOTED_CHARS = 2000


class Ask(BaseModel):
    """One `galaius agents spawn` of `role` under coordinator run `parent` with `task`, made on the coordinator's behalf
    (the instance of its conversation continued when one is there), its answer never handed back to wake it."""

    model_config = ConfigDict(frozen=True)

    role: str
    parent: str
    cwd: str
    task: str

    def argv(self) -> list[str]:
        return reg.participant_argv("galaius", "agents", "spawn", "--agent", self.role, "--name", self.role,
                                    "--parent-run-id", self.parent, "--cwd", self.cwd, "--title=",   # the runtime's own ask: no caller wrote it a title
                                    f"--task={self.task}")  # one argument: a task beginning with a dash stays a task

    def make(self) -> str | None:
        """Ask it; the run that took it (the spawn's last line), at work or waiting for a place, None when the spawn refused
        (logged). The mark that keeps its report from waking anyone (`relations._asked_by_runtime`) is written here."""
        environment = {**os.environ, **dict.fromkeys(RUN_VARIABLES, self.parent)}
        try:
            done = subprocess.run(self.argv(), cwd=self.cwd, capture_output=True, text=True, timeout=ASK_SECONDS,
                                  env=reg.participant_environment(environment), check=False)
        except subprocess.TimeoutExpired:
            log.warning("could not ask %s for %s: no answer in %s s", self.role, self.parent[:8], ASK_SECONDS)
            return None
        said = (done.stdout or "").strip().splitlines()
        if done.returncode != 0 or not said or not relations.exists(said[-1]):
            log.warning("could not ask %s for %s: %s", self.role, self.parent[:8], (done.stderr or done.stdout).strip()[-400:])
            return None
        turn_review_marks.update(lambda stored: stored.with_(Marks(asked={said[-1]: time.time()})))
        self.answered(said[-1])
        return said[-1]

    def answered(self, run_id: str) -> None:
        """Its ask answered at once on the coordinator's side (`relations._reported`): the run's report is read where the
        coordinator stands on its next turn (`relations.card`), so ending it hands nothing back and wakes nobody."""
        reg.record_message_event(from_run=run_id, to_run=self.parent, text=ANSWERED.format(role=self.role, run=run_id[:8]),
                                 reports=(run_id,), fyi=True)


class Said(BaseModel):
    """One thing the person said to a coordinator run: a message, or the words that started it."""

    model_config = ConfigDict(frozen=True)

    at: float
    text: str


class TurnReviewWatch(BaseModel):
    """The coordinators' answers and the reviews' reports that ended between two looks (`tick`)."""

    started: float = Field(default_factory=time.time)

    def tick(self, reviews: TurnReviews) -> list[Ask]:
        """Ask each review owed by every coordinator's answer to the person that ended, and forward every review's
        durable rows; the asks made (each failure logged, never retried: its mark is written first)."""
        if not reviews.enabled:
            return []
        unstarted = overflow.without_record()   # before the records: an agent leaves the line once its record is written
        records = reg._stored_records()
        marks = turn_review_marks.read()
        before = marks.model_copy(deep=True)
        with relations.one_read(records):   # each successor's chain was read from disk: 2,272 records a look, 2.2 s of CPU a minute (2026-12-23)
            asks = [*self._answers(records, reviews, marks, unstarted), *self._durable(records, reviews, marks)]
        if marks != before:
            turn_review_marks.update(lambda stored: stored.with_(marks))   # merged with a look made meanwhile
        for ask in asks:
            ask.make()
        return asks

    def _answers(self, records: Sequence[reg.AgentRun], reviews: TurnReviews, marks: Marks,
                 unstarted: Mapping[str, tuple[overflow.Unstarted, ...]] | None = None) -> list[Ask]:
        """Per root coordinator run settled since its mark (agents back), one ask of each review whose signal what the
        person said in those turns carries; each mark moves to that end. A run another took over from is reviewed with that
        one: the answer he reads last is there, and what he said to either is looked at once."""
        asks, asked = [], handback.Asked.of(records, unstarted)
        on_record = {run.run_id for run in records}
        replaced = {run.run_id: run.taken_by for run in records if run.taken_by and (run.taken_by in on_record or reg.in_line(run.taken_by))}
        for run in records:
            if (run.agent not in reviews.coordinators or run.parent_run_id is not None or run.finished_at is None
                    or run.run_id in replaced):
                continue
            owed = [review for review in reviews.reviews if marks.reviewed.get(Marks.key(review.role, run.run_id), self.started) < run.finished_at]
            if not owed or not _settled(run, asked):
                continue
            before = _took_over(run, records, replaced)
            everything = _said(run, before)
            for review in owed:
                key = Marks.key(review.role, run.run_id)
                since = max([self.started, *(marks.reviewed.get(Marks.key(review.role, link.run_id), 0.0) for link in (run, *before))])
                marks.reviewed[key] = run.finished_at
                earlier = [said.text for said in everything if said.at <= since]
                called = [(words, signal) for words in everything if words.at > since
                          and (signal := _calls(review, words.text, [*earlier, *(said.text for said in everything if since < said.at < words.at)])) is not None]
                if called:
                    words, signal = called[0]
                    told = [said for said in everything if said.at >= words.at]
                    asks.append(Ask(role=review.role, parent=run.run_id, cwd=run.cwd or ".", task=brief(run, told, before, review, signal, reviews)))
        return asks

    def _durable(self, records: Sequence[reg.AgentRun], reviews: TurnReviews, marks: Marks) -> list[Ask]:
        """One ask of the prompts' owner per review run the runtime asked whose turn ended since its mark with durable
        rows in its report; its mark moves to that end."""
        asks = []
        for run in records:
            if (run.run_id not in marks.asked or run.finished_at is None or run.finished_at <= marks.forwarded.get(run.run_id, self.started)
                    or reviews.of(run.agent) is None or not run.parent_run_id or handback._pending(run)
                    or (coordinator := reg.get_run(run.parent_run_id)) is None):
                continue
            marks.forwarded[run.run_id] = run.finished_at
            if rows := report_section(report_of(run.run_id), "DURABLE CHANGE"):
                asks.append(Ask(role=reviews.librarian, parent=coordinator.run_id, cwd=coordinator.cwd or ".",
                                task=f"Durable changes {run.agent} {run.run_id[:8]} found in coordinator {coordinator.run_id[:8]}'s answer "
                                     f"to the person. Make each one, generic, never fitted to the one case:\n\n{rows}"))
        return asks


def _took_over(run: reg.AgentRun, records: Sequence[reg.AgentRun], replaced: Mapping[str, str]) -> list[reg.AgentRun]:
    """The runs `run` took over from, at any distance, `replaced` naming the run each was replaced by."""
    found: dict[str, reg.AgentRun] = {}
    ids = {run.run_id}
    while more := [other for other in records if replaced.get(other.run_id) in ids and other.run_id not in found and other.run_id != run.run_id]:
        found |= {other.run_id: other for other in more}
        ids = {other.run_id for other in more}
    return list(found.values())


def _said(run: reg.AgentRun, before: Sequence[reg.AgentRun]) -> list[Said]:
    """What the person said to `run`, to those it took over from (`before`), and to each run whose work one of them
    continues (`relations.lineage`), up to the end of its last turn, oldest first: his messages (never the runtime's
    resume), and the words that started a run when they did (`_launched_by_person`)."""
    until = run.finished_at or 0.0
    said = []
    links = {link.run_id: link for one in (run, *before) for link in relations.lineage(one)}
    for link in links.values():
        said += [Said(at=event.at, text=his) for event in reg.read_messages(link.run_id)
                 if event.from_run == reg.PERSON_SENDER and event.to_run == link.run_id and event.at <= until and event.text != reg.RESUME_BRIEF
                 and (his := event.his_words) is not None]
        if _launched_by_person(link) and (link.started_at or 0.0) <= until:
            said.append(Said(at=link.started_at or 0.0, text=link.own_task))
    return sorted(said, key=lambda words: words.at)


def _calls(review: TurnReview, text: str, earlier: Sequence[str]) -> str | None:
    """What in `text` calls for `review` ("" when it asks after every answer), `earlier` being what the person said before
    it in the conversation; None when nothing does."""
    return "" if review.signal is None else review.signal.matched(text, earlier)


def _settled(run: reg.AgentRun, asked: handback.Asked) -> bool:
    """Whether `run` ended its turn with nothing waiting for it, every agent it waits on back, started or not and however
    far below (`handback.Asked.coming`), and their reports handed back to it (`handback.owes_reports`): the answer reviewed is the one the person reads last, never the « not yet »
    before the hand-back, and a review asked while that hand-back is still to come holds it (2026-11-07)."""
    return run.status in handback._ENDED_ITS_TURN and not asked.coming(run) and not handback.owes_reports(run.run_id, asked)


def _launched_by_person(run: reg.AgentRun) -> bool:
    """Whether the person's words started `run`: a root run no other run asked or handed its asks to, whose start the web
    said he wrote (`AgentRun.own_task`). 2026-12-21: a successor's brief and a rewrite asked as a workflow step were each
    reviewed as his message, and a coordinator acted on one he never wrote."""
    return run.parent_run_id is None and not run.asked_by and not run.inherited_asks and bool(run.own_task)


def brief(run: reg.AgentRun, told: Sequence[Said], before: Sequence[reg.AgentRun], review: TurnReview, signal: str, reviews: TurnReviews) -> str:
    """What `review` is asked about `run`'s turns since the person said `told` (oldest first): his words, where those turns
    are in its transcript and in those of the runs it took over from meanwhile (`before`), its question, and the shape
    its report takes."""
    spans = [f"lines {first}-{last} of {reg.events_path(link.run_id)}" for link in sorted((*before, run), key=lambda link: link.started_at or 0.0)
             if link is run or (link.finished_at or 0.0) >= told[0].at
             for first, last in [transcript_span(link.run_id, told[0].at)]]
    his = "\n".join(f"[{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(words.at))}] "
                    f"{words.text if len(words.text) <= QUOTED_CHARS else words.text[:QUOTED_CHARS] + ' […]'}" for words in told)
    return (f"Coordinator {run.name or run.agent} {run.run_id} ended its answer to the person. What he said, word for word:\n"
            f"<<<\n{his}\n>>>\n"
            f"That answer is {', then '.join(spans)} (its transcript, one JSON event per line). {review.ask.format(signal=signal)} "
            "End your report with `DURABLE CHANGE` rows (each one change to a prompt, the profile, a hook or code that stops "
            "the class of mistake, never fitted to one case) or `NO CHANGE`, then `REDO` rows: what this answer still owes "
            f"the person. The {reviews.librarian} gets your DURABLE CHANGE rows; the coordinator reads your REDO rows on its next turn.")


def transcript_span(run_id: str, since: float) -> tuple[int, int]:
    """The 1-based lines of `run_id`'s transcript from its first event at or after `since` to its last."""
    first, count = 0, 0
    try:
        with reg.events_path(run_id).open(encoding="utf-8", errors="replace") as stream:
            for count, line in enumerate(stream, 1):
                if not first and (at := _at(line)) is not None and at >= since:
                    first = count
    except OSError:
        return 0, 0
    return first or count, count


def _at(line: str) -> float | None:
    """The `at` of one transcript line, read without parsing the whole event."""
    found = re.search(r'"at":\s*([0-9.]+)', line)
    return float(found.group(1)) if found else None
