"""A native program (the GPU window, the native front) taken prebuilt from the signed-in server: kept only when its GitHub
attestation (checked here against the pinned Sigstore root) names public main's `native` workflow and these bytes, and that
build's commit holds the release commit's sources; anything else is said and the program is built here as before."""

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


#: Each program taken prebuilt -> how it is made and the wheel the server offers.
PROGRAMS = {
    "window": (NativeProgram.WINDOW, "galaius_window-0.1.0-py3-none-linux_x86_64.whl"),
    "front": ({}, "galaius_front-0.0.0-py3-none-manylinux_2_39_x86_64.whl"),
}


def public(folder: Path, content: str, workspace: str = "rust/ui/Cargo.toml") -> str:
    """One more commit of the public repository: `workspace` holding `content` (the fake cargo's program), every other
    source path either program names, and a README that changes every time."""
    if not (folder / ".git").is_dir():
        folder.mkdir(parents=True)
        git(folder, "init", "--quiet")
    others = ("rust/Cargo.lock", "rust/front/src/main.rs", "rust/front/maturin.txt", ".github/workflows/native.yml", "scripts/release.py")
    for path, text in (*((other, other) for other in others), (workspace, content)):
        (folder / path).parent.mkdir(parents=True, exist_ok=True)
        if path == workspace or not (folder / path).exists():
            (folder / path).write_text(text)
    (folder / "README.md").write_text(str(len(git(folder, "log", "--oneline", "--all").splitlines())) + content)
    git(folder, "add", "-A")
    git(folder, "commit", "--quiet", "--allow-empty", "-m", "commit")
    return git(folder, "rev-parse", "HEAD")


