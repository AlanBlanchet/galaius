"""The runs this computer started for the web (`WebRuns`): the only ones, with what they launched, a web request may read,
message or stop."""

import asyncio
import json
import logging
import math
import os
import threading
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import ClassVar, Generic, TypeVar
from uuid import UUID

from galaius_core import AGENT_TOUCH_SCOPES, AgentRefused, AgentRunKind, AgentTouchScope, FolderState, AgentStartRequest, StopActor, WebFull, WebLimited, WebLoad, listed_role
from pydantic import BaseModel, ConfigDict, PrivateAttr

from galaius.agents import registry as reg
from galaius.host.atomic_file import replace_held_open
from galaius.host.file_lock import exclusive
from galaius.host.file_stamp import StampedReads
from galaius.host.processes import end_process_tree

logger = logging.getLogger(__name__)
T = TypeVar("T")

#: A run's statuses while it works (`waiting` for its owner is not working).
WORKING = frozenset({"starting", "running"})
#: A run he follows now: at work, or waiting for his answer.
HELD = WORKING | {"waiting"}


def last_active(tree: Sequence[reg.AgentRun]) -> float:
    """When a conversation's tree last did something: now (`inf`) while one of its runs works or waits for him."""
    return max((math.inf if run.status in HELD else run.finished_at or run.started_at for run in tree), default=0.0)


def listed(forest: Mapping[str, Sequence[reg.AgentRun]], most: int) -> list[reg.AgentRun]:
    """The runs of `forest` (`reg.forest`) a list answer carries, at most `most`, newest first. First the conversations
    (`forest`'s roots), the last active first (one at work or waiting for him before any), then every other run at work
    or waiting, then the newest of the rest: a conversation he uses stays listed whatever it or another launched and
    however many agents work at once, since the web may learn a conversation's program from this list alone (an old
    conversation past many agents: the web lost its program and refused a subscription switch)."""
    runs = reg.newest_first(forest)
    present = {run.run_id for run in runs}
    active = {root: last_active(tree) for root, tree in forest.items()}
    ranked = (*(root for root in sorted(forest, key=active.__getitem__, reverse=True) if root in present),
              *(run.run_id for run in runs if run.status in HELD), *(run.run_id for run in runs))
    kept = set(list(dict.fromkeys(ranked))[:most])
    return [run for run in runs if run.run_id in kept]


