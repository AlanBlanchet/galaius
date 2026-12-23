"""The language the app is set to for the account this computer works for: what an agent here writes in for that person.

The server says it over the machine link (`{"type": "app_language", "language": "en"}`): in answer to a hello naming another
one than its account's (`MachineRunner`), and when the person changes it. Kept as one word in `app-language`, beside the machine
file, so a program here (a run's card, a tool) reads it with no question asked of the server. No file: not known, nothing is said of it."""

import logging
from pathlib import Path

from galaius_core.locale import Locale
from pydantic import BaseModel, ConfigDict

from galaius.host.paths import UserPaths
from galaius.host.private_files import PRIVATE_FILES

logger = logging.getLogger(__name__)
#: Each language as a card names it.
NAMES = {Locale.EN: "English", Locale.FR: "French"}


class AppLanguage(BaseModel):
    model_config = ConfigDict(frozen=True)
    path: Path

    @classmethod
    def default(cls) -> "AppLanguage":
        return cls(path=UserPaths.config() / "app-language")

    def held(self) -> Locale | None:
        try:
            return Locale.named(PRIVATE_FILES.read_text(self.path).strip())
        except (OSError, ValueError):
            return None

    def keep(self, said: object) -> None:
        """The language the server names, kept; one this release does not know is left out (what was held stays)."""
        if (language := Locale.named(said)) is None:
            return
        try:
            PRIVATE_FILES.write_text(self.path, language.value)
        except OSError:
            logger.warning("the app's language could not be stored: the next hello asks for it again", exc_info=True)

    def forget(self) -> None:
        self.path.unlink(missing_ok=True)
