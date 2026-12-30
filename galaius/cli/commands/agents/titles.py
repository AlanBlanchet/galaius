"""`agents titles`: the words of calls already made, given afterwards (`past_words`)."""

import sys
from collections import Counter
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from galaius.agents.run_ledger import parse_since
from galaius.agents.turns.call_title import language_of
from galaius.agents.turns.past_words import GIVEN, PastCall, PastWords, take_back
from galaius.cli.commands.agents.app import agents_app


@agents_app.command(name="titles")
def agents_titles(*, other_language: bool = False, summaries: bool = False, since: str = "7d", project: str | None = None,
                  to: Path | None = None, write: Path | None = None, undo: Path | None = None) -> None:
    """Give a title to agents' calls that carried none. With no --write, nothing changes: the runs are counted by project.

    The titles are yours to write, from each run's task: list the runs with --to, write one title a run, hand them back with --write.

    Parameters
    ----------
    other_language: the calls titled in another language than the person's app instead, to write again in it.
    summaries: the runs that ended with nothing told to the person instead, to give each its summary.
    since: runs started since (7d, 12h, a date).
    project: only runs of the project whose folder has this name.
    to: write the runs, each with its task, to this file as JSON.
    write: a JSON file {run id: words}. Each is checked as an agent's own is, none is written when one is refused; what the records said
        before is kept in a file this prints.
    undo: put back what that file kept; a record changed since is left as it is.
    """
    if undo is not None:
        back, left = take_back(undo)
        print(f"{len(back)} put back" + (f", {len(left)} left as they are, changed since: {', '.join(run[:8] for run in left)}" if left else ""))
        return
    if other_language and summaries:
        print("ERROR: --other-language or --summaries, one at a time", file=sys.stderr)
        raise SystemExit(2)
    try:
        wanted = "summaries" if summaries else "other_language" if other_language else "missing"
        if write is not None:   # the runs it names, whenever they started
            kept, written = PastWords.here(wanted, 0.0, None).write(given := GIVEN.validate_json(write.read_bytes()))
            print(f"{len(written)} of {len(given)} written. Before: {kept} (galaius agents titles --undo {kept})")
            return
        calls = PastWords.here(wanted, parse_since(since), project).calls()
    except (OSError, ValidationError, ValueError) as error:
        print(f"ERROR: nothing written\n{error}", file=sys.stderr)
        raise SystemExit(2) from None
    if to is not None:
        to.write_bytes(TypeAdapter(tuple[PastCall, ...]).dump_json(calls, indent=1))
    print(f"{len(calls)} runs" + (f", listed in {to}" if to is not None else ""))
    for name, count in Counter(call.project for call in calls).most_common():
        first = Counter(language_of(call.title or call.task.strip().partition("\n")[0]) or "not told" for call in calls if call.project == name)
        print(f"  {name or '(no project)'}: {count} (words now: {', '.join(f'{language} {many}' for language, many in first.most_common())})")
