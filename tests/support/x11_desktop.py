"""A small X11 desktop of a test's own (Xvfb): a window manager that raises and focuses a window on request, as GNOME's and KDE's
do, keeping each window's picture (a compositor) or not, and two windows, one covered by the other."""

import os
import subprocess
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import NamedTuple

RED, GREEN, BLUE = (255, 0, 0), (0, 255, 0), (0, 0, 255)


def _colour(rgb: tuple[int, int, int]) -> int:
    return rgb[0] << 16 | rgb[1] << 8 | rgb[2]


class Standing(NamedTuple):
    """What looking must leave alone."""

    active: int
    focus: int
    order: tuple[int, ...]
    pointer: tuple[int, int]


class Desktop:
    def __init__(self, name: str, *, compositor: bool) -> None:
        from Xlib import X, Xatom, display
        from Xlib.ext import composite

        self.X, self.display = X, display.Display(name)
        self.root = self.display.screen().root
        self.active_atom = self.display.intern_atom("_NET_ACTIVE_WINDOW")
        self.root.change_property(self.display.intern_atom("_NET_SUPPORTED"), Xatom.ATOM, 32, [self.active_atom])
        self.root.change_attributes(event_mask=X.SubstructureNotifyMask | X.SubstructureRedirectMask)
        if compositor:
            self.root.composite_redirect_subwindows(composite.RedirectManual)
        self.display.sync()
        self.apps = display.Display(name)   # the applications' own connection
        self.painted: dict[int, tuple[object, tuple[int, int, int]]] = {}
        self._ended = threading.Event()
        self._threads = [threading.Thread(target=self._serve, args=(which, act), daemon=True)
                         for which, act in ((self.display, self._manage), (self.apps, self._paint))]
        for thread in self._threads:
            thread.start()

    def _serve(self, connection, act) -> None:
        while not self._ended.wait(0.005):
            while connection.pending_events():
                act(connection.next_event())

    def _manage(self, event) -> None:
        if event.type == self.X.MapRequest:
            event.window.map()
            self.activate(event.window)
        elif event.type == self.X.ClientMessage and event.client_type == self.active_atom:
            self.activate(event.window)

    def activate(self, window) -> None:
        from Xlib import Xatom

        window.configure(stack_mode=self.X.Above)
        self.display.set_input_focus(window, self.X.RevertToParent, self.X.CurrentTime)
        self.root.change_property(self.active_atom, Xatom.WINDOW, 32, [window.id])
        self.display.sync()

    def _paint(self, event) -> None:
        """An application draws when its window is uncovered, not before: a square in its own colour's middle."""
        if event.type == self.X.Expose and event.window.id in self.painted:
            pen, _ = self.painted[event.window.id]
            event.window.fill_rectangle(pen, 100, 100, 100, 100)
            self.apps.flush()

    def window(self, x: int, y: int, w: int, h: int, ground: tuple[int, int, int], square: tuple[int, int, int], *, frame: int = 0) -> int:
        """A window shown on top and drawn by its application; `frame`: how thick a frame around it the window manager drew."""
        root, depth = self.apps.screen().root, self.apps.screen().root_depth
        outer = parent = root.create_window(x, y, w + 2 * frame, h + 2 * frame, 1, depth, background_pixel=0) if frame else None
        window = (parent or root).create_window(*((frame, frame) if frame else (x, y)), w, h, 0 if frame else 1, depth, background_pixel=_colour(ground), event_mask=self.X.ExposureMask)
        window.set_wm_name(f"window {ground}")
        self.painted[window.id] = (window.create_gc(foreground=_colour(square)), square)
        window.map()
        (outer or window).map()
        self.apps.sync()
        threading.Event().wait(0.3)
        return window.id

    def close(self, wid: int) -> None:
        self.apps.create_resource_object("window", wid).destroy()
        self.apps.sync()

    def minimise(self, wid: int) -> None:
        self.apps.create_resource_object("window", wid).unmap()
        self.apps.sync()

    def standing(self) -> Standing:
        spot, active = self.root.query_pointer(), self.root.get_full_property(self.active_atom, self.X.AnyPropertyType)
        focus = self.display.get_input_focus().focus
        return Standing(active=active.value[0], focus=getattr(focus, "id", focus), order=tuple(child.id for child in self.root.query_tree().children),
                        pointer=(spot.root_x, spot.root_y))

    def end(self) -> None:
        self._ended.set()
        for thread in self._threads:
            thread.join(timeout=5)
        self.apps.close()
        self.display.close()


@contextmanager
def x_server(size: str = "1280x800x24", *, inside: str | None = None) -> Iterator[str]:
    """An Xvfb of its own, on a display number it picks itself; `inside` another display: a Xephyr there, whose keyboard and mouse
    are that display's, as a person's are devices and not simulated ones."""
    read, write = os.pipe()
    kind = ["Xephyr", "-screen", size.rsplit("x", 1)[0]] if inside else ["Xvfb", "-screen", "0", size]
    server = subprocess.Popen([*kind, "-displayfd", str(write), "-nolisten", "tcp", "-noreset"], pass_fds=(write,),
                              env={**os.environ, "DISPLAY": inside or ""}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    os.close(write)
    try:
        with os.fdopen(read) as said:
            yield f":{said.readline().strip()}"
    finally:
        server.terminate()
        server.wait(timeout=10)
