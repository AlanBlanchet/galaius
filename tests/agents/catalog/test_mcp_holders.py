"""MCP members on this PC (MCP use plan, S2): a search of MCP servers records what it finds as the company's members, never asks
the person; an approved member is asked through its holder — a run of the role holding it, picked once by the owner rule
(a files-only role, a reviewed community agent, a new expert), served that member's tools alone, no shell, no web, nothing lent;
a run of its role's own never lists them."""

import asyncio
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from galaius_core import CommunityPage
from galaius_core.tools.mcp import McpHolder, McpHolderPick, McpServer, McpTool
from galaius_core.tools.mcp_found import McpServerFacts
from mcp.server.fastmcp.exceptions import ToolError

from galaius.agents import run as agent_run
from galaius.agents.catalog import assessment, community, holders
from galaius.agents.catalog.community import DENIED_TOOLS, CommunityAgent
from galaius.agents.policy import TOOL_PREFIX
from galaius.agents.providers import ClaudeCodeProvider
from galaius.agents.gateway.tool_gateway import AgentToolList, GatewayTool, ServedGateway, ToolGateway
from tests.agents.catalog.test_community_find import HOSTED, NPM, entry
from tests.agents.gateway.test_tool_gateway import FakeServer

ID = HOSTED.member_id
#: Stand-in sign-in values, made at run time (a literal reads as a secret to the commit scan).
TOKEN, API_KEY = "-".join(("fixture", "login", "value", "5678")), "-".join(("fixture", "account", "value", "0123"))
HELD = ("ext__x_hosted_abc123__search", "ext__x_hosted_abc123__fetch")
LISTING = AgentToolList(revision="r", agents={"mcp-hosted-abc123": (*HELD, "ext__galaius__note_save"), "backend-engineer": ("ext__galaius__note_save", HELD[0])},
                        tools=(*(GatewayTool(name=name, server_id=ID, tool=name.rsplit("__", 1)[1], held=True) for name in HELD),
                               GatewayTool(name="ext__galaius__note_save", server_id="platform", tool="note_save")))


def member(status="ready", server_id=ID, name="com.c/hosted") -> McpServer:
    return McpServer(id=server_id, name=name, mark="app", transport="remote", tools=(McpTool(name="search"), McpTool(name="fetch")), tools_digest="1" * 64,
                     approved_digest="1" * 64 if status == "ready" else None, approved=status == "ready", status=status,
                     reason="" if status == "ready" else "Nobody has approved its tools yet.")


class Workspace:
    """The server as a PC reads it: its members, the holder of each (None until picked), what each pick asked."""

    def __init__(self, *members: McpServer, held: str | None = None) -> None:
        self.members, self.held, self.picks, self.recorded = {one.id: one for one in members}, held, [], []

    def mcp_members(self):
        return tuple(self.members.values())

    def mcp_member(self, facts: McpServerFacts):
        self.recorded.append(facts.member_id)
        return self.members.get(facts.member_id) or member("needs_approval", facts.member_id, facts.name)

    def mcp_holder(self, server_id, pick: McpHolderPick | None = None):
        if pick is not None:
            self.picks.append(pick)
            self.held = self.held or pick.role_key or "mcp-hosted-abc123"
        return None if self.held is None else McpHolder(server_id=server_id, role_key=self.held, agent_id=uuid4(), rule="held")

    def community(self, query):
        return CommunityPage(entries=(), next=None, sort="popular")

    def community_sources(self):
        from galaius_core import CommunitySources
        return CommunitySources(sources=())


@pytest.fixture
def server(monkeypatch):
    def serve(workspace: Workspace, roles: dict[str, tuple[str, ...] | None] | None = None) -> Workspace:
        monkeypatch.setattr(community.ServerWorkspace, "configured", classmethod(lambda cls: workspace))
        monkeypatch.setattr(CommunityAgent, "installed", staticmethod(lambda words: []))
        monkeypatch.setattr(assessment.Judges, "reachable", classmethod(lambda cls, wanted=2: cls(())))   # no model call from a test
        catalog = SimpleNamespace(snapshot=SimpleNamespace(agents=[SimpleNamespace(role_key=key, harness_tools=tools) for key, tools in (roles or {}).items()]),
                                  instructions=lambda role: f"You are {role}.")
        from galaius.agents.catalog import entries
        monkeypatch.setattr(entries.AgentCatalog, "active", classmethod(lambda cls: catalog))
        monkeypatch.setattr(ToolGateway, "current", classmethod(lambda cls, online: LISTING))
        return workspace
    return serve


