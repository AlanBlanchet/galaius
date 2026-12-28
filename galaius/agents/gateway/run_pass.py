"""The pass of one run: what its calls to the person's connectors carry in place of this PC's token.

A pass says one thing to the server: this call is run R, playing role X, on this PC. Its secret is made and kept here, in the
connection's own private folder; the server is told its digest alone (`POST /v1/machines/run-passes`, on the PC's token) and
binds it to that run and role once: the same digest again is the same pass, another one for the same run is refused, so a
program holding this PC's token takes over no run that has its pass. It is asked as the run starts (`ahead`), else at its first
call. A run another started shows the server that one's pass, so its place in the launch chain is not this PC's word.

It is never in a run's environment, command line or answers: a run cannot print it, nor hand it to a child.

What it does not stop: a program running as the same user, outside every fence, reads this folder as it reads the PC's token."""

import contextvars
import hashlib
import logging
import os
import secrets
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import ClassVar, Self
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict

from galaius.agents.catalog.connection import CatalogConnection, CatalogConnectionError
from galaius.host.file_lock import exclusive
from galaius.host.private_files import PRIVATE_FILES

logger = logging.getLogger(__name__)


class PassRefused(Exception):
    """The run has no pass to call with: the words for its agent. `passing`: the server was not reached or was busy, so the same
    call may pass later. `asleep`: the server sees that run at work no more, or not yet."""

    def __init__(self, words: str, *, passing: bool = False, asleep: bool = False) -> None:
        super().__init__(words)
        self.passing, self.asleep = passing, asleep


