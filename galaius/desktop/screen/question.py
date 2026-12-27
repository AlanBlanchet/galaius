"""Screen sharing switched on at this computer (`ScreenQuestion`): a window here asks, a press on it does it.

Nothing else turns it on: not the server, not the page, not a command. The tray icon's row and `galaius screen on` only bring
the window up; an agent's run may not even do that, and while the window is up galaius presses nothing on this screen
(`HeldScreen`). No answer within `GONE_MS` is a no."""

import json
import logging
import os
import subprocess
from pathlib import Path
from typing import ClassVar

from galaius_core import ScreenAllowance
from pydantic import BaseModel, ConfigDict

from galaius.account.caller import Caller
from galaius.desktop.screen.card import PRESSED
from galaius.desktop.screen.held import HeldScreen
from galaius.desktop.screen.marker import ScreenMarker
from galaius.desktop.screen.switch import ScreenSwitch
from galaius.machine.tray.words import Language, TrayWords

logger = logging.getLogger("galaius")

CARD = Path(__file__).with_name("card.py")


class QuestionWords(BaseModel):
    """The window's words in one language, the page's own (« Turn off »)."""

    model_config = ConfigDict(frozen=True)
    on: tuple[str, str, str, str]
    off: tuple[str, str, str, str]
    for_hours: tuple[str, str]
    until: str
    #: What stands for the time where sharing has no end.
    endless: tuple[str, str]

    #: The French words, then the English ones.
    by_language: ClassVar[dict[Language, "QuestionWords"]]

    def turn_on(self, hours: int) -> dict[str, str]:
        single, several = self.for_hours
        return self._card(self.on, self.endless[0] if not hours else (single if hours == 1 else several).format(n=hours))

    def turn_off(self, allowance: ScreenAllowance) -> dict[str, str]:
        until = allowance.until
        return self._card(self.off, self.endless[1] if until is None else self.until.format(at=f"{until.astimezone():%H:%M}"))

    @staticmethod
    def _card(words: tuple[str, str, str, str], span: str) -> dict[str, str]:
        title, said, yes, no = words
        return {"title": title, "said": said.format(span=span), "yes": yes, "no": no}


QuestionWords.by_language = {
    "fr": QuestionWords(on=("Partager cet écran ?", "Vos appareils approuvés pourront le voir et s’en servir depuis Galaius sur le web, {span}.", "Partager", "Pas maintenant"),
                        off=("Cet écran est partagé", "{span}", "Désactiver", "Laisser activé"),
                        for_hours=("pendant {n}\u00a0heure", "pendant {n}\u00a0heures"), until="Jusqu’à {at}.",
                        endless=("jusqu’à ce que vous le désactiviez", "Jusqu’à ce que vous le désactiviez.")),
    "en": QuestionWords(on=("Share this screen?", "Your trusted devices will see and use it from Galaius on the web, {span}.", "Share", "Not now"),
                        off=("This screen is shared", "{span}", "Turn off", "Keep on"),
                        for_hours=("for {n}\u00a0hour", "for {n}\u00a0hours"), until="Until {at}.",
                        endless=("until you turn it off", "Until you turn it off.")),
}


class AskedByAgent(PermissionError):
    """An agent's run asked to switch screen sharing on."""


class ScreenQuestion:
    """One question on this screen, and what its press does to the switch."""

    #: The button that does it wakes after this long; the window leaves by itself after that long.
    WAIT_MS: ClassVar[int] = 2_000
    GONE_MS: ClassVar[int] = 60_000

    def __init__(self, switch: ScreenSwitch | None = None, interpreters: tuple[str, ...] | None = None, words: QuestionWords | None = None) -> None:
        self.switch = switch or ScreenSwitch()
        self.interpreters = interpreters if interpreters is not None else ScreenMarker.candidates()
        self.words = words or QuestionWords.by_language[TrayWords.language()]

    @staticmethod
    def refuse_agents(typed: bool = False) -> None:
        """AskedByAgent inside an agent's run, or a conversation of an agent's program: only its person asks for this. `typed`: in a
        terminal, so a process nobody answers for (`Caller.unowned`: `systemd-run` started it) is refused too; the tray icon is one."""
        caller = Caller.current()
        if caller.environment.get("GALAIUS_RUN_ID") or caller.in_agent_conversation() or (typed and caller.unowned()):
            raise AskedByAgent("Screen sharing is switched on by the person at this computer, never by an agent.")

    def turn_on(self, hours: int | None = None) -> ScreenAllowance:
        """Asks to share this screen for `hours` (`ScreenAllowance.DEFAULT_HOURS`; 0: until switched off); the switch as it then is."""
        span = ScreenAllowance.DEFAULT_HOURS if hours is None else hours
        if self._pressed(self.words.turn_on(span)):
            self.switch.turn_on(span)
        return self.switch.read()

    def change(self) -> ScreenAllowance:
        """What the tray icon's row brings up: the question to share, or, while it is shared, the one to stop."""
        allowance = self.switch.read()
        if not allowance.live():
            return self.turn_on()
        if self._pressed(self.words.turn_off(allowance)):
            self.switch.turn_off()
        return self.switch.read()

    def _pressed(self, words: dict[str, str]) -> bool:
        """Whether the window's button that does it was pressed. RuntimeError where no Python here can draw it."""
        self.refuse_agents()
        held = HeldScreen.hold()
        if held is None:
            logger.info("screen: a question is already up")
            return False
        try:
            asked = json.dumps({**words, "wait_ms": self.WAIT_MS, "gone_ms": self.GONE_MS})
            for interpreter in self.interpreters:
                try:
                    ended = subprocess.run([interpreter, "-I", str(CARD), asked], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                           env=ScreenMarker.environment(interpreter), text=True, timeout=self.GONE_MS / 1000 + 15)
                except OSError:
                    continue
                except subprocess.TimeoutExpired:
                    return False
                if ended.stdout.strip() == "up":
                    return ended.returncode == PRESSED
            raise RuntimeError("no Python here can draw a window (tkinter)")
        finally:
            os.close(held)
