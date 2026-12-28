"""The folder a service writes in, and the only two ways across it.

A service is a stranger's code running any program an agent sends it: its folder is galaius's own (`ServiceWork.folder`,
under galaius's data, in no repository, never a folder an agent works in, its path told to nobody), and nothing moves by
itself between it and the project:

- in (`take`): the files the agent names, each a plain file of the project itself, reached without a link;
- out (`hand`): what the service made or changed since the call began, of the kinds `Handed.CHECKS` names, each opened
  without following a link, read from that one open handle, checked on the bytes read, then written under a plain name in
  one folder of the project (`HANDED`). The check is made on the copy: a file swapped while it is read gives a refused
  copy, never a passed one. Everything else stays in the folder (`left`).

A folder inside the project was tried first and failed three ways (2026-12-28): the folder being a link (the fence mounted
its target, writable), a planted `.git/config` that ran its command on `git status`, a link put back 0.2 s after a cleaning."""

import hashlib
import json
import os
import re
import stat
import struct
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack, contextmanager, suppress
from functools import cached_property
from pathlib import Path
from typing import ClassVar
from uuid import UUID

from galaius_core import SERVICE_FILES_MAX, AgentRefused, ServiceFile, ServiceRefused
from galaius_core.machine.places import PlacePath
from galaius_core.machine.service import ServiceName
from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError

from galaius.host.pinned_directory import PinnedDirectory
from galaius.isolation.fence import Fence, FenceSpec

#: What one entry of the folder was when a call began: changed time, size, inode (`ServiceWork.stamp`).
Stamp = dict[str, tuple[int, int, int]]


class Handed:
    """The kinds of file a service hands over (`galaius_core.SERVICE_FILES_OUT`), each with the check its copy passes: the
    format's own frame, and no address outside the file (a model naming one makes whoever opens it fetch it)."""

    #: An address a program opening the file would reach: a web or share scheme, a Windows network path.
    ADDRESS: ClassVar[re.Pattern[bytes]] = re.compile(rb"(?i)(?:https?|ftp|file|smb)://|\\\\[A-Za-z0-9]")
    #: The chunk type of a binary glTF's first chunk ("JSON", little-endian).
    JSON_CHUNK: ClassVar[int] = 0x4E4F534A

    @staticmethod
    def png(data: bytes) -> bool:
        return data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR" and data[-8:-4] == b"IEND"

    @staticmethod
    def jpg(data: bytes) -> bool:
        return data[:3] == b"\xff\xd8\xff" and data[-2:] == b"\xff\xd9"

    @staticmethod
    def fbx(data: bytes) -> bool:
        return data[:23] == b"Kaydara FBX Binary  \x00\x1a\x00" and Handed.ADDRESS.search(data) is None

    @staticmethod
    def once(pairs: list[tuple[str, object]]) -> dict[str, object]:
        """One JSON object, refused (ValueError) when it gives a name twice: a reader that keeps the first `uri` and a check
        that keeps the last would not see the same file."""
        made = dict(pairs)
        if len(made) != len(pairs):
            raise ValueError("a name given twice")
        return made

    @staticmethod
    def glb(data: bytes) -> bool:
        """A binary glTF 2 whole in its bytes: every buffer and picture inside the file or a `data:` text, none at an address."""
        if len(data) < 20 or data[:4] != b"glTF":
            return False
        version, length, first, kind = struct.unpack_from("<IIII", data, 4)
        if version != 2 or length != len(data) or kind != Handed.JSON_CHUNK or 20 + first > length:
            return False
        try:
            pending = [json.loads(data[20:20 + first], object_pairs_hook=Handed.once)]
        except (ValueError, RecursionError):
            return False
        if not isinstance(pending[0], dict):
            return False
        while pending:
            value = pending.pop()
            if isinstance(value, dict):
                if "uri" in value and not (isinstance(value["uri"], str) and value["uri"].startswith("data:")):
                    return False
                pending += value.values()
            elif isinstance(value, list):
                pending += value
        return True

    CHECKS: ClassVar[dict[str, Callable[[bytes], bool]]] = {".png": png, ".jpg": jpg, ".fbx": fbx, ".glb": glb}


