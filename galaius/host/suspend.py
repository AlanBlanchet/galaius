"""How long this computer has spent suspended (asleep, hibernated), read from the operating system's own clocks."""

import ctypes
import sys
import time


class SuspendClock:
    """Seconds this computer spent suspended since it booted (`seconds`): a clock that runs through a suspend minus one
    that stops in it. A process that answered nothing for minutes on a loaded PC reads no suspend; a lid closed a minute
    reads 60 s. Each pair is read stopping-clock LAST, so a read cut by the scheduler only ever under-counts a suspend.
    An operating system without such a pair reads 0: never a suspend."""

    @classmethod
    def seconds(cls) -> float:
        if hasattr(time, "CLOCK_BOOTTIME"):         # Linux: BOOTTIME runs through a suspend, MONOTONIC stops
            running = time.clock_gettime(time.CLOCK_BOOTTIME)
            return running - time.clock_gettime(time.CLOCK_MONOTONIC)
        if hasattr(time, "CLOCK_UPTIME_RAW"):       # macOS: MONOTONIC runs through a sleep, UPTIME_RAW stops
            running = time.clock_gettime(time.CLOCK_MONOTONIC)
            return running - time.clock_gettime(time.CLOCK_UPTIME_RAW)
        if sys.platform == "win32":                 # Windows: monotonic (performance counter / tick count) runs through, unbiased interrupt time stops
            running, stopping = time.monotonic(), ctypes.c_ulonglong()
            if ctypes.windll.kernel32.QueryUnbiasedInterruptTime(ctypes.byref(stopping)):
                return running - stopping.value / 1e7  # 100 ns units
        return 0.0
