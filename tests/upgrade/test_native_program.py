"""The native program compiled on a computer for its active runtime: from the commit the signed release names and no other,
beside that runtime's interpreter; every computer that cannot, and every doubt, keeps the Python path."""

import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from galaius.upgrade.native import NativeProgram
from galaius.upgrade.release import BuildIdentity
from galaius.upgrade.store import Runtime, RuntimeReceipt, RuntimeStore

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="the native program is Linux's")


def git(folder: Path, *arguments: str) -> str:
    return subprocess.run(("git", "-c", "user.name=t", "-c", "user.email=t@example.com", *arguments), cwd=folder,
                          check=True, capture_output=True, text=True).stdout.strip()


def published(folder: Path, content: str | None) -> str:
    """One more commit of the public repository: its crate holding `content`, or no crate at all."""
    if not (folder / ".git").is_dir():
        folder.mkdir()
        git(folder, "init", "--quiet")
    (folder / "rust").mkdir(exist_ok=True)
    if content is not None:
        (folder / "rust/Cargo.toml").write_text(content)
    else:
        (folder / "README.md").write_text("no crate")
    git(folder, "add", "-A")
    git(folder, "commit", "--quiet", "--allow-empty", "-m", "release")
    return git(folder, "rev-parse", "HEAD")


def runtime(store: RuntimeStore, commit: str, source: str = "server") -> Runtime:
    """An installed, active runtime of a release built from `commit`."""
    path = store.root / "0.1.0-test"
    (path / "bin").mkdir(parents=True)
    (path / "bin/python").touch(mode=0o755)
    receipt = RuntimeReceipt(build=BuildIdentity(version="0.1.0", released_at=datetime(2026, 1, 1, tzinfo=UTC), commit=commit),
                             identity="0" * 64, source=source, installed_at=datetime(2026, 1, 1, tzinfo=UTC), packages={})
    (path / Runtime.receipt_name).write_text(receipt.model_dump_json())
    found = Runtime(path=path)
    store.activate(found)
    return found


