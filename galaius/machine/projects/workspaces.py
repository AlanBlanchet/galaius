"""Project folders the owner puts on one of his PCs from the web, beneath an agent root: a
repository (and its submodules) cloned with the PC's OWN git credentials (its SSH agent / keys, its
credential helper) - the server never sees them and never names a command; a copy of the project's
folder on another of his PCs (`galaius.machine.projects.workspace_copy`); or an empty folder. A failure carries a
`WorkspaceFailureCode` the server words for the owner.

What a clone may do is fixed here, whatever the server asks (threat model run a0c18d82, MUST 5-7):
only repositories the owner's `clone_origins` cover - the repository AND every submodule, nested
ones included, each checked before it is fetched; only https and ssh; no hook runs (an empty hooks folder), no redirect, no password prompt, no LFS
download; SSH only to a host this PC already knows (`StrictHostKeyChecking=yes`, no agent or port
forwarding); a host resolving to a loopback / private / link-local address is refused. The clone
lands in a hidden `.<name>.partial` folder (never reachable as an agent folder) and is renamed
into place only once complete; an existing folder is never touched."""

import contextlib
import errno
import hashlib
import ipaddress
import json
import logging
import re
import os
import shutil
import socket
import stat
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import ClassVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, TypeAdapter

from galaius_core import (
    FOLDER_REPOS_MAX, PROJECTS_ROOT, WORKSPACE_COPY_MAX_BYTES, WORKSPACE_COPY_MAX_FILES, GitRemote, MachineWorkspaceJob, WorkspaceArchive, WorkspaceCreateRequest, WorkspaceFailure, WorkspacePack, WorkspacePackRequest,
    WorkspacePrepareRequest, WorkspaceRefresh, WorkspaceSpec, WorkspaceUpload,
)
from galaius.account.holdings import AccountHoldings
from galaius.host.file_lock import lock_beside
from galaius.host.kept_file import KeptFile
from galaius.host.paths import UserPaths
from galaius.host.pinned_directory import PinnedDirectory
from galaius.machine.places.levels import DEPENDENCY_FOLDERS
from galaius_core import AgentRefused
from galaius.host.private_files import PRIVATE_FILES
from galaius.machine.projects.workspace_copy import PackedFile, WorkspaceArchiveReader, WorkspaceFiles, WorkspaceTransfers
from galaius.machine.projects.workspace_git import Git, WorkspaceRefused
from galaius.machine.projects.git_state import GitFolder

logger = logging.getLogger(__name__)


def unusable(root: str) -> str:
    """Why agent root `root` is not one here: the projects folder named by what sits in its place."""
    if root == PROJECTS_ROOT:
        return f"the projects folder {UserPaths.projects()} is not a plain folder on this computer (a link, a junction or a file is there, or it holds galaius's own folders)"
    return f"{root!r} is not an agent folder on this computer"


class KeptJob(MachineWorkspaceJob):
    """A job as this PC keeps it: also, for a web clone, the sha256 of its `.git/config` once made
    (`MachineWorkspaces.refresh` runs git there only while it is unchanged). Never sent: an answer
    carries `MachineWorkspaceJob` fields only."""

    git_config: str | None = None


