"""This computer's link held by the native program (`galaius-front machine link`, `rust/front/src/link`), and the runner behind it.

With `Config.native_machine_link` on, the process that would connect becomes that program (`NativeLink.take_over`), which connects to
the server, beats, waits and tries again, and runs `galaius machine connect` behind it: a worker that finds the link on its input
(`Behind`) instead of opening its own, and does the rest as ever. One process of this computer talks to the server either way. The
two talk one JSON text per line: every message of the server's and to it word for word, and between themselves
`{"type": "link", …}`.

A native link that ends without saying why leaves its mark (`LinkMark`): the runner started next connects by itself, as before, for
`ASIDE_SECONDS`."""

import asyncio
import contextlib
import json
import logging
import os
import socket
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import ClassVar

import certifi
import websockets
from pydantic import BaseModel, ConfigDict, ValidationError
from websockets.frames import Close
from websockets.uri import get_proxy, parse_uri

from galaius import USER_AGENT
from galaius.config.switches import switched
from galaius.host.front import answers, native_program
from galaius.host.private_files import PRIVATE_FILES
from galaius.machine.connection.config import MachineConfig
from galaius.machine.peer.seal import LINK_VARIABLE
from galaius.machine.presence import PresenceFiles
from galaius.upgrade.store import Addressed

logger = logging.getLogger(__package__)

#: How long the runner connects by itself after a native link died.
ASIDE_SECONDS = 3600.0


class LinkGone(Exception):
    """The native program holding this computer's link ended: so does the runner behind it."""


class TokenRefused(PermissionError):
    """The server refused this computer's token until the native link stopped asking: only a new sign-in brings it back."""


