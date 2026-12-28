"""The six requests a server makes about this PC's services, answered from this PC's OWN records.

A request names a service and a plan by its digest; it never carries a command, a folder or a host. What is started comes
from the plan this PC resolved and kept (`ServiceStore`); who may call comes from this PC's run registry (the run is at
work here, its owner's own, never a lent one), and the folder its files move to and from is that run's own.

- One process per (service, run), bound to the one project its first call named: another project for the same run, or
  another folder for the same project, is refused (`several_projects`) and ends it.
- A call id is answered once: asked again, its kept answer is given and nothing runs.
- A service that ended (idle too long, past a bound, by itself) says so at the next call (`stopped`, `folder_full`): never a
  silent fresh start. A folder that was full is emptied with it.
- `LIVE` services at once on a PC; another is `busy`.
- A call arriving within `HALT` seconds of a stop of its service is refused: sent before the stop, it must not start it again."""

import contextlib
import logging
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, ClassVar, Self
from uuid import UUID

from galaius_core import (
    MachineAgentAnswer, MachineAgentRequest, ServiceAnswer, ServiceCallRequest, ServiceInstallRequest, ServicePlanRequest, ServiceRefusal, ServiceRefused,
    ServiceRemoveRequest, ServicesRequest, ServiceStopRequest,
)
from galaius_core.tools.mcp_tool import McpTool
from pydantic import BaseModel, ConfigDict, Field, SkipValidation

from galaius.agents import registry as reg
from galaius.host.paths import UserPaths
from galaius.isolation.fence import available
from galaius.machine.services.fetch import KeptPlan, ServiceFetch
from galaius.machine.services.live import LiveService, ServiceBounds
from galaius.machine.services.store import ServiceRecord, ServiceStore
from galaius.machine.services.work import ServiceWork


logger = logging.getLogger(__name__)


class Held(BaseModel):
    """One live service of one run: the project its first call named and that run's own folder."""

    model_config = ConfigDict(arbitrary_types_allowed=True)
    live: LiveService
    project_id: UUID
    folder: Path
    work: ServiceWork


