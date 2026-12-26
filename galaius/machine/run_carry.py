"""A conversation is held by the server, not by a PC (`PcFeature.RUN_HOLD`): the PC running it sends the server a copy
between turns, and any of its owner's PCs takes it from that copy as the SAME conversation — its id, history and CLI
session, its next turn there resuming that session. The PC that ran it is never asked at that time.

On the PC copying it (`RunPackFiles`): the run's registry files (record, streams, messages, images) and its CLI session's
files (`AgentProvider.session_files`; gone here, as a sign-out deleted them, left out when its program writes them again
from the stream, `rebuilds_sessions`), plain files only, never a credential, never a link, within `RUN_PACK_MAX_BYTES` /
`_FILES`; packed as a gzip'd tar and uploaded through the server's relay as a project copy is (`WorkspaceTransfers`).

On the PC taking it (`RunPackReader`): downloaded, its digest checked, extracted into a fresh staging folder taking only
`run/<id>.<registry suffix>`, `run/<id>.media.<key>` and the session's own names (`AgentProvider.carries`: never the
CLI folder's memory or settings, threat-modeler 2026-11-09 Q4), then each file placed, never over one there unless that
PC held this conversation before (it comes back). A copy without its session has it written from its stream at its
next turn (`registry.resumable`).

A copy the server asks for `since` the one it holds (`PcFeature.COPY_GROWS`) sends each file's new bytes alone (`RunPackFiles.write_since`):
these files are only added to (2026-12-26: one of 95 MB went whole again, 36 MB packed, for 0.8 MB of new lines)."""

import hashlib
import io
import lzma
import os
import re
import shutil
import stat
import tarfile
import time
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO, ClassVar
from uuid import UUID

from galaius_core import MEDIA_KEY, RUN_PACK_MAX_BYTES, RUN_PACK_MAX_FILES, AgentRefused, CopySince, GrownFile, PackGrowth, RunPack, TooLarge, WorkspaceArchive
from pydantic import BaseModel, ConfigDict

from galaius.agents import registry as reg
from galaius.agents.limits.subscriptions import Subscription
from galaius.agents.providers import AgentProvider
from galaius.machine.projects.workspace_copy import WorkspaceArchiveReader, WorkspaceRefused

#: The archive's two folders: the run's registry files, and its CLI session's files below `AgentProvider.session_folder`.
RUN, SESSION = "run", "session"
#: A run's registry files carried, by what follows its id: never its lock, error output, queue or kept downloads.
SUFFIXES: tuple[str, ...] = (".json", ".jsonl", ".raw.jsonl", ".messages.jsonl")


def session_of(run: reg.AgentRun) -> UUID:
    """The CLI session run `run`'s next turn resumes, refused typed when it is no UUID (it becomes a path and an argument
    on the other PC)."""
    try:
        return UUID(run.provider_session_id or run.run_id)
    except ValueError:
        raise AgentRefused("not_here", "this conversation's CLI session cannot move to another computer") from None


def whole(program: AgentProvider, run_id: str, names: set[str]) -> bool:
    """Whether a conversation of `program` whose archive holds `names` continues: its CLI session is in it, or its stream
    writes that session again on the PC taking it (`AgentProvider.rebuilds_sessions`)."""
    return any(name.startswith(f"{SESSION}/") for name in names) or program.rebuilds_sessions and f"{RUN}/{run_id}.raw.jsonl" in names


