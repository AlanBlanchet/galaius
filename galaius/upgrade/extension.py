"""The VS Code extension kept at the version of the program, without the person. Once a release is the active runtime,
the extension an editor of this computer already holds is replaced by that release's: the server this computer signed in
to offers the packaged extension (`/install/native/index.json`), taken only when its GitHub attestation names public
main's `extension` workflow and these bytes, and the digest of its source that the workflow put inside it is the one the
release carries in its own package (`clients/vscode/scripts/source_digest.py`: the manifest's version apart, every
release writes its own). So no compiled file travels in a release, and a computer needs neither the source, nor git, nor
a JavaScript toolchain, nor any address but its server's. It is unpacked and listed as the editor itself would
(`_install_vsix`), never through the editor: a window already open keeps the extension it started with until VS Code
next starts. A computer whose editor holds no Galaius extension is left alone."""

import hashlib
import io
import json
import os
import re
import tempfile
import zipfile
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
    #: Nothing is compared through git: the package and the release each say the digest of the extension's source.
    sources: tuple[str, ...] = ()
    #: Where the editor keeps what it installed.
    extensions: Path = Field(default_factory=extension_status._extensions_dir)
    #: The package's name, as the workflow writes it (the version is its build commit's, not a release's).
    PACKAGE: ClassVar[re.Pattern[str]] = re.compile(r"galaius-vscode-\d+\.\d+\.\d+\.vsix")
    #: The digest of the extension's source: the file of the Python package a release carries it in, and the one the
    #: workflow writes into the package it attests (both `{"source": "<sha256>"}`).
    RELEASED: ClassVar[str] = "galaius/data/extension.json"
    PACKAGED: ClassVar[str] = "extension/source.json"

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

    def released(self) -> str | None:
        """The digest of the extension's source in the active release (its own package says it); None: a release from
        before it did."""
        packages = self.store.active().site_packages
        try:
            said = json.loads((packages / self.RELEASED).read_text(encoding="utf-8")).get("source") if packages is not None else None
        except (OSError, ValueError, AttributeError):
            return None
        return said if isinstance(said, str) and said else None

    def ensure(self) -> str | None:
        """Puts the active release's extension in place of an older one; what happened in a sentence (also recorded), None
        when nothing was tried: no extension in the editor, one already at this version or later, a person's own build,
        a release that does not say its extension's source, or a package this release already refused."""
        if not self.enabled or self.server is None:
            return None
        receipt = self.store.active().receipt()
        if receipt is None or receipt.build is None or receipt.source == "local":
            return None
        wanted, held, source = self.order(receipt.build.version), self.held(), self.released()
        if wanted is None or held is None or source is None or self.order(held) >= wanted:
            return None
        PRIVATE_FILES.directory(self.cache)
        try:
            with exclusive(os.open(self.cache / "extension.lock", os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600), patience=0):
                return self.current(receipt.build, source)
        except LockTimeout:
            return None

    def current(self, build: BuildIdentity, released: str) -> str | None:
        source = ReleaseSource(base=f"{self.server.rstrip('/')}/install/native", kind="server")
        # What this release refused is not asked again while it runs (a check comes every few minutes).
        refused = self.cache / "refused" / self.program / f"{build.version}.{build.commit}"
        if refused.exists():
            return None

        def not_this_release(why: object) -> str:
            """A package proven NOT to be this release's: remembered, the extension in place stays."""
            self.settle(refused)
            return self.say("refused", f"Extension VS Code {build.version} non installée, l'ancienne reste en place : le paquet proposé n'est pas "
                                       f"prouvé pour cette version ({why})"[:1000])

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
                # The small proof first, about this name and the sha256 the server names for it: a package no
                # attestation proves is never fetched.
                digest = str(entry.get("sha256", "")).lower()
                proof = ExtensionAttestation.read(source.fetch(http, f"{name}{Attestation.suffix}", 1 << 20))
                try:
                    proof.verify(name, digest)
                except ReleaseRefused as error:
                    return not_this_release(error)
                package = source.fetch(http, name, 64 << 20)
            if hashlib.sha256(package).hexdigest() != digest:
                raise OSError("the bytes the server sent are not the proven ones")
            # Proven bytes from here on: what they say of their source is the workflow's word.
            try:
                with zipfile.ZipFile(io.BytesIO(package)) as archive:
                    packaged = json.loads(archive.read(self.PACKAGED)).get("source")
            except (KeyError, ValueError, AttributeError, zipfile.BadZipFile):
                return not_this_release("it does not say which source it was built from")
            if packaged != released:
                return not_this_release("it was built from another source of the extension than this release's")
        # Anything unreadable on the way (the network, a damaged answer, this computer) proves nothing: asked again.
        except (httpx.HTTPError, ReleaseRefused, ValueError, TypeError, AttributeError, RuntimeError, OSError) as error:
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
