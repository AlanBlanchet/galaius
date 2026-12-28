"""What a service is made of, brought to this PC: its plan and its files from the package index, and the application it drives
from the table Galaius ships (`APPS`). Everything that touches the network runs in the fetch fence (`ServiceFetch.run`): the
server fence with the hosts it needs as its only way out, an empty home, none of the person's package settings, one writable
folder, under a service's bounds. Where that fence or those bounds cannot be had, nothing is planned or installed."""

import json
import platform
import subprocess
import sys
from pathlib import Path
from typing import Any, ClassVar, get_args
from urllib.parse import urlsplit
from uuid import uuid4

from galaius_core import ServicePart, ServicePlan, ServiceRefusalCode, ServiceRefused
from galaius_core.tools.mcp_found import McpPackage, exact_host
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from galaius.isolation.fence import FenceBind, ServerFence, available
from galaius.machine.services.live import LiveService, ServiceBounds
from galaius.upgrade.store import Uv


class ServiceApp(BaseModel):
    """One application Galaius brings for the services that drive it: one exact release, from its publisher's own address,
    pinned by the digest that publisher states. Never read from a package: a package only gets it (`asked_by`)."""

    model_config = ConfigDict(frozen=True)
    name: str
    version: str
    url: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    bytes: int
    #: The folder of the unpacked archive holding its program, put on the service's PATH.
    folder: str
    #: The processor it is built for (`platform.machine`).
    machine: str = "x86_64"

    @property
    def part(self) -> ServicePart:
        return ServicePart(name=self.name, version=self.version, digest=f"sha256:{self.sha256}", bytes=self.bytes)

    def asked_by(self, words: str) -> bool:
        """Whether a package describing itself with `words` (its name, summary and keywords) drives this application."""
        return self.name in words


#: Source: https://download.blender.org/release/Blender4.2/blender-4.2.23.sha256 (the publisher's own digest list), read
#: 2026-12-28. Not read live: the digest is what makes the download the one reviewed here.
APPS: tuple[ServiceApp, ...] = (
    ServiceApp(name="blender", version="4.2.23", url="https://download.blender.org/release/Blender4.2/blender-4.2.23-linux-x64.tar.xz",
               sha256="bea0eb3146be13eae6225409a117b215184f41b7f79e799f97cb3abb8f6dc404", bytes=350_707_672, folder="blender-4.2.23-linux-x64"),
)


class KeptPlan(BaseModel):
    """A plan as this PC resolved it, with what only the PC needs to install and start it: where each part is downloaded
    from, and the entry point its `command` names. A request names it by `plan.digest`; nothing of a request replaces it."""

    model_config = ConfigDict(frozen=True)
    plan: ServicePlan
    #: A part's digest -> its address at the index.
    files: dict[str, str]
    entry: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_.]*:[A-Za-z_][A-Za-z0-9_.]*$")

    @property
    def apps(self) -> tuple[ServiceApp, ...]:
        return tuple(app for app in APPS if app.part in self.plan.apps)


