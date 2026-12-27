"""The desktop app (`galaius-desktop`, installed once from its .deb) kept current by this program, without the person.
The server this computer signed in to offers the app's installer (`/install/desktop/index.json`); a later one than the app
in place is taken only as a prebuilt native program is: its GitHub attestation names public main's `native` workflow, this
file's name (its version) and these bytes, and that build's commit holds the signed release's `sources`. Its program then
goes into the person's own data folder, where an app that hands over to a later version finds it at its next start; the
first app cannot hand over, so a launcher of the person's own (it comes before the system's of the same name) opens the new
program instead. No password, nothing of the system changed. A program that does not start here (the first app never asked
for the system's web view library) is dropped and said once: only the site's installer, with his password, brings what it needs."""

import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path
from typing import ClassVar

import httpx
from pydantic import Field

from galaius.host.file_lock import LockTimeout, exclusive
from galaius.host.private_files import PRIVATE_FILES
from galaius.upgrade.attestation import Attestation
from galaius.upgrade.native import NativeProgram
from galaius.upgrade.release import ReleaseRefused
from galaius.upgrade.source import ReleaseSource


def data_home() -> Path:
    """The person's data folder, where the desktop reads his launchers and the app keeps its versions."""
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")


class DesktopApp(NativeProgram):
    program: str = "galaius-desktop"
    workspace: str = "rust/ui/Cargo.toml"
    #: What the app is built from: the window's sources, its packaging, and the release keys its program carries (a build
    #: made before a key was retired still trusts it).
    sources: tuple[str, ...] = (*NativeProgram.WINDOW["sources"], "scripts/desktop.py", "galaius/data/release-keys")
    data: Path = Field(default_factory=data_home)
    #: The installer's name, as `scripts/desktop.py` writes it: its version is the app's.
    INSTALLER: ClassVar[re.Pattern[str]] = re.compile(r"galaius-desktop_(\d+\.\d+\.\d+(?:\+\d{14})?)_amd64\.deb")
    #: The first app able to hand over to a later version kept in the person's folder.
    HANDS_OVER: ClassVar[str] = "0.2.0"
    PACKAGE_ENTRY: ClassVar[str] = "usr/share/applications/galaius.desktop"
    #: What the entry opens: the app's own addresses, which a browser tab hands back to it.
    SCHEME: ClassVar[str] = "x-scheme-handler/galaius="

    @property
    def versions(self) -> Path:
        """Where the app looks for a later version of itself: one folder per version."""
        return self.data / "galaius" / "desktop" / "versions"

    @property
    def launcher(self) -> Path:
        """The person's own menu entry: the desktop reads it before the system's of the same name."""
        return self.data / "applications" / "galaius.desktop"

    @staticmethod
    def order(version: str) -> tuple[tuple[int, int, int], int] | None:
        """A version as the installers name it (`0.2.0+20261220120000`), in order; None when it is not one."""
        found = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:\+(\d+))?", version.strip())
        return ((int(found[1]), int(found[2]), int(found[3])), int(found[4] or 0)) if found else None

    def packaged(self) -> str | None:
        """The version the system's package installed; None without the package."""
        try:
            asked = subprocess.run(("dpkg-query", "-W", "-f=${Version}", self.program), capture_output=True, text=True, check=False, timeout=20)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return asked.stdout.strip() or None if asked.returncode == 0 else None

    def held(self) -> str | None:
        """The latest version of the app in place: the package's, or one set up in the person's folder. None: no app here."""
        kept = [folder.name for folder in (self.versions.iterdir() if self.versions.is_dir() else ()) if (folder / self.program).is_file()]
        found = [version for version in (self.packaged(), *kept) if version]
        return max(found, key=lambda version: self.order(version) or ((0, 0, 0), 0), default=None)

    def ensure(self) -> str | None:
        """Sets up the later version the server offers; what happened in a sentence (also recorded), None when nothing was
        tried: no app here, nothing later offered, or a version already refused on this computer."""
        if not self.enabled or sys.platform != "linux" or self.server is None or (held := self.held()) is None:
            return None
        self.index_launcher()
        receipt = self.store.active().receipt()
        if receipt is None or receipt.build is None or receipt.source == "local":
            return None
        PRIVATE_FILES.directory(self.cache)
        try:
            with exclusive(os.open(self.cache / "desktop.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), patience=0):
                return self.current(receipt.build.commit, held)
        except LockTimeout:
            return None

    def current(self, commit: str, held: str) -> str | None:
        source = ReleaseSource(base=f"{self.server.rstrip('/')}/install", kind="server")
        version = ""
        try:
            with source.client() as http:
                try:
                    index = json.loads(source.fetch(http, "desktop/index.json", 64 << 10))
                except httpx.HTTPStatusError as error:
                    if error.response.status_code == 404:   # a server that carries no installer
                        return None
                    raise
                entry = index.get("linux") if isinstance(index, dict) else None
                name = str(entry.get("file", "")) if isinstance(entry, dict) else ""
                named = self.INSTALLER.fullmatch(name)
                # Never an older version than the one in place, and never one this computer already refused.
                if named is None or not (self.order(named[1]) or ((0, 0, 0), 0)) > (self.order(held) or ((0, 0, 0), 0)):
                    return None
                version = named[1]
                folder, settled = self.versions / version, self.cache / "settled" / self.program / version
                # What this release refused of that file is not asked again while it runs (a check comes every few minutes).
                refused = self.cache / "refused" / self.program / f"{version}.{commit}"
                if settled.exists() or (folder / "refused").exists() or refused.exists():
                    return None
                # The small proof first, about this name and the sha256 the server names for it, then the sources: an
                # installer this computer would refuse is never fetched.
                digest = str(entry.get("sha256", "")).lower()
                bundle = source.fetch(http, f"native/{name}{Attestation.suffix}", 1 << 20)
                built_from = Attestation.read(bundle).verify(name, digest)
                self.check_sources(built_from, commit)
                installer = source.fetch(http, f"native/{name}", 256 << 20)
            if hashlib.sha256(installer).hexdigest() != digest:
                raise ReleaseRefused("the bytes the server sent are not the proven ones")
            program, entry_text = self.unpacked(installer)
        except (ReleaseRefused, ValueError, tarfile.TarError) as error:   # what was offered: refused, and remembered
            if not version:
                return None
            self.settle(refused)
            return self.say("refused", f"desktop app {version} not taken: {error}"[:1000])
        except (httpx.HTTPError, TypeError, AttributeError, RuntimeError, OSError, subprocess.TimeoutExpired) as error:   # the network, this computer: tried again
            return self.say("refused", f"desktop app {version} not taken: {error}"[:1000]) if version else None
        folder.mkdir(parents=True, exist_ok=True)
        staged, path = folder / f".{self.program}-{os.getpid()}", folder / self.program
        staged.write_bytes(program)
        staged.chmod(0o755)
        if not self.starts(staged, version):
            shutil.rmtree(folder, ignore_errors=True)
            self.settle(settled)
            return self.say("refused", f"desktop app {version} does not start on this computer (the first app never asked for the system's web view "
                                       "library, libwebkit2gtk-4.1-0): the app in place stays, and the site's key installs the new one with what it needs")
        os.replace(staged, path)
        packaged = self.packaged()
        if packaged is None or (self.order(packaged) or ((0, 0, 0), 0)) < (self.order(self.HANDS_OVER) or ((0, 0, 0), 0)):
            self.point_launcher(entry_text, path)
        return self.say("installed", f"desktop app {version} set up in {folder} (no password): built by public main's native workflow "
                                     f"from {built_from[:7]}, the same sources as {commit[:7]}; it opens at the app's next start")

    def unpacked(self, installer: bytes) -> tuple[bytes, str]:
        """The program and the menu entry inside a .deb (an `ar` archive whose `data.tar.xz` holds both)."""
        if not installer.startswith(b"!<arch>\n"):
            raise ReleaseRefused("the installer is not a .deb")
        at, data = 8, None
        while at + 60 <= len(installer):
            header = installer[at : at + 60]
            name, size = header[:16].decode("ascii", "replace").strip().rstrip("/"), int(header[48:58])
            if name == "data.tar.xz":
                data = installer[at + 60 : at + 60 + size]
                break
            at += 60 + size + size % 2
        if data is None:
            raise ReleaseRefused("the installer holds no data")
        found: dict[str, bytes] = {}
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:xz") as archive:
            for member in archive:
                path = member.name.removeprefix("./")
                if member.isfile() and path in {f"usr/bin/{self.program}", self.PACKAGE_ENTRY} and member.size <= 256 << 20:
                    found[path] = archive.extractfile(member).read()
        if set(found) != {f"usr/bin/{self.program}", self.PACKAGE_ENTRY}:
            raise ReleaseRefused("the installer holds no program or no menu entry")
        return found[f"usr/bin/{self.program}"], found[self.PACKAGE_ENTRY].decode("utf-8")

    def starts(self, program: Path, version: str) -> bool:
        """Whether the program runs here and is the version its installer names (its libraries load before it says so)."""
        try:
            said = subprocess.run((str(program), "--version"), capture_output=True, text=True, check=False, timeout=30, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            return False
        return said.returncode == 0 and said.stdout.split()[-1:] == [version]

    def point_launcher(self, entry: str, program: Path) -> None:
        """The package's menu entry, opening `program`: written whole beside its name, then renamed."""
        quoted = str(program).replace("\\", "\\\\").replace('"', '\\"').replace("`", "\\`").replace("$", "\\$")
        lines = [f'Exec="{quoted}" %u' if line.startswith("Exec=") else line for line in entry.splitlines()]
        self.launcher.parent.mkdir(parents=True, exist_ok=True)
        staged = self.launcher.with_name(f".{self.launcher.name}-{os.getpid()}")
        staged.write_text("\n".join(lines) + "\n", encoding="utf-8")
        os.replace(staged, self.launcher)
        self.index_launcher()

    def index_launcher(self) -> None:
        """The desktop's index of the person's menu entries holds this one. His entry hides the package's of the same name, and the
        desktop reads what an entry opens in the index beside it alone: without this, `galaius://open` had no app (« No Apps Available »)."""
        index = self.launcher.parent / "mimeinfo.cache"
        if not self.launcher.is_file() or index.is_file() and self.SCHEME in index.read_text(encoding="utf-8", errors="replace"):
            return
        try:
            subprocess.run(("update-desktop-database", str(self.launcher.parent)), capture_output=True, check=False, timeout=30)
        except (OSError, subprocess.TimeoutExpired):   # a desktop without the tool reads the entries itself
            return
