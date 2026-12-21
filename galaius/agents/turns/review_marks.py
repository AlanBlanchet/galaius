"""What the runtime's review asks did (`turn_reviews.TurnReviewWatch`) and what coordinators were shown of them
(`relations.card`): one registry-wide state file (`#turn-reviews.state`), read by both, imported by both."""

from __future__ import annotations

import time
from collections.abc import Callable
from functools import lru_cache

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from galaius.agents import registry as reg

#: How long a mark is kept: work weeks old is never asked about, nor shown, again.
KEPT_DAYS = 14
STATE = "turn-reviews"


class Marks(BaseModel):
    """Per review role and coordinator run (`key`), the time up to which its answers were looked at (`reviewed`); per
    review run the runtime asked, when (`asked`), the end of the turn whose durable rows went to the librarian
    (`forwarded`), and the end of the turn whose open rows a coordinator's card showed (`shown`)."""

    model_config = ConfigDict(extra="ignore")

    reviewed: dict[str, float] = Field(default_factory=dict)
    asked: dict[str, float] = Field(default_factory=dict)
    forwarded: dict[str, float] = Field(default_factory=dict)
    shown: dict[str, float] = Field(default_factory=dict)

    @staticmethod
    def key(role: str, coordinator: str) -> str:
        return f"{role}:{coordinator}"

    @classmethod
    def read(cls, raw: bytes | None) -> Marks:
        """The marks as written; an unreadable file reads as none (the watcher's start bounds what it asks about)."""
        try:
            return cls.model_validate_json(raw) if raw else cls()
        except ValidationError:
            return cls()

    def with_(self, other: Marks) -> Marks:
        """These marks and `other`'s, `other`'s winning where both have one."""
        return Marks(**{name: getattr(self, name) | getattr(other, name) for name in type(self).model_fields})

    def pruned(self, now: float) -> Marks:
        """Without the marks older than `KEPT_DAYS`."""
        kept = now - KEPT_DAYS * 86400
        return Marks(**{name: {run: at for run, at in getattr(self, name).items() if at >= kept} for name in type(self).model_fields})


def read() -> Marks:
    with reg.shared_state(STATE) as (raw, _write, _keep):
        return Marks.read(raw)


def seen() -> Marks:
    """The marks as last written, read without their lock, for a reader that never changes them (`relations._open`, asked
    under a run's own lock)."""
    return _parsed(reg.shared_state_seen(STATE))


@lru_cache(maxsize=1)
def _parsed(raw: bytes | None) -> Marks:
    return Marks.read(raw)


def update(change: Callable[[Marks], Marks]) -> None:
    """The stored marks replaced by `change` of them, under the state's lock (a leaf: nothing else is locked inside it)."""
    with reg.shared_state(STATE) as (raw, write, _keep):
        write(change(Marks.read(raw)).pruned(time.time()).model_dump_json().encode())
