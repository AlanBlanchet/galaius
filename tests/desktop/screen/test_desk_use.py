"""An act on an application of the person's own desktop is refused while they work there, and leaves everything as it was; it is done
when they are away, when they asked for it, and on a display nobody sits at."""

import shutil
import sys
import threading
import time
from collections.abc import Awaitable, Callable, Iterator

import pytest

from galaius.account.caller import Caller
from galaius.desktop.screen.at_work import OwnDesk, PersonAtWork
from galaius.desktop.window import DesktopWindow
from galaius.server import targets
from tests.support.desktop import desktop_window
from tests.support.x11_desktop import BLUE, GREEN, RED, Desktop, x_server

pytestmark = [
    pytest.mark.skipif(sys.platform != "linux", reason="windows are driven one by one on X11 only"),
    pytest.mark.skipif(not all(map(shutil.which, ("Xvfb", "Xephyr", "xdotool"))), reason="needs Xvfb, Xephyr and xdotool"),
]

if sys.platform == "linux":
    from Xlib import X, display
    from Xlib.ext import xtest

ACTS: dict[str, Callable[[DesktopWindow], Awaitable[object]]] = {
    "click": lambda window: window.click(20, 20),
    "double click": lambda window: window.click(20, 20, count=2),
    "type": lambda window: window.type_text("hello"),
    "key": lambda window: window.press_key("Escape"),
    "scroll": lambda window: window.scroll(20, 20, "down", 1),
    "drag": lambda window: window.drag(20, 20, 40, 40, 2),
    "hover": lambda window: window.hover(20, 20),
    "resize": lambda window: window.resize(300, 200),
}


class Person:
    """Somebody at the keyboard and mouse of the display the desktop is shown on."""

    def __init__(self, name: str) -> None:
        self.display, self.x = display.Display(name), 700

    def moves(self) -> None:
        self.x += 3
        xtest.fake_input(self.display, X.MotionNotify, x=self.x, y=500)
        self.display.sync()
        time.sleep(0.15)


