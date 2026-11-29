"""A dispatcher with nothing to do but wait hands itself to the native keeper (`rust/front`, `hub park`) and its
~300 MB are gone while its turns run.

It execs the keeper in its own process: the same pid and start time (the queues naming it stay true) and the same
children (the turns running, each turn's error output on an inherited descriptor). The keeper collects nothing: when a
child ends, a run is handed to this dispatcher, or a turn waiting for a place may start, it execs
`agent_queue --serve TOKEN --resume STATE` back into this process, which waits on the same children again and settles
them. It parks only while every dispatch thread does nothing but wait: on a running turn, or asleep between two looks
for a place. `Parking.gate` is held by whoever changes that and by the exec, so an exec never cuts a turn's ending.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress

from pydantic import BaseModel, ConfigDict

log = logging.getLogger(__name__)


class Turn(BaseModel):
    """A running turn a parked dispatcher keeps: its child, and what settles it once it ends."""

    model_config = ConfigDict(frozen=True)

    run_id: str
    item_id: str
    pid: int
    raw_index: int
    lifecycle_token: str
    #: The turn's error output (an unlinked file): its descriptor, kept across the exec.
    stderr_fd: int


class Kept(BaseModel):
    """What a parked dispatcher holds, handed to the keeper and by it to the Python that resumes."""

    model_config = ConfigDict(frozen=True)

    token: str
    turns: tuple[Turn, ...] = ()
    #: Runs whose next turn only waits for a place on this computer.
    queued: tuple[str, ...] = ()


class Parking:
    """This process's dispatch threads at rest. One per process (`PARKING`)."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.gate = threading.Lock()
        self._clock = clock
        self._turns: dict[str, Turn] = {}
        self._queued: set[str] = set()
        #: Children collected: a turn registered after its child was is none to keep.
        self._collected: set[int] = set()
        self._collecting = 0
        self._working: frozenset[str] = frozenset()
        #: Since when nothing but waiting went on.
        self._since: float | None = None
        self._never = False

    def never(self) -> None:
        """This process stays as it is from now on (it has no keeper to become)."""
        self._never = True

    def running(self, turn: Turn, *, ended: Callable[[], bool]) -> None:
        """`turn`'s thread now only waits for its child, unless that child `ended` or is being collected."""
        with self.gate:
            if turn.pid not in self._collected and not ended():
                self._turns[turn.run_id] = turn
                self._since = None

    def rest(self, run_id: str, seconds: float) -> None:
        """Run `run_id`'s thread asleep between two looks for a place: it may be parked meanwhile."""
        with self.gate:
            self._queued.add(run_id)
        time.sleep(seconds)
        with self.gate:
            self._queued.discard(run_id)

    @contextmanager
    def reaping(self, pid: int) -> Iterator[None]:
        """Around the collection of turn child `pid`: waits for its exit without collecting it (a keeper then finds it
        still there), and holds this process awake until the block has recorded how the turn ended."""
        if hasattr(os, "waitid"):
            with suppress(ChildProcessError, OSError, TypeError):   # collected already, or no child of this process
                os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT)
        with self.gate:
            self._turns = {run_id: turn for run_id, turn in self._turns.items() if turn.pid != pid}
            self._collected.add(pid)
            self._collecting += 1
            self._since = None
        try:
            yield
        finally:
            with self.gate:
                self._collecting -= 1

    def kept(self, token: str, working: set[str], handed: set[str], *, after: float) -> Kept | None:
        """What dispatcher `token` may be parked with now, `gate` held: each of its `working` threads at rest, no run of
        `handed` without one, no turn being collected, and so for `after` seconds. None: not now."""
        if frozenset(working) != self._working:
            self._working, self._since = frozenset(working), None
        turns = {run_id: turn for run_id, turn in self._turns.items() if run_id in working}
        queued = self._queued & working
        if self._never or not working or self._collecting or not handed <= working or set(turns) | queued != working:
            return None
        now = self._clock()
        if self._since is None:
            self._since = now
        if now - self._since < after:
            return None
        return Kept(token=token, turns=tuple(turns[run_id] for run_id in sorted(turns)), queued=tuple(sorted(queued - set(turns))))

    def hand_over(self, kept: Kept, command: list[str]) -> None:
        """This process becomes `command`, the keeper of `kept`, `gate` held. Returns only by raising, nothing changed but
        that it stays as it is from now on."""
        for turn in kept.turns:
            os.set_inheritable(turn.stderr_fd, True)
        try:
            for stream in (sys.stdout, sys.stderr):
                with suppress(OSError, ValueError, AttributeError):
                    stream.flush()
            os.execv(command[0], command)
        except OSError:
            self.never()
            for turn in kept.turns:
                os.set_inheritable(turn.stderr_fd, False)
            raise


PARKING = Parking()
