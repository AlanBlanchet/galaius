"""A frozen test process names the line that froze it (`tests/support/stuck.py`), on every system the suite runs on."""

from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
#: The process of a test: the guard armed, the machine link's use of the same timer, then what freezes it. `hold` keeps the interpreter
#: lock (PyDLL never lets it go), so no Python thread of that process, pytest-timeout's included, runs any more.
PROCESS = """
import ctypes, faulthandler, sys, threading, time
from tests.support.stuck import StuckGuard

def hold(seconds):
    if sys.platform == "win32":
        ctypes.PyDLL("kernel32").Sleep(int(seconds * 1000))
    else:
        ctypes.PyDLL(None).sleep(int(seconds))

def a_link_came_and_went(stalls):
    faulthandler.dump_traceback_later(10, file=stalls)
    faulthandler.dump_traceback_later(10, file=stalls)
    faulthandler.cancel_dump_traceback_later()

def the_line_that_froze():
    hold(60)

def a_link_that_beats_for_ever(stalls):
    while True:
        faulthandler.dump_traceback_later(10, file=stalls)
        time.sleep(0.2)

guard = StuckGuard(sys.stderr.fileno(), seconds=2, ends=True)
guard.install()
guard.arm()
threading.Timer(0.5, lambda: print("a Python timer ran", flush=True)).start()
with open(sys.argv[2], "w") as stalls:
    a_link_came_and_went(stalls)
    {"frozen": the_line_that_froze, "beating": lambda: a_link_that_beats_for_ever(stalls)}[sys.argv[1]]()
"""


@pytest.mark.parametrize(("how", "named", "said"), [("frozen", "the_line_that_froze", ""), ("beating", "a_link_that_beats_for_ever", "a Python timer ran")])
def test_a_frozen_test_process_names_its_line_after_a_link_took_the_timer(tmp_path, how, named, said):
    ended = subprocess.run([sys.executable, "-c", PROCESS, how, str(tmp_path / "stalls.txt")], capture_output=True, text=True, timeout=45, cwd=ROOT)
    assert ended.returncode == 1 and ended.stderr.startswith("Timeout (") and named in ended.stderr, ended.stderr
    assert ended.stdout.strip() == said   # frozen: the lock really was held, no Python thread could have said it


def test_a_test_that_ends_in_time_writes_nothing(tmp_path):
    ended = subprocess.run([sys.executable, "-c", PROCESS.split("with open")[0] + "faulthandler.cancel_dump_traceback_later(); guard.remove()"], capture_output=True, text=True, timeout=45,
                           cwd=ROOT)
    assert (ended.returncode, ended.stderr) == (0, "")
