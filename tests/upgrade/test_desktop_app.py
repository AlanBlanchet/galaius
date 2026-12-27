"""The desktop app kept current by this program, without the person: a later installer its server offers is taken only when
its GitHub attestation names public main's `native` workflow and these bytes, and that build's commit holds the signed
release's sources; its program then goes into his own folder (no password), where an app that hands over finds it, and a
launcher of his own points the first app's menu entry at it. Anything else is said and nothing is set up."""

import hashlib
import importlib.util
import json
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from galaius.upgrade.attestation import Attestation, AttestationRefused
from galaius.upgrade.desktop_app import DesktopApp
from galaius.upgrade.source import ReleaseSource
from galaius.upgrade.store import RuntimeStore
from tests.support.paths import REPO
from tests.upgrade.test_native_prebuilt import public
from tests.upgrade.test_native_program import runtime

spec = importlib.util.spec_from_file_location("desktop", REPO / "scripts" / "desktop.py")
desktop = importlib.util.module_from_spec(spec)
spec.loader.exec_module(desktop)

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="the .deb is Linux's")

AT = datetime(2026, 12, 20, 15, 14, 59, tzinfo=UTC)
OFFERED = desktop.version(AT)
FIRST = "0.1.0+20261210014804"


def installer(folder: Path, starts: bool = True) -> tuple[str, bytes]:
    """A real .deb of a stand-in program: it names its version as the app does, or fails as one whose libraries are missing."""
    program = folder / "program"
    program.write_text(f'#!/bin/sh\n[ "$1" = --version ] && echo "galaius-desktop {OFFERED}" && exit 0\nexit 1\n' if starts else "#!/bin/sh\nexit 127\n")
    path = desktop.deb(program, REPO / "LICENSE", AT, folder / "out")
    return path.name, path.read_bytes()


@pytest.fixture
def pc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A computer signed in to a server that offers the app's installer; `packaged`: the version its package installed
    (None: no package), `attested`: the commit the attestation names (None: it refuses), `proven`: the file and bytes it is about."""
    store = RuntimeStore(root=tmp_path / "data/runtimes")
    store.root.mkdir(parents=True, mode=0o700)
    name, body = installer(tmp_path)
    app = DesktopApp(store=store, repository=str(tmp_path / "public"), server="http://127.0.0.1:8817", data=tmp_path / "share")
    state = {"attested": None, "packaged": FIRST, "asked": [], "name": name, "body": body, "app": app, "index": None,
             "proven": (name, hashlib.sha256(body).hexdigest())}

    def answer(request: httpx.Request) -> httpx.Response:
        asked = request.url.path.removeprefix("/install/")
        state["asked"].append(asked)
        index = state["index"] or {"linux": {"system": "linux", "file": state["name"], "sha256": hashlib.sha256(state["body"]).hexdigest(), "size": len(state["body"])}}
        files = {"desktop/index.json": json.dumps(index).encode(), f"native/{state['name']}": state["body"], f"native/{state['name']}.sigstore.jsonl": b"{}"}
        return httpx.Response(200, content=files[asked]) if asked in files else httpx.Response(404)

    def verify(self, file: str, digest: str) -> str:
        if state["attested"] is None or (file, digest) != state["proven"]:
            raise AttestationRefused("the statement is not about this file with these bytes")
        return state["attested"]

    monkeypatch.setattr(ReleaseSource, "client", lambda self: httpx.Client(transport=httpx.MockTransport(answer)))
    monkeypatch.setattr(Attestation, "verify", verify)
    monkeypatch.setattr(DesktopApp, "packaged", lambda self: state["packaged"])
    return tmp_path, store, app, state


def released(tmp_path: Path, store: RuntimeStore, state: dict, same_sources: bool = True, same_keys: bool = True) -> None:
    """The signed release this computer runs, and the commit the installer was built from."""
    public(tmp_path / "public", "app v0")
    (tmp_path / "public/scripts/desktop.py").write_text("the packaging")
    keys = tmp_path / "public/galaius/data/release-keys"
    keys.mkdir(parents=True)
    (keys / "retired.txt").write_text("")
    state["attested"] = public(tmp_path / "public", "app v1")
    if not same_keys:
        (keys / "retired.txt").write_text("a key retired since that build\n")
    runtime(store, public(tmp_path / "public", "app v1" if same_sources else "app v2"))


def test_a_build_made_with_other_release_keys_than_the_release_in_use_is_refused(pc) -> None:
    """The app's program carries the release keys it trusts: one built before a key was retired still trusts it."""
    tmp_path, store, app, state = pc
    released(tmp_path, store, state, same_keys=False)
    assert "not taken" in app.ensure()
    assert not (app.versions / OFFERED).exists()


