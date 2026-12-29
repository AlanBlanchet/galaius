"""The watchdog of a CI part (`scripts/ci_watch.py`) tells a slow run from a hung one, and leaves nothing it ended running."""

from pathlib import Path
import subprocess
import sys

import pytest

WATCH = Path(__file__).resolve().parents[2] / "scripts" / "ci_watch.py"
TALKS = "import time\nfor n in range({n}):\n    print('test', n, flush=True); time.sleep(0.2)\nprint('all ran', flush=True)\nraise SystemExit({code})"


@pytest.mark.parametrize(("program", "silence", "limit", "status", "said"), [
    (TALKS.format(n=15, code=0), 2, 60, 0, "all ran"),   # runs longer than the silence allowed, and never is silent
    (TALKS.format(n=1, code=1), 30, 60, 1, "all ran"),   # its own status: failed tests stay failed
    (TALKS.format(n=500, code=0), 30, 3, 124, "too slow: still writing after 3 s"),
    ("import time\nprint('test that holds', flush=True)\ntime.sleep(60)", 3, 60, 124, "hung: it wrote nothing for 3 s"),
], ids=["slow", "failed", "too-slow", "hung"])
def test_a_run_is_ended_for_what_it_did(tmp_path, program, silence, limit, status, said):
    ended = subprocess.run([sys.executable, str(WATCH), str(silence), str(limit), str(tmp_path / "part.log"), sys.executable, "-c", program],
                           capture_output=True, text=True, timeout=45)
    assert ended.returncode == status and said in ended.stdout, ended.stdout[-2000:] + ended.stderr[-2000:]
    assert ("::error" in ended.stdout) == (status == 124)


def test_what_a_hung_run_started_ends_with_it(tmp_path):
    mark = tmp_path / "child-outlived"
    child = f"import time, pathlib; time.sleep(8); pathlib.Path({str(mark)!r}).touch()"
    program = f"import subprocess, sys\nprint('begins', flush=True)\nsubprocess.run([sys.executable, '-c', {child!r}])"
    subprocess.run([sys.executable, str(WATCH), "2", "60", str(tmp_path / "part.log"), sys.executable, "-c",
                    program], capture_output=True, timeout=45, check=False)
    with pytest.raises(subprocess.TimeoutExpired):
        subprocess.run([sys.executable, "-c", "import time; time.sleep(60)"], timeout=9, check=False)
    assert not mark.exists()
