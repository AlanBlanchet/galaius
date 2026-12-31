"""Bounded subprocess execution with cross-platform process-tree cancellation."""

import asyncio
import ctypes
import ctypes.util
import functools
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import traceback
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import ClassVar, Literal, Self, TypeVar

from pydantic import BaseModel, ConfigDict

from galaius.config.place_rules import PLACE_RULES

if sys.platform == "win32":
    from ctypes import wintypes

_OUTPUT_LIMIT = 2 * 1024 * 1024
T = TypeVar("T")
_STDIN_LIMIT = 1024 * 1024
_TERM_GRACE = 0.75
_PIPE_GRACE = 0.25


def platform_signals(*names: str) -> tuple[signal.Signals, ...]:
    """The signals among `names` this platform defines, in their order: the one place galaius asks. Windows has no
    SIGHUP, SIGKILL, SIGQUIT…: 2026-11-01 a module-level `signal.SIGHUP` stopped `galaius` from starting on the owner's
    Windows PC (« module 'signal' has no attribute 'SIGHUP' »)."""
    return tuple(signal.Signals[name] for name in names if name in signal.Signals.__members__)



#: The signal a process cannot ignore. Windows has no SIGKILL: there os.kill with SIGTERM is already TerminateProcess,
#: the hard stop.
HARD_KILL = platform_signals("SIGKILL", "SIGTERM")[0]

#: What cmd.exe re-reads inside a batch file's `%*` (expansion, command separators, quoting,
#: and a line break ending the command): an argument carrying one cannot reach a `.cmd` intact.
_BATCH_UNSAFE = re.compile(r'[\r\n"%^&|<>]')


class NpmShim(BaseModel):
    """The `.cmd` launcher npm writes for a package's command on Windows (its `cmd-shim`):
    `"%_prog%" <args> "%dp0%\\<script>" %*` for a script run by an interpreter (`node`, set just
    above it, preferring a `node.exe` beside the shim), `"%dp0%\\<program>" %*` for a native one."""

    model_config = ConfigDict(frozen=True)
    _launch: ClassVar[re.Pattern[str]] = re.compile(r'^(?:.*&\s*"%_prog%"(?P<args>.*?))?\s*"%dp0%\\(?P<target>[^"]+)"\s+%\*\s*$')
    _program: ClassVar[re.Pattern[str]] = re.compile(r'^\s*SET "_prog=(?P<program>[^"]+)"\s*$', re.IGNORECASE)

    argv: tuple[str, ...]

    @classmethod
    def read(cls, shim: Path, search_path: str | None) -> Self | None:
        """The command `shim` starts, or None when it is not an npm launcher."""
        lines = shim.read_text(encoding="utf-8", errors="replace").splitlines()
        launch = next((match for line in reversed(lines) if (match := cls._launch.match(line))), None)
        if launch is None:
            return None
        target = str(shim.parent / launch["target"])
        if launch["args"] is None:
            return cls(argv=(target,))
        # In the shim's own order: `IF EXIST "%dp0%\node.exe"` first, else `node` on PATH.
        for program in (match["program"] for line in lines if (match := cls._program.match(line))):
            beside = program.startswith("%dp0%\\")
            found = str(shim.parent / program.removeprefix("%dp0%\\")) if beside else shutil.which(program, path=search_path)
            if found is not None and Path(found).is_file():
                return cls(argv=(found, *launch["args"].split(), target))
        return None


@functools.cache
def shell_entries(shell: str | None = None, timeout: float = 10) -> tuple[str, ...]:
    """The PATH entries the owner's shell sets, asked once per process.

    A process a service manager starts (a user service, a `systemd-run` scope, an editor opened from the desktop) has
    its PATH, not the shell's, so a CLI placed on PATH by a shell rc file (nvm's node bin, an npm prefix) is invisible
    to `shutil.which`: an installed codex went unreported. The shell is asked interactive + login (rc files hold those
    additions), detached from any terminal and bounded by `timeout`; rc-file noise around the markers is ignored, and
    any failure names none."""
    marker = "__galaius_path__"
    try:
        completed = subprocess.run(
            [shell or os.environ.get("SHELL") or "/bin/sh", "-ilc", f'printf "{marker}%s{marker}" "$PATH"'],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout, start_new_session=True,
        )
    except (OSError, subprocess.SubprocessError):
        return ()
    parts = completed.stdout.split(marker)
    return tuple(entry for entry in (parts[1] if len(parts) >= 3 else "").split(":") if entry)


def shell_path(current: str, shell: str | None = None) -> str:
    """The owner's shell PATH (`shell_entries`), ahead of `current`, deduplicated."""
    return ":".join(dict.fromkeys(entry for entry in (*shell_entries(shell), *current.split(":")) if entry))