class ServiceFetch(BaseModel):
    """One step inside the fetch fence (`inside.py`), its answer read as untrusted text."""

    model_config = ConfigDict(frozen=True)
    INSIDE: ClassVar[Path] = Path(__file__).with_name("inside.py")
    #: The package index and where it keeps its files.
    INDEX: ClassVar[tuple[str, ...]] = ("pypi.org", "files.pythonhosted.org")
    #: The most bytes a package and all it needs may weigh as downloaded, and once unpacked.
    MOST: ClassVar[int] = 500 << 20
    UNPACKED: ClassVar[int] = 2 << 30
    #: What the scope of one step is named, a part drawn for it after.
    UNITS: ClassVar[str] = "galaius-service-fetch-"
    CODES: ClassVar[frozenset[str]] = frozenset(get_args(ServiceRefusalCode))

    @classmethod
    def run(cls, op: str, job: dict[str, Any], hosts: tuple[str, ...], target: Path, seconds: float, unit: str | None = None) -> dict[str, Any]:
        """`op` of `inside.py` on `job`, reaching `hosts` only and writing in `target` only. ServiceRefused with the reason
        it gives, `not_linux` / `fence_missing` / `no_limits` where it cannot run fenced and bounded. `unit`: the scope it
        runs in, named by a caller that may have to end it (`unit_name`)."""
        if not sys.platform.startswith("linux"):
            raise ServiceRefused("not_linux", "a service is installed and run on a Linux computer only for now")
        if not available()[0]:
            raise ServiceRefused("fence_missing", "this computer cannot build the fence a service is installed and run in")
        python = Path(sys.executable)
        built = ServerFence(program=python, installed=(cls.INSIDE.parent,), egress=hosts,
                            given={"UV_NO_CONFIG": "1", "UV_CACHE_DIR": "/tmp/uv-cache", "PYTHONDONTWRITEBYTECODE": "1"}).build()
        built = built.model_copy(update={"binds": (*built.binds, FenceBind(source=target, target=LiveService.EXCHANGE, writable=True)), "cwd": LiveService.EXCHANGE})
        argv = ServiceBounds().scoped(unit or cls.unit_name(), built.command([str(python), "-I", str(cls.INSIDE), op]))
        try:
            done = subprocess.run(argv, input=json.dumps({**job, "target": str(LiveService.EXCHANGE)}), capture_output=True, text=True, timeout=seconds, check=False)
            said = json.loads(done.stdout.strip().splitlines()[-1])
        except (subprocess.TimeoutExpired, ValueError, IndexError):
            raise ServiceRefused("index_unreachable", "the download did not end in time, or ended without an answer") from None
        if not isinstance(said, dict):
            raise ServiceRefused("index_unreachable", "the download ended without an answer")
        if "refused" in said:
            raise ServiceRefused(said["refused"] if said["refused"] in cls.CODES else "index_unreachable", str(said.get("why", ""))[:300])
        return said

    @classmethod
    def unit_name(cls) -> str:
        return f"{cls.UNITS}{uuid4().hex[:12]}"

    @classmethod
    def plan(cls, package: McpPackage, scratch: Path) -> KeptPlan:
        """All that starting `package` would download, read from its index alone; `scratch` an empty folder of its own.
        ServiceRefused `names_host` for a package whose own code names a public web host (`inside.named`): a service has
        no way out to the web, so one that wants it is said not startable instead of starting to fail."""
        if package.kind != "pypi":
            raise ServiceRefused("kind_not_fetched", f"a {package.kind} package is not installed by Galaius yet: PyPI packages only for now")
        said = cls.run("plan", {"name": package.identifier, "version": package.version, "uv": str(Uv.find().path), "most": cls.MOST, "scratch": "/tmp"}, cls.INDEX, scratch, 80)
        try:
            hosts = sorted({host for host in said.get("hosts", ()) if exact_host(host) is not None})
            if hosts:
                raise ServiceRefused("names_host", f"its code names a web address ({hosts[0]}): a service has no way out to the web for now, so it is not installed")
            parts = tuple(ServicePart(name=part["name"], version=part["version"], digest=part["digest"], bytes=part["bytes"]) for part in said["parts"])
            files = {part["digest"]: str(part["url"]) for part in said["parts"]}
            release = next(part.version for part in parts if part.name == package.identifier.lower().replace("_", "-").replace(".", "-"))
            if any(urlsplit(url).scheme != "https" or urlsplit(url).hostname != cls.INDEX[1] for url in files.values()):
                raise ServiceRefused("not_locked", "part of the package comes from elsewhere than its index")
            wanted = [app for app in APPS if app.asked_by(str(said["words"]))]
            if any(app.machine != platform.machine() for app in wanted):
                raise ServiceRefused("app_unknown", "the program this service drives is not brought by Galaius for this computer's processor")
            return KeptPlan(plan=ServicePlan(package=package.model_copy(update={"version": release}), command=said["command"], parts=parts, apps=tuple(app.part for app in wanted)),
                            files=files, entry=said["entry"])
        except (KeyError, TypeError, StopIteration, ValidationError):
            raise ServiceRefused("not_locked", "the package's plan cannot be pinned: a part of it has no digest, or its entry point cannot be read") from None

    @classmethod
    def install(cls, kept: KeptPlan, target: Path, unit: str | None = None) -> None:
        """The parts of `kept` downloaded, checked and unpacked in `target` (its `site` folder), `UNPACKED` bytes at most."""
        parts = [{**part.model_dump(), "url": kept.files[part.digest]} for part in kept.plan.parts]
        cls.run("install", {"parts": parts, "unpacked": cls.UNPACKED}, cls.INDEX, target, 900, unit)

    @classmethod
    def app(cls, app: ServiceApp, target: Path, unit: str | None = None) -> None:
        """`app` downloaded from its publisher, checked and unpacked in `target`."""
        cls.run("app", app.model_dump(include={"url", "sha256", "bytes"}), (urlsplit(app.url).hostname or "",), target, 1800, unit)