def test_the_first_app_is_replaced_in_his_own_folder_and_its_menu_entry_opens_the_new_one(pc) -> None:
    tmp_path, store, app, state = pc
    released(tmp_path, store, state)
    said = app.ensure()
    program = tmp_path / "share/galaius/desktop/versions" / OFFERED / "galaius-desktop"
    assert f"desktop app {OFFERED} set up" in said and state["attested"][:7] in said
    assert program.stat().st_mode & 0o777 == 0o755 and OFFERED in program.read_text()
    entry = (tmp_path / "share/applications/galaius.desktop").read_text().splitlines()
    assert f'Exec="{program}" %u' in entry and "Exec=galaius-desktop %u" not in entry
    assert "MimeType=x-scheme-handler/galaius;" in entry and "Icon=galaius" in entry
    assert state["asked"] == ["desktop/index.json", f"native/{state['name']}.sigstore.jsonl", f"native/{state['name']}"]   # the proof first
    # Set up once: the next check asks what is offered and fetches nothing.
    state["asked"].clear()
    assert app.ensure() is None and state["asked"] == ["desktop/index.json"]


def test_an_app_that_hands_over_gets_the_later_program_and_keeps_its_own_menu_entry(pc) -> None:
    tmp_path, store, app, state = pc
    state["packaged"] = "0.2.0+20261220123707"
    released(tmp_path, store, state)
    assert f"desktop app {OFFERED} set up" in app.ensure()
    assert (tmp_path / "share/galaius/desktop/versions" / OFFERED / "galaius-desktop").is_file()
    assert not (tmp_path / "share/applications/galaius.desktop").exists()


@pytest.mark.parametrize("why, said", [
    ("attestation refused", "not about this file"),
    ("other sources", "is not"),
    ("altered bytes", "not about this file"),
    ("a file that is no .deb", "not a .deb"),
    ("other bytes than the proven ones", "not the proven"),
])
def test_an_installer_not_proven_is_never_set_up(pc, why: str, said: str) -> None:
    tmp_path, store, app, state = pc
    released(tmp_path, store, state, same_sources=why != "other sources")
    if why == "attestation refused":
        state["attested"] = None
    if why == "altered bytes":
        state["body"] = state["body"][:-1] + bytes([state["body"][-1] ^ 1])
    if why == "a file that is no .deb":
        state["body"] = b"not an installer"
        state["proven"] = (state["name"], hashlib.sha256(state["body"]).hexdigest())
    if why == "other bytes than the proven ones":   # the server names the proven sha256, and sends something else
        state["index"] = {"linux": {"system": "linux", "file": state["name"], "sha256": state["proven"][1], "size": len(state["body"])}}
        state["body"] = state["body"] + b"more"
    outcome = app.ensure()
    assert f"desktop app {OFFERED} not taken" in outcome and said in outcome
    assert not (tmp_path / "share/galaius/desktop/versions").exists() and not (tmp_path / "share/applications").exists()


def test_the_proof_is_read_before_the_installer_and_a_refusal_is_not_asked_again_while_this_release_runs(pc) -> None:
    """A computer whose release is built from other sources fetches the small proof, never the installer, and once."""
    tmp_path, store, app, state = pc
    released(tmp_path, store, state, same_sources=False)
    assert "not taken" in app.ensure()
    assert state["asked"] == ["desktop/index.json", f"native/{state['name']}.sigstore.jsonl"]
    state["asked"].clear()
    assert app.ensure() is None and state["asked"] == ["desktop/index.json"]


