"""The words of the tray icon, whatever draws it: light to load, so what only hands them on does not load the drawing."""

import ctypes
import locale
import os
import sys
from typing import ClassVar, Literal

from pydantic import BaseModel, ConfigDict

from galaius.machine.presence import Presence, Shown

#: What a menu row does when clicked (None: a row that only says something).
TrayAction = Literal["open", "screen", "pause", "resume", "start", "quit"]
#: The words, by language: the computer's own (`TrayWords.current`).
Language = Literal["fr", "en"]


class TrayWords(BaseModel):
    """Every word the icon shows, in one language."""

    model_config = ConfigDict(frozen=True)
    shown: dict[Shown, str]
    #: « working » with its run count: (one run, several runs).
    working: tuple[str, str]
    actions: dict[TrayAction, str]
    update: str

    #: The French words, then the English ones.
    by_language: ClassVar[dict[Language, "TrayWords"]]

    @classmethod
    def current(cls) -> "TrayWords":
        return cls.by_language[cls.language()]

    @staticmethod
    def language() -> Language:
        """The computer's language: Windows' display language, else the locale the process runs in."""
        if sys.platform == "win32":
            french = ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF == 0x0C  # LANG_FRENCH, every French variant
        else:
            names = (os.environ.get("LC_ALL"), os.environ.get("LC_MESSAGES"), os.environ.get("LANG"), locale.getlocale()[0])
            french = any(name and name.lower().startswith("fr") for name in names)
        return "fr" if french else "en"

    def state(self, presence: Presence, shown: Shown) -> str:
        if shown == "working":
            single, several = self.working
            return (single if presence.runs == 1 else several).format(n=presence.runs)
        return self.shown[shown]


TrayWords.by_language = {
    "fr": TrayWords(shown={"connected": "Connecté", "working": "", "reconnecting": "Reconnexion…", "paused": "En pause", "refused": "À reconnecter", "off": "Éteint"},
                    working=("{n} agent actif", "{n} agents actifs"), update="Mise à jour après les agents",
                    actions={"open": "Ouvrir Galaius", "screen": "Partage d’écran", "pause": "Mettre en pause", "resume": "Reprendre", "start": "Démarrer", "quit": "Quitter Galaius"}),
    "en": TrayWords(shown={"connected": "Connected", "working": "", "reconnecting": "Reconnecting…", "paused": "Paused", "refused": "Sign in again", "off": "Off"},
                    working=("{n} agent working", "{n} agents working"), update="Update after the agents",
                    actions={"open": "Open Galaius", "screen": "Screen sharing", "pause": "Pause", "resume": "Resume", "start": "Start", "quit": "Quit Galaius"}),
}