@pytest.fixture(params=sorted(PROGRAMS))
def offered(request, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A computer whose signed-in server offers the program's wheel; `attested` is the commit its attestation names (None:
    the attestation refuses), `offered` whether the server lists it. Installing the wheel writes the program."""
    made, wheel = PROGRAMS[request.param]
    store = RuntimeStore(root=tmp_path / "data/runtimes")
    store.root.mkdir(parents=True, mode=0o700)
    calls = cargo(tmp_path, monkeypatch)
    native = NativeProgram(store=store, repository=str(tmp_path / "public"), server="http://127.0.0.1:8817", **made)
    state = {"attested": None, "offered": True, "asked": [], "wheel": wheel, "native": native}

    def answer(request: httpx.Request) -> httpx.Response:
        name = request.url.path.rsplit("/", 1)[1]
        state["asked"].append(name)
        if not state["offered"]:
            return httpx.Response(404)
        index = state.get("index") or {"programs": [{"program": other, "file": file, "sha256": "0" * 64}
                                                    for other, file in (("galaius-window", PROGRAMS["window"][1]), ("galaius-front", PROGRAMS["front"][1]))]}
        return httpx.Response(200, content={"index.json": json.dumps(index).encode(), wheel: b"the wheel", f"{wheel}.sigstore.jsonl": b"{}"}[name])

    def verify(self, name: str, digest: str) -> str:
        assert name == wheel and digest == hashlib.sha256(b"the wheel").hexdigest()
        if state["attested"] is None:
            raise AttestationRefused("the certificate does not chain to the pinned Sigstore root")
        return state["attested"]

    def install(self, _uv, python: Path, wheels: tuple[Path, ...]) -> None:
        assert [path.name for path in wheels] == [wheel] and [path.read_bytes() for path in wheels] == [b"the wheel"]
        python.with_name(native.program).write_text("prebuilt")

    monkeypatch.setattr(ReleaseSource, "client", lambda self: httpx.Client(transport=httpx.MockTransport(answer)))
    monkeypatch.setattr(Attestation, "verify", verify)
    monkeypatch.setattr(RuntimeStore, "add_native", install)
    monkeypatch.setattr("galaius.upgrade.native.Uv.find", staticmethod(lambda: None))
    return store, native, calls, state


def commit(tmp_path: Path, native: NativeProgram, content: str) -> str:
    return public(tmp_path / "public", content, native.workspace)


@pytest.mark.skipif(sys.platform != "linux", reason="the programs are Linux's")
@pytest.mark.parametrize("built_at", ["the release", "an older commit with the same sources"])
def test_the_attested_program_is_installed_without_compiling(tmp_path: Path, offered, built_at: str) -> None:
    store, native, calls, state = offered
    older = commit(tmp_path, native, "program v1")
    released = commit(tmp_path, native, "program v1") if built_at != "the release" else older
    state["attested"] = older
    active = runtime(store, released)
    said = native.ensure()
    assert f"prebuilt {native.program} installed" in said and older[:7] in said
    assert active.python.with_name(native.program).read_text() == "prebuilt"
    assert not calls.exists() and state["asked"] == ["index.json", state["wheel"], f"{state['wheel']}.sigstore.jsonl"]


@pytest.mark.skipif(sys.platform != "linux", reason="the programs are Linux's")
@pytest.mark.parametrize("why, said", [("other sources", "is not"), ("attestation refused", "does not chain"), ("not offered", None)])
def test_a_program_not_proven_is_built_here_instead(tmp_path: Path, offered, why: str, said: str | None) -> None:
    store, native, calls, state = offered
    other = commit(tmp_path, native, "program v1")
    released = commit(tmp_path, native, "program v2")
    state["attested"] = other if why == "other sources" else None
    state["offered"] = why != "not offered"
    active = runtime(store, released)
    assert "built here from" in native.ensure()
    assert active.python.with_name(native.program).read_text() == "program v2" and calls.exists()
    refusals = [event.text for event in store.events(8) if event.kind == "refused"]
    assert (said in refusals[0]) if said else refusals == []


@pytest.mark.skipif(sys.platform != "linux", reason="the programs are Linux's")
@pytest.mark.parametrize("moved", ["scripts/release.py", ".github/workflows/native.yml", "rust/Cargo.lock"])
def test_a_wheel_built_by_another_recipe_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, offered, moved: str) -> None:
    """The build recipe is a source of both programs; the workspace lockfile of the front alone."""
    store, native, _, state = offered
    monkeypatch.setattr(NativeProgram, "toolchain", staticmethod(lambda: None))
    state["attested"] = commit(tmp_path, native, "program")
    (tmp_path / "public" / moved).write_text("changed")
    active = runtime(store, commit(tmp_path, native, "program"))
    said = native.ensure()
    if moved in native.sources:
        assert f"{moved} is not" in said and not active.python.with_name(native.program).exists()
    else:
        assert "installed" in said


@pytest.mark.skipif(sys.platform != "linux", reason="the programs are Linux's")
@pytest.mark.parametrize("index", [{"programs": 5}, {"programs": [{"program": "galaius-window", "file": 5}]}, ["not", "a", "map"]])
def test_a_malformed_index_takes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, offered, index) -> None:
    store, native, _, state = offered
    monkeypatch.setattr(NativeProgram, "toolchain", staticmethod(lambda: None))
    state["index"] = index
    active = runtime(store, commit(tmp_path, native, "program"))
    native.ensure()
    assert not active.python.with_name(native.program).exists() and state["asked"] == ["index.json"]


@pytest.mark.skipif(sys.platform != "linux", reason="the programs are Linux's")
def test_another_programs_wheel_never_passes_as_this_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, offered) -> None:
    store, native, _, state = offered
    monkeypatch.setattr(NativeProgram, "toolchain", staticmethod(lambda: None))
    other = next(file for _, file in PROGRAMS.values() if file != state["wheel"])
    state["index"] = {"programs": [{"program": native.program, "file": other, "sha256": "0" * 64}]}
    state["attested"] = commit(tmp_path, native, "program")
    active = runtime(store, state["attested"])
    assert native.ensure() is None
    assert not active.python.with_name(native.program).exists() and state["asked"] == ["index.json"]


@pytest.mark.skipif(sys.platform != "linux", reason="the programs are Linux's")
def test_without_a_toolchain_the_refusal_is_what_is_said(tmp_path: Path, offered, monkeypatch: pytest.MonkeyPatch) -> None:
    store, native, _, state = offered
    monkeypatch.setattr(NativeProgram, "toolchain", staticmethod(lambda: None))
    active = runtime(store, commit(tmp_path, native, "program"))
    assert "does not chain" in native.ensure()
    assert not active.python.with_name(native.program).exists()
    state["attested"] = git(tmp_path / "public", "rev-parse", "HEAD")
    assert "installed" in native.ensure()   # never settled: the next open takes it once it checks out
