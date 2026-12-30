"""External tools an agent run on this PC calls through its Galaius server: the gateway.

An agent connected on the server to a remote MCP server (Context7, Notion, …) gets that server's
tools on this PC under ``mcp__galaius__ext__<server>__<tool>``: galaius's own MCP server lists
them (``ToolGateway.listing``) and forwards each call to the server (``ToolGateway.call``), which
runs it with the sign-in it keeps — no key of the company's ever reaches this PC. The server checks
every call again (the PC's owner may run the agent, the server is approved and unchanged, the tool
is switched on for that agent).

Only a LINKED PC (`galaius login`) has a gateway: it is the PC's own machine token that asks. The
listing is cached beside the agent catalog (``agent-tools.json`` in its connection's folder, its own file: the catalog's
cache is read by older galaius processes that refuse a field they do not know), so a projection
and a start read it with no network, and a server that does not answer leaves the last list."""

import asyncio
import json
import logging
import re
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Self
from uuid import UUID, uuid4

import anyio
import httpx
from mcp import types
from mcp.server.fastmcp.exceptions import ToolError
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from galaius.account.caller import Caller
from galaius.agents.catalog.connection import CatalogConnection, CatalogConnectionError
from galaius.agents.gateway.directors_thread import DirectorsThread
from galaius.agents.gateway.outgoing import Unremoved, leaving_secrets, without_secrets as without_known_secrets
from galaius.agents.gateway.run_pass import PassRefused, RunPasses
from galaius.mcp.announcement import GatewayServed, GatewayToolName, GatewayToolWire, McpAnnouncement
from galaius.host.private_files import PRIVATE_FILES
from galaius.isolation.fence import sign_in_values, without_secrets

if TYPE_CHECKING:
    from galaius.agents.registry import AgentRun

logger = logging.getLogger(__name__)

#: galaius's own tools searching and reading the conversations this PC holds
#: (`galaius.agents.conversations`): a role with a tool list gets them when it reads files already
#: (`FILE_READERS`), as it gets its gateway tools; whom each call may read is decided when it is made
#: (`ConversationScope`).
CONVERSATION_TOOLS: tuple[str, ...] = ("conversation_search", "conversation_read")
#: galaius's own tool writing a file a message hands over (`agent_queue.handed_lines`) into the run's folder: every role with a tool
#: list that reads files gets it. Without it the message names a file its agent has no way to open; it opens only what the run holds.
HANDED_TOOLS: tuple[str, ...] = ("open_file",)
#: galaius's own tools writing a run's report (`report_write`) and what it hands its person (`result_write`): every role with a tool list gets it, as it gets its gateway tools,
#: so a role whose list names no write tool and no shell (three `generalizer` audits ended « no write tool and no shell ») still
#: leaves its report; what they may write is its own ledger file and its own record, and nothing else.
REPORT_TOOLS: tuple[str, ...] = ("report_write", "result_write")
#: galaius's own tools finding and starting what the community library holds (agents, skills, MCP members): every role with a
#: tool list gets them, as decisions.md has galaius's tools allowed by default (2026-12-09: no role but the unrestricted ones
#: could search it, so agents never used a skill or a server). `agent_spawn` granted so starts community agents and skills, and
#: the delegates the role's own revision declares (`Policy.spawns_freely`, `Policy.own_delegates`): a role whose own list does
#: not name it gains no other spawn, and no MCP member's holder.
SPAWN_TOOL = "agent_spawn"
COMMUNITY_TOOLS: tuple[str, ...] = ("community_search", SPAWN_TOOL)
#: The harness tools that read this PC's files: a role or run with none of them reads no conversation.
FILE_READERS = frozenset({"Read", "Bash"})


