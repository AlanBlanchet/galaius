"""Whether somebody is working on this X11 display now. A click or a key on an application of the person's own desktop needs it in
front, under their pointer and with their keyboard: while they work it is refused (owner 2026-12-27: « i don't want to perturb the
user that is currently working on the PC »), and the application is driven on a screen of its own instead.

Their input is told from galaius's by the device it comes from: `xdotool` presses through the X server's own simulated ones (XTEST),
a hand through a keyboard, a mouse, a touchpad."""

import contextlib
import logging
import struct
import threading
import time
from typing import ClassVar

from galaius.account.caller import Caller

_log = logging.getLogger("galaius")


class PersonAtWork(PermissionError):
    """Somebody uses this display: an act on one of its windows would take it from them."""


class _Hands:
    """What the devices of one display say, from now until `close`: when a hand last used one of them."""

    #: What an X server calls its own simulated devices, and those of a server nobody sits at.
    SIMULATED: ClassVar[tuple[str, ...]] = ("Virtual core", "Xvfb ")
    #: The start of a raw event: its device, its time, its key or button, the device it comes from.
    _RAW: ClassVar[struct.Struct] = struct.Struct("=HIIH")

    def __init__(self) -> None:
        from Xlib import display as xdisplay  # noqa: PLC0415 — Linux-only dependency
        from Xlib.ext import xinput  # noqa: PLC0415

        self._x = xdisplay.Display()
        try:
            self._x.xinput_query_version()   # the server sends raw events only to a client that said which version it speaks
            devices = {device.deviceid: device.name for device in self._x.xinput_query_device(xinput.AllDevices).devices}
            self._simulated = {number for number, name in devices.items() if name.startswith(self.SIMULATED)}
            self.nobody = len(self._simulated) == len(devices)
            #: A Wayland desktop tells X nothing of the input its other windows get.
            self.blind = any(name.startswith("xwayland-") for name in devices.values())
            self._raw = {xinput.RawKeyPress, xinput.RawButtonPress, xinput.RawMotion}
            root = self._x.screen().root
            root.xinput_select_events([(xinput.AllDevices, xinput.RawKeyPressMask | xinput.RawButtonPressMask | xinput.RawMotionMask)])
            self._x.sync()
            #: Before the first event, X only knows how long ago the last input was, whoever's.
            self.last = time.monotonic() - root.screensaver_query_info().idle / 1000
        except BaseException:
            self.close()
            raise

    def look(self) -> float:
        """When a hand last used this display, every event up to now read."""
        self._x.sync()
        while self._x.pending_events():
            event = self._x.next_event()
            if getattr(event, "evtype", None) in self._raw and self._RAW.unpack_from(bytes(event.data))[3] not in self._simulated:
                self.last = time.monotonic()
        return self.last

    def close(self) -> None:
        with contextlib.suppress(Exception):   # the X server may be gone
            self._x.close()


class OwnDesk:
    """The display this process sits on, as its owner's desk: watched from an agent's first act there until a minute after its last."""

    #: Without a key, a click or a move for this long, the person is taken to be away.
    AWAY_SECONDS: ClassVar[float] = 300.0
    _WATCHED_SECONDS: ClassVar[float] = 60.0
    _TURN_SECONDS: ClassVar[float] = 0.5
    _lock: ClassVar[threading.RLock] = threading.RLock()
    _hands: ClassVar[_Hands | None] = None
    _asked_at: ClassVar[float] = 0.0
    #: When this process last pressed there, and when a hand was last there as the last watch ended: between two watches this
    #: process does nothing, so an input later than its own is a hand's.
    _acted: ClassVar[float] = float("-inf")
    _seen: ClassVar[float] = float("-inf")
    #: An act is noted once it returned, X counts to the millisecond.
    _SLACK_SECONDS: ClassVar[float] = 0.3

    @classmethod
    def acted(cls) -> None:
        cls._acted = time.monotonic()

    @classmethod
    def in_use(cls) -> bool:
        """Whether a hand used it less than `AWAY_SECONDS` ago. A display that cannot say counts as used; one that cannot be opened
        is nobody's, and the act itself fails there."""
        from Xlib import error as xerror  # noqa: PLC0415 — Linux-only dependency

        with cls._lock:
            try:
                if cls._hands is None:
                    cls._watch()
                cls._asked_at = time.monotonic()
                last = cls._hands.look()
                return cls._hands.blind or (not cls._hands.nobody and time.monotonic() - last < cls.AWAY_SECONDS)
            except (xerror.DisplayError, OSError):
                cls._leave()
                return False
            except Exception as error:  # noqa: BLE001 — whatever keeps it from telling, the person may be there
                _log.warning("whether somebody uses this display cannot be read (%s): taken as used", type(error).__name__)
                cls._leave()
                return True

    @classmethod
    def _watch(cls) -> None:
        cls._hands = hands = _Hands()
        if hands.last <= cls._acted + cls._SLACK_SECONDS:   # that input was this process's own
            hands.last = cls._seen
        threading.Thread(target=cls._keep_reading, args=(hands,), name="person-at-work", daemon=True).start()

    @classmethod
    def _keep_reading(cls, hands: _Hands) -> None:
        """Between two acts: what X says is read, never piled up; over when no act came for a minute."""
        while True:
            time.sleep(cls._TURN_SECONDS)
            with cls._lock:
                if cls._hands is not hands:
                    return
                try:
                    hands.look()
                except Exception:  # noqa: BLE001 — the display went away
                    return cls._leave()
                if time.monotonic() - cls._asked_at > cls._WATCHED_SECONDS:
                    return cls._leave()

    @classmethod
    def _leave(cls) -> None:
        with cls._lock:
            if cls._hands is not None:
                cls._seen = cls._hands.last
                cls._hands.close()
                cls._hands = None

    @classmethod
    def refuse(cls, name: str, *, asked: bool) -> None:
        """Before an act on window `name`. `asked`: the agent says the person asked for it on their own screen; it is done, and noted."""
        if not cls.in_use():
            return
        if asked:
            _log.info("an act on %r while its person works, said to be asked for by them (run %s)", name, Caller.environ().get("GALAIUS_RUN_ID", "none"))
            return
        raise PersonAtWork(
            f"Not done: the person is working on this computer, and a click or a key in {name!r} would bring it in front of them and take "
            "their pointer and keyboard. Start the application with launch_app instead: it gets a screen of its own (target=\"nested:<title>\"). "
            f"Looking at this window still works. Only when the person asked for this act on their own screen: target=\"screen:window:{name}\"."
        )