class WorkspaceJobs(BaseModel):
    """The project folders asked of this PC, newest first, kept beside its machine file."""

    model_config = ConfigDict(frozen=True)
    path: Path
    keep: int = 50
    _LIST: ClassVar[TypeAdapter[list[KeptJob]]] = TypeAdapter(list[KeptJob])

    def read(self) -> tuple[KeptJob, ...]:
        """The list; ValueError for one that is gone, or holds anything but a list of jobs: never read as none."""
        if (text := self._file.read_text()) is None:
            return ()
        try:
            return tuple(self._LIST.validate_json(text))
        except ValueError as error:
            raise ValueError(f"the list of projects put here from the web cannot be read ({self.path})") from error

    @property
    def _file(self) -> KeptFile:
        return KeptFile(path=self.path, without="which project folders were put here from the web is not known, so no agent starts from the web and none of them is listed",
                        again="Put the file back. Without it, projects from the web would load their own agent settings: only if none here came from the web, delete {mark} too.")

    def put(self, job: MachineWorkspaceJob) -> None:
        """Records `job`; every ready workspace is kept (it marks a folder whose own agent settings
        never load: `MachineWorkspaces.prepared`), the rest trimmed to the newest `keep`."""
        with lock_beside(self.path):
            jobs = (job, *(item for item in self.read() if item.id != job.id))
            jobs = tuple(item for index, item in enumerate(jobs) if item.state == "ready" or index < self.keep)
            self._file.write_text(json.dumps([item.model_dump(mode="json") for item in jobs], separators=(",", ":")) + "\n")

    def rehome(self, root: str, names: frozenset[str], to: str) -> int:
        """Every job that made one of `names` under agent root `root` now under `to` (its folder moved there,
        `galaius.machine.projects.relocate`); how many."""
        with lock_beside(self.path):
            jobs = self.read()
            moved = tuple(item.model_copy(update={"root": to}) if item.root == root and item.name in names else item for item in jobs)
            count = sum(1 for before, after in zip(jobs, moved, strict=True) if before is not after)
            if count:
                self._file.write_text(json.dumps([item.model_dump(mode="json") for item in moved], separators=(",", ":")) + "\n")
            return count

    def settle_interrupted(self) -> None:
        """A clone or copy still `running` from an earlier runner process ended with it."""
        for job in self.read():
            if job.state == "running":
                self.put(job.model_copy(update={"state": "failed", "code": "interrupted", "detail": "interrupted when galaius restarted on this PC; prepare it again", "finished_at": datetime.now(UTC)}))


