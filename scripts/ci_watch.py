#!/usr/bin/env python3
"""`ci_watch.py SILENCE LIMIT LOG PROGRAM...`: runs PROGRAM, both its streams in LOG, and ends it when it hangs or runs too long, saying which.

Hung: LOG did not grow for SILENCE seconds (`pytest -v` names each test as it begins, so one test holds the run). Too slow: still
writing after LIMIT seconds. 2026-12-28 and 29: a limit on the whole run alone cut parts that were only slow, in the middle of
whichever test was on, and said « hung ». Exit status: PROGRAM's own, or 124 when it was ended. Standard library only."""

import os
from pathlib import Path
import signal
import subprocess
import sys
import time

WINDOWS = os.name == "nt"
PROCESSES = (["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process | Select-Object ProcessId, ParentProcessId, Name, CommandLine"
              " | Format-Table -AutoSize -Wrap | Out-String -Width 300"] if WINDOWS else ["ps", "-eo", "pid,ppid,etime,args"])


def _end(process: subprocess.Popen) -> None:
    """The program and all it started."""
    if WINDOWS:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], check=False, capture_output=True)
    else:
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()


def watch(silence: float, limit: float, log: Path, program: list[str]) -> int:
    with log.open("wb") as written:
        process = subprocess.Popen(program, stdin=subprocess.DEVNULL, stdout=written, stderr=subprocess.STDOUT, start_new_session=not WINDOWS)
        began = grew = time.monotonic()
        size, ended = 0, None
        while ended is None and process.poll() is None:
            time.sleep(min(1.0, silence / 10))
            now, grown = time.monotonic(), os.fstat(written.fileno()).st_size
            if grown != size:
                size, grew = grown, now
            if now - grew > silence:
                ended = f"hung: it wrote nothing for {silence:g} s"
            elif now - began > limit:
                ended = f"too slow: still writing after {limit:g} s, it did not hang"
        if ended:
            subprocess.run(PROCESSES, check=False, stdin=subprocess.DEVNULL, stdout=written, stderr=subprocess.STDOUT)
            _end(process)
    sys.stdout.buffer.write(log.read_bytes())
    sys.stdout.flush()
    if ended is None:
        return process.returncode
    print(f"\n::error title=tests ended early::{ended}. The test in progress is the last one named in {log.name}.", flush=True)
    return 124


if __name__ == "__main__":
    if len(sys.argv) < 5:
        raise SystemExit(__doc__)
    raise SystemExit(watch(float(sys.argv[1]), float(sys.argv[2]), Path(sys.argv[3]), sys.argv[4:]))
