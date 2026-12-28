"""Invariant: the tray icon says what this computer's connection really is (owner 2026-11-14 « c'est toujours pas
stable le fait qu'un PC soit connecté. Il n'y a pas de barre de tâches ou quoi que ce soit en bas à droite »):
every state × its menu, the server's silence turning « connecté » into « reconnexion », a dead connection read as
« éteint » from its lock alone, a deploy or a sleep never leaving a PC away longer than the retry it needs."""

import asyncio
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import websockets
from websockets.asyncio.server import serve

from galaius.host.suspend import SuspendClock
from galaius.machine.connection.config import MachineConfig
from galaius.machine.connection.faults import Paused, Woke
from galaius.machine.connection.runner import MachineRunner
from galaius.machine.presence import Presence, PresenceFiles, PresenceWatch
from galaius.machine.tray.app import PlatformTray, TrayApp, TrayLauncher
from galaius.machine.tray.view import TrayPicture, TrayView, TrayWords

if sys.platform == "linux":
    from jeepney import DBusAddress, MessageType, new_method_call

    from galaius.machine.tray import linux

FR = TrayWords.by_language["fr"]
PAGE = "https://galaius.example.org/plateform/#data?computer=abc"


@pytest.mark.parametrize(("presence", "alive", "shown", "first", "actions"), [
    (Presence(link="connected", pc="pc", page=PAGE), True, "connected", "pc · Connecté", ["open", "pause", "quit"]),
    (Presence(link="connected", runs=1, pc="pc", page=PAGE), True, "working", "pc · 1 agent actif", ["open", "pause", "quit"]),
    (Presence(link="connected", runs=12, pc="pc", page=PAGE, update_waiting=True), True, "working", "pc · 12 agents actifs", ["open", "pause", None, "quit"]),
    (Presence(link="reconnecting", runs=3, pc="pc", page=PAGE), True, "reconnecting", "pc · Reconnexion…", ["open", "pause", "quit"]),
    (Presence(link="paused", pc="pc", page=PAGE), True, "paused", "pc · En pause", ["open", "resume", "quit"]),
    (Presence(link="connected", runs=4, pc="pc", page=PAGE, update_waiting=True), False, "off", "pc · Éteint", ["open", "start", "quit"]),
    (Presence(link="connected", pc="pc", page=PAGE, screen=True), True, "connected", "pc · Connecté", ["open", "screen", "pause", "quit"]),
    (Presence(link="paused", pc="pc", page=PAGE, screen=True), True, "paused", "pc · En pause", ["open", "screen", "resume", "quit"]),
    (Presence(link="connected", pc="pc", page=PAGE, screen=True), False, "off", "pc · Éteint", ["open", "start", "quit"]),
    (Presence(link="refused", pc="pc", page=PAGE, screen=True), True, "refused", "pc · À reconnecter", ["open", "quit"]),
    (Presence(link="refused", pc="pc", page=PAGE), False, "refused", "pc · À reconnecter", ["open", "quit"]),
    (Presence(), True, "reconnecting", "Reconnexion…", ["pause", "quit"]),  # nothing written yet: no page to open, no name
    (Presence(), False, "off", "Éteint", ["start", "quit"]),
])
def test_each_state_shows_its_word_and_only_the_rows_it_can_do(presence: Presence, alive: bool, shown: str, first: str, actions: list) -> None:
    view = TrayView.of(presence, alive, FR, frame=7)
    assert view.shown == shown and view.items[0].label == first and view.items[0].action is None
    assert [item.action for item in view.items[1:]] == actions
    assert view.tooltip == "Galaius · " + first.split(" · ")[-1]
    assert view.frame == (7 % TrayView.frames if shown == "working" else 0), "only working moves"


