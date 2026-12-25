"""The model calling this server, and whether it reads pictures."""

import logging
from typing import Self

from pydantic import BaseModel, ConfigDict

from galaius.account.caller import Caller
from galaius.agents import registry as run_registry
from galaius.catalog import models as model_catalog
from galaius.inference import ollama

_log = logging.getLogger("galaius")


class CallerModel(BaseModel):
    """The model calling this server, as far as it is known: its run's record names it. A client outside every run, or a
    model nothing describes, is taken to read images."""

    model_config = ConfigDict(frozen=True)
    id: str | None = None
    reads_images: bool = True

    @classmethod
    def current(cls) -> Self:
        try:
            run_id = Caller.current().environment.get("GALAIUS_RUN_ID")
            run = run_registry.get_run(run_id) if run_id else None
            if run is None or run.model is None:
                return cls()
            return cls(id=run.model, reads_images=cls._image_input(run.model) is not False)
        except (OSError, ValueError):  # a hint that cannot be read never costs the caller its capture
            _log.warning("the calling model could not be read; handing it the picture", exc_info=True)
            return cls()

    @staticmethod
    def _image_input(model: str) -> bool | None:
        """What the model's own source says: the local Ollama daemon for a model it serves (`name:tag`), else the
        cached provider catalog; None when neither knows."""
        if ":" in model or model.startswith("ollama/"):
            name = model.removeprefix("ollama/")
            local = next((found for found in ollama.discover_cached() if found.name == name and found.capabilities), None)
            if local is not None:
                return local.vision
        return model_catalog.reads_images(model)
