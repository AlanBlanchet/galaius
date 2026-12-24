"""What a run waits for between two looks at it (`Rest`), and the Python that takes those looks for the native
dispatcher (`rust/front`, `hub serve`).

The native dispatcher lives as long as the runs handed to it: it starts their turns, collects them, and waits, for a
few MB. What only this code knows (which model takes a turn, what an ended one left behind) it asks of a decider, a
Python process that answers one ask at a time (`serve`) and is gone soon after the last one.

One JSON object a line, both ways: the dispatcher sends an `Ask`; the decider may ask it to start a turn (`Started`
answers), then sends the `Answer`.
"""

from __future__ import annotations

import functools
import io
import json
import logging
import os
import signal
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import ClassVar, Literal, Self, TextIO

from pydantic import BaseModel, ConfigDict, Field

from galaius.host.file_stamp import FileStamp
from galaius.host.processes import process_exited, process_started

log = logging.getLogger(__name__)

#: A dispatcher's program: `rust/front`'s `hub serve`, or `agent_queue.serve`.
Kind = Literal["native", "python"]

#: How long the native program may take to say whether it dispatches (`serves`).
PROBE_SECONDS = 20.0


class Turn(BaseModel):
    """A running turn: its child, and what settles it once that ends."""

    model_config = ConfigDict(frozen=True)

    run_id: str
    #: Its queue item; None: it left the queue meanwhile, so only the run's resume ends.
    item_id: str | None
    pid: int
    raw_index: int
    lifecycle_token: str


class Rest(BaseModel):
    """What run `run_id` waits for since a look at it (`agent_queue.look`): the end of its `turn`, its place in `line`, the
    end of a turn no dispatcher started (`working`), an instant (`later`), nothing any more (`drained`)."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    kind: Literal["turn", "line", "working", "later", "drained"]
    turn: Turn | None = None
    #: `later`: when it is looked at again (epoch s).
    at: float | None = None
    #: `line`: the files that look read which another process writes; one written since is worth another look.
    read: dict[str, FileStamp | None] = {}
    #: How a thread of this process waits it out, where no native dispatcher does.
    here: Callable[[], None] = Field(default=lambda: None, exclude=True)

    @classmethod
    def later(cls, seconds: float, kind: Literal["later", "working"] = "later", *, nap: float | None = None) -> Self:
        """Looked at again in `seconds`; a thread here, which hears of nothing meanwhile, after `nap` of them at most."""
        return cls(kind=kind, at=time.time() + seconds, here=lambda: time.sleep(seconds if nap is None else min(seconds, nap)))


class Ask(BaseModel):
    """What the native dispatcher asks of run `run_id`: a `look`; a look after its `turn` `ended` with `code`; whether the
    process it rests in is ended for the message waiting behind it (`free`)."""

    model_config = ConfigDict(frozen=True)

    run_id: str
    token: str
    kind: Literal["look", "ended", "free"]
    turn: Turn | None = None
    code: int | None = None
    #: The end of what the ended turn wrote to its error output.
    stderr: str = ""
    #: The last answer's own `carry`.
    carry: tuple[str, ...] = ()


class Answer(BaseModel):
    """What run `run_id` waits for now; no `rest`: what it waited for already."""

    model_config = ConfigDict(frozen=True)

    run_id: str
    rest: Rest | None = None
    #: What the next look at this run must know of this one, kept by the dispatcher as it came.
    carry: tuple[str, ...] = ()
    #: What its line's gates read now (`spawn_line.LineGates`).
    gates: dict[str, object] | None = None


class Started(BaseModel):
    """The dispatcher's word on a turn it was asked to start: its child's pid, or the error that kept it from starting."""

    pid: int | None = None
    errno: int = 0
    error: str = ""


class Hosted:
    """A turn's child the native dispatcher started: its pid, as `Popen` names one."""

    def __init__(self, pid: int, returncode: int | None = None) -> None:
        self.pid, self.returncode = pid, returncode
        self._started = process_started(pid)

    def terminate(self) -> None:
        os.kill(self.pid, signal.SIGTERM)

    def wait(self, timeout: float | None = None) -> int:
        """Returns once it is gone, its exit code the dispatcher's to know (`Collected`)."""
        until = None if timeout is None else time.monotonic() + timeout
        while process_started(self.pid) == self._started and not process_exited(self.pid):
            if until is not None and time.monotonic() >= until:
                raise TimeoutError(f"process {self.pid} still runs")
            time.sleep(0.05)
        return -1


