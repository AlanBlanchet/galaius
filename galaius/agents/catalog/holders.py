"""MCP members as this PC's agents reach them (MCP use plan, S2): what a search finds is recorded as the company's member,
waiting for its approval (never asked of the person mid-task), and an approved member is reached through its holder — a
run of the role holding it, locked down (`CommunityAgent.holding`: no shell, no web, galaius and that member only).

Who holds a member is picked once, by the owner rule, the first time an agent asks for it and no role does:
- (a) our best role for it among those with files-only tools (`holds_files_only`: a holder reads a stranger's words);
- (b) else a reviewed community agent for it, made a new expert with its text;
- (c) else a new expert made from the member's facts.
Each pick is judged here (`Assessor`, at `FIT_SHARE`) and checked again by the server, which binds or makes it as this PC's
person (`McpHolders.hold`)."""

import re
from collections.abc import Iterable

from galaius_core import CommunityPrompt, CommunityQuery, plain_line
from galaius_core.tools.mcp import McpHolder, McpHolderPick, McpServer, holds_files_only
from galaius_core.tools.mcp_found import McpServerFacts

from galaius.account.workspace import ServerWorkspace
from galaius.agents.catalog.assessment import Assessor
from galaius.agents.catalog.connection import CatalogConnection, CatalogConnectionError

#: An MCP member's id as `agent_spawn(community=…)` takes it: one found by a search (`lib:<digest>`) or a PC's (`pc:<machine>:<name>`).
MEMBER = re.compile(r"(?:lib:[0-9a-f]{32}|pc:[0-9a-f-]{36}:[A-Za-z0-9_.-]{1,64})")
#: The members one search records: its first servers that can be started or reached, in the order it shows them.
RECORDED = 3


def is_member(entry: str) -> bool:
    return MEMBER.fullmatch(entry) is not None


def recorded(workspace: ServerWorkspace, found: Iterable[McpServerFacts]) -> str:
    """The first `RECORDED` of `found` that have a route, recorded as members (unapproved; found again: the same member), as
    the lines a search shows: each member's id, its state, its holder, how to ask it — its name a stranger's word, so every
    line inside a quote (`community.quote`). "" when none has a route."""
    from galaius.agents.catalog.community import quote

    routable = [facts for facts in found if facts.member_id is not None][:RECORDED]
    if not routable:
        return ""
    lines, refused = [], ""
    for facts in routable:
        try:
            member = workspace.mcp_member(facts)
        except CatalogConnectionError as error:
            refused = f"\nNot recorded as members: {plain_line(str(error), 200)}."
            break
        lines.append(f"- {member.id} {plain_line(member.name, 80)}: {said(workspace, member)}")
    shown = ("\nRecorded as the company's MCP members (the person approves each on the members page, never asked by you; names are their "
             f"authors' words):\n{quote(chr(10).join(lines))}") if lines else ""
    return shown + refused


def said(workspace: ServerWorkspace, member: McpServer) -> str:
    """A member's state as an agent acts on it: ready (and who holds it), or why it waits."""
    if member.status != "ready":
        return f"waits for approval ({plain_line(member.reason or member.status, 160)}): carry on without it, say in your report which step needed it"
    try:
        held = workspace.mcp_holder(member.id)
    except CatalogConnectionError:
        held = None
    holder = f"held by {held.role_key}" if held is not None else "no role holds it yet (one is picked when it is first asked)"
    return f"ready, {holder}; ask it with agent_spawn(community=\"{member.id}\", task=...)"


def holder(workspace: ServerWorkspace, member: McpServer) -> McpHolder:
    """The role holding the approved `member`: the one that does, else the owner rule's pick, made or bound by the server.
    The catalog and the gateway's listing are read again after a pick, so the holder starts with its role and its tools."""
    held = workspace.mcp_holder(member.id)
    if held is None:
        pick = owner_pick(workspace, member)
        try:
            held = workspace.mcp_holder(member.id, pick)
        except CatalogConnectionError as error:
            if pick.role_key is None and pick.community is None or "holder_not" not in str(error):
                raise
            held = workspace.mcp_holder(member.id, McpHolderPick())   # the server refused (a): a new expert holds it
    from galaius.agents.catalog.entries import AgentCatalog
    from galaius.agents.tool_gateway import ToolGateway

    with CatalogConnection.renewing():
        AgentCatalog.active()
        ToolGateway.current(online=True)
    return held


def need_of(member: McpServer) -> str:
    """What a holder of `member` does, as its judges read it: the server's name and its tool names (no prose of the server's)."""
    tools = ", ".join(tool.name for tool in member.tools[:20])
    return f"use the MCP server {plain_line(member.name, 80)} and its tools ({tools or 'none listed'}) to answer other agents' questions"


def owner_pick(workspace: ServerWorkspace, member: McpServer) -> McpHolderPick:
    """(a) the best of our files-only roles passing the judges for `member`, (b) else the best reviewed community agent passing
    them, (c) else neither (a new expert from its facts). Judged only when there is a candidate: most roles carry a shell."""
    from galaius.agents.catalog.community import candidate, own_entry
    from galaius.agents.catalog.entries import AgentCatalog

    need = need_of(member)
    catalog = AgentCatalog.active()
    roles = [agent.role_key for agent in (catalog.snapshot.agents if catalog is not None else ()) if agent.role_key and holds_files_only(agent.harness_tools)]
    own = [own_entry(f"role:{role}") for role in roles]
    if own and (best := _best(Assessor().assess(need, own))) is not None:
        return McpHolderPick(role_key=best.removeprefix("role:"))
    try:
        page = workspace.community(CommunityQuery(q=plain_line(member.name, 80), kind="agent"))
    except CatalogConnectionError:
        return McpHolderPick()
    entries: list[CommunityPrompt] = [entry for entry in page.entries if entry.kind == "agent" and entry.reviewed and not entry.listed][:5]
    if entries and (best := _best(Assessor().assess(need, [candidate(entry) for entry in entries], closed=True))) is not None:
        return McpHolderPick(community=next(entry.id for entry in entries if str(entry.id) == best))
    return McpHolderPick()


def _best(judged) -> str | None:
    """The key of the best judged candidate not refused, None when every one is."""
    passing = sorted((one for one in judged if not one.refused), key=lambda one: one.rank())
    return passing[0].key if passing else None