class RunFolder(BaseModel):
    """The folder a run works in, as that run itself may read and write it NOW: an unfenced run (`spec` None) as the person
    it runs as; a fenced one by the view its own fence gives it, built from the levels as they are at this call. A service
    is given, and gives, nothing its caller could not have read or written with its own hands."""

    model_config = ConfigDict(frozen=True)
    path: Path
    spec: FenceSpec | None = None

    @cached_property
    def view(self) -> Fence | None:
        """Its fence as its levels are now; None where it has none, or none can be built for it (then it is shown nothing)."""
        try:
            return None if self.spec is None else self.spec.build()
        except (AgentRefused, OSError, ValueError):
            return None

    def shown(self, parts: Sequence[str], write: bool = False) -> tuple[Path, tuple[str, ...]] | None:
        """Where the run finds `parts` of its folder, as (a folder its view is made of, the names beneath it): the place itself
        or the staging copy it sees instead. None when its fence hides the place (a level, a folder read as empty, a
        credential file read as blank) or, for `write`, shows it read-only. Read by names alone: whoever opens the result
        follows no link (`PinnedDirectory`), so the place checked is the place opened."""
        if self.spec is None:
            return self.path, tuple(parts)
        target = self.path.joinpath(*parts)
        if self.view is None or target in self.view.blanked or any(target.is_relative_to(folder) for folder in self.view.emptied):
            return None
        # A later mount covers an earlier one: the last bind holding the place is the one the run sees.
        bind = next((bind for bind in reversed(self.view.binds) if target.is_relative_to(bind.target)), None)
        if bind is None or (write and not bind.writable):
            return None
        return bind.source, target.relative_to(bind.target).parts


