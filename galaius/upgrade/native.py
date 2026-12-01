"""A native program (`rust/front`; `rust/ui`'s window), compiled on this computer for the active runtime from the public
commit its signed release names, and put beside the runtime's interpreter, where its caller looks (`spawn_line.native_program`,
`galaius window`). No compiled file has to
travel in a release: git checks every object it fetches against that commit, cargo every crate against the commit's
`Cargo.lock`. A computer with no Rust toolchain or C linker, and every system but Linux (the program is Linux's), keeps
the Python path, as it does after a build that fails."""

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import ClassVar

from pydantic import BaseModel, ConfigDict

from galaius.config.place_rules import PLACE_RULES
from galaius.host.file_lock import LockTimeout, exclusive
from galaius.host.private_files import PRIVATE_FILES
from galaius.upgrade.store import RuntimeStore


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
    #: The GPU window: its own workspace, compiler (`rust-toolchain.toml`) and lockfile.
    WINDOW: ClassVar[dict[str, str]] = {"program": "galaius-window", "workspace": "rust/ui/Cargo.toml"}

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
        if program.exists() or settled.exists() or (cargo := self.toolchain()) is None:
            return None
        PRIVATE_FILES.directory(self.cache)
        try:
            with exclusive(os.open(self.cache / "build.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), patience=0):
                return self.build(cargo, commit, program, settled)
        except LockTimeout:
            return None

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
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as error:
            self.settle(settled)
            return self.say("failed", f"native program of {commit[:7]} did not build, so this computer keeps the Python path: {error}"[:2000])
        return self.say("installed", f"native program built here from {commit[:7]} in {time.monotonic() - started:.0f} s")

    def fetch(self, source: Path, commit: str) -> None:
        """`source` holding exactly `commit`'s tree. No git configuration of this computer applies (a rewritten address or a
        filter), and the checked-out commit is read back."""
        environment = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"}
        source.mkdir(parents=True, exist_ok=True)
        if not (source / ".git").is_dir():
            self.command(("git", "init", "--quiet"), source, environment)
        self.command(("git", "-c", "transfer.fsckObjects=true", "fetch", "--quiet", "--depth", "1", "--no-tags", self.repository, commit), source, environment)
        self.command(("git", "checkout", "--quiet", "--force", "--detach", commit), source, environment)
        self.command(("git", "clean", "-ffdxq"), source, environment)
        if not (head := self.command(("git", "rev-parse", "HEAD"), source, environment)).startswith(commit):
            raise RuntimeError(f"the checkout reads {head[:12]}, not {commit[:12]}")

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