class LinkMark(BaseModel):
    """What tells the next start how the native link ended: there while one runs, taken away by its own orderly end."""

    model_config = ConfigDict(frozen=True)
    #: The start of this computer it ran under: one cut by a restart of the computer is no failure.
    boot: str = ""
    failed_at: float | None = None

    @staticmethod
    def this_boot() -> str:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()

    @classmethod
    def aside(cls, path: Path) -> bool:
        """Whether the native link is left aside now: it died here, less than `ASIDE_SECONDS` ago as the start after it counts."""
        try:
            left = cls.model_validate_json(PRIVATE_FILES.read_text(path))
        except FileNotFoundError:
            return False
        except (OSError, ValidationError):
            left = cls(failed_at=time.time())
        if left.failed_at is None:
            if left.boot != cls.this_boot():
                return False
            left = left.model_copy(update={"failed_at": time.time()})
            PRIVATE_FILES.write_text(path, left.model_dump_json())
            logger.warning("the native program holding this computer's link died: the link goes on without it for %d min", ASIDE_SECONDS // 60)
        return time.time() - left.failed_at < ASIDE_SECONDS


class NativeLink(BaseModel):
    """What the native program is started with (`rust/front`, `link::MachineLink`)."""

    model_config = ConfigDict(frozen=True)
    worker: list[str]
    paused: Path
    mark: Path
    trust: Path
    agent: str = USER_AGENT
    #: Beside the machine file.
    marked: ClassVar[str] = "machine-link.json"

    @classmethod
    def program(cls, endpoint: str, mark: Path) -> str | None:
        """The program to hold the link to `endpoint`; None: the runner connects by itself (not asked for, none in this runtime, a proxy
        on the way, which that program does not go through, or it died lately)."""
        if not sys.platform.startswith("linux") or not switched("native_machine_link") or get_proxy(parse_uri(endpoint)) is not None or LinkMark.aside(mark):
            return None
        return program if (program := native_program()) is not None and answers(program, "machine", "link") else None

    @classmethod
    def begin(cls) -> None:
        """The start of `galaius machine connect`, before it loads its runner: what a native link's process has no use for."""
        if Addressed.get(LINK_VARIABLE) is None and switched("native_machine_link"):
            with contextlib.suppress(OSError, ValueError):   # the runner says what is wrong with the machine file
                config = MachineConfig.read(path := MachineConfig.default_path())
                cls.take_over(config.endpoint("/v1/machine-channel", socket=True), path.parent)

    @classmethod
    def due(cls, endpoint: str, folder: Path, behind: "Behind | None") -> bool:
        """Whether the runner started next would hold the link the other way than this one (`behind`: what it works behind): switched on
        or off since, or the hour after a native link's death is over."""
        if behind is not None:
            return not switched("native_machine_link")
        return cls.program(endpoint, folder / cls.marked) is not None

    @classmethod
    def take_over(cls, endpoint: str, folder: Path) -> None:
        """This process becomes the native link, which starts it again behind itself; returns when it goes on as it is."""
        mark = folder / cls.marked
        if (program := cls.program(endpoint, mark)) is None:
            return
        link = cls(worker=[sys.executable, *sys.orig_argv[1:]], paused=PresenceFiles(folder=folder).pause_path, mark=mark, trust=Path(certifi.where()))
        PRIVATE_FILES.write_text(mark, LinkMark(boot=LinkMark.this_boot()).model_dump_json())
        os.environ.update(Addressed.taken)
        os.execv(program, [program, "machine", "link", link.model_dump_json()])


class BehindSocket:
    """One connection of the native link's, as a runner uses the websocket it opens itself."""

    def __init__(self, write: Callable[[str], Awaitable[None]], *, greeted: bool, restarted: bool) -> None:
        self._write = write
        #: The server had this computer's hello on it already, from a runner that ended.
        self.greeted = greeted
        #: The server closed the one before to restart.
        self.restarted = restarted
        self._said: asyncio.Queue[str | None] = asyncio.Queue()
        self._pings: dict[int, asyncio.Future[None]] = {}
        self._over: Close | None = None

    @property
    def over(self) -> bool:
        return self._over is not None

    def hear(self, text: str) -> None:
        self._said.put_nowait(text)

    def ponged(self, number: int) -> None:
        if (waiting := self._pings.pop(number, None)) is not None and not waiting.done():
            waiting.set_result(None)

    def end(self, code: int, why: str) -> None:
        if self._over is None:
            self._over = Close(code, why)
            self._said.put_nowait(None)
            for waiting in self._pings.values():
                waiting.cancel()
            self._pings.clear()

    def _closed(self) -> websockets.ConnectionClosed:
        kind = websockets.ConnectionClosedOK if self._over is not None and self._over.code in {1000, 1001} else websockets.ConnectionClosedError
        return kind(self._over, None)

    async def send(self, text: str) -> None:
        if self.over:
            raise self._closed()
        await self._write(text)

    async def ping(self) -> asyncio.Future[None]:
        number = time.monotonic_ns()
        self._pings[number] = asyncio.get_running_loop().create_future()
        await self.send(json.dumps({"type": "link", "ping": number}))
        return self._pings[number]

    async def __aiter__(self) -> AsyncIterator[str]:
        while (text := await self._said.get()) is not None:
            yield text
        if isinstance(ended := self._closed(), websockets.ConnectionClosedError):
            raise ended


class Behind:
    """The runner's end of the native link: each connection it has, one after the other (`opened`)."""

    #: Bytes a line may hold beyond the largest message.
    ROOM: ClassVar[int] = 1 << 20

    def __init__(self, link: socket.socket, largest: int) -> None:
        self._link, self._largest = link, largest
        self._writer: asyncio.StreamWriter | None = None
        self._reading: asyncio.Task[None] | None = None
        self._to: dict[str, object] | None = None
        self._socket: BehindSocket | None = None
        self._up: asyncio.Queue[BehindSocket | Exception] = asyncio.Queue()
        #: Told why the link cannot be made, once it failed a few times.
        self.unreachable: Callable[[str], Awaitable[None]] | None = None
        self._telling: set[asyncio.Task[None]] = set()

    @classmethod
    def current(cls, largest: int) -> "Behind | None":
        """This process's native link, taken from its input, which nothing it starts reads; None when it holds its link itself."""
        if Addressed.get(LINK_VARIABLE) is None:
            return None
        link = socket.socket(fileno=os.dup(0))
        os.set_inheritable(link.fileno(), False)
        nothing = os.open(os.devnull, os.O_RDONLY)
        os.dup2(nothing, 0)
        os.close(nothing)
        return cls(link, largest)

    async def _write(self, text: str) -> None:
        assert self._writer is not None and "\n" not in text
        self._writer.write(text.encode() + b"\n")
        try:
            await self._writer.drain()
        except ConnectionError as error:
            raise LinkGone("the native program holding this computer's link ended") from error

    async def _read(self, reader: asyncio.StreamReader) -> None:
        try:
            while line := await reader.readline():
                text = line.decode().rstrip("\n")
                if text.startswith('{"type":"link"'):
                    self._hear(json.loads(text))
                elif self._socket is not None:
                    self._socket.hear(text)
        except (OSError, ValueError) as error:
            logger.error("the native link could not be read: %s", error)
        gone = LinkGone("the native program holding this computer's link ended")
        if self._socket is not None:
            self._socket.end(1006, str(gone))
        self._up.put_nowait(gone)

    def _hear(self, word: dict) -> None:
        match word.get("state"):
            case "up":
                self._socket = BehindSocket(self._write, greeted=word.get("greeted") is True, restarted=word.get("restarted") is True)
                self._up.put_nowait(self._socket)
            case "down":
                if self._socket is not None:
                    self._socket.end(int(word.get("code") or 1006), str(word.get("why") or ""))
            case "pong":
                if self._socket is not None:
                    self._socket.ponged(int(word["ping"]))
            case "refused":
                self._up.put_nowait(TokenRefused("machine token was revoked or rejected"))
            case "unreachable" if self.unreachable is not None:
                task = asyncio.get_running_loop().create_task(self.unreachable(str(word.get("why") or "")))
                self._telling.add(task)
                task.add_done_callback(self._telling.discard)

    @asynccontextmanager
    async def opened(self, config: MachineConfig, endpoint: str, *, every: float, open_within: float) -> AsyncIterator[BehindSocket]:
        """The native link's connection to `endpoint` under `config`'s token, once it stands. One left while it stands is made anew."""
        if self._writer is None:
            reader, self._writer = await asyncio.open_unix_connection(sock=self._link, limit=self._largest + self.ROOM)
            self._reading = asyncio.create_task(self._read(reader))
        to = {"endpoint": endpoint, "beat": config.endpoint("/v1/machine-channel/beat"), "every": every, "token": config.token.get_secret_value(),
              "open_within": open_within, "largest": self._largest}
        if again := self._socket is not None and not self._socket.over:
            self._socket.end(1000, "left")
        if again or to != self._to:
            self._to = to
            await self._write(json.dumps({"type": "link", "to": to, "again": again}))
        while True:
            found = await self._up.get()
            if isinstance(found, Exception):
                raise found
            if not found.over:
                break
        yield found
