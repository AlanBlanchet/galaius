"""A screen of galaius's own drawn by this computer's graphics card, for an app the software one cannot draw (a game, a 3D editor, an
app that stays on its logo). An invisible compositor (sway, headless: no monitor, no window, no keyboard or mouse of the person's)
holds one X server (Xwayland), and that server is the sandbox's display: everything `NestedBackend` does on Xvfb it does there.

Both run in a runtime folder of their own with a bare environment: neither knows the person's desktop, session bus or screen. They
end when galaius ends, however it ends: the compositor lives as long as a pipe galaius holds, the X server as long as it."""

import logging
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import IO, ClassVar

from galaius.host.file_lock import FILE_LOCK
from galaius.host.paths import UserPaths
from galaius.host.private_files import PRIVATE_FILES

_log = logging.getLogger("galaius")

#: Its name in the process list and in /tmp: whose it is.
CARD_SCREEN = "galaius-card-screen"


class CardScreen:
    """One invisible compositor on the graphics card, and the command of the X server it holds."""

    #: What draws best first: a computer with two cards keeps the small one for its desktop.
    _DRIVERS: ClassVar[tuple[str, ...]] = ("nvidia", "amdgpu", "xe", "i915", "nouveau", "radeon")
    _SYS, _DEV = Path("/sys/class/drm"), Path("/dev/dri")
    _READY_SECONDS = 15.0
    #: Ends with its standard input, which ends with galaius; its folder goes with it. A compositor deaf to that is killed after three
    #: seconds, and one whose shell is killed gets the word from the kernel.
    _HOLD = """trap : TERM INT HUP
$(command -v setpriv >/dev/null && echo setpriv --pdeathsig TERM) sway --unsupported-gpu -c "$1/config" & held=$!
read -r _
kill "$held"
(sleep 3; kill -9 "$held") 2>/dev/null & late=$!
wait "$held"
kill "$late"
kill -9 "$held" 2>/dev/null
rm -rf "$1"
"""

    def __init__(self, size: str, log: IO[bytes]) -> None:
        if (why := self.missing()) is not None:
            raise RuntimeError(why)
        self._claim = self._one()
        self._held: subprocess.Popen | None = None
        try:
            self._start(size, log)
        except BaseException:
            self.close()
            raise

    def _start(self, size: str, log: IO[bytes]) -> None:
        self.folder = Path(tempfile.mkdtemp(prefix=f"{CARD_SCREEN}-"))   # 0700: its socket is this person's alone
        # Nothing but the output: the computer's own sway configuration starts programs and writes into the person's session.
        (self.folder / "config").write_text(f"xwayland disable\noutput * mode {size}\ndefault_border none\nfor_window [app_id=\".*\"] fullscreen enable\n")
        self.env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(self.folder), "XDG_RUNTIME_DIR": str(self.folder), "LANG": "C.UTF-8"}
        self._held = subprocess.Popen(
            ["sh", "-c", self._HOLD, CARD_SCREEN, str(self.folder)], stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT,
            env={**self.env, "WLR_BACKENDS": "headless", "WLR_LIBINPUT_NO_DEVICES": "1", "WLR_RENDER_DRM_DEVICE": str(self.card())},
        )
        self.env["WAYLAND_DISPLAY"] = self._socket()

    @staticmethod
    def _one() -> int:
        """The computer's one card screen, claimed until this one closes or its process ends: the card is the person's too."""
        path = UserPaths.config() / "card-screen.lock"
        PRIVATE_FILES.directory(path.parent)
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        if not FILE_LOCK.try_acquire(descriptor):
            os.close(descriptor)
            raise RuntimeError("another agent has this computer's one screen drawn by the graphics card; it is free again when that agent is done")
        return descriptor

    @classmethod
    def card(cls) -> Path | None:
        """The graphics card's node programs draw through, None when this process reaches none (a server, an agent's fence)."""
        found = []
        for node in sorted(cls._SYS.glob("renderD*")):
            driver = (node / "device" / "driver").resolve().name
            if driver in cls._DRIVERS and (cls._DEV / node.name).exists():
                found.append((cls._DRIVERS.index(driver), cls._DEV / node.name))
        return min(found)[1] if found else None

    @classmethod
    def missing(cls) -> str | None:
        """Why no such screen can be had here, None when one can."""
        from galaius.runtime import config  # noqa: PLC0415 — it imports the desktop

        if config.scratch is not None:
            return "a read-only run gets no graphics card"
        if absent := [name for name in ("sway", "Xwayland") if shutil.which(name) is None]:
            return f"a screen drawn by the graphics card needs {' and '.join(absent)}, not installed here"
        return None if cls.card() is not None else "no graphics card can be reached from here"

    def _socket(self) -> str:
        """The compositor's own socket, once it is there."""
        deadline = time.monotonic() + self._READY_SECONDS
        while time.monotonic() < deadline:
            if found := [path.name for path in self.folder.glob("wayland-*") if path.is_socket()]:
                return found[0]
            time.sleep(0.05)
        raise RuntimeError(f"the graphics card's screen did not start in {self._READY_SECONDS:.0f}s")

    @staticmethod
    def server_command(display: str, size: str) -> list[str]:
        return ["Xwayland", display, "-geometry", size, "-noreset", "-nolisten", "tcp"]

    def close(self) -> None:
        """Let go: the compositor ends, and the X server it holds with it (never signalled: a desktop's own may bear its name)."""
        try:
            if self._held is not None:
                self._held.communicate(timeout=8)
        except subprocess.TimeoutExpired:
            _log.warning("the graphics card's screen in %s did not end", self.folder)
        finally:
            os.close(self._claim)
