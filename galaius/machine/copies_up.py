"""The copies of conversations the server asks for (`AgentExportRequest`), sent up from this computer: each packed beside the runner's data
with a note of what the server has of it, so one cut half-way (a client update, a restart, a line gone) goes on from its last whole part
as soon as this computer is back. 2026-12-25: an update cut a copy of 35 MB; the server, told nothing, waited an hour before asking for it
again, and its packed file stayed here.

A note is locked while its copy is on its way: one sender at a time, and a process gone holds none.

On a line paid by the byte (`LINE`: a phone's shared connection) every copy waits where it stopped, for as long as its server keeps it, and
goes on within a minute of the usual line's return (2026-12-26: one of 36 MB took three quarters of the person's phone line); only one its
owner waits for goes at once (`hurry`: he takes that conversation on another computer)."""

import logging
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO, ClassVar, Self
from uuid import UUID

from galaius_core import WORKSPACE_TRANSFER_PART, CopySince, RunPack, WorkspaceFailure, WorkspaceUpload
from pydantic import BaseModel, ConfigDict, ValidationError

from galaius.host.file_lock import FILE_LOCK
from galaius.host.line import LINE
from galaius.host.paths import UserPaths
from galaius.machine.projects.workspace_copy import ServerAway, WorkspaceRefused, WorkspaceTransfers
from galaius.machine.run_carry import RunPackFiles

logger = logging.getLogger(__name__)


class CopyNote(BaseModel):
    """What this computer knows of one copy it sends: the computer it is asked of (two accounts' runners share the folder), the files packed
    (None: still packing), the bytes of each part and how many of them the server has."""

    model_config = ConfigDict(frozen=True)
    machine: UUID
    files: int | None = None
    sent: int = 0
    part: int = WORKSPACE_TRANSFER_PART
    #: Always this long, so one write replaces one before it whole.
    WIDTH: ClassVar[int] = 160

    @classmethod
    def read(cls, held: BinaryIO) -> Self | None:
        """None: not written yet."""
        held.seek(0)
        try:
            return cls.model_validate_json(held.read())
        except ValidationError:
            return None

    def write(self, held: BinaryIO) -> Self:
        held.seek(0)
        held.write(self.model_dump_json().encode().ljust(self.WIDTH))
        held.flush()
        return self


