"""The files a news comes with, put in Galaius's own keeping by this computer (`FILE_RELAY_PART_ROUTE`), however slow its line: each is
noted beside the run records until the server has it, and sent over a request of its own, never through the connection his conversations
use (2026-12-25: a 13 MB PDF asked in 6 MB parts through it never crossed an 80 KB/s line, and held his messages behind each part).

A file goes up only for the account that owes it: the one whose computer's id its receipt names (`RunFiles.hand_over`), as the web
reads it. Signed out, its files wait here for that account to sign in again, `KEPT_SECONDS` at most; no other's link takes them.

`send` is tried at once by the tool that told the news; the machine service sends what is left (`sweep`), after a cut line, a restart of
this computer or the end of the run that told it. A note is locked while its file is on its way: one sender at a time."""

import logging
import os
import time
from pathlib import Path
from typing import ClassVar

import httpx

from galaius.account.holdings import AccountHoldings
from galaius.agents import registry as reg
from galaius.host.file_lock import FILE_LOCK
from galaius.host.private_files import PRIVATE_FILES
from galaius.machine.connection.config import MachineConfig
from galaius.machine.projects.workspace_copy import WorkspaceRefused, WorkspaceTransfers

logger = logging.getLogger(__name__)


class FilesUp:
    #: A file the server never took is let go after this long (its own reader still finds it on this computer).
    KEPT_SECONDS: ClassVar[float] = 7 * 24 * 3600.0
    ON_ITS_WAY: ClassVar[str] = "still being sent"
    NOT_REACHED: ClassVar[str] = "Galaius was not reached"
    ANOTHERS: ClassVar[str] = "it is not a file of the account this computer is linked to"

    @staticmethod
    def folder() -> Path:
        return reg.agents_dir() / "files-up"

    @classmethod
    def note(cls, run_id: str, key: str) -> None:
        """The file run `run_id` keeps under `key` is owed to the server."""
        PRIVATE_FILES.directory(cls.folder())
        PRIVATE_FILES.write_text(cls.folder() / f"{run_id}.{key}", "")

    @classmethod
    def send(cls, run_id: str, key: str, link: MachineConfig) -> str | None:
        """Sends it now; None: the server has it. Else why not, in a few words, its note kept for the next try."""
        if not cls._owes(run_id, key, link):
            return cls.ANOTHERS
        noted = cls.folder() / f"{run_id}.{key}"
        try:
            held = os.open(noted, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
        except FileNotFoundError:
            return None   # sent meanwhile
        try:
            if not FILE_LOCK.try_acquire(held):
                return cls.ON_ITS_WAY
            if noted.exists():
                WorkspaceTransfers(endpoint=link.endpoint, headers=link.authorization).push_file(key, reg.RunFiles.path(run_id, key))
        except WorkspaceRefused as refused:
            return str(refused)
        except (OSError, httpx.HTTPError) as error:
            logger.info("run %s: file %s not sent yet: %s: %s", run_id[:8], key, type(error).__name__, error)
            return cls.NOT_REACHED
        finally:
            os.close(held)   # before the note goes: Windows removes no open file
        noted.unlink(missing_ok=True)
        return None

    @staticmethod
    def _owes(run_id: str, key: str, link: MachineConfig) -> bool:
        """Whether the account `link` is of is the one that handed this file over, under any id it had here. ValueError: the record
        of this computer's accounts does not read."""
        return any(reg.RunFiles.handed_over(run_id, key, machine) for machine in AccountHoldings().linked_as(link.machine_id))

    @classmethod
    def sweep(cls, link: MachineConfig) -> int:
        """Every file still owed, oldest first. One that did not reach Galaius (a cut in the line) stops no other; one Galaius refused ends the
        look: the next would be too. How many went."""
        try:
            owed = sorted(cls.folder().iterdir(), key=lambda path: path.stat().st_mtime)
        except OSError:   # none was ever noted, or one was sent as this looked
            return 0
        sent = 0
        for noted in owed:
            run_id, _dot, key = noted.name.partition(".")
            try:
                there = reg.RunFiles.path(run_id, key).is_file()
                old = time.time() - noted.stat().st_mtime > cls.KEPT_SECONDS
            except (OSError, ValueError):   # a note being written, or sent meanwhile
                continue
            if old or not there:
                noted.unlink(missing_ok=True)
                continue
            try:
                why = cls.send(run_id, key, link)
            except (OSError, ValueError) as error:
                logger.warning("files kept for Galaius wait: whose they are is not known: %s", error)
                break
            if why is None:
                sent += 1
                logger.info("run %s: file %s is kept by Galaius", run_id[:8], key)
            elif why not in (cls.ON_ITS_WAY, cls.ANOTHERS):
                logger.info("run %s: file %s waits for the next look: %s", run_id[:8], key, why)
                if why != cls.NOT_REACHED:
                    break
        return sent
