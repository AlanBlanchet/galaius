"""A command answered by a process that has galaius loaded already: no interpreter start, no imports per command.
Off by default (`Preloaded.SWITCH_VARIABLE`).

`galaius agents spawn` is how an agent starts another, and a fresh `galaius` process spent ~2 s importing before it did
anything (2026-11-29: 4.3 s from the command to the agent's launch, a refusal 2.8 s). On Linux the machine runner keeps
one process per runtime with the modules of the commands it serves loaded (`serve`, started and kept by `keep`); the
program sends it its command line, environment, folder and its three streams over a socket private to this user, and a
fork of that process runs the command as this process would have: in the caller's own cgroup (its run scope: who it acts
as, what stops it, the agents' memory ceiling), as the caller's run, with its limits, umask and folder, writing to its
streams, signals passed on, its exit code handed back (`answer`). Nothing else (no runner, another runtime active,
another code tree, a process the fork could not stand in for: another namespace, a sandbox, a fenced run) and the
program runs the command itself, as before.

The program side imports the standard library only: it is what every served command pays before its answer."""

import array
import hashlib
import json
import os
import signal
import socket
import struct
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import ClassVar

_LENGTH = struct.Struct(">I")


class Declined(Exception):
    """The preloaded process will not run this command; the program runs it itself."""


