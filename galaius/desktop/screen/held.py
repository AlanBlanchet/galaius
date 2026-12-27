"""While this computer asks its owner something on its own screen (`ScreenQuestion`), nothing of galaius presses there.

A lock its process holds for as long as the question is up: the system frees it however that process ends. Every act galaius
does on the real screen looks at it first (`HeldScreen.refuse`): an agent's clicks and keys, a viewer's from the web. A
display of its own (a sandbox) is not this screen, and goes on."""

import os
from pathlib import Path
from typing import ClassVar

from galaius.host.file_lock import FILE_LOCK
from galaius.host.paths import UserPaths
from galaius.host.private_files import PRIVATE_FILES


class ScreenAsking(PermissionError):
    """This computer asks its owner a question: an act on its screen is refused, never queued."""


class HeldScreen:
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
        if FILE_LOCK.try_acquire(descriptor):
            return descriptor
        os.close(descriptor)
        return None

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
            if not FILE_LOCK.try_acquire(descriptor):
                return True
            FILE_LOCK.release(descriptor)
            return False
        finally:
            os.close(descriptor)

    @classmethod
    def refuse(cls) -> None:
        if cls.asking():
            raise ScreenAsking(cls.SAID)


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
        self._free()
        super().click(x, y, button, count)

    def scroll(self, clicks: int, horizontal: bool = False) -> None:
        self._free()
        super().scroll(clicks, horizontal)

    def type_text(self, text: str) -> None:
        self._free()
        super().type_text(text)

    def key(self, name: str) -> None:
        self._free()
        super().key(name)
