"""His automatic switch between logins, as his server holds it and he edits it in the app (owner 2026-10-27 « it should
actually be automatic based on the criterias i already talked about (90% of daily reached or 95% of weekly) »): the share of
each usage window at which a login is left for another of his, and whether it switches at all. Read from the server when it
answers, kept beside the agent catalog, read from there otherwise; a PC never told keeps his stated shares."""

import hashlib
import logging
from collections.abc import Iterable
from pathlib import Path
from typing import Self

import httpx
from galaius_core import UsageWindow, UsageWindowName
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from galaius.agents.catalog.connection import CatalogConnection, CatalogConnectionError
from galaius.host.private_files import PRIVATE_FILES

log = logging.getLogger(__name__)


class SwitchPolicy(BaseModel):
    """`GET /v1/machines/subscription-policy`: `auto` (off: a run stays on its login), and the share of each window a vendor
    reports at which a login is passed over (`session_pct` of a 5-hour window, `weekly_pct` of a week, `monthly_pct`)."""

    model_config = ConfigDict(frozen=True)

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

    @classmethod
    def current(cls, *, online: bool) -> Self:
        """This PC's reading of it: asked again when `online` (at most once per `CatalogConnection.REUSE_SECONDS`), else the one
        kept; the stated defaults on a PC linked to no server or never answered."""
        try:
            connection = CatalogConnection.linked()
        except (CatalogConnectionError, ValueError, OSError) as error:
            log.warning("his switch rule could not be read: %s", error)
            connection = None
        if connection is None:
            return cls()
        if not online:
            return cls._kept(connection)
        return connection.recent("switch-policy", lambda _: cls._asked(connection), kept=lambda _: cls._read(connection))

    @staticmethod
    def _path(connection: CatalogConnection) -> Path:
        """One file per server and company: a PC linked elsewhere never reads another's rule."""
        key = hashlib.sha256(f"{connection.endpoint}\0{connection.workspace_id}".encode()).hexdigest()[:16]
        return CatalogConnection.path().with_name(f"switch-policy-{key}.json")

    @classmethod
    def _kept(cls, connection: CatalogConnection) -> Self:
        return cls._read(connection) or cls()

    @classmethod
    def _read(cls, connection: CatalogConnection) -> Self | None:
        """The rule on disk, None when there is none this galaius reads."""
        try:
            return cls.model_validate_json(cls._path(connection).read_bytes())
        except (OSError, ValidationError):
            return None

    @classmethod
    def _asked(cls, connection: CatalogConnection) -> Self:
        """The server's answer, kept for the next reader; one that cannot be had (the server down, one older than this route)
        leaves the last one kept."""
        try:
            with connection.connect() as client:
                response = client.get("/v1/machines/subscription-policy", timeout=5.0)
            if response.status_code != 200:
                raise CatalogConnectionError(f"HTTP {response.status_code}")
            value = cls.model_validate_json(response.content)
        except (httpx.HTTPError, CatalogConnectionError, ValueError, OSError) as error:   # ValueError: an unreadable token, an answer not read
            log.info("his switch rule could not be read from the server (%s): the last one kept stands", error)
            return cls._kept(connection)
        PRIVATE_FILES.replace_text(cls._path(connection), value.model_dump_json())
        connection.confirmed("switch-policy")
        return value
