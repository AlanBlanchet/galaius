"""The owner's levels on this PC as the web and the PC's own CLI change them.

From the web (a request signed by the server, `galaius_core.PlaceLevelRequest` and siblings): a
level applies at once, either way; whatever the server signs, a widening never opens the home folder
itself, anything outside it, a hidden name or a credential store (`PlaceMap.web_refusal`): those
open only here (`galaius machine places`). Browsing from the web lists folder names inside the home
folder, within a page budget; file names and the rest only while the owner switched it on here
(`galaius machine browse on`). A review of staged writes can be read, dropped or accepted from the
web (`PlaceDesk.keep`); one the web cannot show whole, one holding files that run later by themselves
and one in a folder the web may not open are accepted only here.

Every change, refusal, browse page and review outcome lands in the PC's own append-only
`places.log` with its digest; the server's audit keeps the digest only."""

import hashlib
import json
import sys
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from galaius_core import (
    MachineAgentAnswer, MachineAgentRequest, MachineFence, MachinePlaceReview, MachinePlacesView, PlaceAcceptRequest, PlaceBrowseRequest, PlaceCancelRequest,
    PlaceDiscardRequest, PlaceLevel, PlaceLevelRequest, PlaceReviewRequest, PlaceReviewsRequest, PlacesRequest, ReviewRefused, StopActor,
)

from galaius_core.wire import fitted

from galaius.agents import registry as reg
from galaius.isolation.fence import available
from galaius.machine.places.levels import SUGGESTED_SANDBOX, split

if TYPE_CHECKING:
    from galaius.machine.connection.config import MachineConfig
    from galaius.machine.connection.runner import MachineRunner

LOG = "places.log"