@pytest.mark.parametrize(("link", "heard_ago", "paused", "expected"), [
    ("connected", 0.0, False, "connected"),
    ("connected", PresenceWatch.heard_within - 0.1, False, "connected"),
    ("connected", PresenceWatch.heard_within + 0.1, False, "reconnecting"),  # three beats unanswered
    ("connected", None, False, "reconnecting"),
    ("reconnecting", 0.0, False, "reconnecting"),
    ("connected", 0.0, True, "paused"),
    ("refused", None, False, "refused"),
])
def test_the_server_answering_is_what_connected_means(tmp_path: Path, link: str, heard_ago: float | None, paused: bool, expected: str) -> None:
    watch = PresenceWatch(files=PresenceFiles(folder=tmp_path), link=link, heard=None if heard_ago is None else 1000.0 - heard_ago)
    watch.files.pause(paused)
    assert watch.presence(runs=0, update_waiting=False, pc="pc", page="", version="v", now=1000.0).link == expected


@pytest.mark.parametrize("content", [None, b"", b'{"link": "connec', b'{"link": "elsewhere"}', b"\xff\xfe"])
def test_an_absent_half_written_or_foreign_file_reads_as_reconnecting(tmp_path: Path, content: bytes | None) -> None:
    files = PresenceFiles(folder=tmp_path)
    if content is not None:
        files.path.write_bytes(content)
        files.path.chmod(0o600)
    assert files.read() == Presence()