class Preloaded:
    #: Command lines (their leading words) a preloaded process answers. Each is short-lived or fine where it runs: in
    #: the caller's cgroup, under the caller's limits.
    commands: ClassVar[tuple[tuple[str, ...], ...]] = (("agents", "spawn"),)
    #: The modules those commands need, loaded once by `serve` (the command group registers its commands on import).
    modules: ClassVar[tuple[str, ...]] = ("galaius.cli.commands.agents", "galaius.cli.root", "galaius.machine.peer.broker",
                                          "galaius.machine.connection.runner")  # the PC link a catalog read loads
    #: Off unless `1`, in the runner's environment (it keeps a preloaded process) and in the program's (it asks one).
    #: Off by default because a fork does not yet stand in exactly for its caller: its process ancestry is the runner's
    #: (`reg.ancestor_run`, `Asker.here` read it), and what the preload read once (settings built at import, model and
    #: benchmark caches, terminal formatting) is the runner's too.
    SWITCH_VARIABLE: ClassVar[str] = "GALAIUS_PRELOADED"
    #: Seconds the program waits for the preloaded process to take its command before running it itself.
    TAKE_SECONDS: ClassVar[float] = 5.0
    #: Seconds a value the preloaded process reads ahead for every command (the login shell's PATH) is kept before it is
    #: read again: what a fresh process would have read is at most this old.
    REFRESH_SECONDS: ClassVar[float] = 60.0
    #: Largest command line + environment a program may send.
    FRAME_MAX: ClassVar[int] = 4 << 20
    #: Signals the program passes on to the fork running its command (a terminal's Ctrl-C, a timeout's TERM): names, since
    #: this module loads on Windows too (the program's entry), where most do not exist.
    FORWARDED: ClassVar[tuple[str, ...]] = ("SIGINT", "SIGTERM", "SIGHUP", "SIGQUIT")
    #: Those ending a process by default: the fork says it was ended by one before it ends.
    ENDING: ClassVar[tuple[str, ...]] = ("SIGTERM", "SIGHUP", "SIGQUIT")
    #: The namespaces a caller must share with the preloaded process: another one sees other files, processes or users.
    NAMESPACES: ClassVar[tuple[str, ...]] = ("mnt", "pid", "user", "net", "ipc", "uts", "cgroup")

    # ---- where it listens -------------------------------------------------------------------------------------------

    @staticmethod
    def key() -> str:
        """Which code a process runs: its interpreter, the galaius package it imports and the PYTHONPATH it honours. A
        program and a preloaded process meet only when they agree (a development checkout, a test's path, another
        runtime each get their own, or none)."""
        import galaius

        honoured = "" if sys.flags.ignore_environment else os.environ.get("PYTHONPATH", "")
        identity = f"{os.path.realpath(sys.executable)}\0{os.path.dirname(os.path.realpath(galaius.__file__))}\0{honoured}"
        return hashlib.sha256(identity.encode()).hexdigest()[:16]

    @classmethod
    def socket_path(cls) -> Path | None:
        """`$XDG_RUNTIME_DIR/galaius/cli-<key>.sock`; None without a runtime folder (no user session) or off Linux."""
        runtime_folder = os.environ.get("XDG_RUNTIME_DIR")
        if not sys.platform.startswith("linux") or not runtime_folder:
            return None
        return Path(runtime_folder) / "galaius" / f"cli-{cls.key()}.sock"

    @classmethod
    def on(cls) -> bool:
        return os.environ.get(cls.SWITCH_VARIABLE) == "1"

    @classmethod
    def serves(cls, arguments: tuple[str, ...]) -> bool:
        return cls.on() and any(arguments[: len(command)] == command for command in cls.commands)

    # ---- the program's side -----------------------------------------------------------------------------------------

    @classmethod
    def answer(cls, arguments: tuple[str, ...]) -> int | None:
        """The exit code of `arguments` run by the preloaded process, or None: the program runs it itself (nothing
        listens, the command is not served, the process declined it before doing anything)."""
        if not cls.serves(arguments) or (path := cls.socket_path()) is None:
            return None
        try:
            for descriptor in (0, 1, 2):
                os.fstat(descriptor)
        except OSError:
            return None  # a stream closed: nothing to hand over
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            connection.settimeout(cls.TAKE_SECONDS)
            connection.connect(str(path))
            umask = os.umask(0)
            os.umask(umask)
            unbuffered = bool(getattr(sys.stdout, "write_through", False))  # `-u`, PYTHONUNBUFFERED: as this interpreter was started
            body = json.dumps({"argv": list(arguments), "environment": dict(os.environ), "cwd": os.getcwd(), "umask": umask, "unbuffered": unbuffered}).encode()
            connection.sendmsg([_LENGTH.pack(len(body)), body], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", (0, 1, 2)))])
            replies = connection.makefile("rb")
            taken = json.loads(replies.readline() or b"{}")
            if "pid" not in taken:
                return None  # declined, or gone before taking it: nothing ran
            connection.sendall(b"\n")  # go: from here on the command is the fork's
        except (OSError, ValueError):
            connection.close()
            return None
        return cls._follow(connection, replies, int(taken["pid"]))

    @classmethod
    def _follow(cls, connection: socket.socket, replies, pid: int) -> int:
        """Wait for the fork's end, passing it the signals this program receives; its exit code, or its signal raised here."""
        opened = getattr(os, "pidfd_open", None)  # absent from some interpreter builds
        try:
            handle = None if opened is None else opened(pid)
        except OSError:
            handle = None
        ended: dict = {}

        def passed_on(number: int, _frame) -> None:
            # The fork says how it ended before it ends: until then its pid is its own (a pidfd where there is one).
            try:
                if handle is not None:
                    signal.pidfd_send_signal(handle, number)
                elif not ended:
                    os.kill(pid, number)
            except OSError:
                pass

        for name in cls.FORWARDED:
            signal.signal(getattr(signal, name), passed_on)
        connection.settimeout(None)
        while True:
            try:
                line = replies.readline()
                break
            except InterruptedError:
                continue
            except OSError:
                line = b""
                break
        ended.update(json.loads(line) if line.strip() else {})
        if (number := ended.get("signal")) is not None:
            signal.signal(number, signal.SIG_DFL)
            os.kill(os.getpid(), number)
            return 128 + number
        if "exit" not in ended:
            print("ERROR: the process running this command ended without an exit code", file=sys.stderr)
            return 1
        return int(ended["exit"])

    # ---- the preloaded process --------------------------------------------------------------------------------------

    @classmethod
    def serve(cls, path: Path, run: Callable[[], None] | None = None) -> None:
        """Load the served commands' modules, then answer each connection on `path` with a fork running its command
        (`run`: the CLI's own, `galaius.cli.root.run`). Single-threaded, so every fork is clean. Leaves when its parent
        (the runner) is gone or another process took `path`."""
        import gc
        import importlib

        gc.disable()  # what it loads stays where it was loaded: its forks share those pages instead of copying them
        for module in cls.modules:
            importlib.import_module(module)
        if run is None:
            from galaius.cli.root import run
        from galaius.agents import registry

        registry._reader_code()  # the fingerprint of the stream-reading code this process (and so each fork) runs: once
        cls._read_ahead()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        staged = path.with_name(f".{path.name}.{os.getpid()}")
        staged.unlink(missing_ok=True)
        listener.bind(str(staged))
        os.chmod(staged, 0o600)
        listener.listen(64)
        os.replace(staged, path)  # a program connects to a process that is ready, never to a half-made one
        mine, parent, read = os.stat(path).st_ino, os.getppid(), time.monotonic()
        listener.settimeout(1.0)
        signal.signal(signal.SIGCHLD, signal.SIG_IGN)  # forks are reaped by the kernel
        signal.signal(signal.SIGTERM, lambda _number, _frame: sys.exit(0))  # stopped (its runner leaving): its socket goes too
        try:
            while os.getppid() == parent and cls._holds(path, mine):
                if time.monotonic() - read > cls.REFRESH_SECONDS:
                    cls._read_ahead()
                    gc.collect()  # what the read left behind (this process collects only here)
                    read = time.monotonic()
                try:
                    connection, _ = listener.accept()
                except TimeoutError:
                    continue
                gc.freeze()  # a fork's collector never walks (and so copies) what this process holds
                if os.fork() == 0:
                    gc.enable()
                    listener.close()
                    cls._run_fork(connection, run)
                connection.close()
        finally:
            if cls._holds(path, mine):
                path.unlink(missing_ok=True)

    @staticmethod
    def _holds(path: Path, inode: int) -> bool:
        try:
            return os.stat(path).st_ino == inode
        except OSError:
            return False

    @staticmethod
    def _read_ahead() -> None:
        """What every command would read first and a fork can inherit: the login shell's PATH (`shell_entries`, a
        login shell started: 0.4-0.7 s)."""
        import threading

        from galaius.host.processes import shell_entries

        shell_entries.cache_clear()
        shell_entries()
        if threading.active_count() != 1:
            raise RuntimeError("a preloaded process runs one thread: its forks could not be made safely")

    @classmethod
    def _run_fork(cls, connection: socket.socket, run: Callable[[], None]) -> None:
        """In the fork: become the caller, take the command, run it, report how it ended. Never returns."""
        signal.signal(signal.SIGCHLD, signal.SIG_DFL)
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        code: dict = {"exit": 1}
        try:
            try:
                cls._become(connection)
            except Declined as declined:
                connection.sendall(json.dumps({"declined": str(declined)}).encode() + b"\n")
                os._exit(0)
            connection.sendall(json.dumps({"pid": os.getpid()}).encode() + b"\n")
            connection.settimeout(cls.TAKE_SECONDS)
            if connection.recv(1) != b"\n":
                os._exit(0)  # the program gave up waiting and runs the command itself
            connection.settimeout(None)
            os.register_at_fork(after_in_child=connection.close)  # the command's own forks hold none of it

            def ended_by(number: int, _frame) -> None:
                """A signal that ends a process by default ends this one so, said first: the program ends by it too."""
                try:
                    connection.sendall(json.dumps({"signal": number}).encode() + b"\n")
                except OSError:
                    pass
                signal.signal(number, signal.SIG_DFL)
                os.kill(os.getpid(), number)

            for name in cls.ENDING:
                signal.signal(getattr(signal, name), ended_by)  # a command that sets its own handler keeps it, as it would anywhere
            code = cls._ran(run)
        except BaseException:  # noqa: BLE001 — reported below, whatever it was
            import traceback

            traceback.print_exc()
        finally:
            try:
                connection.sendall(json.dumps(code).encode() + b"\n")
            finally:
                os._exit(code.get("exit", 1))

    @staticmethod
    def _ran(run: Callable[[], None]) -> dict:
        """`run()` ended as an interpreter ending would: its exit code, its exit handlers run, its streams flushed."""
        import atexit
        import traceback

        ended: dict = {"exit": 0}
        try:
            run()
        except SystemExit as exit_:
            if exit_.code is None or isinstance(exit_.code, int):
                ended = {"exit": exit_.code or 0}
            else:
                print(exit_.code, file=sys.stderr)
                ended = {"exit": 1}
        except KeyboardInterrupt:
            traceback.print_exc()
            ended = {"signal": int(signal.SIGINT), "exit": 130}
        except BaseException:  # noqa: BLE001 — an uncaught error ends a command with its traceback and 1
            traceback.print_exc()
            ended = {"exit": 1}
        atexit._run_exitfuncs()
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.flush()
            except (OSError, ValueError, AttributeError):
                pass
        return ended

    @classmethod
    def _become(cls, connection: socket.socket) -> None:
        """Take on the calling process's place, identity and streams, or decline before anything ran."""
        from galaius.account.caller import Caller
        from galaius.agents import registry as reg
        from galaius.config.user import UserConfig
        from galaius.machine.peer.broker import peer_credentials

        pid, uid = peer_credentials(connection)
        if uid != os.getuid():
            raise Declined("another user's process")
        connection.settimeout(cls.TAKE_SECONDS)
        head = cls._received(connection, _LENGTH.size, fds=3)
        streams, (length,) = head[1], _LENGTH.unpack(head[0])
        if len(streams) != 3 or length > cls.FRAME_MAX:
            raise Declined("not a command")
        request = json.loads(cls._received(connection, length)[0])
        cls._refuse_stranger(pid)
        if (run := Caller.scope_run(pid)) is not None and (record := reg.get_run(run)) is not None and record.fence is not None:
            raise Declined("a fenced run's command runs in its fence")
        caller = Caller(environment=request["environment"], cwd=Path(request["cwd"]), pid=pid)
        cls._join_cgroup(pid)
        cls._take_limits(pid)
        os.umask(int(request["umask"]))
        try:
            os.chdir(caller.cwd)
        except OSError as error:
            raise Declined(f"its folder cannot be entered here ({error})") from None
        os.environ.clear()
        # Its run variables as its scope says (`Caller._scoped`), then config.env as the program's own start would apply
        # it (`command_bootstrap`): without it a spawn from a caller lacking the GALAIUS_AGENT_* lines re-applied the
        # product's agent limits to the shared slice (45 %, 6 places) between launches applying the person's (2026-12-05).
        os.environ.update(UserConfig.applied(caller.environment, portable=False))
        time.tzset()
        for descriptor, received in zip((0, 1, 2), streams):
            os.dup2(received, descriptor)
            os.close(received)
        cls._reopen_streams(unbuffered=bool(request.get("unbuffered")))
        from galaius.cli.entry import runs_here

        sys.argv = ["galaius", *request["argv"]]
        if not runs_here(tuple(request["argv"])):
            raise Declined("another runtime or a supervisor runs this command")

    @staticmethod
    def _received(connection: socket.socket, size: int, fds: int = 0) -> tuple[bytes, list[int]]:
        """Exactly `size` bytes, and the descriptors the first message carried."""
        data, descriptors = b"", []
        while len(data) < size:
            space = socket.CMSG_SPACE(fds * array.array("i").itemsize) if fds and not descriptors else 0
            chunk, ancillary, _flags, _address = connection.recvmsg(size - len(data), space)
            if not chunk:
                raise Declined("the program left")
            for level, kind, payload in ancillary:
                if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                    descriptors.extend(array.array("i", payload[: len(payload) - len(payload) % array.array("i").itemsize]))
            data += chunk
        return data, descriptors

    @classmethod
    def _refuse_stranger(cls, pid: int) -> None:
        """Decline a process the fork could not stand in for: in another namespace (other files, processes, users), or
        held by a sandbox this process is not in (no-new-privileges, a seccomp filter: a CLI's own command sandbox)."""
        try:
            for name in cls.NAMESPACES:
                if os.stat(f"/proc/{pid}/ns/{name}").st_ino != os.stat(f"/proc/self/ns/{name}").st_ino:
                    raise Declined(f"the caller lives in another {name} namespace")
            theirs, mine = cls._status(pid), cls._status("self")
        except OSError as error:
            raise Declined(f"the caller cannot be read ({error})") from None
        for field in ("NoNewPrivs", "Seccomp"):
            if theirs.get(field, "0") != mine.get(field, "0"):
                raise Declined("the caller runs in a sandbox")

    @staticmethod
    def _status(pid: int | str) -> dict[str, str]:
        return dict(line.split(":\t", 1) for line in Path(f"/proc/{pid}/status").read_text().splitlines() if ":\t" in line)

    @staticmethod
    def _join_cgroup(pid: int) -> None:
        """Into the caller's cgroup: its run scope (its run, what stops it), its slice (the agents' ceiling)."""
        try:
            group = next(line[3:] for line in Path(f"/proc/{pid}/cgroup").read_text().splitlines() if line.startswith("0::"))
            Path(f"/sys/fs/cgroup{group}/cgroup.procs").write_text(str(os.getpid()))
        except (OSError, StopIteration) as error:
            raise Declined(f"its cgroup cannot be joined ({error})") from None

    @staticmethod
    def _take_limits(pid: int) -> None:
        """The caller's resource limits (a `ulimit` it set: exactly, or declined), CPUs and niceness; its OOM score where
        it is higher (an agent's 500: as killable as it), this process's where lower (no process may lower its own)."""
        import resource

        for name in dir(resource):
            if name.startswith("RLIMIT_"):
                kind = getattr(resource, name)
                try:
                    resource.setrlimit(kind, resource.prlimit(pid, kind))
                except (OSError, ValueError) as error:
                    raise Declined(f"its limits cannot be taken ({error})") from None
        try:
            os.sched_setaffinity(0, os.sched_getaffinity(pid))
            if (nice := os.getpriority(os.PRIO_PROCESS, pid)) > os.getpriority(os.PRIO_PROCESS, 0):
                os.setpriority(os.PRIO_PROCESS, 0, nice)
            theirs = int(Path(f"/proc/{pid}/oom_score_adj").read_text())
            if theirs > int(Path("/proc/self/oom_score_adj").read_text()):
                Path("/proc/self/oom_score_adj").write_text(str(theirs))
        except (OSError, ValueError) as error:
            raise Declined(f"its scheduling cannot be taken ({error})") from None

    @staticmethod
    def _reopen_streams(*, unbuffered: bool) -> None:
        """Python's streams over the caller's descriptors, as an interpreter starting on them makes them: a terminal's
        stdout line-buffered, a pipe's block-buffered, every one written through when the caller's was (`unbuffered`)."""
        import io

        def text(descriptor: int, mode: str) -> io.TextIOWrapper:
            raw = io.FileIO(descriptor, mode, closefd=False)
            buffered = io.BufferedReader(raw) if mode == "r" else raw if unbuffered else io.BufferedWriter(raw)  # `-u`: no binary buffer
            interactive = raw.isatty()
            return io.TextIOWrapper(buffered, encoding="utf-8", errors="strict" if descriptor != 2 else "backslashreplace",
                                    line_buffering=interactive or descriptor == 2, write_through=descriptor == 2 or unbuffered)

        sys.stdin, sys.stdout, sys.stderr = text(0, "r"), text(1, "w"), text(2, "w")
        sys.__stdin__, sys.__stdout__, sys.__stderr__ = sys.stdin, sys.stdout, sys.stderr

    # ---- kept by the runner -----------------------------------------------------------------------------------------

    @classmethod
    async def keep(cls) -> None:
        """Run this runtime's preloaded process for as long as the caller (the machine runner) runs, started again
        after it ends (a crash, a stop); ended when this is cancelled. Linux only; nothing elsewhere."""
        import asyncio
        import logging

        log = logging.getLogger(__name__)
        if (path := cls.socket_path()) is None or not cls.on():
            await asyncio.Event().wait()  # off (`SWITCH_VARIABLE`) or no place to listen
        command = [sys.executable, "-I" if sys.flags.isolated else "-P", "-m", "galaius.cli.preloaded", str(path)]
        while True:
            process = await asyncio.create_subprocess_exec(*command, stdin=asyncio.subprocess.DEVNULL)
            try:
                code = await process.wait()
            except asyncio.CancelledError:
                if process.returncode is None:
                    process.terminate()
                raise
            log.warning("the preloaded command process ended (%s): started again in 30 s", code)
            await asyncio.sleep(30)


if __name__ == "__main__":
    from galaius.cli.preloaded import Preloaded as Served  # the importable class, never this `__main__` copy of it

    Served.serve(Path(sys.argv[1]))