class OlderRuns(BaseModel):
    """One asker's place among the runs of a PC's conversations its list has no room for (`listed`): handed on beside the
    list a page at a time (`handed`), so each one's copy can be taken off this PC — newest first, the next page once
    `EVERY` passed since this one was first handed, the first again after the last. The pace is this PC's own, however
    often it is asked: at most `PAGE` runs, launchers included, per `EVERY` (2026-12-22, one PC: 2,609 such runs of
    405 KB on average made a round of 178 pages, about 3 h at 6 MB read a minute; a round whose copies are all taken
    reads nothing here). Where its page starts is kept in a file (`kept`): a client that starts again hands that page
    again, then goes on (same day: three client releases in two hours each began the round anew, its oldest runs never
    reached)."""

    PAGE: ClassVar[int] = 20
    EVERY: ClassVar[float] = 60.0
    clock: ClassVar[Callable[[], float]] = staticmethod(time.monotonic)

    #: The page being handed (each run by its conversation and its id, newest first), since when, and the last run's place
    #: in the round (`_place`).
    page: tuple[tuple[str, str], ...] = ()
    since: float | None = None
    after: tuple[float, str] | None = None
    #: The file every asker's place is kept in and this asker's name in it (`WebRuns.older`): the place its page being
    #: handed starts after, absent at a round's first page. None: kept nowhere, a round starts anew with its process.
    kept: tuple[Path, str] | None = None
    #: Lists are answered on threads: the fields above move together, under this.
    _lock: threading.Lock = PrivateAttr(default_factory=threading.Lock)

    @staticmethod
    def _place(run: reg.AgentRun) -> tuple[float, str]:
        """Where `run` stands in a round: the end of its last turn, the latest first."""
        return -(run.finished_at if run.finished_at is not None else run.started_at), run.run_id

    @staticmethod
    def _with_launchers(run: reg.AgentRun, root: str, tree: Mapping[str, reg.AgentRun], shown: Collection[str], most: int) -> list[reg.AgentRun] | None:
        """`run` then each run between it and its conversation `root` that `shown` lacks, the nearest first: what its
        reader needs to find whose it is. None: its launchers do not lead to `root` among `tree`, or are more than `most`."""
        chain, seen, step = [], {run.run_id}, run
        while True:
            if step.run_id not in shown:
                chain.append(step)
            if step.run_id == root:
                return chain if len(chain) <= most else None
            parent = tree.get(step.parent_run_id) if step.parent_run_id else None
            if parent is None or parent.run_id in seen:
                return None
            seen.add(parent.run_id)
            step = parent

    @staticmethod
    def _places(file: Path) -> dict[str, tuple[float, str]]:
        """Each asker's place as `file` keeps it. A file absent, or one that reads as anything else, keeps none: a place
        only spares a round's beginning, it never refuses a list."""
        try:
            raw = json.loads(file.read_text(encoding="utf-8"))
            return {str(asker): (float(place[0]), str(place[1])) for asker, place in raw.items()}
        except (OSError, ValueError, TypeError, AttributeError, LookupError):
            return {}

    def _keep(self, start: tuple[float, str] | None) -> None:
        """`start` kept as this asker's place (None: none, its round begins). A file that cannot be written is logged and
        the page handed all the same."""
        if self.kept is None:
            return
        file, asker = self.kept
        try:
            with exclusive(os.open(file.with_suffix(".lock"), os.O_RDWR | os.O_CREAT, 0o600)):   # every asker's place is in this one file
                places = self._places(file)
                if places.get(asker) == start:
                    return
                places = {name: place for name, place in places.items() if name != asker} | ({asker: start} if start is not None else {})
                temporary = file.with_suffix(".tmp")
                with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as stream:
                    json.dump(places, stream)
                replace_held_open(temporary, file)
        except OSError as error:
            logger.warning("the place among the runs past the list is not kept in %s: %s", file.name, error)

    def handed(self, forest: Mapping[str, Sequence[reg.AgentRun]], shown: Collection[str], most: int) -> list[reg.AgentRun]:
        """The runs of `forest` (`WebRuns.forest`) handed beside a list showing `shown`, at most `most` and `PAGE`: this
        page's, each followed by the launchers `shown` lacks. Never a run of `shown`, nor one whose conversation has no
        record here (nothing says whose it is). Only a new page reads every run; the answers between two read its own."""
        most = min(most, self.PAGE)

        def chains(wanted: Mapping[str, Collection[str] | None]) -> dict[tuple[str, str], list[reg.AgentRun]]:
            """Each run named in `wanted` (by conversation; None: all of that conversation's) that `shown` lacks, with its launchers."""
            found: dict[tuple[str, str], list[reg.AgentRun]] = {}
            for root, only in wanted.items():
                tree = {run.run_id: run for run in forest.get(root, ())}
                for run_id in (tree if only is None else only) if root in tree else ():
                    if run_id in tree and run_id not in shown and (chain := self._with_launchers(tree[run_id], root, tree, shown, most)) is not None:
                        found[root, run_id] = chain
            return found

        with self._lock:
            now = self.clock()
            if self.since is None or now - self.since >= self.EVERY:
                if self.since is None and self.kept is not None:   # this process's first page: the one its last process was handing
                    self.after = self._places(self.kept[0]).get(self.kept[1])
                every = chains(dict.fromkeys(forest))
                order = sorted(every, key=lambda key: self._place(every[key][0]))
                ahead = [key for key in order if self.after is None or self._place(every[key][0]) > self.after]
                start = self.after if ahead else None
                ahead = ahead or order   # past the last: the first again
                page: list[tuple[str, str]] = []
                rows: set[str] = set()
                for key in ahead:
                    needed = rows | {step.run_id for step in every[key]}
                    if len(needed) > most:
                        break
                    page.append(key)
                    rows = needed
                self.page, self.since = tuple(page), now
                self.after = self._place(every[page[-1]][0]) if page else None
                self._keep(start if page else None)
            page = self.page
        wanted: dict[str, list[str]] = {}
        for root, run_id in page:
            wanted.setdefault(root, []).append(run_id)
        own = chains(wanted)
        found = {step.run_id: step for key in page if key in own for step in own[key]}
        return list(found.values())[:most]


