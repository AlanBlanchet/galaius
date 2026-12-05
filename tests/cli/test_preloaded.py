"""A command answered by a preloaded process (`galaius.cli.preloaded`) runs as the program's own would: its folder,
environment, umask, streams, cgroup and exit code; a signal the program gets reaches it; a caller it could not stand in
for, or nothing listening, leaves the program to run the command itself."""

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path

import pytest

from galaius.cli.preloaded import Preloaded


def _joinable() -> bool:
    """Whether this process may move a process into its own cgroup (a user systemd delegates its tree; a CI runner's
    system cgroup does not), which a preloaded fork does first."""
    try:
        group = next(line[3:] for line in Path("/proc/self/cgroup").read_text().splitlines() if line.startswith("0::"))
        Path(f"/sys/fs/cgroup{group}/cgroup.procs").write_text(str(os.getpid()))
    except (OSError, StopIteration):
        return False
    return True


pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux") or not _joinable(), reason="a preloaded fork joins its caller's cgroup: Linux, a delegated cgroup")

#: The command a test's preloaded process runs instead of the CLI: says what it runs as, then does what its first
#: argument asks.
PROBE = textwrap.dedent("""
    import json, os, sys, time
    from pathlib import Path
    from galaius.cli.preloaded import Preloaded

    def probe():
        umask = os.umask(0); os.umask(umask)
        group = next(line for line in Path("/proc/self/cgroup").read_text().splitlines() if line.startswith("0::"))
        Path(os.environ["PROBE_SAYS"]).write_text(json.dumps({"argv": sys.argv, "cwd": os.getcwd(), "asked": os.environ.get("PROBE_ASKED"),
            "places": os.environ.get("GALAIUS_AGENT_RUNS_MAX"), "share": os.environ.get("GALAIUS_AGENT_MEMORY_MAX_PERCENT"),
            "umask": umask, "pid": os.getpid(), "group": group}))
        print("out:", sys.argv[-1], flush=sys.argv[-1] == "sleep"); print("err:", sys.argv[-1], file=sys.stderr)
        if sys.argv[-1] == "sleep":
            time.sleep(30)
        if sys.argv[-1] == "slow":
            time.sleep(3)
        raise SystemExit(7)

    Preloaded.modules = ()
    Preloaded.serve(Path(sys.argv[1]), run=probe)
""")

#: The program: `galaius.cli.app.main` as the console script runs it.
PROGRAM = "import sys; sys.argv[0] = 'galaius'; from galaius.cli.app import main; main()"


@pytest.fixture
def served(tmp_path):
    """A preloaded process listening where a program of this test finds it; the environment such a program runs in."""
    runtime = Path(tempfile.mkdtemp(prefix="gp-"))   # a socket path holds 108 bytes at most: tmp_path's is longer
    environment = {**os.environ, "XDG_RUNTIME_DIR": str(runtime), "GALAIUS_PRELOADED": "1", "GALAIUS_SUPERVISE": "0",
                   "PROBE_SAYS": str(tmp_path / "says.json")}
    socket_path = runtime / "galaius" / f"cli-{Preloaded.key()}.sock"
    server = subprocess.Popen([sys.executable, "-c", PROBE, str(socket_path)], env=environment)
    deadline = time.monotonic() + 30
    while not socket_path.exists():
        assert server.poll() is None and time.monotonic() < deadline, "the preloaded process never listened"
        time.sleep(0.05)
    yield environment, tmp_path, server.pid
    server.terminate()
    server.wait(10)
    assert not socket_path.exists(), "a stopped preloaded process leaves no socket behind"
    shutil.rmtree(runtime, ignore_errors=True)


def test_a_preloaded_fork_applies_config_env_under_its_callers_own_values(served):
    """A caller started without the GALAIUS_* lines of config.env (an editor-started agent) gets them as its own start
    would; a value the caller carries wins."""
    environment, tmp_path, _server = served
    config = Path(environment["HOME"]) / ".galaius" / "config.env"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text("GALAIUS_AGENT_RUNS_MAX=10\nGALAIUS_AGENT_MEMORY_MAX_PERCENT=40\n")
    caller = {name: value for name, value in environment.items() if not name.startswith("GALAIUS_AGENT_")}
    subprocess.run([sys.executable, "-c", PROGRAM, "agents", "spawn", "a task", "done"], env={**caller, "GALAIUS_AGENT_MEMORY_MAX_PERCENT": "30"},
                   capture_output=True, text=True, timeout=30)
    says = json.loads((tmp_path / "says.json").read_text())
    assert (says["places"], says["share"]) == ("10", "30")

