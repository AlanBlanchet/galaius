"""What `galaius mcp` says before any call — its handshake answer and its lists — as the package
snapshot `galaius/data/mcp_announcement.json` holds it (`galaius.server.core.announcement` writes
it; a test keeps it equal to the live server). Read by a process that never imports the server: the
upgrade relay answers a client's handshake and first listings from its worker's runtime's copy
while that worker still starts (`galaius.upgrade.supervisor.McpProtocol`), so an agent CLI that
waits only a moment for its MCP servers finds every galaius tool in its first tool list."""

import logging
import os
import time
from collections.abc import Mapping
from importlib.metadata import distributions
from pathlib import Path
from typing import Annotated, ClassVar, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from galaius.account.caller import Caller
from galaius.data import PackageData
from galaius.host.private_files import PRIVATE_FILES


#: What every gateway tool's name starts with (galaius's MCP server puts `mcp__galaius__` before it on a PC).
GATEWAY_PREFIX = "ext__"
#: A gateway tool's name: the prefix, then what providers accept within 64 characters with both prefixes.
GatewayToolName = Annotated[str, Field(pattern=rf"^{GATEWAY_PREFIX}[A-Za-z0-9_-]{{1,60}}$")]

logger = logging.getLogger(__name__)


class GatewayToolWire(BaseModel):
    """One gateway tool as galaius's MCP server puts it on the wire (`AgentToolList.wire`)."""

    model_config = ConfigDict(extra="allow", frozen=True)

    name: GatewayToolName
    description: str = ""
    inputSchema: dict
    #: MCP's own marks (`readOnlyHint`: a read-only run may call it); None: none, and nothing on the wire.
    annotations: dict | None = Field(default=None, exclude_if=lambda value: value is None)


class GatewayServed(BaseModel):
    """The gateway tools of this PC's linked company, per role (`McpAnnouncement.gateway_path`): a
    galaius MCP server lists only those of the role its run plays (`role`), none outside a run — an
    agent holds its own tools, never another's (the main agent calls the one that holds them)."""

    model_config = ConfigDict(frozen=True)

    #: Set by the launcher on every run it starts (`galaius.agents.run`): the role the run plays.
    ROLE: ClassVar[str] = "GALAIUS_RUN_ROLE"
    #: Set by the launcher on a read-only run (`mesh_config`): the scratch folder its server writes in (`Config.scratch`).
    #: Such a server serves its tools marked `FENCED` alone: the app tools, acting inside the run's fence — no gateway
    #: tool, no agent, no browser or desktop outside it.
    SCRATCH: ClassVar[str] = "GALAIUS_SCRATCH"
    #: Set by the launcher on a run in a fence (`mesh_config`): the media relay its server asks its vision calls of
    #: (`Config.media_relay`, `galaius.vision.relay`), the keys staying outside.
    MEDIA_RELAY: ClassVar[str] = "GALAIUS_MEDIA_RELAY"
    #: The `_meta` key marking a tool a read-only run calls (`_SessionScopedMCP.tool`'s `fenced`).
    FENCED: ClassVar[str] = "fenced"

    #: Seconds a run's first tool list waits, at most, for what its launcher reads of the tools the run was given
    #: (`McpAnnouncement.given`): the server gives a run its pass once it sees the run at work, a second or two after its start.
    GIVEN_WAIT: ClassVar[float] = 4.0
    #: Days a run's given tools stay written here.
    GIVEN_DAYS: ClassVar[float] = 30.0

    agents: dict[str, tuple[GatewayToolName, ...]] = {}
    tools: tuple[GatewayToolWire, ...] = ()
    #: The roles holding a tool their person gave them (`AgentToolList.given_roles`): a run of one is told what it was given
    #: in its first tool list, and no other run waits for anything.
    given_roles: tuple[str, ...] = ()

    @classmethod
    def role(cls) -> str | None:
        """The role this process's run plays; None outside a run started by galaius (an editor session)."""
        return Caller.environ().get(cls.ROLE) or None

    @classmethod
    def run(cls) -> str | None:
        """The run this process's server is asked by (`ServedGateway._asking`'s rule), as its id is written; None outside a run."""
        caller = Caller.environ()
        try:
            return str(UUID(caller.get("GALAIUS_RUN_ID") or caller.get("GALAIUS_PARENT_RUN_ID") or ""))
        except ValueError:
            return None

    @classmethod
    def scratch(cls) -> str | None:
        """The scratch folder of the read-only run this process serves; None for any other server."""
        return Caller.environ().get(cls.SCRATCH) or None

    @classmethod
    def fenced(cls, meta: Mapping[str, object] | None) -> bool:
        """Whether a tool with this `_meta` is one a read-only run calls."""
        return (meta or {}).get(cls.FENCED) is True

    @classmethod
    def environment(cls, environment: dict[str, str], role: str | None) -> dict[str, str]:
        """`environment` for a run playing `role` (None: none, even one inherited from a parent run)."""
        return {**{key: value for key, value in environment.items() if key != cls.ROLE}, **({cls.ROLE: role} if role else {})}

    def of(self, role: str | None) -> tuple[GatewayToolWire, ...]:
        names = set(self.agents.get(role, ())) if role else set()
        return tuple(tool for tool in self.tools if tool.name in names)