class MachineWorkspaces(BaseModel):
    """Puts project folders beneath this PC's agent roots (`roots`: name -> folder) and lists them;
    sends one of its folders to another PC (`pack`)."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)
    roots: dict[str, Path]
    origins: tuple[str, ...]
    jobs: WorkspaceJobs
    environment: dict[str, str]
    #: The PC's working directory: where the agent roots are walked from (never through a link), and
    #: where an existing checkout is looked for besides them.
    working_directory: Path
    #: A copy's archive crossing the server under this machine's token.
    transfers: WorkspaceTransfers
    #: Makes a folder (relative to the working directory) an agent root on this PC; whether it is usable.
    register_root: Callable[[str], bool] | None = None
    #: What this PC is enrolled as on the link asking: whose a project folder made here is (`AccountHoldings.made`).
    machine_id: UUID | None = None
    #: How deep below each place an existing checkout is looked for, and how many folders at most.
    SCAN_DEPTH: ClassVar[int] = 3
    SCAN_LIMIT: ClassVar[int] = 20000
    timeout: float = 30 * 60
    #: Longest a refresh before a launch may take (`refresh`): past it the launch goes on as the folder is.
    REFRESH_SECONDS: ClassVar[float] = 20
    #: Free space a clone needs before it starts.
    disk_floor: int = 5 * 1024**3
    #: What git and ssh may do here, whatever the repository or the server says.
    GIT_OPTIONS: ClassVar[tuple[str, ...]] = (
        "-c", "protocol.allow=never", "-c", "protocol.https.allow=always", "-c", "protocol.ssh.allow=always",
        "-c", "http.followRedirects=false", "-c", "credential.interactive=false", "-c", "core.fsmonitor=false", "-c", "submodule.recurse=false",
    )
    #: How deep submodules may nest.
    SUBMODULE_DEPTH: ClassVar[int] = 5
    SSH_COMMAND: ClassVar[str] = "ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ForwardAgent=no -o ClearAllForwardings=yes -o PermitLocalCommand=no"
    #: Only one clone or received copy runs at a time on a PC, and one copy is sent at a time.
    _running: ClassVar[threading.Lock] = threading.Lock()
    _sending: ClassVar[threading.Lock] = threading.Lock()

    def prepare(self, request: WorkspacePrepareRequest) -> MachineWorkspaceJob:
        """An existing checkout of the repository on this PC, registered as an agent folder (ready at
        once); else the clone, started (answered at once, `running`); or a refusal saying why."""
        remote = request.url
        if not remote.allowed_by(self.origins):
            raise PermissionError(f"{remote.origin} is not among the repositories this PC may use; allow it on this PC's page first")
        if (found := self.found(request.url)) is not None:
            return found
        if not Git.installed(self.environment):
            raise WorkspaceRefused("git_missing", "git is not installed on this PC")
        self._public_host(remote.host)
        self._room(request.root)
        return self._started(KeptJob(id=uuid4(), root=request.root, name=request.name or remote.name, origin=remote.origin, state="running", started_at=datetime.now(UTC)),
                             self._clone, remote, request.submodules)

    def create(self, request: WorkspaceCreateRequest) -> MachineWorkspaceJob:
        """The project folder `request.name` (or the first free one of its `candidates`): empty
        (ready at once), or the copy another PC sent, started (answered at once, `running`, `done`
        of `total` bytes as it arrives)."""
        if request.copy_of is None:
            self._room(request.root, space=False)
            name = self._placed(request.root, request.name, lambda root, name: root.mkdir(name, 0o755))
            job = KeptJob(id=uuid4(), root=request.root, name=name, source="empty", state="ready", started_at=datetime.now(UTC), finished_at=datetime.now(UTC))
            self.jobs.put(job)
            return job
        self._room(request.root)
        return self._started(KeptJob(id=uuid4(), root=request.root, name=request.name, source="copy", state="running", started_at=datetime.now(UTC),
                                     done=0, total=request.copy_of.size), self._receive, request.copy_of, request.history)

    def pack(self, request: WorkspacePackRequest, folder: Path) -> WorkspacePack:
        """What copying `folder` sends (past the copy limits, the files that fit); with
        `request.transfer` also the upload of it, started in the background."""
        measure, files = WorkspaceFiles(folder=folder, environment=self.environment).pack(self.remote_of(folder))
        if request.transfer is None:
            return measure
        if request.history:   # what the copy carries, said with it (a size asked before a launch waits on none of this)
            measure = measure.model_copy(update={"repos": GitFolder(folder=folder, environment=self.environment).state().repos})
        if not self._sending.acquire(blocking=False):
            raise PermissionError("another folder is being sent from this computer; wait for it to finish")
        try:
            threading.Thread(target=self._send, args=(request.transfer, folder, files, request.history), name=f"workspace-send-{request.transfer}", daemon=True).start()
        except BaseException:
            self._sending.release()
            raise
        return measure

    def _walk(self, root: str) -> tuple[Path, tuple[str, ...]]:
        """Agent root `root` as (the folder it is walked from, its folder names below it): the working directory,
        else the home folder (the projects folder, `UserPaths.projects`). Refused when it is no agent root here."""
        folder = self.roots.get(root)
        anchor = next((base for base in (self.working_directory.resolve(), Path.home().resolve()) if folder is not None and base in folder.parents), None)
        if folder is None or anchor is None:
            raise AgentRefused("folder_closed", unusable(root))
        return anchor, folder.relative_to(anchor).parts

    @contextlib.contextmanager
    def _open(self, root: str, create: bool = False) -> Iterator[PinnedDirectory]:
        """Agent root `root`'s folder, walked from its anchor without a link or junction (`_walk`); refused typed when a
        link, a junction or a file sits on the way (`~/galaius` moved elsewhere and linked back)."""
        anchor, parts = self._walk(root)
        with contextlib.ExitStack() as stack:
            try:
                folder = stack.enter_context(PinnedDirectory.open(anchor, *parts, create=create))
            except OSError as error:
                if not isinstance(error, NotADirectoryError) and error.errno != errno.ELOOP:
                    raise
                raise AgentRefused("folder_closed", unusable(root)) from error
            yield folder

    def _room(self, root: str, space: bool = True) -> None:
        """Refused when `root` is not an agent root here, or (`space`) its disk is nearly full. The
        projects folder (`PROJECTS_ROOT`) is made by the first project put there."""
        with self._open(root, create=root == PROJECTS_ROOT):
            pass
        if space and shutil.disk_usage(self.roots[root]).free < self.disk_floor:
            raise WorkspaceRefused("disk_full", f"less than {self.disk_floor // 1024**3} GB free under {root} on this computer")

    def _placed(self, root: str, name: str, place: Callable[[PinnedDirectory, str], None]) -> str:
        """`place(root folder, candidate)` with the first of `WorkspaceSpec.candidates(name)` it can
        take, the root walked without a link or junction (`_open`); the name it
        took. `place` raises FileExistsError when the candidate is taken (`PinnedDirectory.mkdir`,
        `PinnedDirectory.move`): the next one is tried, nothing is ever replaced."""
        with self._open(root) as folder:
            for candidate in WorkspaceSpec.candidates(name):
                try:
                    place(folder, candidate)
                    if root == PROJECTS_ROOT and self.machine_id is not None:
                        AccountHoldings().made(candidate, self.machine_id)
                    return candidate
                except FileExistsError:
                    continue
        raise WorkspaceRefused("exists", f"{root}/{name} and its -2 ... -{WorkspaceSpec.TRIES} variants all exist on this computer")

    def _started(self, job: KeptJob, work: Callable[..., KeptJob], *arguments: object) -> MachineWorkspaceJob:
        """`job` recorded and `work(job, *arguments)` running on its own thread (one at a time), whose
        outcome is recorded when it ends, whatever stopped it."""
        if not self._running.acquire(blocking=False):
            raise PermissionError("another project folder is being prepared on this computer; wait for it to finish")
        def run() -> None:
            try:
                finished = work(job, *arguments)
            except WorkspaceRefused as failure:
                finished = job.model_copy(update={"state": "failed", "code": failure.refusal.reason, "detail": str(failure)[:600]})
            except (subprocess.TimeoutExpired, TimeoutError):
                finished = job.model_copy(update={"state": "failed", "code": "timeout", "detail": f"it took longer than {int(self.timeout // 60)} min and was stopped"})
            except Exception as error:  # the thread's boundary: whatever stopped it, its job says so
                logger.exception("project folder %s/%s failed", job.root, job.name)
                code = "disk_full" if getattr(error, "errno", None) == errno.ENOSPC else "failed"
                finished = job.model_copy(update={"state": "failed", "code": code, "detail": str(error)[:600] or type(error).__name__})
            finally:
                self._running.release()
            self.jobs.put(finished.model_copy(update={"finished_at": datetime.now(UTC)}))
        try:
            self.jobs.put(job)
            threading.Thread(target=run, name=f"workspace-{job.name}", daemon=True).start()
        except BaseException:
            self._running.release()
            raise
        return job

    def found(self, remote: GitRemote) -> MachineWorkspaceJob | None:
        """An existing checkout of `remote` on this PC (its `origin` remote), looked for shallow-first
        in the agent roots, then the working directory: inside an agent root it is used as is,
        elsewhere its folder becomes an agent root. Its own agent settings load (its owner's code)."""
        checkout = self._scan(remote.origin.lower())
        if checkout is None:
            return None
        base = self.working_directory.resolve() if self.working_directory is not None else None
        inside = next(((name, root) for name, root in self.roots.items() if checkout == root or root in checkout.parents), None)
        if inside is not None:
            root, path = inside[0], checkout.relative_to(inside[1]).as_posix() if checkout != inside[1] else ""
        elif base is not None and base in checkout.parents and self.register_root is not None and self.register_root(checkout.relative_to(base).as_posix()):
            root, path = checkout.relative_to(base).as_posix(), ""
        else:
            return None
        job = MachineWorkspaceJob(id=uuid4(), root=root, name=path, origin=remote.origin, state="ready", found=True, started_at=datetime.now(UTC), finished_at=datetime.now(UTC),
                                  detail=f"existing checkout found at {root}{'/' + path if path else ''}")
        self.jobs.put(job)
        return job

    _ORIGIN: ClassVar[re.Pattern[str]] = re.compile(r'\[remote "origin"\][^\[]*?^\s*url\s*=\s*(\S+)', re.MULTILINE)

    @staticmethod
    def git_dir(checkout: Path) -> Path | None:
        """The repository folder git keeps for `checkout`, shared by its worktrees: `.git` itself, or
        for a worktree / submodule (`.git` a file naming it) the common folder it points to; None when
        `checkout` is not one. Read as files: no git runs inside a repository it does not know."""
        marker = checkout / ".git"
        try:
            if marker.is_dir() and not marker.is_symlink():
                return marker
            if not marker.is_file():
                return None
            line = marker.read_text(errors="replace").strip()
            if not line.startswith("gitdir:"):
                return None
            own = (checkout / line.removeprefix("gitdir:").strip()).resolve()
            common = own / "commondir"
            return (own / common.read_text(errors="replace").strip()).resolve() if common.is_file() else own
        except OSError:
            return None

    @classmethod
    def remote_of(cls, checkout: Path) -> GitRemote | None:
        """The repository `checkout` comes from (its `origin` remote, credentials dropped), read as
        a file: no git runs inside a repository it does not know."""
        git = cls.git_dir(checkout)
        try:
            match = cls._ORIGIN.search((git / "config").read_text(errors="replace")) if git is not None else None
        except OSError:
            return None
        return GitRemote.stripped(match[1]) if match is not None else None

    @classmethod
    def origin_of(cls, checkout: Path) -> str | None:
        """`remote_of` as `host/owner/repo`, lowercased."""
        remote = cls.remote_of(checkout)
        return remote.origin.lower() if remote is not None else None

    def _scan(self, origin: str) -> Path | None:
        """The first folder, shallow-first, whose `.git/config` names `origin` as its origin remote
        (read as a file: no git runs inside a repository it does not know)."""
        places = [*self.roots.values(), *([self.working_directory] if self.working_directory is not None else [])]
        closed = AccountHoldings().closed_projects()   # another account's checkouts
        queue, seen = deque((place.resolve(), 0) for place in places if place.is_dir()), set()
        while queue and len(seen) < self.SCAN_LIMIT:
            folder, depth = queue.popleft()
            if folder in seen or AccountHoldings.within(folder, closed):
                continue
            seen.add(folder)
            if (folder / ".git").exists():
                if self.origin_of(folder) == origin:
                    return folder
                continue
            if depth >= self.SCAN_DEPTH:
                continue
            try:
                children = sorted(entry for entry in folder.iterdir() if not entry.name.startswith(".") and entry.name not in DEPENDENCY_FOLDERS and entry.is_dir() and not entry.is_symlink())
            except OSError:
                continue
            queue.extend((child, depth + 1) for child in children)
        return None

    def _allowed(self, remote: GitRemote) -> None:
        """Refuses a repository outside the owner's origins, or on a host that is not public."""
        if not remote.allowed_by(self.origins):
            raise PermissionError(f"{remote.origin} is not among the repositories this PC may clone; allow it on this PC's page first")
        self._public_host(remote.host)

    @classmethod
    def busy(cls) -> bool:
        """A project folder is being put in place or sent now (this process must not leave for a new runtime mid-way)."""
        return cls._running.locked() or cls._sending.locked()

    def prepared(self, folder: Path) -> bool:
        """Whether `folder` lies in a project folder cloned or copied here from the web (`job_at`):
        code this PC's owner did not write here, so its own agent settings (hooks, permissions) are
        never loaded there. An empty folder made from the web holds only what is written in it here."""
        return self.job_at(folder) is not None

    @staticmethod
    def _public_host(host: str) -> None:
        try:
            answers = {item[4][0] for item in socket.getaddrinfo(host, None)}
        except OSError:
            raise WorkspaceRefused("host_unreachable", f"this PC cannot reach {host} (its name does not resolve)") from None
        for answer in answers:
            address = ipaddress.ip_address(answer.split("%")[0])
            address = address.ipv4_mapped or address if isinstance(address, ipaddress.IPv6Address) else address
            if not address.is_global:
                raise WorkspaceRefused("host_unreachable", f"{host} resolves to a local or private address ({address}); only public hosts are cloned from the web")

    def _partial(self, job: MachineWorkspaceJob) -> str:
        """The hidden folder a job fills before it is renamed into place (never an agent folder)."""
        return f".{job.id}.partial"

    def _discard(self, job: MachineWorkspaceJob) -> None:
        with contextlib.suppress(OSError), self._open(job.root) as root:
            if self._partial(job) in root.names():
                root.rmtree(self._partial(job))

    def _clone(self, job: KeptJob, remote: GitRemote, submodules: bool) -> KeptJob:
        partial = self.roots[job.root] / self._partial(job)
        try:
            git = self._git(remote.host, self.timeout)
            git.run("clone", "--", remote.url, str(partial))
            skipped = self._submodules(git, partial, partial, remote) if submodules else []
            config = hashlib.sha256((partial / ".git" / "config").read_bytes()).hexdigest()
            name = self._placed(job.root, job.name, lambda root, name: root.move(partial.name, root, name))
        except BaseException:
            self._discard(job)
            raise
        detail = f"submodules not fetched (not from {remote.host}/{remote.path.split('/')[0]} nor allowed on this PC): {', '.join(skipped)}"[:600] if skipped else ""
        return job.model_copy(update={"name": name, "state": "ready", "detail": detail, "git_config": config})

    def _git(self, host: str, seconds: float, **environment: str) -> Git:
        """git as a clone or a refresh from the web runs it: no hook, no prompt, no LFS download, the
        fixed SSH options, plus `environment`."""
        hooks = UserPaths.data() / "empty-git-hooks"
        hooks.mkdir(parents=True, exist_ok=True)
        return Git(options=(*self.GIT_OPTIONS, "-c", f"core.hooksPath={hooks}"), host=host, deadline=time.monotonic() + seconds,
                   environment={**self.environment, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never", "GIT_LFS_SKIP_SMUDGE": "1", "GIT_SSH_COMMAND": self.SSH_COMMAND,
                                **environment})

    def placed(self) -> list[tuple[KeptJob, Path]]:
        """The ready project folders put here from the web (clones or copies, never one found or
        created empty), each with its top folder: code this PC's owner did not write."""
        return [(job, (self.roots[job.root] / job.name).resolve()) for job in self.jobs.read()
                if job.state == "ready" and job.source in {"clone", "copy"} and not job.found and job.root in self.roots]

    def job_at(self, folder: Path) -> tuple[KeptJob, Path] | None:
        """The ready project folder put here from the web that `folder` lies in, and its top folder
        (`placed`); None for any other folder."""
        resolved = folder.resolve()
        return next(((job, place) for job, place in self.placed() if resolved == place or place in resolved.parents), None)

    def refresh(self, folder: Path) -> WorkspaceRefresh | None:
        """Before a launch in `folder`: a clone made here from the web, fast-forwarded to its remote
        when nothing tracked in it is uncommitted (`WorkspaceRefresh`); None for any other folder.
        git runs there only while its `.git` is a plain folder with no `commondir` and the `config`
        the clone wrote (an agent that changed either could make git run a command of its choosing
        outside any fence), with `GIT_DIR` / `GIT_COMMON_DIR` pinned to it, only toward a remote the
        owner allows on a public host; submodules stay as they are."""
        found = self.job_at(folder)
        if found is None or found[0].source != "clone":
            return None
        job, checkout = found
        repository = checkout / ".git"
        try:
            if (job.git_config is None or not stat.S_ISDIR(repository.lstat().st_mode) or (repository / "commondir").exists() or (repository / "config").is_symlink()
                    or hashlib.sha256((repository / "config").read_bytes()).hexdigest() != job.git_config):
                return "dirty"
            remote = self.remote_of(checkout)
            if remote is None or not remote.allowed_by(self.origins):
                return "unreachable"
            self._public_host(remote.host)
            # git reads this repository only: no `commondir`, no `gitdir:` redirect to another config.
            git = self._git(remote.host, self.REFRESH_SECONDS, GIT_DIR=str(repository), GIT_COMMON_DIR=str(repository), GIT_WORK_TREE=str(checkout))
            if git.run("-C", str(checkout), "status", "--porcelain", "--untracked-files=no", "--ignore-submodules=all").strip():
                return "dirty"
            git.run("-C", str(checkout), "fetch", "--quiet", "--no-recurse-submodules", "origin")
        except (PermissionError, OSError, subprocess.TimeoutExpired, TimeoutError):
            return "unreachable"
        try:
            before = git.run("-C", str(checkout), "rev-parse", "HEAD").strip()
            git.run("-C", str(checkout), "merge", "--ff-only", "--quiet", "@{upstream}")
            return "current" if git.run("-C", str(checkout), "rev-parse", "HEAD").strip() == before else "updated"
        except (PermissionError, OSError, subprocess.TimeoutExpired, TimeoutError):
            return "diverged"

    def _receive(self, job: KeptJob, archive: WorkspaceArchive, history: bool = False) -> KeptJob:
        """The copy downloaded (`done` recorded part by part), its files written into the job's
        hidden partial folder through `PinnedDirectory`, then moved to the first free name: never
        over anything there, nothing left behind on a failure."""
        (anchor, root_parts), partial = self._walk(job.root), self._partial(job)
        received = UserPaths.data() / "transfers" / f"{archive.transfer}.tar.gz"
        try:
            received.parent.mkdir(parents=True, exist_ok=True)
            self.transfers.download(archive, received, lambda done: self.jobs.put(job.model_copy(update={"done": done})))
            with self._open(job.root) as root:
                root.mkdir(partial, 0o755)
            # `.galaius-carried-git/` read only from a copy asked to carry history (threat review 2026-11-17 C1).
            WorkspaceArchiveReader(archive=archive, base=anchor, parts=(*root_parts, partial),
                                   allowed=None if history else lambda parts: parts[0].casefold() != GitFolder.CARRIED).extract(received)
            # Its git history made repositories again before it is in place (`GitFolder.rebuild`): never half a checkout.
            repos = GitFolder(folder=anchor.joinpath(*root_parts, partial), environment=self.environment).rebuild() if history else ()
            name = self._placed(job.root, job.name, lambda root, name: root.move(partial, root, name))
        except BaseException:
            self._discard(job)
            raise
        finally:
            received.unlink(missing_ok=True)
        return job.model_copy(update={"name": name, "state": "ready", "done": archive.size, "detail": "", "repos": repos})

    def _send(self, transfer: UUID, folder: Path, files: list[PackedFile], history: bool = False) -> None:
        """The upload of `files` (with `history`, each repository's history on its checked-out branch too, while it
        fits the copy's limits: `GitFolder.bundles`), packed beside the runner's own data; its outcome posted to the
        server either way (a failure as its code), the packed archive removed."""
        packed = UserPaths.data() / "transfers" / f"{transfer}.send.tar.gz"
        bundles = UserPaths.data() / "transfers" / f"{transfer}.git"
        try:
            packed.parent.mkdir(parents=True, exist_ok=True)
            room = WORKSPACE_COPY_MAX_BYTES - sum(file.size for file in files)
            carried = GitFolder(folder=folder, environment=self.environment).bundles(bundles, room) \
                if history and len(files) + FOLDER_REPOS_MAX + 1 <= WORKSPACE_COPY_MAX_FILES else []
            WorkspaceFiles(folder=folder, environment=self.environment).write(files, packed, carried)
            self.transfers.upload(transfer, packed, len(files) + len(carried))
        except Exception as error:  # the thread's boundary: whatever stopped it, the server hears it
            code = error.refusal.reason if isinstance(error, WorkspaceRefused) else "disk_full" if getattr(error, "errno", None) == errno.ENOSPC else "failed"
            logger.exception("sending folder for transfer %s failed", transfer)
            try:
                self.transfers.ended(transfer, WorkspaceUpload(outcome=WorkspaceFailure(code=code, detail=str(error)[:600] or type(error).__name__)))
            except WorkspaceRefused as unreachable:
                logger.warning("the server never heard transfer %s failed: %s", transfer, unreachable)
        finally:
            packed.unlink(missing_ok=True)
            shutil.rmtree(bundles, ignore_errors=True)
            self._sending.release()

    def _submodules(self, git: "Git", folder: Path, clone: Path, parent: GitRemote, depth: int = 0) -> list[str]:
        """Fetches `folder`'s submodules, nested ones too, each only once its address (as git resolved it, relative ones
        included) is checked: one from the same host and owner as the repository cloned (`parent`), or one the owner's
        origins allow, on a public host. Any other is left unfetched, its folder empty, and named (threat review
        2026-11-17 S1: before, one such submodule failed the whole clone). The walk follows only the submodules git itself
        records in `folder` (its gitlinks), never `.gitmodules` paths, and never leaves `clone`. Returns what it left out."""
        if depth >= self.SUBMODULE_DEPTH:
            raise RuntimeError(f"submodules nest deeper than {self.SUBMODULE_DEPTH} levels; refused")
        linked = [entry.split("\t", 1)[1] for entry in git.run("-C", str(folder), "ls-files", "-z", "--stage").split("\0") if entry.startswith("160000 ")]
        if not linked:
            return []
        git.run("-C", str(folder), "submodule", "init")
        owner, skipped = (parent.host, parent.path.split("/")[0].lower()), []
        for entry in git.run("-C", str(folder), "config", "--local", "-z", "--get-regexp", r"^submodule\..*\.url$", allow=(1,)).split("\0"):
            key, _, url = entry.partition("\n")
            if not key:
                continue
            section = key.removesuffix(".url")
            try:
                remote = GitRemote(url=url)
                if (remote.host, remote.path.split("/")[0].lower()) != owner and not remote.allowed_by(self.origins):
                    raise PermissionError(f"{remote.origin} is not among the repositories this PC may clone")
                self._public_host(remote.host)
            except (ValueError, PermissionError, WorkspaceRefused) as refusal:
                logger.info("submodule %s left out: %s", section.removeprefix("submodule."), refusal)
                git.run("-C", str(folder), "config", "--local", "--remove-section", section)
                skipped.append(section.removeprefix("submodule."))
        git.run("-C", str(folder), "submodule", "update")
        for path in linked:
            nested = folder / path
            if nested.is_symlink() or not nested.resolve().is_relative_to(clone.resolve()):
                raise RuntimeError(f"submodule path {path!r} leaves the workspace; refused")
            if (nested / ".git").exists():
                skipped += self._submodules(git, nested, clone, parent, depth + 1)
        return skipped