@pytest.fixture
def forget(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in ("_acted", "_seen"):
        monkeypatch.setattr(OwnDesk, name, float("-inf"))
    yield
    OwnDesk._leave()


@pytest.fixture
def desk(monkeypatch: pytest.MonkeyPatch, forget: None) -> Iterator[tuple[Desktop, Person]]:
    for variable in ("XAUTHORITY", "WAYLAND_DISPLAY"):
        monkeypatch.delenv(variable, raising=False)
    with x_server() as outer, x_server("1200x760x24", inside=outer) as name:
        monkeypatch.setenv("DISPLAY", name)
        desktop, person = Desktop(name, compositor=True), Person(outer)
        try:
            yield desktop, person
        finally:
            OwnDesk._leave()
            desktop.end()
            person.display.close()


def _app(desktop: Desktop, *, asked: bool = False) -> DesktopWindow:
    window = desktop_window("App", wid=desktop.window(120, 100, 400, 300, RED, GREEN), w=400, h=300)
    window._asked = asked
    return window


@pytest.mark.asyncio
@pytest.mark.parametrize("act", ACTS.values(), ids=ACTS)
async def test_an_act_leaves_the_person_who_works_alone(desk: tuple[Desktop, Person], act: Callable[[DesktopWindow], Awaitable[object]]) -> None:
    desktop, person = desk
    window = _app(desktop)
    desktop.window(60, 50, 700, 600, BLUE, BLUE)
    person.moves()
    before = desktop.standing()
    with pytest.raises(PersonAtWork, match="launch_app.*nested:.*screen:window:App"):
        await act(window)
    assert desktop.standing() == before
    window._asked = True
    await act(window)


@pytest.mark.asyncio
async def test_an_act_they_asked_for_hides_nobody(desk: tuple[Desktop, Person]) -> None:
    desktop, person = desk
    window = _app(desktop, asked=True)
    person.moves()
    for _ in range(3):
        await window.click(20, 20)
    window._asked = False
    with pytest.raises(PersonAtWork):
        await window.click(20, 20)
    OwnDesk._leave()   # a minute without an act: the next watch starts from what X says, whose last input is galaius's
    with pytest.raises(PersonAtWork):
        await window.click(20, 20)


@pytest.mark.asyncio
async def test_a_batch_begun_while_they_are_away_stops_when_they_are_back(desk: tuple[Desktop, Person], monkeypatch: pytest.MonkeyPatch) -> None:
    desktop, person = desk
    window = _app(desktop)
    person.moves()
    monkeypatch.setattr(OwnDesk, "AWAY_SECONDS", 1.0)
    time.sleep(1.2)
    for _ in range(5):
        await window.click(20, 20)   # galaius's own input keeps nobody at work
    person.moves()
    with pytest.raises(PersonAtWork):
        await window.type_text("hello")


@pytest.mark.asyncio
@pytest.mark.parametrize("act", [lambda window: window.scroll(20, 20, "down", 400), lambda window: window.drag(20, 20, 60, 60, 400)], ids=["scroll", "drag"])
async def test_a_long_act_stops_under_their_hand(desk: tuple[Desktop, Person], monkeypatch: pytest.MonkeyPatch, act: Callable[[DesktopWindow], Awaitable[object]]) -> None:
    desktop, person = desk
    window = _app(desktop)
    monkeypatch.setattr(OwnDesk, "AWAY_SECONDS", 2.0)
    person.moves()
    time.sleep(2.2)
    back = threading.Timer(1.0, person.moves)
    back.start()
    root, stood, run = display.Display(), {}, DesktopWindow._run

    async def noted(*args: str) -> object:
        """Where the pointer stands as each command starts, by its name."""
        at = root.screen().root.query_pointer()
        stood[args[1]] = (at.root_x, at.root_y)
        return await run(*args)

    monkeypatch.setattr(DesktopWindow, "_run", staticmethod(noted))
    began = time.monotonic()
    with pytest.raises(PersonAtWork):
        await act(window)
    assert time.monotonic() - began < 4
    assert not root.screen().root.query_pointer().mask & X.Button1Mask, "the button is let go"
    root.close()
    assert stood.get("mouseup") == stood.get("mousedown"), "let go where it was taken"


@pytest.mark.asyncio
async def test_an_act_they_asked_for_is_noted_with_the_run_that_asks(desk: tuple[Desktop, Person], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The shared server answers every run: its own environment names none of them."""
    desktop, person = desk
    monkeypatch.setattr(Caller, "environ", classmethod(lambda cls: {"GALAIUS_RUN_ID": "run-of-the-caller"}))
    person.moves()
    with caplog.at_level("INFO", logger="galaius"):
        await _app(desktop, asked=True).press_key("Escape")
    assert "run-of-the-caller" in caplog.text


@pytest.mark.asyncio
async def test_the_watch_ends_a_while_after_the_last_act(desk: tuple[Desktop, Person], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(OwnDesk, "_WATCHED_SECONDS", 0.2)
    monkeypatch.setattr(OwnDesk, "_TURN_SECONDS", 0.05)
    assert OwnDesk.in_use()
    until = time.monotonic() + 5
    while OwnDesk._hands is not None and time.monotonic() < until:
        time.sleep(0.05)
    assert OwnDesk._hands is None and not [thread for thread in threading.enumerate() if thread.name == "person-at-work" and thread.is_alive() and time.sleep(0.2)]


def test_a_display_nobody_sits_at_is_free(monkeypatch: pytest.MonkeyPatch, forget: None) -> None:
    with x_server() as name:
        monkeypatch.setenv("DISPLAY", name)
        assert not OwnDesk.in_use()
        OwnDesk._leave()
    monkeypatch.setenv("DISPLAY", name)
    assert not OwnDesk.in_use(), "gone: the act itself fails there"


@pytest.mark.parametrize(("target", "asked"), [("App", False), ("screen:window:App", True), ("Screen:Window: App", True), ("screen:window:wid:7", True)])
def test_only_the_explicit_target_says_the_person_asked(monkeypatch: pytest.MonkeyPatch, target: str, asked: bool) -> None:
    monkeypatch.setattr(targets, "_desktop_unsupported", lambda *_: None)
    monkeypatch.setattr(DesktopWindow, "all", classmethod(lambda cls: [desktop_window("App", wid=7)]))
    window, browser, error = targets._resolve_target(target, "default")
    assert browser is None and error is None and window.name == "App" and window._asked is asked
