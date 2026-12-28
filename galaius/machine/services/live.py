"""A service at work: one process tree in the server fence, under bounds set before it starts, spoken to over its own
standard input and output (MCP), and served two things only: its tool list and tool calls.

- The fence (`LiveService.fenced`): `ServerFence` with the service's install folders read-only and its work folder as the one
  writable place (`EXCHANGE`, where it starts). No host: a service has no way out to the web.
- The bounds (`ServiceBounds`): a scope of the user's service manager with memory (no swap), processors and tasks capped, and
  the kernel's own limit on the size of one file. They are read back from the scope once the service answers: a bound that
  is not there ends it (`no_limits`). The fence's temporary folders live in memory, so they count in the memory bound.
- Its folder is weighed from its first second, each second it is asked anything (`weigh`): the plain files in it, the files
  it deleted and still holds open, a folder it closed (counted as full), and the free space its disk keeps.
- What it is served: its `instructions` are never read, and a request it makes of its own (use the person's model, ask him
  something, list folders) is answered with a refusal. One answer line over `ANSWER_MAX` ends it.
- What it says is never kept without bound: a notification is read and dropped, and more than `SAID` answers or requests
  waiting unread (between two calls nobody reads) end it. Nor is it read without bound: more than `NOISE` bytes nobody
  waits for (dropped lines, its error stream) between two requests of ours end it.
- Nothing of ours waits on it for ever: every write to it is made under a time limit (`_due`) that ends the service, and
  so the write, when it does not read; what it may make us write back is short (`OWN` refusals, each of a short id).
- A start ends in a ready service or in none: whatever goes wrong between its first process and its being ready, that
  process tree is ended. Whoever starts it is handed it as soon as it exists (`born`), so it can be ended from outside."""

import json
import os
import queue
import shutil
import stat
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, ClassVar, Self
from uuid import uuid4

from galaius_core import SERVICE_CALL_SECONDS, SERVICE_TEXT_MAX, SERVICE_TOOLS_MAX, ServiceRefused, service_tools_fit
from galaius_core.tools.mcp_tool import McpTool
from pydantic import BaseModel, ConfigDict, Field, SkipValidation, ValidationError

from galaius.isolation.fence import FenceBind, ServerFence
from galaius.machine.services.work import ServiceWork


class ServiceBounds(BaseModel):
    """What one live service may use of the PC."""

    model_config = ConfigDict(frozen=True)
    memory: int = 4 << 30
    processors: int = 4
    tasks: int = 256
    #: The most bytes of one file it writes (RLIMIT_FSIZE).
    file: int = 512 << 20
    #: The most its work folder holds, measured while it lives (`ServiceWork.weight`).
    folder: int = 2 << 30
    files: int = 5000
    #: Seconds one call may take, and seconds without a call before it is ended.
    call: float = SERVICE_CALL_SECONDS
    idle: float = 30 * 60
    #: The least free space the disk of its folder keeps: below it no service starts, and one at work is ended.
    free: int = 4 << 30
    #: The control files of a scope holding what was asked, as the kernel writes them back.
    READ_BACK: ClassVar[tuple[str, ...]] = ("memory.max", "memory.swap.max", "pids.max", "cpu.max")

    @property
    def asked(self) -> dict[str, str]:
        """`READ_BACK` as a scope with these bounds reads."""
        return {"memory.max": str(self.memory), "memory.swap.max": "0", "pids.max": str(self.tasks), "cpu.max": f"{self.processors * 100_000} 100000"}

    def scoped(self, unit: str, argv: list[str]) -> list[str]:
        """`argv` started in a scope `unit` of the user's service manager with these bounds. ServiceRefused `no_limits` where
        the programs that set them are missing: a service never starts unbounded."""
        manager, limiter = shutil.which("systemd-run"), shutil.which("prlimit")
        if manager is None or limiter is None:
            raise ServiceRefused("no_limits", "this computer cannot bound a service's memory, tasks and files (no user service manager): it is not started")
        return [manager, "--user", "--scope", "--quiet", "--collect", f"--unit={unit}", "-p", f"MemoryMax={self.memory}", "-p", "MemorySwapMax=0",
                "-p", f"CPUQuota={self.processors * 100}%", "-p", f"TasksMax={self.tasks}", "--", limiter, f"--fsize={self.file}", "--core=0", "--", *argv]

    @staticmethod
    def group(pid: int) -> Path:
        """The control folder of the scope process `pid` runs in. OSError when it ended."""
        return Path("/sys/fs/cgroup") / Path(f"/proc/{pid}/cgroup").read_text(encoding="utf-8").strip().rpartition("::")[2].lstrip("/")

    def held(self, pid: int) -> bool:
        """Whether the scope process `pid` runs in really holds these bounds."""
        try:
            group = self.group(pid)
            return all((group / name).read_text(encoding="utf-8").strip() == value for name, value in self.asked.items())
        except OSError:
            return False


