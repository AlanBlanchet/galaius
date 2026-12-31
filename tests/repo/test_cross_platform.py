"""Cross-platform guarantee (#24): the MCP server boots and browser automation works on Linux,
macOS and Windows; native-desktop tools degrade with ONE actionable message off Linux instead of
leaking a cryptic evdev/maim error. These are pure (no display, no browser, no key) so they run on
the whole ubuntu/macos/windows CI matrix and keep the promise honest."""

import importlib
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from galaius.desktop import backend as db
from galaius.mcp_relay import locked
from tests.support import browser_manager

#: Standard modules Windows does not ship. Each import of one sits under `sys.platform` or in a `try`, never at a
#: module's top level: 2026-10-23 `galaius/mcp_relay.py` imported `fcntl` there, and the owner's Windows PC could
#: not run `galaius install` at all (« ModuleNotFoundError: No module named 'fcntl' » out of `galaius.cli.app`).
UNIX_ONLY = ("fcntl", "termios", "pwd", "grp", "resource", "tty", "pty", "syslog")


def test_the_cli_imports_on_this_platform():
    """The import chain the owner's `galaius install` runs. On the Windows CI job this fails on any Unix-only import
    wherever it sits, which the scan below cannot see (`import os, fcntl`, a module outside its list)."""
    assert importlib.import_module("galaius.cli.app") is not None
    assert importlib.import_module("galaius.cli.root") is not None


def test_the_relay_imports_where_fcntl_does_not_exist():
    """Windows, as the owner's PC meets it: `fcntl` absent and `sys.platform` win32. Checked here because a Windows
    runner needs GitHub Actions minutes, which are not always there."""
    program = (
        "import galaius, shutil, socket, subprocess, json, queue, stat, threading, time, contextlib\n"  # the standard
        "import sys\n"                                            # library loads its own fcntl users first (shutil)
        "sys.platform = 'win32'\n"
        "class Absent:\n"
        "    def find_spec(self, name, path=None, target=None):\n"
        "        if name == 'fcntl':\n"
        "            raise ModuleNotFoundError(\"No module named 'fcntl'\")\n"
        "        return None\n"
        "sys.meta_path.insert(0, Absent())\n"
        "sys.modules.pop('fcntl', None)\n"
        "import galaius.mcp_relay as relay\n"
        "print('relay imported', relay.HELLO)\n"
    )
    done = subprocess.run([sys.executable, "-c", program], capture_output=True, text=True)
    assert done.returncode == 0 and "relay imported" in done.stdout, done.stderr[-1500:]


#: The signals Windows defines (CPython `signal` on win32): every other `signal.SIG…` raises AttributeError there.
#: What `signal` holds on Windows (https://docs.python.org/3/library/signal.html: `signal()` there takes only these seven
#: signals; `alarm`, `setitimer`, `pthread_*`, `SIG_BLOCK`… are « Availability: Unix »).
WINDOWS_SIGNAL = {"SIGABRT", "SIGBREAK", "SIGFPE", "SIGILL", "SIGINT", "SIGSEGV", "SIGTERM", "SIG_DFL", "SIG_IGN", "NSIG",
                  "CTRL_C_EVENT", "CTRL_BREAK_EVENT", "Signals", "Handlers", "default_int_handler", "getsignal",
                  "raise_signal", "set_wakeup_fd", "signal", "strsignal", "valid_signals"}


def test_every_module_imports_where_only_windows_signals_exist():
    """2026-11-01 the owner's Windows PC: `galaius` stopped at start with « module 'signal' has no attribute 'SIGHUP' »
    (a module-level `signal.SIGHUP` in agents/registry.py). Every galaius module is imported here with `signal` cut down
    to what Windows has; a module that imports fine with the full `signal` but not with that one is named with the line
    that read the missing name. Signals go through `galaius.host.processes.platform_signals`."""
    program = (
        "import enum, importlib, importlib.util, json, pathlib, signal, traceback\n"
        f"keep = {sorted(WINDOWS_SIGNAL)!r}\n"
        "signals = {n: getattr(signal, n) for n in keep if n.startswith('SIG') and not n.startswith('SIG_') and hasattr(signal, n)}\n"
        "for name in [n for n in dir(signal) if not n.startswith('_') and n not in keep]:\n"
        "    delattr(signal, name)\n"
        "signal.Signals = enum.IntEnum('Signals', signals)\n"
        "root = pathlib.Path(importlib.util.find_spec('galaius').submodule_search_locations[0])\n"
        "failed = {}\n"
        "for path in sorted(root.rglob('*.py')):\n"
        "    name = '.'.join(('galaius', *path.relative_to(root).with_suffix('').parts)).removesuffix('.__init__')\n"
        "    if name == 'galaius.__main__':\n"
        "        continue\n"
        "    try:\n"
        "        importlib.import_module(name)\n"
        "    except Exception as error:  # `from signal import SIGHUP` is an ImportError; another failure is not this test's\n"
        "        said = str(error)\n"
        "        if \"'signal'\" in said or \"'Signals'\" in said or isinstance(error, KeyError) and said.strip(\"'\").startswith('SIG'):\n"
        "            frames = traceback.extract_tb(error.__traceback__)\n"
        "            frame = next((f for f in reversed(frames) if f.filename.startswith(str(root))), frames[-1])\n"
        "            failed[name] = f'{error} at {frame.filename}:{frame.lineno}'\n"
        "print(json.dumps(failed))\n"
    )
    done = subprocess.run([sys.executable, "-c", program], capture_output=True, text=True, timeout=240)
    assert done.returncode == 0, done.stderr[-1500:]
    failed = json.loads(done.stdout.splitlines()[-1])
    assert failed == {}, sorted(set(failed.values()))