def test_a_preloaded_fork_runs_the_command_as_its_caller(served):
    environment, tmp_path, server = served
    folder = tmp_path / "here"
    folder.mkdir()
    program = subprocess.run([sys.executable, "-c", f"import os; os.umask(0o027); {PROGRAM}", "agents", "spawn", "a task", "done"],
                             env={**environment, "PROBE_ASKED": "by the program"}, cwd=folder, capture_output=True, text=True, timeout=30)
    says = json.loads((tmp_path / "says.json").read_text())
    assert (program.returncode, program.stdout, program.stderr) == (7, "out: done\n", "err: done\n")
    assert says["argv"] == ["galaius", "agents", "spawn", "a task", "done"]
    assert (says["cwd"], says["asked"], says["umask"]) == (str(folder), "by the program", 0o027)
    assert says["pid"] != server and says["group"] == next(line for line in Path("/proc/self/cgroup").read_text().splitlines() if line.startswith("0::"))


def test_a_signal_the_program_receives_ends_the_command_and_the_program_by_it(served):
    environment, tmp_path, _server = served
    program = subprocess.Popen([sys.executable, "-c", PROGRAM, "agents", "spawn", "a task", "sleep"], env=environment, stdout=subprocess.PIPE, text=True)
    assert program.stdout.readline() == "out: sleep\n"
    running = json.loads((tmp_path / "says.json").read_text())["pid"]
    program.send_signal(signal.SIGTERM)
    assert program.wait(10) == -signal.SIGTERM
    deadline = time.monotonic() + 10
    while Path(f"/proc/{running}").exists():   # reaped by the kernel once it ended
        assert time.monotonic() < deadline, "the command outlived the signal"
        time.sleep(0.05)


def test_an_unbuffered_program_gets_its_commands_output_as_written(served):
    """`python -u` (PYTHONUNBUFFERED): the command's stdout is written through, as that interpreter's own would be."""
    environment, _tmp_path, _server = served
    program = subprocess.Popen([sys.executable, "-u", "-c", PROGRAM, "agents", "spawn", "a task", "slow"], env=environment, stdout=subprocess.PIPE, text=True)
    started = time.monotonic()
    assert program.stdout.readline() == "out: slow\n" and time.monotonic() - started < 2.5, "read before the command ended"
    assert program.wait(10) == 7


def test_a_command_not_served_or_nothing_listening_runs_in_the_program(monkeypatch):
    tmp_path = Path(tempfile.mkdtemp(prefix="gp-"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv(Preloaded.SWITCH_VARIABLE, "1")
    assert Preloaded.answer(("agents", "spawn", "a task")) is None   # no socket
    stale = tmp_path / "galaius" / f"cli-{Preloaded.key()}.sock"
    stale.parent.mkdir()
    import socket
    left = socket.socket(socket.AF_UNIX)
    left.bind(str(stale))
    left.close()                                                      # a socket nobody serves any more
    assert Preloaded.answer(("agents", "spawn", "a task")) is None
    shutil.rmtree(tmp_path)
    assert not Preloaded.serves(("agents", "list")) and not Preloaded.serves(("mcp",))
    monkeypatch.setenv(Preloaded.SWITCH_VARIABLE, "0")
    assert not Preloaded.serves(("agents", "spawn", "a task"))


@pytest.mark.skipif(shutil.which("setpriv") is None, reason="setpriv starts a process with no-new-privileges")
def test_a_sandboxed_caller_is_declined_and_runs_the_command_itself(served):
    """A CLI's own command sandbox (no-new-privileges, a seccomp filter) holds the program: a fork outside it would not be."""
    environment, tmp_path, _server = served
    asked = "from galaius.cli.preloaded import Preloaded; print(Preloaded.answer(('agents', 'spawn', 'a task', 'done')))"
    program = subprocess.run(["setpriv", "--no-new-privs", sys.executable, "-c", asked], env=environment, capture_output=True, text=True, timeout=30)
    assert program.stdout == "None\n" and not (tmp_path / "says.json").exists()


@pytest.mark.parametrize("switch", [None, "", "0"])
def test_off_unless_asked_no_program_asks_and_no_runner_starts_one(monkeypatch, switch):
    """Without `GALAIUS_PRELOADED=1`, every command runs in its own process and a machine runner keeps no preloaded one."""
    import asyncio

    started = []

    async def start(*command, **options):
        started.append(command)
        raise AssertionError("started")

    if switch is None:
        monkeypatch.delenv(Preloaded.SWITCH_VARIABLE, raising=False)
    else:
        monkeypatch.setenv(Preloaded.SWITCH_VARIABLE, switch)
    assert not Preloaded.serves(("agents", "spawn", "a task"))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", start)

    async def a_while():
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(Preloaded.keep(), 0.3)

    asyncio.run(a_while())
    assert started == []
