"""Desktop / nested-sandbox / launch scaffolding — reused across the cluster."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from PIL import Image

from galaius.desktop.backend import DesktopBackend
from galaius.desktop.pixels import Unreadable
from galaius.desktop.window import DesktopWindow
from galaius.desktop.nested import NestedBackend


def tk_env(env: dict[str, str] | None = None) -> dict[str, str]:
    """``env`` (default: this process's) with Tcl/Tk pointed at the base interpreter's libraries:
    a venv over a standalone CPython (uv's) looks for Tcl beside the VENV and fails with "Can't find
    a usable init.tcl"."""
    out = dict(os.environ if env is None else env)
    base = Path(sys.base_prefix)
    for var, pattern, marker in (("TCL_LIBRARY", "tcl8.*", "init.tcl"), ("TK_LIBRARY", "tk8.*", "tk.tcl")):
        found = [d for sub in ("lib", "tcl") for d in sorted((base / sub).glob(pattern)) if (d / marker).exists()]
        if found and var not in out:
            out[var] = str(found[0])
    return out


def tk_python(env: dict[str, str] | None = None) -> str | None:
    """A Python whose tkinter starts a Tk() on ``env``'s display, or None. The system one first:
    uv's standalone Tk aborts on XCB under X ("Unknown sequence number")."""
    for exe in ("/usr/bin/python3", sys.executable):
        if not exe or not Path(exe).exists():
            continue
        probe = subprocess.run(
            [exe, "-c", "import tkinter; tkinter.Tk().destroy()"],
            capture_output=True, env=tk_env(env), timeout=30,
        )
        if probe.returncode == 0:
            return exe
    return None


def desktop_window(
    name: str = "test",
    wid: int = 123,
    *,
    x: int = 0,
    y: int = 0,
    w: int = 800,
    h: int = 600,
    backend=None,
) -> DesktopWindow:
    """A ``DesktopWindow`` with the usual defaults; ``backend`` binds a nested/recording backend
    the same way ``DesktopWindow._backend`` does inside the code. Three files (input, window-safety,
    coord-transform) carried this byte-identical."""
    win = DesktopWindow(name=name, wid=wid, w=w, h=h, x=x, y=y)
    if backend is not None:
        win._backend = backend
    return win


def own_pixels(monkeypatch, shown: Image.Image | Unreadable) -> None:
    """Every window of the person's display reads as ``shown``: its picture, or why it has none."""
    class Fake:
        def __init__(self, wid: int, display: str | None = None) -> None: ...

        def __enter__(self):
            return self

        def __exit__(self, *_: object) -> None: ...

        def frame(self) -> Image.Image:
            if isinstance(shown, Unreadable):
                raise shown
            return shown

    monkeypatch.setattr("galaius.desktop.window.WindowPixels", Fake)


def bare_nested_backend(display: str | None = ":88", size: tuple[int, int] = (400, 400)) -> NestedBackend:
    """A ``NestedBackend`` with no X server — only the state a unit test writes to.

    Every callsite writing to ``env`` / ``_procs`` / ``_logs`` / ``_repaint_useless`` /
    ``_repaint_attempts`` / ``screen_w`` / ``screen_h`` shared this shape; centralising it
    stops it drifting per file. Callers still set the fields they care about (``_xserver``,
    ``_commands``, ``display``) after the call."""
    nb = NestedBackend.__new__(NestedBackend)
    nb.env = {"DISPLAY": display} if display else {}
    nb.screen_w, nb.screen_h = size
    nb._procs = []
    nb._logs = {}
    nb._repaint_useless = set()
    nb._repaint_attempts = {}
    return nb


class RecordingBackend(DesktopBackend):
    """A ``DesktopBackend`` that records primitive calls instead of touching a display —
    the shared shape behind ``test_desktop_scenario.RecordingBackend`` and
    ``test_cdp_bridge._RecordingBackend``."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def capture(self) -> bytes:
        return b""

    def move(self, x: float, y: float) -> None:
        self.calls.append(("move", x, y))

    def mouse_down(self, button: str = "left") -> None:
        self.calls.append(("down", button))

    def mouse_up(self, button: str = "left") -> None:
        self.calls.append(("up", button))
