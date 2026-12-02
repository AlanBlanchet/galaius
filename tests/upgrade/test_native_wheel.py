"""A release may carry the native program (`rust/front`) as a platform wheel of its own, listed apart from the two
wheels every install takes: installed where this computer can, passed over where it cannot."""

import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zipfile import ZipFile

import pytest

from galaius.upgrade.release import Release, ReleaseFile
from galaius.upgrade.store import RuntimeStore

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def wheel(folder: Path, name: str, tag: str = "py3-none-any") -> Path:
    path = folder / f"{name.replace('-', '_')}-1.0.0-{tag}.whl"
    with ZipFile(path, "w") as archive:
        archive.writestr(f"{name.replace('-', '_')}-1.0.0.dist-info/METADATA", f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.0.0\n")
    return path


def described(tmp_path: Path, native: tuple[Path, ...] = ()) -> Release:
    (lock := tmp_path / "requirements.lock").write_text("")
    return Release.described((wheel(tmp_path, "galaius"), wheel(tmp_path, "galaius-core")), lock, "a" * 40, NOW, timedelta(days=1), native=native)


def test_a_release_with_no_native_wheel_is_the_document_every_computer_already_reads(tmp_path):
    release = described(tmp_path)
    assert b'"native"' not in release.document()
    assert Release.model_validate_json(release.document()) == release


def test_a_native_wheel_is_signed_apart_from_the_two_every_install_takes(tmp_path):
    release = described(tmp_path, (wheel(tmp_path, "galaius-front", "py3-none-manylinux_2_28_x86_64"),))
    read = Release.model_validate_json(release.document())
    assert [file.name for file in read.native] == ["galaius-front"] and sorted(file.name for file in read.wheels) == ["galaius", "galaius-core"]
    assert all(file.name != "galaius-front" for file in read.files), "what every install downloads"


class Refusing:
    def __init__(self) -> None:
        self.asked: list[tuple[str, ...]] = []

    def run(self, *arguments: str) -> None:
        self.asked.append(arguments)
        raise RuntimeError("uv pip failed: no compatible wheel")


def test_a_native_wheel_this_computer_cannot_take_never_fails_the_install(tmp_path):
    store, uv = RuntimeStore(root=tmp_path / "store"), Refusing()
    store.root.mkdir(mode=0o700)
    store.add_native(uv, Path("/runtime/bin/python"), (tmp_path / "galaius_front-1.0.0-py3-none-win_arm64.whl",))
    assert len(uv.asked) == 1 and "--no-deps" in uv.asked[0]
    assert "keeps the Python waiter" in store.events(1)[0].text


@pytest.mark.parametrize("tag, system, machine, fits", [
    ("manylinux_2_39_x86_64", "linux", "x86_64", True), ("manylinux_2_39_x86_64", "linux", "aarch64", False),
    ("win_amd64", "win32", "AMD64", True), ("win_amd64", "linux", "x86_64", False),
    ("macosx_11_0_arm64", "darwin", "arm64", True), ("macosx_11_0_arm64", "darwin", "x86_64", False),
    ("manylinux_2_39_x86_64", "freebsd14", "amd64", False),
])
def test_an_upgrade_takes_only_the_wheel_made_for_this_computer(tmp_path, tag, system, machine, fits):
    file = ReleaseFile.of(wheel(tmp_path, "galaius-front", f"py3-none-{tag}"))
    assert file.fits(system, machine) is fits


def publisher():
    spec = importlib.util.spec_from_file_location("release_script", Path(__file__).resolve().parents[2] / "scripts" / "release.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    return script


def test_only_native_wheels_with_their_attestation_beside_them_are_released(tmp_path):
    folder, out, name = tmp_path / "handed", tmp_path / "out", "galaius_front-0.0.0-py3-none-win_amd64.whl"
    folder.mkdir()
    for file in (name, f"{name}.sigstore.jsonl", "galaius_front-0.0.0-py3-none-macosx_11_0_arm64.whl", "other-1-py3-none-any.whl",
                 "other-1-py3-none-any.whl.sigstore.jsonl", "run.sh"):
        (folder / file).write_bytes(file.encode())
    assert [path.name for path in publisher().handed_native(folder, out)] == [name]
    assert sorted(path.name for path in out.iterdir()) == [name, f"{name}.sigstore.jsonl"]


def test_the_window_wheel_is_handed_like_the_front_and_only_for_linux_x86_64(tmp_path):
    folder, out, name = tmp_path / "handed", tmp_path / "out", "galaius_window-0.1.0-py3-none-linux_x86_64.whl"
    folder.mkdir()
    for file in (name, f"{name}.sigstore.jsonl", "galaius_window-0.1.0-py3-none-linux_x86_64.whl.sig"):
        (folder / file).write_bytes(file.encode())
    assert [path.name for path in publisher().handed_native(folder, out)] == [name]
    assert ReleaseFile.of(wheel(tmp_path, "galaius-window", "py3-none-linux_x86_64")).fits("linux", "x86_64")


def test_a_crate_without_a_named_compiler_builds_with_its_workspace_toolchain(tmp_path):
    crate = tmp_path / "rust" / "ui" / "window"
    crate.mkdir(parents=True)
    (crate / "Cargo.toml").write_text('[package]\nname = "galaius-window"\n')
    (tmp_path / "rust" / "ui" / "rust-toolchain.toml").write_text('[toolchain]\nchannel = "1.100.1"\n')
    script = publisher()
    assert script.Publisher(tmp_path, tmp_path, tmp_path / "out").compiler(crate) == "1.100.1"
    repository = Path(__file__).resolve().parents[2]
    assert script.Publisher(repository, repository, tmp_path).compiler(repository / "rust" / "front") == "1.99.1"
