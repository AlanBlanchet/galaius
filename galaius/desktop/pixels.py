"""A window of the person's own display, read as it draws itself: covered by others, partly off the screen or not. Looking takes
nothing from the person at that computer (owner 2026-12-27: « independant from the user »): no window is raised, no focus moves, no
pointer. An X screen grab reads the framebuffer, where a covered window is not; the pixels come from the Composite extension, which
keeps each redirected window's whole picture beside it. Under a compositing desktop (GNOME, KDE) every window has one; without a
compositor this asks for it while it reads, in the mode that leaves what the screen shows as it was."""

import contextlib
import threading
import time
from typing import Self

from PIL import Image

from galaius.desktop.video import RawVideo

#: Rows asked at once: python-xlib joins a reply piece by piece, so one 1920x1080 reply took 155 ms and strips of it 50.
_STRIP = 64
#: How long a window asked to keep its picture just now gets to draw the part others cover, and how often that is looked at.
_SETTLE_SECONDS, _SETTLE_STEP = 0.6, 0.08


class Unreadable(RuntimeError):
    """This window's own pixels cannot be read; the message says why. `gone`: X knows no such window any more."""

    def __init__(self, why: str, *, gone: bool = False) -> None:
        super().__init__(why)
        self.gone = gone


class WindowPixels:
    """One window, read as often as asked over one X connection of its own. A context manager: what it asked of X ends with it."""

    def __init__(self, wid: int, display: str | None = None) -> None:
        from Xlib import display as xdisplay  # noqa: PLC0415 — Linux-only dependency
        from Xlib import error as xerror  # noqa: PLC0415

        try:
            self._x = xdisplay.Display(display)
        except (xerror.DisplayError, xerror.ConnectionClosedError, OSError) as error:
            raise Unreadable(f"no X11 display to read it from ({error})") from None
        self._errors: list[object] = []
        self._x.set_error_handler(lambda error, _request: self._errors.append(error))
        self._window = self._x.create_resource_object("window", wid)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        with contextlib.suppress(Exception):  # the X server may be gone, and with it everything held there
            self._x.close()

    def frame(self) -> Image.Image:
        """The window's picture now, its own size."""
        from Xlib import error as xerror  # noqa: PLC0415 — Linux-only dependency

        for last in (False, True):
            try:
                return self._read()
            except (xerror.BadWindow, xerror.BadDrawable):
                raise Unreadable("it closed", gone=True) from None
            except xerror.ConnectionClosedError:
                raise Unreadable("the X11 display went away", gone=True) from None
            except xerror.XError as error:  # resized or restacked between two questions: asked once more
                if last:
                    raise Unreadable(f"X would not hand over its pixels ({type(error).__name__})") from None
        raise AssertionError("unreachable")

    def _read(self) -> Image.Image:
        from Xlib import X  # noqa: PLC0415 — Linux-only dependency

        if not self._x.has_extension("Composite"):
            raise Unreadable("this X11 display has no Composite extension")
        if self._window.get_attributes().map_state != X.IsViewable:
            raise Unreadable("it is minimised or on another workspace, so it draws nothing")
        outer = self._outermost()
        if (picture := self._kept(outer)) is None:
            self._ask(outer)
            if (picture := self._kept(outer)) is None:
                raise Unreadable("X keeps no picture of it")
            self._settle(outer)
            picture = self._kept(outer) or picture
        return self._copy(outer, picture)

    def _outermost(self):
        """The window the screen stacks: this one, or the window manager's frame around it."""
        root, window = self._x.screen().root, self._window
        while (parent := window.query_tree().parent) and parent.id != root.id:
            window = parent
        return window

    def _kept(self, outer):
        """X's own picture of `outer`, None when it keeps none."""
        self._errors.clear()
        picture = outer.composite_name_window_pixmap()
        self._x.sync()
        return None if self._errors else picture

    def _ask(self, outer) -> None:
        from Xlib.ext import composite  # noqa: PLC0415 — Linux-only dependency

        outer.composite_redirect_window(composite.RedirectAutomatic)
        self._x.sync()

    def _settle(self, outer) -> None:
        """Until two reads agree: a window whose picture is asked for draws its covered part only then."""
        until, before = time.monotonic() + _SETTLE_SECONDS, None
        while time.monotonic() < until:
            time.sleep(_SETTLE_STEP)
            if (picture := self._kept(outer)) is None or (now := self._copy(outer, picture).tobytes()) == before:
                return
            before = now

    def _copy(self, outer, picture) -> Image.Image:
        """The window's part of `picture`, copied at once inside X (one moment, never half of two), then read in strips."""
        from Xlib import X  # noqa: PLC0415 — Linux-only dependency

        size, frame = self._window.get_geometry(), outer.get_geometry()
        if frame.depth not in (24, 32):
            raise Unreadable(f"its colours are {frame.depth} bits deep")
        corner = outer.translate_coords(self._window, 0, 0)
        mine = outer.create_pixmap(size.width, size.height, frame.depth)
        pen = mine.create_gc()
        try:
            self._errors.clear()
            mine.copy_area(pen, picture, corner.x + frame.border_width, corner.y + frame.border_width, size.width, size.height, 0, 0)
            rows = b"".join(mine.get_image(0, y, size.width, min(_STRIP, size.height - y), X.ZPixmap, 0xFFFFFFFF).data
                            for y in range(0, size.height, _STRIP))
            if self._errors:
                raise self._errors[0]
        finally:
            pen.free()
            mine.free()
            picture.free()
        return Image.frombytes("RGB", (size.width, size.height), rows, "raw", "BGRX")


class WindowVideo:
    """A window's own pixels recorded from now until `stop`, at `fps`, covered or not. A window that closes ends the pictures there;
    one resized keeps the size it started with (cut or padded)."""

    def __init__(self, wid: int, fps: int) -> None:
        self._pixels, self._fps = WindowPixels(wid), max(1, fps)
        try:
            self._first = self._pixels.frame()
            self._video = RawVideo(self._first.size, self._fps)
        except BaseException:
            self._pixels.__exit__()
            raise
        self._ended = threading.Event()
        self._thread = threading.Thread(target=self._record, name="window-video", daemon=True)
        self._thread.start()

    def _record(self) -> None:
        picture, started, written = self._first, time.monotonic(), 0
        with self._pixels:
            while True:
                # Behind time (a busy computer), the last picture stands for the ones missed: the clip lasts as long as what it shows.
                due = int((time.monotonic() - started) * self._fps) + 1
                for _ in range(due - written):
                    if not self._video.write(picture):
                        return
                written = max(written, due)
                if self._ended.wait(max(0.0, started + written / self._fps - time.monotonic())):
                    return
                try:
                    picture = self._pixels.frame()
                except Unreadable:
                    return

    def stop(self) -> bytes:
        self._ended.set()
        self._thread.join(timeout=10)
        return self._video.stop()
