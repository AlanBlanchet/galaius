"""Screen sharing is switched on by a press on this computer's own screen, and by nothing else
(`galaius.desktop.screen.question`): no agent brings the question up, none of galaius's acts press it."""

import os
import shutil
import subprocess
import threading
import time
from datetime import UTC, datetime, timedelta

import pytest
from galaius_core import ScreenAllowance

from galaius.account.caller import Caller
from galaius.cli.commands import screen as commands
from galaius.desktop import host
from galaius.desktop.backend import LocalBackend
from galaius.desktop.screen import question as asked
from galaius.desktop.screen.held import HeldScreen, OwnScreen, ScreenAsking
from galaius.desktop.screen.question import QuestionWords, ScreenQuestion
from galaius.desktop.screen.switch import ScreenSwitch
from galaius.desktop.window import DesktopWindow
from galaius.desktop.x11 import X11Display

EN = QuestionWords.by_language["en"]
drawn = pytest.mark.skipif(not (shutil.which("Xvfb") and shutil.which("xdotool")), reason="needs Xvfb and xdotool")


@pytest.fixture
def person(monkeypatch, tmp_path) -> pytest.MonkeyPatch:
    """The person's own terminal, on a computer whose settings live in `tmp_path`."""
    for name in ("GALAIUS_RUN_ID", *Caller.THREAD):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(Caller, "scope_run", classmethod(lambda cls, pid: None))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    return monkeypatch


