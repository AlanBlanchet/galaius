"""The VS Code extension follows the program: once a release is active, the editor's older extension is replaced by that
release's, taken only when its GitHub attestation names public main's `extension` workflow and these bytes and the source
digest inside the package is the one the release carries (so with no git, no source and no other address than its
server's). It lands as the editor would have installed it: its folder, its manifest saying the release's version, the
editor's own list pointing at it. Anything else is said and the extension in place stays."""

import hashlib
import io
import json
import subprocess
import sys
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from galaius.upgrade.attestation import Attestation, AttestationRefused
from galaius.upgrade.extension import EditorExtension, ExtensionAttestation
from galaius.upgrade.release import BuildIdentity
from galaius.upgrade.source import ReleaseSource
from galaius.upgrade.store import Runtime, RuntimeReceipt, RuntimeStore

HELD, RELEASED = "0.69.0", "0.70.4"
FOLDER = "alanblanchet.galaius-{}"
#: The editor's list entry of the extension in place, as VS Code writes it on each system (`{}`: the folder's name).
LISTED = {
    "linux": {"$mid": 1, "path": "/data/editor/extensions/{}", "scheme": "file"},
    "windows": {"$mid": 1, "fsPath": "d:\\editor\\extensions\\{}", "_sep": 1,
                "external": "file:///d%3A/editor/extensions/{}", "path": "/d:/editor/extensions/{}", "scheme": "file"},
}


SOURCE = "a" * 64


def package(version: str, body: str = "the release's code", source: str | None = SOURCE) -> bytes:
    """A packaged extension, as the workflow builds it from a commit whose manifest says `version`: it says inside the
    digest of the source it was built from (`source` None: a package that does not)."""
    content = io.BytesIO()
    with zipfile.ZipFile(content, "w") as archive:
        archive.writestr("extension/package.json", json.dumps({"name": "galaius", "publisher": "AlanBlanchet", "version": version}))
        archive.writestr("extension/out/extension.js", body)
        if source is not None:
            archive.writestr(EditorExtension.PACKAGED, json.dumps({"source": source}))
        archive.writestr("[Content_Types].xml", "<Types/>")
    return content.getvalue()


def editor(extensions: Path, system: str | None = "linux", version: str = HELD) -> None:
    """An editor holding the extension at `version`; `system`: whose shape its list entry has (None: an editor keeping no list)."""
    folder = extensions / FOLDER.format(version)
    (folder / "out").mkdir(parents=True)
    (folder / "package.json").write_text(json.dumps({"name": "galaius", "publisher": "AlanBlanchet", "version": version}))
    (folder / "out/extension.js").write_text("the old code")
    if system is not None:
        location = {key: value.format(folder.name) if isinstance(value, str) else value for key, value in LISTED[system].items()}
        other = {"identifier": {"id": "someone.else"}, "version": "1.0.0", "relativeLocation": "someone.else-1.0.0"}
        entry = {"identifier": {"id": "alanblanchet.galaius"}, "version": version, "location": location, "relativeLocation": folder.name,
                 "metadata": {"installedTimestamp": 1797894432495, "pinned": True, "source": "vsix"}}
        (extensions / "extensions.json").write_text(json.dumps([other, entry]))


