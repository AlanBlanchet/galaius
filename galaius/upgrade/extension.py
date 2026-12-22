"""The VS Code extension kept at the version of the program, without the person. Once a release is the active runtime,
the extension an editor of this computer already holds is replaced by that release's: the server this computer signed in
to offers the packaged extension (`/install/native/index.json`), taken only when its GitHub attestation names public
main's `extension` workflow and these bytes, and that build's commit holds the release commit's extension source (the
manifest's version apart: every release writes its own). No compiled file travels in a release, and a computer needs
neither the source nor a JavaScript toolchain. It is unpacked and listed as the editor itself would (`_install_vsix`),
never through the editor: a window already open keeps the extension it started with until VS Code next starts. A
computer whose editor holds no Galaius extension is left alone."""

import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import ClassVar

import httpx
from pydantic import Field

from galaius.diagnostics import extension_status
from galaius.host.file_lock import LockTimeout, exclusive
from galaius.host.private_files import PRIVATE_FILES
from galaius.upgrade.attestation import Attestation
from galaius.upgrade.native import NativeProgram
from galaius.upgrade.release import BuildIdentity, ReleaseRefused
from galaius.upgrade.source import ReleaseSource
from galaius.versioning import parse


class ExtensionAttestation(Attestation):
    """A build of public galaius main's `extension` workflow."""

    identity: ClassVar[str] = f"{Attestation.repository}/.github/workflows/extension.yml@{Attestation.ref}"