class RunPasses(BaseModel):
    """The passes this PC's runs hold on one connection."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    connection: CatalogConnection
    #: Seconds one request for a pass may take.
    timeout: float = 5.0

    ROUTE: ClassVar[str] = "/v1/machines/run-passes"
    PREFIX: ClassVar[str] = "irp_"
    #: The header carrying the pass of the run that started this one.
    PARENT: ClassVar[str] = "x-galaius-parent-pass"
    #: The header naming that run, whether it has a pass to show or not: the server closes on it, and opens nothing by it.
    PARENT_RUN: ClassVar[str] = "x-galaius-parent-run"
    #: What a call answers for a pass the server holds no more (this PC linked again, a run left unused for long): asked anew.
    UNKNOWN: ClassVar[str] = "pass_unknown"
    #: What the server answers for a run its record does not say is at work: just started or resumed, that record on its way
    #: there; or over, its pass asleep until it is resumed. Asked again every `SETTLE_WAIT` for `SETTLE_SECONDS`.
    NOT_LIVE: ClassVar[str] = "run_not_live"
    SETTLE_SECONDS: ClassVar[float] = 15.0
    SETTLE_WAIT: ClassVar[float] = 1.0
    #: Days a pass no call used is kept here, longer than the server keeps its digest.
    KEPT_DAYS: ClassVar[float] = 60
    #: Seconds a server without passes is not asked again by this process.
    ABSENT_SECONDS: ClassVar[float] = 300.0
    _absent: ClassVar[dict[str, float]] = {}

    @classmethod
    def ahead(cls, run_id: str, then: Callable[[], None] | None = None) -> None:
        """Asks run `run_id`'s pass as it starts, beside the start: nothing waits for it, and one that fails is asked again at
        the run's first call. `then`: what is read on that pass right after, beside the start too (`ToolGateway.ahead`)."""
        def ask() -> None:
            try:
                if (connection := CatalogConnection.linked()) is not None:
                    cls(connection=connection).of(run_id)
            except (PassRefused, OSError, ValueError) as error:
                logger.warning("run %s: its pass is asked again at its first connector call: %s", run_id[:8], error)
            try:
                if then is not None:
                    then()
            except (PassRefused, OSError, ValueError) as error:
                logger.warning("run %s: what it was given is read at its first tool list: %s", run_id[:8], error)

        threading.Thread(target=contextvars.copy_context().run, args=(ask,), name=f"run-pass-{run_id[:8]}", daemon=True).start()

    def of(self, run_id: str | None) -> str | None:
        """Run `run_id`'s pass, asked now when it has none. None for a caller that is no run Galaius started here, and on a server
        that gives none: the PC's token then speaks, and the server decides what it opens. PassRefused when the run should
        have one and does not: its call goes nowhere, never on the PC's token instead."""
        run = self._run(run_id)
        if run is None:
            return None
        path = self._path(run.run_id)
        if (held := self._read(path)) is not None:
            with suppress(OSError):
                os.utime(path)
            return held
        if time.monotonic() < self._absent.get(self.connection.endpoint, 0.0):
            return None
        PRIVATE_FILES.directory(path.parent)
        with exclusive(os.open(path.with_suffix(".lock"), os.O_RDWR | os.O_CREAT, 0o600)):
            return self._read(path) or self._asked(run, path)

    def forget(self, run_id: str) -> None:
        """Its pass dropped here: the next `of` asks for a new one."""
        self._path(run_id).unlink(missing_ok=True)

    @staticmethod
    def _run(run_id: str | None):
        """The record of run `run_id`, a conversation the person began and carries on here included; None for no run, or one with no
        record here. A record that cannot be read now is no such answer: PassRefused, passing."""
        from galaius.agents import registry as reg   # noqa: PLC0415 — circular: the registry's providers read the catalog

        try:
            named = str(UUID(run_id or ""))
        except ValueError:
            return None
        try:
            return reg.get_run(named)
        except (OSError, ValueError) as error:
            raise PassRefused(f"this run's record cannot be read right now ({error}): it has no pass to call with", passing=True) from error

    @classmethod
    def settled(cls, ask: Callable[[], httpx.Response]) -> httpx.Response:
        """`ask`'s answer, asked again while it is `NOT_LIVE`; the last one once `SETTLE_SECONDS` passed."""
        ends = time.monotonic() + cls.SETTLE_SECONDS
        while cls.asleep(response := ask()) and time.monotonic() < ends:
            time.sleep(cls.SETTLE_WAIT)
        return response

    @classmethod
    def asleep(cls, response: httpx.Response) -> bool:
        if response.status_code != 409:
            return False
        try:
            answer = response.json()
        except ValueError:
            return False
        return isinstance(answer, dict) and answer.get("code") == cls.NOT_LIVE

    def _path(self, run_id: str) -> Path:
        return self.connection.cache("passes") / f"{UUID(run_id)}.pass"

    @staticmethod
    def _read(path: Path) -> str | None:
        try:
            return PRIVATE_FILES.read_secret(path)
        except ValueError:   # none there, or not private: asked anew
            return None

    def _asked(self, run, path: Path) -> str | None:
        """The pass kept under `path` once the server bound it. Its secret is on disk before the server hears of it: an answer
        lost on the way is asked again with the same one."""
        pending = path.with_suffix(".asked")
        if (secret := self._read(pending)) is None:
            secret = f"{self.PREFIX}{secrets.token_urlsafe(32)}"
            PRIVATE_FILES.write_secret(pending, secret)
        above = self._above(run.parent_run_id)
        parent = self._run(run.parent_run_id)
        shown = {**({} if above is None else {self.PARENT: above}), **({} if parent is None else {self.PARENT_RUN: parent.run_id})}
        body = {"run_id": run.run_id, "role_key": self.role(run), "pass_sha256": hashlib.sha256(secret.encode()).hexdigest()}
        try:
            with self.connection.connect() as client:
                response = self.settled(lambda: client.post(self.ROUTE, json=body, headers=shown, timeout=self.timeout))
        except (httpx.HTTPError, CatalogConnectionError) as error:
            raise PassRefused(f"this run has no pass yet: the Galaius server cannot be reached from this PC right now ({error})", passing=True) from error
        if response.status_code in (404, 405):
            self._absent[self.connection.endpoint] = time.monotonic() + self.ABSENT_SECONDS
            return None
        if self.asleep(response):
            raise PassRefused("the Galaius server does not see this run at work, so it gave it no pass: call again in a moment", passing=True, asleep=True)
        if not response.is_success:
            raise PassRefused(f"the Galaius server gave this run no pass (HTTP {response.status_code}): its connectors stay closed to it",
                              passing=response.status_code == 429 or response.status_code >= 500)
        os.replace(pending, path)
        self._sweep(path.parent)
        return secret

    def _above(self, parent_id: str | None) -> str | None:
        """The pass of the run that started this one, to show; None when it has none and gets none: over before it asked one, or not
        seen at work by the server, whose own record then names it. It never closes the run it started. PassRefused only while
        the server cannot answer: a pass is bound once, so its place in the chain is not lost to a bad moment."""
        from galaius.agents.registry import TERMINAL_STATUSES   # noqa: PLC0415 — circular, as `_run`

        parent = self._run(parent_id)
        if parent is None or (parent.status in TERMINAL_STATUSES and self._read(self._path(parent.run_id)) is None):
            return None
        try:
            return self.of(parent.run_id)
        except PassRefused as error:
            if error.passing and not error.asleep:
                raise
            return None

    @staticmethod
    def role(run) -> str | None:
        """The role a run calls as: its own, a member's holder its caller's (`ServedGateway.call_held`)."""
        return run.community.role if run.community is not None else run.agent

    @classmethod
    def _sweep(cls, folder: Path) -> None:
        cutoff = time.time() - cls.KEPT_DAYS * 86400
        for path in folder.iterdir():
            with suppress(OSError):
                if path.stat().st_mtime < cutoff:
                    path.unlink()