class Collected(Hosted):
    """A turn's child the native dispatcher collected, with its exit `code`; None: it was no child of its any more."""

    def wait(self, timeout: float | None = None) -> int:
        if self.returncode is None:
            raise ChildProcessError(f"process {self.pid} was collected elsewhere")
        return self.returncode


class Host:
    """The native dispatcher this process decides for."""

    #: The one of this process; None: it dispatches by itself.
    here: ClassVar[Host | None] = None

    def __init__(self, asks: TextIO, answers: TextIO) -> None:
        self.asks, self.answers = asks, answers

    @classmethod
    def taking_streams(cls) -> Self:
        """The host on this process's standard streams, which nothing else here reads or writes from now on."""
        asks, answers = os.dup(0), os.dup(1)
        with open(os.devnull, "rb") as nothing:
            os.dup2(nothing.fileno(), 0)
        os.dup2(2, 1)
        cls.here = cls(os.fdopen(asks, "r", encoding="utf-8"), os.fdopen(answers, "w", encoding="utf-8"))
        return cls.here

    @staticmethod
    def holder() -> int:
        """The process a waiting run's place is held by: the dispatcher, which outlives each decider."""
        return os.getpid() if Host.here is None else os.getppid()

    def _say(self, **said: object) -> None:
        self.answers.write(json.dumps(said) + "\n")
        self.answers.flush()

    def start(self, run_id: str, argv: Sequence[str], *, cwd: str, env: Mapping[str, str], stdin: bytes | None) -> Hosted:
        """`argv` started by the dispatcher as run `run_id`'s next turn, its output following the run's stream."""
        def text(value: str) -> str:
            return os.fsencode(value).decode("utf-8", "replace")

        self._say(start={"run_id": run_id, "argv": [text(word) for word in argv], "cwd": text(cwd),
                         "env": {text(name): text(value) for name, value in env.items()},
                         "stdin": None if stdin is None else stdin.decode("utf-8", "replace")})
        started = Started.model_validate_json(self.asks.readline())
        if started.pid is None:
            raise OSError(started.errno, started.error)
        return Hosted(started.pid)

    def serve(self, decide: Callable[[Ask], Answer]) -> None:
        """Answers each ask until the dispatcher closes them."""
        while line := self.asks.readline():
            answer = decide(Ask.model_validate_json(line))
            self._say(answer=answer.model_dump(mode="json"))


def ended_output(text: str) -> io.BytesIO:
    """An ended turn's error output as the dispatcher sent it, read like the file it was."""
    return io.BytesIO(text.encode())


@functools.cache
def serves(program: str) -> bool:
    """Whether native `program` is a dispatcher (`hub serve`): an active runtime older than this one holds one that is not."""
    try:
        return "hub serve TOKEN" in subprocess.run([program, "hub", "serve"], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                                   timeout=PROBE_SECONDS, check=False).stderr
    except (OSError, subprocess.SubprocessError):
        return False


def native_command(program: str, token: str, gates: str, interpreter: str, oom_score: int | None) -> list[str]:
    """The native dispatcher `token`, asking `interpreter`'s deciders (`Host.serve`); `oom_score`: `Ceiling.shared_score`."""
    return [program, "hub", "serve", token, gates, interpreter, *([] if oom_score is None else [str(oom_score)])]


def kind(pid: int) -> Kind:
    """Which dispatcher process `pid` is, by its own command line: true once it has become it, not while it starts."""
    try:
        return "native" if Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")[1:3] == [b"hub", b"serve"] else "python"
    except OSError:
        return "python"


def serving_token(arguments: Sequence[bytes]) -> str | None:
    """The token of the dispatcher a command line runs: the native one, or this module's own process; None: neither."""
    if len(arguments) > 3 and arguments[1:3] == [b"hub", b"serve"]:
        return arguments[3].decode(errors="replace")
    if b"galaius.agents.agent_queue" in arguments and b"--serve" in arguments[:-1]:
        return arguments[arguments.index(b"--serve") + 1].decode(errors="replace")
    return None

