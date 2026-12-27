"""The tray icon drawn by the native program (`rust/front/src/tray`), read and clicked as a panel does, on a session bus of its own."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

if sys.platform != "linux":
    pytest.skip("the D-Bus StatusNotifierItem is Linux's", allow_module_level=True)

from jeepney import DBusAddress, MessageType, new_method_call, new_method_return
from jeepney.bus_messages import message_bus
from jeepney.io.blocking import open_dbus_connection

from galaius.machine.presence import Presence, PresenceFiles
from galaius.machine.tray import linux
from galaius.machine.tray.native import NativeTray
from galaius.machine.tray.view import TrayPicture, TrayView
from galaius.machine.tray.words import TrayWords
from tests.machine.connection.test_native_link import FRONT, native

WORDS = TrayWords.by_language["fr"]


@pytest.fixture
def bus(monkeypatch):
    daemon = subprocess.Popen(["dbus-daemon", "--session", "--nofork", "--print-address=1"], stdout=subprocess.PIPE, text=True)
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", daemon.stdout.readline().strip())
    with open_dbus_connection(bus="SESSION") as panel:
        yield panel
    daemon.terminate()
    daemon.wait(10)


def apart(ours: bytes, theirs: bytes) -> float:
    """How far apart two pictures of 32-bit ARGB are as they show: the mean of what differs, a byte of 255, over what either draws."""
    def shows(picture: bytes, at: int) -> list[float]:
        return [picture[at], *(picture[at + of] * picture[at] / 255 for of in (1, 2, 3))]

    seen = [at for at in range(0, len(ours), 4) if ours[at] or theirs[at]]
    return sum(abs(a - b) for at in seen for a, b in zip(shows(ours, at), shows(theirs, at), strict=True)) / (4 * len(seen))


@native
def test_a_panel_reads_the_native_icon_and_menu_and_a_click_does_its_one_thing(bus, tmp_path: Path) -> None:
    files, asked = PresenceFiles(folder=tmp_path), tmp_path / "asked"
    presence = Presence(link="connected", runs=2, pc="my_pc", page="https://example.com/#data?computer=1", screen=True)
    files.write(presence)
    held = files.hold()
    service = [sys.executable, "-c", f"import sys; open({str(asked)!r}, 'a').write(sys.argv[1])"]
    icon = NativeTray(files=tmp_path, words=WORDS, runtime=tmp_path, settings=tmp_path / "config.env", again=["false"], start=[*service, "start "], stop=[*service, "stop "], screen=[*service, "screen "])
    program = subprocess.Popen([FRONT, "machine", "tray", icon.model_dump_json()], env={**os.environ, "GALAIUS_RUNTIMES": str(tmp_path / "none")})
    names: list[str] = []

    def heard(until) -> None:
        deadline = time.monotonic() + 30
        while not until():
            assert time.monotonic() < deadline and program.poll() is None
            try:
                message = bus.receive(timeout=0.2)
            except TimeoutError:
                continue
            if message.header.message_type == MessageType.method_call:
                names.append(message.body[0])
                bus.send(new_method_return(message))

    def call(path: str, interface: str, member: str, signature: str | None = None, body: tuple = ()):
        return bus.send_and_get_reply(new_method_call(DBusAddress(path, bus_name=names[-1], interface=interface), member, signature, body), timeout=10)

    def rows() -> list[tuple[str, bool]]:
        _, (_, _, children) = call(tray.menu_path, linux.MENU, "GetLayout", "iias", (0, -1, [])).body
        return [(child[1][1]["label"][1], child[1][1]["enabled"][1]) for child in children]

    def expected(alive: bool = True) -> list[tuple[str, bool]]:
        return [(item.label.replace("_", "__"), item.action is not None) for item in TrayView.of(files.read(), alive, WORDS).items]

    def comes(met) -> None:
        deadline = time.monotonic() + 20
        while not met() and time.monotonic() < deadline:
            time.sleep(0.1)
        assert met()

    tray = linux.StatusNotifierTray()
    try:
        # Its panel comes after it: it tells it as soon as the panel takes its name.
        time.sleep(1)
        bus.send_and_get_reply(message_bus.RequestName(linux.WATCHER))
        heard(lambda: names)
        (properties,) = call(tray.item_path, linux.PROPERTIES, "GetAll", "s", (linux.ITEM,)).body
        tray.view = TrayView.of(presence, True, WORDS)
        ours = tray.item_properties()
        assert properties.keys() == ours.keys()
        assert {name: value for name, value in properties.items() if name != "IconPixmap"} == {
            name: (signature, [*value] if isinstance(value, list) else value) for name, (signature, value) in ours.items() if name != "IconPixmap"}
        drawn = {width: pixels for width, _, pixels in properties["IconPixmap"][1]}
        assert tuple(drawn) == tray.sizes
        for size, pixels in drawn.items():
            distances = {(shown, frame): apart(pixels, TrayPicture.argb(shown, frame, size)) for shown in WORDS.shown for frame in range(TrayView.frames if shown == "working" else 1)}
            assert min(distances, key=distances.get)[0] == "working" and min(distances.values()) < 15, (size, distances)
        assert rows() == expected() and rows()[0] == ("my__pc · 2 agents actifs", False)
        assert call(tray.item_path, linux.PROPERTIES, "Get", "ss", (linux.ITEM, "Id")).body == (("s", "galaius"),)
        assert call(tray.menu_path, linux.MENU, "GetGroupProperties", "aias", ([2, 9], [])).body[0][0][1]["label"] == ("s", "Ouvrir Galaius")
        assert call(tray.menu_path, linux.MENU, "GetProperty", "is", (1, "enabled")).body == (("b", False),)
        for refused in ((tray.menu_path, linux.MENU, "Nothing"), ("/elsewhere", linux.MENU, "GetLayout", "iias", (0, -1, [])),
                        (tray.item_path, linux.PROPERTIES, "Get", "ss", (linux.ITEM, "Nothing"))):
            assert call(*refused).header.message_type == MessageType.error

        def click(label: str) -> None:
            index = next(number for number, (said, _) in enumerate(rows(), 1) if said == label)
            assert call(tray.menu_path, linux.MENU, "Event", "isvu", (index, "hovered", ("s", ""), 0)).body == ()
            assert call(tray.menu_path, linux.MENU, "EventGroup", "a(isvu)", ([(index, "clicked", ("i", 0), 0)],)).body == ([],)

        click(WORDS.actions["screen"])
        comes(lambda: asked.exists() and asked.read_text() == "screen ")
        click(WORDS.actions["pause"])
        comes(lambda: files.paused)
        files.write(presence.model_copy(update={"link": "paused"}))
        comes(lambda: rows() == expected())
        click(WORDS.actions["resume"])
        comes(lambda: not files.paused)
        os.close(held)
        comes(lambda: rows() == expected(alive=False))
        click(WORDS.actions["start"])
        comes(lambda: asked.exists() and asked.read_text() == "screen start ")
        click(WORDS.actions["quit"])
        assert program.wait(20) == 0 and asked.read_text() == "screen start stop "
    finally:
        program.kill()


@native
def test_the_native_icon_is_one_per_session_and_starts_again_when_a_setting_changes(bus, tmp_path: Path) -> None:
    settings, again = tmp_path / "config.env", tmp_path / "again"
    settings.write_text("A=1\n")
    icon = NativeTray(files=tmp_path, words=WORDS, runtime=tmp_path, settings=settings, again=[sys.executable, "-c", f"open({str(again)!r}, 'w').write('x')"], start=["false"], stop=["false"], screen=["false"])
    command, environment = [FRONT, "machine", "tray", icon.model_dump_json()], {**os.environ, "GALAIUS_RUNTIMES": str(tmp_path / "none")}
    first = subprocess.Popen(command, env=environment)
    try:
        time.sleep(1)
        assert subprocess.run(command, env=environment, timeout=30).returncode == 0 and first.poll() is None and not again.exists()
        memory = int(next(line for line in Path(f"/proc/{first.pid}/status").read_text().splitlines() if line.startswith("VmRSS")).split()[1])
        assert memory < 12_000, json.dumps({"kB": memory})
        settings.write_text("A=2\nB=3\n")
        assert first.wait(30) == 0 and again.read_text() == "x"
    finally:
        first.kill()
