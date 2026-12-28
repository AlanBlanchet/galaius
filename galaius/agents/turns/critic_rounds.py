"""How many rounds each critic role took on one slice, and the refusal of one more past the cap (`Config.agent_critic_cap`).

A week to 2026-10-20: 1,121 visual-critic runs, 274 of them in 71 subjects reviewed again and again, the three-round
cap written only as prompt text. A round is one ask of a critic role for a maker: a run of that role started for it
(`galaius agents spawn --for`), or a task message sent to one for it (`--for`, or any agent run writing to a critic
already reviewing its work: the maker, its coordinator, another run). Several critics asked in one turn of the asker (a blind panel) are one round. Each round is
written down as it is given (`#critic-rounds.state`), whichever run of the role takes it, so a fresh instance inherits
the rounds spent. An agent asking for one more past the cap is refused, in one line; the person never is, and his
`--for` rounds count all the same. The asker is read from the process asking (`messaging.asking_run`), which an agent
cannot pass off as the person; the ledger is a file of the same user's, a guard against loops, not against an agent
set on editing it.

A panel stays open only while none of its critics has answered: an ask in the same turn after an answer is the next round
(2026-12-09: an app-engineer asked ux and visual critics six times in one long turn, the ledger read 2 of 3 and never
refused).

A slice is the branch its maker works on (`artifact_of`): a fresh maker on it, handed off to or not, inherits the rounds
spent on it, and the same maker's next branch starts at none (2026-12-24: a maker whose first slice took three rounds was
refused a critic on work none had judged). The asker's words never choose the count (2026-12-28: a commit named in a message, a
JUDGED line, an empty commit each bought a capped branch three more rounds): an ask is for the branch its sender works on, a
coordinator names its maker, `--for` (`CriticRounds.maker_of`), and where it names none the ask counts on the branch its report
says it judged; a commit an ask names only adds the branch it was written on to those that must be under the cap (`CriticRounds._beside`). A round is on the branch it was asked on, and on each one that wrote a commit
its report names after JUDGED (2026-12-27: four branches cut from one unmerged base shared their rounds, three makers were refused
a critic on work none had judged). A branch holding the judged commit, or one written on the judged branch, while the main line
does not, is that slice under another name (`_placed`): a rename or a new cut never resets the count. A round is of the
commits its maker wrote: a branch another maker works on, standing on the judged branch (cut from it, rebased on it, or having merged it)
while that one is still there, is not that slice once it wrote work of its own (`_beside_it`; 2026-12-28: two makers whose branches stood on a
third's were refused a critic on work none had judged). An empty commit or a merge is no such work, and the same maker's new branch, or its
hand-off's, never is: neither resets the count. Where the
maker's branch or the round's is unknown, the slice is the maker and the runs it handed off to (`relations.live`).

A round counts once its run reached a verdict (`track.verdict_of`: PASS, FAIL, PARTIAL, GO WITH …) or while it is still on it; one whose run ended with
no verdict (killed, timed out, BLOCKED) judged nothing and is counted apart (`CriticCap.unjudged`, its own ceiling: a
venue that keeps dying never starts critics for ever). 2026-12-08: test PCs killed six times in one night used the cap up
and the work shipped unjudged.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any, Self

from pydantic import BaseModel, ConfigDict, ValidationError

from galaius.agents import agent_queue
from galaius.agents.catalog import relations
from galaius.agents.catalog.track import PASSING, verdict_of
from galaius.agents import registry as reg
from galaius.agents.providers import PROVIDERS
from galaius.agents.run_folder import quiet_git
from galaius.config.settings import Config
from galaius.config.settings import CriticCap

if TYPE_CHECKING:
    from galaius.agents.turns.handback import Report


#: How much of a maker's saved conversation is read for the branch it works on (`artifact_of`): its end.
TRANSCRIPT_TAIL = 2 << 20
#: The usual names of a repository's main line, here and on its remotes (`git for-each-ref` patterns): what a merged slice is on, beside
#: the branch its main checkout sits on (a line of any name: 2026-12-24, one repository's « main » had stood still for four months).
TRUNKS = ("refs/heads/main", "refs/heads/master", "refs/remotes/*/main", "refs/remotes/*/master", "refs/remotes/*/HEAD")
#: What a critic's report says it judged (« JUDGED: <commit> on the copy … »), and the commits that line names.
JUDGED = re.compile(r"\bJUDGED\b(.*)")
COMMIT = re.compile(r"(?<![0-9a-zA-Z])[0-9a-f]{7,40}(?![0-9a-zA-Z])")


#: What git and the critics' records said since a decision began (`_one_look`); None outside one: read each time.
_LOOK: ContextVar[dict[tuple, object] | None] = ContextVar("critic_rounds_look", default=None)


@contextmanager
def _one_look() -> Iterator[None]:
    """Each git answer and each critic's report read once for what runs inside: the branches one ask must find under the cap are read off
    the same ledger, a git command at a time (2026-12-28: an ask naming six commits took 244 of them, 10 s)."""
    token = _LOOK.set({})
    try:
        yield
    finally:
        _LOOK.reset(token)


def _read(key: tuple, read: Callable[[], Any]) -> Any:
    if (look := _LOOK.get()) is None:
        return read()
    if key not in look:
        look[key] = read()
    return look[key]


def _git(folder: Path, *arguments: str) -> str:
    return _read((folder, *arguments), lambda: quiet_git(folder, *arguments))


class Round(BaseModel):
    """One ask of critic `role` for maker `maker`, taken by run `run_id` at `at`; asked by run `asker` in its turn
    `turn` (None: the person), as part of round `panel` (the asks given while it was open: `CriticRounds.open_panel`), on
    the maker's branch `artifact` (`artifact_of`; None: no branch known), then at `commit` (None: unknown)."""

    model_config = ConfigDict(frozen=True)

    role: str
    maker: str
    run_id: str
    at: float
    asker: str | None = None
    turn: str | None = None
    panel: str | None = None
    artifact: str | None = None
    commit: str | None = None

    def ask(self) -> str:
        """What makes it one round: its panel; written by a runtime that kept none, the asker's turn; else itself (the
        person's ask)."""
        if self.panel is not None:
            return self.panel
        return f"{self.asker}/{self.turn}" if self.asker is not None and self.turn is not None else f"{self.run_id}@{self.at}"