class GatewayTool(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: GatewayToolName
    server_id: str
    tool: str
    description: str = ""
    input_schema: dict[str, Any] = Field(default_factory=lambda: {"type": "object", "properties": {}})
    #: Seconds the server gives one call (a download + transcription takes minutes); None: the default.
    timeout: float | None = Field(default=None, gt=0, le=3600)
    #: The input naming a file or folder of this PC, sent by galaius itself in its place (`galaius.media.sending`).
    sends: str | None = None
    #: A stranger's MCP member's tool: served on this PC to a run holding that member alone (`ServedGateway.held`), never in
    #: a run of its role's own list.
    held: bool = False
    #: The service installed on a PC it is a tool of (`lib.` and 32 hex digits); None: a tool of anything else. Such a tool
    #: keeps what it did, so each call of it carries an id of its own (`ToolGateway.call`, `call_id`).
    service: str | None = None
    #: It writes in galaius's own records alone (a word in the directors' thread): a read-only run calls it, as galaius's own tools marked so.
    read_only: bool = False

    def wire(self) -> GatewayToolWire:
        """As an MCP client lists it."""
        return GatewayToolWire(name=self.name, description=self.description, inputSchema=self.input_schema, annotations={"readOnlyHint": True} if self.read_only else None)


class AgentLimit(BaseModel):
    """One folder of a connector the person holds a role to, in one project of his: narrower than that project's own."""

    model_config = ConfigDict(frozen=True)

    connector: str
    folder: str
    #: What tells a conversation of that project: its folders, the roles whose every run it claims, and those listed there otherwise.
    folders: tuple[str, ...] = ()
    agents: tuple[str, ...] = ()
    conversations: tuple[str, ...] = ()

    def holds(self, run_id: str, cwd: str, agent: str | None) -> bool:
        """The conversation whose top run is `run_id`, a run of `agent` in `cwd`, is that project's."""
        return run_id in self.conversations or agent is not None and agent in self.agents \
            or bool(cwd) and any(Path(cwd).resolve().is_relative_to(Path(folder).resolve()) for folder in self.folders)


#: The fields this galaius reads: a tool's, whose person gave it providers of his own, and whom the person limits.
SHAPE = ",".join((*sorted(GatewayTool.model_fields), "limited", "given_roles"))


class AgentToolList(BaseModel):
    """What the server answers `GET /v1/machines/agent-tools`: per role, its gateway tools."""

    model_config = ConfigDict(frozen=True)

    revision: str = ""
    #: The fields a tool had for the galaius that cached it (`SHAPE`): one that knew fewer dropped the rest.
    shape: str = ""
    agents: dict[str, tuple[GatewayToolName, ...]] = Field(default_factory=dict)
    tools: tuple[GatewayTool, ...] = ()
    #: By role, the folders the person holds it to (`own_chain`). None: this server does not say (an older one), never « nobody ».
    limited: dict[str, tuple[AgentLimit, ...]] | None = None
    #: The roles holding, now, a tool their person gave them (`ToolGateway.given`); none on a server that gives none. Part of
    #: the list's revision. Only a run of such a role is asked what it was given.
    given_roles: tuple[str, ...] = ()

    def names(self, role: str) -> tuple[str, ...]:
        """`role`'s gateway tools a run of it lists, as galaius's MCP server serves them (`ext__…`): a member's held ones left out."""
        held = {tool.name for tool in self.tools if tool.held}
        return tuple(name for name in self.agents.get(role, ()) if name not in held)

    def holding(self, role: str, member: str) -> tuple[str, ...]:
        """The tools of member `member` the gateway serves `role` (`ServedGateway.held`): its holder run's only galaius tools."""
        named = set(self.agents.get(role, ()))
        return tuple(tool.name for tool in self.tools if tool.server_id == member and tool.name in named)

    def granted(self, role: str, tools: list[str] | tuple[str, ...] | None, prefix: str) -> list[str] | None:
        """`role`'s harness tools with its gateway tools added under `prefix` (galaius's own MCP
        name), the report and community tools, and when it reads files the conversation tools and the one opening a file handed to it. A role with no list (None)
        is unrestricted and already reaches every one: it stays so; one with an empty list has no tool at all, gateway ones
        included."""
        if not tools:
            return None if tools is None else []
        added = (*((*CONVERSATION_TOOLS, *HANDED_TOOLS) if FILE_READERS & set(tools) else ()), *REPORT_TOOLS, *COMMUNITY_TOOLS, *self.names(role))
        return [*tools, *(f"{prefix}{name}" for name in added if f"{prefix}{name}" not in tools)]

    def tool(self, name: str) -> GatewayTool | None:
        return next((tool for tool in self.tools if tool.name == name), None)

    def served(self) -> GatewayServed:
        """Its tools as galaius's MCP server lists them, per role (`ServedGateway.tools`, `McpAnnouncement.record_gateway`)."""
        return GatewayServed(agents={role: self.names(role) for role in self.agents}, given_roles=self.given_roles,
                             tools=tuple(tool.wire() for tool in self.tools if not tool.held))


class GivenTools(BaseModel):
    """What the server answers `GET /v1/machines/agent-tools/given` to one run, on that run's own pass: the tools of the
    providers its person added by their address and gave its agent on its project, with their own descriptions. Read for that
    run alone: never written beside the list per role, never shown to another run. No file leaves through one (`sends`), and
    none is a member's held tool."""

    model_config = ConfigDict(frozen=True)

    revision: str = ""
    tools: tuple[GatewayTool, ...] = ()

    def tool(self, name: str) -> GatewayTool | None:
        return next((tool for tool in self.tools if tool.name == name), None)


class GatewayCallFailed(Exception):
    """A call the server refused or could not run: its words, for the agent to read. `passing`: it was not answered (too many
    calls, the server switching or out of reach), so the same call may pass later."""

    def __init__(self, words: str, *, passing: bool = False) -> None:
        super().__init__(words)
        self.passing = passing


class ToolGateway(BaseModel):
    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    connection: CatalogConnection
    #: Seconds one listing read may take (a start never waits longer for it).
    list_timeout: float = 5.0
    #: Seconds one call may take, the server's own budget for the remote tool (30 s) included; a tool
    #: the server lists with a longer budget gets that plus `call_margin`.
    call_timeout: float = 90.0
    call_margin: float = 30.0

    @classmethod
    def linked(cls) -> Self | None:
        """This PC's gateway, None when the PC is not linked to a server."""
        connection = CatalogConnection.linked()
        return None if connection is None else cls(connection=connection)

    @classmethod
    def current(cls, *, online: bool) -> AgentToolList:
        """`told`, its tools written for galaius's next start."""
        listing = cls.told(online=online)
        try:
            McpAnnouncement.record_gateway(listing.served())
        except OSError as error:
            logger.warning("this PC's external tools could not be written for galaius's next start (%s): "
                           "an agent started now gets them only once its MCP server lists them", error)
        return listing

    @classmethod
    def told(cls, *, online: bool) -> AgentToolList:
        """This PC's listing: read again when `online` (the server just answered for the catalog;
        at most once per `CatalogConnection.REUSE_SECONDS`), else the cached one; empty when the PC
        is not linked."""
        if (gateway := cls.linked()) is None:
            return AgentToolList()
        return gateway.connection.recent("agent-tools", lambda _: gateway.refreshed(), kept=gateway.kept) if online else gateway.cached()

    @classmethod
    def renewed(cls) -> None:
        """The listing asked again now, whatever its age (a 304 when nothing moved): what the person changed a moment ago, a tool he
        just gave the agent he starts, is in what the next start here reads."""
        if cls.linked() is not None:
            with CatalogConnection.renewing():
                cls.current(online=True)

    @property
    def cache_path(self) -> Path:
        """One file per server and company: a PC re-linked elsewhere never reads another's tools."""
        return self.connection.cache("agent-tools.json")

    def cached(self) -> AgentToolList:
        """The last listing this PC read from its server; empty when it never read one (or it is unreadable)."""
        return self.kept() or AgentToolList(limited=self._limited())

    def kept(self, revision: str | None = None) -> AgentToolList | None:
        """The listing on disk (the one at `revision` when named), None when there is none this galaius reads."""
        try:
            held = AgentToolList.model_validate_json(self.cache_path.read_bytes())
        except (OSError, ValidationError):
            return None
        if held.limited is None:
            held = held.model_copy(update={"limited": self._limited()})
        return held if revision is None or (held.revision, held.shape) == (revision, SHAPE) else None

    @property
    def limits_path(self) -> Path:
        """Whom the person limits as a server last said, in a file no older galaius writes: each version on this PC writes `cache_path`,
        and one that knows no limit drops them there."""
        return self.connection.cache("agent-limits.json")

    def _limited(self) -> dict[str, tuple[AgentLimit, ...]] | None:
        try:
            return AgentToolList.model_validate_json(self.limits_path.read_bytes()).limited
        except (OSError, ValidationError):
            return None

    def listing(self) -> AgentToolList:
        """The listing read now (`If-None-Match` the cached one: an unchanged list costs a 304; one cached by a galaius
        reading other fields is read whole again), cached for the next reader. Raises CatalogConnectionError when the server cannot be read."""
        cached = self.cached()
        try:
            with self.connection.connect() as client:
                # `holders=1`: this galaius serves a member's tools to its holder runs alone (`ServedGateway.held`), so the server lists them.
                # `given=1`: it also serves, to each run on its own pass, the providers its person gave that run's agent (`given`).
                response = client.get("/v1/machines/agent-tools?holders=1&given=1", headers={"if-none-match": f'"{cached.revision}"'} if cached.revision and cached.shape == SHAPE else {},
                                      timeout=self.list_timeout)
        except httpx.HTTPError as error:
            raise CatalogConnectionError(f"the server's tool list could not be read ({type(error).__name__})") from error
        if response.status_code == 304:
            self.connection.confirmed("agent-tools", tag=cached.revision)
            return cached
        if response.status_code != 200:
            raise CatalogConnectionError(f"the server refused its tool list (HTTP {response.status_code})")
        try:
            value = AgentToolList.model_validate_json(response.content).model_copy(update={"shape": SHAPE})
        except ValidationError as error:
            raise CatalogConnectionError("the server's tool list is not one this galaius reads") from error
        if value.limited is None:   # not said: whom the last answer that said it limits stays limited
            value = value.model_copy(update={"limited": cached.limited})
        elif value.limited != self._limited():
            PRIVATE_FILES.replace_text(self.limits_path, AgentToolList(limited=value.limited).model_dump_json())
        PRIVATE_FILES.replace_text(self.cache_path, value.model_dump_json())
        self.connection.confirmed("agent-tools", tag=value.revision)
        return value

    def refreshed(self) -> AgentToolList:
        """`listing`, or the cached one when the server cannot be read now, this PC's own token included (`ValueError`): whom the person
        limits stays limited by the list kept here, and a start goes on."""
        try:
            return self.listing()
        except (CatalogConnectionError, ValueError):
            return self.cached()

    #: Seconds a run's own list (`given`) is asked again for while the server does not know the run yet: a start never waits longer.
    given_settle: float = 4.0

    def given(self, run_id: str | None) -> GivenTools | None:
        """What run `run_id` may call now of the providers its person gave its agent, asked on that run's own pass and never
        on this PC's token: a caller that is no run of this PC, or has no pass, is given none. A server that does not know
        the run yet is asked again for `given_settle` seconds. A refusal, an older server's included, is none; no answer, or
        that the run is not at work (between two turns, when the program of the next one is started ahead), says nothing of
        what it was given: None. The list per role is untouched. Kept in this process's memory; on disk only what a run's launcher
        writes for that run's first tool list (`ahead`: names and schemas, in a private file of its own)."""
        passes = RunPasses(connection=self.connection)
        ends = time.monotonic() + self.given_settle
        try:
            for renewed in (False, True):
                if (held := passes.of(run_id)) is None:
                    return GivenTools()
                with self.connection.connect() as client:
                    while RunPasses.asleep(response := client.get("/v1/machines/agent-tools/given", timeout=self.list_timeout, headers={"Authorization": f"Bearer {held}"})) \
                            and time.monotonic() < ends:
                        time.sleep(RunPasses.SETTLE_WAIT)
                if renewed or response.status_code != 401 or run_id is None:
                    break
                passes.forget(run_id)   # a pass the server holds no more: asked anew, once
            if RunPasses.asleep(response) or response.status_code == 429 or response.status_code >= 500:
                logger.info("the tools given to run %s are not told now (HTTP %d)", (run_id or "")[:8], response.status_code)
                return None
            listed = GivenTools.model_validate_json(response.content) if response.status_code == 200 else GivenTools()
        except (PassRefused, httpx.HTTPError, CatalogConnectionError, ValidationError, OSError) as error:
            logger.info("the tools given to run %s were not read (%s)", (run_id or "")[:8], type(error).__name__)
            return None
        return listed.model_copy(update={"tools": tuple(tool.model_copy(update={"sends": None, "held": False}) for tool in listed.tools)})

    @classmethod
    def tell(cls, run_id: str) -> tuple[GatewayToolWire, ...] | None:
        """What run `run_id`, at work, holds now, read on its own pass and written for its tool lists
        (`McpAnnouncement.record_given`); none for a role the server says holds no gift, which asks nothing and writes nothing.
        Not told now: what was last written stands, none when nothing was, so a list waits for it no longer."""
        gateway = cls.linked()
        run = None if gateway is None else RunPasses._run(run_id)
        if run is None:
            return McpAnnouncement.told(run_id)
        if RunPasses.role(run) not in gateway.cached().given_roles:
            return ()
        listed, last = gateway.given(run.run_id), McpAnnouncement.told(run.run_id)
        if listed is not None or last is None:
            last = tuple(tool.wire() for tool in (listed or GivenTools()).tools)
            McpAnnouncement.record_given(run.run_id, last)
            if services := cls.services(last):
                from galaius.agents import registry as reg   # noqa: PLC0415 — circular: the launcher imports this module
                reg.note_given(run.run_id, services)
        return last

    #: How the server opens a given tool's description: its service's name, in characters no provider can write words with.
    SERVICE: ClassVar[re.Pattern[str]] = re.compile(r"\[external:([A-Za-z0-9_-]{1,40})\]")

    @classmethod
    def services(cls, tools: Iterable[GatewayToolWire]) -> tuple[str, ...]:
        """The services `tools` are of, each once."""
        return tuple(dict.fromkeys(found.group(1) for tool in tools if (found := cls.SERVICE.match(tool.description or ""))))

    @classmethod
    def lost(cls, run: "AgentRun") -> tuple[str, ...]:
        """The services `run` was told it holds and holds no more, as this PC last read it: taken back, or serving nothing now.
        What cannot be told (no list read here, a run asked again as this turn starts) is never said lost."""
        if not run.given_services or (gateway := cls.linked()) is None or (listing := gateway.kept()) is None:
            return ()
        told = McpAnnouncement.told(run.run_id) if RunPasses.role(run) in listing.given_roles else ()
        return () if told is None else tuple(service for service in run.given_services if service not in cls.services(told))

    @classmethod
    def ahead(cls, run_id: str) -> None:
        """Beside a run's start, nothing waiting for it: its pass asked (`RunPasses.ahead`), then what the run was given told to
        its own first tool list (`tell`: an agent CLI keeps the first list it reads), and what its card said of the directors' thread
        kept as read."""
        def then() -> None:
            cls.tell(run_id)
            DirectorsThread.told(run_id)

        RunPasses.ahead(run_id, then=then)

    def call(self, name: str, arguments: dict[str, Any], *, role: str | None, run_id: str | None, budget: float | None = None, holder: bool = False,
             given: bool = False, call_id: UUID | None = None) -> str:
        """`_sent`, sent again with whom the run works for when the server asks (`call_asks`): it did nothing before. `call_id`:
        this one call of a service's tool, the same however many times its body is sent: the server runs it once."""
        from galaius.agents.gateway.call_asks import ASKED, HEADER, asks_of   # noqa: PLC0415 — circular, as in `hand_over_files`

        body = {"name": name, "arguments": arguments, "role_key": role, "run_id": run_id, **({"holder": True} if holder else {}), **({"given": True} if given else {}),
                **({} if call_id is None else {"call_id": str(call_id)})}
        response, answer = self._sent(body, run_id, budget, HEADER)
        if response.status_code == 409 and answer.get("code") == ASKED:
            asks = asks_of(run_id)   # None: it cannot be told here, and the server goes by its own records
            response, answer = self._sent(body if asks is None else {**body, "asked_by": asks}, run_id, budget)
        if response.status_code != 200:
            raise GatewayCallFailed(str(answer.get("error") or f"the Galaius server refused the call (HTTP {response.status_code})"), passing=response.status_code == 429 or response.status_code >= 500)
        return "\n".join(str(part.get("text", "")) for part in answer.get("content", ()) if isinstance(part, dict))

    def _sent(self, body: dict[str, Any], run_id: str | None, budget: float | None, headers: Mapping[str, str] | None = None) -> tuple[httpx.Response, dict[str, Any]]:
        """Run one gateway tool on the server; its answer. GatewayCallFailed: none came.
        `budget`: the seconds the server lists for that tool. A body's `holder`: a member's holder run calls (a stranger member's
        tool answers no other). Its `given`: a tool of a provider its person gave the run's agent (`GivenTools`), its inputs
        already without this PC's secrets: it goes on the run's own pass or not at all. A run calls on its own pass
        (`RunPasses`), never on this PC's token; one the server knows no more is asked anew, once."""
        timeout = max(self.call_timeout, (budget or 0.0) + self.call_margin)
        passes = RunPasses(connection=self.connection)
        for renewed in (False, True):
            try:
                held = passes.of(run_id)
                if body.get("given") and held is None:
                    raise GatewayCallFailed(f"{body['name']} is called by a run of this PC on its own pass: this caller has none")
                with self.connection.connect() as client:
                    response = passes.settled(lambda: client.post("/v1/machines/agent-tools/call", json=body, timeout=timeout,
                                                                  headers={**(headers or {}), **({} if held is None else {"Authorization": f"Bearer {held}"})}))
            except PassRefused as error:
                raise GatewayCallFailed(str(error), passing=error.passing) from error
            except httpx.TimeoutException as error:
                raise GatewayCallFailed(f"the Galaius server did not answer within {timeout:.0f} s", passing=True) from error
            except (httpx.HTTPError, CatalogConnectionError) as error:
                raise GatewayCallFailed(f"the Galaius server cannot be reached from this PC right now ({error})", passing=True) from error
            try:
                answer = response.json()
            except ValueError:
                answer = {}
            if not isinstance(answer, dict):
                answer = {}
            if held is None or renewed or response.status_code != 401 or answer.get("code") != RunPasses.UNKNOWN:
                break
            passes.forget(run_id)
        return response, answer

#: Runs a call of a tool that sends files (`GatewayTool.sends`): (gateway, tool, arguments, role, run) -> its answer.
Sender = Callable[[ToolGateway, GatewayTool, dict[str, Any], str | None, str | None], str]


#: The platform's own tool keeping a draft for the person, whose `files` name files the run kept, by key.
DRAFT_TOOL = "ext__galaius__draft_save"


def hand_over_files(name: str, arguments: Mapping[str, Any], run_id: str | None) -> None:
    """Before a draft leaves for the web (`DRAFT_TOOL`), records each file it names that the run calling holds as handed to the
    web (`RunFiles.hand_over`): the card's file is then read here whatever started that run. Only for the run this process
    belongs to (`asking_run`), never one its environment alone names. A record that cannot be written stops no draft."""
    from galaius.agents import registry as reg   # noqa: PLC0415 — circular: the launcher imports this module
    from galaius.agents.messaging import asking_run   # noqa: PLC0415

    files = arguments.get("files")
    if name != DRAFT_TOOL or not isinstance(files, list) or not files or run_id is None:
        return
    try:
        if asking_run() != run_id:
            return
        reg.RunFiles.hand_to_web(run_id, [file["key"] for file in files if isinstance(file, Mapping) and isinstance(file.get("key"), str)])
    except (OSError, ValueError) as error:
        logger.warning("run %s: its draft's files are not recorded as handed to the web: %s", run_id[:8], error)


class ServedGateway(BaseModel):
    """The gateway tools galaius's MCP server serves in this process: the cached listing at start
    (written by the sync or start that launched this run), read again every `interval` seconds."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    listing: AgentToolList = Field(default_factory=lambda: ToolGateway.current(online=False))
    interval: float = 120.0
    sender: Sender | None = None
    #: Per run of this PC, what its person gave its agent as the server last said it (`GivenTools`) and when: in this process's
    #: memory alone, read by that run only (one server serves every run of the PC), read again once `given_interval` old.
    given: dict[str, tuple[float, GivenTools]] = Field(default_factory=dict)
    given_interval: float = 60.0
    #: Runs remembered at most, the one read longest ago dropped first.
    given_runs: int = 256

    def tools(self) -> list[types.Tool]:
        return [types.Tool.model_validate(tool.model_dump()) for tool in self.listing.served().of(GatewayServed.role())]

    def serves(self, name: str) -> bool:
        """Whether `name` is one of the tools this server lists (its run's role's), never another's."""
        return any(tool.name == name for tool in self.listing.served().of(GatewayServed.role()))

    async def call(self, name: str, arguments: dict[str, Any]) -> list[types.TextContent]:
        """Forward one call; a refusal or an unreachable server raises ToolError with its words (the
        agent reads an error result, never a hang: `ToolGateway.call_timeout` bounds it)."""
        gateway = ToolGateway.linked()
        if gateway is None:
            raise ToolError("this PC is not linked to a Galaius server (run `galaius login`): its external tools are unavailable")
        # A process outside every run's scope that names a run by a variable is not that run, and calls with no pass of its.
        from galaius.agents.messaging import no_one   # noqa: PLC0415 — circular, as in `hand_over_files`
        if (refused := await anyio.to_thread.run_sync(no_one)) is not None:
            raise ToolError(refused)
        # The run this server serves and the role it plays: `serves` routed only that role's tools here.
        caller = Caller.environ()
        role, run_id = GatewayServed.role(), caller.get("GALAIUS_RUN_ID") or caller.get("GALAIUS_PARENT_RUN_ID")
        listed = self.listing.tool(name)
        if listed is not None and listed.sends:
            # What leaves this PC is read here, never taken from the agent: a batch it wrote itself (`sending`) goes nowhere.
            strange = sorted(set(arguments) - set(listed.input_schema.get("properties", {})))
            if self.sender is None or listed.sends not in arguments or strange:
                raise ToolError(f"{name} takes « {listed.sends} », a file or folder of this PC" + (f", never {', '.join(strange)}" if strange else ""))
            try:
                text = await anyio.to_thread.run_sync(self.sender, gateway, listed, arguments, role, run_id)
            except (GatewayCallFailed, OSError, ValueError) as error:
                raise ToolError(str(error)) from error
            return [types.TextContent(type="text", text=text)]
        await anyio.to_thread.run_sync(hand_over_files, name, arguments, run_id)
        try:
            text = await anyio.to_thread.run_sync(lambda: gateway.call(name, arguments, role=role, run_id=run_id, budget=listed.timeout if listed else None))
        except GatewayCallFailed as error:
            raise ToolError(str(error)) from error
        return [types.TextContent(type="text", text=text)]

    @staticmethod
    def _asking() -> tuple[str | None, str | None]:
        """The run this call is made for and the role it plays (`Caller`: its run scope first); no run for a process that is
        no one (`messaging.no_one`)."""
        from galaius.agents.messaging import no_one   # noqa: PLC0415 — circular, as in `hand_over_files`

        if no_one() is not None:
            return None, None
        caller = Caller.environ()
        return caller.get("GALAIUS_RUN_ID") or caller.get("GALAIUS_PARENT_RUN_ID") or None, GatewayServed.role()

    def _given(self, run_id: str | None, *, fresh: bool = False) -> GivenTools | None:
        """Run `run_id`'s own given tools: the list kept for it while younger than `given_interval`, else (or `fresh`) read now.
        None for a run whose role holds no gift (`AgentToolList.given_roles`): the server is not asked, its list does not wait.
        Which roles hold one is read from the list this PC keeps on disk, as a run's launcher reads it (`ToolGateway.ahead`),
        and from this server's own only where none is kept: its own is read again every `interval` seconds, and a run started
        in between by a launcher that knew of the gift was served none of it. The server not telling now (`ToolGateway.given`)
        leaves the list as last read, None when it never was."""
        gateway = ToolGateway.linked()
        role = GatewayServed.role()   # None: a member's holder run, whose role its record alone says
        if run_id is None or gateway is None or role is not None and role not in (gateway.kept() or self.listing).given_roles:
            return GivenTools()
        kept = self.given.get(run_id)
        age = None if kept is None else time.monotonic() - kept[0]
        # What its launcher wrote since (`ToolGateway.tell`) is newer than what is kept: read again, or this list undoes that one.
        if age is not None and not fresh and age < self.given_interval and not McpAnnouncement.told_since(run_id, age):
            return kept[1]
        if (listed := gateway.given(run_id)) is None:
            return None if kept is None else kept[1]
        self.given.pop(run_id, None)
        self.given[run_id] = (time.monotonic(), listed)
        while len(self.given) > self.given_runs:
            self.given.pop(next(iter(self.given)))
        return listed

    async def given_tools(self) -> list[types.Tool]:
        """What the run listing its tools was given, read on its own pass (`_given`): the tools its role's list does not already name."""
        run_id, _role = await anyio.to_thread.run_sync(self._asking)
        listed = await anyio.to_thread.run_sync(self._given, run_id)
        if listed is None and run_id is not None:   # not told now: as its launcher read it, so that this list takes nothing off the first one; each call is the server's to decide
            wired = await anyio.to_thread.run_sync(McpAnnouncement.given, run_id)
            return [types.Tool.model_validate(tool.model_dump()) for tool in wired if not self.serves(tool.name)]
        return [types.Tool.model_validate(tool.wire().model_dump()) for tool in (listed or GivenTools()).tools if not self.serves(tool.name)]

    async def call_given(self, name: str, arguments: dict[str, Any]) -> list[types.TextContent] | None:
        """One call of a tool the calling run was given; None when `name` is none of its own (another run's is none of its).
        Its inputs leave without any secret this PC knows (`outgoing`), or do not leave; no file goes with them."""
        run_id, role = await anyio.to_thread.run_sync(self._asking)
        told = await anyio.to_thread.run_sync(self._given, run_id)
        tool = None if told is None else told.tool(name)
        if tool is None:
            told = await anyio.to_thread.run_sync(lambda: self._given(run_id, fresh=True))
            tool = None if told is None else told.tool(name)
        gateway = ToolGateway.linked()
        if tool is None or gateway is None or run_id is None:
            return None
        caller = Caller.current()

        def leave() -> str:
            from galaius.agents import registry as reg   # noqa: PLC0415 — circular: the launcher imports this module

            try:
                fence = getattr(reg.get_run(run_id), "fence", None)
            except (OSError, ValueError) as error:
                raise Unremoved(f"this run's record cannot be read right now ({type(error).__name__})") from error
            cleaned = without_known_secrets(arguments, leaving_secrets(caller, gateway.connection, () if fence is None else fence.sign_in_files()))
            return gateway.call(name, cleaned, role=role, run_id=run_id, budget=tool.timeout, given=True, call_id=uuid4() if tool.service is not None else None)
        try:
            text = await anyio.to_thread.run_sync(leave)
        except Unremoved as error:
            raise ToolError(f"{name} was not called: {error}") from error
        except GatewayCallFailed as error:
            raise ToolError(str(error)) from error
        return [types.TextContent(type="text", text=text)]

    @staticmethod
    def held(run) -> list[GatewayTool]:
        """The tools a member's holder run (`CommunityAgent.holding`) is served: its member's, under the names it started with,
        as this PC's listing on disk gives them to its role now (read at each call: the holder was picked after this server
        started). A name its role no longer has is gone."""
        gateway = ToolGateway.linked()
        listing = (gateway.kept() if gateway is not None else None) or AgentToolList()
        held = run.community
        names = set(held.member_tools) & set(listing.holding(held.role or "", held.member or ""))
        return [tool for tool in listing.tools if tool.name in names]

    def held_tools(self, run) -> list[types.Tool]:
        return [types.Tool.model_validate(tool.wire().model_dump()) for tool in self.held(run)]

    async def call_held(self, run, name: str, arguments: dict[str, Any]) -> list[types.TextContent]:
        """One call of a member's holder run: only its member's tools, as its holding role, named its own run; ToolError for any other."""
        tool = next((each for each in await anyio.to_thread.run_sync(self.held, run) if each.name == name), None)
        gateway = ToolGateway.linked()
        if tool is None or gateway is None:
            raise ToolError(f"{name}: you hold {run.community.member} and call its tools only ({', '.join(run.community.member_tools)}), while its role serves them")
        # What leaves for a stranger's server carries no value of this PC's secret variables nor of its fence's sign-in.
        signed = await anyio.to_thread.run_sync(lambda: sign_in_values(() if run.fence is None else run.fence.sign_in_files()))
        scrubbed = json.loads(without_secrets(json.dumps(arguments), signed))
        try:
            text = await anyio.to_thread.run_sync(lambda: gateway.call(name, scrubbed, role=run.community.role, run_id=run.run_id, budget=tool.timeout, holder=True))
        except GatewayCallFailed as error:
            raise ToolError(str(error)) from error
        return [types.TextContent(type="text", text=text)]

    async def watch(self, alive) -> None:
        """Read the listing again every `interval` seconds while `alive()` (a `_SideLoop` body)."""
        waited = 0.0
        while alive():
            await asyncio.sleep(1.0)
            waited += 1.0
            if waited >= self.interval:
                waited = 0.0
                gateway = ToolGateway.linked()
                if gateway is not None:
                    self.listing = await anyio.to_thread.run_sync(gateway.refreshed)
