"""A frozen test process names the line that froze it (`tests/support/stuck.py`), on every system the suite runs on."""

from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
#: The process of a test: the guard armed, then what freezes it. `hold` keeps the interpreter
#: lock (PyDLL never lets it go), so no Python thread of that process, pytest-timeout's included, runs any more.
PROCESS = """
import ctypes, sys, threading, time
from tests.support.stuck import StuckGuard

def hold(seconds):
    if sys.platform == "win32":
        ctypes.PyDLL("kernel32").Sleep(int(seconds * 1000))
    else:
        ctypes.PyDLL(None).sleep(int(seconds))

def the_line_that_froze():
    hold(60)

guard = StuckGuard(sys.stderr.fileno(), seconds=2, ends=True)
guard.arm()
threading.Timer(0.5, lambda: print("a Python timer ran", flush=True)).start()
the_line_that_froze()
"""


def test_a_frozen_test_process_names_its_line():
    ended = subprocess.run([sys.executable, "-c", PROCESS], capture_output=True, text=True, timeout=45, cwd=ROOT)
    assert ended.returncode == 1 and ended.stderr.startswith("Timeout (") and "the_line_that_froze" in ended.stderr, ended.stderr
    assert not ended.stdout.strip()   # the lock really was held: no Python thread could have said it


def test_a_test_that_ends_in_time_writes_nothing():
    ended = subprocess.run([sys.executable, "-c", PROCESS.removesuffix("the_line_that_froze()\n") + "guard.off()"], capture_output=True, text=True, timeout=45, cwd=ROOT)
    assert (ended.returncode, ended.stderr) == (0, "")