class CriticRounds(BaseModel):
    """The rounds critic roles took, against `cap`."""

    model_config = ConfigDict(frozen=True)

    cap: CriticCap

    @classmethod
    def here(cls) -> Self:
        return cls(cap=Config().agent_critic_cap)

    def _ledger(self) -> list[Round]:
        with reg.shared_state("critic-rounds") as (raw, _write, _keep):
            return _rounds(raw)

    def _asks(self, role: str, maker: str, *, unnamed: bool = False) -> dict[str, list[Round]]:
        """Every ask of critic `role` on the slice `maker` works on, oldest first, its runs' entries by round (`Round.ask`):
        those that judged its branch (`artifact_of`, `_placed`); where its branch or the entry's is unknown, those for any run
        whose hand-off chain ends where `maker`'s does. An ask a coordinator named no maker for is no work of its own, unless `unnamed`: it
        may ask of four works none had judged, or be the run that queues one, and each counts where its report says it judged."""
        live, ends, artifact = relations.live(maker), {}, artifact_of(maker)
        entries = [entry for entry in self._ledger() if entry.role == role]

        def own(entry: Round) -> bool:
            """Whether it was for `maker`, or a run its work was handed to or from."""
            if not unnamed and entry.artifact is None and entry.maker == entry.asker and _heads(entry.maker):
                return False
            if entry.maker not in ends:
                ends[entry.maker] = relations.live(entry.maker)
            return ends[entry.maker] == live

        placed = {} if artifact is None else _placed(artifact, entries, own)
        return _by_ask(entries, {entry: placed[entry] if entry in placed else own(entry) for entry in entries})

    def asked(self, role: str, maker: str, asks: dict[str, list[Round]] | None = None) -> list[tuple[Round, bool]]:
        """Every ask of critic `role` on `maker`'s work (`asks`, else `_asks`), one per round: its round (the first of its runs
        to reach a verdict, else its first run) and whether it is judged (`judged`) by any of its runs."""
        found = []
        for taken in (self._asks(role, maker) if asks is None else asks).values():
            judged = next((entry for entry in taken if judged_by(entry)), None)
            found.append((taken[0] if judged is None else judged, judged is not None))
        return found

    def spent(self, role: str, maker: str) -> list[Round]:
        """The rounds critic `role` took on `maker`'s work that count against the cap: those judged or still being judged."""
        return [entry for entry, judged in self.asked(role, maker) if judged]

    def unjudged(self, role: str, maker: str) -> list[Round]:
        """The rounds critic `role` took on `maker`'s work whose runs all ended with no verdict: counted apart."""
        return [entry for entry, judged in self.asked(role, maker) if not judged]

    def maker_of(self, role: str | None, *, for_run: str | None, asker: str | None, critic: str | None = None) -> str | None:
        """The maker whose work an ask of critic `role` by run `asker` is for: the asker itself when it works on a branch of its own,
        whoever it names, unless it heads the conversation (`agent_turn_reviews.coordinators`: it reads its makers' branches); else
        `for_run`; else, asked of run `critic` already reviewing someone's work, that work's maker: the asker when it is one, else the
        newest it took (2026-11-09: a coordinator's three sends to a critic spawned `--for` a maker were seen as one round); else the
        asker. None for the person naming no one, and for a role that judges nothing."""
        if role not in self.cap.roles:
            return None
        if asker is None:
            return for_run
        if (for_run is None or not _heads(asker)) and artifact_of(asker) is not None:
            return asker
        if for_run is not None:
            return for_run
        taken = self._taken(critic)
        live = relations.live(asker)
        return taken[-1] if taken and all(relations.live(maker) != live for maker in taken) else asker

    def _taken(self, critic: str | None) -> list[str]:
        """The makers whose work run `critic` was asked to judge, oldest first."""
        return [] if critic is None else [entry.maker for entry in self._ledger() if entry.run_id == critic]

    def _beside(self, role: str, maker: str, text: str, critic: str | None) -> Iterator[tuple[str, dict[str, list[Round]]]]:
        """The branches an ask for `maker` must find under the cap too, each with its asks (`_asks`): those that wrote a commit `text`
        names, off the main line and not on the maker's branch; where that branch is unknown, the newest one `critic` judged."""
        entries = [entry for entry in self._ledger() if entry.role == role]
        mine = artifact_of(maker)
        found = {entry.artifact for entry in entries if entry.run_id == critic and entry.artifact} if mine is None else set()
        for repository in {Path(entry.artifact.partition("#")[0]) for entry in entries if entry.artifact}:
            found |= _wrote_named(repository, text, mine)
        for artifact in sorted(found - {mine}):
            yield artifact, _by_ask(entries, _placed(artifact, entries, lambda _: False))

    def open_panel(self, role: str | None, maker: str | None, *, asker: str | None, turn: str | None) -> str | None:
        """The round an ask of critic `role` on `maker`'s work by run `asker` in its turn `turn` joins (`Round.panel`): that
        turn's newest round of the role while none of its critics has answered it yet (a blind panel asked at once); None
        when the ask opens a round of its own (the person's, the first of a turn, one after an answer). Read before the ask
        is given: once given, the critic it goes to is at work on it."""
        if asker is None or turn is None or role is None or maker is None or role not in self.cap.roles:
            return None
        return _open(self._asks(role, maker, unnamed=True), asker, turn)

    def refusal(self, role: str | None, maker: str | None, *, asker: str | None, turn: str | None, text: str = "",
                critic: str | None = None, named: bool = True) -> str | None:
        """Why agent run `asker` may not ask critic `role` (run `critic`, one already started) for one more round on `maker`'s work, in its
        turn `turn` and the words `text`, the maker `named` by it or not; None when it may, when the role judges nothing, when it is for no maker or when the person asks
        (`asker` None). The maker's branch and each one beside it (`_beside`) must be under the cap, or have a round of this turn still
        open the ask joins (`open_panel`: another critic of the same panel)."""
        if asker is None or role is None or maker is None or role not in self.cap.roles:
            return None
        with _one_look():
            if (capped := self._over(role, maker, self._asks(role, maker), asker, turn)) is not None:
                return capped + ("" if named or artifact_of(asker) is not None else " An ask for another run's work names it: galaius agents spawn --for.")
            for artifact, asks in self._beside(role, maker, text, critic):
                if (capped := self._over(role, maker, asks, asker, turn, beside=artifact)) is not None:
                    return capped
        return None

    def _over(self, role: str, maker: str, asks: dict[str, list[Round]], asker: str, turn: str | None, beside: str | None = None) -> str | None:
        """`refusal` for the one slice whose asks are `asks`: `maker`'s, or the branch `beside` it."""
        if turn is not None and _open(asks, asker, turn) is not None:
            return None
        asked = self.asked(role, maker, asks)
        spent = [entry for entry, judged in asked if judged]
        dead = [entry for entry, judged in asked if not judged]
        unjudged = f"; {len(dead)} more ended with no verdict, not counted (runs {_runs(dead)})" if dead else ""
        artifact = beside or artifact_of(maker) if len(spent) >= self.cap.rounds or len(dead) >= self.cap.unjudged else None
        work = "the work" if beside is not None else f"{maker[:8]}'s work"
        work += (f" on branch {artifact.partition('#')[2]}" if artifact is not None else "")
        if len(spent) >= self.cap.rounds:
            return (f"{role} already took {len(spent)} rounds with a verdict on {work} (runs {_runs(spent)}; cap "
                    f"{self.cap.rounds}{unjudged}): no further {role} round is started for it by an agent. Fix what its last "
                    "verdict lists, or ask the person for another round.")
        if len(dead) >= self.cap.unjudged:
            return (f"{role} took {len(dead)} rounds on {work} that ended with no verdict (runs {_runs(dead)}; "
                    f"ceiling {self.cap.unjudged}; {len(spent)} of {self.cap.rounds} rounds with a verdict): no further {role} "
                    "round is started for it by an agent. Fix what ends its runs (its venue, its test computer), or ask the "
                    "person for another round.")
        return None

    def note(self, role: str | None, maker: str | None, run_id: str, *, asker: str | None, turn: str | None,
             panel: str | None = None, at: float | None = None) -> None:
        """Write down that run `run_id` of critic `role` took an ask for `maker`, in round `panel` (`open_panel`, read before
        the ask was given; None: a round of its own), on the branch `maker` works on (nothing when the role judges nothing
        or it is for no maker)."""
        if role is None or maker is None or role not in self.cap.roles:
            return
        moment = time.time() if at is None else at
        artifact = artifact_of(maker)
        commit = None if artifact is None else _tip(artifact)
        with reg.shared_state("critic-rounds") as (raw, write, _keep):
            rounds = [entry for entry in _rounds(raw) if moment - entry.at <= self.cap.kept_days * 86400]
            rounds.append(Round(role=role, maker=maker, run_id=run_id, at=moment, asker=asker, turn=turn,
                                panel=panel or f"{run_id}@{moment}", artifact=artifact, commit=commit))
            write(json.dumps([entry.model_dump() for entry in rounds]).encode())


