"""This PC's own word on its services: the plans it resolved, what it installed and where, the tools it read. A request names
a service and a plan's digest; the command, the files and the folders always come from here.

    <root>/plans/<plan digest>.json                 a plan as resolved (`KeptPlan`)
    <root>/programs/<service>/record.json           its state (`ServiceRecord`)
    <root>/programs/<service>/<plan digest>/site    its code, unpacked
    <root>/apps/<name>-<version>/                   an application of `APPS`, one copy for every service

`<root>` is galaius's own data: in no project, never a folder an agent works in. No sentence built here names a path."""

import os
import shutil
import stat
from contextlib import suppress
from pathlib import Path
from typing import ClassVar, Self

from galaius_core import PcService, ServiceRefusal, ServiceRefused
from galaius_core.machine.service import Digest, ServiceName, ServiceState
from galaius_core.tools.mcp_found import McpPackage
from galaius_core.tools.mcp_tool import McpTool, canonical_digest
from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError

from galaius.host.paths import UserPaths
from galaius.machine.services.fetch import APPS, KeptPlan, ServiceApp


class ServiceRecord(BaseModel):
    """One service as this PC has it. `listing`: what its folders held when installed (`ServiceStore.listing`), compared at
    each start."""

    model_config = ConfigDict(frozen=True)
    service: ServiceName
    package: McpPackage
    plan_digest: Digest
    state: ServiceState
    refusal: ServiceRefusal | None = None
    tools: tuple[McpTool, ...] = ()
    listing: str = ""

    @property
    def said(self) -> PcService:
        return PcService(service=self.service, state=self.state, refusal=self.refusal, plan_digest=self.plan_digest, tools=self.tools)


class ServiceStore(BaseModel):
    model_config = ConfigDict(frozen=True)
    root: Path
    NAME: ClassVar[TypeAdapter[str]] = TypeAdapter(ServiceName)
    DIGEST: ClassVar[TypeAdapter[str]] = TypeAdapter(Digest)
    #: The plans kept: the oldest go first.
    PLANS: ClassVar[int] = 32

    @classmethod
    def here(cls) -> Self:
        return cls(root=UserPaths.services())

    def keep(self, kept: KeptPlan) -> None:
        """`kept` written; of the plans no service's record names, the newest `PLANS` stay. A plan a record names is what
        that service is started from: it goes with its record (`forget`), never because other plans were looked at."""
        folder = self.root / "plans"
        self._write(folder / f"{kept.plan.digest}.json", kept.model_dump_json())
        named = {record.plan_digest for record in self.records()}
        for old in sorted((path for path in folder.glob("*.json") if path.stem not in named), key=lambda path: path.stat().st_mtime)[:-self.PLANS]:
            old.unlink(missing_ok=True)

    def kept(self, digest: str) -> KeptPlan | None:
        """The plan of that digest as this PC resolved it; None when it kept none, or what it kept is no longer that plan."""
        try:
            kept = KeptPlan.model_validate_json((self.root / "plans" / f"{self.DIGEST.validate_python(digest)}.json").read_bytes())
        except (OSError, ValidationError):
            return None
        return kept if kept.plan.digest == digest else None

    def program(self, service: str, digest: str) -> Path:
        """Where that plan of that service is installed; both names checked before they are part of a path."""
        return self.root / "programs" / self.NAME.validate_python(service) / self.DIGEST.validate_python(digest)

    def app(self, app: ServiceApp) -> Path:
        return self.root / "apps" / f"{app.name}-{app.version}"

    def record(self, service: str) -> ServiceRecord | None:
        try:
            return ServiceRecord.model_validate_json((self.root / "programs" / self.NAME.validate_python(service) / "record.json").read_bytes())
        except (OSError, ValidationError):
            return None

    def write(self, record: ServiceRecord) -> None:
        self._write(self.root / "programs" / record.service / "record.json", record.model_dump_json())

    def records(self) -> tuple[ServiceRecord, ...]:
        folder = self.root / "programs"
        names = sorted(entry.name for entry in folder.iterdir()) if folder.is_dir() else []
        return tuple(record for name in names if self.NAME.validator.isinstance_python(name) and (record := self.record(name)) is not None)

    def forget(self, service: str) -> None:
        """Its program and its record deleted, with the plan it was started from and every application no remaining service
        uses; done as well when there is none. Once no service remains, nothing does: the plans only looked at go too, and
        the folders that are then empty."""
        gone = self.record(service)
        folder = self.root / "programs" / self.NAME.validate_python(service)
        if folder.is_symlink():
            folder.unlink()
        shutil.rmtree(folder, ignore_errors=True)
        left = self.records()
        if not left:
            shutil.rmtree(self.root / "plans", ignore_errors=True)
        elif gone is not None and gone.plan_digest not in {record.plan_digest for record in left}:
            (self.root / "plans" / f"{gone.plan_digest}.json").unlink(missing_ok=True)
        used = {app.name for record in left if (kept := self.kept(record.plan_digest)) is not None for app in kept.apps}
        for app in APPS:
            if app.name not in used:
                shutil.rmtree(self.app(app), ignore_errors=True)
        for emptied in ("plans", "programs", "apps", ""):
            with suppress(OSError):   # only a folder with nothing left in it goes
                (self.root / emptied).rmdir()

    def clear(self) -> None:
        """Every service of this PC deleted (it left its account)."""
        for record in self.records():
            self.forget(record.service)
        shutil.rmtree(self.root / "plans", ignore_errors=True)

    def folders(self, record: ServiceRecord, kept: KeptPlan) -> tuple[Path, ...]:
        """What a start shows read-only: its program, then its applications."""
        return (self.program(record.service, record.plan_digest), *(self.app(app) for app in kept.apps))

    def listing(self, folders: tuple[Path, ...]) -> str:
        """One digest of every entry of `folders` (name, kind, rights, size, both times, inode): another one at a start means
        a file was changed, added or removed since the install. Whoever can rewrite them already runs as the person: this is
        a tripwire for an accident or a fenced writer, not a seal."""
        entries = []
        for folder in folders:
            for top, names, files in os.walk(folder):
                for name in (*names, *files):
                    facts = os.lstat(os.path.join(top, name))
                    entries.append((os.path.relpath(os.path.join(top, name), folder.parent), stat.S_IFMT(facts.st_mode), stat.S_IMODE(facts.st_mode), facts.st_size if stat.S_ISREG(facts.st_mode) else 0,
                                    facts.st_mtime_ns, facts.st_ctime_ns, facts.st_ino))
        return canonical_digest(sorted(entries))

    def checked(self, record: ServiceRecord) -> KeptPlan:
        """Its kept plan, once its folders are what was installed. ServiceRefused `not_installed` / `digest_differs`."""
        kept = self.kept(record.plan_digest)
        if record.state != "ready" or kept is None:
            raise ServiceRefused("not_installed", "the service is not installed on this computer")
        if self.listing(self.folders(record, kept)) != record.listing:
            raise ServiceRefused("digest_differs", "a file of the installed service changed since it was installed: it is not started")
        return kept

    @staticmethod
    def _write(path: Path, text: str) -> None:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        part = path.with_name(f".{path.name}.part")
        part.write_text(text, encoding="utf-8")
        os.replace(part, path)