def test_off_is_read_from_the_connections_lock_never_from_a_clock(tmp_path: Path) -> None:
    files = PresenceFiles(folder=tmp_path)
    assert not files.alive()
    holder = subprocess.Popen([sys.executable, "-c", "import sys,time; from pathlib import Path; from galaius.machine.presence import PresenceFiles;"
                               "PresenceFiles(folder=Path(sys.argv[1])).hold(); print('held', flush=True); time.sleep(60)", str(tmp_path)],
                              stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        assert files.alive() and files.alive(), "looking frees the lock at once: a second look still sees it held"
        started = time.monotonic()
        assert files.hold() is None and time.monotonic() - started < 1, "a second connection never waits on the lock (it would hold its exit)"
    finally:
        holder.kill()
        holder.wait()
    deadline = time.monotonic() + 3  # Windows frees a dead process's lock a moment after it ended
    while files.alive() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not files.alive(), "a killed connection is off within a few looks"


@pytest.mark.parametrize(("failures", "restart_age", "low", "high"), [
    (0, None, 1, 1), (3, None, 10, 10), (40, None, 20, 20),          # an ordinary drop: the backoff
    (6, 0.0, 2, 3), (40, 179.0, 2, 3),                               # the server said it restarts: every 2-3 s
    (6, 181.0, 20, 20),                                              # past the window: the backoff again
])
def test_a_restarting_server_is_tried_every_few_seconds_then_backed_off(failures: int, restart_age: float | None, low: float, high: float) -> None:
    runner = MachineRunner.__new__(MachineRunner)
    delays = [runner.retry_delay(failures, None if restart_age is None else 1000.0 - restart_age, now=1000.0) for _ in range(50)]
    assert low <= min(delays) and max(delays) <= high


@pytest.mark.parametrize(("stalled", "suspended", "slept"), [(3.0, 0.0, False), (186.0, 0.0, False), (9.0, 9.0, False), (72.0, 72.0, True), (300.0, 290.0, True)])
def test_only_a_suspend_is_a_sleep_never_a_loop_held_up(monkeypatch: pytest.MonkeyPatch, stalled: float, suspended: float, slept: bool) -> None:
    """A wait held up `stalled` s with the computer `suspended` s of it: only a suspend over 10 s leaves the link. A loop held up
    186 s on a loaded PC that never slept left a live link (2026-12-07, 10 times in 2 h, his « it says this pc is offline »);
    a wall clock moved by an hour moves no suspend clock."""
    runner = MachineRunner.__new__(MachineRunner)
    clocks = {"monotonic": 100.0, "suspend": 7.0, "wall": 5000.0}
    monkeypatch.setattr(time, "monotonic", lambda: clocks["monotonic"])
    monkeypatch.setattr(time, "time", lambda: clocks["wall"])
    monkeypatch.setattr(SuspendClock, "seconds", classmethod(lambda cls: clocks["suspend"]))
    suspended_from = SuspendClock.seconds()
    clocks.update(monotonic=100.0 + stalled - suspended, wall=5000.0 + stalled - 3600.0, suspend=7.0 + suspended)
    assert runner.slept(suspended_from) is slept


def test_the_suspend_clock_holds_still_while_this_process_is_busy_or_waits() -> None:
    """The real clocks of this OS: a busy second and a waited one add no suspend (1 s of slack: a loaded PC may run another
    process between the two reads of a pair; a sleep counts from 10 s)."""
    before = SuspendClock.seconds()
    end = time.monotonic() + 0.5
    while time.monotonic() < end:
        pass
    time.sleep(0.5)
    assert abs(SuspendClock.seconds() - before) < 1.0


def test_clocks_that_refuse_a_read_mean_no_suspend_never_a_crash(monkeypatch: pytest.MonkeyPatch) -> None:
    """A kernel refusing the clock pair (threat-modeler F2, 2026-12-07) reads 0 from the first read on: the link holds."""
    def refused(clock: int) -> float:
        raise OSError(22, "Invalid argument")
    monkeypatch.setattr(time, "clock_gettime", refused, raising=False)
    monkeypatch.setattr(SuspendClock, "_windows", staticmethod(lambda: refused(0)))
    monkeypatch.setattr(SuspendClock, "_read", None)
    assert SuspendClock.seconds() == 0.0 and SuspendClock.seconds() == 0.0


@pytest.mark.parametrize(("ending", "left_with"), [("paused", Paused), ("suspended while a beat is sent", Woke), ("loop held up, never suspended", None)])
def test_beats_are_answered_and_only_a_pause_or_a_suspend_leaves_the_link(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ending: str,
                                                                          left_with: type[Exception] | None) -> None:
    """Over a real websocket: each beat's ping answered marks the server heard; the pause file, or a suspend (even one landing
    while a beat goes out), ends the connection with the reason the reconnect loop acts on; a loop held up past the sleep
    threshold on a PC that never suspended keeps beating (2026-12-07: 13 such drops in one boot)."""
    suspended = {"seconds": 5.0}
    monkeypatch.setattr(SuspendClock, "seconds", classmethod(lambda cls: suspended["seconds"]))
    runner = MachineRunner(tmp_path / "machine.json")
    runner.heartbeat_seconds, runner.woke_after_seconds = 0.05, 1.0
    runner._beat = lambda config: {}
    config = MachineConfig(server_url="http://127.0.0.1:1", workspace_id="00000000-0000-0000-0000-000000000001", machine_id="00000000-0000-0000-0000-000000000002",
                           token="t" * 40, permission_ceiling="read_only", working_directory=tmp_path)

    async def scenario() -> None:
        async def echo(connection) -> None:
            async for _ in connection:
                pass
        async with serve(echo, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            async with websockets.connect(f"ws://127.0.0.1:{port}") as socket:
                send = socket.send

                async def sending(message: str) -> None:
                    if ending == "suspended while a beat is sent":
                        suspended["seconds"] += 60.0
                    await send(message)
                beating = asyncio.create_task(runner._heartbeat(socket, config))
                deadline = time.monotonic() + 5   # waits on what it checks: a loaded PC delays beats, never this answer
                while (runner.presence.heard is None or time.monotonic() - runner.presence.heard > 0.5) and time.monotonic() < deadline:
                    await asyncio.sleep(0.02)
                assert runner.presence.heard is not None and time.monotonic() - runner.presence.heard <= 0.5
                if ending == "paused":
                    runner.presence.files.pause(True)
                elif ending == "suspended while a beat is sent":
                    socket.send = sending
                else:
                    time.sleep(1.5)               # the loop itself held up past `woke_after_seconds`
                if left_with is None:
                    await asyncio.sleep(0.5)
                    assert not beating.done(), beating
                    beating.cancel()
                else:
                    with pytest.raises(left_with):
                        await asyncio.wait_for(beating, 5)

    asyncio.run(scenario())


@pytest.mark.parametrize("shown", list(TrayPicture.dots))
@pytest.mark.parametrize("size", [16, 22, 24, 32, 64])
def test_every_state_draws_its_mark_and_dot_at_every_size(shown: str, size: int) -> None:
    picture = TrayPicture.drawn(shown, 2, size)
    assert picture.size == (size, size) and picture.mode == "RGBA"
    dot = picture.getpixel((round(49 / 64 * size), round(49 / 64 * size)))
    if shown == "paused":  # its bars meet at the centre at small sizes: grey and white, no hue
        assert max(dot[:3]) - min(dot[:3]) < 40 and dot[3] > 200
    else:
        assert max(abs(a - b) for a, b in zip(dot[:3], TrayPicture.dots[shown])) <= 40 and dot[3] > 200, "the dot's centre is the state's colour"
    pupil = picture.getpixel((size // 2, size // 2))[3]
    assert (pupil < 160) if shown == "off" else (pupil > 200), "off fades the mark"
    argb = TrayPicture.argb(shown, 2, size)
    assert len(argb) == 4 * size * size and argb[0::4] == picture.getchannel("A").tobytes()


@pytest.mark.skipif(sys.platform != "linux", reason="the D-Bus StatusNotifierItem is Linux's")
def test_the_panel_host_reads_the_icon_and_menu_and_a_click_reaches_its_action() -> None:
    acted: list[str] = []
    tray = linux.StatusNotifierTray()
    tray.driver = type("Driver", (), {"leaving": False, "act": lambda self, action: acted.append(action), "tick": lambda self: None})()
    tray.view = TrayView.of(Presence(link="connected", runs=2, pc="pc", page=PAGE), True, FR)

    def call(path: str, interface: str, member: str, signature: str | None = None, body: tuple = ()):
        answer = tray.reply(new_method_call(DBusAddress(path, bus_name="x.y", interface=interface), member, signature, body), path, interface, member)
        return answer.header.message_type, answer.body

    kind, (properties,) = call(tray.item_path, linux.PROPERTIES, "GetAll", "s", (linux.ITEM,))
    assert kind == MessageType.method_return and properties["Menu"] == ("o", tray.menu_path) and properties["ItemIsMenu"] == ("b", True)
    assert [width for width, _, pixels in properties["IconPixmap"][1] if len(pixels) == 4 * width * width] == list(tray.sizes)
    assert properties["ToolTip"][1][3] == "Galaius · 2 agents actifs"
    kind, (revision, (root, _, children)) = call(tray.menu_path, linux.MENU, "GetLayout", "iias", (0, -1, []))
    labels = [child[1][1]["label"][1] for child in children]
    assert root == 0 and labels == ["pc · 2 agents actifs", "Ouvrir Galaius", "Mettre en pause", "Quitter Galaius"]
    assert [child[1][1]["enabled"][1] for child in children] == [False, True, True, True]
    for index in range(0, len(children) + 2):  # the header, a row, the root, past the end
        call(tray.menu_path, linux.MENU, "Event", "isvu", (index, "clicked", ("s", ""), 0))
    assert acted == ["open", "pause", "quit"], "only rows with an action act, once each"
    assert call("/elsewhere", linux.PROPERTIES, "GetAll", "s", (linux.ITEM,))[0] == MessageType.error


@pytest.fixture
def panel(monkeypatch: pytest.MonkeyPatch):
    """On Linux, a session bus of its own and the panel on it: the icons it was told of, never the person's own panel."""
    if sys.platform != "linux":
        yield []
        return
    if shutil.which("dbus-daemon") is None:
        pytest.skip("no dbus-daemon here")
    from jeepney import new_method_return
    from jeepney.bus_messages import message_bus
    from jeepney.io.blocking import open_dbus_connection

    daemon = subprocess.Popen(["dbus-daemon", "--session", "--nofork", "--print-address=1"], stdout=subprocess.PIPE, text=True)
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", daemon.stdout.readline().strip())
    told, over = [], threading.Event()
    with open_dbus_connection(bus="SESSION") as bus:
        bus.send_and_get_reply(message_bus.RequestName(linux.WATCHER))

        def listen() -> None:
            while not over.is_set():
                try:
                    message = bus.receive(timeout=0.1)
                except TimeoutError:
                    continue
                if message.header.message_type == MessageType.method_call:
                    told.append(message.body[0])
                    bus.send(new_method_return(message))

        listening = threading.Thread(target=listen, daemon=True)
        listening.start()
        yield told
        over.set()
        listening.join(5)
    daemon.terminate()
    daemon.wait(10)


def test_this_systems_tray_shows_the_icon_then_leaves_when_asked(panel: list[str]) -> None:
    """The real tray of the system it runs on (Windows notification area, macOS menu bar, a Linux StatusNotifierItem
    host): the icon is up within a few ticks, and the backend returns once its driver leaves."""
    backend = PlatformTray()
    seen: list[bool] = []

    class Driver:
        leaving, withdrawn, ticks = False, False, 0

        def tick(self) -> TrayView | None:
            self.ticks += 1
            if self.ticks == 4:
                seen.append(visible(backend))
                self.leaving = True
            return TrayView.of(Presence(link="connected", runs=1, pc="lab", page=PAGE), True, FR, frame=self.ticks)

        def act(self, action: str) -> None: ...

    def visible(tray) -> bool:
        if sys.platform == "win32":
            return tray.added
        if sys.platform == "darwin":
            return tray.item.button().image() is not None
        return tray.name in panel

    started = time.monotonic()
    backend.run(Driver())
    assert seen == [True] and time.monotonic() - started < 10


@pytest.mark.parametrize(("action", "paused_before", "paused_after", "service", "leaving", "opened"), [
    ("open", False, False, [], False, [PAGE]),
    ("open-refused", False, False, [], False, [PAGE.split("#")[0]]),  # a removed computer's page is gone: the app's home
    ("screen", False, False, ["screen"], False, []),    # the question comes up here: the row itself switches nothing
    ("pause", False, True, [], False, []),
    ("resume", True, False, [], False, []),
    ("start", True, False, ["start"], False, []),       # starting never keeps a pause the service would obey at once
    ("quit", True, False, ["stop"], True, []),          # the icon leaves only once the service was asked to stop
])
def test_each_menu_row_does_its_one_thing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, action: str, paused_before: bool,
                                          paused_after: bool, service: list, leaving: bool, opened: list) -> None:
    files, asked, shown = PresenceFiles(folder=tmp_path), [], []
    files.write(Presence(link="refused" if action.endswith("-refused") else "connected", page=PAGE))
    files.pause(paused_before)
    monkeypatch.setattr(TrayLauncher, "service", staticmethod(lambda verb: asked.append(verb)))
    monkeypatch.setattr(TrayLauncher, "screen", staticmethod(lambda: asked.append("screen")))
    backend = type("Backend", (PlatformTray,), {"open": lambda self, url: shown.append(url)})()
    app = TrayApp(files=files, words=FR, backend=backend)
    app._do(action.removesuffix("-refused"))
    assert (files.paused, asked, app.leaving, shown) == (paused_after, service, leaving, opened)


@pytest.mark.parametrize("size", [16, 22])  # GNOME's default panel icon is 16 px
def test_states_stay_apart_at_panel_size(size: int) -> None:
    """Tester r1 2026-11-14: at 22 px the working pulse was a dark ring nobody could see. Working lights the pupil,
    paused carries two bars in its dot: each pair a glance must tell apart differs where the eye looks."""
    def pixel(shown: str, x: float, y: float) -> tuple:
        return TrayPicture.drawn(shown, 0, size).getpixel((round(x * size / 64), round(y * size / 64)))
    connected, working = pixel("connected", 32, 32), pixel("working", 32, 32)
    assert working[1] > connected[1] + 60 and working[1] > working[0] + 80, "working's pupil is green, connected's violet"
    assert pixel("paused", 46, 49)[:3] != pixel("off", 46, 49)[:3], "paused's bar where off's dot is plain"


def test_the_apps_icon_stands_for_this_one_until_the_app_is_gone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Owner 2026-12-25 « I now have 2 icons for galaius at the top in ubuntu »: while the app holds its lock nothing is shown; a
    restart of the app shows no second icon; the app gone (killed included), the icon is back whole, by itself."""
    monkeypatch.setattr(PresenceFiles, "default", classmethod(lambda cls: cls(folder=tmp_path)))
    monkeypatch.setattr(TrayLauncher, "moved_on", staticmethod(lambda: False))
    clock = {"now": 100.0}
    monkeypatch.setattr("galaius.machine.tray.app.time.monotonic", lambda: clock["now"])
    app = TrayApp(files=PresenceFiles.default(), words=FR, backend=PlatformTray())

    def look(after: float) -> TrayView | None:
        clock["now"] += after
        return app.tick()

    assert look(0) is not None and not app.withdrawn, "no app here: its own icon"
    holder = subprocess.Popen([sys.executable, "-c", "import os,sys,time; from galaius.host.file_lock import FILE_LOCK;"
                               "FILE_LOCK.acquire(os.open(sys.argv[1], os.O_RDWR | os.O_CREAT)); print('held', flush=True); time.sleep(60)",
                               str(TrayLauncher.app_lock_path())], stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        assert look(1.1) is None and app.withdrawn and look(1.1) is None and app.withdrawn
    finally:
        holder.kill()
        holder.wait()
    deadline = time.time() + 3   # Windows frees a dead process's lock a moment after it ended
    while TrayLauncher.app_carries() and time.time() < deadline:
        time.sleep(0.05)
    assert look(1.1) is None and app.withdrawn, "an app that starts again shows no second icon meanwhile"
    assert look(TrayApp.app_gone_seconds) is not None and not app.withdrawn


def test_each_start_gets_a_unit_of_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tester r1 2026-11-14: an icon replacing itself after an update started the next one inside its own unit name,
    refused (« already loaded »); its fallback child died with it: no icon after the second update."""
    started: list[list[str]] = []
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(subprocess, "run", lambda command, **options: started.append(command) or subprocess.CompletedProcess(command, 0, "", ""))
    TrayLauncher.start()
    TrayLauncher.start()
    units = [next(part for part in command if part.startswith("--unit=")) for command in started]
    assert len(set(units)) == 2 and all(unit.startswith("--unit=galaius-tray-") for unit in units)


@pytest.mark.skipif(sys.platform != "linux", reason="Windows and macOS always show it")
def test_a_linux_desktop_shows_the_icon_only_where_something_lists_such_icons(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from jeepney.bus_messages import message_bus
    from jeepney.io.blocking import open_dbus_connection

    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", f"unix:path={tmp_path / 'none'}")
    assert not TrayLauncher.seen(), "no session bus answers"
    daemon = subprocess.Popen(["dbus-daemon", "--session", "--nofork", "--print-address=1"], stdout=subprocess.PIPE, text=True)
    try:
        monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", daemon.stdout.readline().strip())
        assert not TrayLauncher.seen(), "a desktop that lists no icons"
        with open_dbus_connection(bus="SESSION") as panel:
            panel.send_and_get_reply(message_bus.RequestName("org.kde.StatusNotifierWatcher"))
            assert TrayLauncher.seen()
    finally:
        daemon.terminate()
        daemon.wait(10)


@pytest.mark.skipif(sys.platform != "linux", reason="the icon is a unit of the desktop session on Linux only")
@pytest.mark.parametrize(("kept", "session", "starts"), [(None, "", True), ("elsewhere", "", False), ("elsewhere", "XDG_CONFIG_HOME={kept}\n", True), ("elsewhere", "XDG_CONFIG_HOME=/other\n", False)])
def test_a_connection_kept_beside_the_persons_own_puts_no_icon_on_their_screen(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kept: str | None, session: str, starts: bool) -> None:
    folder, started = tmp_path / (kept or ".config"), []
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(folder)) if kept else monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(TrayLauncher, "session", staticmethod(lambda: True))
    monkeypatch.setattr(TrayLauncher, "start", classmethod(lambda cls: started.append(cls)))
    monkeypatch.setattr("galaius.machine.tray.launch.shutil.which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr("galaius.machine.tray.launch.subprocess.run", lambda command, **_: subprocess.CompletedProcess(command, 0, session.format(kept=folder), ""))
    TrayLauncher.ensure()
    assert bool(started) is starts
