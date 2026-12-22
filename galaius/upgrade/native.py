"""A native program (`rust/front`; `rust/ui`'s window), compiled on this computer for the active runtime from the public
commit its signed release names, and put beside the runtime's interpreter, where its caller looks (`spawn_line.native_program`,
`galaius window`). No compiled file has to
travel in a release: git checks every object it fetches against that commit, cargo every crate against the commit's
`Cargo.lock`. Given the server this computer signed in to, a program is first taken prebuilt from it (`/install/native/`):
kept only when its GitHub attestation names public main's `native` workflow and these bytes, and that build's commit holds
the release commit's `sources`. A computer with no Rust toolchain or C linker keeps the Python path when no prebuilt checks
out, as does every system but Linux (the program is Linux's) and a computer whose C library the wheel's tag refuses."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, ClassVar

import httpx
from pydantic import BaseModel, ConfigDict

from galaius.config.place_rules import PLACE_RULES
from galaius.host.file_lock import LockTimeout, exclusive
from galaius.host.private_files import PRIVATE_FILES
from galaius.upgrade.attestation import Attestation
from galaius.upgrade.release import ReleaseRefused
from galaius.upgrade.source import ReleaseSource
from galaius.upgrade.store import RuntimeStore, Uv


class NativeProgram(BaseModel):
    model_config = ConfigDict(frozen=True)
    store: RuntimeStore
    #: Whether this computer builds it (`native_build`).
    enabled: bool = True
    repository: str = "https://github.com/AlanBlanchet/galaius.git"
    #: Compiler jobs, at the lowest priority: the computer's own work goes first.
    jobs: int = 2
    #: One fetch or build never runs longer.
    timeout_seconds: int = 900
    #: The program, its cargo package and workspace (the front by default).
    program: str = PLACE_RULES.line.native_program
    workspace: str = "rust/Cargo.toml"
    #: The paths of galaius the program is built from, its build recipe included: a prebuilt wheel counts only for a
    #: release holding the same ones.
    sources: tuple[str, ...] = ("rust/front", "rust/Cargo.toml", "rust/Cargo.lock", ".github/workflows/native.yml", "scripts/release.py")
    #: The Galaius server this computer signed in to (`UpgradeCheck.server`), None: nothing is fetched prebuilt.
    server: str | None = None
    #: The GPU window: its own workspace, compiler (`rust-toolchain.toml`) and lockfile.
    WINDOW: ClassVar[dict[str, Any]] = {"program": "galaius-window", "workspace": "rust/ui/Cargo.toml",
                                        "sources": ("rust/ui", "rust/front/maturin.txt", ".github/workflows/native.yml", "scripts/release.py")}
    WHEEL: ClassVar[re.Pattern[str]] = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*\.whl")

    @property
    def cache(self) -> Path:
        """The fetched source, the compiler's output and the commits already settled, beside the runtimes."""
        return self.store.root.parent / "native"

    @staticmethod
    def toolchain() -> Path | None:
        """cargo, from PATH or where rustup puts it (a service's PATH leaves that out); None without it or a C linker."""
        installed = Path.home() / ".cargo" / "bin" / "cargo"
        cargo = shutil.which("cargo") or (str(installed) if installed.is_file() else None)
        return Path(cargo) if cargo is not None and shutil.which("cc") is not None else None

    def path(self) -> Path:
        """Where the active runtime holds it."""
        return self.store.active().python.with_name(self.program)

    def ensure(self) -> str | None:
        """Builds what the active runtime lacks; what happened in a sentence (also recorded), None when nothing was tried.
        A commit is tried once: it holds no program, or its build failed. A fetch that failed is tried at the next check."""
        front_off = self.program == PLACE_RULES.line.native_program and os.environ.get("GALAIUS_FRONT") == "off"
        if not self.enabled or sys.platform != "linux" or front_off:
            return None
        runtime = self.store.active()
        receipt = runtime.receipt()
        # A person's own build (`local`) is theirs: nothing is added to it.
        if receipt is None or receipt.build is None or receipt.source == "local":
            return None
        commit = receipt.build.commit
        program, settled = runtime.python.with_name(self.program), self.cache / "settled" / self.program / commit
        fetches, cargo = self.server is not None and bool(self.sources), self.toolchain()
        if program.exists() or settled.exists() or (cargo is None and not fetches):
            return None
        PRIVATE_FILES.directory(self.cache)
        try:
            with exclusive(os.open(self.cache / "build.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), patience=0):
                said = self.prebuilt(commit, program) if fetches else None
                if program.exists() or cargo is None:
                    return said
                return self.build(cargo, commit, program, settled)
        except LockTimeout:
            return None

    def prebuilt(self, commit: str, program: Path) -> str | None:
        """The server's prebuilt wheel of this program installed into the active runtime, once its attestation and source
        check out; what happened in a sentence, None when the server offers none. Never settles: a release whose wheel
        the server does not carry yet is asked again at the next open."""
        started = time.monotonic()
        source = ReleaseSource(base=f"{self.server.rstrip('/')}/install/native", kind="server")
        try:
            with source.client() as http:
                try:
                    index = json.loads(source.fetch(http, "index.json", 64 << 10))
                except httpx.HTTPStatusError as error:
                    if error.response.status_code == 404:   # a server that serves no prebuilt program
                        return None
                    raise
                offered = index.get("programs", []) if isinstance(index, dict) else []
                entry = next((item for item in offered if isinstance(item, dict) and item.get("program") == self.program), None)
                name = str(entry.get("file", "")) if entry is not None else ""
                # One program's wheel never passes as another's: its distribution name is the program's.
                if not self.WHEEL.fullmatch(name) or not name.startswith(f"{self.program.replace('-', '_')}-"):
                    return None
                wheel = source.fetch(http, name, 256 << 20)
                bundle = source.fetch(http, f"{name}{Attestation.suffix}", 1 << 20)
            digest = hashlib.sha256(wheel).hexdigest()
            built_from = Attestation.read(bundle).verify(name, digest)
            self.check_sources(built_from, commit)
        except (httpx.HTTPError, ValueError, TypeError, AttributeError, ReleaseRefused, RuntimeError, OSError, subprocess.TimeoutExpired) as error:
            return self.say("refused", f"prebuilt {self.program} not taken: {error}"[:1000])
        folder = self.cache / "prebuilt"
        folder.mkdir(parents=True, exist_ok=True)
        (path := folder / name).write_bytes(wheel)
        self.store.add_native(Uv.find(), self.store.active().python, (path,))
        path.unlink(missing_ok=True)
        if not program.exists():
            return f"prebuilt {self.program} did not install (galaius upgrade log)"
        return self.say("installed", f"prebuilt {self.program} installed in {time.monotonic() - started:.0f} s: built by public main's native workflow "
                                     f"from {built_from[:7]}, the same sources as {commit[:7]}")

    def check_sources(self, built_from: str, commit: str) -> None:
        """`built_from` holds the same `sources` trees as `commit` (only commits and trees are fetched, no file content)."""
        if built_from == commit:
            return
        trees = self.cache / "trees"
        environment = self.git_environment()
        trees.mkdir(parents=True, exist_ok=True)
        if not (trees / ".git").is_dir():
            self.command(("git", "init", "--quiet"), trees, environment)
        self.command(("git", "-c", "transfer.fsckObjects=true", "fetch", "--quiet", "--depth", "1", "--filter=blob:none", "--no-tags",
                      self.repository, commit, built_from), trees, environment)
        for folder in self.sources:
            ours, theirs = (self.command(("git", "rev-parse", "--verify", "--quiet", f"{sha}:{folder}"), trees, environment) for sha in (commit, built_from))
            if ours != theirs:
                raise ReleaseRefused(f"it was built from {built_from[:7]}, whose {folder} is not {commit[:7]}'s")

    def build(self, cargo: Path, commit: str, program: Path, settled: Path) -> str | None:
        source, target, started = self.cache / "source", self.cache / "target", time.monotonic()
        try:
            self.fetch(source, commit)
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as error:
            return self.say("refused", f"native program: the source of {commit[:7]} was not fetched ({error})"[:1000])
        if not (source / self.workspace).is_file():
            self.settle(settled)
            return None
        # rustup's cargo starts the compiler found on PATH: its own folder goes first.
        environment = {**os.environ, "PATH": os.pathsep.join((str(cargo.parent), os.environ.get("PATH", os.defpath)))}
        folder = (source / self.workspace).parent
        try:
            # A workspace that names its compiler (`rust-toolchain.toml`) gets it from rustup first; without rustup, cargo's own.
            if (folder / "rust-toolchain.toml").is_file() and (rustup := cargo.with_name("rustup")).is_file():
                self.command((str(rustup), "toolchain", "install", "--profile", "minimal"), folder, environment)
            self.command(("nice", "-n", "19", str(cargo), "build", "--release", "--locked", "--jobs", str(self.jobs),
                          "--manifest-path", str(source / self.workspace), "--package", self.program,
                          "--target-dir", str(target)), folder, environment)
            staged = program.with_name(f".{program.name}-{os.getpid()}")
            shutil.copyfile(target / "release" / program.name, staged)
            staged.chmod(0o755)
            os.replace(staged, program)
        except subprocess.TimeoutExpired:
            # A build cut by its time limit says nothing about the commit (a busy computer: 2026-12-02 one ran 38 min at load
            # 25-38): the next open goes on from the compiler's kept output, never « never again ».
            return self.say("refused", f"native program of {commit[:7]}: its build passed {self.timeout_seconds // 60} min here and goes on at the next try")
        except (RuntimeError, OSError) as error:
            self.settle(settled)
            return self.say("failed", f"native program of {commit[:7]} did not build, so this computer keeps the Python path: {error}"[:2000])
        return self.say("installed", f"native program built here from {commit[:7]} in {time.monotonic() - started:.0f} s")

    def fetch(self, source: Path, commit: str) -> None:
        """`source` holding exactly `commit`'s tree. No git configuration of this computer applies (a rewritten address or a
        filter), and the checked-out commit is read back."""
        environment = self.git_environment()
        source.mkdir(parents=True, exist_ok=True)
        if not (source / ".git").is_dir():
            self.command(("git", "init", "--quiet"), source, environment)
        self.command(("git", "-c", "transfer.fsckObjects=true", "fetch", "--quiet", "--depth", "1", "--no-tags", self.repository, commit), source, environment)
        self.command(("git", "checkout", "--quiet", "--force", "--detach", commit), source, environment)
        self.command(("git", "clean", "-ffdxq"), source, environment)
        if not (head := self.command(("git", "rev-parse", "HEAD"), source, environment)).startswith(commit):
            raise RuntimeError(f"the checkout reads {head[:12]}, not {commit[:12]}")

    @staticmethod
    def git_environment() -> dict[str, str]:
        """git as the public repository alone tells it: no configuration of this computer applies (a rewritten address or a filter)."""
        return {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"}

    def command(self, arguments: tuple[str, ...], folder: Path, environment: dict[str, str]) -> str:
        done = subprocess.run(arguments, cwd=folder, env=environment, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              check=False, timeout=self.timeout_seconds)
        if done.returncode != 0:
            raise RuntimeError(f"{Path(arguments[0]).name} exited {done.returncode}: {(done.stderr or done.stdout).strip()[-1500:]}")
        return done.stdout.strip()

    @staticmethod
    def settle(settled: Path) -> None:
        settled.parent.mkdir(parents=True, exist_ok=True)
        settled.touch()

    def say(self, kind: str, text: str) -> str:
        """Recorded in the upgrade events, once per distinct text in a row (a check runs every few minutes)."""
        last = self.store.events(1)
        if not last or last[0].text != text:
            self.store.record(kind, text)
        return text