class CopiesUp(BaseModel):
    """Sends the copies asked of computer `machine` over its own link (`transfers`)."""

    model_config = ConfigDict(frozen=True)
    transfers: WorkspaceTransfers
    machine: UUID

    NOTE: ClassVar[str] = ".run.send.json"
    PACKED: ClassVar[str] = ".run.send.tar.gz"
    #: Beside a copy's note once its owner waits for it: it goes on whatever the line.
    NOW: ClassVar[str] = ".run.send.now"
    #: The server lets a copy go once it heard nothing of it for three days (`transfers.HOLD_TTL` there; an hour, one released before):
    #: past that its packed file serves nothing. One it let go sooner says so at the next part.
    LAPSES: ClassVar[float] = 3 * 24 * 3600.0

    @staticmethod
    def folder() -> Path:
        return UserPaths.data() / "transfers"

    @classmethod
    def note(cls, transfer: UUID) -> Path:
        return cls.folder() / f"{transfer}{cls.NOTE}"

    @classmethod
    def packed(cls, transfer: UUID) -> Path:
        return cls.folder() / f"{transfer}{cls.PACKED}"

    @classmethod
    def now(cls, transfer: UUID) -> Path:
        return cls.folder() / f"{transfer}{cls.NOW}"

    @classmethod
    def under_way(cls, transfer: UUID) -> bool:
        """Whether this computer has that copy, sent in part or waiting."""
        return cls.note(transfer).exists()

    def hurry(self, transfer: UUID) -> None:
        """Its owner waits for copy `transfer`: it goes on from here, whatever the line."""
        self.folder().mkdir(parents=True, exist_ok=True)
        self.now(transfer).touch()

    def _waits(self, transfer: UUID) -> bool:
        return LINE.metered and not self.now(transfer).exists()

    def send(self, transfer: UUID, files: list[tuple[str, Path | bytes, int]], measure: RunPack | None = None, since: CopySince | None = None) -> None:
        """A conversation's `files` packed, whole or what the server lacks of them (`since`, `measure`), then sent; the server told how it ended."""
        self.folder().mkdir(parents=True, exist_ok=True)
        if since is not None and since.now:
            self.hurry(transfer)
        with self.note(transfer).open("x+b") as held:
            FILE_LOCK.acquire(held.fileno())
            note = CopyNote(machine=self.machine, **({} if since is None else {"part": since.part})).write(held)

            def whole() -> None:
                if since is None or measure is None:
                    RunPackFiles.write(files, self.packed(transfer))
                else:
                    RunPackFiles.write_since(files, measure, since, self.packed(transfer))
                self._up(transfer, note.model_copy(update={"files": len(files)}).write(held), held)

            over = self._ends(transfer, whole)
        self._drop(transfer, over)

    def sweep(self) -> None:
        """Every copy whose sender is gone goes on from the first part the server does not have. One cut while it was packed is said failed,
        so the server asks for it again within minutes; what no server waits for any more goes."""
        for path in self.folder().glob(f"*{self.NOTE}"):
            if (transfer := self._transfer(path, self.NOTE)) is None:
                continue
            try:
                held = os.fdopen(os.open(path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)), "r+b")
            except OSError:   # ended meanwhile
                continue
            with held:
                if not FILE_LOCK.try_acquire(held.fileno()):
                    continue   # on its way
                note, lapsed = CopyNote.read(held), self._lapsed(path)
                if note is not None and note.files is not None and not lapsed and self._waits(transfer):
                    continue   # the usual line is not back
                if not lapsed and (note is None or note.machine != self.machine):
                    continue   # being written, or the runner of another account's
                over = lapsed or self._ends(transfer, lambda note=note, held=held: self._up(transfer, note, held))
            self._drop(transfer, over)
        for path in self.folder().glob(f"*{self.PACKED}"):   # packed by a version that kept no note
            if (transfer := self._transfer(path, self.PACKED)) is not None and not self.note(transfer).exists() and self._lapsed(path):
                self._drop(transfer, True)

    def _up(self, transfer: UUID, note: CopyNote, held: BinaryIO) -> None:
        if note.files is None or not self.packed(transfer).is_file():
            raise WorkspaceRefused("interrupted", "this computer's client stopped while it packed the copy")
        if note.sent:
            logger.info("conversation copy %s goes on: the server has %d parts", transfer, note.sent)
        self.transfers.model_copy(update={"waits": lambda: self._waits(transfer)}).upload(transfer, self.packed(transfer), note.files, sent=note.sent, part_bytes=note.part,
                              went=lambda parts: note.model_copy(update={"sent": parts}).write(held))

    def _ends(self, transfer: UUID, act: Callable[[], None]) -> bool:
        """Whether `transfer` is over once `act` ran, sent or not: the server knows. False: it was not reached, the next look goes on."""
        try:
            try:
                act()
            except ServerAway:
                raise
            except Exception as error:   # whatever stopped it, the server hears it
                logger.exception("sending conversation for transfer %s failed", transfer)
                self.transfers.ended(transfer, WorkspaceUpload(outcome=WorkspaceFailure(code=error.refusal.reason if isinstance(error, WorkspaceRefused) else "failed",
                                                                                       detail=str(error)[:600] or type(error).__name__)))
        except ServerAway as away:
            logger.info("conversation copy %s waits for the next look: %s", transfer, away)
            return False
        except WorkspaceRefused as refused:   # it waits for this copy no more
            logger.info("conversation copy %s is over: %s", transfer, refused)
        return True

    @classmethod
    def _transfer(cls, path: Path, suffix: str) -> UUID | None:
        """The transfer whose file `path` is, exactly as named here; None: no file of this program's copies."""
        try:
            transfer = UUID(name := path.name.removesuffix(suffix))
        except ValueError:
            return None
        return transfer if str(transfer) == name and path.is_file() and not path.is_symlink() else None

    @classmethod
    def _lapsed(cls, path: Path) -> bool:
        """Whether nothing of a copy moved for `LAPSES`; False for a file gone meanwhile."""
        try:
            return time.time() - path.stat().st_mtime > cls.LAPSES
        except OSError:
            return False

    @classmethod
    def _drop(cls, transfer: UUID, over: bool) -> None:
        if over:   # its note last: without it, its packed file would wait an hour
            cls.packed(transfer).unlink(missing_ok=True)
            cls.now(transfer).unlink(missing_ok=True)
            cls.note(transfer).unlink(missing_ok=True)