def _heads(run_id: str) -> bool:
    """Whether run `run_id` heads a conversation (`agent_turn_reviews.coordinators`), or has no record here (the person's own session)."""
    run = reg.get_run(run_id)
    return run is None or run.agent in Config().agent_turn_reviews.coordinators


def _by_ask(entries: list[Round], counted: dict[Round, bool]) -> dict[str, list[Round]]:
    """Those of `entries` that are `counted`, by round (`Round.ask`)."""
    asks: dict[str, list[Round]] = {}
    for entry in entries:
        if counted.get(entry):
            asks.setdefault(entry.ask(), []).append(entry)
    return asks


def judged_by(entry: Round) -> bool:
    """Whether the run that took round `entry` is still on it or answered it with a verdict (`verdict_of`, BLOCKED
    none); a run that ended with no verdict — killed, timed out, BLOCKED — judged nothing. One with no record here counts:
    a lost record never frees a round."""
    report = _answer(entry)
    return report is None or report.pending or verdict_of(report.text) not in (None, "BLOCKED")


def _answer(entry: Round) -> Report | None:
    """What the run that took ask `entry` answered its asker, its latest answer; None with no record of it here."""
    # Read here: `handback` reads `messaging`, which reads this module.
    from galaius.agents.turns.handback import Report

    def read() -> Report | None:
        run = reg.get_run(entry.run_id)
        return None if run is None else Report.of(run) if entry.asker is None else Report.answering(run, entry.asker)

    return _read((entry.run_id, entry.asker), read)


