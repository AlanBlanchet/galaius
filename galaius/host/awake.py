"""When this computer was looking at its agents, and the stretches it was not: off, asleep, or its service down."""

import json
from typing import ClassVar, Self

from pydantic import BaseModel, ConfigDict


class Awake(BaseModel):
    """The looks this computer's service took at its agents, as the stretches between two of them longer than `GAP` (`away`):
    nothing here could resume a run, hand a report or start a turn then, so none of that time counts against what waited
    (`seconds`). Owner 2027-01-01, after his PC was off 29 h: 13 runs at work when it stopped stayed stopped, a day being
    counted on the clock. A stretch is written by the first look after it (`seen`); until then a reader counts it from the
    last look on, so a reader ahead of that look after a boot or a wake reads the same."""

    model_config = ConfigDict(frozen=True)

    #: Seconds between two looks past which none was taken: a look comes every few seconds, a loaded one within a minute or two.
    GAP: ClassVar[float] = 300.0
    #: The stretches kept, the newest: a computer suspended several times a day for months.
    KEPT: ClassVar[int] = 500
    #: How long before a stretch began a run's end still counts as that stop's (`left_between`): the time a shutdown takes its
    #: programs down, its service's last look somewhere in it.
    STOPPING: ClassVar[float] = 120.0

    #: When its service last looked; None: none ever did here.
    looked: float | None = None
    #: Each stretch with no look, oldest first: its last look before, its first look after.
    away: tuple[tuple[float, float], ...] = ()

    @classmethod
    def read(cls, raw: bytes | None) -> Self:
        """What `written` wrote; nothing kept, or a note that cannot be read, is a computer that was never away."""
        try:
            return cls.model_validate(json.loads(raw)) if raw else cls()
        except ValueError:
            return cls()

    def written(self) -> bytes:
        return self.model_dump_json().encode()

    def seen(self, now: float) -> Self:
        """After a look at `now`: the stretch since the look before is kept when it was longer than `GAP`."""
        return type(self)(looked=now, away=(self.away + self._open(now))[-self.KEPT:])

    def _open(self, now: float) -> tuple[tuple[float, float], ...]:
        """The stretch since its last look, when no look came for longer than `GAP`: not written yet."""
        return ((self.looked, now),) if self.looked is not None and now - self.looked > self.GAP else ()

    def seconds(self, since: float, now: float) -> float:
        """Seconds this computer was looking between `since` and `now`."""
        away = sum(max(0.0, min(until, now) - max(start, since)) for start, until in (*self.away, *self._open(now)))
        return max(0.0, now - since - away)

    def left_between(self, first: float, last: float, now: float) -> bool:
        """Whether a stretch with no look began between `first` and `last` (`STOPPING` before it included) or held one of them:
        what ended then may have ended with this computer."""
        return any(start - self.STOPPING <= last and until >= first for start, until in (*self.away, *self._open(now)))