def test_no_module_imports_a_unix_only_module_at_its_top_level():
    source = Path(importlib.import_module("galaius").__file__).parent
    offenders = [f"{path.relative_to(source)}:{number}: {line}"
                 for path in source.rglob("*.py")
                 for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
                 if line.startswith(("import ", "from ")) and line.split()[1].split(".")[0] in UNIX_ONLY]
    assert offenders == [], offenders


#: Ways to start a program that never pass through `subprocess.Popen`, so `galaius.host.windowless.hide_child_consoles`
#: cannot keep their console hidden on Windows (owner 2026-10-25: a console window kept opening on a Windows PC running
#: galaius). Each site allowed keeps its reason: never run on Windows, or no console program started.
BYPASSING = {"os.system", "os.popen", "os.spawnl", "os.spawnle", "os.spawnlp", "os.spawnlpe", "os.spawnv", "os.spawnve",
             "os.spawnvp", "os.spawnvpe", "os.execl", "os.execle", "os.execlp", "os.execlpe", "os.execv", "os.execve",
             "os.execvp", "os.execvpe", "os.startfile", "asyncio.create_subprocess_shell"}
BYPASS_ALLOWED = {
    ("mcp/endpoint.py", "os.execv"): "the shared relay, turned off on win32 a few lines above",
    ("machine/connection/link/behind.py", "os.execv"): "Linux only: this computer's link becomes the native program where one is found",
    ("machine/tray/native.py", "os.execv"): "Linux only: the tray icon becomes the native one where one is found, or starts again",
    ("upgrade/handoff.py", "os.execv"): "POSIX only: Windows hands over through a child (`continue_in`, `replace`)",
    ("agents/turns/parking.py", "os.execv"): "Linux only: a dispatcher parks only where `spawn_line.native_program` finds the native program",
    ("agents/agent_queue.py", "os.execv"): "Linux only: a dispatcher becomes the native one only where `spawn_line.native_program` finds the native program",
    ("agents/spawn_line.py", "os.execv"): "POSIX only: on Windows the waiter goes on in a child started by `subprocess.run` (`_go_on_in_active`)",
    ("agents/outlive/__init__.py", "os.execv"): "Linux only: it becomes `systemd-run --scope`, then its command, where a user systemd runs; it refuses anywhere else",
    ("machine/sign_in_browser.py", "os.startfile"): "opens the person's browser, a windowed program, no console",
    ("diagnostics/feedback.py", "os.startfile"): "opens the person's browser, a windowed program, no console",
    ("machine/tray/windows.py", "os.startfile"): "opens the person's browser, a windowed program, no console",
}
#: Spawn flags that give a child a console of its own (`CREATE_NEW_CONSOLE`) or none to share with what IT starts
#: (`DETACHED_PROCESS`: each console program it runs then opens a window): `hide_child_consoles` keeps either as asked.
CONSOLE_FLAGS = {"CREATE_NEW_CONSOLE", "DETACHED_PROCESS"}