def spawnable(argv: Sequence[str], env: Mapping[str, str] | None = None) -> list[str]:
    """`argv` as the OS can start it, a bare program name resolved on `env`'s PATH (this process's by default).

    Resolved here, never left to whatever stands between: `systemd-run` (the agent ceiling) looks a
    bare name up on its own PATH, and a user service's lacks ~/.local/bin. Windows' CreateProcess
    finds only `.exe` files, while npm installs `codex` / `claude` as `.cmd` shims that cmd.exe would
    re-parse (a line break ends the command, `&` starts another): an npm shim is replaced by the
    interpreter + script it launches, so every argument arrives as written.
    """
    search_path = (os.environ if env is None else env).get("PATH")
    program, *arguments = argv
    resolved = program if Path(program).parent != Path() else shutil.which(program, path=search_path)
    if resolved is None:
        return list(argv)  # not installed: the spawn itself says so
    if sys.platform != "win32" or Path(resolved).suffix.lower() not in {".cmd", ".bat"}:
        return [resolved, *arguments]
    shim = NpmShim.read(Path(resolved), search_path)
    if shim is not None:
        return [*shim.argv, *arguments]
    if any(_BATCH_UNSAFE.search(argument) for argument in arguments):
        raise OSError(f"{resolved} is a batch script cmd.exe would rewrite this command for; install its .exe")
    return [resolved, *arguments]


#: glibc's `mallopt` parameter capping its malloc arenas (`M_ARENA_MAX`).
_M_ARENA_MAX = -8


def share_malloc_arenas(count: int = 2) -> None:
    """Every thread this process starts from now on allocates from at most `count` C-library arenas.

    glibc gives each new thread an arena of its own (up to 8 per core) and keeps what it freed there: a long-lived
    process whose threads each read a run's large tool outputs grows by every arena it ever filled. Measured
    2026-10-20 on the agent dispatcher, 3 runs messaged 5 times: 391 -> 523 MB after the turns, against
    263 -> 244 MB with 2 arenas. Called before the first thread; a C library without `mallopt` (musl, macOS,
    Windows) keeps its own allocator as it is."""
    if not sys.platform.startswith("linux"):
        return
    try:
        mallopt = ctypes.CDLL(None).mallopt
    except (OSError, AttributeError):
        return
    mallopt(_M_ARENA_MAX, count)


def return_free_memory() -> None:
    """Give the operating system the heap pages this process freed (glibc `malloc_trim`): Python hands back an arena only
    once none of its objects live, and the C heap keeps what was freed above a used page. A C library without it
    (musl, macOS, Windows) keeps its own allocator as it is."""
    if not sys.platform.startswith("linux"):
        return
    try:
        ctypes.CDLL(None).malloc_trim(0)
    except (OSError, AttributeError):
        return


class SparedMemory:
    """What a process that lives for days gives back once it needed it (Linux): one computer's link held 690 MB, 2026-12-25, where
    the same reads leave a fresh one at 183 MB."""

    #: Seconds between two looks, and the growth since the last release past which the next one is worth its pause.
    EVERY = 60.0
    WORTH = 64 << 20

    def __init__(self) -> None:
        self.released_at = 0

    @staticmethod
    def held() -> int:
        """This process's own resident bytes, files mapped from disk left out."""
        resident, shared = Path("/proc/self/statm").read_text().split()[1:3]
        return (int(resident) - int(shared)) * os.sysconf("SC_PAGE_SIZE")

    def look(self) -> bool:
        """Release when it grew enough since the last time; what is still held then is the new floor."""
        if self.held() - self.released_at < self.WORTH:
            return False
        return_free_memory()
        self.released_at = self.held()
        return True

    @classmethod
    def keep(cls) -> None:
        """Look for as long as this process lives, its few malloc arenas set first (`share_malloc_arenas`)."""
        share_malloc_arenas()
        if not sys.platform.startswith("linux"):
            return

        def looking() -> None:
            spared = cls()
            while True:
                time.sleep(cls.EVERY)
                try:
                    spared.look()
                except (OSError, ValueError):
                    return   # no `/proc` here

        threading.Thread(target=looking, name="galaius-spared-memory", daemon=True).start()


def process_group_options() -> dict:
    """Spawn options making the child lead its own process tree, so `stop_process_tree` reaches
    every descendant (POSIX: a new session; Windows: a new process group)."""
    if os.name == "posix":
        return {"start_new_session": True}
    return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}


def detached_options() -> dict:
    """Spawn options for a process that outlives the one starting it: its own session (POSIX); on Windows its
    own group and no console window, so closing the console that asked for it never ends it."""
    if os.name == "posix":
        return {"start_new_session": True}
    return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}


