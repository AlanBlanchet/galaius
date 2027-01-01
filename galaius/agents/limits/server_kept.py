"""An answer of his server this PC reads with its own token and keeps beside the agent catalog: asked while the server answers, at
most once per `CatalogConnection.REUSE_SECONDS`, the last one kept read otherwise. A PC linked to no server, or never answered,
reads the stated defaults (his switch rule, `SwitchPolicy`; the names of his accounts, `login_names.AccountNames`)."""

import logging
from pathlib import Path
from typing import ClassVar, Self

import httpx
from pydantic import BaseModel, ConfigDict, ValidationError

from galaius.agents.catalog.connection import CatalogConnection, CatalogConnectionError
from galaius.host.private_files import PRIVATE_FILES

log = logging.getLogger(__name__)


class ServerKept(BaseModel):
    """One such answer: `ROUTE` it is read from, `KEPT` the name it is kept under, `SAID` what the log calls it."""

    model_config = ConfigDict(frozen=True)

    ROUTE: ClassVar[str]
    KEPT: ClassVar[str]
    SAID: ClassVar[str]

    @classmethod
    def current(cls, *, online: bool) -> Self:
        """This PC's reading of it: asked again when `online` (at most once per `CatalogConnection.REUSE_SECONDS`), else the one
        kept; the stated defaults on a PC linked to no server or never answered."""
        if (connection := cls.server()) is None:
            return cls()
        if not online:
            return cls._kept(connection)
        return connection.recent(cls.KEPT, lambda _: cls._asked(connection), kept=lambda _: cls._read(connection))

    @classmethod
    def server(cls) -> CatalogConnection | None:
        """The server this PC is linked to; None: none, or its link cannot be read now."""
        try:
            return CatalogConnection.linked()
        except (CatalogConnectionError, ValueError, OSError) as error:
            log.warning("%s could not be read: %s", cls.SAID, error)
            return None

    @classmethod
    def _path(cls, connection: CatalogConnection) -> Path:
        """One file per server and company: a PC linked elsewhere never reads another's."""
        return connection.cache(f"{cls.KEPT}.json")

    @classmethod
    def _kept(cls, connection: CatalogConnection) -> Self:
        return cls._read(connection) or cls()

    @classmethod
    def _read(cls, connection: CatalogConnection) -> Self | None:
        """The one on disk, None when there is none this galaius reads."""
        try:
            return cls.model_validate_json(cls._path(connection).read_bytes())
        except (OSError, ValidationError):
            return None

    @classmethod
    def _asked(cls, connection: CatalogConnection) -> Self:
        """The server's answer, kept for the next reader; one that cannot be had (the server down, one older than this route)
        leaves the last one kept."""
        try:
            connection.confirmed(cls._asking())
            with connection.connect() as client:
                response = client.get(cls.ROUTE, timeout=5.0)
            if response.status_code != 200:
                raise CatalogConnectionError(f"HTTP {response.status_code}")
            return cls.keep(connection, response.content)
        except (httpx.HTTPError, CatalogConnectionError, ValueError, OSError) as error:   # ValueError: an unreadable token, an answer not read
            log.info("%s could not be read from the server (%s): the last one kept stands", cls.SAID, error)
            return cls._kept(connection)

    @classmethod
    def keep(cls, connection: CatalogConnection, answer: bytes) -> Self:
        """`answer`, the server's to `ROUTE` just now (this reader's own ask, or another reader's of the same route): kept for
        the next reader, who asks nothing while it covers (`CatalogConnection.recent`). ValueError, OSError: not read, not kept."""
        value = cls.model_validate_json(answer)
        PRIVATE_FILES.replace_text(cls._path(connection), value.model_dump_json())
        connection.confirmed(cls.KEPT)
        connection.confirmed(cls._asking())
        return value

    @classmethod
    def _asking(cls) -> str:
        return f"{cls.KEPT}-asked"

    @classmethod
    def asked_within(cls, seconds: float) -> bool:
        """Whether a process of this PC asked its server for it under `seconds` ago, answered or not: a reader with nothing
        pressing waits that long before asking again (a server down is not asked at every start)."""
        connection = cls.server()
        return connection is not None and connection.confirmed_tag(cls._asking(), within=seconds) is not None
