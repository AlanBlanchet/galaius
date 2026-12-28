"""The desktop backends: the :class:`DesktopBackend` ABC and its real-session (Local) and
cross-platform (Portable) implementations, plus OS-capability probes and X11 size helpers.
The uinput/input primitives live in :mod:`galaius.desktop.input`, video capture in
:mod:`galaius.desktop.video`, and the nested sandbox in :mod:`galaius.desktop.nested`."""


import io
import math
import os
import platform
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from abc import ABC, abstractmethod

from PIL import Image

from galaius.desktop.frames import Framing
from galaius.desktop.geometry import HostWindow, Monitor
from galaius.desktop.input import (
    ABS_MAX,
    MULTI_CLICK_GAP_MS,
    UinputPointer,
    _BUTTONS,
    _parse_chord,
    screen_to_abs,
)
from galaius.desktop.screen.held import OwnScreen
from galaius.desktop.window import unreadable_window_error


def _rects_overlap(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    """True if axis-aligned rects ``(x, y, w, h)`` intersect — used to composite a popup into the
    window it overlaps."""
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah


class DesktopUnsupportedError(RuntimeError):
    """Raised when native desktop automation is requested on an OS that has no backend yet
    (anything but Linux). The message is actionable and points at the browser tools, which DO
    work everywhere — so callers can surface it verbatim to the agent."""


def desktop_supported() -> bool:
    """True when this OS has a working native-desktop backend. galaius drives native windows
    through Linux X11 (``/dev/uinput`` input + maim/Xephyr capture); macOS and Windows have no
    backend yet. Browser automation (Playwright) works on every platform regardless — this gates
    only the desktop tools (launch_app, target=window/screen/nested)."""
    return sys.platform.startswith("linux")


def desktop_unsupported_message() -> str:
    """The single actionable error shown when a desktop tool is used off Linux — names the OS and
    steers to the browser tools (the working path) and the tracking issue, instead of leaking a
    cryptic evdev/maim failure from deep in a backend."""
    return (
        f"Desktop automation isn't supported on {platform.system() or sys.platform} yet — "
        "galaius drives native windows through Linux X11 (uinput input + maim/Xephyr capture). "
        "Browser automation works fully on this OS: use navigate / run_actions / screenshot with "
        "the default browser target (omit `target`). Track native macOS/Windows desktop support: "
        "https://github.com/AlanBlanchet/galaius/issues/24"
    )


# A process killed by the host (OOM) vs one that failed on its own terms look identical as a
# bare `rc=` number — the ambiguity a caller couldn't resolve when the sandbox X server died
# three times in one session with zero diagnostics (#84).
# Keyed by signal NAME, never by `signal.SIGKILL` and friends: those attributes don't exist on
# Windows, and this dict is built at import time, so naming them here made `import
# galaius.desktop.backend` raise AttributeError on Windows — taking the whole suite down at
# collection, invisibly to any Linux/macOS run. A name this platform lacks simply never matches.
_SIGNAL_CAUSE = {
    "SIGKILL": "SIGKILL — killed from outside; on a loaded host this is usually the "
               "OOM-killer, not a galaius fault",
    "SIGSEGV": "SIGSEGV — it crashed",
    "SIGABRT": "SIGABRT — it aborted",
    "SIGTERM": "SIGTERM — something asked it to stop",
    "SIGHUP": "SIGHUP — its controlling terminal went away",
}


def _exit_reason(returncode: int | None) -> str:
    """Human cause for a dead child: ``None`` (still running / never started), a decoded SIGNAL for
    a negative returncode, else the exit status. Shared by the sandbox health report."""
    if returncode is None:
        return "no exit status recorded"
    if returncode < 0:
        try:
            name = signal.Signals(-returncode).name
        except ValueError:
            return f"killed by signal {-returncode}"
        return _SIGNAL_CAUSE.get(name, f"killed by {name}")
    return f"exited rc={returncode}"


def _tail_file(path: str | None, limit: int) -> str:
    """Last ``limit`` bytes of a file, decoded — for surfacing a dead X server's / crashed app's own
    output in an error message. Empty string on any problem (best-effort diagnostics)."""
    if not path:
        return ""
    try:
        with open(path, "rb") as f:
            try:
                f.seek(-limit, os.SEEK_END)
            except OSError:
                f.seek(0)
            return f.read().decode("utf-8", "replace").strip()
    except OSError:
        return ""


def _frac_dark(gray, cutoff: int = 8) -> float:
    """Fraction of (near-)true-black pixels in an 8-bit grayscale PIL image, via its histogram
    (C-fast, no Python per-pixel loop). Cutoff is deliberately low: an unrendered GL buffer is
    *exactly* black (0,0,0), a real dark theme (#1e1e1e ≈ 30) sits well above it — so the
    repaint heuristic fires on the unrendered case without flagging a legitimately dark UI."""
    hist = gray.histogram()
    total = sum(hist) or 1
    return sum(hist[:cutoff]) / total


def _gl_unrendered(png: bytes, *, strip_fracs: tuple[float, ...] = (0.08, 0.12, 0.18),
                   hard: float = 0.9, body_max: float = 0.5) -> bool:
    """True when a nested GL-window capture looks like it never painted: the whole frame is
    near-black, or a black bottom strip sits over a rendered body — a blurred bottom nav
    (BottomNavigationBar / convex_bottom_bar ConvexAppBar) that software GL left black (#7/#8,
    #14-#20). Both clear after a repaint nudge. Black bar's height varies by toolkit, so scan a
    band of candidate strip fractions, not one fixed 12%. A genuinely dark theme has a dark body
    too, so the strip-only case demands a much lighter body — else every dark-UI capture would
    needlessly nudge (and reset its scroll)."""
    try:
        from PIL import Image

        gray = Image.open(io.BytesIO(png)).convert("L")
    except Exception:
        return False
    w, h = gray.size
    if not w or not h:
        return False
    if _frac_dark(gray) >= hard:
        return True
    for sf in strip_fracs:
        cut = int(h * (1 - sf))
        if cut <= 0 or cut >= h:
            continue
        strip = _frac_dark(gray.crop((0, cut, w, h)))
        body = _frac_dark(gray.crop((0, 0, w, cut)))
        if strip >= hard and body < body_max:
            return True
    return False




def _x11_screen_size(env: dict | None = None) -> tuple[int, int]:
    """Pixel size of an X display via xdotool (the display in ``env['DISPLAY']``).

    Note: on a multi-monitor display this returns only the *primary* monitor — use
    :func:`_x11_root_size` for the full extent a uinput pointer maps onto.
    """
    out = subprocess.run(
        ["xdotool", "getdisplaygeometry"], capture_output=True, text=True, env=env, check=True
    ).stdout.split()
    return int(out[0]), int(out[1])


def _x11_root_size(env: dict | None = None) -> tuple[int, int]:
    """Full X root extent across all monitors — the space a ``INPUT_PROP_DIRECT`` uinput
    device maps its absolute range onto. ``getdisplaygeometry`` gives only the primary
    monitor, so on a multi-head setup an absolute pointer would be mis-scaled in X. Reads
    ``xwininfo -root``; falls back to the primary size if xwininfo is unavailable."""
    try:
        out = subprocess.run(
            ["xwininfo", "-root"], capture_output=True, text=True, env=env, check=True
        ).stdout
        dims: dict[str, int] = {}
        for line in out.splitlines():
            stripped = line.strip()
            for key in ("Width:", "Height:"):
                if stripped.startswith(key):
                    dims[key] = int(stripped.split()[1])
        if "Width:" in dims and "Height:" in dims:
            return dims["Width:"], dims["Height:"]
    except (subprocess.CalledProcessError, FileNotFoundError, ValueError):
        pass
    return _x11_screen_size(env)




class DesktopBackend(ABC):
    """One desktop the agent drives: capture a frame, inject pointer/keyboard.

    Implementations:

    * the host desktop (``galaius.desktop.host.host_desktop()``) — the user's own screen:
      :class:`~galaius.desktop.x11.X11Display` on Linux X11, ``WindowsDesktop`` / ``MacDesktop``
      (:class:`PortableBackend`: pynput + mss) elsewhere. What ``target="screen"`` drives.
    * :class:`NestedBackend` — an **isolated** ``Xephyr`` display the agent owns (an
      ``X11Display`` that starts its own server), so a test — or a VM-like sandbox — never
      touches the user's real windows or cursor.
    * :class:`LocalBackend` — the real session through a ``/dev/uinput`` device (X11 + Wayland),
      used by the input probe.

    Coordinates are pixels in the *target's* screen space; convert other spaces in via
    :class:`galaius.frames.Frame`. ``click``/``drag``/``drag_circle`` are defined here
    on top of the ``move``/``mouse_down``/``mouse_up`` primitives each backend supplies.
    """

    @abstractmethod
    def capture(self) -> bytes:
        """PNG bytes of the whole target screen."""

    def capture_region(self, x: int, y: int, w: int, h: int) -> bytes:
        """PNG of one rectangle of the screen, in the same pixels input is sent in. Backends that
        can grab a region directly override this; the default crops a full grab."""
        return Framing(region=(x, y, w, h)).apply(self.capture())[0]

    def monitors(self) -> list[Monitor]:
        """The monitors of this desktop with their geometry — ``screen:<index>`` targets."""
        raise NotImplementedError(f"{type(self).__name__} cannot list monitors")

    def windows(self) -> list[HostWindow]:
        """The titled top-level windows on this desktop, for listing and ``wait_for window=``."""
        raise NotImplementedError(f"{type(self).__name__} cannot list windows")

    def active_window(self) -> HostWindow | None:
        """The window keyboard input goes to (the launcher that just opened), or None."""
        raise NotImplementedError(f"{type(self).__name__} cannot tell the active window")

    def pointer(self) -> tuple[int, int] | None:
        """Where the pointer is, in this desktop's input units — None when the OS will not say.
        Every capture API leaves the cursor out of the picture, so a watcher of this screen
        (`galaius.desktop.screen.session`) draws it from here."""
        return None

    @abstractmethod
    def move(self, x: float, y: float) -> None: ...

    @abstractmethod
    def mouse_down(self, button: str = "left") -> None: ...

    @abstractmethod
    def mouse_up(self, button: str = "left") -> None: ...

    def click(self, x: float, y: float, button: str = "left", count: int = 1) -> None:
        """Press+release ``button`` at (x, y) ``count`` times. A double-click is count=2: the same
        pair repeated at the same point, the gap inside the toolkit's double-click interval — two
        separate ``click`` calls never reliably coalesce into one (#116)."""
        self.move(x, y)
        for i in range(count):
            if i:
                time.sleep(MULTI_CLICK_GAP_MS / 1000)
            self.mouse_down(button)
            time.sleep(0.02)
            self.mouse_up(button)

    def drag(self, fx: float, fy: float, tx: float, ty: float, steps: int = 20) -> None:
        self.move(fx, fy)
        self.mouse_down()
        for i in range(1, steps + 1):
            self.move(fx + (tx - fx) * i / steps, fy + (ty - fy) * i / steps)
            time.sleep(0.01)
        self.mouse_up()
        self._settle_after_drag(tx, ty)

    def _settle_after_drag(self, x: float, y: float) -> None:
        """A no-op move at the drop point, right after the release (#136).

        A nested Electron/Chromium target can end a drag still believing the button is held: its
        internal mouse-capture tracking is reconciled by the NEXT motion/button event it
        receives, and our synthetic sequence ends exactly at ``mouse_up`` with nothing after it —
        so a webview that captured the pointer for the drag never sees the event that would tell
        it the button is up, and stays dead to every following click. One extra MotionNotify at
        the same point (button state now clear) costs nothing and flushes it. Best-effort: any
        backend that overrides ``move`` to raise on a redundant call degrades to the old
        (occasionally-stuck) behaviour rather than crashing the drag that just completed."""
        try:
            self.move(x, y)
        except Exception:
            pass

    def type_text(self, text: str) -> None:
        """Type a literal string into whatever currently has focus."""
        raise NotImplementedError(f"{type(self).__name__} cannot type text")

    def scroll(self, clicks: int, horizontal: bool = False) -> None:
        """Scroll the wheel along one axis. Vertical (default): positive up, negative down.
        Horizontal (``horizontal=True``): positive right, negative left."""
        raise NotImplementedError(f"{type(self).__name__} cannot scroll")

    def key(self, name: str) -> None:
        """Press a named key/chord (backend-specific name syntax)."""
        raise NotImplementedError(f"{type(self).__name__} cannot press keys")

    def capture_window(self, name: str) -> bytes:
        """PNG of one window by title — even if it's backgrounded/occluded.

        Defaults to a full-screen grab; backends that can target a single window
        (so a window behind others still captures correctly) override this.
        """
        return self.capture()

    def spawn(self, argv: list[str], cwd: str | None = None,
              env: dict[str, str] | None = None) -> subprocess.Popen:
        """Launch a process on this desktop (the caller manages its lifetime). ``env`` is merged
        OVER the environment this backend's children normally get — see :meth:`child_env` — so a
        ``FOO=bar app`` launch (#117) sets FOO without dropping the backend's own pins."""
        return subprocess.Popen(
            argv, cwd=cwd, env=self.child_env(env),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

    def child_env(self, env: dict[str, str] | None = None) -> dict[str, str]:
        """The environment a spawned child gets: this backend's base — the host's own for a real
        session — with the caller's ``env`` layered on top. The sandbox overrides the base."""
        return {**os.environ, **(env or {})}

    def start_video(self, name: str, fps: int) -> None:
        """Begin a non-blocking recording of one window — returns at once so the agent can drive
        actions during the capture, then call :meth:`stop_video` to export (#61/#62)."""
        raise NotImplementedError(f"{type(self).__name__} cannot record video sessions")

    def stop_video(self, name: str) -> bytes | None:
        """Stop the recording started by :meth:`start_video` and return its mp4 bytes, or None if no
        session was open for ``name``."""
        raise NotImplementedError(f"{type(self).__name__} cannot record video sessions")

    def is_recording(self, name: str) -> bool:
        return False

    def drag_circle(self, cx: float, cy: float, radius: float, steps: int = 24) -> None:
        """Press at ``(cx, cy)`` and orbit a circle of ``radius`` before releasing —
        e.g. grab a window's title bar and move it in a circle. Returns to the press
        point so a dragged window ends where it started (a closed loop)."""
        self.move(cx, cy)
        self.mouse_down()
        for i in range(steps + 1):
            angle = 2 * math.pi * i / steps
            self.move(cx + radius * math.cos(angle), cy + radius * math.sin(angle))
            time.sleep(0.01)
        self.move(cx, cy)
        self.mouse_up()
        self._settle_after_drag(cx, cy)

    def close(self) -> None:  # noqa: B027 — optional teardown
        pass

    def __enter__(self) -> "DesktopBackend":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class UinputDesktop(DesktopBackend):
    """The real session: :class:`UinputPointer` input + ``maim`` capture."""

    def __init__(self, screen_w: int | None = None, screen_h: int | None = None):
        if screen_w is None or screen_h is None:
            # The whole X root (all monitors) — the uinput DIRECT device maps onto it.
            screen_w, screen_h = _x11_root_size()
        self._pointer = UinputPointer(screen_w, screen_h)

    def capture(self) -> bytes:
        return subprocess.run(["maim"], capture_output=True, check=True).stdout

    def move(self, x: float, y: float) -> None:
        self._pointer.move(x, y)

    def mouse_down(self, button: str = "left") -> None:
        self._pointer.press(button)

    def mouse_up(self, button: str = "left") -> None:
        self._pointer.release(button)

    def scroll(self, clicks: int, horizontal: bool = False) -> None:
        self._pointer.scroll(clicks, horizontal=horizontal)

    def key(self, name: str) -> None:
        self._pointer.key(name)

    def type_text(self, text: str) -> None:
        self._pointer.type_text(text)

    def capture_window(self, name: str) -> bytes:
        """Grab one window by title via ``maim -i <id>`` on the real display.

        Resolves the id with ``xdotool search``. On X11 with a compositor (GNOME/KDE
        redirect every window to an offscreen pixmap) this captures correctly even when
        the window is occluded; on a bare non-compositing X11 the occluded region may
        show whatever covers it — the ``nested`` target avoids that entirely (the app is
        alone on its own display)."""
        found = subprocess.run(
            ["xdotool", "search", "--name", name], capture_output=True, text=True
        ).stdout.split()
        if not found:
            return self.capture()
        try:
            return subprocess.run(
                ["maim", "-i", found[0]], capture_output=True, check=True).stdout
        except subprocess.CalledProcessError:
            # A window that has died does not grab black — the grab fails outright, and this
            # raised a bare CalledProcessError naming a numeric id and nothing else.
            raise unreadable_window_error(name, int(found[0])) from None

    def close(self) -> None:
        self._pointer.close()


class LocalBackend(OwnScreen, UinputDesktop):
    """`UinputDesktop`, refused while this computer asks its owner something."""


class PortableBackend(DesktopBackend):
    """A cross-platform real-session backend — selected on **macOS / Windows**, where the
    Linux uinput/X11 path doesn't exist. Screen capture via **mss**, pointer + keyboard via
    **pynput**, both pure-Python and OS-native underneath (Quartz on macOS, Win32 SendInput/GDI
    on Windows, Xlib on Linux). Drives the whole virtual desktop in screen pixels, so
    ``target="screen"`` works everywhere; per-window targeting on macOS/Windows is a follow-up
    (mss/pynput don't enumerate windows). On macOS the process needs Screen-Recording (capture)
    + Accessibility (input) permission, granted once to the host terminal/app.

    Linux keeps :class:`LocalBackend` (deeper, works on X11 + Wayland); this is the portable
    fallback. Verifiable on Linux too (mss/pynput honour ``DISPLAY``), so the macOS/Windows
    behaviour is exercised in CI on real runners."""

    _BUTTONS = ("left", "right", "middle")
    # chord tokens → pynput Key attribute names. The X names (`Prior`, `Next`, `BackSpace`) are
    # here too: `DesktopWindow.press_key` translates every key to X spelling before any backend
    # sees it, so without them pageup raised on Windows / macOS.
    _KEYS = {
        "return": "enter", "enter": "enter", "tab": "tab", "esc": "esc", "escape": "esc",
        "space": "space", "backspace": "backspace", "delete": "delete", "del": "delete",
        "up": "up", "down": "down", "left": "left", "right": "right", "home": "home", "end": "end",
        "pageup": "page_up", "pagedown": "page_down", "prior": "page_up", "next": "page_down",
        "insert": "insert", "menu": "menu", "print": "print_screen", "pause": "pause",
        "capslock": "caps_lock", "ctrl": "ctrl", "control": "ctrl",
        "alt": "alt", "option": "alt", "shift": "shift", "cmd": "cmd", "command": "cmd",
        "super": "cmd", "meta": "cmd", "win": "cmd",
    }

    def __init__(self):
        try:
            import mss  # noqa: PLC0415 — optional cross-platform deps, present on macOS/Windows
            from pynput import keyboard, mouse  # noqa: PLC0415
        except ImportError as exc:
            raise RuntimeError(
                "the portable desktop backend (macOS/Windows) needs `mss` + `pynput` "
                "(`uv add mss pynput`)"
            ) from exc
        self._mss = mss
        self._mouse = mouse.Controller()
        self._Button = mouse.Button
        self._kbd = keyboard.Controller()
        self._Key = keyboard.Key
        with mss.mss() as sct:
            mon = sct.monitors[0]  # [0] = the full virtual screen across all monitors
        self.screen_w, self.screen_h = int(mon["width"]), int(mon["height"])

    def is_alive(self) -> bool:
        return True  # the real desktop is always there (no nested server to die)

    def capture(self) -> bytes:
        with self._mss.mss() as sct:
            whole = sct.monitors[0]  # [0] = the full virtual screen across all monitors
        return self.capture_region(whole["left"], whole["top"], whole["width"], whole["height"])

    def capture_region(self, x: int, y: int, w: int, h: int) -> bytes:
        """Grab a rectangle given in input units. On a Retina Mac mss returns 2x the pixels asked
        for while pynput positions in points, so the image is scaled back to ``w`` x ``h``: one
        image pixel = one pointer unit on every OS, or every click lands at twice the distance."""
        with self._mss.mss() as sct:
            shot = sct.grab({"left": x, "top": y, "width": w, "height": h})
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
        if img.size != (w, h):
            img = img.resize((w, h), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()

    def monitors(self) -> list[Monitor]:
        """mss's physical monitors (its [0] is the virtual union), numbered from 0 in mss's order.
        The OS gives mss no connector names, so each is called ``monitor<index>``."""
        with self._mss.mss() as sct:
            physical = sct.monitors[1:]
        return [
            Monitor(index=i, name=f"monitor{i}", x=m["left"], y=m["top"], w=m["width"], h=m["height"])
            for i, m in enumerate(physical)
        ]

    def move(self, x: float, y: float) -> None:
        self._mouse.position = (int(x), int(y))

    def pointer(self) -> tuple[int, int] | None:
        """pynput's own read of the cursor: ``GetCursorPos`` on Windows, Quartz on macOS."""
        spot = self._mouse.position
        return (int(spot[0]), int(spot[1])) if spot is not None else None

    def _button(self, name: str):
        return getattr(self._Button, name if name in self._BUTTONS else "left")

    def mouse_down(self, button: str = "left") -> None:
        self._mouse.press(self._button(button))

    def mouse_up(self, button: str = "left") -> None:
        self._mouse.release(self._button(button))

    def click(self, x: float, y: float, button: str = "left", count: int = 1) -> None:
        # pynput's own multi-click, not the base down/up loop: on macOS a double-click is recognised
        # by the click-state pynput stamps on each event ONLY inside this call — two separate
        # press/release pairs never read as one there (#116).
        self.move(x, y)
        self._mouse.click(self._button(button), count)

    def scroll(self, clicks: int, horizontal: bool = False) -> None:
        # pynput scroll(dx, dy): positive dy scrolls up, positive dx scrolls right.
        self._mouse.scroll(clicks, 0) if horizontal else self._mouse.scroll(0, clicks)

    def type_text(self, text: str) -> None:
        self._kbd.type(text)

    def _resolve_key(self, token: str):
        if len(token) == 1:
            return token  # a literal character
        name = self._KEYS.get(token.lower(), token.lower())
        resolved = getattr(self._Key, name, None)
        if resolved is None:
            # Falling back to the raw token made pynput TYPE the key's name as text — so
            # `key("f13")` wrote "f13" into the document instead of failing. Same silent-wrong
            # class as the uinput backend discarding an undeclared code (#115).
            raise ValueError(
                f"cannot send {token!r}: not a key this backend knows. Use a single character "
                "or a named key (enter, tab, esc, f1-f20, up/down/left/right, ctrl/shift/alt/cmd)."
            )
        return resolved

    def key(self, name: str) -> None:
        mods, final = _parse_chord(name)
        held = [self._resolve_key(m) for m in mods]
        target = self._resolve_key(final)
        for k in held:
            self._kbd.press(k)
        self._kbd.press(target)
        self._kbd.release(target)
        for k in reversed(held):
            self._kbd.release(k)


# Environment variables that let a toolkit auto-detect the HOST session and render THERE instead
# of on the sandbox's nested X display (#85). Qt prefers its wayland platform plugin whenever
# WAYLAND_DISPLAY is set, GTK follows GDK_BACKEND — so a Qt/GTK app inherited the user's compositor,
# ran perfectly, and NEVER appeared in the sandbox: no error, no window, indistinguishable from a
# slow first-run compile. Scrubbed as a CLASS, so a new toolkit's variable is one entry here.
_WAYLAND_ESCAPE_VARS = frozenset({
    "WAYLAND_DISPLAY",
    "WAYLAND_SOCKET",
    "QT_WAYLAND_SHELL_INTEGRATION",
    "MOZ_ENABLE_WAYLAND",
    "MOZ_DBUS_REMOTE",
    "ELECTRON_OZONE_PLATFORM_HINT",
    "CLUTTER_BACKEND",
    "OZONE_PLATFORM",
})

# Variables `xdg-open` reads to pick a DESKTOP-SPECIFIC opener (gio / kde-open / exo-open). While
# any of them is set it takes that branch and ignores $BROWSER entirely — so a sandboxed app's
# `webbrowser.open()` reached the user's REAL Chrome window and navigated it away (#83). Cleared so
# xdg-open falls to its generic branch, which honours the contained handler below.
_DESKTOP_DETECT_VARS = frozenset({
    "XDG_CURRENT_DESKTOP",
    "DESKTOP_SESSION",
    "KDE_FULL_SESSION",
    "GNOME_DESKTOP_SESSION_ID",
})

# Toolkit platform pins. Scrubbing alone leaves the choice to auto-detection; naming X11 explicitly
# makes "render on the sandbox display" the only reachable outcome.
_X11_PINS = {
    "QT_QPA_PLATFORM": "xcb",
    "GDK_BACKEND": "x11",
    "SDL_VIDEODRIVER": "x11",
    "XDG_SESSION_TYPE": "x11",
}


def sandbox_child_env(base: dict[str, str], display: str, shim_dir: str, *, card: bool = False) -> dict[str, str]:
    """The environment every sandboxed child gets: the host's, with the escapes closed.

    Pure so containment guarantees are testable without an X server. Three jobs: point the
    child at the nested DISPLAY and pin toolkits to X11 (#85), contain URL opening so it can't
    reach the user's browser (#83), and force software GL (a nested display has no usable
    hardware GL, so a GPU app renders black) unless ``card``: that display is the graphics card's.

    URL containment is done TWICE over, because ``$BROWSER`` alone isn't enough — verified live:
    ``xdg-open`` resolves the ``x-scheme-handler/https`` desktop association first, only
    consults ``$BROWSER`` if that finds nothing, so it still reached the host's Chrome. So the
    shim directory is also prepended to ``PATH``, intercepting the ``xdg-open`` binary itself no
    matter what the mime database says. ``$BROWSER`` still matters: Python's
    ``webbrowser.open()`` reads it before trying anything else.

    Deliberate limit: ``DBUS_SESSION_BUS_ADDRESS`` is left ALONE. Clearing it would close the
    xdg-desktop-portal route too, but galaius's own AT-SPI element detection rides that same
    bus, so a direct portal D-Bus call can still escape.
    """
    env = {k: v for k, v in base.items() if k not in _WAYLAND_ESCAPE_VARS | _DESKTOP_DETECT_VARS}
    env.update(_X11_PINS)
    env["DISPLAY"] = display
    env["BROWSER"] = f"{shim_dir}/sandbox-open"
    env["PATH"] = f"{shim_dir}:{base.get('PATH', '/usr/bin:/bin')}"
    if card:
        env.pop("LIBGL_ALWAYS_SOFTWARE", None)
    else:
        env.setdefault("LIBGL_ALWAYS_SOFTWARE", "1")  # an explicit global override still wins
    return env


# Written as a script rather than a `true`/no-op so the URL is not merely blocked but RECORDED:
# an agent clicking a "Report an issue" menu item then learns what the app tried to open instead
# of seeing nothing happen (#83).
_URL_RECORDER = """#!/bin/sh
# galaius sandbox URL handler — records what a sandboxed app tried to open instead of letting it
# reach the user's real browser (#83). Never launches anything on the host.
printf '%s\\n' "$@" >> @LOG@
exit 0
"""

# `gio` is a general-purpose tool, so it cannot be swallowed wholesale — only its `open`
# subcommand is a URL escape. Everything else is forwarded to the real binary, found by dropping
# the shim directory from PATH so the lookup cannot recurse into this script.
_GIO_SHIM = """#!/bin/sh
if [ "$1" = "open" ]; then
    shift
    printf '%s\\n' "$@" >> @LOG@
    exit 0
fi
PATH=$(printf '%s' "$PATH" | sed -e 's|^@DIR@:||') exec gio "$@"
"""

# Every well-known "open this URL/file on the desktop" entry point. A sandboxed app reaches the
# host through whichever of these its toolkit happens to call, so they are shimmed as a CLASS.
_URL_OPENER_NAMES = (
    "sandbox-open", "xdg-open", "sensible-browser", "x-www-browser", "www-browser",
    "gnome-open", "kde-open", "kde-open5", "exo-open",
)


def write_sandbox_url_shims(directory, log_path) -> str:
    """Create the sandbox's URL-opener shims and return the directory to prepend to ``PATH``.

    Every URL a sandboxed app tries to open is appended to ``log_path`` instead of reaching the
    user's desktop (surfaced by the launch/target tools)."""
    from pathlib import Path

    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    quoted_log = shlex.quote(str(log_path))
    recorder = _URL_RECORDER.replace("@LOG@", quoted_log)
    for name in _URL_OPENER_NAMES:
        shim = directory / name
        shim.write_text(recorder)
        shim.chmod(0o755)
    gio = directory / "gio"
    gio.write_text(_GIO_SHIM.replace("@LOG@", quoted_log).replace("@DIR@", str(directory)))
    gio.chmod(0o755)
    return str(directory)


#: What a sandbox window is called, and how we recognise our own X servers.
SANDBOX_TITLE = "galaius sandbox"


def nested_server_command(display: str, size: str, headless: bool) -> list[str]:
    """The nested X server command line: ``Xvfb`` when headless (runs in the
    background, no window — for CI/servers), else ``Xephyr`` (renders as a window on
    the real desktop so you can *watch* the agent act). Both give an isolated display
    the agent drives via ``DISPLAY=:N``."""
    if headless:
        return ["Xvfb", display, "-screen", "0", f"{size}x24", "-nolisten", "tcp"]
    # `-title` is undocumented in -help but honoured. Earns its place twice: the window on the
    # user's desktop says whose it is (several servers means several sandboxes, otherwise looks
    # like a leak), and it's a marker galaius CONTROLS — the plain flags below are exactly what
    # someone types by hand, so they could never tell our display from anyone else's.
    return ["Xephyr", display, "-title", f"{SANDBOX_TITLE} {display}",
            "-screen", size, "-br", "-ac", "-noreset", "-no-host-grab"]
