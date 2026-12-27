"""While this computer asks its owner something on its own screen (`ScreenQuestion`), nothing of galaius presses there.

A lock its process holds for as long as the question is up: the system frees it however that process ends. Every act galaius
does on the real screen looks at it first (`HeldScreen.refuse`): an agent's clicks and keys, a viewer's from the web. A
display of its own (a sandbox) is not this screen, and goes on."""

import os
import time
from pathlib import Path
from typing import ClassVar

from galaius.host.file_lock import FILE_LOCK
from galaius.host.paths import UserPaths
from galaius.host.private_files import PRIVATE_FILES


class ScreenAsking(PermissionError):
    """This computer asks its owner a question: an act on its screen is refused, never queued."""


class HeldScreen:
    #: A question that finds the lock taken tries again for this long: a look lets go at once, another question does not.
    PATIENCE_SECONDS: ClassVar[float] = 1.0
    #: An act that goes on (a long text, many clicks) looks again after this many: well inside the time the question's button sleeps.
    TYPED: ClassVar[int] = 16
    CLICKED: ClassVar[int] = 3
    SAID: ClassVar[str] = "This computer is asking its owner a question on its screen: nothing is pressed or typed there until it is answered."

    @staticmethod
    def path() -> Path:
        return UserPaths.config() / "screen-ask.lock"

    @classmethod
    def hold(cls) -> int | None:
        """The question's lock, kept until this process ends or closes it; None: another question is up."""
        path = cls.path()
        PRIVATE_FILES.directory(path.parent)
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
        over = time.monotonic() + cls.PATIENCE_SECONDS
        while not FILE_LOCK.try_acquire(descriptor):
            if time.monotonic() >= over:
                os.close(descriptor)
                return None
            time.sleep(0.01)
        return descriptor

    @classmethod
    def asking(cls) -> bool:
        """Whether a question is up now; a lock that cannot be read counts as one."""
        try:
            descriptor = os.open(cls.path(), os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
        except FileNotFoundError:
            return False
        except OSError:
            return True
        try:
            if not FILE_LOCK.try_share(descriptor):
                return True
            FILE_LOCK.release(descriptor)
            return False
        finally:
            os.close(descriptor)

    @classmethod
    def refuse(cls) -> None:
        if cls.asking():
            raise ScreenAsking(cls.SAID)

    @classmethod
    def pieces(cls, text: str) -> list[str]:
        """`text` as it is typed on the real screen: a look before each."""
        return [text[at:at + cls.TYPED] for at in range(0, len(text), cls.TYPED)]

    @classmethod
    def rounds(cls, count: int) -> list[int]:
        """`count` clicks as they are pressed there: a look before each; a double or triple click stays one."""
        return [min(cls.CLICKED, count - at) for at in range(0, count, cls.CLICKED)]


class OwnScreen:
    """Before a backend of the real screen: each act is refused while this computer asks its owner something. A button held
    down is let go, never left pressed."""

    _down: str | None = None

    def _free(self) -> None:
        try:
            HeldScreen.refuse()
        except ScreenAsking:
            if self._down is not None:
                self.mouse_up(self._down)
            raise

    def move(self, x: float, y: float) -> None:
        self._free()
        super().move(x, y)

    def mouse_down(self, button: str = "left") -> None:
        self._free()
        self._down = button
        super().mouse_down(button)

    def mouse_up(self, button: str = "left") -> None:
        self._down = None
        super().mouse_up(button)

    def click(self, x: float, y: float, button: str = "left", count: int = 1) -> None:
        for few in HeldScreen.rounds(count):
            self._free()
            super().click(x, y, button, few)

    def scroll(self, clicks: int, horizontal: bool = False) -> None:
        self._free()
        super().scroll(clicks, horizontal)

    def type_text(self, text: str) -> None:
        for piece in HeldScreen.pieces(text):
            self._free()
            super().type_text(piece)

    def key(self, name: str) -> None:
        self._free()
        super().key(name)
