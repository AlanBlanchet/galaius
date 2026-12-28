"""The six requests a server makes about this PC's services, answered from this PC's OWN records.

A request names a service and a plan by its digest; it never carries a command, a folder or a host. What is started comes
from the plan this PC resolved and kept (`ServiceStore`); who may call comes from this PC's run registry (the run is at
work here, its owner's own, never a lent one), and the folder its files move to and from is that run's own.

- One process per (service, run), bound to the one project its first call named: another project for the same run, or
  another folder for the same project, is refused (`several_projects`) and ends it.
- A file goes in, and a file comes out, only where the calling run's own fence lets that run read and write at this call
  (`RunFolder`): a service is no way round a level.
- A call id is answered once: asked again, its kept answer is given and nothing runs; arriving again while the first is
  still under way, it is `busy`.
- A service that ended (idle too long, past a bound, by itself) says so at the next call (`stopped`, `folder_full`): never a
  silent fresh start. A folder that was full is emptied with it.
- `LIVE` services at once on a PC, those starting counted; another is `busy`.
- A call arriving within `HALT` seconds of a stop of its service is refused: sent before the stop, it must not start it again.
- The desk's lock is held for its own records only, never while a service is started, asked or ended: a service that takes
  its time holds no other one, and a stop always gets through (one asked while a service starts ends that start).
- No process of a service runs that the desk does not know: it is handed each one as soon as it exists (`Starting.live`,
  `Install.live`), so a stop, a removal and the watch reach a service that is not ready yet, or never will be.
- An install is ended by a removal: whatever it was doing is killed, and it writes no record afterwards."""

import contextlib
import hashlib
import logging
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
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
from galaius.machine.services.work import RunFolder, ServiceWork


logger = logging.getLogger(__name__)


class Held(BaseModel):
    """One live service of one run: the project its first call named and that run's own folder."""

    model_config = ConfigDict(arbitrary_types_allowed=True)
    live: LiveService
    project_id: UUID
    folder: Path
    work: ServiceWork


class Starting(BaseModel):
    """One service being started for a run, with the desk's lock free. `wanted`: False once a stop asked for it meanwhile.
    `live`: its process tree, from the moment it exists."""

    model_config = ConfigDict(arbitrary_types_allowed=True)
    wanted: bool = True
    live: LiveService | None = None


