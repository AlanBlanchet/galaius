"""Runtimes installed side by side, and the one pointer every long-lived process follows.

`<data>/galaius/runtimes/` (Linux `~/.local/share`, Windows `%LOCALAPPDATA%`, macOS
`~/Library/Application Support`; `GALAIUS_RUNTIMES` overrides) holds one virtual environment per
installed release and `current.json`: the ACTIVE runtime, the PREVIOUS one (where a failed start
rolls back to), the FLOOR (the newest release ever activated: nothing older is installed without an
explicit local `galaius upgrade use`) and the builds that FAILED to start (never tried again).
The pointer is replaced atomically under the store's file lock; the folder is private to this user.
A runtime the pointer names is complete: it is only named after its import probe passed."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import ClassVar, Literal

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from galaius.host.atomic_file import replace_held_open
from galaius.host.file_lock import exclusive
from galaius.host.front import front_beside, launches
from galaius.host.kept_file import KeptFile
from galaius.host.paths import UserPaths
from galaius.host.private_files import PRIVATE_FILES
from galaius.mcp.registry import _alive
from galaius.upgrade.release import BuildIdentity, ReleaseOrder
from galaius.host.windowless import console_python

#: A worker exits with this at its quiet point when the pointer names another runtime: "start the
#: active one in my place" (EX_TEMPFAIL, unused by anything else galaius exits with).
EXIT_UPGRADE = 75
#: A worker exits with this at its quiet point to be started again as it is now set up, its runtime unchanged (a supervisor older than
#: this code counts one crash, and starts it again too).
EXIT_AGAIN = 76
#: A supervisor exits with this to be started again from the active runtime by the process waiting
#: on it (Windows, where a process cannot replace itself).
EXIT_HANDOVER = 76


#: What `probe` imports from every new release before activating it. An installed computer runs its
#: own copy of this list against each release it is offered, so these modules never move: a release
#: that moves one is refused on every computer still running an older build.
PROBED_MODULES: tuple[str, ...] = ("galaius", "galaius_core", "galaius.cli.app", "galaius.cli.root", "galaius.mcp_relay", "galaius.server.shared")


class Addressed:
    """Variables a process sets for the ONE process it starts, each declared where its contract lives
    (`name`). The addressee moves them out of its environment (`take` at the CLI's start, or the first
    `get`), so nothing it starts later inherits them: an agent's shell running `galaius` is no worker,
    no waited-for child, and hands off to the active runtime like any other command."""

    names: ClassVar[list[str]] = []
    taken: ClassVar[dict[str, str]] = {}

    @classmethod
    def name(cls, variable: str) -> str:
        cls.names.append(variable)
        return variable

    @classmethod
    def take(cls) -> None:
        for name in cls.names:
            cls.get(name)

    @classmethod
    def get(cls, name: str) -> str | None:
        """What this process was handed under `name`."""
        if (value := os.environ.pop(name, None)) is not None:
            cls.taken[name] = value
        return cls.taken.get(name)


class Runtime(BaseModel):
    """One installed environment: `path` is its virtual-environment root."""

    model_config = ConfigDict(frozen=True)
    path: Path
    receipt_name: ClassVar[str] = "installation.json"

    @field_validator("path")
    @classmethod
    def _resolved(cls, path: Path) -> Path:
        """One spelling per runtime (a data folder behind a symlink still compares equal)."""
        return path.resolve()

    @classmethod
    def own(cls) -> "Runtime":
        """The environment this process runs from (a bootstrap install before any upgrade)."""
        return cls(path=Path(sys.prefix))

    @property
    def python(self) -> Path:
        """Its interpreter: a virtual environment's, else that of an interpreter folder of its own (the
        self-contained program, or the system Python a development install's environment was made from,
        which may carry only `python3`). On Windows the console `python.exe` even under pythonw: a child's
        console is hidden (`galaius.host.windowless`) and shared by what it starts, which a windowless
        child's is not."""
        candidates = (self.path / "Scripts" / "python.exe", self.path / "python.exe") if sys.platform == "win32" \
            else (self.path / "bin" / "python", self.path / "bin" / "python3")
        return next((candidate for candidate in candidates if candidate.is_file()), candidates[0])

    def command(self, arguments: tuple[str, ...]) -> list[str]:
        """`galaius <arguments>` in this runtime, isolated (`-I`): the working directory, user site
        and PYTHON* variables never shadow the installed package."""
        return [str(self.python), "-I", "-m", "galaius", *arguments]

    def usable(self) -> bool:
        return self.python.is_file()

    @property
    def site_packages(self) -> Path | None:
        """Where its packages are installed, or None: it holds none."""
        if sys.platform == "win32":
            return found if (found := self.path / "Lib" / "site-packages").is_dir() else None
        return next(self.path.glob("lib/python*/site-packages"), None)

    def receipt(self) -> "RuntimeReceipt | None":
        try:
            return RuntimeReceipt.model_validate_json((self.path / self.receipt_name).read_bytes())
        except (OSError, ValidationError):
            return None

    def order(self) -> BuildIdentity | None:
        """Its build: the store's receipt, else (this process's own install, which no store made) the
        build stamped in its wheel."""
        if (receipt := self.receipt()) is not None:
            return receipt.build
        return BuildIdentity.installed() if self.path == Runtime.own().path else None

    def label(self) -> str:
        return order.label() if (order := self.order()) is not None else self.path.name