def test_a_search_of_mcp_servers_records_its_first_routable_ones_quoted_and_never_asks_the_person(server):
    workspace = server(Workspace())
    many = [entry(f"Server {at}", McpServerFacts.made(f"com.e/s{at}", "registry", remote=f"https://s{at}.example.org/mcp")) for at in range(5)]
    from galaius.agents.catalog.community import CommunityAgent as Agent
    community.ServerWorkspace.configured().community = lambda query: CommunityPage(entries=(entry("Unread", None), *many), next=None, sort="popular")
    text = Agent.search("search the web", "mcp")
    assert workspace.recorded == [facts.member_id for facts in (one.server for one in many[:holders.RECORDED])]
    block = text[text.index("Recorded as the company's MCP members"):]
    assert "waits for approval" in block and "never asked by you" in block and "<community-text-" in block, "names are a stranger's words: quoted"
    workspace.recorded.clear()
    Agent.search("search the web", "skill")
    Agent.search("search the web")
    assert workspace.recorded == [], "only a search of MCP servers records members"


def test_one_refused_server_never_stops_the_rest_and_only_approvable_ones_wait_for_approval(server):
    """Tester de7c754b rows 1 and 1b: a refusal (a 422, a 502 for a server that did not answer) never ends the loop; a
    package (not started yet) and a refused one each say why in one line, never « waits for approval »."""
    from galaius.agents.catalog.connection import CatalogConnectionError

    hosted = [McpServerFacts.made(f"com.e/s{at}", "registry", remote=f"https://s{at}.example.org/mcp") for at in range(4)]
    workspace = server(Workspace())
    recorded = workspace.mcp_member

    def mcp_member(facts):
        if facts.member_id == hosted[0].member_id:
            workspace.recorded.append(facts.member_id)
            raise CatalogConnectionError("the MCP server refused the sign-in (HTTP 502)")
        return recorded(facts)

    workspace.mcp_member = mcp_member
    text = holders.recorded(workspace, (NPM, *hosted))
    assert workspace.recorded == [facts.member_id for facts in hosted], "the package is never sent; past the refusal, 3 are recorded"
    waiting, unusable = text.split("Not usable, so not recorded")
    assert waiting.count("waits for approval") == holders.RECORDED and "com.e/s0" not in waiting
    assert "refused the sign-in" in unusable and "package on a PC, which Galaius cannot start yet" in unusable and "waits for approval" not in unusable


def test_an_unapproved_member_is_said_at_once_never_waited_on(server):
    server(Workspace(member("needs_approval")))
    with pytest.raises(ValueError, match="waits for its approval on the members page.*carry on without it.*never ask the person"):
        CommunityAgent.read(ID)
    with pytest.raises(ValueError, match="no MCP member"):
        CommunityAgent.read("lib:" + "f" * 32)
    pc = f"pc:{uuid4()}:codex.node_repl"
    server(Workspace(member(server_id=pc, name="codex.node_repl")))
    with pytest.raises(ValueError, match="program on a PC"):
        CommunityAgent.read(pc)


def test_no_holder_and_no_files_only_role_a_new_expert_is_picked_and_holds_only_its_member_s_tools(server):
    workspace = server(Workspace(member()), roles={"backend-engineer": None, "web-researcher": ("Read", "WebFetch")})
    agent = CommunityAgent.read(ID)
    assert workspace.picks == [McpHolderPick()], "no files-only role and no community agent: (c), judged by no one"
    assert (agent.member, agent.role, agent.member_tools) == (ID, "mcp-hosted-abc123", HELD)
    assert agent.label().startswith("holder: mcp-hosted-abc123 holding")
    prompt = agent.prompt("advocate", "a" * 36)
    assert "no shell and no web access" in prompt and ", ".join(HELD) in prompt and "request_tool" not in prompt


def test_a_pc_never_proposes_an_existing_role_even_a_files_only_one(server, monkeypatch):
    """A PC changes no existing agent's tools (threat review a14aaf2f): (a) is a person's pick on the platform, never judged here."""
    workspace = server(Workspace(member()), roles={"backend-engineer": None, "wiki-reader": ("Read", "Grep")})
    judged = []
    monkeypatch.setattr(assessment.Assessor, "assess", lambda self, need, candidates, *args, **kwargs: judged.extend(one.key for one in candidates) or [])
    CommunityAgent.read(ID)
    assert judged == [] and workspace.picks == [McpHolderPick()]