class EditorExtension(NativeProgram):
    program: str = "galaius-vscode"
    #: What the package is built from beside `folder`: the data its compile step copies in, and the recipe.
    sources: tuple[str, ...] = ("galaius/data/models.json", "galaius/data/benchmarks.json", "galaius/data/settings.json",
                                ".github/workflows/extension.yml")
    #: The extension's source: every entry the same as the release's, `MANIFEST` but for its version.
    folder: str = "clients/vscode"
    #: Where the editor keeps what it installed.
    extensions: Path = Field(default_factory=extension_status._extensions_dir)
    MANIFEST: ClassVar[str] = "package.json"
    #: The package's name, as the workflow writes it (the version is its build commit's, not a release's).
    PACKAGE: ClassVar[re.Pattern[str]] = re.compile(r"galaius-vscode-\d+\.\d+\.\d+\.vsix")

    def held(self) -> str | None:
        """The version of the extension the editor loads at its next start: the one its list names, else the latest
        folder. None: no Galaius extension in this computer's editor."""
        try:
            listed = json.loads((self.extensions / "extensions.json").read_text(encoding="utf-8"))
            named = [str(entry.get("version", "")) for entry in listed
                     if str(entry.get("identifier", {}).get("id", "")).lower() == extension_status._identifier()]
        except (OSError, ValueError, AttributeError, TypeError):
            named = []
        pattern = extension_status._dir_re()
        try:
            folders = [found[1] for child in self.extensions.iterdir() if (found := pattern.match(child.name))]
        except OSError:
            folders = []
        versions = [version for version in (named or folders) if self.order(version) is not None]
        return max(versions, key=self.order, default=None)

    @staticmethod
    def order(version: str) -> tuple[int, int, int] | None:
        try:
            return parse(version)
        except ValueError:
            return None

    def ensure(self) -> str | None:
        """Puts the active release's extension in place of an older one; what happened in a sentence (also recorded), None
        when nothing was tried: no extension in the editor, one already at this version or later, a person's own build,
        or a package this release already refused."""
        if not self.enabled or self.server is None:
            return None
        receipt = self.store.active().receipt()
        if receipt is None or receipt.build is None or receipt.source == "local":
            return None
        wanted, held = self.order(receipt.build.version), self.held()
        if wanted is None or held is None or self.order(held) >= wanted:
            return None
        PRIVATE_FILES.directory(self.cache)
        try:
            with exclusive(os.open(self.cache / "extension.lock", os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600), patience=0):
                return self.current(receipt.build)
        except LockTimeout:
            return None

    def current(self, build: BuildIdentity) -> str | None:
        source = ReleaseSource(base=f"{self.server.rstrip('/')}/install/native", kind="server")
        # What this release refused is not asked again while it runs (a check comes every few minutes).
        refused = self.cache / "refused" / self.program / f"{build.version}.{build.commit}"
        if refused.exists():
            return None
        name = ""
        try:
            with source.client() as http:
                try:
                    index = json.loads(source.fetch(http, "index.json", 64 << 10))
                except httpx.HTTPStatusError as error:
                    if error.response.status_code == 404:   # a server that serves nothing prebuilt
                        return None
                    raise
                entry = index.get("extension") if isinstance(index, dict) else None
                offered = str(entry.get("file", "")) if isinstance(entry, dict) else ""
                if self.PACKAGE.fullmatch(offered) is None:   # a server that carries no extension (yet): asked again
                    return None
                name = offered
                # The small proof first, about this name and the sha256 the server names for it, then the sources: a
                # package this computer would refuse is never fetched.
                digest = str(entry.get("sha256", "")).lower()
                built_from = ExtensionAttestation.read(source.fetch(http, f"{name}{Attestation.suffix}", 1 << 20)).verify(name, digest)
                self.check_sources(built_from, build.commit)
                package = source.fetch(http, name, 64 << 20)
            if hashlib.sha256(package).hexdigest() != digest:
                raise ReleaseRefused("the bytes the server sent are not the proven ones")
        except (ReleaseRefused, ValueError) as error:   # what was offered: refused, and remembered
            if not name:
                return None
            self.settle(refused)
            return self.say("refused", f"Extension VS Code {build.version} non installée, l'ancienne reste en place : le paquet proposé n'est pas prouvé pour cette version ({error})"[:1000])
        except (httpx.HTTPError, TypeError, AttributeError, RuntimeError, OSError, subprocess.TimeoutExpired) as error:   # the network, this computer: tried again
            return self.say("refused", f"Extension VS Code {build.version} non installée, nouvel essai à la prochaine vérification : {error}"[:1000]) if name else None
        path = self.kept(package)
        try:
            installed = extension_status._install_vsix(path, build.version, self.extensions)
        finally:
            path.unlink(missing_ok=True)
        if not installed:
            self.settle(refused)
            return self.say("failed", f"Extension VS Code {build.version} non installée, l'ancienne reste en place : son dossier n'a pas pu être écrit")
        return self.say("installed", f"Extension Galaius {build.version} installée dans VS Code. Une fenêtre déjà ouverte garde l'ancienne version "
                                     "jusqu'au prochain démarrage de VS Code.")

    def kept(self, package: bytes) -> Path:
        """The fetched package as a file of this program's own folder (written once)."""
        path = self.cache / f"{self.program}-{hashlib.sha256(package).hexdigest()[:16]}.vsix"
        if not path.is_file():
            with tempfile.NamedTemporaryFile(dir=self.cache, delete=False) as staged:
                staged.write(package)
            os.replace(staged.name, path)
        return path

    def check_sources(self, built_from: str, commit: str) -> None:
        """`built_from` holds the same sources as `commit`, and the same extension folder: entry by entry, its manifest
        compared as what it says once the version is left out (two small files fetched for that, when they differ)."""
        if built_from == commit:
            return
        super().check_sources(built_from, commit)
        trees, environment = self.cache / "trees", self.git_environment()
        ours, theirs = (self.entries(sha, trees, environment) for sha in (commit, built_from))
        differing = sorted((name for name in ours.keys() | theirs.keys() if ours.get(name) != theirs.get(name)), key=lambda name: (name == self.MANIFEST, name))
        if differing == [self.MANIFEST] and self.MANIFEST in ours and self.MANIFEST in theirs:
            blobs = (ours[self.MANIFEST], theirs[self.MANIFEST])
            self.command(("git", "-c", "transfer.fsckObjects=true", "fetch", "--quiet", "--depth", "1", "--no-tags", self.repository, *blobs), trees, environment)
            said = [json.loads(self.command(("git", "cat-file", "blob", blob), trees, environment)) for blob in blobs]
            if all(isinstance(manifest, dict) for manifest in said) and said[0] | {"version": ""} == said[1] | {"version": ""}:
                return
        if differing:
            raise ReleaseRefused(f"it was built from {built_from[:7]}, whose {self.folder}/{differing[0]} is not {commit[:7]}'s")

    def entries(self, sha: str, trees: Path, environment: dict[str, str]) -> dict[str, str]:
        """Each entry of the extension folder in commit `sha` -> its git object."""
        lines = self.command(("git", "ls-tree", f"{sha}:{self.folder}"), trees, environment).splitlines()
        return {name: described.split()[2] for described, _, name in (line.partition("\t") for line in lines)}