#: Where a runtime's wheels came from: the signed-in server, GitHub releases, a person's own build.
ReleaseOrigin = Literal["server", "github", "local"]
#: What an upgrade event says happened.
EventKind = Literal["checked", "installed", "activated", "refused", "rolled_back", "failed", "restarted"]


def active_interpreter() -> str:
    """The interpreter a NEW long-lived galaius process must run: the ACTIVE runtime's, never this
    process's. A process that outlives a swap (a dispatcher, a service) would otherwise pin whatever
    build happened to start it — that is how old runtimes stayed alive after an upgrade. Falls back to
    this interpreter when there is no usable store (a checkout, a test, a broken runtime).
    """
    try:
        active = RuntimeStore.default().active()
        return str(active.python) if active.usable() else console_python()
    except (OSError, ValueError):
        return console_python()


class RuntimeReceipt(BaseModel):
    """What was installed into a runtime and from where; `identity` is its galaius wheel's sha256."""

    model_config = ConfigDict(frozen=True)
    build: BuildIdentity | None
    identity: str
    source: ReleaseOrigin
    installed_at: datetime
    packages: dict[str, str]


class Pointer(BaseModel):
    #: Fields a newer runtime adds survive this one rewriting the pointer.
    model_config = ConfigDict(frozen=True, extra="allow")
    active: Path | None = None
    previous: Path | None = None
    floor: ReleaseOrder | None = None
    failed: tuple[str, ...] = ()
    #: The active runtime is a person's local choice (`galaius upgrade use`, a pin): a newer
    #: install never takes its place by itself.
    chosen: bool = False
    generation: int = 0


class UpgradeEvent(BaseModel):
    """One line of `events.jsonl`: what the upgrade machinery did, in words a person reads."""

    model_config = ConfigDict(frozen=True)
    at: datetime
    kind: EventKind
    text: str


class LiveProcess(BaseModel):
    """A process using a runtime (`live/<pid>.json`): prune never removes what one still runs."""

    model_config = ConfigDict(frozen=True)
    pid: int
    runtime: Path
    started: float


class Uv(BaseModel):
    """The uv that installs runtimes: the one installed with this program (a dependency, in this
    interpreter's scripts folder), by absolute path, never one from PATH. Its environment carries no
    `UV_*` / `PIP_*` variable: an index, config or cache redirection never reaches an install."""

    model_config = ConfigDict(frozen=True)
    path: Path

    @classmethod
    def find(cls) -> "Uv":
        found = Path(sysconfig.get_path("scripts")) / ("uv.exe" if sys.platform == "win32" else "uv")
        if not found.is_file():
            raise FileNotFoundError(f"{found} is missing: reinstall Galaius with the line from your Galaius page")
        return cls(path=found)

    @staticmethod
    def environment() -> dict[str, str]:
        return {name: value for name, value in os.environ.items() if not name.startswith(("UV_", "PIP_", "PYTHON", "VIRTUAL_ENV", "CONDA"))}

    def run(self, *arguments: str) -> None:
        completed = subprocess.run([str(self.path), *arguments], env=self.environment(), capture_output=True, text=True, check=False)
        if completed.returncode != 0:
            raise RuntimeError(f"uv {arguments[0]} failed: {(completed.stderr or completed.stdout).strip()[-2000:]}")


