"""A test that never ends says where every thread stands, whatever holds the process."""

import faulthandler

#: Seconds after which a test still running has every thread's stack written to the run's error stream: past a unit
#: test's own limit (`timeout` in pyproject.toml); a test marked longer is given its own limit and a minute (`tests/conftest.py`).
STUCK_SECONDS = 300


class StuckGuard:
    """faulthandler's timer, armed anew for each test. A process has one such timer, its last caller's: nothing in galaius takes it. What freezes
    inside faulthandler itself no timer of this process says: `scripts/ci_watch.py` ends a silent run from outside."""

    def __init__(self, stream: int, seconds: float | None = None, ends: bool = False) -> None:
        #: `ends`: the process ends once its stacks are written (CI: a part that hangs fails there and then).
        self.stream, self._seconds, self.ends = stream, seconds, ends

    def arm(self, at_least: float = 0) -> None:
        """A test begins: a whole limit of its own."""
        faulthandler.dump_traceback_later(max(STUCK_SECONDS if self._seconds is None else self._seconds, at_least), file=self.stream, exit=self.ends)

    def off(self) -> None:
        faulthandler.cancel_dump_traceback_later()
