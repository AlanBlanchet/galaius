"""How long this computer has spent suspended (asleep, hibernated), read from the operating system's own clocks."""

import ctypes
import sys
import time
from collections.abc import Callable
from typing import ClassVar


class SuspendClock:
    """Seconds this computer spent suspended since it booted (`seconds`): a clock that runs through a suspend minus the
    same clock stopped in it. A process that answered nothing for minutes on a loaded PC reads no suspend; a lid closed a
    minute reads 60 s. The pair is picked once, by a trial read (`_pair`); an operating system without one, or whose
    clocks refuse a read, reads 0: never a suspend, and a dead link after a sleep is then the keepalive's to find."""

    _read: ClassVar[Callable[[], float] | None] = None

    @staticmethod
    def _windows() -> float:
        """Interrupt time with and without the time suspended (100 ns units, Windows 10 and later)."""
        biased, unbiased = ctypes.c_ulonglong(), ctypes.c_ulonglong()
        kernel = ctypes.windll.kernel32
        kernel.QueryInterruptTime(ctypes.byref(biased))
        if not kernel.QueryUnbiasedInterruptTime(ctypes.byref(unbiased)):
            raise OSError("QueryUnbiasedInterruptTime failed")
        return (biased.value - unbiased.value) / 1e7

    @classmethod
    def _pair(cls) -> Callable[[], float]:
        candidates: list[Callable[[], float]] = []
        if hasattr(time, "CLOCK_BOOTTIME"):         # Linux: BOOTTIME runs through a suspend, MONOTONIC stops
            candidates.append(lambda: time.clock_gettime(time.CLOCK_BOOTTIME) - time.clock_gettime(time.CLOCK_MONOTONIC))
        if hasattr(time, "CLOCK_UPTIME_RAW") and hasattr(time, "CLOCK_MONOTONIC_RAW"):   # macOS: MONOTONIC_RAW runs through a sleep, UPTIME_RAW stops
            candidates.append(lambda: time.clock_gettime(time.CLOCK_MONOTONIC_RAW) - time.clock_gettime(time.CLOCK_UPTIME_RAW))
        if sys.platform == "win32":
            candidates.append(cls._windows)
        for read in candidates:
            try:
                read()
            except (OSError, AttributeError):       # a clock this kernel refuses, a function this Windows lacks
                continue
            return read
        return lambda: 0.0

    @classmethod
    def seconds(cls) -> float:
        if cls._read is None:
            cls._read = cls._pair()
        return cls._read()