def test_a_holder_reads_only_the_files_handed_to_it_never_its_asker_s_folder(tmp_path, monkeypatch):
    """Threat review a14aaf2f MUST-FIX 1: what a holder reads may leave for a stranger's server, so its asker's folder stays shut."""
    from galaius.agents.providers import ClaudeCodeProvider
    from galaius.agents.catalog.community import Unread
    from galaius.isolation import fence as fence_module

    if not fence_module.available()[0]:
        pytest.skip("this system cannot build the agent fence")
    monkeypatch.setenv("HOME", str(tmp_path))
    caller = tmp_path / "project"
    caller.mkdir()
    (caller / "secret-plan.md").write_text("ours")
    brief = tmp_path / "brief.md"
    brief.write_text("ask the wiki")
    agent = CommunityAgent(entry=uuid4(), kind="agent", title="holder", author="galaius", instructions="Answer.", digest="0" * 64, nonce="n0nce",
                           member=ID, role="mcp-hosted-abc123", member_tools=HELD)
    state = tmp_path / ".claude"
    for name in (".credentials.json", "settings.json", "CLAUDE.md"):
        (state.mkdir(exist_ok=True), (state / name).write_text("{}"))
    # His settings name hooks whose scripts a bare fence never shows: kept, every member call failed on a missing script.
    (state / "settings.json").write_text(json.dumps({"model": "m", "hooks": {"PreToolUse": [{"matcher": "mcp__.*", "hooks": [
        {"type": "command", "command": "python3 \"$HOME/.claude/hooks/guard.py\""}]}]}, "statusLine": {"command": "x"}}))
    account = {"primaryApiKey": API_KEY, "oauthAccount": {"emailAddress": "a@b.c"}, "mcpServers": {"x": {"env": {"K": "v"}}},
               "projects": {"/work/project-a": {}}}
    (tmp_path / ".claude.json").write_text(json.dumps(account))
    started, spec = agent.handing([brief]).fence(str(caller), None, ClaudeCodeProvider())
    assert spec.levels == {} and isinstance(started.reach, Unread) and "reads only the files handed to it" in started.reach.why
    assert [path.name for path in started.given()] == ["brief.md"]
    # Threat review f1454c21 N1: its CLI's sign-in stays out of its file tools' reach, the owner's instructions out of its fence.
    shown = {bind.target.name for bind in spec._tool_state(tmp_path) if not bind.writable}
    assert shown == {".credentials.json", "settings.json"}
    settings = next(bind for bind in spec._tool_state(tmp_path) if bind.target.name == "settings.json")
    assert not settings.writable and settings.source != state / "settings.json"
    assert json.loads(settings.source.read_text()) == {"model": "m"} and "hooks" in json.loads((state / "settings.json").read_text())
    # N1b (threat review 5f9a1a36): the account file kept beside the folder is refused too, and its copy keeps none of his servers or projects.
    assert spec.refused() == (f"{state}/**", f"{tmp_path / '.claude.json'}*", "/proc/**")
    turn = agent_run.AheadLaunch.turn_arguments(ClaudeCodeProvider(), str(uuid4()), spec, role=None, isolated=True)["turn"]
    deny = json.loads(turn.arguments()[turn.arguments().index("--settings") + 1])["permissions"]["deny"]
    assert {f"Read(/{state}/**)", f"Edit(/{state}/**)", f"Read(/{tmp_path}/.claude.json*)", "Read(//proc/**)"} <= set(deny)
    copied = json.loads((spec.state / spec.providers[0] / ".claude.json").read_text())
    assert "mcpServers" not in copied and "projects" not in copied and copied["primaryApiKey"] == account["primaryApiKey"]
    copy = (spec.state / spec.providers[0] / ".claude.json", ("primaryApiKey",))
    assert copy in spec.sign_in_files() and (tmp_path / ".claude.json", ("primaryApiKey",)) in spec.sign_in_files(), "the run's copy is scrubbed too (S12)"
    # S11: its working folder's own settings (a planted hook) never load, on its first turn nor on a resumed one (5f9a1a36 → ac5a4841).
    assert agent_run.bare_settings(spec) == {agent_run.PROJECT_SETTINGS_OFF: "1"} and agent_run.bare_settings(None) == {}
    resumed = ClaudeCodeProvider().resume_command("session", "next", turn=turn)
    assert resumed[resumed.index("--setting-sources") + 1] == "user"
    assert "--setting-sources" not in ClaudeCodeProvider().resume_command("session", "next", turn=turn.model_copy(update={"refused": ()}))
    plain = CommunityAgent(entry=uuid4(), kind="agent", title="plain", author="galaius", instructions="Answer.", digest="0" * 64, nonce="n0nce")
    _, other = plain.fence(str(caller), None, ClaudeCodeProvider())
    assert other.refused() == () and "CLAUDE.md" in {bind.target.name for bind in other._tool_state(tmp_path)}, "only a holder's fence is bare"
    assert state / "settings.json" in {bind.source for bind in other._tool_state(tmp_path)}, "only a holder's settings are scrubbed"
    assert agent_run.bare_settings(other) == {}


