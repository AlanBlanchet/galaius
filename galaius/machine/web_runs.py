"""The runs this computer started for the web (`WebRuns`): the only ones, with what they launched, a web request may read,
message or stop."""

import asyncio
import json
import logging
import math
import os
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import ClassVar, Generic, TypeVar
from uuid import UUID

from galaius_core import AgentRefused, AgentRunKind, AgentTouchScope, FolderState, AgentStartRequest, StopActor, WebFull, WebLimited, WebLoad, listed_role
from pydantic import BaseModel, ConfigDict

from galaius.agents import registry as reg
from galaius.host.atomic_file import replace_held_open
from galaius.host.file_lock import exclusive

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
    however many agents work at once, since the web may learn a conversation's program from this list alone (2026-11-02: one
    month old, 1,500 agents since, the web lost its program and refused his subscription switch)."""
    runs = reg.newest_first(forest)
    present = {run.run_id for run in runs}
    active = {root: last_active(tree) for root, tree in forest.items()}
    ranked = (*(root for root in sorted(forest, key=active.__getitem__, reverse=True) if root in present),
              *(run.run_id for run in runs if run.status in HELD), *(run.run_id for run in runs))
    kept = set(list(dict.fromkeys(ranked))[:most])
    return [run for run in runs if run.run_id in kept]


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

    @classmethod
    def in_folder(cls, folder: Path) -> "WebRuns":
        """The file the runner whose machine file is in `folder` keeps them in."""
        return cls(path=folder / "machine-agent-runs.json")

    def read(self) -> tuple[WebRun, ...]:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return ()
        return tuple(WebRun.model_validate(item) for item in raw)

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

    def run(self, run_id: str) -> reg.AgentRun | None:
        """One of these runs or a run it launched, as `runs` lists it (`reg.tree_run`); None: neither."""
        return reg.tree_run(run_id, frozenset(str(item.run_id) for item in self.here()))

    def runs(self) -> list[reg.AgentRun]:
        """These runs and every run they launched, newest first."""
        return reg.newest_first(self.forest())

    @staticmethod
    def live(forest: Mapping[str, Sequence[reg.AgentRun]]) -> int:
        """The conversations started from the web that work now in `forest` (`forest()`; one of their runs starting or
        running): one counts ONCE, whatever agents it launched (owner 2026-10-10: two conversations and their five
        sub-agents refused his third); one waiting for its owner, with nothing of it working, does not count; nor a run of a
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
        """Stops every one still working (agents switched off here): (how many stopped, how many
        could not be - each failure logged, never stopping the rest)."""
        stopped = failed = 0
        try:
            runs = self.runs()
        except (OSError, ValueError) as error:
            logger.warning("web runs unreadable; none stopped: %s", error)
            return 0, 1
        for run in runs:
            if run.status not in {"running", "waiting"}:
                continue
            try:
                stopped += bool(reg.stop(run.run_id, by=StopActor(kind="pc_switch")))
            except (OSError, RuntimeError, ValueError) as error:
                failed += 1
                logger.warning("could not stop run %s: %s", run.run_id[:8], error)
        return stopped, failed