#: Each asker's place among the runs a PC's list has no room for (`WebRuns.older`), per runs file: a `WebRuns` is made anew
#: at every use. What a process that starts again goes on from is in the file beside the runs file (`OlderRuns.kept`).
_OLDER: dict[tuple[Path, UUID], OlderRuns] = {}


class SharedRead(Generic[T]):
    """One blocking `read` shared by the loop's callers: at most one runs, on its own thread, and at most one waits behind it,
    which every caller arriving meanwhile joins. Each caller gets a read begun after it asked; none takes a thread of the loop's
    shared pool, nor waits for one (2026-12-09 12:33-12:41 UTC, load 40-62: 9-13 of the loop's 16 shared threads each ran its own
    scan of every run for the web's runs poll, and the link's heartbeat and reconnect waited behind them)."""

    def __init__(self, read: Callable[[], T]) -> None:
        self._read = read
        self._thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="galaius-runs-read")
        self._loop: asyncio.AbstractEventLoop | None = None
        self._running: "asyncio.Future[T] | None" = None
        self._next: "asyncio.Future[T] | None" = None

    async def __call__(self) -> T:
        if (loop := asyncio.get_running_loop()) is not self._loop:  # futures of a closed loop never end: a new loop starts clean
            self._loop, self._running, self._next = loop, None, None
        if self._next is None:
            self._next = loop.create_task(self._after(self._running))
        # One caller cancelled (its request dropped) never cancels the read the others wait on.
        return await asyncio.shield(self._next)

    async def _after(self, running: "asyncio.Future[T] | None") -> T:
        if running is not None:
            await asyncio.wait((running,))
        self._running, self._next = self._next, None
        return await asyncio.get_running_loop().run_in_executor(self._thread, self._read)


#: The runs files last read (`WebRuns.read`), each while it stands: a page following a conversation asks it several times a second.
_READ: "StampedReads[tuple[WebRun, ...]]" = StampedReads(most=16)
#: The runs poll's read per runs file (`WebRuns.snapshot`): a `WebRuns` is made anew at every use, its file is what it reads.
_SNAPSHOTS: dict[Path, "SharedRead[tuple[tuple[WebRun, ...], dict[str, list[reg.AgentRun]]]]"] = {}


class WebRun(BaseModel):
    # A field a later or earlier release keeps in the file is left aside, never a refusal of every entry it read.
    model_config = ConfigDict(extra="ignore", frozen=True)
    run_id: UUID
    root: str
    path: str = ""
    kind: AgentRunKind = "agent"
    #: A continued copy: the editor conversation it copies (its history opens the copy's transcript).
    source: UUID | None = None
    #: Started inside the machine's OS fence (`galaius.isolation.fence`).
    fenced: bool = False
    #: The start request that launched it (`AgentStartRequest.idempotent_feature`): asked again, it answers this run.
    request_id: UUID | None = None
    #: The PC that took it (`AgentReleaseRequest`): no longer listed, read, messaged or stopped here; its files kept —
    #: until a turn of it ends here after `moved_at` (`here`).
    moved_to: UUID | None = None
    #: When it was let go (`moved_to`); None: never, or let go before this was recorded.
    moved_at: float | None = None
    #: The PC it came from (`AgentImportRequest`): taken again from one, its files here are replaced.
    carried_from: str | None = None
    #: Its project folder on the PC it last ran on, as that PC packed it (`CarriedRun.left`): what its first turn here is
    #: told stayed there (`galaius.agents.turns.facts.left_behind`).
    left: FolderState | None = None
    #: When this PC took it from another (`carried_from`): its first turn here, the one no turn ended after, is told so.
    carried_at: float | None = None
    #: Placed here by another of its owner's PCs (`AgentStartSpec.placed_by`, the server's word): the PC that asked. Such a run gets no peer tools.
    placed_by: UUID | None = None
    #: The permission its start asked (`AgentStartSpec.permission`), capped by the PC's level at each turn sent from the web
    #: (`MachineAgents.rescoped`); None: the PC's level, whatever it is then.
    permission: AgentTouchScope | None = None