class Detached:
    """A command whose caller waits only for its answer, the rest of its work running on after it returned: the work runs
    in a fork (its imports and what it read already loaded, so nothing starts twice), and the command returns once that
    fork calls `release`, with its exit code. The fork then leads its own session and holds none of the caller's streams
    (a caller reading them sees them close). Where a process cannot be forked safely (not Linux, a second thread), the
    work runs here and the command returns when it ends."""

    #: Threads a fork may leave behind: whoever names one here has said where it starts how its locks cross a fork
    #: (`os.register_at_fork`).
    fork_safe: ClassVar[set[str]] = set()

    @classmethod
    def possible(cls) -> bool:
        return sys.platform == "linux" and all(thread is threading.main_thread() or thread.name in cls.fork_safe for thread in threading.enumerate())

    @classmethod
    def run(cls, work: Callable[[Callable[..., None]], None]) -> None:
        """`work(release)`: `release(log=None)` returns the command, what the work says after going to `log` (nowhere
        when None). A work ending or raising `SystemExit` without releasing ends the command with that exit code."""
        if not cls.possible():
            work(lambda log=None: None)
            return
        for stream in (sys.stdout, sys.stderr):
            stream.flush()
        answer, say = os.pipe()
        if child := os.fork():
            os.close(say)
            with os.fdopen(answer, "rb") as told:
                code = told.read(1)
            if not code:  # killed before it could say anything
                code = bytes([os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) % 256 or 1])
                print("ERROR: the process starting it ended before answering", file=sys.stderr)
            if code[0]:
                raise SystemExit(code[0])
            return
        os.close(answer)
        released = False

        def release(log: Path | None = None, code: int = 0) -> None:
            nonlocal released
            if released:
                return
            released = True
            for stream in (sys.stdout, sys.stderr):
                stream.flush()
            os.setsid()
            null = os.open(os.devnull, os.O_RDWR)
            said = null if log is None else os.open(log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            for descriptor, target in ((0, null), (1, null), (2, said)):
                os.dup2(target, descriptor)
            os.write(say, bytes([code]))
            os.close(say)

        status = 1
        try:
            work(release)
            status = 0
        except SystemExit as ended:
            status = ended.code if isinstance(ended.code, int) else int(ended.code is not None)
        except BaseException:
            traceback.print_exc()
        finally:
            try:
                release(code=status)
                for stream in (sys.stdout, sys.stderr):
                    stream.flush()
            finally:
                os._exit(status)  # never the parent's exit handlers a second time


def end_process_tree(pid: int) -> bool:
    """Ask the tree `pid` leads (spawned with `process_group_options`) to stop, without waiting:
    POSIX TERMs its group; Windows has no signal a console-less process receives, so `taskkill /T /F`.
    False when nothing could be signalled. A pid leading no group of its own (a recorded one, never spawned so) is TERMed
    alone; pid 1 and this process's own group never: 2026-11-08 a run record holding pid 1 made it `killpg(1)`, which
    is `kill(-1)`, every process of the user, and ended his desktop session twice."""
    if pid <= 1:
        return False
    try:
        if os.name == "posix":
            group = os.getpgid(pid)
            if group == pid and group != os.getpgrp():
                os.killpg(group, signal.SIGTERM)
            else:
                os.kill(pid, signal.SIGTERM)
            return True
        return subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def processes_below(pid: int) -> dict[int, int | None]:
    """Windows: every process below `pid` as pid -> `process_started`, never this process or one above it (a stop asked from the tray
    icon, itself started by the connection, ends neither the icon nor itself)."""
    own = {os.getpid(), *(ancestor for ancestor, _started in process_ancestry(os.getpid()))}
    return {child: process_started(child) for child in process_descendants(pid) if child not in own}


def end_processes_stopped(processes: Mapping[int, int | None]) -> None:
    """Windows: each of `processes` (pid -> `process_started`, taken while it lived) still the same process, ended in that order with exit
    code 0. A process above the first that waits for it (a supervisor, the hand-off to the active runtime, a package's launcher) reads 0
    as a stop on purpose and ends too, where a forced end (`taskkill /F`, code 1) reads as a crash and starts another (2026-12-17: four
    processes left after a stop)."""
    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    for pid, started in processes.items():
        if started is None or process_started(pid) != started:
            continue  # gone (with its job, by itself), or its pid reused since
        if handle := kernel32.OpenProcess(0x0001, False, pid):  # PROCESS_TERMINATE
            kernel32.TerminateProcess(handle, 0)
            kernel32.CloseHandle(handle)


async def _read_tail(stream: asyncio.StreamReader | None, limit: int) -> bytes:
    """Drain a pipe without allowing unbounded vendor/tool output into memory."""
    if stream is None:
        return b""
    kept = bytearray()
    while chunk := await stream.read(64 * 1024):
        kept.extend(chunk)
        if len(kept) > limit:
            del kept[:-limit]
    return bytes(kept)


async def _write_stdin(
    stream: asyncio.StreamWriter | None, content: bytes
) -> None:
    if stream is None:
        return
    try:
        stream.write(content)
        await stream.drain()
    except (BrokenPipeError, ConnectionResetError):
        pass
    finally:
        stream.close()
        try:
            await stream.wait_closed()
        except (BrokenPipeError, ConnectionResetError):
            pass


def _signal_group(process: asyncio.subprocess.Process, sig: signal.Signals) -> None:
    """POSIX only (Windows ends the tree with `taskkill` in `stop_process_tree`)."""
    try:
        os.killpg(process.pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


async def stop_process_tree(process: asyncio.subprocess.Process) -> None:
    """TERM, then KILL the complete process tree of a child spawned with `process_group_options`.
    Windows: `taskkill /T /F` only. No console event (Ctrl-Break / Ctrl-C) is ever sent: one aimed
    at a child that does not lead its own group reaches every process on the console, this one and
    whatever started it included."""
    if os.name == "nt":
        try:
            killer = await asyncio.create_subprocess_exec(
                "taskkill",
                "/PID",
                str(process.pid),
                "/T",
                "/F",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(killer.wait(), timeout=_TERM_GRACE)
        except (TimeoutError, OSError):
            try:
                process.kill()
            except ProcessLookupError:
                pass
        try:
            await asyncio.wait_for(process.wait(), timeout=_TERM_GRACE)
        except TimeoutError:
            pass
        return

    _signal_group(process, signal.SIGTERM)
    try:
        await asyncio.wait_for(process.wait(), timeout=_TERM_GRACE)
    except TimeoutError:
        pass
    # The group leader may exit while a descendant ignores TERM, so KILL the group regardless.
    _signal_group(process, signal.SIGKILL)
    try:
        await asyncio.wait_for(process.wait(), timeout=_TERM_GRACE)
    except TimeoutError:
        pass


async def _finish_process_io(
    stdout_task: asyncio.Task[bytes],
    stderr_task: asyncio.Task[bytes],
    stdin_task: asyncio.Task[None],
) -> tuple[bytes, bytes]:
    """Bound pipe draining after process exit/kill and cancel readers that retain inherited FDs."""
    tasks = (stdout_task, stderr_task, stdin_task)
    _, pending = await asyncio.wait(tasks, timeout=_PIPE_GRACE)
    for task in pending:
        task.cancel()
    if pending:
        await asyncio.wait(pending, timeout=_PIPE_GRACE)

    def bytes_result(task: asyncio.Task[bytes]) -> bytes:
        if not task.done() or task.cancelled():
            return b""
        try:
            return task.result()
        except (OSError, asyncio.CancelledError):
            return b""

    return bytes_result(stdout_task), bytes_result(stderr_task)


async def run_isolated_process(
    argv: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    timeout: float,
    output_limit: int = _OUTPUT_LIMIT,
    stdin: bytes | None = None,
) -> tuple[int, bytes, bytes]:
    """Run argv in an isolated process group and kill all descendants on timeout/cancellation."""
    if stdin is not None and len(stdin) > _STDIN_LIMIT:
        raise ValueError(f"stdin input exceeds {_STDIN_LIMIT} bytes")
    process = await asyncio.create_subprocess_exec(
        *spawnable(argv, env),
        cwd=cwd,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        **process_group_options(),
    )
    stdout_task = asyncio.create_task(_read_tail(process.stdout, output_limit))
    stderr_task = asyncio.create_task(_read_tail(process.stderr, output_limit))
    stdin_task = asyncio.create_task(_write_stdin(process.stdin, stdin or b""))
    try:
        await asyncio.wait_for(process.wait(), timeout=timeout)
    except TimeoutError as exc:
        await stop_process_tree(process)
        raise TimeoutError(f"process timed out after {timeout:g}s") from exc
    except asyncio.CancelledError:
        await stop_process_tree(process)
        raise
    finally:
        stdout, stderr = await _finish_process_io(stdout_task, stderr_task, stdin_task)
    return process.returncode or 0, stdout, stderr


async def ask_process(argv: list[str], *, cwd: Path, env: dict[str, str], lines: Sequence[dict], answer: Callable[[dict], T | None], timeout: float) -> T | None:
    """Run argv in its own process group, send it `lines` (one JSON object a line) and return the first JSON line of its
    output `answer` reads (not None); None when it ended, could not start, or `timeout` passed first. Its input stays
    open until then (a protocol server ends at end of input, answered or not); its process tree is stopped after."""
    try:
        process = await asyncio.create_subprocess_exec(*spawnable(argv, env), cwd=cwd, env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                       stderr=asyncio.subprocess.DEVNULL, limit=_OUTPUT_LIMIT, **process_group_options())
    except OSError:
        return None

    async def answered() -> T | None:
        assert process.stdin is not None and process.stdout is not None
        process.stdin.write(b"".join(json.dumps(line).encode() + b"\n" for line in lines))
        await process.stdin.drain()
        while raw := await process.stdout.readline():
            try:
                value = json.loads(raw)
            except ValueError:
                continue
            if isinstance(value, dict) and (found := answer(value)) is not None:
                return found
        return None

    try:
        return await asyncio.wait_for(answered(), timeout)
    except (TimeoutError, OSError, ValueError):  # no answer in time, its input closed early, a line past the limit
        return None
    finally:
        await stop_process_tree(process)


def process_started(pid: int) -> int | None:
    """When process `pid` started, as an opaque number only compared for equality: with the pid it
    names one process for good (a reused pid starts later). Linux: clock ticks since boot
    (`/proc/<pid>/stat`); Windows: its creation FILETIME; macOS: its start in microseconds (libproc's
    BSD info). None when it is gone or the system has no such record."""
    if sys.platform == "win32":
        return _started_windows(pid)
    if sys.platform == "darwin":
        return _started_darwin(pid)
    fields = _stat_fields(pid)
    return int(fields[19]) if fields is not None and len(fields) > 19 else None  # field 22, `starttime`


def process_parent(pid: int) -> int | None:
    """The pid of `pid`'s parent; None when it is gone, has none (pid 1), or the system cannot say."""
    if sys.platform == "win32":
        return _parent_windows(pid, _parents_windows())
    if sys.platform == "darwin":
        info = _ProcBsdInfo()
        filled = _libproc().proc_pidinfo(pid, 3, 0, ctypes.byref(info), ctypes.sizeof(info))  # PROC_PIDTBSDINFO
        parent = info.ids[4] if filled == ctypes.sizeof(info) else 0
    else:
        fields = _stat_fields(pid)
        parent = int(fields[1]) if fields is not None and len(fields) > 1 else 0  # field 4, `ppid`
    return parent if parent > 1 else None


def _proc(name: str) -> str:
    """`/proc/<name>` as it reads now: by its descriptor alone, as every look at the runs at work asks hundreds of them and a path object
    and a text file around each cost four times the read (2026-12-31)."""
    descriptor = os.open(f"/proc/{name}", os.O_RDONLY)   # never inherited (PEP 446); no O_CLOEXEC, a name Windows lacks: there the file is absent, an OSError
    try:
        said = b""
        while chunk := os.read(descriptor, 65536):
            said += chunk
    finally:
        os.close(descriptor)
    return said.decode(errors="replace")


def process_program(pid: int) -> str | None:
    """The program process `pid` runs, by its short name (`claude`; Windows: without `.exe`); None when it is gone.
    Linux: `/proc/<pid>/comm`; macOS: libproc's BSD info; Windows: a Toolhelp snapshot."""
    if sys.platform == "win32":
        entry = process_programs(frozenset({pid})).get(pid)
        return entry[1].removesuffix(".exe") if entry is not None else None
    if sys.platform == "darwin":
        info = _ProcBsdInfo()
        filled = _libproc().proc_pidinfo(pid, 3, 0, ctypes.byref(info), ctypes.sizeof(info))  # PROC_PIDTBSDINFO
        return info.comm.decode(errors="replace") if filled == ctypes.sizeof(info) else None
    try:
        return _proc(f"{pid}/comm").strip()
    except OSError:
        return None


def process_ancestry(pid: int) -> tuple[tuple[int, int | None], ...]:
    """Each ancestor of `pid`, nearest first, as (pid, `process_started`): one process for good."""
    found: list[tuple[int, int | None]] = []
    # Windows: one snapshot of every process serves the whole walk.
    parent_of = functools.partial(_parent_windows, parents=_parents_windows()) if sys.platform == "win32" else process_parent
    parent = parent_of(pid)
    while parent is not None and len(found) < 64:
        found.append((parent, process_started(parent)))
        parent = parent_of(parent)
    return tuple(found)


def process_exited(pid: int) -> bool:
    """Whether `pid` is a process that has EXITED but still holds its pid: a zombie its parent has not
    collected yet (Linux state Z, or X while being removed). Every pid probe (`kill(pid, 0)`, `/proc/<pid>`)
    still finds it, so a liveness test without this keeps a finished run « running » for as long as its
    parent never waits on it. False where there is no `/proc` (it cannot tell)."""
    fields = _stat_fields(pid)
    return fields is not None and bool(fields) and fields[0] in ("Z", "X")


_SHELLS = frozenset(PLACE_RULES.rest_shells)


def _children(pid: int) -> list[int]:
    """The direct children of `pid` (Linux: `/proc/<pid>/task/*/children`); empty when it has none or cannot be read."""
    found: list[int] = []
    try:
        for task in os.listdir(f"/proc/{pid}/task"):
            found.extend(int(child) for child in _proc(f"{pid}/task/{task}/children").split())
    except (OSError, ValueError):
        pass
    return found


def sleeps_in_shell(pid: int) -> bool:
    """Whether `pid` (an agent CLI) only waits out a timer: it has a shell child (a tool call's) and every process
    at the end of its tool shells' trees is `sleep` (`PlaceRules.rest_program`), so it runs nothing. A poll loop between two of its commands
    reads False for that moment. Linux only (`/proc`); False elsewhere, where it cannot tell."""
    if sys.platform in ("win32", "darwin"):
        return False
    leaves: list[str | None] = []
    for shell in (child for child in _children(pid) if process_program(child) in _SHELLS):
        below, depth = [shell], 0
        while below and depth < 16:
            ended = [(node, _children(node)) for node in below]
            leaves.extend(process_program(node) for node, children in ended if not children and node != shell)
            below = [child for _node, children in ended for child in children]
            depth += 1
    return bool(leaves) and all(leaf == PLACE_RULES.rest_program for leaf in leaves)


#: How a run's own scope is named (`ceiling.run_scope_name`): this prefix, the run id, a nonce.
RUN_SCOPE_PREFIX = "galaius-run-"
_RUN_SCOPE = re.compile(re.escape(RUN_SCOPE_PREFIX) + r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})-[0-9a-f]{8}\.scope")


def unit_run(unit: str | None) -> str | None:
    """The run `unit` is named for as its own scope; None for any other unit. A name alone proves nothing: any process of
    the user starts a scope under any name (`scope_made_for`)."""
    found = _RUN_SCOPE.fullmatch(unit or "")
    return found.group(1) if found else None


#: How long the user manager may take to say a unit's InvocationID before the unit is read as unverified.
_INVOCATION_SECONDS = 5.0
#: Where the system's own programs are: the user manager is asked through `systemctl` found here, never on a caller's PATH.
_SYSTEM_PROGRAMS = "/usr/bin:/bin:/usr/sbin:/sbin:/run/current-system/sw/bin"
#: How long « not this run's scope » stands before the manager and the record are asked again (a record learns its scope
#: a moment after launch; a manager under load answers late).
_UNMADE_SECONDS = 5.0
#: Why a scope named for a run is not that run's (`RunScope.unmade`): the user manager started it for someone else, or
#: does not answer for it while the process in it does not descend from the run's recorded process.
UnmadeScope = Literal["foreign", "unvouched"]


def system_program(name: str) -> str | None:
    """The system's own program `name` (`_SYSTEM_PROGRAMS`), never one a caller's PATH puts first; None where there is
    none, or off Linux."""
    return shutil.which(name, path=_SYSTEM_PROGRAMS) if sys.platform == "linux" else None


def scope_invocation(unit: str) -> str | None:
    """The InvocationID the user manager gave live unit `unit`: one per start of a unit, which no process sets and no
    later unit of the same name gets again. Asked of this user's own manager at its fixed address (`/run/user/<uid>`, as
    `transient_service` reads it) through the system's `systemctl`: a caller's `XDG_RUNTIME_DIR`, bus address or PATH
    never choose who answers (2026-12-22: an unreachable address made a run's scope unverified, a program of that name
    first on PATH would have answered for the manager). None where the manager holds no such unit, does not answer in
    time, or there is none."""
    systemctl = system_program("systemctl")
    if systemctl is None:
        return None
    runtime = f"/run/user/{os.getuid()}"
    manager = {"XDG_RUNTIME_DIR": runtime, "DBUS_SESSION_BUS_ADDRESS": f"unix:path={runtime}/bus", "PATH": _SYSTEM_PROGRAMS}
    try:
        shown = subprocess.run([systemctl, "--user", "show", "--property=InvocationID", "--value", "--", unit],
                               capture_output=True, text=True, timeout=_INVOCATION_SECONDS, check=False, env=manager)
    except (OSError, subprocess.SubprocessError):
        return None
    return shown.stdout.strip() or None


class RunStarts(BaseModel):
    """What a run's record tells of where the run was started: the InvocationIDs of the scopes it was started in, turn
    after turn and job after job (`RunScope`), and its processes (pid, start time) that live: the recorded one, and the
    one of each job it started to outlive its turn (`RunScope.awaited`), which its caller left at once."""

    model_config = ConfigDict(frozen=True)

    invocations: frozenset[str] = frozenset()
    processes: frozenset[tuple[int, int]] = frozenset()


class RunScope(BaseModel):
    """One start of a run's own scope: its unit and the InvocationID the user manager started it under, read together
    (`of`) and recorded together (`AgentRun.scopes`). `awaited`: the process (pid, start time) that announced the scope
    before it existed, verified as the run and about to move into it (`galaius.agents.outlive`): the scope's
    InvocationID is learned once that process lives in it, and what descends from that process is the run's job."""

    model_config = ConfigDict(frozen=True)

    unit: str | None = None
    invocation: str | None = None
    awaited: tuple[int, int] | None = None

    @classmethod
    def of(cls, unit: str | None) -> Self:
        """`unit` as the user manager holds it now; neither without a unit."""
        return cls(unit=unit, invocation=scope_invocation(unit)) if unit is not None else cls()

    #: What a run's record tells of its starts (`RunStarts`), the user manager not asked; None when this PC's registry
    #: holds no record of the run. Bound by the registry, the one store of run records, which this module cannot import (`bind`).
    _started_in: ClassVar[Callable[[str], RunStarts | None] | None] = None
    #: Has a run's record learn the scopes it does not hold yet, asking the user manager (bound with `_started_in`).
    _learn: ClassVar[Callable[[str], None] | None] = None
    #: Until when (clock time) a run's record is not taught again from a process its tree already vouches for (`_teach`).
    _taught: ClassVar[dict[str, float]] = {}
    #: The (run, unit, cgroup) found to be a run's own in this process, for good: a cgroup is one start of one unit.
    _made: ClassVar[set[tuple[str, str, int]]] = set()
    #: Those found not to be, each with why and until the clock time it is asked again (`_UNMADE_SECONDS`).
    _unmade: ClassVar[dict[tuple[str, str, int | None], tuple[float, UnmadeScope]]] = {}

    @classmethod
    def bind(cls, started_in: Callable[[str], RunStarts | None], learn: Callable[[str], None]) -> None:
        cls._started_in, cls._learn = started_in, learn

    @classmethod
    def _teach(cls, run: str) -> None:
        """Run `run`'s record learns its scopes (`_learn`), at most once per `_UNMADE_SECONDS` in this process: asked
        after the process tree has already answered, a silent user manager costs one wait, never one per reading
        (2026-12-22: one gate reading asked it 7 times, up to 5 s each)."""
        if cls._learn is not None and cls._taught.get(run, 0.0) <= time.monotonic():
            cls._learn(run)
            cls._taught[run] = time.monotonic() + _UNMADE_SECONDS

    @classmethod
    def unmade(cls, run: str, unit: str, pid: int) -> UnmadeScope | None:
        """Why `unit`, a scope named for run `run` holding process `pid`, is not one that run was started in; None when it
        is (2026-12-22: a process in a scope it named `galaius-run-<a live run's id>-<any nonce>.scope` itself was read as
        that run, and started what that run's role starts). It is the run's when `pid` descends from one of the run's
        processes (`RunStarts.processes`, read from the kernel, before the manager is asked anything), else when the user manager gives the scope an InvocationID the
        run's record keeps: a scope of an earlier turn still alive, a job the run started to outlive its turn. A scope
        anyone else started, under a new name or a finished turn's, is `foreign`; one the manager does not answer for,
        its process tree not leading to the run, is `unvouched`. A run with no record here is named as before (it starts
        and sends nothing: every gate refuses a run without a record), as is every run in a process that reads no records."""
        if cls._started_in is None:
            return None
        key = (run, unit, _cgroup_inode(pid))
        if key in cls._made:
            return None
        until, why = cls._unmade.get(key, (0.0, None))
        if why is not None and until > time.monotonic():
            return why
        started = cls._started_in(run)
        if started is None:
            return None
        if not started.processes.isdisjoint(((pid, process_started(pid)), *process_ancestry(pid))):
            cls._teach(run)     # the tree answered first; the record still learns the scope, for what outlives this tree
            return None
        invocation = scope_invocation(unit)
        if invocation is not None and invocation not in started.invocations and cls._learn is not None:
            cls._learn(run)     # the manager answers: a scope the record does not hold yet may be the run's newest
            started = cls._started_in(run) or started
        if invocation is None or invocation not in started.invocations:
            why = "unvouched" if invocation is None else "foreign"
            cls._unmade[key] = (time.monotonic() + _UNMADE_SECONDS, why)
            return why
        if key[2] is not None:
            cls._made.add(key)
        return None


def _cgroup_inode(pid: int) -> int | None:
    """The inode of the cgroup holding `pid`: one per cgroup ever made, so a unit started again under a name is another."""
    try:
        lines = Path(f"/proc/{pid}/cgroup").read_text().splitlines()
        path = next((line.partition("::")[2] for line in lines if line.startswith("0::")), "")
        return os.stat(f"/sys/fs/cgroup{path}").st_ino if path else None
    except OSError:
        return None


def transient_service(unit: str | None) -> bool:
    """Whether `unit` is a service the user manager runs from no unit file: one `systemd-run` started (whatever name it
    was given), its process a child of the manager, outside the process tree it was asked from. A unit file installed
    (`galaius-machine.service`, a terminal's) is none; a scope never is (its process keeps its parent)."""
    return bool(unit) and unit.endswith(".service") and (Path(f"/run/user/{os.getuid()}/systemd/transient") / unit).exists()


def systemd_booted() -> bool:
    """Whether systemd runs this system (sd_booted(3)): its processes then live in units (`process_unit`)."""
    return Path("/run/systemd/system").is_dir()


#: The scopes the programs a person opens himself live in: his desktop's (`app-….scope`), his terminal's
#: (`vte-spawn-….scope`), a login's (`session-N.scope`).
_PERSON_SCOPE = re.compile(r"(?:app-.+|vte-spawn-.+|session-\d+)\.scope")


def person_opened(pid: int) -> bool:
    """Whether process `pid` runs where the programs a person opens himself run (`_PERSON_SCOPE`): any other unit is not his
    (a run's scope, a task's, tmux's, a container's, a service and what it starts), and a system without systemd, having no
    unit to read, never says so."""
    unit = process_unit(pid) if systemd_booted() else None
    return unit is not None and _PERSON_SCOPE.fullmatch(unit) is not None and unit_run(unit) is None


class ScopeAbove(BaseModel):
    """What the run scopes of a process and its ancestors say of who it acts as: `run`, whose own scope holds it or its
    nearest ancestor in one; `passed`, why a scope named for a run was passed over on the way (`RunScope.unmade`)."""

    model_config = ConfigDict(frozen=True)

    run: str | None = None
    passed: UnmadeScope | None = None

    @classmethod
    def of(cls, pid: int) -> Self:
        passed = None
        for candidate in (pid, *(ancestor for ancestor, _started in process_ancestry(pid))):
            unit = process_unit(candidate)
            if (run := unit_run(unit)) is None:
                continue
            if (why := RunScope.unmade(run, unit, candidate)) is None:
                return cls(run=run, passed=passed)
            passed = passed or why
        return cls(passed=passed)


def run_of_process(pid: int) -> str | None:
    """The run whose own scope holds `pid` or its nearest ancestor in one (`unit_run`, a scope that run was started in:
    `RunScope.unmade`): `env -u`, `setsid` and a scope `systemd-run --scope` names leave a process in that scope, or
    below a process that is; a scope it named for another run is passed over, and the scope above it answers."""
    return ScopeAbove.of(pid).run


def unmade_run_scope(pid: int) -> UnmadeScope | None:
    """Why `pid` lives in or below a scope named for a run that is not that run's (`RunScope.unmade`), with no run's own
    scope above it; None when it does not: a process that named its scope like a run's and left its starter, or one
    whose scope the user manager does not vouch for. It is no run, and never the person (`Caller.unowned`)."""
    above = ScopeAbove.of(pid)
    return above.passed if above.run is None else None


def process_unit(pid: int) -> str | None:
    """The systemd unit holding `pid` (a `run-….scope` / `….service`), from its cgroup v2 path: the journal
    records how that unit ENDED (out of memory, a failure) under its name, never under the pid. None off
    systemd, for a pid already gone, or in a cgroup no unit owns."""
    try:
        lines = Path(f"/proc/{pid}/cgroup").read_text().splitlines()
    except OSError:
        return None
    path = next((line.partition("::")[2] for line in lines if line.startswith("0::")), "")
    leaf = path.rstrip("/").rpartition("/")[2]
    return leaf if leaf.endswith((".scope", ".service")) else None


def _stat_fields(pid: int) -> list[str] | None:
    """`/proc/<pid>/stat` from field 3 (`state`) on, or None when it cannot be read."""
    try:
        stat_line = _proc(f"{pid}/stat")
    except OSError:
        return None
    # `comm` (field 2) may hold spaces and parentheses: fields restart after its last ')'.
    return stat_line.rpartition(")")[2].split()


class _ProcBsdInfo(ctypes.Structure):
    """`struct proc_bsdinfo` (<sys/proc_info.h>), up to the start time."""

    _fields_ = [
        ("ids", ctypes.c_uint32 * 12),  # flags, status, xstatus, pid, ppid, uid, gid, ruid, rgid, svuid, svgid, rfu
        ("comm", ctypes.c_char * 16),
        ("name", ctypes.c_char * 32),
        ("counts", ctypes.c_uint32 * 6),  # nfiles, pgid, pjobc, tdev, tpgid, nice
        ("start_sec", ctypes.c_uint64),
        ("start_usec", ctypes.c_uint64),
    ]


@functools.cache
def _libproc() -> ctypes.CDLL:
    libproc = ctypes.CDLL(ctypes.util.find_library("proc") or "/usr/lib/libproc.dylib", use_errno=True)
    libproc.proc_pidinfo.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int)
    libproc.proc_pidinfo.restype = ctypes.c_int
    return libproc


def _started_darwin(pid: int) -> int | None:
    """`pbi_start_tvsec` / `pbi_start_tvusec` of `proc_pidinfo(pid, PROC_PIDTBSDINFO)`; None when
    libproc fills less than the whole struct (the process is gone)."""
    info = _ProcBsdInfo()
    filled = _libproc().proc_pidinfo(pid, 3, 0, ctypes.byref(info), ctypes.sizeof(info))  # PROC_PIDTBSDINFO
    if filled != ctypes.sizeof(info):
        return None
    return info.start_sec * 1_000_000 + info.start_usec


class _ProcessEntry(ctypes.Structure):
    """Windows's PROCESSENTRY32W: one process of a Toolhelp snapshot."""
    _fields_ = [("dwSize", ctypes.c_uint32), ("cntUsage", ctypes.c_uint32), ("th32ProcessID", ctypes.c_uint32),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", ctypes.c_uint32), ("cntThreads", ctypes.c_uint32),
                ("th32ParentProcessID", ctypes.c_uint32), ("pcPriClassBase", ctypes.c_long), ("dwFlags", ctypes.c_uint32),
                ("szExeFile", ctypes.c_wchar * 260)]


def _parent_windows(pid: int, parents: Mapping[int, int]) -> int | None:
    """`pid`'s parent in a snapshot (`_parents_windows`). Windows records the parent's pid only, which a later process
    may reuse: a parent counts only when it started no later than `pid`."""
    parent = parents.get(pid)
    started, own = (process_started(parent) if parent else None), process_started(pid)
    return parent if started is not None and own is not None and started <= own else None


def _parents_windows() -> dict[int, int]:
    """Each process's parent pid, from one Toolhelp snapshot of every process; empty when the system refuses one."""
    return {pid: parent for pid, (parent, _program) in _processes_windows().items()}


def process_lineage(pid: int) -> tuple[tuple[int, str], ...]:
    """Windows: `pid` then each ancestor, nearest first, as (pid, program file name), from one snapshot;
    empty when `pid` is gone."""
    processes = _processes_windows()
    parents = {pid: parent for pid, (parent, _program) in processes.items()}
    found: list[tuple[int, str]] = []
    current: int | None = pid
    while current is not None and current in processes and len(found) < 64:
        found.append((current, processes[current][1]))
        current = _parent_windows(current, parents)
    return tuple(found)


def process_descendants(root: int) -> dict[int, tuple[int, str]]:
    """Windows: every living process below `root` (a reused parent pid never counts), as pid -> (parent pid,
    program file name), from one snapshot."""
    processes = _processes_windows()
    parents = {pid: parent for pid, (parent, _program) in processes.items()}
    found: dict[int, tuple[int, str]] = {}
    for pid, (parent, program) in processes.items():
        current, seen = pid, 0
        while (above := _parent_windows(current, parents)) is not None and seen < 64:
            if above == root:
                found[pid] = (parent, program)
                break
            current, seen = above, seen + 1
    return found


def process_programs(pids: frozenset[int]) -> dict[int, tuple[int, str]]:
    """Windows: those of `pids` still living, as pid -> (parent pid, program file name), from one snapshot."""
    return {pid: entry for pid, entry in _processes_windows().items() if pid in pids} if pids else {}


def _processes_windows() -> dict[int, tuple[int, str]]:
    """Each process's (parent pid, program file name), from one Toolhelp snapshot; empty when the system refuses one."""
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    kernel32.Process32FirstW.argtypes = kernel32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_ProcessEntry))
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    snapshot = kernel32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if snapshot is None or snapshot == ctypes.c_void_p(-1).value:  # INVALID_HANDLE_VALUE
        return {}
    try:
        entry, parents = _ProcessEntry(dwSize=ctypes.sizeof(_ProcessEntry)), {}
        found = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while found:
            parents[entry.th32ProcessID] = (entry.th32ParentProcessID, entry.szExeFile)
            found = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
        return parents
    finally:
        kernel32.CloseHandle(snapshot)


def _started_windows(pid: int) -> int | None:
    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.GetProcessTimes.argtypes = (wintypes.HANDLE, *(ctypes.POINTER(wintypes.FILETIME),) * 4)
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
        if not kernel32.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user)):
            return None
        return created.dwHighDateTime << 32 | created.dwLowDateTime
    finally:
        kernel32.CloseHandle(handle)
