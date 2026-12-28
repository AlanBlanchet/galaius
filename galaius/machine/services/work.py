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
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import ClassVar
from uuid import UUID

from galaius_core import SERVICE_FILES_MAX, ServiceFile, ServiceRefused
from galaius_core.machine.places import PlacePath
from galaius_core.machine.service import ServiceName
from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError

from galaius.host.pinned_directory import PinnedDirectory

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
    def glb(data: bytes) -> bool:
        """A binary glTF 2 whole in its bytes: every buffer and picture inside the file or a `data:` text, none at an address."""
        if len(data) < 20 or data[:4] != b"glTF":
            return False
        version, length, first, kind = struct.unpack_from("<IIII", data, 4)
        if version != 2 or length != len(data) or kind != Handed.JSON_CHUNK or 20 + first > length:
            return False
        try:
            pending = [json.loads(data[20:20 + first])]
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
        """The folder and all in it deleted, through no link; done as well when there is none."""
        with suppress(FileNotFoundError), PinnedDirectory.at(self.folder.parent) as parent:
            try:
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
        """(bytes, files) of the plain files in the folder; a link counts for nothing and is never followed."""
        with self._pinned() as folder:
            sizes = [facts.st_size for _, _, _, facts in self._walk(folder) if stat.S_ISREG(facts.st_mode)]
        return sum(sizes), len(sizes)

    def take(self, project: Path, paths: tuple[str, ...]) -> None:
        """Each of `paths` (the project's own files, named by the agent) copied into the folder under its own name; all of
        them or none. ServiceRefused `file_refused` for a path that is no plain file of the project reached without a link."""
        try:
            named = self.PATHS.validate_python(paths)
        except ValidationError:
            raise ServiceRefused("file_refused", "a file to put in is named by its path inside the project") from None
        read: dict[str, bytes] = {}
        for path in named:
            *parents, name = path.split("/")
            try:
                with PinnedDirectory.open(project, *parents) as source:
                    data = self._read(source, name)
            except OSError:
                data = None
            if data is None or self.PLAIN.fullmatch(name) is None or name in read:
                raise ServiceRefused("file_refused", f"{path} is not put in: only a plain file of the project itself, under {self.FILE_MAX >> 20} MB, with a plain name")
            read[name] = data
        with self._pinned() as folder:
            for name, data in read.items():
                self._write(folder, name, data)

    def hand(self, project: Path, since: Stamp) -> tuple[tuple[ServiceFile, ...], int]:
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
                if check is not None and len(files) < SERVICE_FILES_MAX and name not in files and self.PLAIN.fullmatch(name) is not None:
                    with suppress(OSError), PinnedDirectory.open(folder.path, *path.split("/")[:-1]) as holder:
                        data = self._read(holder, name)
                if data is None or not check(data):
                    left += 1
                    continue
                with PinnedDirectory.open(project, self.HANDED, create=True) as out:
                    self._write(out, name, data, mode=0o644)
                files[name] = ServiceFile(path=f"{self.HANDED}/{name}", bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
        return tuple(files.values()), left

    @contextmanager
    def _pinned(self, create: bool = False) -> Iterator[PinnedDirectory]:
        with PinnedDirectory.at(self.folder, create=create) as folder:
            yield folder

    def _walk(self, folder: PinnedDirectory, prefix: str = "", depth: int = 0, seen: list[int] | None = None) -> Iterator[tuple[str, PinnedDirectory, str, os.stat_result]]:
        """Every entry that is not a folder, as (its path from the top, its folder, its name, its own facts): a link is
        reported as the link it is, and a folder that is a link is never entered."""
        seen = [0] if seen is None else seen
        for name in sorted(folder.names()):
            seen[0] += 1
            if seen[0] > self.ENTRIES or depth > self.DEPTH:
                raise ServiceRefused("folder_full", "the service's folder holds too many files or folders")
            try:
                facts = folder.stat(name)
            except OSError:
                continue  # gone since it was listed
            if not stat.S_ISDIR(facts.st_mode):
                yield f"{prefix}{name}", folder, name, facts
                continue
            with suppress(OSError), folder.child(name) as child:
                yield from self._walk(child, f"{prefix}{name}/", depth + 1, seen)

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