def _calls_and_names(path):
    """Each call `module.name(...)` of `path` by the module's real name (`import os as _os` reads as `os`), each name
    imported straight from a module (`from os import startfile`, called by itself), and each console flag it reads."""
    import ast
    tree = ast.parse(path.read_text(encoding="utf-8"))
    modules, names = {}, {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update({alias.asname or alias.name: alias.name for alias in node.names})
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.update({alias.asname or alias.name: f"{node.module}.{alias.name}" for alias in node.names})
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
            yield node.lineno, f"{modules.get(node.func.value.id, node.func.value.id)}.{node.func.attr}", node
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in names:
            yield node.lineno, names[node.func.id], node
        elif isinstance(node, ast.Attribute) and node.attr in CONSOLE_FLAGS:
            yield node.lineno, node.attr, node
        elif isinstance(node, ast.Name) and node.id in CONSOLE_FLAGS and names.get(node.id, "").startswith("subprocess."):
            yield node.lineno, node.id, node


def test_every_program_galaius_starts_goes_through_popen_where_windows_hides_its_console():
    """Owner 2026-10-25 (dictated): « elle aura un CMD qui va s'ouvrir … C'est vraiment un red flag de fou. » Every spawn
    passes through `subprocess.Popen`, where a galaius process with no console window gives each child none either
    (`galaius.host.windowless`, pinned on Windows by tests/host/test_processes_windows.py). A call that bypasses it, `shell=True`
    (cmd.exe in between), or a flag asking for a console of the child's own is named here with its file and line."""
    import ast
    source = Path(importlib.import_module("galaius").__file__).parent
    offenders = []
    for path in sorted(source.rglob("*.py")):
        where = path.relative_to(source).as_posix()
        if where == "host/windowless.py":  # the one place that reads those flags, to keep a console a caller asked for
            continue
        for line, name, node in _calls_and_names(path):
            if name in BYPASSING and (where, name) not in BYPASS_ALLOWED:
                offenders.append(f"{where}:{line}: {name}")
            elif name in CONSOLE_FLAGS:
                offenders.append(f"{where}:{line}: subprocess.{name}")
            elif isinstance(node, ast.Call) and any(keyword.arg == "shell" and not (isinstance(keyword.value, ast.Constant) and keyword.value.value is False)
                                                    for keyword in node.keywords):
                offenders.append(f"{where}:{line}: {name}(shell=…)")
    assert offenders == [], offenders
    present = {(path.relative_to(source).as_posix(), name) for path in source.rglob("*.py") for _line, name, _node in _calls_and_names(path)}
    assert set(BYPASS_ALLOWED) <= present, f"allowed but gone, take them out: {sorted(set(BYPASS_ALLOWED) - present)}"


@pytest.mark.timeout(240)
def test_a_test_that_waits_after_it_failed_has_every_threads_stack_written(tmp_path):
    """`tests/support/stuck.py`, `STUCK_SECONDS`. The 90 s limit of a test is dropped as soon as a test raises, so what runs next (its teardown, its
    second try) has none, and with a second try allowed nothing is printed before the teardown ends. Here: a test that fails, then a
    teardown that waits past `STUCK_SECONDS`; where it waits is written to the run's error stream."""
    (tmp_path / "pytest.ini").write_text("[pytest]\ntimeout = 60\ntimeout_method = thread\n", encoding="utf-8")
    (tmp_path / "test_stuck.py").write_text(
        "import time\nimport pytest\nfrom tests.support import stuck\n\n@pytest.fixture\ndef held():\n    yield\n    time.sleep(3)\n\n"
        "def test_fails_then_its_teardown_waits(held):\n    stuck.STUCK_SECONDS = 1\n    raise AssertionError('the call fails')\n", encoding="utf-8")
    # The short limit begins here, not in the setup: a dump taken of a thread that runs, not waits, can crash the interpreter (seen once, 3.12.8).
    ended = subprocess.run([sys.executable, "-m", "pytest", str(tmp_path / "test_stuck.py"), "--rootdir", str(tmp_path), "-c", str(tmp_path / "pytest.ini"),
                            "-p", "tests.conftest", "-p", "no:cacheprovider", "-q"],
                           capture_output=True, text=True, cwd=Path(__file__).resolve().parents[2], timeout=200,
                           env={name: value for name, value in os.environ.items() if name != "CI"})   # on CI the process ends there (`StuckGuard.ends`)
    assert "1 failed" in ended.stdout, (ended.stdout[-2000:], ended.stderr[-2000:])   # it ended by itself: the limit never ended it
    assert "Timeout (0:00:01)!" in ended.stderr and "in held" in ended.stderr, ended.stderr[-2000:]


@pytest.mark.skipif(sys.platform == "win32", reason="the relay serves no Windows client (galaius.mcp_relay is POSIX only)")
def test_the_relay_lock_lets_one_process_at_a_time_through(tmp_path):
    """`mcp_relay.locked`, the relay's own stdlib-only lock (it runs under `python -I -S`: no pydantic, no pywin32,
    so `galaius.host.file_lock` cannot serve it). Here: a held lock makes the next taker wait."""
    path = str(tmp_path / "endpoint.lock")
    program = f"import sys; sys.path.insert(0, {str(Path(importlib.import_module('galaius').__file__).parents[1])!r});\nfrom galaius.mcp_relay import locked\nimport time\nwith locked({path!r}):\n    print('held', flush=True)\n    time.sleep(1.5)\n"
    holder = subprocess.Popen([sys.executable, "-c", program], stdout=subprocess.PIPE, text=True)
    assert holder.stdout.readline().strip() == "held"   # the holder says it holds the lock: a sleep of 0.4 s was gone before a loaded computer started it (load 53, 2026-11-24)
    started = time.monotonic()
    with locked(path):
        waited = time.monotonic() - started
    holder.wait(timeout=10)
    assert waited > 0.5, waited
    assert os.path.exists(path)


def test_server_module_imports_on_any_platform():
    # The import chain must not pull in a Linux-only native module at load time (evdev/uinput are
    # lazy + sys_platform-marked; atspi is try/except). If this fails, the server won't even start
    # on macOS/Windows.
    server = importlib.import_module("galaius.server")
    assert server.core.mcp is not None


def test_browser_manager_constructs_without_a_display():
    # Constructing a session must not require X11 / a browser launch — browser tools are the
    # cross-platform path and must be reachable everywhere.
    browser_manager()


def test_desktop_supported_is_linux_only(monkeypatch):
    monkeypatch.setattr(db.sys, "platform", "linux")
    assert db.desktop_supported() is True
    for plat in ("darwin", "win32"):
        monkeypatch.setattr(db.sys, "platform", plat)
        assert db.desktop_supported() is False


def test_server_desktop_guard_off_linux(monkeypatch):
    import galaius.server as server

    monkeypatch.setattr(db.sys, "platform", "win32")
    # window-title / nested targets stay unsupported off Linux, with an actionable message…
    msg = server.targets._desktop_unsupported(is_screen=False)
    assert msg and msg.startswith("ERROR:") and "browser" in msg.lower() and "screen" in msg.lower()
    # …but the `screen` target IS available off Linux (PortableBackend drives the whole screen, #24).
    assert server.targets._desktop_unsupported(is_screen=True) is None


def test_server_desktop_guard_passes_on_linux(monkeypatch):
    import galaius.server as server

    monkeypatch.setattr(db.sys, "platform", "linux")
    assert server.targets._desktop_unsupported() is None


def test_doctor_diagnostics_are_clean_off_linux(monkeypatch, capsys):
    # A Mac/Windows colleague running `galaius doctor` must not see Linux-only advice
    # (`apt install maim`, `/dev/uinput … udev rule`) — that reads as "broken" when browser
    # automation is actually ready. Report N/A cleanly instead.
    from galaius.cli.commands.debug import doctor as cli_doctor

    monkeypatch.setattr("galaius.desktop.backend.desktop_supported", lambda: False)
    cli_doctor.doctor(environment=True)
    out = capsys.readouterr().out
    assert "not available on" in out
    assert "/dev/uinput" not in out
    assert "apt install maim" not in out


def test_status_desktop_line_clean_off_linux(monkeypatch, capsys):
    from galaius.cli.commands import status as cli_status

    monkeypatch.setattr("galaius.desktop.backend.desktop_supported", lambda: False)
    cli_status.status()
    out = capsys.readouterr().out
    assert "desktop" in out and "not available on this OS" in out


#: `.githooks/windows_names.py`: a name Windows does not have is refused before the commit and the push, not by GitHub's Windows run.
HOOK = Path(__file__).resolve().parents[2] / ".githooks/windows_names.py"
_spec = importlib.util.spec_from_file_location("windows_names", HOOK)
windows_names = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(windows_names)


def test_no_module_reads_a_name_windows_does_not_have():
    """Every exception kept is still one: an entry nothing needs any more goes."""
    said, used = windows_names.offenders(sorted((HOOK.parents[1] / "galaius").rglob("*.py")))
    assert said == []
    assert set(windows_names.REACHED) - used == set()


@pytest.mark.parametrize("source, found", [
    ("import os\nos.open(p, os.O_RDONLY | os.O_CLOEXEC)", ["os.O_CLOEXEC"]),  # 2026-12-31: main red on Windows twice
    ("import os as _os\ndef f():\n    return _os.getuid()", ["os.getuid"]),
    ("from signal import SIGHUP", ["signal.SIGHUP"]),
    ("import os\ntry:\n    os.fork()\nexcept OSError:\n    pass", ["os.fork"]),
    ("import os\nif ready:\n    os.fork()", ["os.fork"]),
    ("import os\ntry:\n    os.fork()\nexcept AttributeError:\n    pass", []),
    ("import os, sys\nif sys.platform != 'win32':\n    os.fork()", []),
    ("import os, sys\ndef f():\n    if sys.platform == 'win32':\n        return None\n    return os.getuid()", []),
    ("import os\nmine = not hasattr(os, 'getuid') or os.getuid() == 0", []),
    ("import os\nos.open(p, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))", []),
])
def test_a_name_is_refused_where_nothing_around_it_asks_the_system(source, found):
    assert [name for _, name in windows_names.unguarded(source)] == found
