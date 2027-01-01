"""His automatic switch between logins, as his server holds it and he edits it in the app (owner 2026-10-27 « it should
actually be automatic based on the criterias i already talked about (90% of daily reached or 95% of weekly) »): the share of
each usage window at which a login is left for another of his, and whether it switches at all. Read from the server when it
answers, kept beside the agent catalog, read from there otherwise (`ServerKept`); a PC never told keeps his stated shares."""

from collections.abc import Iterable
from typing import ClassVar

from galaius_core import UsageWindow, UsageWindowName
from pydantic import Field

from galaius.agents.limits.server_kept import ServerKept


class SwitchPolicy(ServerKept):
    """`GET /v1/machines/subscription-policy`: `auto` (off: a run stays on its login), and the share of each window a vendor
    reports at which a login is passed over (`session_pct` of a 5-hour window, `weekly_pct` of a week, `monthly_pct`)."""

    ROUTE: ClassVar[str] = "/v1/machines/subscription-policy"
    KEPT: ClassVar[str] = "switch-policy"
    SAID: ClassVar[str] = "his switch rule"

    auto: bool = True
    session_pct: int = Field(default=90, ge=1, le=100)
    weekly_pct: int = Field(default=95, ge=1, le=100)
    monthly_pct: int = Field(default=95, ge=1, le=100)

    def share(self, window: UsageWindowName) -> int | None:
        """The share `window` is passed over at; None: a model family's own pool, which shuts its family only (`quota.POOLS`)."""
        return {"five_hour": self.session_pct, "weekly": self.weekly_pct, "monthly": self.monthly_pct}.get(window)

    def read(self, usage: Iterable[UsageWindow]) -> bool:
        """Whether `usage` says anything of a window this rule judges: a login saying nothing cannot be told under its share."""
        return any(self.share(reading.window) is not None for reading in usage)

    def reached(self, usage: Iterable[UsageWindow]) -> UsageWindow | None:
        """The reading of `usage` at or past its share that reopens last (the login is under every share only once it has);
        None: under every one."""
        past = [reading for reading in usage if (share := self.share(reading.window)) is not None and reading.used_percent >= share]
        return max(past, key=lambda reading: reading.resets_at.timestamp() if reading.resets_at is not None else float("inf"), default=None)
