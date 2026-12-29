"""A test that never ends says where every thread stands, whatever holds the process."""

import faulthandler
import os
import time
from typing import IO

#: Seconds after which a test still running has every thread's stack written to the run's error stream: past a unit
#: test's own limit (`timeout` in pyproject.toml); a test marked longer is given its own limit and a minute (`tests/conftest.py`).
STUCK_SECONDS = 300


class StuckGuard:
    """Holds faulthandler's timer for the suite. A process has ONE such timer, its last caller's, and the machine link takes it too
    (`MachineRunner._watch_loop_lag`: armed anew every second, cancelled as the link ends): 2026-12-29 a Windows part froze twice in tests that open a
    link and wrote nothing, the suite's own timer gone since that link's first second. Here whoever cancels it gives it back to the suite.

    While a link holds it, that link's own dump (10 s) is what is written, in its `loop-stalls` file; past the suite's limit a link still
    beating is said at its next beat. What freezes inside faulthandler itself no timer of this process says: CI reads the process from outside."""

    def __init__(self, stream: int, seconds: float | None = None, ends: bool = False) -> None:
        #: `ends`: the process ends once its stacks are written (CI: a frozen part fails there and then).
        self.stream, self._seconds, self.ends = stream, seconds, ends
        self._limit = self.seconds
        self._later, self._cancel, self._until = faulthandler.dump_traceback_later, faulthandler.cancel_dump_traceback_later, None

    @property
    def seconds(self) -> float:
        return STUCK_SECONDS if self._seconds is None else self._seconds

    def install(self) -> None:
        faulthandler.dump_traceback_later, faulthandler.cancel_dump_traceback_later = self._taken, self._given_back

    def remove(self) -> None:
        self.off()
        faulthandler.dump_traceback_later, faulthandler.cancel_dump_traceback_later = self._later, self._cancel

    def arm(self, at_least: float = 0) -> None:
        """A test begins: a whole limit of its own, whoever held the timer."""
        self._limit = max(self.seconds, at_least)
        self._until = time.monotonic() + self._limit
        self._later(self._limit, file=self.stream, exit=self.ends)

    def off(self) -> None:
        self._until = None
        self._cancel()

    def _taken(self, timeout: float, repeat: bool = False, file: IO[str] | int | None = None, exit: bool = False) -> None:
        self._said_if_late()
        self._later(timeout, repeat=repeat, **({} if file is None else {"file": file}), exit=exit)

    def _given_back(self) -> None:
        self._cancel()
        self._said_if_late()
        if self._until is not None:
            self._later(max(0.001, self._until - time.monotonic()), file=self.stream, exit=self.ends)

    def _said_if_late(self) -> None:
        if self._until is None or time.monotonic() < self._until:
            return
        self._until = None
        os.write(self.stream, f"Timeout ({self._limit:g} s)!\n".encode())
        faulthandler.dump_traceback(file=self.stream, all_threads=True)
        if self.ends:
            os._exit(1)
