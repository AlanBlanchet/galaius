"""Files and folders of this PC sent where a gateway tool says (`GatewayTool.sends`: a Google Drive folder): the agent names a
path, this process reads it, the agent never carries a byte.

Batch after batch, the server is told each file's path, size and SHA-256 and answers where it stands; the bytes it asks for
are put at the address it gives (the provider's own one-upload address, or the server's file relay), then the same batch is
asked again until every file is there or refused. Nothing is put twice, so a lost answer, a server switching or the same
call made again only goes on (`SECONDS` ends one call with what is left named)."""

import hashlib
import json
import os
import stat
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO, ClassVar

import httpx
from galaius_core import CREDENTIAL_STORES
from pydantic import BaseModel, ConfigDict, Field

from galaius.account.caller import Caller
from galaius.agents.catalog.connection import CatalogConnectionError
from galaius.agents.tool_gateway import FILE_READERS, GatewayCallFailed, GatewayTool, ToolGateway
from galaius.host.pinned_directory import PinnedDirectory
from galaius.media.files import READ_LEVELS, _reachable, asking

PART = 1024 * 1024


class SentTree(BaseModel):
    """What an agent asked to send: a file, or a folder with everything in it (kept under the folder's own name)."""

    model_config = ConfigDict(frozen=True)

    #: The folder holding it: every path below is relative to it.
    base: Path
    files: tuple[str, ...]
    #: Folders with nothing in them, made all the same.
    empty: tuple[str, ...] = ()
    #: What is not sent, and why.
    skipped: tuple[str, ...] = ()

    @classmethod
    def named(cls, path: str) -> "SentTree":
        """What `path` (relative to the caller's working folder, or absolute) holds, where the caller's run may read it: its
        fence's levels; with no fence, its working folder, or anywhere for a run that reads files itself. A link and a
        credential store are never sent. ValueError / PermissionError: why not."""
        caller, run = Caller.current(), asking()
        home = caller.cwd.resolve()
        found = Path(os.path.normpath(home / Path(path).expanduser())).resolve()
        if any(CREDENTIAL_STORES.secret(part) for part in found.parts):
            raise PermissionError(f"{path}: a credential store is never sent")
        if run is not None and run.fence is None and run.served_tools is not None and not FILE_READERS & set(run.served_tools) and not found.is_relative_to(home):
            raise PermissionError(f"{path}: this run sends only what is in its working folder")

        def readable(target: Path) -> bool:
            if run is None or run.fence is None:
                return True
            try:
                _reachable(run.fence, target, READ_LEVELS, "read")
            except PermissionError:
                return False
            return True

        if not found.exists():
            raise ValueError(f"{path}: no such file or folder on this computer")
        if not readable(found):
            raise PermissionError(f"{path}: this run may not read there")
        if found.is_file():
            return cls(base=found.parent, files=(found.name,))
        if not found.is_dir() or found.parent == found:
            raise ValueError(f"{path} is not a file nor a folder")
        files, empty, skipped = [], [], []
        for folder, folders, names in os.walk(found):
            here = Path(folder)
            kept = []
            for name in sorted((*folders, *names)):
                target = here / name
                said = target.relative_to(found.parent).as_posix()
                if target.is_symlink():
                    skipped.append(f"{said}: a link")
                elif CREDENTIAL_STORES.secret(name):
                    skipped.append(f"{said}: a credential store")
                elif not readable(target):
                    skipped.append(f"{said}: not readable by this run")
                elif target.is_dir():
                    kept.append(name)
                elif target.is_file():
                    files.append(said)
                else:
                    skipped.append(f"{said}: not a plain file")
            folders[:] = kept
            if not folders and not names:
                empty.append(here.relative_to(found.parent).as_posix())
        return cls(base=found.parent, files=tuple(files), empty=tuple(empty), skipped=tuple(skipped))

    @contextmanager
    def opened(self, path: str) -> Iterator[BinaryIO]:
        """File `path` open to read, every folder on the way and the file reached without a link."""
        *folders, name = PurePosixPath(path).parts
        with PinnedDirectory.open(self.base, *folders) as folder, os.fdopen(folder.file(name, os.O_RDONLY | PinnedDirectory.NONBLOCK), "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise ValueError(f"{path} is not a plain file")
            yield handle

    def file(self, path: str) -> "SentFile":
        with self.opened(path) as handle:
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
            info = os.fstat(handle.fileno())
        return SentFile(path=path, size=info.st_size, sha256=digest, modified=datetime.fromtimestamp(info.st_mtime, UTC).isoformat())


class SentFile(BaseModel):
    """One file as the server is told it; `id`: what the provider named it once its bytes were put."""

    path: str
    size: int
    sha256: str
    modified: str
    id: str | None = None


class SendingReport(BaseModel):
    """What the agent reads."""

    there: int = 0
    #: Each file's place, up to `LISTED` of them.
    files: list[dict[str, str]] = Field(default_factory=list)
    refused: list[str] = Field(default_factory=list)
    skipped: list[str] = Field(default_factory=list)
    #: Files this call did not reach: the same call again goes on.
    left: int = 0
    LISTED: ClassVar[int] = 200

    def text(self) -> str:
        said = f"{self.there} there, {len(self.refused)} refused, {len(self.skipped)} skipped, {self.left} left" + (": call again with the same arguments to go on" if self.left else "")
        return json.dumps({"result": said, **self.model_dump(exclude_defaults=True, exclude={"files"}), "files": self.files[:self.LISTED]}, ensure_ascii=False)


class FileSending(BaseModel):
    """One call of a tool that sends: `tree` given to `tool` in batches, as the run and role calling."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    gateway: ToolGateway
    tool: GatewayTool
    arguments: dict[str, Any]
    role: str | None = None
    run_id: str | None = None
    tree: SentTree

    #: Files and bytes of names one batch carries (the server reads at most 64 KB), files put at once.
    BATCH: ClassVar[int] = 40
    BATCH_BYTES: ClassVar[int] = 40 * 1024
    PARALLEL: ClassVar[int] = 4
    #: Seconds after which no new batch starts.
    SECONDS: ClassVar[float] = 900.0
    #: Times in a row one batch is asked with nothing moving, and the seconds between two when the server or the provider does not answer.
    ROUNDS: ClassVar[int] = 8
    WAIT: ClassVar[float] = 15.0

    @classmethod
    def sent(cls, gateway: ToolGateway, tool: GatewayTool, arguments: dict[str, Any], role: str | None, run_id: str | None) -> str:
        """`ServedGateway`'s `sender`."""
        return cls(gateway=gateway, tool=tool, arguments=arguments, role=role, run_id=run_id, tree=SentTree.named(str(arguments[tool.sends]))).run()

    def batches(self) -> Iterator[list[str]]:
        batch, weight = [], 0
        for path in self.tree.files:
            cost = len(json.dumps(path)) + 300
            if batch and (len(batch) == self.BATCH or weight + cost > self.BATCH_BYTES):
                yield batch
                batch, weight = [], 0
            batch.append(path)
            weight += cost
        if batch:
            yield batch

    def _ask(self, files: list[SentFile], folders: tuple[str, ...] = ()) -> list[dict[str, Any]]:
        """One exchange, asked again while the server switches, is busy or cannot be reached: a batch puts nothing twice."""
        named = {key: value for key, value in self.arguments.items() if key != self.tool.sends}
        body = {**named, "sending": {"files": [file.model_dump(exclude_none=True) for file in files], "folders": folders}}
        for attempt in range(self.ROUNDS):
            try:
                text = self.gateway.call(self.tool.name, body, role=self.role, run_id=self.run_id, budget=self.tool.timeout)
                return json.loads(text[text.index("{"):])["files"]
            except GatewayCallFailed as error:
                if not error.passing or attempt == self.ROUNDS - 1:
                    raise
                time.sleep(self.WAIT)
        return []

    def run(self) -> str:
        report, ends = SendingReport(skipped=list(self.tree.skipped)), time.monotonic() + self.SECONDS
        for start in range(0, len(self.tree.empty), 100):
            self._ask([], self.tree.empty[start:start + 100])
        with ThreadPoolExecutor(self.PARALLEL) as pool:
            for batch in self.batches():
                if time.monotonic() > ends:
                    report.left += len(batch)
                else:
                    self._batch(list(pool.map(self.tree.file, batch)), report, pool)
        return report.text()

    def _batch(self, files: list[SentFile], report: SendingReport, pool: ThreadPoolExecutor) -> None:
        waiting, notes, still = {file.path: file for file in files}, {}, 0
        while waiting and still < self.ROUNDS:
            before = {path: file.id for path, file in waiting.items()}
            answers = self._ask(list(waiting.values()))
            asked = [answer for answer in answers if answer["state"] == "put"]
            for answer in answers:
                path, note = answer["path"], answer.get("note")
                if answer["state"] == "there":
                    del waiting[path]
                    report.there += 1
                    report.files.append({"path": path, "url": answer.get("url") or "", **({"note": said} if (said := note or notes.get(path)) else {})})
                elif answer["state"] == "refused":
                    del waiting[path]
                    report.refused.append(f"{path}: {note}")
                elif answer["state"] == "put" and note:
                    notes[path] = note
            for path, (put, why) in zip([answer["path"] for answer in asked], pool.map(lambda answer: self._put(waiting[answer["path"]], answer["url"]), asked), strict=True):
                if why is not None:
                    notes[path] = why
                waiting[path].id = put
            # A file put in the relay shows only in the next answer: a round that asked for one counts as still until it does.
            moved = {path: file.id for path, file in waiting.items()} != before
            still = 0 if moved else still + 1
            if not moved and not asked:
                time.sleep(min(self.WAIT, 2.0 ** still))
        report.refused += [f"{path}: {notes.get(path, 'the provider did not answer')}" for path in waiting]

    def _put(self, file: SentFile, url: str) -> tuple[str | None, str | None]:
        """(the id the provider gave, why it was not put). The server's token goes to the server alone."""
        try:
            with self.tree.opened(file.path) as handle:
                if url.startswith("/"):
                    with self.gateway.connection.connect() as client:
                        answer = client.put(url, content=self._parts(handle, 0, file.size), headers={"content-length": str(file.size)}, timeout=httpx.Timeout(60.0, read=300.0))
                    return None, None if answer.status_code == 204 else f"the server did not take it (HTTP {answer.status_code})"
                if not url.startswith("https://"):
                    return None, "the address given is not a safe one"
                return self._upload(handle, file.size, url)
        except (OSError, ValueError, httpx.HTTPError, CatalogConnectionError) as error:
            return None, f"{type(error).__name__}: {error}"[:200]

    @staticmethod
    def _parts(handle: BinaryIO, offset: int, size: int) -> Iterator[bytes]:
        handle.seek(offset)
        while offset < size and (part := handle.read(min(PART, size - offset))):
            yield part
            offset += len(part)

    def _upload(self, handle: BinaryIO, size: int, url: str) -> tuple[str | None, str | None]:
        """The resumable upload at `url`: put from where the provider says it stands, again after a cut."""
        offset, why = 0, "the connection was cut"
        with httpx.Client(follow_redirects=False, trust_env=False, timeout=httpx.Timeout(60.0, read=300.0)) as client:
            for attempt in range(6):
                for headers, content in (({"content-length": str(size - offset), **({"content-range": f"bytes {offset}-{size - 1}/{size}"} if size else {})}, self._parts(handle, offset, size)),
                                         ({"content-length": "0", "content-range": f"bytes */{size}"}, b"")):
                    try:
                        answer = client.put(url, content=content, headers=headers)
                    except httpx.TransportError as error:
                        why = f"the connection was cut ({type(error).__name__})"
                        continue
                    if answer.status_code in (200, 201):
                        return answer.json().get("id"), None
                    if answer.status_code == 308:
                        offset = int(answer.headers["range"].rsplit("-", 1)[1]) + 1 if "range" in answer.headers else 0
                        break
                    why = f"the provider refused it (HTTP {answer.status_code})"
                    if answer.status_code < 500 and answer.status_code not in (408, 429):
                        return None, why
                time.sleep(min(self.WAIT, 2.0 ** attempt))
        return None, why