def _open(asks: dict[str, list[Round]], asker: str, turn: str) -> str | None:
    """`CriticRounds.open_panel` over `asks` (`CriticRounds._asks`)."""
    mine = [(key, taken) for key, taken in asks.items() if (taken[0].asker, taken[0].turn) == (asker, turn)]
    if not mine:
        return None
    key, taken = max(mine, key=lambda item: item[1][-1].at)
    return key if all(_at_work(entry) for entry in taken) else None


def _at_work(entry: Round) -> bool:
    """Whether the run that took ask `entry` is still on it: no answer to it yet."""
    return (report := _answer(entry)) is not None and report.pending


def artifact_of(maker: str) -> str | None:
    """The branch run `maker` works on, as `<its repository's git folder>#<branch>`: the newest linked git worktree its
    CLI's saved conversation says it worked in (`AgentProvider.transcript_place`); None when it names none — only main
    checkouts, a detached worktree, a CLI saving no folder, no record. Two makers on one branch work on one artifact."""
    run = reg.get_run(maker)
    program = None if run is None else PROVIDERS.get(run.provider)
    if run is None or program is None:
        return None
    try:
        files = program.session_files(reg.session_home(program, run), Path(run.cwd or "."), run.provider_session_id or run.run_id)
        with files[0].open("rb") as handle:
            handle.seek(max(0, files[0].stat().st_size - TRANSCRIPT_TAIL))
            lines = handle.read().decode(errors="replace").splitlines()
    except (OSError, ValueError, NotImplementedError, IndexError):
        return None
    seen: set[str] = set()
    for line in reversed(lines):
        try:
            raw = json.loads(line)
        except ValueError:
            continue
        folder = program.transcript_place(raw)[0] if isinstance(raw, dict) else ""
        if folder and folder not in seen:
            seen.add(folder)
            if (branch := _worktree_branch(Path(folder))) is not None:
                return branch
    return None


