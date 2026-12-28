"""A sandbox drawn by the computer's graphics card: offered when the processor's could not draw an app, had once per computer, never by
a read-only run, and gone with galaius however it ends."""

import asyncio
import io
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest
from PIL import Image

import galaius.server as srv
from galaius.desktop.screen import graphics_card as card
from galaius.desktop.backend import sandbox_child_env
from galaius.desktop.screen.graphics_card import CardScreen
from galaius.desktop.launch import apply_launch_rewrites
from galaius.desktop.nested import KillReport, NestedBackend

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="a card's screen is Linux's")

unavailable = CardScreen.missing()
real = pytest.mark.skipif(unavailable is not None, reason=str(unavailable))


def _computer(root: Path, *drivers: str, reachable: bool = True) -> None:
    for number, driver in enumerate(drivers, start=128):
        device = root / "sys" / f"renderD{number}" / "device"
        device.mkdir(parents=True)
        (root / "drivers" / driver).mkdir(parents=True, exist_ok=True)
        (device / "driver").symlink_to(root / "drivers" / driver)
        (root / "dev").mkdir(exist_ok=True)
        if reachable:
            (root / "dev" / f"renderD{number}").touch()


@pytest.fixture
def computer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(CardScreen, "_SYS", tmp_path / "sys")
    monkeypatch.setattr(CardScreen, "_DEV", tmp_path / "dev")
    monkeypatch.setattr(card.shutil, "which", lambda name: f"/usr/bin/{name}")
    return tmp_path


@pytest.mark.parametrize(("drivers", "chosen"), [(("i915", "nvidia"), "renderD129"), (("amdgpu", "i915"), "renderD128"), (("i915",), "renderD128"), (("vgem",), None), ((), None)])
def test_the_card_that_draws_best_is_taken(computer: Path, drivers: tuple[str, ...], chosen: str | None) -> None:
    _computer(computer, *drivers)
    assert CardScreen.card() == (computer / "dev" / chosen if chosen else None)
    assert (CardScreen.missing() is None) is (chosen is not None)