@pytest.fixture
def display(person):
    server = subprocess.Popen(["Xvfb", "-displayfd", "1", "-screen", "0", "1280x800x24"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    name = ":" + server.stdout.readline().strip()
    person.setenv("DISPLAY", name)
    person.delenv("XDG_SESSION_TYPE", raising=False)
    host.host_desktop.cache_clear()
    yield name
    host.host_desktop.cache_clear()
    server.terminate()
    server.wait(5)


def xdotool(*words: str) -> str:
    """The person's own hand: not galaius's."""
    return subprocess.run(["xdotool", *words], capture_output=True, text=True).stdout


def up() -> tuple[int, int, int, int]:
    """The window's rectangle, once it is on screen."""
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if (found := xdotool("search", "--onlyvisible", "--name", "^Galaius$").split()):
            said = dict(line.split("=") for line in xdotool("getwindowgeometry", "--shell", found[0]).splitlines())
            if int(said["WIDTH"]) > 100:
                return int(said["X"]), int(said["Y"]), int(said["WIDTH"]), int(said["HEIGHT"])
        time.sleep(0.05)
    raise AssertionError("the question never came up")


def asking(ask) -> tuple[threading.Thread, list[ScreenAllowance]]:
    answers: list[ScreenAllowance] = []
    thread = threading.Thread(target=lambda: answers.append(ask()), daemon=True)
    thread.start()
    return thread, answers


def spot(window: tuple[int, int, int, int]) -> tuple[int, int]:
    """On the button that does it: the window's lower right."""
    x, y, width, height = window
    return x + width - 45, y + height - 38


@pytest.mark.parametrize("sign", ["GALAIUS_RUN_ID", *Caller.THREAD, "a run's scope, its variables dropped"])
@pytest.mark.parametrize("command", [lambda: commands.screen_on(), lambda: commands.screen_on(hours=0), lambda: commands.screen_switch()])
def test_an_agent_brings_no_question_up(person, sign: str, command) -> None:
    if sign.isupper():
        person.setenv(sign, "0e40651a")
    else:
        person.setattr(Caller, "scope_run", classmethod(lambda cls, pid: "0e40651a"))
    person.setattr(asked.subprocess, "run", lambda *_words, **_options: pytest.fail("a window was started"))
    with pytest.raises(SystemExit, match="never by an agent"):
        command()
    assert not ScreenSwitch().live()


def test_no_window_means_no_sharing(person, tmp_path) -> None:
    broken = tmp_path / "python"
    broken.write_text("#!/bin/sh\nexit 4\n")  # the press's own code, from something that never drew
    broken.chmod(0o755)
    with pytest.raises(RuntimeError, match="tkinter"):
        ScreenQuestion(interpreters=(str(broken),)).turn_on()
    assert not ScreenSwitch().live() and not HeldScreen.asking()


@pytest.mark.parametrize("backend", [host.X11Desktop, host.WindowsDesktop, host.MacDesktop, LocalBackend])
def test_every_act_on_the_real_screen_looks_first(backend) -> None:
    for act in ("move", "mouse_down", "click", "scroll", "type_text", "key"):
        assert getattr(backend, act) is getattr(OwnScreen, act), f"{backend.__name__}.{act}"


@drawn
def test_a_press_here_turns_it_on_and_nothing_of_galaius_can_press_it(display) -> None:
    thread, answers = asking(lambda: ScreenQuestion(words=EN).turn_on())
    x, y = spot(up())
    xdotool("mousemove", str(x), str(y), "click", "1")  # a click meant for what was there before the question
    time.sleep(0.3)
    assert thread.is_alive() and not ScreenSwitch().live(), "it must not be pressable as it appears"
    time.sleep(ScreenQuestion.WAIT_MS / 1000)

    desktop = host.host_desktop()
    for act in (lambda: desktop.click(x, y), lambda: desktop.click(x, y, count=2), lambda: desktop.key("Return"), lambda: desktop.type_text(" "),
                lambda: desktop.drag(x, y, x + 5, y)):
        with pytest.raises(ScreenAsking):
            act()
    import asyncio

    with pytest.raises(ScreenAsking):
        asyncio.run(DesktopWindow._run("xdotool", "click", "1"))
    assert ScreenQuestion(words=EN).turn_on().live() is False, "a second question never comes up beside the first"
    assert thread.is_alive() and not ScreenSwitch().live()

    xdotool("mousemove", str(x), str(y), "click", "1")
    thread.join(10)
    allowance = ScreenSwitch().read()
    assert answers and answers[0].live() and allowance.live()
    assert timedelta(hours=7, minutes=59) < allowance.until - datetime.now(UTC) <= timedelta(hours=ScreenAllowance.DEFAULT_HOURS)
    desktop.move(10, 10)  # answered: galaius acts again
    assert desktop.pointer() == (10, 10)


@drawn
@pytest.mark.parametrize("act", ["type", "click", "type in a window", "click in a window"])
def test_what_galaius_was_doing_when_it_comes_up_stops_there(display, person, act: str) -> None:
    """A long text or many clicks begun before the question: filler until its button wakes, then the press."""
    import asyncio

    desktop, text, refused = host.host_desktop(), "a" * 250 + "\t " * 20, []
    # Where the button will be, the pointer already there.
    xdotool("mousemove", "760", "380")
    window = DesktopWindow.model_construct(wid=1, name="its window")

    async def nothing(*_words) -> None: ...

    person.setattr(DesktopWindow, "_focus", nothing)
    person.setattr(DesktopWindow, "_activate", nothing)
    person.setattr(DesktopWindow, "_mousemove", nothing)
    person.setattr(DesktopWindow, "_input_xy", lambda self, x, y: (x, y))
    begun = {"type": lambda: desktop.type_text(text), "click": lambda: desktop.click(760, 380, count=400),
             "type in a window": lambda: asyncio.run(window.type_text(text)), "click in a window": lambda: asyncio.run(window.click(760, 380, count=400))}[act]

    def going() -> None:
        try:
            begun()
        except ScreenAsking:
            refused.append(True)

    busy = threading.Thread(target=going, daemon=True)
    busy.start()
    time.sleep(0.3)
    assert busy.is_alive(), "it must still be at it when the question comes up"
    thread, answers = asking(lambda: ScreenQuestion(words=EN).turn_on())
    up()
    busy.join(5)
    assert refused == [True]
    time.sleep(ScreenQuestion.WAIT_MS / 1000 + 0.5)
    assert not ScreenSwitch().live()
    xdotool("search", "--name", "^Galaius$", "windowfocus")
    xdotool("key", "Escape")
    thread.join(10)
    assert answers and not answers[0].live()


def test_a_look_never_reads_as_a_question_nor_costs_one(person) -> None:
    HeldScreen.path().parent.mkdir(parents=True, exist_ok=True)
    os.close(HeldScreen.hold())
    over, false = threading.Event(), []

    def looking() -> None:
        while not over.is_set():
            false.append(HeldScreen.asking())

    lookers = [threading.Thread(target=looking, daemon=True) for _ in range(4)]
    for looker in lookers:
        looker.start()
    time.sleep(0.5)
    alone = any(false)
    held = [HeldScreen.hold() for _ in range(20) if not time.sleep(0.01)]
    over.set()
    assert not alone and held[0] is not None


def test_a_service_nobody_answers_for_cannot_ask_from_a_terminal(person) -> None:
    person.setattr(Caller, "unowned", lambda self: True)
    person.setattr(asked.subprocess, "run", lambda *_words, **_options: pytest.fail("a window was started"))
    with pytest.raises(SystemExit, match="never by an agent"):
        commands.screen_on()


@drawn
@pytest.mark.parametrize("answer", ["Escape", "Return", "space", "nobody"])
def test_every_other_end_is_a_no(display, person, answer: str) -> None:
    person.setattr(ScreenQuestion, "WAIT_MS", 100)
    person.setattr(ScreenQuestion, "GONE_MS", 2_000 if answer == "nobody" else 60_000)
    thread, answers = asking(lambda: ScreenQuestion(words=EN).turn_on())
    window = up()
    time.sleep(0.5)
    if answer != "nobody":
        xdotool("mousemove", str(window[0] + 5), str(window[1] + 5))
        xdotool("search", "--name", "^Galaius$", "windowfocus")
        xdotool("key", answer)
    thread.join(15)
    assert answers and not answers[0].live() and not ScreenSwitch().live()


@drawn
def test_while_it_is_shared_the_same_row_asks_to_stop(display) -> None:
    ScreenSwitch().turn_on()
    thread, answers = asking(ScreenQuestion(words=EN).change)
    x, y = spot(up())
    time.sleep(ScreenQuestion.WAIT_MS / 1000 + 0.5)
    xdotool("mousemove", str(x), str(y), "click", "1")
    thread.join(10)
    assert answers and not answers[0].live() and ScreenSwitch().read().reason == "sharing_off"


@drawn
def test_a_display_of_its_own_goes_on_meanwhile(display) -> None:
    held = HeldScreen.hold()
    try:
        X11Display(display).move(20, 20)  # a sandbox's own class: never the screen the person sits at
        assert X11Display(display).pointer() == (20, 20)
    finally:
        os.close(held)