class PlaceDesk:
    """One runner's levels: read and changed under its machine-file lock (`MachineRunner.update`)."""

    def __init__(self, runner: "MachineRunner") -> None:
        self.runner = runner

    def _log(self, op: str, **entry: object) -> None:
        self.runner.audit(LOG, {"op": op, **{key: str(value) if isinstance(value, UUID) else value for key, value in entry.items()}})

    @staticmethod
    def digest(config: "MachineConfig", change_id: UUID, path: str, level: PlaceLevel, previous: PlaceLevel) -> str:
        """sha256 of the canonical change: what the PC's log and the server's audit both keep."""
        canonical = {"machine_id": str(config.machine_id), "id": str(change_id), "path": path, "level": level, "previous": previous}
        return hashlib.sha256(json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    def view(self, config: "MachineConfig") -> MachinePlacesView:
        fence, reason = available()
        return MachinePlacesView(places=config.place_map().entries(), browse=config.browse,
                                 # The web's field bounds what this PC may say about its fence: cut here, never refused
                                 # (2026-10-15: a long AppArmor recipe raised, and the Data page showed the dump).
                                 fence=MachineFence(platform=sys.platform, available=fence, on=config.fence_agents, reason=fitted(MachineFence, "reason", reason)),
                                 suggested_sandbox="" if SUGGESTED_SANDBOX in config.places else SUGGESTED_SANDBOX)

    def request(self, path: str, level: PlaceLevel, initiator: UUID | None) -> str:
        """A level asked from the web, applied at once (a widening only where `web_refusal` allows
        it); the change's digest."""
        outcome: list[tuple[str, PlaceLevel, bool]] = []

        def change(config: "MachineConfig") -> "MachineConfig":
            places, parts = config.place_map(), split(path)
            previous, widens = places.level(parts), places.widens(path, level)
            if widens and (said := places.web_refusal(parts)) is not None:
                raise PermissionError(said)
            outcome.append((self.digest(config, uuid4(), path, level, previous), previous, widens))
            return config.with_place(path, level)

        try:
            self.runner.update(change)
        except PermissionError as refusal:
            self._log("level", path=path, level=level, method="web-refused", reason=str(refusal), initiator_account=initiator)
            raise
        digest, previous, widens = outcome[0]
        self._log("level", path=path, level=level, previous=previous, method="web-widen" if widens else "web-narrow", initiator_account=initiator, digest=digest)
        if not widens:
            self._stop_fenced()
        return digest

    def _stop_fenced(self) -> None:
        """After a narrowing: every fenced agent turn running now stops (a turn keeps the view it
        started with); its next turn is built from the narrowed levels."""
        stopped = [run.run_id for run in reg.running_runs() if run.fence is not None and reg.stop(run.run_id, by=StopActor(kind="place_removed"))]
        if stopped:
            self._log("stopped", runs=stopped, reason="a folder level was narrowed")

    def set_here(self, path: str, level: PlaceLevel) -> "MachineConfig":
        """The owner sets a level on this PC itself: applied at once, whichever way it goes."""
        places = self.runner.load().place_map()
        before, widens = places.level(split(path)), places.widens(path, level)
        config = self.runner.update(lambda current: current.with_place(path, level))
        self._log("level", path=path, level=level, previous=before, method="pc", digest=self.digest(config, uuid4(), path, level, before))
        if not widens:
            self._stop_fenced()
        return config

    def accept(self, review_id: UUID, digest: str) -> MachinePlaceReview:
        """The owner, on this PC, applies one review whose digest he read (its folder must still be write-after-review)."""
        return self._apply(review_id, digest)

    def keep(self, review_id: UUID, digest: str, initiator: UUID | None) -> MachinePlaceReview:
        """The same from the web, for what it could show him whole, in a folder the web may open (`PlaceMap.web_refusal`)."""
        try:
            return self._apply(review_id, digest, web=True, initiator=initiator)
        # OSError: refused (`PermissionError`), or a write that failed halfway (a full disk).
        except OSError as refusal:
            self._log("review", review_id=review_id, outcome="refused" if isinstance(refusal, PermissionError) else "failed", method="web", reason=str(refusal), initiator_account=initiator, digest=digest)
            raise

    def _apply(self, review_id: UUID, digest: str, *, web: bool = False, initiator: UUID | None = None) -> MachinePlaceReview:
        """One accept at a time, under the machine-file lock: a level narrowed meanwhile wins."""
        applied: list[MachinePlaceReview] = []

        def apply(config: "MachineConfig") -> "MachineConfig":
            place, places = self.runner.reviews.place(review_id), config.place_map()
            if not places.project_place(place):   # a project takes no level
                if places.reach(split(place)) != "write_on_review":
                    raise ReviewRefused("folder_closed", f"{place} is no longer write-after-review here: discard this review")
                if web and (said := places.web_refusal(split(place))) is not None:
                    raise ReviewRefused("pc_only", said)
            applied.append(self.runner.reviews.accept(review_id, digest, places.review_folder(place), web=web))
            return config

        self.runner.update(apply)
        review = applied[0]
        self._log("review", review_id=review_id, place=review.place, outcome="accepted", method="web" if web else "pc-confirm", files=len(review.files), digest=review.digest,
                  **({"initiator_account": initiator} if web else {}))
        return review

    def answer(self, request: MachineAgentRequest) -> MachineAgentAnswer:
        """One web request about places (already checked: this machine, signed, not expired)."""
        config, reviews = self.runner.load(), self.runner.reviews
        initiator = getattr(request, "initiator_account", None)
        match request:
            case PlacesRequest():
                return MachineAgentAnswer(request_id=request.id, places=self.view(config))
            case PlaceLevelRequest():
                digest = self.request(request.path, request.level, initiator)
                return MachineAgentAnswer(request_id=request.id, places=self.view(self.runner.load()), detail="applied", digest=digest)
            case PlaceCancelRequest():
                raise PermissionError("no change waits on this PC: a level asked from the web applies at once")
            case PlaceBrowseRequest():
                self.runner.browse_budget.take()
                entries, cursor = config.place_map().browse(request.path, request.cursor, everywhere=config.browse)
                self._log("browse", path=request.path, cursor=request.cursor, initiator_account=initiator)
                return MachineAgentAnswer(request_id=request.id, browse=entries, cursor=cursor, truncated=cursor is not None)
            case PlaceReviewsRequest():
                return MachineAgentAnswer(request_id=request.id, reviews=reviews.list()[-100:])
            case PlaceReviewRequest():
                place = reviews.place(request.review_id)
                review, lines, following = reviews.read(request.review_id, config.place_map().review_folder(place), after=request.after)
                return MachineAgentAnswer(request_id=request.id, reviews=(review,), lines=lines, cursor=following, truncated=following is not None)
            case PlaceAcceptRequest():
                review = self.keep(request.review_id, request.digest, initiator)
                return MachineAgentAnswer(request_id=request.id, detail="accepted", digest=review.digest)
            case PlaceDiscardRequest():
                review = reviews.discard(request.review_id)
                self._log("review", review_id=request.review_id, place=review.place, outcome="discarded", method="web", initiator_account=initiator, digest=review.digest)
                return MachineAgentAnswer(request_id=request.id, detail="discarded", digest=review.digest)
        raise PermissionError(f"{request.op} is not a place request")
