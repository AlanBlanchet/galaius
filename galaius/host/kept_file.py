"""A private file whose absence means « none yet » only on a computer that never had it: who else has something here, which
project folders came from the web, which release keys are retired, a switch turned off. Gone, it is not read as « none »: it
refuses (`FileGone`) and names itself.

What tells the two apart is an empty mark beside it (`.<name>.kept`), laid when the file is first written, or first read where
an earlier galaius wrote it. The mark only ever follows the file, so a write cut short leaves a computer that never had one."""

import os
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from galaius.host.private_files import PRIVATE_FILES


class FileGone(ValueError):
    """This computer had the file and it is not there any more. A `ValueError`, as a file that does not read is."""


class KeptFile(BaseModel):
    model_config = ConfigDict(frozen=True)
    path: Path
    #: What follows from not having it, as whoever is refused reads it.
    without: str
    #: What brings it back; "": putting the file back, or starting again without it.
    again: str = ""

    @property
    def mark(self) -> Path:
        return self.path.with_name(f".{self.path.name}.kept")

    def gone(self) -> FileGone | None:
        """Why its absence is not « none yet »; None while it is there, or never was."""
        if self._there(self.path) or not self._there(self.mark):
            return None
        if self._there(self.path):   # first written between the two looks
            return None
        return FileGone(f"{self.path} is gone, though this computer had it: {self.without}. "
                        + (self.again or f"Put the file back; to start again without it, delete {self.mark} too."))

    def read_text(self) -> str | None:
        """Its text (`PRIVATE_FILES.read_text`); None on a computer that never had it, `FileGone` on one that had."""
        try:
            text = PRIVATE_FILES.read_text(self.path)
        except FileNotFoundError:
            if (gone := self.gone()) is not None:
                raise gone from None
            if not self._there(self.path):
                return None
            text = PRIVATE_FILES.read_text(self.path)
        self.keep()
        return text

    def write_text(self, text: str) -> None:
        PRIVATE_FILES.write_text(self.path, text)
        self.keep()

    def keep(self) -> None:
        """The mark laid, the file being there. One that cannot be (a folder this process only reads) is laid by the next to read it."""
        try:
            if not self._there(self.mark):
                os.close(os.open(self.mark, os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600))
        except OSError:
            pass

    def drop(self) -> None:
        """The file removed on purpose, by who may: this computer is as one that never had it. Cut short, it is gone, not « none »."""
        self.path.unlink(missing_ok=True)
        self.mark.unlink(missing_ok=True)

    @staticmethod
    def _there(path: Path) -> bool:
        """Whether something has that name; what cannot be looked at raises, never « no »."""
        try:
            path.lstat()
        except FileNotFoundError:
            return False
        return True