@pytest.fixture
def pc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A computer signed in to a server that offers the packaged extension (`body`), running the release `updated` sets;
    `attested`: whether the attestation proves the offered bytes. It has no git and starts no program at all."""
    store = RuntimeStore(root=tmp_path / "data/runtimes")
    store.root.mkdir(parents=True, mode=0o700)
    extensions = tmp_path / "home/.vscode/extensions"
    extensions.mkdir(parents=True)
    state = {"attested": True, "asked": [], "name": "galaius-vscode-0.70.3.vsix", "body": package("0.70.3"), "offers": True, "answers": {}}

    def answer(request: httpx.Request) -> httpx.Response:
        asked = request.url.path.removeprefix("/install/native/")
        state["asked"].append(asked)
        body = state["body"]
        index = {"programs": []} | ({"extension": {"file": state["name"], "sha256": hashlib.sha256(body).hexdigest(), "size": len(body)}} if state["offers"] else {})
        files = {"index.json": json.dumps(index).encode(), state["name"]: body, f"{state['name']}.sigstore.jsonl": b"{}"} | state["answers"]
        return httpx.Response(200, content=files[asked]) if asked in files else httpx.Response(404)

    def verify(self, file: str, digest: str) -> str:
        assert self.identity.endswith("/.github/workflows/extension.yml@refs/heads/main")
        if not state["attested"] or (file, digest) != (state["name"], hashlib.sha256(state["body"]).hexdigest()):
            raise AttestationRefused("the statement is not about this file with these bytes")
        return "0" * 40

    def no_program(*arguments, **options):
        raise FileNotFoundError(f"this computer has no git and runs nothing: {arguments}")

    monkeypatch.setattr(ReleaseSource, "client", lambda self: httpx.Client(transport=httpx.MockTransport(answer)))
    monkeypatch.setattr(Attestation, "verify", verify)
    monkeypatch.setattr(subprocess, "run", no_program)
    monkeypatch.setattr(subprocess, "Popen", no_program)
    monkeypatch.setenv("PATH", str(tmp_path / "no-programs"))
    return tmp_path, store, EditorExtension(store=store, server="http://127.0.0.1:8817", extensions=extensions), state


def updated(tmp_path: Path, store: RuntimeStore, state: dict, origin: str = "server", source: str | None = SOURCE) -> None:
    """The program just updated to `RELEASED`, whose own package says the digest of its extension's source (`source`
    None: a release from before it did)."""
    path = store.root / f"{RELEASED}-test"
    interpreter = Runtime(path=path).python      # where this system keeps a runtime's interpreter
    interpreter.parent.mkdir(parents=True)
    interpreter.touch(mode=0o755)
    packages = path / "Lib/site-packages" if sys.platform == "win32" else path / "lib/python3.12/site-packages"
    kept = packages / EditorExtension.RELEASED
    kept.parent.mkdir(parents=True)
    if source is not None:
        kept.write_text(json.dumps({"source": source}) + "\n")
    at = datetime(2026, 12, 22, tzinfo=UTC)
    receipt = RuntimeReceipt(build=BuildIdentity(version=RELEASED, released_at=at, commit="c" * 40), identity="0" * 64, source=origin, installed_at=at, packages={})
    (path / Runtime.receipt_name).write_text(receipt.model_dump_json())
    store.activate(Runtime(path=path))


def loaded(extensions: Path) -> tuple[str, str]:
    """What the editor loads at its next start: the version its list names (its latest folder without a list) and that
    folder's own manifest version."""
    registry = extensions / "extensions.json"
    if registry.is_file():
        (entry,) = [entry for entry in json.loads(registry.read_text()) if entry["identifier"]["id"] == "alanblanchet.galaius"]
        folder = extensions / entry["relativeLocation"]
        assert all(folder.name in value for value in entry["location"].values() if isinstance(value, str) and "extensions" in value)
        return entry["version"], json.loads((folder / "package.json").read_text())["version"]
    folder = max(extensions.glob("alanblanchet.galaius-*"), key=lambda path: [int(part) for part in path.name.rsplit("-", 1)[1].split(".")])
    return folder.name.rsplit("-", 1)[1], json.loads((folder / "package.json").read_text())["version"]


@pytest.mark.parametrize("system", ["linux", "windows", None])
def test_after_an_update_the_extension_in_the_editor_is_the_programs_version(pc, system: str | None) -> None:
    tmp_path, store, extension, state = pc
    editor(extension.extensions, system)
    updated(tmp_path, store, state)
    said = extension.ensure()
    assert loaded(extension.extensions) == (RELEASED, RELEASED), said
    assert (extension.extensions / FOLDER.format(RELEASED) / "out/extension.js").read_text() == "the release's code"
    # In plain French, and saying what an open window keeps.
    assert said == f"Extension Galaius {RELEASED} installée dans VS Code. Une fenêtre déjà ouverte garde l'ancienne version jusqu'au prochain démarrage de VS Code."
    assert store.events(1)[0].kind == "installed"
    # An open window still loads files of the old folder: it stays, marked for the editor to delete at its own next start
    # (which it does only for a folder whose manifest carries its install stamp: the new one has it, for the next update).
    assert set(json.loads((extension.extensions / FOLDER.format(RELEASED) / "package.json").read_text())["__metadata"]) == {"installedTimestamp", "targetPlatform", "size"}
    assert (extension.extensions / FOLDER.format(HELD) / "out/extension.js").read_text() == "the old code"
    assert json.loads((extension.extensions / ".obsolete").read_text()) == {FOLDER.format(HELD): True}
    if system is not None:
        listed = json.loads((extension.extensions / "extensions.json").read_text())
        assert [entry["identifier"]["id"] for entry in listed] == ["someone.else", "alanblanchet.galaius"]
        assert listed[1]["metadata"] == {"installedTimestamp": 1797894432495, "pinned": True, "source": "vsix"}
    # Done: the next check asks nothing.
    state["asked"].clear()
    assert extension.ensure() is None and state["asked"] == []