def _worktree_branch(folder: Path) -> str | None:
    """`<repository's git folder>#<branch>` of the linked git worktree holding `folder` (its `.git` a file naming a git
    folder that has a `commondir`); None in a main checkout or a submodule's, on a detached HEAD, or outside any."""
    for place in (folder, *folder.parents):
        dot = place / ".git"
        if dot.is_dir():
            return None
        if not dot.is_file():
            continue
        try:
            named = dot.read_text().strip().removeprefix("gitdir:").strip()
            git = (place / named).resolve()
            common = (git / (git / "commondir").read_text().strip()).resolve()
            head = (git / "HEAD").read_text().strip()
        except OSError:
            return None
        return f"{common}#{head.removeprefix('ref: refs/heads/')}" if head.startswith("ref: refs/heads/") else None
    return None


def _tip(artifact: str) -> str | None:
    """The commit branch `artifact` (`artifact_of`) is at; None when git names none."""
    git, _, branch = artifact.partition("#")
    return _git(Path(git), "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}") or None


def _placed(artifact: str, entries: list[Round], own: Callable[[Round], bool]) -> dict[Round, bool]:
    """Whether each of `entries` judged the slice on branch `artifact`; one git cannot place, and whose own branch is unknown, is left
    out. `own`: whether one was for the maker asking, or a run its work was handed to or from. It did when the commit it judged
    (`_named`, else its branch's then) is off the main line (the main checkout's HEAD, `TRUNKS`) and `artifact` holds it, or holds a
    commit written on the branch judged (`_Branch.wrote`): that branch renamed, or cut again. What both only share, the base they
    were cut from or a branch merged into one, was judged on neither. Two exceptions. A slice that passed is closed (`_closed`). A round
    not `own`, on a branch still there, judged another maker's commits: `artifact` stands on them and is not them once it wrote work of its
    own (`_beside_it`)."""
    repository = Path(artifact.partition("#")[0])
    placed = {entry: entry.artifact == artifact for entry in entries if entry.artifact is not None}
    trunks = [*_git(repository, "rev-parse", "--verify", "--quiet", "HEAD").split(),
              *_git(repository, "for-each-ref", "--format=%(refname)", *TRUNKS).split()]
    if not trunks or (tip := _tip(artifact)) is None:
        return placed
    # Only rounds taken since the first of its commits can have judged one, and a critic's report is the answer to its newest round.
    since = min(map(int, _git(repository, "log", "--format=%ct", tip, "--not", *trunks).split()), default=time.time())
    answers = {entry: answer for entry in {entry.run_id: entry for entry in entries}.values()
               if (entry.artifact == artifact or entry.at >= since) and (answer := _answer(entry)) is not None}
    named = _named(repository, {entry: answer.text for entry, answer in answers.items()})
    here = [entry for entry in entries if entry.artifact is not None and entry.artifact.partition("#")[0] == str(repository)]
    branches = {place: _Branch.read(place) for place in {artifact, *(entry.artifact for entry in here if entry.artifact)}}
    # One written by a runtime that kept no commit: its branch as it is now.
    judged = {entry: [commit] for entry in here if (commit := entry.commit or branches[entry.artifact].tip)}
    # A commit git no longer holds is skipped, not an error.
    known = {commit for commits in (*judged.values(), *named.values()) for commit in commits} | {entry.commit for entry in here if entry.commit}
    known |= {commit for branch in branches.values() for commit in branch.tips}
    lines = _git(repository, "rev-list", "--ignore-missing", "--parents", *known, "--not", *trunks).splitlines()
    unmerged = {commit: parents for commit, *parents in map(str.split, lines)}
    # What is live is no branch's: a report naming only that says nothing of the branch.
    named = {entry: ahead for entry, commits in named.items() if (ahead := [commit for commit in commits if commit in unmerged])}
    # Asked for its maker's branch as it was then, alone or inside another one (a candidate, a review branch, squashed or not): a round of both.
    inside = {entry for entry in here if entry.commit and entry in named
              and (entry.commit in _reached(named[entry], unmerged) or _same_files(repository, entry.commit, named[entry]))}
    judged |= named | {entry: [entry.commit, *named[entry]] for entry in inside if entry.commit}
    mine = _reached([branches[artifact].tip], unmerged)
    past = _reached(branches[artifact].tips, unmerged)
    line = _line(branches[artifact].tip or "", unmerged)
    worked = _changing(repository, tip, trunks)

    def elsewhere(entry: Round) -> bool:
        """Whether its report names commits of other branches and none of this one."""
        commits = named.get(entry, [])
        return past.isdisjoint(commits) and any(_git(repository, "for-each-ref", "--count=1", f"--contains={commit}", "refs/heads")
                                                for commit in commits)

    on: dict[str | None, list[tuple[Round, str]]] = {}   # by the branch it judged (None: not its maker's), what each judged
    for entry in entries:
        if entry.artifact == artifact:
            continue   # asked here: a round of this branch, whatever else its report says it judged
        for commit in judged.get(entry, []):
            home = entry.artifact if entry in here and branches[entry.artifact].made(commit, unmerged) else None
            if commit in unmerged:
                on.setdefault(home, []).append((entry, commit))
        if entry.artifact is None and elsewhere(entry):
            placed[entry] = False
    for home, rounds in on.items():
        passed, closed = (0.0, set()) if home is None else _closed(branches[artifact], branches[home], rounds, mine, unmerged, answers)
        for entry, commit in rounds:
            wrote = {commit} if home is None else branches[home].wrote(commit, unmerged)
            if home is not None and not own(entry) and _beside_it(branches[artifact], branches[home], wrote, line, worked, unmerged):
                continue
            if entry.at > passed and not mine.isdisjoint(wrote - closed):
                placed[entry] = True
    return placed