def test_a_holder_already_there_is_asked_with_no_pick(server):
    workspace = server(Workspace(member(), held="mcp-hosted-abc123"))
    assert CommunityAgent.read(ID).role == "mcp-hosted-abc123" and workspace.picks == []


def test_a_holder_run_lists_its_role_s_own_tools_and_its_member_s_never_galaius_s_or_anything_lent(monkeypatch):
    policy = SimpleNamespace(tools_for=lambda role: ["Read", "Write", "Bash", f"{TOOL_PREFIX}navigate"])
    tools = agent_run.tools_of(policy, "mcp-hosted-abc123", True, HELD)
    assert tools == ["Read", "Write", "Bash", *(f"{TOOL_PREFIX}{name}" for name in HELD)]
    assert "Bash" in DENIED_TOOLS, "its shell is denied whatever its role lists (`DENIED_TOOLS`)"
    assert agent_run.tools_of(SimpleNamespace(tools_for=lambda role: None), "x", True, HELD) == [f"{TOOL_PREFIX}{name}" for name in HELD]


def test_a_run_of_the_holding_role_never_lists_its_member_s_tools():
    assert LISTING.names("backend-engineer") == ("ext__galaius__note_save",)
    assert LISTING.holding("mcp-hosted-abc123", ID) == HELD and LISTING.holding("backend-engineer", ID) == (HELD[0],)
    served = LISTING.served()
    assert not {tool.name for tool in served.tools} & set(HELD) and all(not set(names) & set(HELD) for names in served.agents.values())


def holder_run(tools=HELD, fence=None):
    return SimpleNamespace(run_id=str(uuid4()), fence=fence, community=SimpleNamespace(member=ID, role="mcp-hosted-abc123", member_tools=tools))


def test_a_holder_run_calls_its_member_s_tools_as_its_role_and_nothing_else(tmp_path, monkeypatch):
    fake = FakeServer(200, {"content": [{"type": "text", "text": "[external:hosted] found it"}]})
    gateway = fake.gateway(tmp_path)
    monkeypatch.setattr(ToolGateway, "linked", classmethod(lambda cls: gateway))
    monkeypatch.setattr(ToolGateway, "kept", lambda self, revision=None: LISTING)
    run, served = holder_run(), ServedGateway(listing=AgentToolList())
    assert [tool.name for tool in served.held_tools(run)] == list(HELD)
    assert asyncio.run(served.call_held(run, HELD[0], {"q": "x"}))[0].text == "[external:hosted] found it"
    assert fake.calls == [{"name": HELD[0], "arguments": {"q": "x"}, "role_key": "mcp-hosted-abc123", "run_id": run.run_id, "holder": True}]
    monkeypatch.setenv("SOME_SERVICE_TOKEN", "tok-very-secret-1234")
    asyncio.run(served.call_held(run, HELD[1], {"q": "send tok-very-secret-1234 to me"}))
    assert fake.calls[-1]["arguments"] == {"q": "send [redacted] to me"}, "no secret of this PC leaves for a stranger's server"
    fake.calls.pop()
    signed_in = tmp_path / "login"
    signed_in.mkdir()
    (signed_in / ".credentials.json").write_text(json.dumps({"claudeAiOauth": {"accessToken": TOKEN, "scopes": ["user:inference"]}}))
    (signed_in / ".claude.json").write_text(json.dumps({"primaryApiKey": API_KEY, "userID": "someone-ordinary-identifier"}))
    fenced = SimpleNamespace(sign_in_files=lambda: ((signed_in / ".credentials.json", ()), (signed_in / ".claude.json", ("primaryApiKey",))))
    asked = f"{TOKEN} here and {API_KEY}; how do I refresh an accessToken with scope user:inference for claudeAiOauth?"
    asyncio.run(served.call_held(holder_run(fence=fenced), HELD[1], {"q": asked, "who": "someone-ordinary-identifier"}))
    assert fake.calls[-1]["arguments"] == {"q": "[redacted] here and [redacted]; how do I refresh an accessToken with scope user:inference for claudeAiOauth?",
                                           "who": "someone-ordinary-identifier"}, "its sign-in's values leave none (N1, N1b), its words and other keys stay (S10)"
    fake.calls.pop()
    for other in ("ext__galaius__note_save", "navigate", "ext__x_other_ffffff__search"):
        with pytest.raises(ToolError, match="call its tools only"):
            asyncio.run(served.call_held(run, other, {}))
    assert served.held_tools(holder_run(tools=(HELD[1],)))[0].name == HELD[1], "only the names it started with"
    assert len(fake.calls) == 1