def test_a_version_the_editor_had_marked_for_deletion_is_kept_once_it_is_the_one_in_use(pc) -> None:
    tmp_path, store, extension, state = pc
    editor(extension.extensions)
    (extension.extensions / ".obsolete").write_text(json.dumps({FOLDER.format(RELEASED): True, "someone.else-0.9.0": True}))
    updated(tmp_path, store, state)
    extension.ensure()
    assert json.loads((extension.extensions / ".obsolete").read_text()) == {"someone.else-0.9.0": True, FOLDER.format(HELD): True}


@pytest.mark.parametrize("built_from, why", [
    ("b" * 64, "another source"),             # the extension changed since that build (or the build is an older one)
    (None, "does not say which source"),      # a package from before packages said it
])
def test_a_package_built_from_another_source_than_the_release_is_refused_once(pc, built_from: str | None, why: str) -> None:
    tmp_path, store, extension, state = pc
    editor(extension.extensions)
    updated(tmp_path, store, state)
    state["body"] = package("0.70.3", source=built_from)
    said = extension.ensure()
    assert "non installée" in said and why in said, said
    assert loaded(extension.extensions) == (HELD, HELD) and not (extension.extensions / FOLDER.format(RELEASED)).exists()
    state["asked"].clear()
    assert extension.ensure() is None and state["asked"] == [], "a refusal is not asked again while this release runs"


def test_a_package_no_attestation_proves_is_never_fetched_nor_asked_again(pc) -> None:
    tmp_path, store, extension, state = pc
    editor(extension.extensions)
    updated(tmp_path, store, state)
    state["attested"] = False
    assert "non installée" in extension.ensure()
    assert loaded(extension.extensions) == (HELD, HELD) and state["name"] not in state["asked"]
    state["asked"].clear()
    assert extension.ensure() is None and state["asked"] == []


@pytest.mark.parametrize("damaged", ["index.json", "the proof", "the package"])
def test_a_damaged_answer_proves_nothing_and_is_asked_again(pc, damaged: str) -> None:
    """Only a package proven not to be this release's is remembered: an answer cut short on the way is not one."""
    tmp_path, store, extension, state = pc
    editor(extension.extensions)
    updated(tmp_path, store, state)
    name = {"index.json": "index.json", "the proof": f"{state['name']}.sigstore.jsonl", "the package": state["name"]}[damaged]
    state["answers"] = {name: b'{"cut sho'}
    said = extension.ensure()
    assert said is None or "nouvel essai" in said, said
    assert loaded(extension.extensions) == (HELD, HELD)
    state["answers"] = {}
    assert "installée dans VS Code" in extension.ensure(), "the next check was refused what a damaged answer never proved"
    assert loaded(extension.extensions) == (RELEASED, RELEASED)


def test_a_server_that_carries_no_extension_yet_is_asked_again(pc) -> None:
    tmp_path, store, extension, state = pc
    editor(extension.extensions)
    updated(tmp_path, store, state)
    state["offers"] = False
    assert extension.ensure() is None and store.events(5)[-1].kind != "refused"
    state["offers"] = True
    assert "installée dans VS Code" in extension.ensure()


@pytest.mark.parametrize("case", ["no extension", "same version", "later version", "own build", "turned off", "no server", "release without digest"])
def test_an_editor_that_needs_nothing_is_left_alone(pc, case: str) -> None:
    tmp_path, store, extension, state = pc
    if case != "no extension":
        editor(extension.extensions, version={"same version": RELEASED, "later version": "0.71.0"}.get(case, HELD))
    updated(tmp_path, store, state, origin="local" if case == "own build" else "server", source=None if case == "release without digest" else SOURCE)
    changed = {"turned off": {"enabled": False}, "no server": {"server": None}}.get(case, {})
    before = sorted(path.name for path in extension.extensions.iterdir())
    assert extension.model_copy(update=changed).ensure() is None
    assert state["asked"] == [] and sorted(path.name for path in extension.extensions.iterdir()) == before


def test_the_attestation_it_trusts_is_the_extension_workflows() -> None:
    assert ExtensionAttestation.identity == "https://github.com/AlanBlanchet/galaius/.github/workflows/extension.yml@refs/heads/main"
    assert Attestation.identity.endswith("/native.yml@refs/heads/main")