class ServiceWork(BaseModel):
    """One service's folder for one project: `<root>/<project id>/<service>`. The service's name is checked by its type
    before it is ever part of a path (`ServiceName`: `lib.` and 32 hex digits)."""

    model_config = ConfigDict(frozen=True)
    root: Path
    project_id: UUID
    service: ServiceName
    #: The one folder of a project the checked copies are written in.
    HANDED: ClassVar[str] = "service-files"
    #: The most bytes of one file put in or handed over.
    FILE_MAX: ClassVar[int] = 64 << 20
    #: How deep the folder is walked, and the entries read before the walk gives up (`folder_full`).
    DEPTH: ClassVar[int] = 12
    ENTRIES: ClassVar[int] = 20_000
    #: The folders held open at once while it is deleted: a chain deeper than this is moved up before it is entered.
    DEEP: ClassVar[int] = 64
    #: A name with nothing a shell, a path or a hidden file is made of.
    PLAIN: ClassVar[re.Pattern[str]] = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}")
    PATHS: ClassVar[TypeAdapter[tuple[PlacePath, ...]]] = TypeAdapter(tuple[PlacePath, ...])

    @property
    def folder(self) -> Path:
        return self.root / str(self.project_id) / self.service

    def make(self) -> Path:
        """The folder, made where missing: every part of its path a real folder (OSError for a link put there)."""
        with self._pinned(create=True):
            return self.folder

    def remove(self) -> None:
        """The folder and all in it deleted, through no link, whatever a service made of it (`_emptied`); done as well when
        there is none."""
        with suppress(FileNotFoundError), PinnedDirectory.at(self.folder.parent) as parent:
            try:
                if (top := self._entered(getattr(parent, "descriptor", None), self.service)) is not None:
                    try:
                        self._emptied(top)
                    finally:
                        os.close(top)
                parent.rmtree(self.service)
            except NotADirectoryError:
                parent.unlink(self.service)
            except OSError:
                if not stat.S_ISLNK(parent.stat(self.service).st_mode):
                    raise
                parent.unlink(self.service)

    def stamp(self) -> Stamp:
        """Every entry of the folder as it is now: what `hand` compares with after a call."""
        with self._pinned() as folder:
            return {path: (facts.st_mtime_ns, facts.st_size, facts.st_ino) for path, _, _, facts in self._walk(folder)}

    def weight(self) -> tuple[int, int]:
        return self.weighed(self.folder)

    @classmethod
    def weighed(cls, folder: Path) -> tuple[int, int]:
        """(bytes, files) of the plain files in `folder`; a link counts for nothing and is never followed. ServiceRefused
        `folder_full` for one that cannot be read (its rights removed): what cannot be weighed counts as too much."""
        try:
            with PinnedDirectory.at(folder) as pinned:
                sizes = [facts.st_size for _, _, _, facts in cls._walk(pinned) if stat.S_ISREG(facts.st_mode)]
        except PermissionError:
            raise ServiceRefused("folder_full", "the service's folder can no longer be read: it counts as full") from None
        return sum(sizes), len(sizes)

    def take(self, project: RunFolder, paths: tuple[str, ...]) -> None:
        """Each of `paths` (the project's own files, named by the agent) copied into the folder under its own name; all of
        them or none. ServiceRefused `file_refused` for a path that is no plain file of the project reached without a link."""
        try:
            named = self.PATHS.validate_python(paths)
        except ValidationError:
            raise ServiceRefused("file_refused", "a file to put in is named by its path inside the project") from None
        read: dict[str, bytes] = {}
        for path in named:
            name = path.rpartition("/")[2]
            data = None
            if (shown := project.shown(path.split("/"))) is not None:
                with suppress(OSError), PinnedDirectory.open(shown[0], *shown[1][:-1]) as source:
                    data = self._read(source, name)
            if data is None or self.PLAIN.fullmatch(name) is None or name in read:
                raise ServiceRefused("file_refused", f"{path} is not put in: only a plain file of the project itself, under {self.FILE_MAX >> 20} MB, with a plain name")
            read[name] = data
        with self._pinned() as folder:
            for name, data in read.items():
                self._write(folder, name, data)

    def hand(self, project: RunFolder, since: Stamp) -> tuple[tuple[ServiceFile, ...], int]:
        """The checked copies of what changed in the folder since `since`, written in `project`'s `HANDED` folder, and how
        many changed entries were left where they are (another kind, a link, a failed check, over `SERVICE_FILES_MAX`).
        OSError when the folder or `HANDED` is not a real folder (a link): nothing is written."""
        files: dict[str, ServiceFile] = {}
        left = 0
        with self._pinned() as folder:
            changed = sorted((path, name, facts) for path, _, name, facts in self._walk(folder) if since.get(path) != (facts.st_mtime_ns, facts.st_size, facts.st_ino))
            for path, name, _ in changed:
                check = Handed.CHECKS.get(Path(name).suffix)
                data = None
                shown = project.shown((self.HANDED, name), write=True)
                if shown is not None and check is not None and len(files) < SERVICE_FILES_MAX and name not in files and self.PLAIN.fullmatch(name) is not None:
                    with suppress(OSError), PinnedDirectory.open(folder.path, *path.split("/")[:-1]) as holder:
                        data = self._read(holder, name)
                if data is None or not check(data):
                    left += 1
                    continue
                with PinnedDirectory.open(shown[0], *shown[1][:-1], create=True) as out:
                    self._write(out, name, data, mode=0o644)
                files[name] = ServiceFile(path=f"{self.HANDED}/{name}", bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
        return tuple(files.values()), left

    @contextmanager
    def _pinned(self, create: bool = False) -> Iterator[PinnedDirectory]:
        with PinnedDirectory.at(self.folder, create=create) as folder:
            yield folder

    @classmethod
    def _walk(cls, folder: PinnedDirectory, prefix: str = "", depth: int = 0, seen: list[int] | None = None) -> Iterator[tuple[str, PinnedDirectory, str, os.stat_result]]:
        """Every entry that is not a folder, as (its path from the top, its folder, its name, its own facts): a link is
        reported as the link it is, and a folder that is a link is never entered. ServiceRefused `folder_full` past `ENTRIES`
        or `DEPTH`, and for a folder that cannot be entered (its rights removed)."""
        seen = [0] if seen is None else seen
        for name in sorted(folder.names()):
            seen[0] += 1
            if seen[0] > cls.ENTRIES or depth > cls.DEPTH:
                raise ServiceRefused("folder_full", "the service's folder holds too many files or folders")
            try:
                facts = folder.stat(name)
            except OSError:
                continue  # gone since it was listed
            if not stat.S_ISDIR(facts.st_mode):
                yield f"{prefix}{name}", folder, name, facts
                continue
            with ExitStack() as entered:
                try:
                    child = entered.enter_context(folder.child(name))
                except FileNotFoundError:
                    continue  # gone since it was listed
                except OSError:
                    raise ServiceRefused("folder_full", "a folder the service made cannot be read: it counts as full") from None
                yield from cls._walk(child, f"{prefix}{name}/", depth + 1, seen)

    @staticmethod
    def _entered(holder: int | None, name: str) -> int | None:
        """Folder `name` of the open folder `holder`, opened to be emptied: its owner's rights given back first (a service can
        take them from a folder it made, which could then be neither weighed nor deleted), reached through no link. None
        for what is no folder, is gone, or where the system cannot pin a folder that way."""
        if holder is None or not hasattr(os, "O_PATH"):
            return None
        try:
            pinned = os.open(name, os.O_PATH | os.O_NOFOLLOW | os.O_DIRECTORY, dir_fd=holder)
        except OSError:
            return None
        try:
            os.chmod(f"/proc/self/fd/{pinned}", 0o700)   # the folder that handle holds, whatever its name is by now
            return os.open(f"/proc/self/fd/{pinned}", os.O_RDONLY | os.O_DIRECTORY)
        except OSError:
            return None
        finally:
            os.close(pinned)

    @classmethod
    def _emptied(cls, top: int) -> None:
        """Everything in the open folder `top` deleted: a link as the link it is, a folder after it was entered (`_entered`).
        No call nests in another and at most `DEEP` folders are open at once (a deeper chain is moved up to `top` first), so
        no depth a service digs runs this out of stack or of open files. OSError when a whole pass over `top` deletes nothing."""
        stack: list[tuple[int, Iterator[os.DirEntry[str]], str]] = [(top, os.scandir(top), "")]
        moved, deleted = 0, 1
        try:
            while stack:
                current, entries, _ = stack[-1]
                entry = next(entries, None)
                if entry is None:
                    if len(stack) > 1:
                        _, _, name = stack.pop()
                        os.close(current)
                        with suppress(OSError):
                            os.rmdir(name, dir_fd=stack[-1][0])
                            deleted += 1
                        continue
                    if not os.listdir(top):
                        return
                    if not deleted:   # what is left was moved up, or cannot be deleted
                        raise OSError("part of the service's folder could not be deleted")
                    deleted, stack[0] = 0, (top, os.scandir(top), "")
                    continue
                for delete in (os.unlink, os.rmdir):
                    with suppress(OSError):
                        delete(entry.name, dir_fd=current)
                        deleted += 1
                        break
                else:
                    if len(stack) >= cls.DEEP:
                        moved += 1
                        os.rename(entry.name, f"moved-{moved}-{os.urandom(6).hex()}", src_dir_fd=current, dst_dir_fd=top)
                    elif (child := cls._entered(current, entry.name)) is not None:
                        stack.append((child, os.scandir(child), entry.name))
        finally:
            for descriptor, _, _ in stack[1:]:
                os.close(descriptor)

    def _read(self, folder: PinnedDirectory, name: str) -> bytes | None:
        """The bytes of plain file `name`, read from one handle opened without following a link; None for anything else
        (a link, a second name of another file, a pipe, a file over `FILE_MAX`)."""
        try:
            descriptor = folder.file(name, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))  # never waits on a pipe put there
        except (OSError, ValueError):
            return None
        with os.fdopen(descriptor, "rb") as handle:
            facts = os.fstat(descriptor)
            if not stat.S_ISREG(facts.st_mode) or facts.st_nlink != 1 or facts.st_size > self.FILE_MAX:
                return None
            data = handle.read(self.FILE_MAX + 1)
        return data if len(data) <= self.FILE_MAX else None

    @staticmethod
    def _write(folder: PinnedDirectory, name: str, data: bytes, mode: int = 0o600) -> None:
        """`data` as entry `name`: written whole beside it, then moved over it, so nothing is ever written THROUGH an entry
        already there (a link, a second name of another file)."""
        part = f"{name}.part"
        with suppress(FileNotFoundError):
            folder.unlink(part)
        with os.fdopen(folder.file(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode), "wb") as handle:
            handle.write(data)
        folder.replace(part, folder, name)