class McpAnnouncement(BaseModel):
    """The server's handshake answer and its lists (tools, prompts, resources) exactly as it puts
    them on the wire. The snapshot leaves out what an install decides (`resolved`): the versions."""

    model_config = ConfigDict(frozen=True)
    #: Where the instructions name the running galaius version.
    version_marker: ClassVar[str] = "{version}"
    #: Protocol versions the server speaks, the latest last (a client asking another gets the latest).
    protocol_versions: tuple[str, ...]
    server_name: str
    #: What its handshake names as its version (its MCP library's); None in the snapshot.
    server_version: str | None = None
    capabilities: dict
    #: The server's instructions; in the snapshot, `version_marker` where its version goes.
    instructions: str
    #: Each list request (`tools/list`, `prompts/list`…) with its whole result: a client asks for
    #: them all at once and waits for every answer before its first turn.
    lists: dict[str, dict]

    @classmethod
    def read(cls, path: Path) -> "McpAnnouncement | None":
        """The snapshot at `path`, or None: none there (a runtime from before snapshots) or unreadable."""
        try:
            return cls.model_validate_json(path.read_bytes())
        except (OSError, ValidationError):
            return None

    @classmethod
    def installed(cls, site: Path) -> "McpAnnouncement | None":
        """What the galaius installed in `site` (a runtime's site-packages) announces, or None: it
        ships no snapshot, or one of the two versions it names is not installed there."""
        found = cls.read(site / "galaius" / "data" / PackageData.MCP_ANNOUNCEMENT)
        galaius, library = (next(distributions(name=name, path=[str(site)]), None) for name in ("galaius", "mcp"))
        return None if found is None or galaius is None or library is None else found.resolved(galaius.version, library.version)

    @classmethod
    def own_tools(cls) -> tuple[str, ...]:
        """The names of galaius's own tools a client started now is listed: those this galaius announces and those of the active
        runtime, where it is another one (a service started before an upgrade); () when neither ships a snapshot."""
        from galaius.upgrade.store import RuntimeStore   # noqa: PLC0415 — circular: the store names its runtimes' own servers

        shipped = PackageData.path(PackageData.MCP_ANNOUNCEMENT)
        paths = [shipped] if (site := RuntimeStore.default().active().site_packages) is None else [shipped, site / "galaius" / "data" / PackageData.MCP_ANNOUNCEMENT]
        found = [announced for path in dict.fromkeys(paths) if (announced := cls.read(path)) is not None]
        return tuple(dict.fromkeys(tool["name"] for announced in found for tool in announced.lists.get("tools/list", {}).get("tools", ())))

    def resolved(self, galaius_version: str, server_version: str) -> "McpAnnouncement":
        """The snapshot as an install running galaius `galaius_version` on MCP library `server_version` says it."""
        return self.model_copy(update={"server_version": server_version, "instructions": self.instructions.replace(self.version_marker, galaius_version)})

    @staticmethod
    def gateway_path() -> Path:
        """The external tools galaius's MCP server on this PC serves beside its own (`ext__…`), as the
        PC's linked company last gave them, in their wire shape: the relay adds them to its first tool
        list, since an agent CLI fixes its tools before a later `tools/list_changed` could add them.
        Beside the link they come from (`machine.json`, `UserPaths.config()`'s rule written here: that module
        imports galaius_core, 0.8 s, and the relay answers within its first second): a second link on the PC
        (another config folder) writing one shared file gave every run started after it that link's tools."""
        return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "galaius" / "mcp-gateway-tools.json"

    @classmethod
    def record_gateway(cls, served: GatewayServed) -> None:
        """Write the tools the next server start serves (`ToolGateway.current`, each time it answers:
        a re-linked or unlinked PC's file follows it). OSError when it cannot be written."""
        PRIVATE_FILES.replace_text(cls.gateway_path(), served.model_dump_json())

    @classmethod
    def given_path(cls, run: str) -> Path:
        """Where run `run`'s given tools are written, beside the link they come from (`gateway_path`'s rule), for that run alone."""
        return cls.gateway_path().with_name("mcp-given-tools") / f"{UUID(run)}.json"

    @classmethod
    def record_given(cls, run: str, tools: tuple[GatewayToolWire, ...]) -> None:
        """Write what run `run` was given, in its wire shape, as its launcher read it on the run's own pass
        (`ToolGateway.ahead`); none is written too, so the run's first list waits no longer. OSError when it cannot be."""
        path = cls.given_path(run)
        PRIVATE_FILES.directory(path.parent)
        PRIVATE_FILES.replace_text(path, GatewayServed(tools=tools).model_dump_json())
        cutoff = time.time() - GatewayServed.GIVEN_DAYS * 86400
        for other in path.parent.iterdir():
            try:
                if other.stat().st_mtime < cutoff:
                    other.unlink()
            except OSError:
                continue

    @classmethod
    def forget_given(cls, run: str) -> None:
        """What was written of run `run`'s given tools, dropped: its next start has them read again (a tool taken back since
        is not told again). A run whose id is no such file's name had none."""
        try:
            cls.given_path(run).unlink(missing_ok=True)
        except (OSError, ValueError):
            return

    @classmethod
    def told(cls, run: str) -> tuple[GatewayToolWire, ...] | None:
        """What was last written of run `run`'s given tools (`record_given`); None when nothing readable is."""
        try:
            return GatewayServed.model_validate_json(PRIVATE_FILES.read_text(cls.given_path(run))).tools
        except (OSError, ValueError):
            return None

    @classmethod
    def told_since(cls, run: str, seconds: float) -> bool:
        """Whether that was written in the last `seconds`."""
        try:
            return time.time() - cls.given_path(run).stat().st_mtime < seconds
        except (OSError, ValueError):
            return False

    @classmethod
    def given(cls, run: str, wait: float | None = None) -> tuple[GatewayToolWire, ...]:
        """What run `run` was given as its launcher wrote it (`record_given`), waited for `wait` seconds at most
        (`GatewayServed.GIVEN_WAIT`): the launcher reads it beside the run's start, and this may be asked first. None once
        that time is over or when the file is not one this galaius wrote: the list goes without them."""
        path, ends = cls.given_path(run), time.monotonic() + (GatewayServed.GIVEN_WAIT if wait is None else wait)
        while True:
            try:
                return GatewayServed.model_validate_json(PRIVATE_FILES.read_text(path)).tools
            except FileNotFoundError:
                if time.monotonic() >= ends:
                    logger.warning("run %s: what it was given was not read in time: its first tool list goes without, its server lists it once it answers", run[:8])
                    return ()
                time.sleep(0.05)
            except (OSError, ValueError):
                return ()

    def as_served(self, path: Path | None = None) -> Self:
        """The announcement as this run's server lists it (`_SessionScopedMCP.list_tools`): a read-only run's
        (`GatewayServed.scratch`) its `fenced` tools alone; another's with the gateway tools of its role (`GatewayServed`)
        after galaius's own, then, for a run of a role holding a gift, the tools that run was given (`given`: an agent CLI
        keeps the first list it reads, and they stand in no list per role). Unchanged when there are none or the file is not
        one this galaius wrote (unreadable, not private, another shape)."""
        listed = self.lists.get("tools/list")
        if GatewayServed.scratch() and listed is not None:
            fenced = [tool for tool in listed["tools"] if GatewayServed.fenced(tool.get("_meta"))]
            return self.model_copy(update={"lists": {**self.lists, "tools/list": {**listed, "tools": fenced}}})
        try:
            served, role, run = GatewayServed.model_validate_json(PRIVATE_FILES.read_text(path or self.gateway_path())), GatewayServed.role(), GatewayServed.run()
        except (OSError, ValueError):
            return self
        tools = served.of(role)
        if listed is not None and run is not None and role in served.given_roles:
            tools = (*tools, *(tool for tool in self.given(run) if tool.name not in {held.name for held in tools}))
        if not tools or listed is None:
            return self
        return self.model_copy(update={"lists": {**self.lists, "tools/list": {**listed, "tools": [*listed["tools"], *(tool.model_dump(mode="json") for tool in tools)]}}})

    def initialize_result(self, requested: str) -> dict:
        """The `initialize` result the server gives a client asking for protocol `requested`."""
        return {
            "protocolVersion": requested if requested in self.protocol_versions else self.protocol_versions[-1],
            "capabilities": self.capabilities,
            "serverInfo": {"name": self.server_name, "version": self.server_version},
            "instructions": self.instructions,
        }


__all__ = ["GATEWAY_PREFIX", "GatewayServed", "GatewayToolName", "GatewayToolWire", "McpAnnouncement"]