def test_what_is_missing_is_said(computer: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _computer(computer, "nvidia", reachable=False)
    assert "no graphics card can be reached" in CardScreen.missing()
    monkeypatch.setattr(card.shutil, "which", lambda name: None)
    assert "sway and Xwayland" in CardScreen.missing()
    monkeypatch.setattr(srv.core.config, "scratch", tmp_path)
    assert "read-only" in CardScreen.missing()
    with pytest.raises(RuntimeError, match="read-only"):
        NestedBackend(card=True)


def test_an_app_there_is_not_told_to_draw_without_a_card(tmp_path: Path) -> None:
    editor = tmp_path / "code"
    editor.touch(mode=0o755)
    base = {"PATH": "/usr/bin", "LIBGL_ALWAYS_SOFTWARE": "1"}
    assert "LIBGL_ALWAYS_SOFTWARE" not in sandbox_child_env(base, ":9", "/s", card=True)
    assert sandbox_child_env({}, ":9", "/s")["LIBGL_ALWAYS_SOFTWARE"] == "1"
    assert "--disable-gpu" not in apply_launch_rewrites([str(editor)], ":998", card=True)[0]
    assert "--disable-gpu" in apply_launch_rewrites([str(editor)], ":998")[0]


def test_a_computer_has_one(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(card.UserPaths, "config", staticmethod(lambda: tmp_path / "config"))
    held = CardScreen._one()
    with pytest.raises(RuntimeError, match="another agent has"):
        CardScreen._one()
    os.close(held)
    os.close(CardScreen._one())


def _gone(pid: int, seconds: float) -> bool:
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        try:
            if Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] == "Z":
                return True
        except OSError:
            return True
        time.sleep(0.05)
    return False


@pytest.mark.parametrize("deaf", [False, True], ids=["", "deaf"])
@pytest.mark.parametrize("end", ["let go", "terminated", "killed"])
def test_the_compositor_ends_with_what_holds_it(tmp_path: Path, end: str, deaf: bool) -> None:
    """A stand-in compositor under the very line that holds the real one."""
    if end == "killed" and deaf:
        pytest.skip("the kernel's word is the same signal it is deaf to")
    programs, folder = tmp_path / "bin", tmp_path / "it's a folder"
    programs.mkdir()
    folder.mkdir()
    (programs / "sway").write_text(f"#!/bin/sh\n{'trap : TERM' if deaf else ''}\necho $$ > '{tmp_path}/pid'\nwhile :; do sleep 0.1; done\n")
    (programs / "sway").chmod(0o755)
    shell = subprocess.Popen(["sh", "-c", CardScreen._HOLD, "held", str(folder)], stdin=subprocess.PIPE, env={"PATH": f"{programs}:/usr/bin:/bin"})
    while not (tmp_path / "pid").exists() or not (tmp_path / "pid").read_text().strip():
        time.sleep(0.02)
    pid = int((tmp_path / "pid").read_text())
    time.sleep(0.2)
    if end == "let go":
        shell.stdin.close()
    else:
        shell.send_signal(signal.SIGTERM if end == "terminated" else signal.SIGKILL)
    shell.wait(timeout=8)
    assert _gone(pid, 2)
    if end != "killed":
        assert not folder.exists()


class _Launched:
    """A sandbox whose app does what the test says."""

    display, card = ":88", False

    def __init__(self, *, returncode: int | None = None, said: str = "", windows: tuple[tuple[int, str], ...] = ((7, "App"),), shows: str = "white") -> None:
        self.returncode, self.said, self.windows, self.shows = returncode, said, list(windows), shows

    def kill_apps(self) -> KillReport:
        return KillReport(killed=0)

    def spawn(self, argv, cwd=None, env=None):
        return type("Process", (), {"poll": lambda _: self.returncode, "returncode": self.returncode})()

    def proc_output(self, _process) -> str:
        return self.said

    def list_windows(self):
        return self.windows

    def capture_window(self, _name: str) -> bytes:
        out = io.BytesIO()
        Image.new("RGB", (40, 40), self.shows).save(out, format="PNG")
        return out.getvalue()


@pytest.mark.parametrize(("app", "offered"), [
    (_Launched(), False),
    (_Launched(shows="black"), True),
    (_Launched(windows=()), True),
    (_Launched(returncode=-11), True),
    (_Launched(returncode=1, said="libGL error: failed to load driver"), True),
    (_Launched(returncode=1, said="unknown option --frobnicate"), False),
], ids=["drawn", "black", "no window", "crashed", "says so", "own error"])
@pytest.mark.usefixtures("desktop_gate_open")
def test_the_card_is_offered_when_the_drawing_failed_and_nothing_runs_twice(monkeypatch: pytest.MonkeyPatch, app: _Launched, offered: bool) -> None:
    runs: list[object] = []
    spawn = app.spawn
    monkeypatch.setattr(app, "spawn", lambda *a, **k: runs.append(a) or spawn(*a, **k))
    monkeypatch.setattr(srv.browser_sandbox, "_get_sandbox", lambda size=None, card=None: app)
    monkeypatch.setattr(CardScreen, "missing", classmethod(lambda cls: None))
    said = asyncio.run(srv.tools.desktop.launch_app("app", wait=0.4))
    assert ('graphics="card"' in said) is offered, said
    assert len(runs) == 1
    monkeypatch.setattr(CardScreen, "missing", classmethod(lambda cls: "none here"))
    assert 'graphics="card"' not in asyncio.run(srv.tools.desktop.launch_app("app", wait=0.4)), "never offered where there is none"


@real
@pytest.mark.timeout(0)
def test_a_program_needing_the_card_draws_there_and_all_of_it_ends(tmp_path: Path) -> None:
    """galaius killed outright, on a process of its own: its compositor and X server go with it. The limit counts from that
    process being ready: on a busy computer Python alone took longer to start than the whole test may last."""
    if subprocess.run(["sh", "-c", "command -v glxgears"], capture_output=True).returncode:
        pytest.skip("glxgears is not installed")
    script = textwrap.dedent(f"""
        import io, time
        from pathlib import Path
        from PIL import Image
        from galaius.desktop.nested import NestedBackend
        print("ready", flush=True)
        screen = NestedBackend(140, "640x480", card=True, ready_timeout=20)
        screen.spawn(["glxgears", "-geometry", "300x300+0+0"])
        until, shot = time.monotonic() + 30, b""
        while time.monotonic() < until and len(Image.open(io.BytesIO(shot := screen.capture())).convert("RGB").getcolors(1 << 20)) <= 20:
            time.sleep(0.2)
        Path({str(tmp_path / 'shot.png')!r}).write_bytes(shot)
        print(screen._xserver.pid, screen._card_screen.folder, flush=True)
        time.sleep(60)
    """)
    owner = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True)
    try:
        assert owner.stdout.readline() == "ready\n"
        late = threading.Timer(60, owner.kill)
        late.start()
        said = owner.stdout.readline().split()
        late.cancel()
    finally:
        owner.kill()
        owner.wait()
    assert said, "the card's screen did not start"
    colours = Image.open(tmp_path / "shot.png").convert("RGB").getcolors(1 << 20)
    assert len(colours) > 20, "the gears are drawn"
    assert _gone(int(said[0]), 10)
    until = time.monotonic() + 10
    while Path(said[1]).exists() and time.monotonic() < until:
        time.sleep(0.1)
    assert not Path(said[1]).exists()