def _wrote_named(repository: Path, text: str, mine: str | None) -> set[str]:
    """The branches of `repository` (`artifact_of`) that wrote a commit `text` names; none for one of the main line's or one branch `mine`
    holds (what it stands on, or merged)."""
    if not (words := set(COMMIT.findall(text))) or not repository.is_dir():
        return set()
    lines = _git(repository, "for-each-ref", "--format=%(refname)", *TRUNKS).split()
    trunks = [*_git(repository, "rev-parse", "--verify", "--quiet", "HEAD").split(), *lines]
    held = [tip] if mine is not None and mine.startswith(f"{repository}#") and (tip := _tip(mine)) is not None else []
    found = set()
    for commit in _git(repository, "rev-list", "--no-walk", "--ignore-missing", *words, "--not", *trunks, *held).split() if trunks else []:
        for name in _git(repository, "for-each-ref", "--format=%(refname:lstrip=2)", f"--contains={commit}", "refs/heads").splitlines():
            branch = _Branch.read(artifact := f"{repository}#{name}")
            lines = _git(repository, "rev-list", "--parents", *branch.tips[:1], "--not", *trunks).splitlines()
            if branch.tip and commit in branch.wrote(branch.tip, {each: parents for each, *parents in map(str.split, lines)}):
                found.add(artifact)
    return found