def test_a_server_that_did_not_answer_is_asked_again(pc, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only what was offered and refused is remembered: a failed read is the network's, tried again at the next check."""
    tmp_path, store, app, state = pc
    released(tmp_path, store, state)
    name, state["name"] = state["name"], "gone.deb"   # the index names the installer; its proof is not there yet
    state["index"] = {"linux": {"system": "linux", "file": name, "sha256": state["proven"][1], "size": len(state["body"])}}
    assert "not taken" in app.ensure()
    state["name"] = name
    assert f"desktop app {OFFERED} set up" in app.ensure()


@pytest.mark.parametrize("held", [OFFERED, "0.3.0+20261101000000", "0.2.0+20261231000000"])
def test_never_an_older_version_than_the_one_in_place(pc, held: str) -> None:
    tmp_path, store, app, state = pc
    state["packaged"] = held
    released(tmp_path, store, state)
    assert app.ensure() is None and state["asked"] == ["desktop/index.json"]
    assert not (tmp_path / "share/galaius/desktop/versions").exists()


def test_an_older_build_under_a_later_name_is_refused(pc) -> None:
    """The attestation names the file: the same bytes offered as a later version are not the ones it proves."""
    tmp_path, store, app, state = pc
    released(tmp_path, store, state)
    state["name"] = "galaius-desktop_9.9.9+20270101000000_amd64.deb"
    assert "not taken" in app.ensure()
    assert not (tmp_path / "share/galaius/desktop/versions").exists()


def test_a_computer_without_the_web_view_library_keeps_its_app_and_is_told_once(pc, tmp_path: Path) -> None:
    tmp_path, store, app, state = pc
    (tmp_path / "lacking").mkdir()
    state["name"], state["body"] = installer(tmp_path / "lacking", starts=False)
    state["proven"] = (state["name"], hashlib.sha256(state["body"]).hexdigest())
    released(tmp_path, store, state)
    said = app.ensure()
    assert "does not start on this computer" in said and "libwebkit2gtk-4.1-0" in said
    assert not (tmp_path / "share/galaius/desktop/versions" / OFFERED).exists() and not (tmp_path / "share/applications").exists()
    state["asked"].clear()
    assert app.ensure() is None and state["asked"] == ["desktop/index.json"]


def test_a_computer_without_the_desktop_app_is_left_alone(pc) -> None:
    tmp_path, store, app, state = pc
    state["packaged"] = None
    released(tmp_path, store, state)
    assert app.ensure() is None and state["asked"] == []


def test_a_version_the_app_refused_is_not_fetched_again(pc) -> None:
    tmp_path, store, app, state = pc
    released(tmp_path, store, state)
    folder = tmp_path / "share/galaius/desktop/versions" / OFFERED
    folder.mkdir(parents=True)
    (folder / "refused").touch()
    assert app.ensure() is None and state["asked"] == ["desktop/index.json"]


@pytest.mark.skipif(sys.platform != "linux" or shutil.which("update-desktop-database") is None, reason="the desktop's own index tool")
def test_the_app_s_addresses_open_it_once_its_entry_hides_the_package_s_also_on_a_computer_set_up_before(tmp_path: Path) -> None:
    """2026-12-27: « No apps installed that can open "galaius://open" »: his entry was written, the index beside it was not."""
    app = DesktopApp(store=RuntimeStore(root=tmp_path / "runtimes"), repository="", data=tmp_path)
    app.launcher.parent.mkdir(parents=True)
    other = app.launcher.with_name("other.desktop")
    other.write_text("[Desktop Entry]\nType=Application\nName=Other\nExec=true %u\nMimeType=x-scheme-handler/other;\n")
    index = app.launcher.parent / "mimeinfo.cache"
    index.write_text("[MIME Cache]\nx-scheme-handler/other=other.desktop;\n")
    app.index_launcher()                                       # no entry of ours: nothing is touched
    assert "galaius" not in index.read_text()
    app.point_launcher("[Desktop Entry]\nType=Application\nName=Galaius\nExec=galaius-desktop %u\nMimeType=x-scheme-handler/galaius;\n", Path("/bin/true"))
    assert {"x-scheme-handler/galaius=galaius.desktop;", "x-scheme-handler/other=other.desktop;"} <= set(index.read_text().splitlines())
    index.write_text("[MIME Cache]\nx-scheme-handler/other=other.desktop;\n")
    app.index_launcher()                                       # set up by an earlier release: the next check mends it
    assert "x-scheme-handler/galaius=galaius.desktop;" in index.read_text()