class RuntimeStore(BaseModel):
    model_config = ConfigDict(frozen=True)
    root: Path

    @field_validator("root")
    @classmethod
    def _resolved(cls, root: Path) -> Path:
        return root.resolve()
    #: Runtimes kept besides the active one, for rollback and `galaius upgrade use` (owner's choice).
    keep: ClassVar[int] = 4
    #: A supervisor that replaced itself with the active runtime's and has not started after this
    #: long never will: the next launch rolls the pointer back.
    handover_seconds: ClassVar[float] = 30.0

    @classmethod
    def default(cls) -> "RuntimeStore":
        override = os.environ.get("GALAIUS_RUNTIMES")
        return cls(root=Path(override) if override else UserPaths.data() / "runtimes")

    @property
    def pointer_path(self) -> Path:
        return self.root / "current.json"

    @property
    def events_path(self) -> Path:
        return self.root / "events.jsonl"

    @property
    def check_path(self) -> Path:
        return self.root / "check.json"

    @property
    def live_path(self) -> Path:
        return self.root / "live"

    @contextmanager
    def locked(self) -> Iterator[None]:
        """The store's writer lock (`store.lock`, never replaced): pointer, installs, prune."""
        PRIVATE_FILES.directory(self.root)
        with exclusive(os.open(self.root / "store.lock", os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)):
            yield

    # ---- the pointer -------------------------------------------------------------------------

    def pointer(self) -> Pointer:
        try:
            return Pointer.model_validate_json(PRIVATE_FILES.read_text(self.pointer_path))
        except FileNotFoundError:
            return Pointer()

    def active(self) -> Runtime:
        """The runtime to start: the pointer's, else (none yet, or gone) this process's own."""
        active = self.pointer().active
        runtime = Runtime(path=active) if active is not None else None
        return runtime if runtime is not None and runtime.usable() else Runtime.own()

    def previous(self) -> Runtime | None:
        previous = self.pointer().previous
        return Runtime(path=previous) if previous is not None and Runtime(path=previous).usable() else None

    def signature(self) -> tuple[int, int] | None:
        """Cheap change detector for the pointer (mtime, size): read it again when this moves."""
        try:
            info = self.pointer_path.stat()
        except FileNotFoundError:
            return None
        return info.st_mtime_ns, info.st_size

    def _update(self, change: Callable[[Pointer], Pointer]) -> Pointer:
        with self.locked():
            current = self.pointer()
            updated = change(current).model_copy(update={"generation": current.generation + 1})
            PRIVATE_FILES.write_text(self.pointer_path, updated.model_dump_json(indent=2) + "\n")
            if updated.active is not None:
                self.follow(Runtime(path=updated.active))
            return updated

    def follow(self, runtime: Runtime) -> None:
        """Point the launcher at `runtime` when this store manages it (a link into the store): new
        launches then start on the active runtime too, and prune never strands it. Any other
        launcher (a bootstrap install's own) is left alone: its supervisor starts the active worker.
        Its native program where `Config.native_commands` asks for it and it starts, else its Python one."""
        launcher = UserPaths.launcher()
        if launcher is None or not launcher.is_symlink() or not launcher.resolve().is_relative_to(self.root) \
                or not runtime.path.is_relative_to(self.root) or not (runtime.path / "bin" / "galaius").is_file():
            return
        from galaius.config.switches import switched  # noqa: PLC0415 - the settings read the providers, whose modules read this one

        native = front_beside(runtime.python) if switched("native_commands") else None
        target = Path(native) if native is not None and launches(native) else runtime.path / "bin" / "galaius"
        if launcher.readlink() == target:
            return
        temporary = launcher.with_name(f".{launcher.name}-{os.getpid()}")
        temporary.unlink(missing_ok=True)
        temporary.symlink_to(target)
        replace_held_open(temporary, launcher)

    def activate(self, runtime: Runtime, *, explicit: bool = False) -> Pointer:
        """Point every long-lived process at `runtime`. Older than the floor only when `explicit`
        (a person's local command); the floor never goes down."""
        order = runtime.order()

        def change(current: Pointer) -> Pointer:
            if not explicit and order is not None and current.floor is not None and order < current.floor:
                raise ValueError(f"{runtime.label()} is older than {current.floor.label()}, the newest release this computer ran")
            before = current.active or Runtime.own().path
            floor = order if order is not None and (current.floor is None or current.floor < order) else current.floor
            return current.model_copy(update={"active": runtime.path, "previous": before if before != runtime.path else current.previous, "floor": floor, "chosen": explicit})

        pointer = self._update(change)
        self.record("activated", f"{runtime.label()} is now the active runtime" + (" (chosen locally)" if explicit else ""))
        return pointer

    def roll_back(self, suspect: Runtime, reason: str) -> Runtime:
        """`suspect` did not start: point back to the previous runtime (else this process's own).
        Its build is only CONDEMNED (`condemn`) once the runtime rolled back to starts: a failure
        both share is this computer's, not the release's."""
        target: list[Runtime] = []

        def change(current: Pointer) -> Pointer:
            previous = Runtime(path=current.previous) if current.previous is not None and current.previous != suspect.path else None
            back = previous if previous is not None and previous.usable() else Runtime.own()
            target.append(back)
            if current.active not in (None, suspect.path):
                return current  # someone already moved the pointer on: leave their choice
            return current.model_copy(update={"active": back.path, "previous": None})

        self._update(change)
        self.record("rolled_back", f"{suspect.label()} {reason}; back on {target[0].label()}")
        return target[0]

    def condemn(self, runtime: Runtime) -> None:
        """`runtime`'s build failed where the previous one works: never installed again here."""
        receipt = runtime.receipt()
        if receipt is None:
            return
        self._update(lambda current: current if receipt.identity in current.failed else current.model_copy(update={"failed": (*current.failed, receipt.identity)}))
        self.record("failed", f"{runtime.label()} failed to start where the previous runtime works: it will not be installed again")

    def installed(self, identity: str) -> Runtime | None:
        """A complete runtime already holding the build with this galaius wheel sha256."""
        for path in self.root.iterdir() if self.root.is_dir() else ():
            receipt = Runtime(path=path).receipt() if path.is_dir() and not path.name.startswith(".") else None
            if receipt is not None and receipt.identity == identity and Runtime(path=path).usable():
                return Runtime(path=path)
        return None

    @property
    def retired_path(self) -> Path:
        """Release keys this computer no longer trusts: their own file, which runtimes from before
        it existed never rewrite (they drop pointer fields they do not know)."""
        return self.root / "retired-keys.json"

    def retired(self) -> set[str]:
        """None on a computer that never retired one; ValueError when the file does not read or is gone: what it retired is
        never trusted again by accident."""
        text = self._retired_file.read_text()
        return set() if text is None else set(json.loads(text))

    @property
    def _retired_file(self) -> KeptFile:
        return KeptFile(path=self.retired_path, without="which release keys were retired here is not known, so nothing upgrades by itself",
                        again="Put the file back. Without it, keys retired here could be trusted again: only if that is what you want, delete {mark} too.")

    def retire(self, fingerprints: set[str]) -> None:
        """Never trust these release keys again here, whatever runtime runs later: only ever grows."""
        with self.locked():
            known = self.retired()
            if fingerprints - known:
                self._retired_file.write_text(json.dumps(sorted(known | fingerprints)) + "\n")

    def failed(self, identity: str) -> bool:
        return identity in self.pointer().failed

    # ---- installing --------------------------------------------------------------------------

    def install(self, wheels: dict[str, Path], lock: Path | None, build: BuildIdentity | None, source: ReleaseOrigin, python: str | None = None,
                native: tuple[Path, ...] = ()) -> Runtime:
        """A new runtime holding `wheels` (`galaius`, `galaius-core`), not yet active.

        Built in a private staging folder (relocatable) and renamed into place only after its import
        probe passed: a runtime under its final name is always complete. With `lock` (a signed
        release) every dependency comes from it, each checked by hash, none resolved; without (a
        person's local build) uv resolves them as `uv tool install` does."""
        PRIVATE_FILES.directory(self.root)
        uv = Uv.find()
        staging = Runtime(path=Path(tempfile.mkdtemp(prefix=".staging-", dir=self.root)))
        try:
            uv.run("venv", "--quiet", "--no-config", "--relocatable", "--allow-existing", "--python", python or str(Runtime(path=Path(sys.base_prefix)).python), str(staging.path))
            requirements = staging.path / "requirements.txt"
            pinned = "".join(f"{name} @ {path.resolve().as_uri()} --hash=sha256:{self.digest(path)}\n" for name, path in sorted(wheels.items()))
            if lock is not None:
                requirements.write_text(lock.read_text(encoding="utf-8") + pinned, encoding="utf-8")
                uv.run("pip", "install", "--quiet", "--python", str(staging.python), "--no-config", "--require-hashes", "--no-deps", "-r", str(requirements))
            else:
                overrides = staging.path / "overrides.txt"
                overrides.write_text(f"galaius-core @ {wheels['galaius-core'].resolve().as_uri()}\n", encoding="utf-8")
                uv.run("pip", "install", "--quiet", "--python", str(staging.python), "--no-config", "--overrides", str(overrides), str(wheels["galaius"]))
            packages = self.probe(staging)
            if build is not None and packages.get("galaius") != build.version:
                raise RuntimeError(f"the runtime imports galaius {packages.get('galaius')}, the release says {build.version}")
            self.add_native(uv, staging.python, native)
            receipt = RuntimeReceipt(build=build, identity=self.digest(wheels["galaius"]), source=source, installed_at=datetime.now(UTC), packages=packages)
            (staging.path / Runtime.receipt_name).write_text(receipt.model_dump_json(indent=2) + "\n", encoding="utf-8")
            runtime = Runtime(path=self.root / f"{build.version if build is not None else 'local'}-{datetime.now(UTC):%Y%m%dT%H%M%S%fZ}")
            with self.locked():
                staging.path.rename(runtime.path)
        except BaseException:
            shutil.rmtree(staging.path, ignore_errors=True)
            raise
        self.record("installed", f"installed {runtime.label()} from {source}")
        return runtime

    def add_native(self, uv: "Uv", python: Path, wheels: tuple[Path, ...]) -> None:
        """Each native wheel this computer can take, beside `python`; one it cannot (another platform, an older C
        library) is passed over and said: the runtime works without it."""
        for wheel in wheels:
            try:
                uv.run("pip", "install", "--quiet", "--python", str(python), "--no-config", "--no-deps", str(wheel))
            except RuntimeError as error:
                self.record("refused", f"{wheel.name} did not install, so this computer keeps the Python waiter: {error}"[:1000])

    @staticmethod
    def digest(path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest()

    @staticmethod
    def probe(runtime: Runtime) -> dict[str, str]:
        """Both packages, the command entry (supervisor, handoff) and the MCP relay and shared server every
        client reaches (`galaius.mcp_relay`, `galaius.server.shared`) import inside `runtime`, from `runtime`
        (never a stray path): a runtime that cannot start a command or serve its clients is never activated."""
        script = (f"import json, {', '.join(PROBED_MODULES)}; "
                  "from importlib.metadata import version; "
                  "print(json.dumps({'galaius': version('galaius'), 'galaius-core': version('galaius-core'), "
                  "'sources': [galaius.__file__, galaius_core.__file__]}))")
        output = subprocess.run([str(runtime.python), "-I", "-c", script], capture_output=True, encoding="utf-8", errors="replace",
                                check=False, env=Uv.environment())
        if output.returncode != 0:
            raise RuntimeError(f"the new runtime does not import: {output.stderr.strip()[-2000:]}")
        try:
            loaded = json.loads(output.stdout)
        except ValueError as error:
            raise RuntimeError(f"the new runtime's import probe said something unreadable: {output.stdout[:200]!r}") from error
        root = runtime.path
        if any(not Path(source).resolve().is_relative_to(root) for source in loaded.pop("sources")):
            raise RuntimeError("the new runtime imports galaius from outside itself")
        return loaded

    # ---- processes using runtimes ------------------------------------------------------------

    def register(self, runtime: Runtime, pid: int) -> None:
        """Record that process `pid` runs `runtime`; entries of processes that ended go."""
        for entry in self.live_path.glob("*.json") if self.live_path.is_dir() else ():
            if entry.stem.isdigit() and not _alive(int(entry.stem)):
                entry.unlink(missing_ok=True)
        PRIVATE_FILES.write_text(self.live_path / f"{pid}.json", LiveProcess(pid=pid, runtime=runtime.path, started=time.time()).model_dump_json())

    @staticmethod
    def command_of(pid: int) -> str | None:
        """What process `pid` was started as, its program first, as exec'd (a venv's own path, never the Python it links to): `/proc` on
        Linux, `ps` elsewhere. None when it is gone, unreadable, or the system has neither (Windows)."""
        if sys.platform == "win32":
            return None
        if sys.platform == "linux":
            try:
                return Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0", 1)[0].decode() or None
            except (OSError, UnicodeDecodeError):
                return None
        try:
            return subprocess.run(["ps", "-ww", "-o", "args=", "-p", str(pid)], capture_output=True, text=True, timeout=5).stdout.strip() or None
        except (OSError, subprocess.SubprocessError):
            return None

    def runtime_of(self, pid: int) -> Runtime | None:
        """The store's runtime whose interpreter process `pid` runs, read from its command line (`command_of`): a relay of a build that
        named no runtime in its hello. None when it runs none of the store's."""
        if (command := self.command_of(pid)) is None:
            return None
        for root in dict.fromkeys((self.root, self.root.resolve())):
            if command.startswith(prefix := f"{root}{os.sep}") and (folder := root / command[len(prefix):].split(os.sep, 1)[0]).is_dir():
                return Runtime(path=folder)
        return None

    def in_use(self) -> set[Path]:
        """Runtimes a live process runs: the ones supervisors and dispatchers registered, and on
        Linux any process whose interpreter lives in the store (older galaius that never registered)."""
        used = set()
        for entry in self.live_path.glob("*.json") if self.live_path.is_dir() else ():
            try:
                live = LiveProcess.model_validate_json(entry.read_bytes())
            except (OSError, ValidationError):
                continue
            if _alive(live.pid):
                used.add(live.runtime)
            else:
                entry.unlink(missing_ok=True)
        for command in Path("/proc").glob("[0-9]*/cmdline") if sys.platform == "linux" else ():
            try:
                interpreter = Path(command.read_bytes().split(b"\0", 1)[0].decode())
            except (OSError, UnicodeDecodeError):
                continue
            if interpreter.is_absolute() and interpreter.is_relative_to(self.root) and interpreter != self.root:
                used.add(self.root / interpreter.relative_to(self.root).parts[0])
        return used

    def runtimes(self) -> list[Runtime]:
        """Every runtime in the store (whoever installed it), newest first."""
        found = [Runtime(path=path) for path in self.root.iterdir() if path.is_dir() and not path.name.startswith(".")] if self.root.is_dir() else []
        return sorted((runtime for runtime in found if runtime.usable()), key=lambda runtime: self._age(runtime.path), reverse=True)

    def prune(self, dry_run: bool = False) -> list[Path]:
        """Remove runtimes nothing needs: the active one, the `keep` newest others (the previous one
        among them) and any a live process runs stay. Leftovers of an interrupted install or prune
        go too (`.staging-*` / `.download-*` older than a day, `.trash-*`). A folder that cannot go
        now (in use on Windows) stays for the next prune."""
        removed = []
        with self.locked():
            pointer = self.pointer()
            others = [runtime.path for runtime in self.runtimes() if runtime.path != pointer.active]
            kept = {pointer.active, pointer.previous, *others[: self.keep], *self.in_use()}
            leftovers = [*self.root.glob(".trash-*"), *(path for pattern in (".staging-*", ".download-*") for path in self.root.glob(pattern) if time.time() - self._age(path) > 86400)]
            for path in [path for path in others if path not in kept] + leftovers:
                if not dry_run:
                    try:
                        trash = path if path.name.startswith(".trash-") else path.rename(path.with_name(f".trash-{path.name}"))
                        shutil.rmtree(trash)
                    except OSError:
                        continue
                removed.append(path)
        return removed

    # ---- a supervisor replacing itself ---------------------------------------------------------

    @property
    def handover_path(self) -> Path:
        return self.root / "handover.json"

    def hand_over(self, target: Runtime) -> None:
        """A supervisor is about to become `target`'s: remembered until that one starts (`handed`)."""
        PRIVATE_FILES.write_text(self.handover_path, json.dumps({"target": str(target.path), "at": time.time()}) + "\n")

    def handed(self) -> None:
        self.handover_path.unlink(missing_ok=True)

    def arrived(self) -> bool:
        """This supervisor is the one a handover started: it did start (marker cleared)."""
        try:
            target = Path(json.loads(self.handover_path.read_text(encoding="utf-8"))["target"])
        except (OSError, ValueError, KeyError):
            return False
        if Runtime(path=target).path != Runtime.own().path:
            return False
        self.handed()
        return True

    def failed_handover(self) -> Runtime | None:
        """A supervisor replaced itself with the active runtime's and that one never started: roll
        back (the next launch runs the runtime before it). None when no handover failed."""
        try:
            marker = json.loads(self.handover_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if time.time() - float(marker.get("at", 0)) < self.handover_seconds:
            return None
        self.handed()
        target = Runtime(path=Path(marker["target"]))
        if self.pointer().active != target.path:
            return None
        back = self.roll_back(target, "did not start as a supervisor")
        self.condemn(target)
        return back

    @staticmethod
    def _age(path: Path) -> float:
        try:
            return path.stat().st_mtime
        except OSError:
            return 0.0

    # ---- what happened, and when to look again -----------------------------------------------

    def record(self, kind: EventKind, text: str) -> None:
        PRIVATE_FILES.directory(self.root)
        with open(self.events_path, "a", encoding="utf-8") as stream:
            stream.write(UpgradeEvent(at=datetime.now(UTC), kind=kind, text=text).model_dump_json() + "\n")

    def events(self, limit: int = 20) -> list[UpgradeEvent]:
        try:
            lines = self.events_path.read_text(encoding="utf-8").splitlines()[-limit:]
        except FileNotFoundError:
            return []
        events = []
        for line in lines:
            try:
                events.append(UpgradeEvent.model_validate_json(line))
            except ValidationError:
                continue  # a line cut short by a crash mid-write
        return events

    def next_check(self) -> float:
        try:
            return float(json.loads(self.check_path.read_text(encoding="utf-8"))["next_at"])
        except (OSError, ValueError, KeyError, TypeError):
            return 0.0

    def schedule(self, seconds: float) -> None:
        PRIVATE_FILES.write_text(self.check_path, json.dumps({"next_at": time.time() + seconds}) + "\n")

    def check_releases(self, checker: subprocess.Popen | None, claim_seconds: float) -> subprocess.Popen | None:
        """Start `galaius upgrade check` from the active runtime when one is due (the newest code
        fetches, verifies and installs; the caller only watches the pointer), claiming the next
        `claim_seconds` first. Its output goes to `check.log`, never to a client's terminal."""
        if checker is not None and checker.poll() is None:
            return checker
        if time.time() < self.next_check():
            return None
        self.schedule(claim_seconds)
        with open(self.root / "check.log", "ab") as log:
            return subprocess.Popen(self.active().command(("upgrade", "check", "--background")), stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                    env={**os.environ, "GALAIUS_RUNTIMES": str(self.root)})

    def request_check(self, min_gap: float = 60.0) -> bool:
        """Ask for a release check now (a server just restarted), at most once per `min_gap`."""
        now = time.time()
        try:
            last = self.check_path.stat().st_mtime
        except FileNotFoundError:
            last = 0.0
        if now - last < min_gap:
            return False
        self.schedule(0)
        return True
