"""Words given afterwards to calls already made: the title of a call that carried none, a title in the language of the person's app in
place of one in another, the summary of a run that ended without one.

Written by whoever runs `galaius agents titles` (an agent reading the tasks it lists), checked as the ones agents give themselves are
(`call_title.refusal`, `RunResult.unclear`), never derived from a task: its first line is written for the agent. Only those fields of a
record change, its task never. What each record said before is kept in a list first, so the whole of it can be taken back."""

import time
from collections.abc import Iterable, Mapping
from functools import cached_property
from pathlib import Path
from typing import Literal

from galaius_core import RunResult
from galaius_core.locale import Locale
from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError

from galaius.account.app_language import AppLanguage
from galaius.agents import registry as reg
from galaius.agents.registry import AgentRun
from galaius.agents.turns.call_title import CallTitle, language_of, refusal
from galaius.host.paths import UserPaths
from galaius.host.private_files import PRIVATE_FILES

#: `missing`: calls no title was given to; `other_language`: titles written in another language than the app's; `summaries`: runs that
#: ended with nothing handed to the person.
Wanted = Literal["missing", "other_language", "summaries"]
#: Characters of a task, and of what a run said last, listed for whoever writes the words.
TASK_SHOWN, SAID_SHOWN = 600, 1500
#: The words given, by run id, as a file hands them over.
GIVEN: TypeAdapter[dict[str, str]] = TypeAdapter(dict[str, str])


class PastCall(BaseModel):
    """One run that lacks its words, with what tells whoever writes them."""

    model_config = ConfigDict(frozen=True)

    run_id: str
    project: str
    role: str
    status: str
    #: The title it has, "" for none.
    title: str = ""
    task: str = ""
    said: str = ""


class Changed(BaseModel):
    """The fields of one record as they stood and as they were written."""

    model_config = ConfigDict(frozen=True)

    run_id: str
    before: dict[str, object]
    after: dict[str, object]


class PastWords(BaseModel):
    """The records of calls that lack `wanted`, and the one way words are written on them and taken back."""

    model_config = ConfigDict(frozen=True)

    wanted: Wanted = "missing"
    #: Runs started since (epoch seconds), of the project whose folder has this name; None: every one.
    since: float = 0.0
    project: str | None = None
    language: Locale | None = None

    @classmethod
    def here(cls, wanted: Wanted, since: float, project: str | None) -> "PastWords":
        return cls(wanted=wanted, since=since, project=project, language=AppLanguage.default().held())

    @staticmethod
    def project_of(run: AgentRun) -> str:
        return Path(run.project or run.cwd or "").name

    @staticmethod
    def called(run: AgentRun) -> bool:
        """An agent called it: a run, the agent of an editor's conversation or a program for one (its session). A run the person opened in
        the app (`web-…`) or at a terminal of their own has no caller to title it."""
        return bool(run.parent_run_id) or bool(run.session_id) and not run.session_id.startswith("web-")

    def _lacks(self, run: AgentRun) -> bool:
        if self.wanted == "summaries":
            return run.status in reg.TERMINAL_STATUSES and run.result is None and run.result_next is None
        if self.wanted == "missing":
            return not run.title
        return bool(run.title) and self.language is not None and language_of(run.title) not in (None, self.language)

    @cached_property
    def runs(self) -> dict[str, AgentRun]:
        """The runs an agent called that lack the words, oldest first."""
        held = (run for run in reg._stored_records() if self.called(run) and run.started_at >= self.since
                and (self.project is None or self.project_of(run).casefold() == self.project.casefold()) and self._lacks(run))
        return {run.run_id: run for run in sorted(held, key=lambda run: run.started_at)}

    def calls(self) -> tuple[PastCall, ...]:
        return tuple(PastCall(run_id=run.run_id, project=self.project_of(run), role=run.agent or run.name, status=run.status, title=run.title,
                              task=run.task[:TASK_SHOWN], said=(run.last or "")[:SAID_SHOWN] if self.wanted == "summaries" else "") for run in self.runs.values())

    def refused(self, given: Mapping[str, str]) -> tuple[str, ...]:
        """Why the words `given` are not written, one line a run; empty when every one stands."""
        said = []
        for run_id, words in given.items():
            if (run := self.runs.get(run_id)) is None:
                said.append(f"{run_id}: not a run this lists")
            elif self.wanted == "summaries":
                try:
                    said += [f"{run_id}: {problem}" for problem in self._result(run, words).unclear(self.language)]
                except ValidationError:
                    said.append(f"{run_id}: summary: say what he wanted and what came out")
            elif (why := refusal(words, self.language)) is not None:
                said.append(f"{run_id}: {why}")
        return tuple(said)

    @staticmethod
    def _result(run: AgentRun, words: str) -> RunResult:
        return RunResult(at=run.finished_at or run.started_at, summary=words)

    def _after(self, run: AgentRun, words: str) -> dict[str, object]:
        if self.wanted == "summaries":
            return {"result": self._result(run, words).model_dump(mode="json")}
        # The title stands for the call it holds: in place of that call's own, or the launch's when none was ever titled. One whose
        # earlier calls were titled and not its last keeps theirs as they are: which message handed the last is not on record.
        titles = [title.model_copy(update={"title": words}) if title is run.titles[-1] and run.title else title for title in run.titles]
        return {"title": words, "titles": [title.model_dump(mode="json") for title in titles or [CallTitle(title=words, at=run.started_at)]]}

    def write(self, given: Mapping[str, str], kept: Path | None = None) -> tuple[Path, tuple[str, ...]]:
        """Each run's words on its record, after the list of what the records said (`kept`, else a new file beside the runs): that list,
        and the runs written. A record that moved meanwhile is left as it is. ValueError, nothing written, when any is refused."""
        if refused := self.refused(given):
            raise ValueError("\n".join(refused))
        changes = [Changed(run_id=run_id, before=_fields(run, after := self._after(run, words.strip())), after=after)
                   for run_id, words in given.items() if (run := self.runs[run_id])]
        kept = kept or UserPaths.agents().parent / "past-words" / f"{self.wanted}-{time.strftime('%Y%m%d-%H%M%S')}.json"
        PRIVATE_FILES.write_text(kept, CHANGES.dump_json(changes, indent=1).decode())
        return kept, tuple(change.run_id for change in changes if _put(change.run_id, change.before, change.after))


CHANGES: TypeAdapter[list[Changed]] = TypeAdapter(list[Changed])


def _fields(run: AgentRun, names: Iterable[str]) -> dict[str, object]:
    """`names` of `run` as its record stores them."""
    whole = run.model_dump(mode="json")
    return {name: whole.get(name, AgentRun.model_fields[name].default) for name in names}


def _put(run_id: str, was: Mapping[str, object], now: Mapping[str, object]) -> bool:
    """`now` on `run_id`'s record while it still says `was`; False, nothing written, when it is gone or says something else."""
    with reg.record_lock(run_id):
        run = reg.get_run(run_id)
        if run is None or TypeAdapter(dict).dump_json(_fields(run, was)) != TypeAdapter(dict).dump_json(dict(was)):
            return False
        return reg._merge_record_locked(run_id, dict(now)) is not None


def take_back(kept: Path) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Every record of the list `kept` as it stood before: the runs put back, and those left as they are, changed since."""
    changes = CHANGES.validate_json(PRIVATE_FILES.read_text(kept))
    back = tuple(change.run_id for change in changes if _put(change.run_id, change.after, change.before))
    return back, tuple(change.run_id for change in changes if change.run_id not in back)