class WebRuns(BaseModel):
    """The runs this computer started for the web, kept in one 0600 file beside the machine config:
    the only runs (with what they launched) a web request may read, message or stop."""

    model_config = ConfigDict(frozen=True)
    path: Path
    KEEP: ClassVar[int] = 500
    #: A program told to stop closes its own tools first: this long, together, before a sign-out says one is still at work.
    STOPPED_WITHIN: ClassVar[float] = 15.0

    @classmethod
    def in_folder(cls, folder: Path) -> "WebRuns":
        """The file the runner whose machine file is in `folder` keeps them in."""
        return cls(path=folder / "machine-agent-runs.json")

    def read(self) -> tuple[WebRun, ...]:
        try:
            return _READ.get(self.path, (self.path,), lambda: tuple(WebRun.model_validate(item) for item in json.loads(self.path.read_text(encoding="utf-8"))))
        except FileNotFoundError:
            return ()

    def started_by(self, request_id: UUID) -> WebRun | None:
        """The run start request `request_id` launched here, if any."""
        return next((run for run in self.read() if run.request_id == request_id), None)

    def here(self) -> tuple[WebRun, ...]:
        """These runs but those moved to another PC (`WebRun.moved_to`) — one that took a turn here after it was let go
        (its agents' reports, a message through this PC) is this PC's again: listed, so its server pins it here rather
        than serve the other PC's older copy."""
        def worked(run: WebRun) -> bool:
            record = reg.get_run(str(run.run_id)) if run.moved_at is not None else None
            return record is not None and (record.status in WORKING or (record.finished_at or 0) > (run.moved_at or 0))
        return tuple(run for run in self.read() if run.moved_to is None or worked(run))

    def entry(self, run_id: UUID) -> WebRun | None:
        return next((run for run in self.read() if run.run_id == run_id), None)

    def add(self, run: WebRun) -> None:
        """`run` kept, in place of the entry for the same run when there is one (a conversation coming back)."""
        descriptor = os.open(self.path.with_suffix(".lock"), os.O_RDWR | os.O_CREAT, 0o600)
        with exclusive(descriptor):
            kept = (*(item for item in self.read() if item.run_id != run.run_id), run)[-self.KEEP:]
            temporary = self.path.with_suffix(".tmp")
            handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                json.dump([item.model_dump(mode="json") for item in kept], stream)
            replace_held_open(temporary, self.path)

    def rehome(self, root: str, names: frozenset[str], to: str) -> int:
        """Every run started in one of `names` under agent root `root` now under `to` (its folder moved there,
        `galaius.machine.projects.relocate`); how many."""
        descriptor = os.open(self.path.with_suffix(".lock"), os.O_RDWR | os.O_CREAT, 0o600)
        with exclusive(descriptor):
            runs = self.read()
            moved = [item.model_copy(update={"root": to}) if item.root == root and item.path.split("/")[0] in names else item for item in runs]
            count = sum(1 for before, after in zip(runs, moved, strict=True) if before is not after)
            if count:
                temporary = self.path.with_suffix(".tmp")
                handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(handle, "w", encoding="utf-8") as stream:
                    json.dump([item.model_dump(mode="json") for item in moved], stream)
                replace_held_open(temporary, self.path)
            return count

    def forest(self) -> dict[str, list[reg.AgentRun]]:
        """Each of these runs with every run it launched (`reg.forest`), as the launcher's registry has them now."""
        return reg.forest(frozenset(str(item.run_id) for item in self.here()))

    async def snapshot(self) -> tuple[tuple[WebRun, ...], dict[str, list[reg.AgentRun]]]:
        """`read()` and `forest()` together, one read shared by every caller asking meanwhile (`SharedRead`): the web polls them
        every few seconds, and on a loaded PC one scan outlasts the poll."""
        shared = _SNAPSHOTS.setdefault(self.path, SharedRead(lambda: (self.read(), self.forest())))
        return await shared()

    def older(self, asker: UUID) -> OlderRuns:
        """`asker`'s place among the runs a list here has no room for, kept from one of its lists to the next, and in a
        0600 file beside this one from one process to the next."""
        if (place := _OLDER.get(key := (self.path, asker))) is None:
            place = _OLDER.setdefault(key, OlderRuns(kept=(self.path.with_suffix(".older.json"), str(asker))))
        return place

    def run(self, run_id: str) -> reg.AgentRun | None:
        """The run a web request may read, message or stop: one of these or a run it launched (`reg.tree_run`), or the same of
        a run that took over from one (`reg.with_successors`): a conversation started from the web goes on in new runs (its
        context full, another login), none of them in this file. The one rule for every act, since the page lists those runs
        too (2026-12-23: both files of a mail were refused; 2026-12-24: an agent at work, pressed, opened on a refusal).
        None: neither."""
        started = frozenset(str(item.run_id) for item in self.here())
        return reg.tree_run(run_id, started) or reg.tree_run(run_id, reg.with_successors(started))

    def asked(self, run_id: str) -> AgentTouchScope | None:
        """The permission the start behind `run_id` asked (`WebRun.permission`): its own entry's, else the narrowest of the starts it
        comes from by the links `run` follows (launched by one, or by a run that took over from one). A conversation started
        read only stays so in the runs it goes on in and in its agents. None: none asked."""
        runs = self.read()
        if (own := next((item for item in runs if str(item.run_id) == run_id), None)) is not None:
            return own.permission
        above = (item.permission for item in runs if item.permission is not None
                 and reg.tree_run(run_id, reg.with_successors(frozenset({str(item.run_id)}))) is not None)
        return min(above, key=AGENT_TOUCH_SCOPES.index, default=None)

    def runs(self) -> list[reg.AgentRun]:
        """These runs and every run they launched, newest first."""
        return reg.newest_first(self.forest())

    @staticmethod
    def live(forest: Mapping[str, Sequence[reg.AgentRun]]) -> int:
        """The conversations started from the web that work now in `forest` (`forest()`; one of their runs starting or
        running): one counts ONCE, whatever agents it launched (else a few conversations and their
        sub-agents refuse the next one); one waiting for its owner, with nothing of it working, does not count; nor a run of a
        tool of the web's own UI (`UI_ROLES`: a question to the blob), which is none of his conversations."""
        return sum(1 for root, runs in forest.items()
                   if any(run.status in WORKING for run in runs) and listed_role(next((run.agent for run in runs if run.run_id == root), None)))

    def load(self, request: WebLimited, forest: Mapping[str, Sequence[reg.AgentRun]]) -> WebLoad:
        """The conversations started from the web working here, counted in `forest` (`forest()`), against how many may at
        once, as `request` carries it from the web (`WebLimited.web_conversations`, each with whatever agents it launched;
        the web reads it)."""
        return WebLoad(working=self.live(forest), limit=request.web_conversations)

    def refuse_full(self, request: WebLimited) -> None:
        """Refuses one more start while as many conversations started from the web as `request` allows work here; never a
        run of a tool of the web's own UI (a question to the blob: no conversation of his, `UI_ROLES`). Nothing here caps how
        many of those start at once but the web's start rate limit: the blob role has no tools and runs read_only."""
        if listed_role(request.role if isinstance(request, AgentStartRequest) else None) and (load := self.load(request, self.forest())).full:
            raise AgentRefused(WebFull(web=load), f"{load.working} conversations started from the web are already working on this computer (at most {load.limit}); stop one first")

    @staticmethod
    def working(forest: Mapping[str, Sequence[reg.AgentRun]]) -> bool:
        """One of the runs of `forest` (`forest()`, `snapshot()`), or a run it launched, is starting or running now (waiting for its
        owner is not working)."""
        return any(run.status in WORKING for runs in forest.values() for run in runs)

    def stop_live(self) -> tuple[int, int]:
        """Stops every one still working, and those of the runs that took over from one (`reg.with_successors`): agents
        switched off here, or this computer signed out. (how many stopped, how many could not be - each failure logged,
        never stopping the rest)."""
        stopped = failed = 0
        try:
            runs = reg.newest_first(reg.forest(reg.with_successors(frozenset(str(item.run_id) for item in self.here()))))
        except (OSError, ValueError) as error:
            logger.warning("web runs unreadable; none stopped: %s", error)
            return 0, 1
        for run in runs:
            if run.status not in HELD:
                continue
            try:
                stopped += bool(reg.stop(run.run_id, by=StopActor(kind="pc_switch")))
            except (OSError, RuntimeError, ValueError) as error:
                failed += 1
                logger.warning("could not stop run %s: %s", run.run_id[:8], error)
        return stopped, failed

    def _kin(self) -> list[reg.AgentRun]:
        """Every run of the conversations listed here, one moved to another PC since included: what each launched, and what took
        over from one under the same session or none. When the list does not read, every run recorded under no session: which of
        them were its own is not known, and it is being put away."""
        records = reg._stored_records()
        by_id = {run.run_id: run for run in records}
        try:
            found = {str(item.run_id) for item in self.read()}
        except (OSError, ValueError) as error:
            logger.warning("the web's list of runs does not read: %s", error)
            found = {run.run_id for run in records if run.session_id is None}
        fresh = found
        while fresh:
            after = {last.run_id for run_id in fresh if (run := by_id.get(run_id)) is not None for taker in run.takers
                     if (last := by_id.get(taker)) is not None and last.session_id in (None, run.session_id)}
            fresh = (after | {run.run_id for run in records if run.parent_run_id in fresh or run.root_run_id in fresh}) - found
            found |= fresh
        return [run for run in records if run.run_id in found]

    def name_session(self, session: str) -> bool:
        """Every run of the conversations listed here (`_kin`) recorded under no session (one an older galaius took from another
        PC, and what followed it) recorded under `session`: whose it is stays known once this list is put away. Looked at until
        none is left: a run one of them launches meanwhile takes its launcher's. Whether there was any."""
        named: set[str] = set()
        while bare := [run.run_id for run in self._kin() if run.session_id is None and run.run_id not in named]:
            for run_id in bare:
                reg.name_session(run_id, session)
            named.update(bare)
        return bool(named)

    def stop_every(self, session: str) -> tuple[str, ...]:
        """This computer leaves the account that started them: every run recorded under a session starting with `session`, on this
        list or not, and those of the runs it lists, stopped when it works, when a message is about to start it, or when its
        process lives on (told to stop at an earlier try, or resting on what its last turn left running). The ids of those
        still working `STOPPED_WITHIN` seconds after they were asked to stop."""
        from galaius.agents import agent_queue   # circular: its dispatcher's line reads this list
        listed, alive = {run.run_id for run in self._kin()}, []
        for known in reg.list_runs():
            if known.run_id not in listed and not (known.session_id or "").startswith(session):
                continue
            if known.status not in HELD and not known.process_running() and not any(
                    item.state in agent_queue.ACTIVE for item in agent_queue.items_seen(known.run_id)):
                continue
            try:
                with reg.record_lock(known.run_id):   # a turn being started holds it until the run reads at work
                    run = reg.get_run(known.run_id)
                if run is not None and run.status in HELD:
                    reg.stop(run.run_id, by=StopActor(kind="pc_switch"))
                    run = reg.get_run(run.run_id)
                elif run is not None and run.process_running():
                    end_process_tree(run.pid)
                if run is not None:
                    alive.append(run.run_id)
            except (OSError, RuntimeError, ValueError) as error:
                logger.warning("could not stop run %s: %s", known.run_id[:8], error)
                alive.append(known.run_id)
        until = time.monotonic() + self.STOPPED_WITHIN
        while alive := [run_id for run_id in alive if (run := reg.get_run(run_id)) is not None and run.process_running()]:
            if time.monotonic() > until:
                break
            time.sleep(0.1)
        return tuple(alive)