class ServiceDesk(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    store: ServiceStore
    #: Where the services' work folders are (`ServiceWork.root`).
    work: Path
    bounds: ServiceBounds = Field(default_factory=ServiceBounds)
    held: dict[tuple[str, UUID], Held] = Field(default_factory=dict)
    #: Why the service of a (service, run) ended, until its next call was told.
    ended: dict[tuple[str, UUID], ServiceRefused] = Field(default_factory=dict)
    #: A call id -> what it was answered (an answer, or its refusal), the newest `ANSWERS` of them.
    answered: OrderedDict = Field(default_factory=OrderedDict)
    #: When the server last asked to stop a service, for one run or (None) for all.
    halted: dict[tuple[str, UUID | None], float] = Field(default_factory=dict)
    installing: dict[str, threading.Thread] = Field(default_factory=dict)
    lock: SkipValidation[Any] = Field(default_factory=threading.RLock)
    watching: bool = False
    LIVE: ClassVar[int] = 2
    #: Seconds after a stop during which a call of that service is refused: one sent before the stop (its gift was still
    #: his then) and arriving after it must not start it again. A call delayed longer than this is not told apart.
    HALT: ClassVar[float] = 10.0
    ANSWERS: ClassVar[int] = 512
    #: Seconds between two looks at the live services (their folder's weight, their idle time, their run).
    WATCH: ClassVar[float] = 2.0
    #: How a service's program is started from its kept entry point: its own folder first on the path, never the person's site.
    RUNNER: ClassVar[str] = ("import importlib, sys\nsite, module, name = sys.argv[1:4]\nsys.argv = [sys.argv[4]]\nsys.path.insert(0, site)\n"
                             "value = importlib.import_module(module)\nfor part in name.split('.'):\n    value = getattr(value, part)\nsys.exit(value())")
    UNITS: ClassVar[str] = "galaius-service-live-"

    @classmethod
    def here(cls) -> Self:
        """This PC's desk; scopes a runner that was killed left behind are ended first."""
        desk = cls(store=ServiceStore.here(), work=UserPaths.service_work())
        desk.sweep()
        return desk

    def answer(self, request: MachineAgentRequest) -> MachineAgentAnswer:
        match request:
            case ServiceCallRequest():
                return self._call(request)
            case ServiceInstallRequest():
                self._install(request)
            case ServicePlanRequest():
                return MachineAgentAnswer(request_id=request.id, service_plan=self._plan(request).plan)
            case ServiceStopRequest():
                with self.lock:
                    now = time.monotonic()
                    self.halted = {key: at for key, at in self.halted.items() if now - at < self.HALT}
                    self.halted.update({(request.service, run): now for run in (request.runs or (None,))})
                self.stop(request.service, set(request.runs))
                return MachineAgentAnswer(request_id=request.id)
            case ServiceRemoveRequest():
                self.remove(request.service)
                return MachineAgentAnswer(request_id=request.id)
            case ServicesRequest():
                pass
            case _:
                raise ServiceRefused("not_installed", "this computer does not know that request about its services")
        return MachineAgentAnswer(request_id=request.id, services=self.services())

    def services(self) -> tuple[Any, ...]:
        """Every service as it stands. An install its runner did not live to end is said refused, so asking again starts it."""
        with self.lock:
            for record in self.store.records():
                if record.state == "installing" and not (record.service in self.installing and self.installing[record.service].is_alive()):
                    self.store.write(record.model_copy(update={"state": "refused", "refusal": ServiceRefusal(reason="index_unreachable")}))   # interrupted: asked again, it starts again
            return tuple(record.said for record in self.store.records())

    def stop(self, service: str, runs: set[UUID] | None = None, why: ServiceRefused | None = None) -> None:
        """Its processes ended in `runs` (none named: in every run). `why`: what its next call there is told."""
        with self.lock:
            keys = [key for key in self.held if key[0] == service and (not runs or key[1] in runs)]
            ending = [(key, self.held.pop(key)) for key in keys]
            for key, _ in ending:
                if why is not None:
                    self.ended[key] = why
        for _, held in ending:
            held.live.stop()

    def remove(self, service: str) -> None:
        """Stopped everywhere, then its program, its record and its work folders deleted; done as well when there is none."""
        ServiceStore.NAME.validate_python(service)
        self.stop(service)
        with self.lock:
            self.store.forget(service)
            for project in (self.work.iterdir() if self.work.is_dir() else ()):
                with contextlib.suppress(ValueError, OSError):
                    ServiceWork(root=self.work, project_id=UUID(project.name), service=service).remove()

    def leave(self) -> None:
        """This PC left its account: every service ended and deleted."""
        for record in self.store.records():
            self.remove(record.service)
        self.store.clear()

    def sweep(self) -> None:
        """Scopes of live services with no desk holding them (their runner was killed) are ended."""
        if (manager := shutil.which("systemctl")) is None:
            return
        listed = subprocess.run([manager, "--user", "list-units", "--no-legend", "--plain", "--all", f"{self.UNITS}*.scope"], capture_output=True, text=True, check=False, timeout=20)
        with self.lock:
            mine = {f"{held.live.unit}.scope" for held in self.held.values()}
        for unit in (line.split()[0] for line in listed.stdout.splitlines() if line.strip()):
            if unit.startswith(self.UNITS) and unit not in mine:
                subprocess.run([manager, "--user", "kill", "--signal=KILL", unit], capture_output=True, check=False, timeout=20)

    def _usable(self) -> None:
        if not sys.platform.startswith("linux"):
            raise ServiceRefused("not_linux", "a service is installed and run on a Linux computer only for now")
        if not available()[0]:
            raise ServiceRefused("fence_missing", "this computer cannot build the fence a service is installed and run in")

    def _plan(self, request: ServicePlanRequest) -> KeptPlan:
        self._usable()
        with tempfile.TemporaryDirectory(prefix="galaius-plan-") as scratch:
            kept = ServiceFetch.plan(request.package, Path(scratch))
        self.store.keep(kept)
        return kept

    def _install(self, request: ServiceInstallRequest) -> None:
        """The plan `plan_digest` names installed, on a thread of its own: this PC's kept plan, else planned again; never the request's."""
        kept = self.store.kept(request.plan_digest) or self._plan(request)
        if kept.plan.digest != request.plan_digest or kept.plan.package.identifier != request.package.identifier:
            raise ServiceRefused("digest_differs", "the plan to install is not the one this computer resolved: read it again before installing")
        with self.lock:
            record = self.store.record(request.service)
            under_way = request.service in self.installing and self.installing[request.service].is_alive()
            if record is not None and record.plan_digest == request.plan_digest and (record.state == "ready" or under_way):
                return
            if under_way:
                raise ServiceRefused("busy", "another version of this service is being installed on this computer")
            record = ServiceRecord(service=request.service, package=kept.plan.package, plan_digest=request.plan_digest, state="installing")
            self.store.write(record)
            self.installing[request.service] = threading.Thread(target=self._installed, args=(record, kept), daemon=True)
            self.installing[request.service].start()

    def _installed(self, record: ServiceRecord, kept: KeptPlan) -> None:
        """Its files downloaded and unpacked, its applications too, its tools read once in a throwaway folder; then `ready`,
        or `refused` with why."""
        try:
            self.stop(record.service, why=ServiceRefused("stopped", "the service was installed again: what it held is gone"))
            program = self.store.program(record.service, record.plan_digest)
            shutil.rmtree(program, ignore_errors=True)
            program.mkdir(mode=0o700, parents=True)
            ServiceFetch.install(kept, program)
            for app in kept.apps:
                if not (place := self.store.app(app)).is_dir():
                    place.mkdir(mode=0o700, parents=True)
                    try:
                        ServiceFetch.app(app, place)
                    except BaseException:
                        shutil.rmtree(place, ignore_errors=True)
                        raise
            ready = record.model_copy(update={"listing": self.store.listing(self.store.folders(record, kept))})
            with tempfile.TemporaryDirectory(prefix="galaius-tools-") as scratch:
                live = self._started(ready, kept, Path(scratch), f"{self.UNITS}read-{record.service[4:16]}")
                try:
                    tools = live.tools()
                finally:
                    live.stop()
            if not tools:
                raise ServiceRefused("list_moved", "the service lists no tool")
            self.store.write(ready.model_copy(update={"state": "ready", "tools": tools}))
        except ServiceRefused as refused:
            self.store.write(record.model_copy(update={"state": "refused", "refusal": refused.refusal}))
        except Exception:  # noqa: BLE001 — an install never stays « installing » for ever
            logger.exception("the install of service %s failed", record.service)
            self.store.write(record.model_copy(update={"state": "refused", "refusal": ServiceRefusal(reason="index_unreachable")}))

    def _started(self, record: ServiceRecord, kept: KeptPlan, work: Path, unit: str) -> LiveService:
        """The service of `record` started from its kept plan in `work`: its applications first on its path, galaius's own
        Python running its entry point."""
        program, *apps = self.store.folders(record, kept)
        module, _, name = kept.entry.partition(":")
        path = ":".join((*(str(place / app.folder) for place, app in zip(apps, kept.apps, strict=True)), "/usr/local/bin", "/usr/bin", "/bin"))
        python = Path(sys.executable)
        argv = LiveService.fenced(python, [str(python), "-I", "-c", self.RUNNER, str(program / "site"), module, name, kept.plan.command], (program, *apps),
                                  {"PATH": path, "PYTHONDONTWRITEBYTECODE": "1"}, work)
        return LiveService.start(argv, self.bounds, unit)

    def _run(self, run_id: UUID) -> Path:
        """The folder run `run_id` works in, by this PC's own registry: a run at work here, its owner's own. ServiceRefused
        `run_unknown` otherwise (no such run, an ended one, one lent to another person, one whose folder is gone)."""
        run = reg.get_run(str(run_id))
        lent = run is not None and ((run.subscription is not None and run.subscription.lent) or (run.fence is not None and bool(run.fence.lent_places)))
        if run is None or lent or run.status not in {"running", "waiting"} or not run.cwd or not (folder := Path(run.cwd).resolve()).is_dir():
            raise ServiceRefused("run_unknown", "no run of this computer's owner is at work here under that id")
        return folder

    def _call(self, request: ServiceCallRequest) -> MachineAgentAnswer:
        with self.lock:
            if (kept_answer := self.answered.get(request.id)) is not None:
                if isinstance(kept_answer, ServiceRefused):
                    raise kept_answer
                return kept_answer.model_copy(update={"request_id": request.id})
        self._usable()
        record = self.store.record(request.service)
        if record is None or record.state != "ready":
            raise ServiceRefused("not_installed", "the service is not installed on this computer")
        if request.plan_digest != record.plan_digest:
            raise ServiceRefused("digest_differs", "the service installed on this computer is not the one that was approved")
        if request.tools_digest != McpTool.digest(record.tools) or request.tool not in {tool.name for tool in record.tools}:
            raise ServiceRefused("list_moved", "the tools of the service installed on this computer are not those that were approved")
        folder, key = self._run(request.run_id), (request.service, request.run_id)
        with self.lock:
            if (why := self.ended.pop(key, None)) is not None:
                raise why
            if time.monotonic() - max(self.halted.get((request.service, None), float("-inf")), self.halted.get(key, float("-inf"))) < self.HALT:
                raise ServiceRefused("stopped", "the service was stopped for this run a moment ago: it is not started again by a call sent before that")
            held = self.held.get(key)
            bound = [other for other in self.held.values() if other.project_id == request.project_id and other.folder != folder]
            if (held is not None and (held.project_id != request.project_id or held.folder != folder)) or bound:
                self.stop(request.service, {request.run_id})
                raise ServiceRefused("several_projects", "a service works for one run in one project: it was ended")
            if held is None:
                if len(self.held) >= self.LIVE:
                    raise ServiceRefused("busy", f"{self.LIVE} services are already at work on this computer: try again when one has ended")
                work = ServiceWork(root=self.work, project_id=request.project_id, service=request.service)
                live = self._started(record, self.store.checked(record), work.make(), f"{self.UNITS}{request.service[4:16]}-{request.run_id.hex[:12]}")
                held = self.held[key] = Held(live=live, project_id=request.project_id, folder=folder, work=work)
                self._watch()
        try:
            held.work.take(folder, request.files)
            before = held.work.stamp()
            text, cut, failed = held.live.call(request.tool, request.arguments)
            self._weighed(held)
            files, left = held.work.hand(folder, before)
            outcome: MachineAgentAnswer | ServiceRefused = MachineAgentAnswer(request_id=request.id, service_answer=ServiceAnswer(text=text, cut=cut, failed=failed, files=files, files_left=left))
        except ServiceRefused as refused:
            if refused.refusal.reason == "busy":
                raise
            outcome = refused
        except OSError:
            outcome = ServiceRefused("file_refused", "the folder the service's files move through is not a plain folder: nothing was copied")
        with self.lock:
            if isinstance(outcome, ServiceRefused) and outcome.refusal.reason in {"stopped", "timed_out", "folder_full"} and self.held.get(key) is held:
                self.held.pop(key)
                self._ended(held, outcome)
            self.answered[request.id] = outcome
            while len(self.answered) > self.ANSWERS:
                self.answered.popitem(last=False)
        if isinstance(outcome, ServiceRefused):
            raise outcome
        return outcome

    @staticmethod
    def _ended(held: Held, why: ServiceRefused) -> None:
        """Its tree ended; a folder that was full is emptied, or no call could ever start it there again."""
        held.live.stop()
        if why.refusal.reason == "folder_full":
            with contextlib.suppress(OSError):
                held.work.remove()

    def _weighed(self, held: Held) -> None:
        size, files = held.work.weight()
        if size > self.bounds.folder or files > self.bounds.files:
            raise ServiceRefused("folder_full", "the service's folder is full: it is ended and its folder emptied, what it held is gone")

    def _watch(self) -> None:
        with self.lock:
            if not self.watching:
                self.watching = True
                threading.Thread(target=self._watched, daemon=True).start()

    def _watched(self) -> None:
        """While a service lives: one whose folder is over its bound, that had no call for too long, that ended by itself or
        whose run is no longer at work is ended. Stops when none is left."""
        while True:
            time.sleep(self.WATCH)
            with self.lock:
                looked = list(self.held.items())
                if not looked:
                    self.watching = False
                    return
            for (service, run_id), held in looked:
                why: ServiceRefused | None = None
                try:
                    self._run(run_id)
                except ServiceRefused:
                    self.stop(service, {run_id})
                    continue
                if not held.live.alive or held.live.idle > self.bounds.idle:
                    why = ServiceRefused("stopped", "the service ended since the last call: what it held is gone")
                else:
                    try:
                        self._weighed(held)
                    except ServiceRefused as refused:
                        why = refused
                    except OSError:
                        why = ServiceRefused("folder_full", "the service's folder can no longer be read: it is ended")
                if why is not None:
                    with self.lock:
                        if self.held.get((service, run_id)) is held:
                            self.held.pop((service, run_id))
                            self.ended[(service, run_id)] = why
                    self._ended(held, why)
