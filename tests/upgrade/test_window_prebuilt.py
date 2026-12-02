"""The GPU window taken prebuilt from the signed-in server: kept only when its GitHub attestation (checked here against the
pinned Sigstore root) names public main's `native` workflow and these bytes, and that build's commit holds the release
commit's `rust/ui`; anything else is said and the window is built here as before."""

import base64
import hashlib
import json
import sys
from importlib.resources import files
from pathlib import Path

import httpx
import pytest

from galaius.upgrade.attestation import Attestation, AttestationRefused
from galaius.upgrade.native import NativeProgram
from galaius.upgrade.source import ReleaseSource
from galaius.upgrade.store import RuntimeStore
from tests.upgrade.test_native_program import cargo, git, runtime

FIXTURES = Path(__file__).parent / "fixtures"
#: A real bundle: public main's `native` run 46815740284 attesting the window wheel it built from 1a94ca59.
REAL = json.loads((FIXTURES / "window.json").read_text())
BUNDLE = (FIXTURES / "window.sigstore.jsonl").read_bytes()


def test_a_real_attestation_names_the_commit_its_run_built() -> None:
    assert Attestation.read(BUNDLE).verify(REAL["file"], REAL["sha256"]) == REAL["commit"]


def tampered(change) -> bytes:
    bundle = json.loads(BUNDLE)
    change(bundle)
    return json.dumps(bundle).encode()


def flip_signature(bundle: dict) -> None:
    signature = bytearray(base64.b64decode(bundle["dsseEnvelope"]["signatures"][0]["sig"]))
    signature[-1] ^= 1
    bundle["dsseEnvelope"]["signatures"][0]["sig"] = base64.b64encode(bytes(signature)).decode()


@pytest.mark.parametrize("content, name, digest", [
    (BUNDLE, REAL["file"], "0" * 64),                                                        # other bytes
    (BUNDLE, "galaius_window-9.9.9-py3-none-linux_x86_64.whl", REAL["sha256"]),              # other file
    (tampered(flip_signature), REAL["file"], REAL["sha256"]),                                # statement signature
    (tampered(lambda b: b["verificationMaterial"].update(tlogEntries=[])), REAL["file"], REAL["sha256"]),   # never logged
    (tampered(lambda b: b["verificationMaterial"]["tlogEntries"][0]["inclusionProof"].update(rootHash=base64.b64encode(b"x" * 32).decode())),
     REAL["file"], REAL["sha256"]),                                                          # not in Rekor's tree
    (tampered(lambda b: b.pop("dsseEnvelope")), REAL["file"], REAL["sha256"]),               # malformed
    (BUNDLE + b"\n" + BUNDLE, REAL["file"], REAL["sha256"]),                                 # two bundles
])
def test_any_doubt_refuses(content: bytes, name: str, digest: str) -> None:
    with pytest.raises(AttestationRefused):
        Attestation.read(content).verify(name, digest)


def test_a_root_without_its_authority_refuses() -> None:
    root = json.loads(files("galaius.data").joinpath("sigstore-root.json").read_bytes())
    root["certificateAuthorities"] = []
    with pytest.raises(AttestationRefused, match="chain"):
        Attestation.read(BUNDLE, json.dumps(root).encode()).verify(REAL["file"], REAL["sha256"])


WHEEL = "galaius_window-0.1.0-py3-none-linux_x86_64.whl"


def public(folder: Path, window: str) -> str:
    """One more commit of the public repository, its `rust/ui` holding `window` (and a README that changes every time)."""
    (folder / "rust/ui").mkdir(parents=True, exist_ok=True)
    if not (folder / ".git").is_dir():
        git(folder, "init", "--quiet")
    (folder / "rust/ui/Cargo.toml").write_text(window)
    (folder / "README.md").write_text(str(len(list(folder.glob("*"))) + (folder / "README.md").exists()) + window)
    git(folder, "add", "-A")
    git(folder, "commit", "--quiet", "--allow-empty", "-m", "commit")
    return git(folder, "rev-parse", "HEAD")