class RunPackFiles(BaseModel):
    """What carrying run `run` sends: each archive name with the file behind it, measured (`measure`) and packed (`write`)."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)
    run: reg.AgentRun
    program: AgentProvider

    def files(self) -> Iterator[tuple[str, Path]]:
        run_id = self.run.run_id
        registry = reg.agents_dir()
        for suffix in SUFFIXES:
            yield f"{RUN}/{run_id}{suffix}", registry / f"{run_id}{suffix}"
        for path in sorted(registry.glob(f"{run_id}.media.*")):
            yield f"{RUN}/{path.name}", path
        home, session = reg.session_home(self.program, self.run), str(session_of(self.run))
        folder = self.program.session_folder(home, Path(self.run.cwd))
        for path in self.program.session_files(home, Path(self.run.cwd), session):
            if path.name not in Subscription.CREDENTIALS and self.program.carries(parts := path.relative_to(folder).parts, session):
                yield f"{SESSION}/{'/'.join(parts)}", path

    @staticmethod
    def plain(path: Path) -> os.stat_result | None:
        try:
            facts = path.lstat()
        except FileNotFoundError:
            return None
        return facts if stat.S_ISREG(facts.st_mode) else None

    def measure(self) -> tuple[RunPack, list[tuple[str, Path | bytes, int]]]:
        """Its plain files (a missing one, as a run without images, is left out) and their measure, taken now, between turns:
        the record (rewritten whole by its next turn) read into memory, every other file — appended only — with its size now,
        packed to exactly that size (`write`), whatever the next turn adds meanwhile (code-reviewer 1a9989c7 L1, 8eaa1a39 F2:
        never a file held open while it packs, which Windows' record rewrite and the open-file limit refuse). Refused typed
        when its record is missing, its CLI session too and no stream writes it again (`whole`), or past
        `RUN_PACK_MAX_BYTES` / `_FILES`."""
        record_name = f"{RUN}/{self.run.run_id}.json"
        found: list[tuple[str, Path | bytes, int]] = []
        for name, path in self.files():
            if self.plain(path) is None:
                continue
            if name == record_name:
                try:
                    body = self.read_plain(path)
                except FileNotFoundError:
                    continue
                found.append((name, body, len(body)))
            elif (facts := self.plain(path)) is not None:
                found.append((name, path, facts.st_size))
        names = {name for name, _, _ in found}
        if record_name not in names:
            raise WorkspaceRefused("source_missing", "this conversation's record is not on this computer")
        if not whole(self.program, self.run.run_id, names):
            raise WorkspaceRefused("source_missing", f"this conversation's CLI session is not on this computer and {self.program.name} cannot write it from its stream")
        size = sum(length for _, _, length in found)
        if size > RUN_PACK_MAX_BYTES:
            raise AgentRefused(TooLarge(limit=RUN_PACK_MAX_BYTES, unit="bytes"), f"this conversation holds {size:,} bytes: more than one move carries")
        if len(found) > RUN_PACK_MAX_FILES:
            raise AgentRefused(TooLarge(limit=RUN_PACK_MAX_FILES, unit="entries"), f"this conversation holds {len(found)} files: more than one move carries")
        return RunPack(files=len(found), size=size, session=session_of(self.run)), found

    @staticmethod
    def read_plain(path: Path) -> bytes:
        """`path`'s bytes, never through a link."""
        with os.fdopen(os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)), "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise WorkspaceRefused("failed", f"{path.name} is no plain file")
            return stream.read()

    @staticmethod
    def write(files: list[tuple[str, Path | bytes, int]], archive: Path) -> None:
        """`files` as `measure` took them, as a gzip'd tar at `archive`: the record's bytes, every other file opened one at a
        time and read to its measured size, never through a link."""
        with tarfile.open(archive, "w:gz", format=tarfile.PAX_FORMAT) as packed:
            for name, source, size in files:
                member = tarfile.TarInfo(name)
                member.size, member.mode = size, 0o644
                if isinstance(source, bytes):
                    member.mtime = int(time.time())
                    packed.addfile(member, io.BytesIO(source))
                    continue
                with os.fdopen(os.open(source, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)), "rb") as stream:
                    facts = os.fstat(stream.fileno())
                    if not stat.S_ISREG(facts.st_mode) or facts.st_size < size:
                        raise WorkspaceRefused("failed", f"{name} is no plain file, or shrank while it was packed")
                    member.mtime = int(facts.st_mtime)
                    packed.addfile(member, stream)


    #: How a copy is squeezed: far enough back that the CLI's own session, the same words as the stream beside it, costs little (95 MB:
    #: 36 MB as gzip, 10 MB so), as much memory as that takes.
    FAR: ClassVar[int] = 64 * 1024**2

    @classmethod
    def opened(cls, source: Path | bytes, name: str, size: int) -> tuple[BinaryIO, int]:
        """`source` open to be read to `size`, and when it was last written; refused when it is no plain file or shorter."""
        if isinstance(source, bytes):
            return io.BytesIO(source), int(time.time())
        stream = os.fdopen(os.open(source, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)), "rb")
        facts = os.fstat(stream.fileno())
        if not stat.S_ISREG(facts.st_mode) or facts.st_size < size:
            stream.close()
            raise WorkspaceRefused("failed", f"{name} is no plain file, or shrank while it was packed")
        return stream, int(facts.st_mtime)

    @classmethod
    def grown(cls, name: str, source: Path | bytes, size: int, held: int, digest: str) -> GrownFile:
        """File `name` now, `size` bytes, next to the first `held` ones the server has, whose sha256 is `digest`."""
        stream, at = cls.opened(source, name, size)
        whole, read, start = hashlib.sha256(), 0, 0
        with stream:
            while read < size:
                if not (piece := stream.read(min(1024**2, size - read, held - read if read < held else size))):
                    raise WorkspaceRefused("failed", f"{name} shrank while it was packed")
                whole.update(piece)
                read += len(piece)
                if read == held and whole.hexdigest() == digest:
                    start = held
        return GrownFile(name=name, size=size, digest=whole.hexdigest(), start=start, at=at)

    @classmethod
    def write_since(cls, files: list[tuple[str, Path | bytes, int]], measure: RunPack, since: CopySince, archive: Path) -> None:
        """What `files`, as `measure` took them, hold beyond what the server has (`since`), as an xz'd tar at `archive`: `PackGrowth` first,
        then each file's bytes from where the server's copy of it ends, or all of them when its own does not begin with those."""
        held = {start.name: start for start in since.held}
        now = [cls.grown(name, source, size, held[name].size, held[name].digest) if name in held else cls.grown(name, source, size, 0, "") for name, source, size in files]
        differ = tuple(file for file in now if file.name not in held or (file.size, file.digest) != (held[file.name].size, held[file.name].digest))
        growth = PackGrowth(session=measure.session, folder=measure.folder, files=differ, gone=tuple(held.keys() - {file.name for file in now}), count=len(now), size=sum(file.size for file in now)).model_dump_json().encode()
        sources, sent = {name: source for name, source, _size in files}, sum(file.size - file.start for file in differ)
        with lzma.open(archive, "wb", filters=[{"id": lzma.FILTER_LZMA2, "preset": 3 if sent > cls.FAR // 8 else 6, "dict_size": cls.FAR if sent > cls.FAR // 8 else cls.FAR // 8}]) as squeezed, \
                tarfile.open(fileobj=squeezed, mode="w|", format=tarfile.PAX_FORMAT) as packed:
            first = tarfile.TarInfo(PackGrowth.NAME)
            first.size = len(growth)
            packed.addfile(first, io.BytesIO(growth))
            for file in differ:
                if file.start == file.size:
                    continue
                member = tarfile.TarInfo(file.name)
                member.size = file.size - file.start
                stream, _at = cls.opened(sources[file.name], file.name, file.size)
                with stream:
                    stream.seek(file.start)
                    packed.addfile(member, stream)


class RunPackReader(BaseModel):
    """A carried conversation's archive, received for run `run_id` and CLI session `session` of `program`: extracted into
    `staging` (a fresh folder) taking only its own names, then read (`record`) and placed (`place`)."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)
    run_id: str
    session: str
    program: AgentProvider
    staging: Path
    #: The registry file name of an image a run kept (`RunMedia.path`).
    MEDIA: ClassVar[str] = r"\.media\." + MEDIA_KEY.removeprefix("^").removesuffix("$")

    def allowed(self, parts: tuple[str, ...]) -> bool:
        if len(parts) == 2 and parts[0] == RUN:
            return parts[1] in {f"{self.run_id}{suffix}" for suffix in SUFFIXES} or re.fullmatch(re.escape(self.run_id) + self.MEDIA, parts[1]) is not None
        return len(parts) > 1 and parts[0] == SESSION and self.program.carries(parts[1:], self.session)

    def extract(self, archive: WorkspaceArchive, received: Path) -> int:
        if archive.files > RUN_PACK_MAX_FILES:
            raise WorkspaceRefused("unsafe_archive", f"the conversation declares {archive.files} files: more than one move carries")
        self.staging.mkdir(mode=0o700)
        return WorkspaceArchiveReader(archive=archive, base=self.staging.parent, parts=(self.staging.name,), most=RUN_PACK_MAX_BYTES, allowed=self.allowed).extract(received)

    def record(self) -> dict:
        """The sending PC's record, as JSON: refused `unsafe_archive` when absent, unreadable or naming another session."""
        try:
            raw = reg.AgentRun.model_validate_json((self.staging / RUN / f"{self.run_id}.json").read_bytes())
        except (OSError, ValueError) as error:
            raise WorkspaceRefused("unsafe_archive", f"the conversation's record is missing or unreadable ({type(error).__name__})") from None
        if raw.run_id != self.run_id or (raw.provider_session_id or raw.run_id) != self.session:
            raise WorkspaceRefused("unsafe_archive", "the conversation's record names another run or CLI session")
        names = {f"{RUN}/{path.name}" for path in self._below(RUN)} | {
            f"{SESSION}/{path.relative_to(self.staging / SESSION).as_posix()}" for path in self._below(SESSION)
            if self.program.carries(path.relative_to(self.staging / SESSION).parts, self.session)}
        if not whole(self.program, self.run_id, names):
            raise WorkspaceRefused("unsafe_archive", "the conversation arrived without its CLI session or a stream that writes it")
        return raw.model_dump(mode="json")

    def _below(self, folder: str) -> list[Path]:
        root = self.staging / folder
        return sorted(path for path in root.rglob("*") if path.is_file()) if root.is_dir() else []

    def targets(self, session_folder: Path) -> list[tuple[Path, Path]]:
        """Each staged file with where it goes: the registry's own files beside every run's, the session's below
        `session_folder` (this PC's login folder for its CLI). The record is written apart (`MachineAgents._import`)."""
        registry = reg.agents_dir()
        placed = [(path, registry / path.name) for path in self._below(RUN) if path.name != f"{self.run_id}.json"]
        return placed + [(path, session_folder.joinpath(*path.relative_to(self.staging / SESSION).parts)) for path in self._below(SESSION)]

    @staticmethod
    def place(targets: list[tuple[Path, Path]], replace: bool) -> None:
        """Every staged file moved to its place: refused `exists` before any is moved when one is there already and
        `replace` is not set (this PC never held this conversation); the session's folders made private."""
        if not replace and (taken := next((target for _, target in targets if os.path.lexists(target)), None)) is not None:
            raise WorkspaceRefused("exists", f"{taken.name} is already on this computer: this conversation is never written over another")
        for source, target in targets:
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            source.chmod(0o600)
            os.replace(source, target)

    @staticmethod
    def keep(targets: list[tuple[Path, Path]], folder: Path) -> int:
        """Each file `place` would write over, copied whole into `folder` first (the older copy of a conversation coming
        back, never lost); how many."""
        kept = [target for _, target in targets if target.is_file()]
        for target in kept:
            destination = folder / target.parent.name / target.name
            destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            shutil.copy2(target, destination)
        return len(kept)

    def discard(self) -> None:
        shutil.rmtree(self.staging, ignore_errors=True)
