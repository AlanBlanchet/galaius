"""A service at work: one process tree in the server fence, under bounds set before it starts, spoken to over its own
standard input and output (MCP), and served two things only: its tool list and tool calls.

- The fence (`LiveService.fenced`): `ServerFence` with the service's install folders read-only and its work folder as the one
  writable place (`EXCHANGE`, where it starts). No host: a service has no way out to the web.
- The bounds (`ServiceBounds`): a scope of the user's service manager with memory (no swap), processors and tasks capped, and
  the kernel's own limit on the size of one file. They are read back from the scope once the service answers: a bound that
  is not there ends it (`no_limits`). The fence's temporary folders live in memory, so they count in the memory bound.
- What it is served: its `instructions` are never read, and a request it makes of its own (use the person's model, ask him
  something, list folders) is answered with a refusal. One answer line over `ANSWER_MAX` ends it."""

import json
import os
import queue
import shutil
import subprocess
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, ClassVar, Self

from galaius_core import SERVICE_CALL_SECONDS, SERVICE_TEXT_MAX, ServiceRefused
from galaius_core.tools.mcp_tool import McpTool
from pydantic import BaseModel, ConfigDict, Field, SkipValidation, ValidationError

from galaius.isolation.fence import FenceBind, ServerFence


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

    def held(self, pid: int) -> bool:
        """Whether the scope process `pid` runs in really holds these bounds."""
        try:
            group = Path("/sys/fs/cgroup") / Path(f"/proc/{pid}/cgroup").read_text(encoding="utf-8").strip().rpartition("::")[2].lstrip("/")
            return all((group / name).read_text(encoding="utf-8").strip() == value for name, value in self.asked.items())
        except OSError:
            return False


class LiveService(BaseModel):
    """One started service. `start` returns it once it answered `initialize` under its bounds; `tools` and `call` are the
    whole of what it is asked; `stop` ends its tree. Every failure is a `ServiceRefused`: `stopped` when it ended or
    misbehaved (what it held is gone), `timed_out`, `busy` (one call at a time), `no_limits`."""

    model_config = ConfigDict(arbitrary_types_allowed=True)
    process: subprocess.Popen
    bounds: ServiceBounds
    unit: str
    said: queue.Queue = Field(default_factory=queue.Queue)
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

    @staticmethod
    def fenced(program: Path, argv: list[str], installed: tuple[Path, ...], given: dict[str, str], work: Path) -> list[str]:
        """`argv` in the server fence: `installed` read-only, `work` its one writable folder and where it starts, no host."""
        built = ServerFence(program=program, installed=installed, given=given).build()
        return built.model_copy(update={"binds": (*built.binds, FenceBind(source=work, target=LiveService.EXCHANGE, writable=True)), "cwd": LiveService.EXCHANGE}).command(argv)

    @classmethod
    def start(cls, argv: list[str], bounds: ServiceBounds, unit: str) -> Self:
        """`argv` (already fenced) started under `bounds`, ready. One that ends before it is ready is started once more."""
        for attempt in range(cls.STARTS):
            live = cls(process=subprocess.Popen(bounds.scoped(f"{unit}-{attempt}", argv), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE),
                       bounds=bounds, unit=f"{unit}-{attempt}")
            threading.Thread(target=live._read, daemon=True).start()
            threading.Thread(target=live._drain, daemon=True).start()
            try:
                live._ask("initialize", {"protocolVersion": cls.PROTOCOL, "capabilities": {}, "clientInfo": {"name": "galaius", "version": "1"}}, cls.READY)
            except ServiceRefused as refused:
                live.stop()
                if refused.refusal.reason != "stopped" or attempt == cls.STARTS - 1:
                    raise
                continue
            if not bounds.held(live.process.pid):
                live.stop()
                raise ServiceRefused("no_limits", "this computer did not hold the service's bounds on memory and tasks: it is ended")
            live._tell("notifications/initialized")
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
        """Its tools as it lists them. One it describes in a way the contract cannot hold ends it (`stopped`)."""
        listed = self._ask("tools/list", {}, self.READY).get("tools")
        try:
            return tuple(McpTool(name=tool["name"], description=str(tool.get("description") or "")[:4000], input_schema=tool.get("inputSchema") or {}) for tool in listed)
        except (TypeError, KeyError, AttributeError, ValidationError):
            self.stop()
            raise ServiceRefused("stopped", "the service listed tools that cannot be read: it is ended") from None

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

    def stop(self) -> None:
        """Its whole tree ended: the fence's first process killed (every process inside dies with it), then whatever is
        left in its scope."""
        if self.alive:
            self.process.kill()
        self.process.wait()
        if (manager := shutil.which("systemctl")) is not None:
            subprocess.run([manager, "--user", "kill", "--signal=KILL", f"{self.unit}.scope"], capture_output=True, check=False, timeout=20)
        for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
            try:
                stream.close()
            except OSError:
                pass

    def _ask(self, method: str, params: dict[str, Any], seconds: float, late: str = "stopped") -> dict[str, Any]:
        """The result of one request. It ended, answered an error frame of the protocol, or a line too long: `stopped`."""
        self.asked += 1
        self._tell(method, params, self.asked)
        until = time.monotonic() + seconds
        while (left := until - time.monotonic()) > 0:
            try:
                line = self.said.get(timeout=min(left, 1.0))
            except queue.Empty:
                continue
            if line is None:
                self.stop()
                raise ServiceRefused("stopped", "the service ended: what it held is gone")
            if line.get("id") == self.asked and "method" not in line:
                if isinstance(line.get("result"), dict):
                    return line["result"]
                return {"isError": True, "content": [{"type": "text", "text": str((line.get("error") or {}).get("message", "the service refused the request"))[:2000]}]}
            if "method" in line and "id" in line:
                # A request of its own (the person's model, a question to him, his folders): never served.
                self._send({"jsonrpc": "2.0", "id": line["id"], "error": {"code": -32601, "message": "not served to a service"}})
        self.stop()
        raise ServiceRefused(late, f"the service did not answer within {seconds:g} s: it is ended, what it held is gone")

    def _tell(self, method: str, params: dict[str, Any] | None = None, number: int | None = None) -> None:
        self._send({"jsonrpc": "2.0", **({} if number is None else {"id": number}), "method": method, **({} if params is None else {"params": params})})

    def _send(self, message: dict[str, Any]) -> None:
        try:
            self.process.stdin.write(json.dumps(message).encode() + b"\n")
            self.process.stdin.flush()
        except (OSError, ValueError):
            pass  # it ended: the read side says so

    def _read(self) -> None:
        """Its answer lines, parsed, into `said`; None once it ended or wrote one line over `ANSWER_MAX`."""
        try:
            while line := self.process.stdout.readline(self.ANSWER_MAX + 1):
                if len(line) > self.ANSWER_MAX:
                    break
                try:
                    parsed = json.loads(line)
                except ValueError:
                    continue
                if isinstance(parsed, dict):
                    self.said.put(parsed)
        except (OSError, ValueError):
            pass
        self.said.put(None)

    def _drain(self) -> None:
        """Its error stream read to its end so it never blocks on it; the last chunks kept (`errors`)."""
        try:
            while chunk := self.process.stderr.read1(1024):
                self.errors.append(chunk)
        except (OSError, ValueError):
            pass