class Install(BaseModel):
    """One install under way, and what a removal ends it by."""

    model_config = ConfigDict(arbitrary_types_allowed=True)
    thread: SkipValidation[Any] = None
    cancelled: SkipValidation[Any] = Field(default_factory=threading.Event)
    #: The scope of the step it is in (a name, or a pattern of names): a download, the service whose tools it reads.
    unit: str = ""
    #: The service whose tools it is reading, from the moment its process exists.
    live: LiveService | None = None

    def born(self, live: LiveService) -> None:
        self.live = live
        if self.cancelled.is_set():
            live.kill()

    @property
    def alive(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    def step(self, unit: str) -> str:
        """`unit`, noted as the step now under way. ServiceRefused `stopped` once the install was ended."""
        self.unit = unit
        if self.cancelled.is_set():
            raise ServiceRefused("stopped", "the install was ended: the service was removed")
        return unit

    def end(self, seconds: float = 30.0) -> None:
        """Ended, the step it is in killed until its thread is gone or `seconds` passed (it then ends at its next step)."""
        self.cancelled.set()
        until = time.monotonic() + seconds
        while self.alive and time.monotonic() < until:
            if (live := self.live) is not None:
                live.kill()
            if self.unit and (manager := shutil.which("systemctl")) is not None:
                subprocess.run([manager, "--user", "kill", "--signal=KILL", f"{self.unit}.scope"], capture_output=True, check=False, timeout=20)
            self.thread.join(0.5)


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
    installing: dict[str, Install] = Field(default_factory=dict)
    #: The (service, run) being started, outside the lock.
    starting: dict[tuple[str, UUID], Starting] = Field(default_factory=dict)
    #: The call ids under way.
    calling: set[UUID] = Field(default_factory=set)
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
    #: What every scope of a live service is named by, before the mark of the data folder it belongs to (`units`).
    UNITS: ClassVar[str] = "galaius-service-live-"

    @property
    def units(self) -> str:
        """What the scopes of THIS desk's live services are named by: `UNITS` and a mark of its store's folder. One person's
        service manager is shared by every galaius he runs (his own, a copy, a test PC): each ends only its own leftovers."""
        return f"{self.UNITS}{hashlib.sha256(str(self.store.root.resolve()).encode()).hexdigest()[:10]}-"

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
                if record.state == "installing" and not (record.service in self.installing and self.installing[record.service].alive):
                    self.store.write(record.model_copy(update={"state": "refused", "refusal": ServiceRefusal(reason="index_unreachable")}))   # interrupted: asked again, it starts again
            return tuple(record.said for record in self.store.records())

    def stop(self, service: str, runs: set[UUID] | None = None, why: ServiceRefused | None = None) -> None:
        """Its processes ended in `runs` (none named: in every run), one still starting as soon as it has started. `why`:
        what its next call there is told."""
        with self.lock:
            keys = [key for key in self.held if key[0] == service and (not runs or key[1] in runs)]
            ending = [(key, self.held.pop(key)) for key in keys]
            unwanted = [starting for key, starting in self.starting.items() if key[0] == service and (not runs or key[1] in runs)]
            for starting in unwanted:
                starting.wanted = False
            for key, _ in ending:
                if why is not None:
                    self.ended[key] = why
            while len(self.ended) > self.ANSWERS:   # a run that never calls again is never told: the oldest go
                self.ended.pop(next(iter(self.ended)))
        for _, held in ending:
            held.live.stop()
        for starting in unwanted:
            if (live := starting.live) is not None:
                live.kill()   # whoever is starting it finds it ended, and gives its place back

    def remove(self, service: str) -> None:
        """Its install ended if one is under way, stopped everywhere, then its program, its record and its work folders
        deleted; done as well when there is none."""
        ServiceStore.NAME.validate_python(service)
        with self.lock:
            install = self.installing.get(service)
        if install is not None:
            install.end()
        self.stop(service)
        with self.lock:
            if install is not None and not install.alive and self.installing.get(service) is install:
                self.installing.pop(service)
            self.store.forget(service)
            for project in (self.work.iterdir() if self.work.is_dir() else ()):
                with contextlib.suppress(ValueError, OSError):
                    ServiceWork(root=self.work, project_id=UUID(project.name), service=service).remove()
                with contextlib.suppress(OSError):   # a project no service works for any more keeps no folder here
                    project.rmdir()
            with contextlib.suppress(OSError):
                self.work.rmdir()

    def leave(self) -> None:
        """This PC left its account: every service ended and deleted."""
        for record in self.store.records():
            self.remove(record.service)
        self.store.clear()

    def sweep(self) -> None:
        """Scopes of this data folder's live services (`units`) that this desk does not hold (their runner was killed) are
        ended; a scope of another galaius of the same person is not looked at."""
        if (manager := shutil.which("systemctl")) is None:
            return
        listed = subprocess.run([manager, "--user", "list-units", "--no-legend", "--plain", "--all", f"{self.units}*.scope"], capture_output=True, text=True, check=False, timeout=20)
        with self.lock:
            mine = {f"{held.live.unit}.scope" for held in self.held.values()}
        for unit in (line.split()[0] for line in listed.stdout.splitlines() if line.strip()):
            if unit.startswith(self.units) and unit not in mine:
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
            under_way = request.service in self.installing and self.installing[request.service].alive
            if record is not None and record.plan_digest == request.plan_digest and (record.state == "ready" or under_way):
                return
            if under_way:
                raise ServiceRefused("busy", "another version of this service is being installed on this computer")
            record = ServiceRecord(service=request.service, package=kept.plan.package, plan_digest=request.plan_digest, state="installing")
            self.store.write(record)
            install = self.installing[request.service] = Install()
            install.thread = threading.Thread(target=self._installed, args=(record, kept, install), daemon=True)
            install.thread.start()
            self._watch()

    def _installed(self, record: ServiceRecord, kept: KeptPlan, install: Install) -> None:
        """Its files downloaded and unpacked, its applications too, its tools read once in a throwaway folder under the
        bounds of a call; then `ready`, or `refused` with why. Ended by a removal (`Install.end`): no record is written."""
        try:
            self.stop(record.service, why=ServiceRefused("stopped", "the service was installed again: what it held is gone"))
            program = self.store.program(record.service, record.plan_digest)
            shutil.rmtree(program, ignore_errors=True)
            program.mkdir(mode=0o700, parents=True)
            ServiceFetch.install(kept, program, install.step(ServiceFetch.unit_name()))
            for app in kept.apps:
                if not (place := self.store.app(app)).is_dir():
                    unit = install.step(ServiceFetch.unit_name())
                    place.mkdir(mode=0o700, parents=True)
                    try:
                        ServiceFetch.app(app, place, unit)
                    except BaseException:
                        shutil.rmtree(place, ignore_errors=True)
                        raise
            ready = record.model_copy(update={"listing": self.store.listing(self.store.folders(record, kept))})
            with tempfile.TemporaryDirectory(prefix="galaius-tools-") as scratch:
                unit = f"{self.units}read-{record.service[4:16]}"
                install.step(f"{unit}-*")
                try:
                    live = self._started(ready, kept, Path(scratch), unit, install.born)
                    try:
                        tools = live.tools()
                    finally:
                        live.stop()
                finally:
                    install.live = None
            if not tools:
                raise ServiceRefused("list_moved", "the service lists no tool")
            self._settled(install, ready.model_copy(update={"state": "ready", "tools": tools}))
        except ServiceRefused as refused:
            self._settled(install, record.model_copy(update={"state": "refused", "refusal": refused.refusal}))
        except Exception:  # noqa: BLE001 — an install never stays « installing » for ever
            logger.exception("the install of service %s failed", record.service)
            self._settled(install, record.model_copy(update={"state": "refused", "refusal": ServiceRefusal(reason="index_unreachable")}))

    def _settled(self, install: Install, record: ServiceRecord) -> None:
        """What an install ended as, written; of one a removal ended, nothing is written and what it had put down is deleted."""
        with self.lock:
            if install.cancelled.is_set():
                self.store.forget(record.service)
            else:
                self.store.write(record)

    def _started(self, record: ServiceRecord, kept: KeptPlan, work: Path, unit: str, born: Callable[[LiveService], None]) -> LiveService:
        """The service of `record` started from its kept plan in `work`: its applications first on its path, galaius's own
        Python running its entry point. `born` is handed its process tree as soon as it exists (`LiveService.start`)."""
        program, *apps = self.store.folders(record, kept)
        module, _, name = kept.entry.partition(":")
        path = ":".join((*(str(place / app.folder) for place, app in zip(apps, kept.apps, strict=True)), "/usr/local/bin", "/usr/bin", "/bin"))
        python = Path(sys.executable)
        argv = LiveService.fenced(python, [str(python), "-I", "-c", self.RUNNER, str(program / "site"), module, name, kept.plan.command], (program, *apps),
                                  {"PATH": path, "PYTHONDONTWRITEBYTECODE": "1"}, work)
        return LiveService.start(argv, self.bounds, unit, work, born)

    def _run(self, run_id: UUID) -> RunFolder:
        """The folder run `run_id` works in, with that run's own fence, by this PC's own registry: a run at work here, its
        owner's own. ServiceRefused `run_unknown` otherwise (no such run, an ended one, one lent to another person, one
        whose folder is gone)."""
        run = reg.get_run(str(run_id))
        lent = run is not None and ((run.subscription is not None and run.subscription.lent) or (run.fence is not None and bool(run.fence.lent_places)))
        if run is None or lent or run.status not in {"running", "waiting"} or not run.cwd or not (folder := Path(run.cwd).resolve()).is_dir():
            raise ServiceRefused("run_unknown", "no run of this computer's owner is at work here under that id")
        return RunFolder(path=folder, spec=run.fence)

    def _call(self, request: ServiceCallRequest) -> MachineAgentAnswer:
        """One call, its id held from its arrival to its answer: the same id is never under way twice."""
        with self.lock:
            if (kept_answer := self.answered.get(request.id)) is not None:
                if isinstance(kept_answer, ServiceRefused):
                    raise kept_answer
                return kept_answer.model_copy(update={"request_id": request.id})
            if request.id in self.calling:
                raise ServiceRefused("busy", "this call is already under way on this computer: asked again later, it gets its answer")
            self.calling.add(request.id)
        try:
            return self._called(request)
        finally:
            with self.lock:
                self.calling.discard(request.id)

    def _called(self, request: ServiceCallRequest) -> MachineAgentAnswer:
        self._usable()
        record = self.store.record(request.service)
        if record is None or record.state != "ready":
            raise ServiceRefused("not_installed", "the service is not installed on this computer")
        if request.plan_digest != record.plan_digest:
            raise ServiceRefused("digest_differs", "the service installed on this computer is not the one that was approved")
        if request.tools_digest != McpTool.digest(record.tools) or request.tool not in {tool.name for tool in record.tools}:
            raise ServiceRefused("list_moved", "the tools of the service installed on this computer are not those that were approved")
        run, key = self._run(request.run_id), (request.service, request.run_id)
        folder = run.path
        with self.lock:
            if (why := self.ended.pop(key, None)) is not None:
                raise why
            if time.monotonic() - max(self.halted.get((request.service, None), float("-inf")), self.halted.get(key, float("-inf"))) < self.HALT:
                raise ServiceRefused("stopped", "the service was stopped for this run a moment ago: it is not started again by a call sent before that")
            held = self.held.get(key)
            bound = [other for other in self.held.values() if other.project_id == request.project_id and other.folder != folder]
            several = (held is not None and (held.project_id != request.project_id or held.folder != folder)) or bool(bound)
            if held is None and not several:
                if key in self.starting:
                    raise ServiceRefused("busy", "the service is being started for this run: try again in a moment")
                if len(self.held) + len(self.starting) >= self.LIVE:
                    raise ServiceRefused("busy", f"{self.LIVE} services are already at work on this computer: try again when one has ended")
                self.starting[key] = Starting()
        if several:
            self.stop(request.service, {request.run_id})
            raise ServiceRefused("several_projects", "a service works for one run in one project: it was ended")
        if held is None:
            held = self._begun(request, record, folder)
        try:
            held.work.take(run, request.files)
            before = held.work.stamp()
            text, cut, failed = held.live.call(request.tool, request.arguments)
            held.live.weigh()
            files, left = held.work.hand(run, before)
            outcome: MachineAgentAnswer | ServiceRefused = MachineAgentAnswer(request_id=request.id, service_answer=ServiceAnswer(text=text, cut=cut, failed=failed, files=files, files_left=left))
        except ServiceRefused as refused:
            if refused.refusal.reason == "busy":
                raise
            outcome = refused
        except OSError:
            outcome = ServiceRefused("file_refused", "the folder the service's files move through is not a plain folder: nothing was copied")
        over = isinstance(outcome, ServiceRefused) and outcome.refusal.reason in {"stopped", "timed_out", "folder_full"}
        with self.lock:
            if over and outcome.refusal.reason == "stopped" and (why := self.ended.pop(key, None)) is not None:
                outcome = why   # the watch ended it under this call, and knows why (its folder was full): told now, once
            over = over and self.held.get(key) is held and self.held.pop(key) is held
            self.answered[request.id] = outcome
            while len(self.answered) > self.ANSWERS:
                self.answered.popitem(last=False)
        if over:
            self._ended(held, outcome)
        if isinstance(outcome, ServiceRefused):
            raise outcome
        return outcome

    def _begun(self, request: ServiceCallRequest, record: ServiceRecord, folder: Path) -> Held:
        """The service started for the run of `request`, whose place `starting` holds, with the lock NOT held: a start can
        take as long as a service likes. Held only if, once it has started, no stop was asked meanwhile and its project
        is still worked on from that one folder."""
        key, work = (request.service, request.run_id), ServiceWork(root=self.work, project_id=request.project_id, service=request.service)

        def born(live: LiveService) -> None:
            with self.lock:
                starting = self.starting.get(key)
                if starting is not None:
                    starting.live = live
            if starting is None or not starting.wanted:
                live.kill()

        try:
            self._watch()
            live = self._started(record, self.store.checked(record), work.make(), f"{self.units}{request.service[4:16]}-{request.run_id.hex[:12]}", born)
        except BaseException as error:
            with self.lock:
                self.starting.pop(key, None)
            if isinstance(error, ServiceRefused) and error.refusal.reason == "folder_full":
                with contextlib.suppress(OSError):
                    work.remove()   # full before it was ready: emptied, or no call could ever start it there again
            if isinstance(error, OSError) and not isinstance(error, ServiceRefused):   # a refusal is an OSError too
                raise ServiceRefused("file_refused", "the folder the service's files move through is not a plain folder: it is not started") from None
            raise
        with self.lock:
            starting = self.starting.pop(key, None)
            wanted = starting is not None and starting.wanted
            shared = any(other.project_id == request.project_id and other.folder != folder for other in self.held.values())
            if wanted and not shared:
                held = self.held[key] = Held(live=live, project_id=request.project_id, folder=folder, work=work)
                self._watch()
                return held
        live.stop()
        if shared:
            raise ServiceRefused("several_projects", "a service works for one run in one project: it was ended")
        raise ServiceRefused("stopped", "the service was stopped for this run while it was starting")

    @staticmethod
    def _ended(held: Held, why: ServiceRefused) -> None:
        """Its tree ended; a folder that was full is emptied, or no call could ever start it there again."""
        held.live.stop()
        if why.refusal.reason == "folder_full":
            with contextlib.suppress(OSError):
                held.work.remove()

    def _watch(self) -> None:
        with self.lock:
            if not self.watching:
                self.watching = True
                threading.Thread(target=self._watched, daemon=True).start()

    def _watched(self) -> None:
        """While a service lives: one whose folder is over its bound, that had no call for too long, that ended by itself or
        whose run is no longer at work is ended. One that is not ready yet (being started for a run, or read for its tools
        by an install) is weighed too, and ended when it took longer than any start may. Stops when none is left."""
        while True:
            time.sleep(self.WATCH)
            with self.lock:
                looked = list(self.held.items())
                young = [live for live in (*(starting.live for starting in self.starting.values()), *(install.live for install in self.installing.values())) if live is not None]
                if not looked and not self.starting and not any(install.alive for install in self.installing.values()):
                    self.watching = False
                    return
            for live in young:
                try:
                    if time.monotonic() - live.born > LiveService.STARTS * LiveService.READY + LiveService.TOLD + 30:
                        raise ServiceRefused("timed_out", "the service was not ready in the time any start may take")
                    live.weigh()
                except ServiceRefused:
                    live.kill()   # whoever is starting it finds it ended
                except Exception:  # noqa: BLE001 — the watch outlives whatever one service made of its folder
                    logger.exception("the watch of a starting service failed")
            for (service, run_id), held in looked:
                try:
                    self._looked(service, run_id, held)
                except Exception:  # noqa: BLE001 — the watch outlives whatever one service made of its folder
                    logger.exception("the watch of service %s failed", service)

    def _looked(self, service: str, run_id: UUID, held: Held) -> None:
        why: ServiceRefused | None = None
        try:
            self._run(run_id)
        except ServiceRefused:
            # Its run is no longer at work (a turn ended, or the run did). The same run at work again, at a next message, is
            # told so at its first call: it never finds what the service held (an open scene) gone by itself.
            self.stop(service, {run_id}, why=ServiceRefused("stopped", "the service was ended when this run last stopped working: what it held and had not saved is gone; call again to start it afresh"))
            return
        if not held.live.alive or held.live.idle > self.bounds.idle:
            why = ServiceRefused("stopped", "the service ended since the last call: what it held is gone")
        else:
            try:
                held.live.weigh()
            except ServiceRefused as refused:
                why = refused
        if why is not None:
            with self.lock:
                if self.held.get((service, run_id)) is held:
                    self.held.pop((service, run_id))
                    self.ended[(service, run_id)] = why
            self._ended(held, why)
