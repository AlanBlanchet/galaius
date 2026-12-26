"""Whom a run may start beyond what its role's text lists (`GET /v1/machines/runs/{run}/holders`): the roles the server named when the run
asked for a connector it lacks, and those the person placed under its agent in its project's team. Each works under its own rights; the
asking one is given nothing."""

import logging
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, ValidationError

from galaius.agents.catalog.connection import CatalogConnection

logger = logging.getLogger(__name__)


class HolderAsks(BaseModel):
    model_config = ConfigDict(frozen=True)

    roles: tuple[str, ...] = ()

    @classmethod
    def told(cls, run_id: str | None, role: str) -> bool:
        """Whether run `run_id` may start `role` by its server's word, read now on this PC's token; a server not reached says no."""
        try:
            connection = CatalogConnection.linked() if run_id is not None and UUID(run_id) else None
            if connection is None:
                return False
            with connection.connect() as client:
                response = client.get(f"/v1/machines/runs/{run_id}/holders")
            return response.status_code == 200 and role in cls.model_validate_json(response.content).roles
        except (httpx.HTTPError, ValidationError, ValueError) as error:
            logger.warning("whom run %s may ask could not be read: %s", str(run_id)[:8], error)
            return False