@pytest.fixture
def window(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A computer whose signed-in server offers the window wheel; `attested` is the commit its attestation names (None:
    the attestation refuses), `offered` whether the server lists it. Installing the wheel writes the program."""
    store = RuntimeStore(root=tmp_path / "data/runtimes")
    store.root.mkdir(parents=True, mode=0o700)
    calls = cargo(tmp_path, monkeypatch)
    state = {"attested": None, "offered": True, "asked": []}

    def answer(request: httpx.Request) -> httpx.Response:
        name = request.url.path.rsplit("/", 1)[1]
        state["asked"].append(name)
        if not state["offered"]:
            return httpx.Response(404)
        return httpx.Response(200, content={"index.json": json.dumps({"programs": [{"program": "galaius-window", "file": WHEEL, "sha256": "0" * 64}]}).encode(),
                                            WHEEL: b"the wheel", f"{WHEEL}.sigstore.jsonl": b"{}"}[name])

    def verify(self, name: str, digest: str) -> str:
        assert name == WHEEL and digest == hashlib.sha256(b"the wheel").hexdigest()
        if state["attested"] is None:
            raise AttestationRefused("the certificate does not chain to the pinned Sigstore root")
        return state["attested"]

    def install(self, _uv, python: Path, wheels: tuple[Path, ...]) -> None:
        assert [wheel.read_bytes() for wheel in wheels] == [b"the wheel"]
        python.with_name("galaius-window").write_text("prebuilt")

    monkeypatch.setattr(ReleaseSource, "client", lambda self: httpx.Client(transport=httpx.MockTransport(answer)))
    monkeypatch.setattr(Attestation, "verify", verify)
    monkeypatch.setattr(RuntimeStore, "add_native", install)
    monkeypatch.setattr("galaius.upgrade.native.Uv.find", staticmethod(lambda: None))
    native = NativeProgram(store=store, repository=str(tmp_path / "public"), server="http://127.0.0.1:8817", **NativeProgram.WINDOW)
    return store, native, calls, state


@pytest.mark.skipif(sys.platform != "linux", reason="the window is Linux's")
@pytest.mark.parametrize("built_at", ["the release", "an older commit with the same rust/ui"])
def test_the_attested_window_is_installed_without_compiling(tmp_path: Path, window, built_at: str) -> None:
    store, native, calls, state = window
    older = public(tmp_path / "public", "window v1")
    released = public(tmp_path / "public", "window v1") if built_at != "the release" else older
    state["attested"] = older
    active = runtime(store, released)
    said = native.ensure()
    assert "prebuilt galaius-window installed" in said and older[:7] in said
    assert active.python.with_name("galaius-window").read_text() == "prebuilt"
    assert not calls.exists() and state["asked"] == ["index.json", WHEEL, f"{WHEEL}.sigstore.jsonl"]


@pytest.mark.skipif(sys.platform != "linux", reason="the window is Linux's")
@pytest.mark.parametrize("why, said", [("other rust/ui", "is not"), ("attestation refused", "does not chain"), ("not offered", None)])
def test_a_window_not_proven_is_built_here_instead(tmp_path: Path, window, why: str, said: str | None) -> None:
    store, native, calls, state = window
    other = public(tmp_path / "public", "window v1")
    released = public(tmp_path / "public", "window v2")
    state["attested"] = other if why == "other rust/ui" else None
    state["offered"] = why != "not offered"
    active = runtime(store, released)
    assert "built here from" in native.ensure()
    assert active.python.with_name("galaius-window").read_text() == "window v2" and calls.exists()
    refusals = [event.text for event in store.events(8) if event.kind == "refused"]
    assert (said in refusals[0]) if said else refusals == []


@pytest.mark.skipif(sys.platform != "linux", reason="the window is Linux's")
def test_without_a_toolchain_the_refusal_is_what_is_said(tmp_path: Path, window, monkeypatch: pytest.MonkeyPatch) -> None:
    store, native, _, state = window
    monkeypatch.setattr(NativeProgram, "toolchain", staticmethod(lambda: None))
    active = runtime(store, public(tmp_path / "public", "window"))
    assert "does not chain" in native.ensure()
    assert not active.python.with_name("galaius-window").exists()
    state["attested"] = git(tmp_path / "public", "rev-parse", "HEAD")
    assert "installed" in native.ensure()   # never settled: the next open takes it once it checks out