def _named(repository: Path, reports: dict[Round, str]) -> dict[Round, list[str]]:
    """The commits of `repository` each of `reports` says it JUDGED, in full; those naming none left out."""
    said = {entry: COMMIT.findall(" ".join(JUDGED.findall(report))) for entry, report in reports.items()}
    asked = {commit for commits in said.values() for commit in commits}
    full = _git(repository, "rev-list", "--no-walk", "--ignore-missing", *asked).split() if asked else []
    found = {entry: [commit for commit in full if commit.startswith(tuple(commits))] for entry, commits in said.items() if commits}
    return {entry: commits for entry, commits in found.items() if commits}


def _same_files(repository: Path, commit: str, others: list[str]) -> bool:
    """Whether one of `others` holds exactly the files `commit` does (its work squashed)."""
    trees = _git(repository, "rev-parse", *(f"{each}^{{tree}}" for each in (commit, *others))).split()
    return trees[:1] != [] and trees[0] in trees[1:]


def _changing(repository: Path, tip: str, trunks: list[str]) -> set[str]:
    """The commits on the own line of `tip` (`_line`), off the main line, that change a file: neither an empty one nor a merge."""
    found, commit = set(), ""
    for said in _git(repository, "log", "--first-parent", "--no-merges", "--format=commit %H", "--name-status", tip, "--not", *trunks).splitlines():
        if said.startswith("commit "):
            commit = said.removeprefix("commit ")
        elif said:
            found.add(commit)
    return found


def _beside_it(mine: _Branch, judged: _Branch, wrote: set[str], line: list[str], worked: set[str], unmerged: dict[str, list[str]]) -> bool:
    """Whether branch `mine`, another maker's, is work beside the commits `wrote` judged on branch `judged`: that one still there, and `mine`
    holding on its own `line` a commit that changes a file (`worked`) beyond `judged`, or, where only a merge brought `wrote`, beyond what
    `mine` was cut from."""
    if judged.tip is None:
        return False
    if wrote.isdisjoint(line):
        under = set() if mine.cut is None else _reached([mine.cut], unmerged)
    else:   # its line alone: `judged` may have taken `mine` back by a merge
        under = {commit for tip in judged.tips for commit in _line(tip, unmerged)}
    return not worked.isdisjoint({*line} - under)


def _closed(mine: _Branch, judged: _Branch, rounds: list[tuple[Round, str]], held: set[str], unmerged: dict[str, list[str]],
            answers: dict[Round, Report]) -> tuple[float, set[str]]:
    """When the slice on branch `judged` passed for branch `mine`, which holds `held`, and what had passed then: every critic of the
    newest of its `rounds` whose commit `mine` holds said PASS, and `mine` is work of its own beside it: `judged` still there, that commit
    merged into `mine`, never made on it (that slice under another name). (0, nothing) when it did not: its rounds are all `mine`'s too."""
    last = _passed(rounds, held, answers)
    if last is None or judged.tip is None or mine.cut is None or mine.made(last[1], unmerged):
        return 0.0, set()
    return last[0].at, _reached([last[1]], unmerged)