def cargo(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A cargo first on PATH that "compiles" the checked-out manifest into the program, and logs each call; a manifest
    saying `broken` fails as a compile error does."""
    calls = folder / "calls"
    (folder / "bin").mkdir()
    (folder / "bin/cargo").write_text(f"""#!/bin/sh
echo "$@" >>{calls}
while [ $# -gt 0 ]; do case "$1" in --manifest-path) manifest=$2; shift ;; --target-dir) target=$2; shift ;; --package) package=$2; shift ;; esac; shift; done
grep -q broken "$manifest" && {{ echo "error[E0000]: broken" >&2; exit 101; }}
mkdir -p "$target/release" && cp "$manifest" "$target/release/$package"
""")
    (folder / "bin/cargo").chmod(0o755)
    (folder / "bin/rustup").write_text(f'#!/bin/sh\necho "rustup $@ in $(basename "$PWD")" >>{calls}\n')
    (folder / "bin/rustup").chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder / 'bin'}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.delenv("GALAIUS_FRONT", raising=False)
    return calls


@pytest.fixture
def computer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    store = RuntimeStore(root=tmp_path / "data/runtimes")
    store.root.mkdir(parents=True, mode=0o700)
    return store, NativeProgram(store=store, repository=str(tmp_path / "public")), cargo(tmp_path, monkeypatch)


def test_the_program_is_built_from_the_release_commit_alone_and_put_beside_its_interpreter(tmp_path: Path, computer) -> None:
    store, native, calls = computer
    released = published(tmp_path / "public", "the released crate")
    published(tmp_path / "public", "a later commit, not released")
    active = runtime(store, released)
    assert "built here from" in native.ensure()
    program = active.python.with_name("galaius-front")
    assert program.read_text() == "the released crate" and os.access(program, os.X_OK)
    asked = calls.read_text().split()
    assert "--locked" in asked and asked[asked.index("--jobs") + 1] == "2"
    assert native.ensure() is None and len(calls.read_text().splitlines()) == 1   # held: nothing is built again


@pytest.mark.parametrize("content, said", [("broken", "did not build"), (None, None)])
def test_a_commit_that_gives_no_program_is_tried_once(tmp_path: Path, computer, content: str | None, said: str | None) -> None:
    store, native, calls = computer
    active = runtime(store, published(tmp_path / "public", content))
    first = native.ensure()
    assert (said in first) if said else first is None
    assert not active.python.with_name("galaius-front").exists()
    (tmp_path / "public").rename(tmp_path / "gone")   # a second try would have to fetch again, and say it could not
    assert native.ensure() is None
    assert (len(calls.read_text().splitlines()) if calls.exists() else 0) == (1 if content else 0)
    assert [event.kind for event in store.events(8) if event.kind != "activated"] == (["failed"] if said else [])


def test_a_source_that_cannot_be_fetched_is_said_once_and_tried_again(tmp_path: Path, computer) -> None:
    store, native, _ = computer
    released = published(tmp_path / "public", "crate")
    runtime(store, released)
    (tmp_path / "public").rename(tmp_path / "away")
    assert "was not fetched" in native.ensure() and "was not fetched" in native.ensure()
    assert [event.kind for event in store.events(8)].count("refused") == 1
    (tmp_path / "away").rename(tmp_path / "public")
    assert "built here from" in native.ensure()


def test_a_build_cut_by_its_time_limit_is_tried_again(tmp_path: Path, computer) -> None:
    store, _, calls = computer
    active = runtime(store, published(tmp_path / "public", "slow"))
    slow = (tmp_path / "bin/cargo").read_text().replace("grep -q broken", "grep -q slow \"$manifest\" && sleep 5\ngrep -q broken", 1)
    (tmp_path / "bin/cargo").write_text(slow)
    hurried = NativeProgram(store=store, repository=str(tmp_path / "public"), timeout_seconds=1)
    assert "goes on at the next try" in hurried.ensure()
    assert not active.python.with_name("galaius-front").exists()
    assert not list((hurried.cache / "settled").rglob("*"))   # never « tried once »
    assert "built here from" in NativeProgram(store=store, repository=str(tmp_path / "public")).ensure()
    assert len(calls.read_text().splitlines()) == 2


@pytest.mark.parametrize("why", ["turned off", "switched off", "own build", "no toolchain"])
def test_a_computer_that_does_not_want_or_cannot_build_it_fetches_nothing(
        tmp_path: Path, computer, monkeypatch: pytest.MonkeyPatch, why: str) -> None:
    store, native, calls = computer
    runtime(store, published(tmp_path / "public", "crate"), source="local" if why == "own build" else "server")
    if why == "turned off":
        native = native.model_copy(update={"enabled": False})
    if why == "switched off":
        monkeypatch.setenv("GALAIUS_FRONT", "off")
    if why == "no toolchain":
        monkeypatch.setattr(NativeProgram, "toolchain", staticmethod(lambda: None))
    assert native.ensure() is None
    assert not calls.exists() and not native.cache.exists()


def test_one_build_at_a_time(tmp_path: Path, computer) -> None:
    from galaius.host.file_lock import exclusive
    store, native, calls = computer
    runtime(store, published(tmp_path / "public", "crate"))
    native.cache.mkdir(mode=0o700)
    with exclusive(os.open(native.cache / "build.lock", os.O_RDWR | os.O_CREAT, 0o600)):
        assert native.ensure() is None
    assert not calls.exists()


@pytest.mark.parametrize("background, built", [(True, True), (False, False)])
def test_only_the_unattended_check_compiles(monkeypatch: pytest.MonkeyPatch, background: bool, built: bool) -> None:
    from galaius.cli.commands import upgrade
    asked: list[bool] = []
    followed: list[str] = []   # the launcher, pointed at what the check left
    store = type("Store", (), {"active": lambda self: "active", "follow": lambda self, runtime: followed.append(runtime)})()
    check = type("Check", (), {"store": store, "config": type("Config", (), {"native_build": True, "auto_upgrade": True}), "run": lambda self: "up to date"})()
    monkeypatch.setattr(upgrade.UpgradeCheck, "configured", classmethod(lambda _cls: check))
    monkeypatch.setattr(upgrade, "NativeProgram", lambda **_: type("Native", (), {"ensure": lambda self: asked.append(True)})())
    # The desktop app's later version is set up by that same unattended check alone.
    apps: list[bool] = []
    monkeypatch.setattr(upgrade, "DesktopApp", lambda **_: type("App", (), {"ensure": lambda self: apps.append(True)})())
    # And the editor's extension is brought to the program's version by it alone.
    extensions: list[bool] = []
    monkeypatch.setattr(upgrade, "EditorExtension", lambda **_: type("Extension", (), {"ensure": lambda self: extensions.append(True)})())
    upgrade.upgrade_check(background=background)
    assert bool(asked) is built and bool(apps) is built and bool(extensions) is built and followed == (["active"] if built else [])


def test_the_window_builds_from_its_own_workspace_with_the_compiler_it_names(tmp_path: Path, computer) -> None:
    store, front, calls = computer
    published(tmp_path / "public", "the front crate")
    ui = tmp_path / "public/rust/ui"
    ui.mkdir()
    (ui / "Cargo.toml").write_text("the window crate")
    (ui / "rust-toolchain.toml").write_text('[toolchain]\nchannel = "1.100.1"\n')
    git(tmp_path / "public", "add", "-A")
    git(tmp_path / "public", "commit", "--quiet", "-m", "window")
    released = git(tmp_path / "public", "rev-parse", "HEAD")
    active = runtime(store, released)
    window = NativeProgram(store=store, repository=str(tmp_path / "public"), **NativeProgram.WINDOW)
    assert window.path() == active.python.with_name("galaius-window")
    assert "built here from" in window.ensure()
    assert window.path().read_text() == "the window crate"
    said = calls.read_text().splitlines()
    assert said[0] == "rustup toolchain install --profile minimal in ui" and "--package galaius-window" in said[1]
    assert "built here from" in front.ensure() and active.python.with_name("galaius-front").read_text() == "the front crate"


def test_the_launcher_is_the_native_program_where_asked_and_only_one_that_starts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """`native_commands`: on, off, and a program that does not start."""
    monkeypatch.setenv("XDG_BIN_HOME", str(tmp_path / "bin"))
    monkeypatch.delenv("GALAIUS_FRONT", raising=False)
    store = RuntimeStore(root=tmp_path / "store")
    active = runtime(store, "a" * 40)
    for name, said in (("galaius", "exit 0"), ("galaius-front", "echo galaius client 1")):
        (program := active.path / "bin" / name).write_text(f"#!/bin/sh\n{said}\n")
        program.chmod(0o755)
    (tmp_path / "bin").mkdir()
    (launcher := tmp_path / "bin/galaius").symlink_to(active.path / "bin/galaius")

    def stands(asked: bool) -> str:
        monkeypatch.setattr("galaius.config.switches.switched", lambda name: asked and name == "native_commands")
        store.follow(active)
        return launcher.readlink().name

    assert [stands(False), stands(True), stands(True), stands(False)] == ["galaius", "galaius-front", "galaius-front", "galaius"]
    (active.path / "bin/galaius-front").write_text("#!/bin/sh\nexit 1\n")
    assert stands(True) == "galaius"