class LiveService(BaseModel):
    """One started service. `start` returns it once it answered `initialize` under its bounds; `tools` and `call` are the
    whole of what it is asked; `stop` ends its tree. Every failure is a `ServiceRefused`: `stopped` when it ended or
    misbehaved (what it held is gone), `timed_out`, `busy` (one call at a time), `no_limits`, `folder_full`, `too_big` (its
    tool list)."""

    model_config = ConfigDict(arbitrary_types_allowed=True)
    process: subprocess.Popen
    bounds: ServiceBounds
    unit: str
    #: The folder it writes in, as it is on this PC (`weigh`).
    work: Path
    #: What it said that somebody may wait for, each with the bytes of its line: at most `SAID` of them, `WAITING` bytes.
    said: queue.Queue = Field(default_factory=lambda: queue.Queue(maxsize=LiveService.SAID))
    waiting: int = 0
    counting: SkipValidation[Any] = Field(default_factory=threading.Lock)
    #: Set once nothing more will be read from it.
    ended: SkipValidation[Any] = Field(default_factory=threading.Event)
    #: Since when every look at its processes found one hiding its open files (`unlinked`); None: the last one found none.
    hiding: float | None = None
    #: The bytes it sent that nobody waits for since our last request to it (`NOISE`).
    noise: int = 0
    #: When its first process was started.
    born: float = Field(default_factory=time.monotonic)
    errors: deque = Field(default_factory=lambda: deque(maxlen=64))
    asked: int = 0
    calling: SkipValidation[Any] = Field(default_factory=threading.Lock)
    last: float = Field(default_factory=time.monotonic)
    #: Where the service finds its work folder, and starts.
    EXCHANGE: ClassVar[Path] = ServerFence.HOME / "exchange"
    #: The most bytes of one line it answers; more ends it.
    ANSWER_MAX: ClassVar[int] = 4 << 20
    #: Seconds it has to answer `initialize` and to list its tools.
    READY: ClassVar[float] = 90.0
    PROTOCOL: ClassVar[str] = "2025-06-18"
    #: Starts tried before a service that ends before it is ready is given up.
    STARTS: ClassVar[int] = 2
    #: The answers and requests of its own that may wait unread, and their bytes; more ends it.
    SAID: ClassVar[int] = 64
    WAITING: ClassVar[int] = 8 << 20
    #: The requests of its own refused while one answer is awaited; more ends it.
    OWN: ClassVar[int] = 64
    #: Seconds a process of its own may hide its open files before that counts as a full folder.
    HIDING: ClassVar[float] = 1.0
    #: The bytes it may send that nobody waits for between two requests of ours; more ends it.
    NOISE: ClassVar[int] = 32 << 20
    #: The longest text a request of its own may be named by: our refusal repeats that name down our pipe to it.
    NAMED: ClassVar[int] = 64
    #: Seconds a write of ours outside a request (telling it it may start) may take.
    TOLD: ClassVar[float] = 10.0

    @staticmethod
    def fenced(program: Path, argv: list[str], installed: tuple[Path, ...], given: dict[str, str], work: Path) -> list[str]:
        """`argv` in the server fence: `installed` read-only, `work` its one writable folder and where it starts, no host."""
        built = ServerFence(program=program, installed=installed, given=given).build()
        return built.model_copy(update={"binds": (*built.binds, FenceBind(source=work, target=LiveService.EXCHANGE, writable=True)), "cwd": LiveService.EXCHANGE}).command(argv)

    @classmethod
    def start(cls, argv: list[str], bounds: ServiceBounds, unit: str, work: Path, born: Callable[[Self], None] | None = None) -> Self:
        """`argv` (already fenced, writing in `work`) started under `bounds`, ready. One that ends before it is ready is
        started once more. Its scope is `unit` and a part drawn for this start alone: ending an older start of the same
        service never ends this one. `born` is handed each process tree as soon as it exists, before anything is asked of
        it. Whatever is raised from then on, by the service, by `born` or by this code, that tree is ended first: a start
        leaves a ready service or none."""
        for attempt in range(cls.STARTS):
            name = f"{unit}-{uuid4().hex[:8]}"
            live = cls(process=subprocess.Popen(bounds.scoped(name, argv), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE),
                       bounds=bounds, unit=name, work=work)
            try:
                threading.Thread(target=live._read, daemon=True).start()
                threading.Thread(target=live._drain, daemon=True).start()
                if born is not None:
                    born(live)
                live._ask("initialize", {"protocolVersion": cls.PROTOCOL, "capabilities": {}, "clientInfo": {"name": "galaius", "version": "1"}}, cls.READY, late="timed_out")
                if not bounds.held(live.process.pid):
                    raise ServiceRefused("no_limits", "this computer did not hold the service's bounds on memory and tasks: it is ended")
                with live._due(cls.TOLD):
                    live._tell("notifications/initialized")
                if live.ended.is_set() or not live.alive:
                    raise ServiceRefused("stopped", "the service ended as it was told it may start")
            except ServiceRefused as refused:
                live.stop()
                if refused.refusal.reason != "stopped" or attempt == cls.STARTS - 1:
                    raise
                continue
            except BaseException:
                live.stop()
                raise
            return live
        raise AssertionError("unreachable: the last start raises")

    @property
    def alive(self) -> bool:
        return self.process.poll() is None

    @property
    def idle(self) -> float:
        """Seconds since its last call ended."""
        return 0.0 if self.calling.locked() else time.monotonic() - self.last

    def tools(self) -> tuple[McpTool, ...]:
        """Its tools as it lists them. One it describes in a way the contract cannot hold ends it (`stopped`), and so does a
        list longer or heavier than a run is shown (`too_big`, `galaius_core.service_tools_fit`)."""
        listed = self._ask("tools/list", {}, self.READY, late="timed_out").get("tools")
        try:
            tools = tuple(McpTool(name=tool["name"], description=str(tool.get("description") or "")[:4000], input_schema=tool.get("inputSchema") or {})
                          for tool in listed[:SERVICE_TOOLS_MAX + 1])
        except (TypeError, KeyError, AttributeError, ValidationError):
            self.stop()
            raise ServiceRefused("stopped", "the service listed tools that cannot be read: it is ended") from None
        if not service_tools_fit(tools):
            self.stop()
            raise ServiceRefused("too_big", "the service lists more tools, or describes them at more length, than a run is shown: it is ended")
        return tools

    def call(self, tool: str, arguments: dict[str, Any]) -> tuple[str, bool, bool]:
        """(text, whether it was cut at `SERVICE_TEXT_MAX`, whether the tool says it failed) of one call."""
        if not self.calling.acquire(blocking=False):
            raise ServiceRefused("busy", "the service is answering another call")
        try:
            result = self._ask("tools/call", {"name": tool, "arguments": arguments}, self.bounds.call, late="timed_out")
            parts = result.get("content") if isinstance(result.get("content"), list) else []
            text = "\n".join(part["text"] for part in parts if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str))
            return text[:SERVICE_TEXT_MAX], len(text) > SERVICE_TEXT_MAX, result.get("isError") is True
        finally:
            self.last = time.monotonic()
            self.calling.release()

    def weigh(self) -> None:
        """ServiceRefused `folder_full` when what it wrote is past its bounds: the plain files of its folder plus the files it
        deleted and still holds open (`unlinked`), a folder that can no longer be read, or a disk left with less than its
        floor. The caller ends it."""
        try:
            size, files = ServiceWork.weighed(self.work)
            free = shutil.disk_usage(self.work).free
        except ServiceRefused:
            raise
        except OSError:
            raise ServiceRefused("folder_full", "the service's folder can no longer be read: it is ended") from None
        if size + self.unlinked() > self.bounds.folder or files > self.bounds.files:
            raise ServiceRefused("folder_full", "the service's folder is full: it is ended and its folder emptied, what it held is gone")
        if free < self.bounds.free:
            raise ServiceRefused("folder_full", "this computer's disk is nearly full: no service runs on it until space is freed")

    def unlinked(self) -> int:
        """The bytes of the files its processes deleted and still hold open on the disk of its folder: in no listing, on the
        disk all the same until they end. 0 once its scope is gone. ServiceRefused `folder_full` when, for `HIDING` seconds
        of looks in a row, one of its processes hid the files it holds open (it gave up being inspected by its own user):
        what cannot be weighed counts as full. One look is no proof: the fence's own first process is such a one for an
        instant while it builds the view."""
        try:
            device = os.stat(self.work).st_dev
            processes = (self.bounds.group(self.process.pid) / "cgroup.procs").read_text(encoding="utf-8").split()
        except OSError:
            return 0
        sizes: dict[int, int] = {}
        hidden = False
        for process in processes:
            try:
                numbers = os.listdir(f"/proc/{process}/fd")
            except PermissionError:
                hidden = True
                continue
            except OSError:
                continue   # it ended since it was listed
            for number in numbers:
                try:
                    facts = os.stat(f"/proc/{process}/fd/{number}")
                except OSError:
                    continue
                if stat.S_ISREG(facts.st_mode) and facts.st_nlink == 0 and facts.st_dev == device:
                    sizes[facts.st_ino] = facts.st_size
        now = time.monotonic()
        self.hiding = (now if self.hiding is None else self.hiding) if hidden else None
        if self.hiding is not None and now - self.hiding >= self.HIDING:
            raise ServiceRefused("folder_full", "a process of the service hides the files it holds open: it is ended")
        return sum(sizes.values())

    def kill(self) -> None:
        """Its whole tree ended, from any thread, its streams left as they are: the fence's first process killed (every
        process inside dies with it), then whatever is left in its scope. A write of ours waiting on it then fails."""
        if self.alive:
            self.process.kill()
        if (manager := shutil.which("systemctl")) is not None:
            subprocess.run([manager, "--user", "kill", "--signal=KILL", f"{self.unit}.scope"], capture_output=True, check=False, timeout=20)

    def stop(self) -> None:
        """Its whole tree ended (`kill`) and its streams closed."""
        self.kill()
        self.process.wait()
        for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
            try:
                stream.close()
            except OSError:
                pass

    def _ask(self, method: str, params: dict[str, Any], seconds: float, late: str = "stopped") -> dict[str, Any]:
        """The result of one request, its folder weighed each second it is awaited. It ended, said too much, wrote too much
        or answered what its protocol does not allow: ended, `stopped` / `folder_full`. No answer within `seconds`: ended,
        `late`. Whatever else is raised here ends it too: it is then in a state nobody knows."""
        self.asked += 1
        until, weighed, own = time.monotonic() + seconds, float("-inf"), 0
        with self.counting:
            self.noise = 0
        guard = self._armed(seconds)
        try:
            self._tell(method, params, self.asked)
            while (left := until - time.monotonic()) > 0:
                if time.monotonic() - weighed >= 1.0:
                    self.weigh()
                    weighed = time.monotonic()
                try:
                    line, size = self.said.get(timeout=min(left, 1.0))
                except queue.Empty:
                    if not self.ended.is_set():
                        continue
                    line, size = None, 0
                with self.counting:
                    self.waiting -= size
                if line is None:
                    raise ServiceRefused("stopped", "the service ended: what it held is gone")
                if line.get("id") == self.asked and "method" not in line:
                    if isinstance(line.get("result"), dict):
                        return line["result"]
                    if not isinstance(error := line.get("error"), dict):
                        raise ServiceRefused("stopped", "the service answered what its protocol does not allow: it is ended, what it held is gone")
                    return {"isError": True, "content": [{"type": "text", "text": str(error.get("message", "the service refused the request"))[:2000]}]}
                if "method" in line:
                    # A request of its own (the person's model, a question to him, his folders): never served. Our refusal
                    # repeats its name: a long one, or many, would fill our pipe to a service that does not read.
                    own += 1
                    name = line["id"]
                    short = isinstance(name, str) and len(name) <= self.NAMED or isinstance(name, int) and not isinstance(name, bool) and abs(name) < 1 << 63
                    if own > self.OWN or not short:
                        raise ServiceRefused("stopped", "the service asked for more than it answered: it is ended, what it held is gone")
                    self._send({"jsonrpc": "2.0", "id": name, "error": {"code": -32601, "message": "not served to a service"}})
            raise ServiceRefused(late, f"the service did not answer within {seconds:g} s: it is ended, what it held is gone")
        except BaseException:
            self.stop()
            raise
        finally:
            guard.cancel()

    def _armed(self, seconds: float) -> threading.Timer:
        """A time limit on what is written to it from now: after `seconds` its tree is killed from a thread of its own, which
        frees a write a service that does not read would hold for ever. The caller cancels it once the writing is done."""
        guard = threading.Timer(seconds, self.kill)
        guard.daemon = True
        guard.start()
        return guard

    @contextmanager
    def _due(self, seconds: float) -> Iterator[None]:
        guard = self._armed(seconds)
        try:
            yield
        finally:
            guard.cancel()

    def _noised(self, size: int) -> bool:
        """Whether, with `size` more bytes nobody waits for, it sent more of them than `NOISE` since our last request."""
        with self.counting:
            self.noise += size
            return self.noise > self.NOISE

    def _tell(self, method: str, params: dict[str, Any] | None = None, number: int | None = None) -> None:
        self._send({"jsonrpc": "2.0", **({} if number is None else {"id": number}), "method": method, **({} if params is None else {"params": params})})

    def _send(self, message: dict[str, Any]) -> None:
        try:
            self.process.stdin.write(json.dumps(message).encode() + b"\n")
            self.process.stdin.flush()
        except (OSError, ValueError):
            pass  # it ended: the read side says so

    def _read(self) -> None:
        """Its answers and its own requests, parsed, into `said`; a notification (nobody waits for one) is read and dropped.
        It is ended once it wrote one line over `ANSWER_MAX`, left more unread than `SAID` lines or `WAITING` bytes, or
        sent more than `NOISE` bytes of lines that are dropped (reading them costs this process its time)."""
        try:
            while line := self.process.stdout.readline(self.ANSWER_MAX + 1):
                if len(line) > self.ANSWER_MAX:
                    break
                try:
                    parsed = json.loads(line)
                except (ValueError, RecursionError):
                    parsed = None
                if not isinstance(parsed, dict) or "id" not in parsed:
                    if self._noised(len(line)):
                        break
                    continue
                with self.counting:
                    if self.waiting + len(line) > self.WAITING:
                        break
                    self.waiting += len(line)
                self.said.put_nowait((parsed, len(line)))
        except (OSError, ValueError, queue.Full):
            pass
        self.ended.set()
        self.kill()
        try:
            self.said.put_nowait((None, 0))   # wakes whoever awaits an answer; with no room left, `ended` tells it
        except queue.Full:
            pass

    def _drain(self) -> None:
        """Its error stream read to its end so it never blocks on it; the last chunks kept (`errors`). More than `NOISE`
        bytes of it between two requests of ours end it."""
        try:
            while chunk := self.process.stderr.read1(65536):
                self.errors.append(chunk[-1024:])
                if self._noised(len(chunk)):
                    self.kill()
                    return
        except (OSError, ValueError):
            pass