def _passed(rounds: list[tuple[Round, str]], held: set[str], answers: dict[Round, Report]) -> tuple[Round, str] | None:
    """The newest of `rounds` whose commit is one of `held`, with that commit, when every critic of it said PASS; else None."""
    last = max(((entry, commit) for entry, commit in rounds if commit in held), key=lambda each: each[0].at, default=None)
    panel = [] if last is None else [answers.get(each) for each, _ in rounds if each.ask() == last[0].ask()]
    return None if any(answer is None or answer.pending or verdict_of(answer.text) not in PASSING for answer in panel) else last


class _Branch(BaseModel):
    """What git keeps of one branch (`artifact_of`): its commit, None once deleted; each one it was at (its reflog), newest first."""

    model_config = ConfigDict(frozen=True)

    tip: str | None
    moves: list[tuple[str, str]]   # (commit, what moved it there)

    @classmethod
    def read(cls, artifact: str) -> Self:
        git, _, branch = artifact.partition("#")
        tip = _tip(artifact)
        lines = "" if tip is None else _git(Path(git), "reflog", "show", "--format=%H %gs", f"refs/heads/{branch}", "--")
        return cls(tip=tip, moves=[(commit, said) for commit, _, said in (line.partition(" ") for line in lines.splitlines())])

    @property
    def tips(self) -> list[str]:
        return [commit for commit in dict.fromkeys((self.tip, *(commit for commit, _ in self.moves))) if commit]

    @property
    def cut(self) -> str | None:
        """The commit it was cut from; None: its beginning is not kept."""
        return self.moves[-1][0] if self.moves and self.moves[-1][1].startswith("branch: Created from") else None

    def made(self, commit: str, unmerged: dict[str, list[str]]) -> bool:
        """Whether `commit` was made on this branch, or may have been (the branch is gone): it was there, or is on its own line, never
        brought by a merge alone."""
        return self.tip is None or commit in self.tips or commit in _line(self.tip, unmerged)

    def wrote(self, tip: str, unmerged: dict[str, list[str]]) -> set[str]:
        """The commits of `unmerged` up to `tip` written on this branch, or that it was moved forward to: neither those it was cut from
        nor those a merge brought; every one where its beginning is not kept, or nothing was written on it yet."""
        own = set() if self.cut is None else {*_line(tip, unmerged)} - _reached([self.cut], unmerged)
        return own or _reached([tip], unmerged)


def _line(tip: str, parents: dict[str, list[str]]) -> list[str]:
    """The commits of `parents` from `tip` back, by the first parent of each: those of its branch, not those its merges brought."""
    line, commit = [], tip
    while commit in parents:
        line.append(commit)
        commit = next(iter(parents[commit]), "")
    return line


def _reached(tips: list[str], parents: dict[str, list[str]]) -> set[str]:
    """The commits of `parents` (each with its parents) reached from `tips`, themselves included."""
    reached, ahead = set(), [*tips]
    while ahead:
        if (commit := ahead.pop()) in parents and commit not in reached:
            reached.add(commit)
            ahead += parents[commit]
    return reached


def _runs(rounds: list[Round]) -> str:
    return ", ".join(dict.fromkeys(entry.run_id[:8] for entry in rounds))


def turn_of(asker: str | None) -> str | None:
    """Which turn of run `asker` asks: the queue item that began it (its newest one no longer pending: each turn after its
    first begins with one), else its first; None for the person. A message still waiting is no turn yet. Read without its
    record lock (the queue file is replaced whole): a caller holding other runs' locks (`messaging.queue_message`) never
    takes a third."""
    if asker is None:
        return None
    begun = [item for item in agent_queue.items_locked(asker) if item.state != "pending"]
    return begun[-1].id if begun else "first"


def _rounds(raw: bytes | None) -> list[Round]:
    """The ledger as written; an unreadable one, or entry, reads as none (a lost count never refuses anyone)."""
    try:
        entries = json.loads(raw) if raw else []
    except ValueError:
        return []
    found = []
    for entry in entries if isinstance(entries, list) else []:
        try:
            found.append(Round.model_validate(entry))
        except ValidationError:
            continue
    return found
