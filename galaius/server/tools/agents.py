"""The agent-mesh MCP tools: spawn a teammate, see the team, read what one is doing, stop it.

These are what make cross-provider teamwork ordinary. A spawned agent gets galaius declared as
one of its own MCP servers, so ``agent_spawn`` is available to a Claude agent and a Codex agent
alike — they meet on MCP, vendor-neutral. An agent spawning an agent is therefore not a special
case, just one of these calls — the parent id travels automatically, keeping the team tree
connected.
"""

import asyncio
import uuid
import logging
import time
from typing import Annotated, Literal
from uuid import UUID
from pathlib import Path

import httpx
from galaius.account.workspace import ServerWorkspace
from galaius.account.app_language import AppLanguage
from galaius.account.caller import Caller
from galaius.account.holdings import AccountHoldings
from galaius.machine.peer.client import PeerClient, PeerError, PeerUnavailable
from galaius.machine.peer.words import pick, place
from galaius.machine.projects.workspace_copy import WorkspaceTransfers
from galaius.host.paths import UserPaths
from galaius.host.private_files import PRIVATE_FILES
from galaius_core import APPROVE_WORDS, CRITICALITIES, NEWS, WORDED_MAX, NOT_HIS, AgentRevisionRef, Criticality, CommunityKind, FileStory, HandedFile, OwnerQuestion, QuestionOption, QuestionRead, ResultFile, RunResult, SettledQuestion, spoken
from pydantic import BaseModel, ValidationError, WithJsonSchema

from galaius.agents import lending, messaging, registry as reg
from galaius.machine.peer import overflow
from galaius.agents import agent_queue
from galaius.agents.turns import call_title
from galaius.agents.turns import commands, handback
from galaius.agents.catalog import community as community_agents
from galaius.agents.catalog import relations
from galaius.agents.catalog.connection import CatalogConnectionError
from galaius.agents.catalog.community import CommunityAgent
from galaius.agents.conversations import ConversationAnswers, ConversationScope
from galaius.agents.gateway import own_chain
from galaius.agents.gateway.directors_thread import Ask, HardToUndo
from galaius.agents.providers import PROVIDERS, available_providers, provider_caveat_note, provider_for
from galaius.agents.run import load_policy, run_agent
from galaius.agents.spawn_line import Admission, Continued, Spawn, SpawnLine, StartNew
from galaius.media.files import NewsFiles
from galaius.media.page import page_problems, picks_by_hand, said_wrong, telling_run, without_context
from galaius.server.core import instrumented, mcp, offloaded, shown_sites

logger = logging.getLogger(__name__)

#: How long `agent_list` / `agent_events` may take before they answer « no answer, ask again » (`offloaded`): a list of
#: 5,000 runs reads in ~3 s on an idle computer.
AGENT_READ_SECONDS = 30.0


def _fmt(run: reg.AgentRun, waiting: str | None = None, *, quiet: bool = False) -> str:
    """One run's line; `waiting`: what `SpawnLine.waiting_said` says of it, in place of its last activity; `quiet`: that is left out."""
    bits = [f"[{run.status}]", run.run_id[:8], f"({run.provider})", run.name]
    if run.foreign:
        bits.append("— not started by galaius")
    if run.cost_usd is not None:
        bits.append(f"~${run.cost_usd:.4f}")
    # A community agent's own words are read quoted (`agent_events`), never in a list line.
    if said := waiting or ("" if quiet else run.last if run.community is None else "community agent: agent_events shows what it does"):
        bits.append(f"· {said}")
    return "  " + " ".join(bits)


def _peer(machine: str):
    """(client, the other PC named by `machine`) for a run placed on another of the person's PCs."""
    client = PeerClient()
    return client, pick(client.fleet(), machine)


def _kept_here() -> str | None:
    """The refusal of `machine` to an agent the person holds to one folder (`own_chain.kept_here`)."""
    return None if (why := own_chain.kept_here(messaging.asking_run())) is None else f"ERROR: {why}."


def _peer_said(action) -> str:
    try:
        return action()
    except (ValueError, PeerError, PeerUnavailable) as error:
        return f"ERROR: {error}"


def _peer_spawn(machine: str, project: str | None, task: str, agent: str | None, provider: str | None, model: str | None, permission_mode: str | None, cwd: str | None) -> str:
    def start() -> str:
        if project is None:
            raise ValueError("machine needs project: the project (name or id) the run works on there")
        if cwd is not None:
            raise ValueError("a run placed on another PC works in the project's folder there: leave out cwd (use project)")
        return "Started on another PC — run_id=" + place(PeerClient(), machine, project, task, role=agent, path=None, permission=permission_mode, provider=provider, model=model)
    return _peer_said(start)


def _peer_events(machine: str, run_id: str, limit: int) -> str:
    def read() -> str:
        client, pc = _peer(machine)
        items = client.events(pc.id, UUID(run_id)).events.items[-max(1, limit):]
        return "\n".join(f"  {item.kind:11} {item.text}" for item in items) or f"{run_id[:8]}: no events yet"
    return _peer_said(read)


def _peer_stop(machine: str, run_id: str) -> str:
    def stop() -> str:
        client, pc = _peer(machine)
        client.stop(pc.id, UUID(run_id))
        return f"Asked {pc.name} to stop {run_id[:8]}."
    return _peer_said(stop)


def _peer_send(machine: str, run_id: str, message: str, files: tuple[str, ...] = ()) -> str:
    def send() -> str:
        sender = messaging.sender_id()
        if files and reg.get_run(sender) is None:
            raise ValueError("only an agent run hands over files by key")
        held = []
        for key in dict.fromkeys(files):
            if not reg.RunFiles.holds(sender, key):
                raise ValueError(f"{key}: not a file this run holds")
            held.append(reg.RunFiles.entry(sender, key) or HandedFile(key=key, name=key, story=FileStory(maker=sender, at=time.time())))
        client, pc = _peer(machine)
        sent = client.message(pc.id, UUID(run_id), message, files=tuple(held))
        return f"Sent to {run_id[:8]} on {pc.name} (message {str(sent.message_id)[:8]})" + (f" with {len(held)} file(s): it opens them with open_file." if held else ".")
    return _peer_said(send)



@mcp.tool(category="agents")
@instrumented
async def agent_spawn(
    task: str,
    provider: str | None = None,
    agent: str | None = None,
    name: str | None = None,
    model: str | None = None,
    cwd: str | None = None,
    permission_mode: str | None = None,
    profile: str | None = None,
    image_paths: list[str] | None = None,
    agent_ref: AgentRevisionRef | None = None,
    delegate: str | None = None,
    session_id: str | None = None,
    denied_tools: list[str] | None = None,
    fresh: bool = False,
    continues: str | None = None,
    for_run: str | None = None,
    helper: bool = False,
    community: str | None = None,
    read: list[str] | None = None,
    machine: str | None = None,
    project: str | None = None,
    ask: str | None = None,
    concerns: list[str] | None = None,
    hard_to_undo: HardToUndo | None = None,
    title: str | None = None,
) -> str:
    """Start an agent to work alongside you and return its run id immediately. The role's relation to yours (its
    `relations`: who may call it, how many of its runs answer) decides: `1-N` (most roles) hands the task
    to an idle run of the role in this conversation, whose context is not too full, as its next turn, and starts another
    beside one at work; a check does so only for work it has read (a first look is another run's); `N-1` (a role keeping
    one run, the deployer) hands the task to its run on this PC / of this project, queued
    behind its turn while it works, and refuses a second beside a live one; `N-N` hands it to a run of the role in
    this conversation, at work or not. The answer names the run that took it, or why a new one started. `max_live` caps how many you run at once. A role whose relations do not name yours is refused.

    Runs as its own process on this machine, using the vendor CLI's own login — you never handle
    a credential. Given galaius as an MCP server, so it can call these same tools: it can spawn
    agents of its own, including from a DIFFERENT provider than yours.

    Returns as soon as the agent is alive, not when it finishes — use agent_list / agent_events
    to watch it, agent_stop to end it.

    profile: one of the OPERATOR's own named profiles (GALAIUS_PROFILE_* in ~/.galaius/config.env)
        deciding what this agent runs on — e.g. a local Ollama model for a cheap critic while a
        reviewer stays on a frontier one. A profile resolves to a fixed, allow-listed set of
        variables; you cannot pass an environment, and an unknown name is refused rather than
        silently ignored.

    session_id: owning caller conversation, shared by spawn and list. Omit only when a
        recorded parent or GALAIUS_SESSION_ID provides it. No cwd or MCP transport inference.
    task: what the agent should do — write it as a complete brief; the agent cannot ask you.
    title: what this call is for, as the person reads it beside the agent called: 6 words at most, in the language of the person's app
        (your card's « App language »), no path, id or code. Always give it; one that breaks this is refused with what to change. The agent
        reads the task, never the title. A run taking over from another (continues) with none keeps that run's.
    provider: which CLI to run ("claude", "codex"). Omit it to rank the role's criterion across
        every installed, switched-on CLI and start the first candidate this machine can run;
        naming one restricts the ranked list to it and never falls through to another.
    agent: a definition the CLI resolves itself — Claude Code reads ~/.claude/agents/<name>.md —
        so the run IS that agent (e.g. "code-reviewer"), with its own system prompt and tools.
        The run is named after it, which is what makes a team readable at a glance.
    name: a short role label for the supervisor view. Defaults to the agent definition, then to
        the provider — so several runs are not all just called "claude".
    model: does not override a configured role policy. Edit the rule in the agent UI instead.
        A named agent and a satisfiable role criterion are required; no silent model fallback.
    cwd: directory to work in; defaults to galaius's own working directory.
    machine: start it on another of the person's PCs instead: its name, its id, or "auto" (the other PC with the most free places). It runs there
        in `project`'s folder (a project that PC already holds), as `agent`, isolated in that PC's fence (a PC that cannot build one takes a run only
        when its owner allowed it), on the model its rule picks there (so no provider, model or
        cwd), at most workspace_write. An identical start repeated within ten minutes returns the run it placed (a retry never places two); message and stop calls are never merged. Returns its run_id and PC; follow it with agent_events(run_id, machine=...) and talk to it with
        agent_send(run_id, message, machine=...). Refused with the reason when the PC is off, takes no run from other PCs, holds no such project
        or is full.
    project: with `machine`, the project (name or id) the run works on there.
    ask: for the agent heading a conversation, giving a director work on a project: what is asked, in one plain sentence in the language of the
        person's app. It stands in the thread that project's directors share, where he reads it.
    concerns: with ask, the role of each other director in whose subject this work sets or changes something (your card says what each answers for): each is
        asked its word as the work starts, and it reaches the director who has it as a message. Ordinary work has none: leave it out.
    hard_to_undo: with concerns, only when the work itself spends money ("money"), publishes or sends something outside ("public"), deletes for
        good ("deletion") or changes a client's own file ("client_file"): that director then starts nobody before the others have spoken and
        it said what it decided. A draft, a proposal, a page not published yet can be taken back: leave it out, the work starts at once. It is an order of work and
        gives no permission: whatever needs the person's yes still needs it.
    permission_mode: shared intent describing how much the agent may do on its own. galaius
        translates it into each provider's CLI vocabulary; an intent with no exact provider
        equivalent uses the provider's safest useful mapping. Omit to leave the CLI's own
        configured default alone. Modes that act WITHOUT ASKING cannot be set from here — a person
        chooses those for themselves, from the CLI or the panel.
    image_paths: optional absolute paths to existing PNG, JPEG, or WebP files to attach to the
        initial prompt. The provider must support native image attachments and the resolved model
        must meet cap.vlm; paths are bounded and validated before spawn.
    agent_ref: exact server agent identity and revision. Both prompt and model policy come from
        this revision, never the current head. Conflicts with a parent's capability pin fail.
    delegate: name of a delegate capability. Its exact agent reference is resolved from the parent
        run's recorded revision when that revision declares the name, else from the catalog's own
        declaration of it — so a run whose revision carries no delegates (only a lead's does) still
        commissions one. Named-role delegation also honours parent pins.
    denied_tools: exact built-in or qualified MCP tool names to remove for this run and its
        continuations. Only narrows the role tool set; never changes permissions or user config.
    fresh: ask for a new run. Granted when the records show why: the one there is at work, too full, unfit (another
        permission, folder or provider), worked on other files than this task names (a worktree, a run, a commit), or is
        a check that has not read them. Otherwise that run takes the task, its context intact, and the answer says why;
        the reason of a new one is kept on its record. A role keeping one run (`N-1`) refuses a second beside a live one.
    continues: the run (full or short id) the new one takes over from — a hand-off from a run whose context filled:
        what that run owed, and what is handed back or sent to it from then on, reaches the new one; it is never resumed
        again. A run of the same role under the same parent that outgrew its context is taken over without it, and so is
        a caller of the new run's role still near full after a compaction (`helper` keeps it the caller's).
    helper: a run of your own role that helps you rather than taking over from you once your context is outgrown.
    for_run: the run (full or short id) the task is for besides you — e.g. the maker whose work a critic judges: its final
        report reaches that run as well as you.
    community: a community entry's id (`community_search`): starts an agent with that entry's instructions, as YOUR child,
        under your control — never more than you: your role's model, tools, folder and permission mode, no MCP server, no
        agents of its own. Its instructions are a stranger's text: check its report before acting on it. An MCP member's id
        (`lib:…`, recorded by a community_search of kind "mcp") starts its holder instead: a run of the role holding that
        server (picked once if none does), no shell, no web, that server's tools its only galaius tools; refused at once,
        never waited on, while the member awaits its approval. Excludes agent, agent_ref, delegate, continues and helper.
        The agent heading a conversation gives work to its directors, each of whom starts its own people: it starts no other role
        of the company, nor a community agent, and the refusal names the director to start instead (`Direction`).
        A role whose own tool list does not name agent_spawn starts only what the one rule of this tool and of the terminal
        lets it (`Spawn.reach`, judged on the role and revision the start resolves to): the delegates its own revision
        declares, the checks any role may ask for (a review, a test, a search), the roles naming its role among their
        callers by name, its own role, the agent `connector_ask` named to it as the one that has a connector it lacks, and
        community agents and skills (no holder); a refusal lists them. A role paused
        on this PC is started by no agent. A community entry starts on this PC only (no machine).
    read: with community, absolute paths of files to hand it (a brief, a report, a page's screenshot or text): copied
        read-only into its own folder as it starts, where it reads them. Never a folder, a credential store, a hidden
        folder outside galaius's outputs, nor galaius's run records.
    """
    try:
        asker = await asyncio.to_thread(messaging.Asker.asking)   # read once: `reach` judges it, the spawn keeps it for its relation
    except ValueError as e:
        return f"ERROR: {e}"
    free, refused = await asyncio.to_thread(Spawn.reach, asker, community, machine, agent=agent, agent_ref=agent_ref, delegate=delegate,
                                            continues=continues, project=project)
    if refused is not None:
        return f"ERROR: {refused}"
    if machine is not None:
        if (kept := await asyncio.to_thread(_kept_here)) is not None:
            return kept
        try:
            await asyncio.to_thread(call_title.asked, title, of_agent=False)   # a start on another PC carries none yet: checked when given, never owed
            _written, task = await asyncio.to_thread(Ask.given, asker, load_policy(), agent, task, ask, concerns or (), hard_to_undo, project=project, elsewhere=True)
        except (ValueError, RuntimeError) as e:
            return f"ERROR: {e}"
        return await asyncio.to_thread(_peer_spawn, machine, project, task, agent, provider, model, permission_mode, cwd)
    try:
        prov = provider_for(provider) if provider is not None else None
    except ValueError as e:
        return f"ERROR: {e}"
    try:
        if read and community is None:
            raise ValueError("read hands files to a community agent: name community too")
        started_from = (await asyncio.to_thread(CommunityAgent.read, community, task)).handing(read or ()) if community is not None else None
    except (ValueError, OSError, RuntimeError) as e:
        return f"ERROR: community entry {community!r} cannot start: {e}"
    if started_from is not None and (refused := await asyncio.to_thread(Spawn.entry_refusal, asker, community, started_from, free)) is not None:
        return f"ERROR: community entry {community!r} {refused}"
    # No provider named: the launcher ranks the role's criterion across every installed,
    # switched-on CLI and starts the first candidate this machine can run. The checks below
    # then hold for the set, not one binary.
    candidates = [prov] if prov is not None else list(PROVIDERS.values())
    if prov is not None and not prov.available():
        installed = ", ".join(p.name for p in available_providers()) or "none"
        return (f"ERROR: the {provider!r} CLI is not installed on this machine "
                f"(installed providers: {installed}). galaius drives the vendor's own binary, "
                f"so it has to be present and signed in.")
    if agent is not None and agent_ref is None and delegate is None and not any(
        p.valid_definition(agent) for p in candidates
    ):
        # At the edge: this value becomes a filesystem path, recorded on the run, offered by the
        # panel as a clickable "system prompt" link.
        known = ", ".join(sorted({name for p in candidates for name in p.agent_definitions()})) or "none"
        return (f"ERROR: No agent definition {agent!r} in {provider or 'the registered providers'}. "
                f"Available definitions: {known}.")
    # A tool caller is a MODEL, and a model's context routinely holds text it didn't write — a
    # fetched page, a file, an issue body — so this parameter is reachable by indirect injection.
    # An unrestricted mode reached that way stands up an agent that acts without asking, nobody
    # watching, nothing on screen before it runs. Refused HERE, not deeper: CLI and panel picker
    # still offer the full set, since a person choosing it for themselves is the point of the
    # control — widening your own privileges is not.
    unrestricted = {m.id for p in candidates for m in p.permission_modes() if m.unrestricted}
    if permission_mode in unrestricted:
        allowed = ", ".join(sorted({m.id for p in candidates for m in p.permission_modes() if not m.unrestricted}))
        return (f"ERROR: {permission_mode!r} lets an agent act without asking, and cannot be set "
                f"from a tool call. Choose one of: {allowed}. To run an agent unrestricted, start "
                f"it yourself — `galaius agents spawn ... --permission-mode {permission_mode}` — "
                "so the choice has a person behind it.")
    try:
        continues, for_run = Spawn.named_run("continues", continues), Spawn.named_run("for_run", for_run)
    except ValueError as e:
        return f"ERROR: {e}."
    label = name or agent or (prov.name if prov else "agent")
    try:
        with reg.session_context(session_id) as owner:
            spawn = await asyncio.to_thread(   # its ask is written on the server
                Spawn.asked, task=task, cwd=cwd or str(Caller.current().cwd), provider=provider, agent=agent, name=name, model=model,
                permission_mode=permission_mode, profile=profile, agent_ref=agent_ref, delegate=delegate,
                image_paths=tuple(Path(path) for path in (image_paths or ())), denied_tools=tuple(denied_tools or ()),
                session_id=owner, continues=continues, for_run=for_run, helper=helper, community=started_from, fresh=fresh, asker=asker,
                ask=ask, concerns=concerns or (), hard_to_undo=hard_to_undo, project=project, title=(title or "").strip(),   # none: the call goes on, told so (`next_time`)
            )
            if (refused := spawn.naming_refusal()) is not None:
                return f"ERROR: {refused}."
            untitled = "" if spawn.title or asker.kind not in ("run", "session") else f"\n{await asyncio.to_thread(call_title.next_time)}"
            handover = await asyncio.to_thread(spawn.hand_over)
            if isinstance(handover, Continued):
                return f"{handover.sentence()}{await asyncio.to_thread(spawn.left_out, handover.run.run_id)}{untitled}"
            line = SpawnLine.here()
            spawn = spawn.model_copy(update={"beside": handover.why})
            admission = line.enter(spawn)
            said = ""
            if admission.ahead is not None:   # held here: another PC with a free place may take it (`overflow`)
                taken, why = await asyncio.to_thread(overflow.take, line, admission, spawn)
                if isinstance(taken, overflow.Placed):
                    return f"Started [{label}] — run_id={taken.run_id or 'not known yet'}. {taken.sentence()}"
                said, admission = (f" {why}." if why else ""), taken
            if admission.ahead is not None:
                return (f"Queued [{label}]{said} — run_id={admission.run_id}, {admission.sentence()}.{handover.note()}\n"
                        f"It starts by itself once a place frees; agent_events(run_id=\"{admission.run_id}\") says where it stands, "
                        f"agent_stop takes it out of the line.{await asyncio.to_thread(spawn.left_out, admission.run_id, started=False)}{untitled}")
            predecessor = await asyncio.to_thread(spawn.taking_over)
            launched = await line.launch(admission, spawn, run_agent)
            if isinstance(launched, Admission):   # held at launch: it waits in line, said why
                return (f"Queued [{label}] — run_id={launched.run_id}, {launched.sentence()}.{handover.note()}\n"
                        f"It starts by itself once that clears; agent_events(run_id=\"{launched.run_id}\") says where it stands, "
                        f"agent_stop takes it out of the line.{await asyncio.to_thread(spawn.left_out, launched.run_id, started=False)}{untitled}")
            handle = launched
            takeover = await asyncio.to_thread(spawn.takeover_sentence, predecessor, handle.run_id)
            takeover = f"{takeover}\n" if takeover else ""
    except ValueError as e:  # an unknown permission mode, or a spawn leaving its caller's tree (`Spawn.asked`)
        return f"ERROR: {e}"
    except (OSError, RuntimeError) as e:
        return f"ERROR: could not start the {provider or 'ranked'} agent — {e}"
    # The recorded run names the CLI that actually started; a ranked launch may have walked
    # past candidates, and the record carries which ones and why.
    started = reg.get_run(handle.run_id)
    ran = provider_for(started.provider) if started is not None else prov
    skipped = ", ".join(
        f"{s.candidate.provider}/{s.candidate.model} ({s.message or s.reason})"
        for s in (started.skipped if started else ())
    )
    walked = f"\nSkipped before starting: {skipped}" if skipped else ""
    caveat_note = provider_caveat_note(ran) if ran is not None else ""
    caveat = f"\nNOTE: the {ran.name} adapter{caveat_note}" if caveat_note else ""
    if started is not None and started.community is not None:
        caveat += f"\n{started.community.started()}"
    return (f"Started [{name or agent or (ran.name if ran else 'agent')}] ({ran.name if ran else 'ranked'}) — run_id={handle.run_id}\n"
            f"Session: {owner or 'unknown; pass session_id to make future launches discoverable in this conversation'}\n"
            f"Task: {' '.join(task.split())[:180]}\n"
            f"Launch policy: model={getattr(handle, 'model', None)}; "
            f"reasoning={getattr(handle, 'reasoning', None)}; "
            f"criterion={getattr(handle, 'criterion', None)}{walked}{handover.note()}\n"
            f"{takeover}"
            f"Watch it with agent_list, or agent_events(run_id=\"{handle.run_id}\").{caveat}{await asyncio.to_thread(spawn.left_out, handle.run_id)}{untitled}")


@mcp.tool(category="agents")
@instrumented
@offloaded
def request_tool(tool: str, why: str, site: str | None = None) -> str:
    """Ask the agent that started you for a tool you lack — for a community agent, the one Galaius tool it holds.

    Decided by Galaius at once, from what that agent holds, never from your words: "browser" lends you a browser of
    your own, fresh and signed out, on one site a page of that agent shows now (`site`), to read and click for 30
    minutes (navigate, get_page_state, get_interactive_elements, screenshot, run_actions). Anything else — a sign-in, a
    credential, another tool — is never lent and never asked of the person by you: finish without it and say in your report
    what you lacked and for which step; the agent that started you decides.

    tool: "browser".
    why: one line, what you need it for (shown to the agent that started you).
    site: with "browser", the address of the site (http(s)://host:port).
    """
    return lending.request(messaging.asking_run(), tool, why, site, shown_sites, load_policy().tools_for)


@mcp.tool(category="agents", read_only=True)
@instrumented
@offloaded
def community_search(need: str, kind: CommunityKind | None = None, subtasks: list[str] | None = None) -> str:
    """Search the community library — agents, skills, prompts, MCP servers and pipelines published by people, imported
    from public repositories under their licence, or found by searching GitHub, npm and the MCP registry — for one made
    for `need` (a few words naming the domain: « reverse engineer a binary », « write release notes »). Search before
    starting work in a domain, and again for each sub-domain a plan adds. Lists the best matches (id, kind, title, what it
    is for, author, stars or downloads, last update, licence, source); a listed one is shown by link only. An MCP server also
    shows what it starts from (package, version), the hosts it would reach, what it asks of its user, whether its registry vouches
    for its publisher, and whether Galaius could start it. A search of kind "mcp" (or a repository's link) records its first servers
    that can be started or reached as the company's members, each waiting for the person's approval on the members page (never ask
    him yourself); an approved one is asked through its holder: agent_spawn(community=<member id>, task=...), never attached to
    your own run. Start an agent or skill with agent_spawn(community=<id>, task=...): it runs as your child, under your control.

    need: what you want done, in a few words; entries holding more of them rank first. A link to a public GitHub repository
    (alone) reads its `.mcp.json`, `package.json` and README for the MCP servers they describe, as data.
    kind: "agent", "skill", "prompt", "mcp" or "pipeline" only; every kind when omitted.
    subtasks: `need` split into 3-5 sub-tasks, the central one first, written BEFORE you read any entry; omitted: a judge
    splits it. Each agent and skill is judged on them (fit: sub-tasks its text covers, quoted; quality of 6; size; stars)
    by two model families other than Claude and ordered by it; one below threshold is refused, at agent_spawn too (the
    fit judged again on its task).
    """
    try:
        return CommunityAgent.search(need, kind, subtasks or ())
    except (OSError, RuntimeError, ValueError) as e:
        return f"ERROR: the community library could not be read: {e}"


@mcp.tool(category="agents", read_only=True)
@instrumented
@offloaded(within=AGENT_READ_SECONDS)
def agent_list(include_foreign: bool = False, session_id: str | None = None, all_sessions: bool = False) -> str:
    """Launched runs owned by this conversation, including nested children; not the agent roster.

    Pass session_id used at spawn, or inherit the recorded parent / GALAIUS_SESSION_ID.
    Missing identity requires an explicit choice; it never lists unrelated sessions.
    all_sessions=True opts into machine-wide history, including unassigned old records.
    include_foreign=True only adds discovered editor sessions when all_sessions=True.

    API-equivalent cost is an estimate, not proof of billed spend. Charge path and account impact
    are unknown here: subscription usage may be included, limited, credited, or separately charged.
    """
    try:
        runs = reg.session_runs(session_id=session_id, all_sessions=all_sessions, include_foreign=include_foreign)
    except ValueError as error:
        return f"ERROR: {error}"
    scope = "All sessions (including unknown owners)" if all_sessions else f"Session {reg.resolve_session_id(session_id)}"
    line = SpawnLine.here()
    queued = [f"[{'failed' if place.state == 'failed' else 'queued'}] {place.run_id[:8]} {place.label()}  {said}"
              for place, said in line.session(None if all_sessions else reg.resolve_session_id(session_id))]
    if not runs and not queued:
        installed = ", ".join(p.name for p in available_providers()) or "none installed"
        return f"{scope}: No agent runs. Providers available here: {installed}."
    waiting = line.waiting_said()
    unread = own_chain.unread(messaging.asking_run(), (r.run_id for r in runs))
    lines = [_fmt(r, waiting.get(r.run_id), quiet=r.run_id in unread) for r in runs]
    live = sum(1 for r in runs if r.status == "running")
    total = sum(r.cost_usd or 0 for r in runs)
    tree = [f"  {r.run_id[:8]} ← spawned by {r.parent_run_id[:8]}"
            for r in runs if r.parent_run_id]
    out = [f"{scope}: {len(runs)} agent run(s), {live} running, ~${total:.4f} API-equivalent:", *lines]
    if queued:
        out += ["", "Not started (waiting for a place on this computer):", *queued]
    if tree:
        out += ["", "Team tree:", *tree]
    return "\n".join(out)


def _fenced_team() -> tuple[str, frozenset[str]] | None:
    """When the asking agent is fenced (`ConversationScope.held`): what holds it and its team's run ids, the only runs
    it may read or stop; None when it is not. Raises PermissionError as `ConversationScope.asking` does."""
    asking = ConversationScope.asking(Caller.environ())
    if asking is None or (held := ConversationScope.held(asking)) is None:
        return None
    return held, frozenset(run.run_id for run in reg.trees(frozenset({asking.root_run_id or asking.run_id})))


@mcp.tool(category="agents")
@instrumented
@offloaded(within=AGENT_READ_SECONDS)
def agent_events(run_id: str, limit: int = 20, machine: str | None = None) -> str:
    """What an agent has actually been doing — its most recent events, oldest first. `machine`: a run you placed on another of the person's PCs (agent_spawn(machine=...))."""
    if machine is not None:
        if (kept := _kept_here()) is not None:
            return kept
        return _peer_events(machine, run_id, limit)
    resolved = reg.resolve_run_id(run_id) or run_id
    try:
        fenced = _fenced_team()
    except PermissionError as error:
        return f"ERROR: {error}"
    if fenced is not None and resolved not in (team := fenced[1]):
        waiting = SpawnLine.here().describe(run_id, within=team)  # its own child, not started yet
        return f"{run_id[:8]}: {waiting}" if waiting is not None else f"ERROR: {fenced[0]} reads only its own team's runs."
    if (run := reg.get_run(resolved)) is not None and AccountHoldings().others(run.session_id):
        return f"ERROR: no agent run {run_id!r}. Use agent_list to see the run ids."
    if own_chain.unread(messaging.asking_run(), (resolved,)):
        return f"ERROR: {own_chain.ELSEWHERE}."
    events = reg.read_events(resolved)
    if not events:
        if (waiting := SpawnLine.here().describe(run_id)) is not None:
            return f"{run_id[:8]}: {waiting}"
        if reg.get_run(resolved) is None:
            return f"ERROR: no agent run {run_id!r}. Use agent_list to see the run ids."
        return f"{run_id[:8]}: no events yet (it may still be starting)."
    shown = events[-max(1, limit):]
    lines = community_agents.shown(reg.get_run(resolved), "\n".join(f"  {e.kind}: {e.summary(viewer=resolved)}" for e in shown))
    return f"{lines}\n\n{report}" if (report := handback.read_inline(resolved, shown)) else lines


@mcp.tool(category="agents")
@instrumented
@offloaded
def agent_stop(run_id: str, machine: str | None = None) -> str:
    """Stop a running agent (and the tool processes it spawned), or take one not started yet out of the line. `machine`: a run you placed on another of the person's PCs."""
    if machine is not None:
        return _peer_stop(machine, run_id)
    if reg.stop(run_id, by=reg.caller_stop_actor(Caller.environ())):
        return f"Stopped {run_id[:8]}."
    try:
        fenced = _fenced_team()
    except PermissionError as error:
        return f"ERROR: {error}"
    if reg.resolve_run_id(run_id) is None and (cancelled := SpawnLine.here().cancel(run_id, within=fenced[1] if fenced else None)) is not None:
        return f"Taken out of the line: {cancelled[:8]} never started."
    return f"ERROR: no agent run {run_id!r}. Use agent_list to see the run ids."


@mcp.tool(category="agents", read_only=True)
@instrumented
@offloaded
def agent_providers() -> str:
    """Which agent CLIs can be spawned here, and which named agents each can resolve.

    The definitions matter as much as the providers: `agent_spawn(agent=...)` runs one of them
    with its own system prompt and tools, and a caller — usually an agent, which cannot ask a
    follow-up question — has no other way to learn the names.
    """
    lines = []
    for p in PROVIDERS.values():
        state = "available" if p.available() else f"not installed (no {p.binary!r} on PATH)"
        lines.append(f"  {p.name}: {state}{provider_caveat_note(p)}")
        lines.append(
            f"    image attachments: {'supported' if p.image_attachment_support() else 'unsupported'}"
        )
        if definitions := p.agent_definitions():
            lines.append(f"    agents: {', '.join(definitions)}")
    return "Agent providers:\n" + "\n".join(lines)


def _deliver(run_id: str, message: str, fyi: bool, files: tuple[str, ...] = (), ask: str | None = None, concerns: tuple[str, ...] = (),
             hard_to_undo: HardToUndo | None = None, title: str | None = None) -> "tuple[messaging.Delivery, str | None] | str | own_chain.Route":
    """`agent_send`'s delivery (records and a dispatcher process): the delivery and what its turn waits for, or the refusal. A route: its
    caller, held to one folder, has no conversation of its own with that agent yet, and this ask opens it. `title`: the message gives
    new work, called that on the record of the run that takes it (`reg.call_titled`)."""
    try:
        title = commands.new_work_title(title, fyi=fyi)
    except ValueError as error:
        return f"ERROR: {error}"
    word = uuid.uuid4().hex if title else None
    if reg.resolve_run_id(run_id) is None and (waiting := SpawnLine.here().describe(run_id)) is not None:
        return f"ERROR: {run_id[:8]} has not started ({waiting}); send once it runs."
    # A tool is never the person: no override of the project rule here (`galaius agents send --cross-project`).
    if (refused := messaging.send_refusal(run_id)) is not None:
        return f"ERROR: {refused}"
    target = reg.resolve_run_id(run_id)
    if target is not None and (away := own_chain.route(messaging.asking_run(), relations.live(target))) is not None:
        if away.to is None and away.role is not None and not fyi and not files:
            return away
        if away.to is None:
            return f"ERROR: you are held to one folder, and {run_id[:8]} works for others too: send it your ask alone first, which opens a conversation of your own with it."
        run_id = away.to
    # Shared with `galaius agents send`, so both surfaces use one routing and policy lifecycle.
    try:
        delivery = commands.given_message(run_id, message, ask, concerns, hard_to_undo, lambda said: messaging.deliver_message(run_id, said, message_id=word, turn=agent_queue.MessageTurn(fyi=fyi, files=files)))
    except ValueError as error:
        return f"ERROR: {error}"
    if word is not None and delivery.state != "error":
        reg.call_titled(delivery.run_id, title, word)
    return delivery, SpawnLine.here().waits(delivery.run_id) if delivery.state == "queued" else None


@mcp.tool(category="agents")
@instrumented
async def agent_send(run_id: str, message: str, wait: bool = False, fyi: bool = False, machine: str | None = None,
                     files: list[str] | None = None, ask: str | None = None, concerns: list[str] | None = None, hard_to_undo: HardToUndo | None = None,
                     title: str | None = None) -> str:
    """Send a message to another agent — it answers with its full context intact.

    Delivery resumes the recipient's own session rather than handing it a cold summary, so it
    remembers everything it already did and its reply lands in the same transcript — what makes
    the exchange readable afterwards, and what a sequence view draws its arrows from.

    Use it to ask a teammate for something, or answer one. The exchange is recorded on BOTH
    sides, so either agent's history shows it.

    run_id: the agent to address (agent_list shows the ids).
    message: what to say — write it as a complete request; it cannot ask you a follow-up.
    wait: block until it has replied, instead of returning as soon as the message is delivered. Not read within a minute (its turn waits for a
        place, memory or a usage limit), or not answered within 25: you are told so and why, and its answer comes to you by itself.
    fyi: a one-way note (a report, an ack, a heads-up): it reads it, and its turns never report back to you for it.
    title: only when the message gives it new work: what that work is, as the person reads it beside that agent, exactly as with agent_spawn
        (6 words at most, in the language of the person's app, no path, id or code). Leave it out for a precision, an answer or a note.
    files: the keys of kept files to hand it (up to 10; keys you made with create_file / keep_file or were handed, never paths: keep_file
        a file first). Each is kept for it as it is now — whatever you do to your copy later — with who made it and from what, and it writes one into
        its own folder with open_file, on this PC or (machine=...) on another of the person's PCs, where its bytes cross once and count against
        that PC's hourly link limit. Handing a file never lets it read yours.
    ask, concerns, hard_to_undo: new work the agent heading a conversation gives a director this way, exactly as with agent_spawn: one sentence for the thread the
        project's directors share, and each other director in whose subject it sets or changes something. concerns alone: directors you had not named are asked their word on the work this one already
        has. Leave them out for a precision or an answer.
    machine: the run is on another of the person's PCs (one you placed there with agent_spawn(machine=...)): its PC name or id. The message reaches it
        under a header saying it comes from another agent, never as the person's word. A run placed on a PC cannot write back to the one that placed it:
        the placing agent reads its events.
    """
    if machine is not None:
        if (kept := await asyncio.to_thread(_kept_here)) is not None:
            return kept
        if ask or concerns or hard_to_undo:
            return "ERROR: new work for a director on another PC goes by agent_spawn(machine=..., agent=..., ask=...), never by a message"
        return await asyncio.to_thread(_peer_send, machine, run_id, message, tuple(files or ()))
    try:
        with reg.lock_patience(messaging.AGENT_PATIENCE):
            sent = await asyncio.to_thread(_deliver, run_id, message, fyi, tuple(files or ()), ask, tuple(concerns or ()), hard_to_undo, title)
    except reg.RecordBusy as busy:
        return f"ERROR: not sent: {busy}; send it again."
    if isinstance(sent, own_chain.Route):
        opened = await agent_spawn(task=message, agent=sent.role, ask=ask, concerns=concerns, hard_to_undo=hard_to_undo, title=title)
        return opened if opened.startswith("ERROR") else f"{run_id[:8]} works for others too, and you are held to one folder: a conversation of your own with {sent.role} takes your ask.\n{opened}"
    if isinstance(sent, str):
        return sent
    delivery, waiting = sent
    said = f"{delivery.text} Its turn: {waiting}" if waiting else delivery.text
    if delivery.state == "error" or not wait:
        return said
    reply = await messaging.wait_for_reply(delivery)
    if delivery.state == "replied" and (answered := await asyncio.to_thread(reg.get_run, delivery.run_id)) is not None:
        await asyncio.to_thread(handback.collected, messaging.sender_id(), [handback.Report.of(answered)])
    return f"{said}\n{reply}" if waiting else reply


def _read_cold(run_id: str, posted: OwnerQuestion) -> str | None:
    """Why he could not answer `posted`, read cold by the platform's small model beside what this conversation already put to
    him; None when he can. A reader out of reach, or slow, refuses nothing: the checks code makes stand alone."""
    put = [each for _holder, each in reg.questions_put(run_id)][-10:]
    try:
        verdict = ServerWorkspace.configured().read_question(
            QuestionRead(question=posted, earlier=tuple(each.question if isinstance(each, SettledQuestion) else each for each in put)))
    except (CatalogConnectionError, httpx.HTTPError, OSError, ValueError) as error:
        logger.info("question %s was not read cold: %s", posted.short, type(error).__name__)
        return None
    match verdict.fault:
        case None:
            return None
        case "same":
            return reg.already_put(put[verdict.same]) if verdict.same is not None and verdict.same < len(put) else None
        case "not_his":   # its reason says who decides instead, when the reader names one (a review of ours: the coordinator)
            return f"{NOT_HIS} ({verdict.why})" if verdict.why else NOT_HIS
        case _:
            return f"read cold, he would not understand it: {verdict.why}. Write it again for someone who knows nothing of your work"


#: What a card without an answer means, said to every asker (the tool's text and its reply).
UNANSWERED = ("A card he does not answer decides nothing, its act stays not done: never run the recommended option on his files, mail, "
              "money, accounts, prod or anything public.")


class AskedOption(BaseModel):
    """One answer as its agent gives it: a `QuestionOption`, its picture still a path. `ask_owner` says what each is."""

    #: Left out for an approval, whose two answers have words of their own (`APPROVE_WORDS`).
    label: str = ""
    consequence: str
    #: None: refused by `OwnerQuestion.unclear`, unless he only picks a picture.
    cost: str | None = None
    picture: str | None = None


#: Why a question may reach him: a critical act, or what he likes, which nobody else can say.
Reason = Criticality | Literal["taste"]
#: What a question asks of him, in its tool's schema; any text reaches the tool, which refuses in its own words.
ASKED_KINDS = ("one", "several", "approve")
AskedKind = Annotated[str, WithJsonSchema({"type": "string", "enum": list(ASKED_KINDS), "title": "Kind", "default": "", "description": "Required as soon as the question shows a picture."})]


def _approval(options: list[AskedOption], language: str) -> list[AskedOption]:
    """The two answers of an approval: accepting it, whose effect and cost its agent says, and having it changed. ValueError: it says another number."""
    if len(options) != 1:
        raise ValueError("options: an approval takes one, what accepting it does for him and costs him: his card adds « change it » itself")
    accepts, changes, says = APPROVE_WORDS[language]
    return [options[0].model_copy(update={"label": accepts, "picture": None}), AskedOption(label=changes, consequence=says, cost="rien" if language == "fr" else "nothing")]


def _put(read: NewsFiles, options: list[AskedOption], criticality: Reason, **said: object) -> OwnerQuestion:
    """The question as its card shows it, each answer's picture one of the files `read`."""
    answers = tuple(QuestionOption(label=option.label, consequence=option.consequence, cost=option.cost or ("rien" if option.picture else None), picture=read.keys[option.picture] if option.picture else None) for option in options)
    taste = criticality == "taste"
    return OwnerQuestion(**said, options=answers[:WORDED_MAX], more_options=answers[WORDED_MAX:], criticality="public" if taste else criticality, his_taste=taste, files=read.files)


def _ask(subject: str, question: str, options: list[AskedOption], recommended: int, criticality: Reason, reason: str, explanation: str | None = None,
         link: str | None = None, files: tuple[str, ...] = (), kind: str = "") -> str:
    """`ask_owner`'s posting (a record write): what the asking agent reads back, a refusal included. The asker is the run
    whose process scope the caller lives in (`messaging.asking_run`): no environment variable it could clear moves it."""
    if (no_one := messaging.no_one()) is not None:
        return f"ERROR: {no_one}"
    if (run_id := messaging.asking_run()) is None:
        return "ERROR: this is the owner's own conversation: he reads you here, ask him in your answer."
    drawn = tuple(option.picture for option in options if option.picture)
    files = tuple(dict.fromkeys((*drawn, *files)))
    problems = (*page_problems(link, files, "question"),
                *without_context(explanation, " ".join([subject, question, *(f"{option.label} {option.consequence}" for option in options)]), link, files))
    his = relations.his_language(run_id)
    if kind and kind not in ASKED_KINDS:
        problems += (f"kind: {', '.join(ASKED_KINDS)}; what he only looks at is told (tell_owner)",)
    elif kind == "approve":
        try:
            options, recommended = _approval(options, spoken(f"{question} {reason} {explanation or ''}") or his or "fr"), 0
        except ValueError as refused:
            problems += (str(refused),)
    try:
        with NewsFiles.read(run_id, () if problems else files) as read:
            posted = _put(read, options if not problems else [option.model_copy(update={"picture": None}) for option in options][:WORDED_MAX], criticality, subject=subject,
                          question=question, recommended=recommended, reason=reason, explanation=explanation, link=link,
                          kind=None if problems else kind or (None if any(file.is_picture for file in read.files) else "one"))
            problems = (*posted.unclear(), *problems)
            if his is not None and posted.language is not None and posted.language != his:
                problems += (f"language: he writes to you in {'French' if his == 'fr' else 'English'}, the whole card is in it",)
            if not problems:
                reg.may_ask(run_id, posted)   # what code can refuse, before a model reads it
                if fault := _read_cold(run_id, posted):
                    return f"ERROR: not asked: {fault}."
                read.keep()
                read.send()
                reg.ask_owner(run_id, posted)
    except ValidationError as error:
        problems = (*(f"{'.'.join(map(str, problem['loc'])) or 'question'}: {problem['msg']}" for problem in error.errors()), *problems)
    except (reg.QuestionRefused, ValueError, OSError) as refused:
        return f"ERROR: not asked: {refused}."
    if problems:
        said = "; ".join(problems)
        if NOT_HIS in said:
            return f"ERROR: not asked: {said}."
        return (f"ERROR: not asked: {said}. He must understand it cold, from his phone: name the thing it acts on, what each answer does "
                f"for him and what it costs, in plain words, no internal ids. Only these reasons reach him: {', '.join(CRITICALITIES)}, taste; "
                "anything else you decide yourself: take the reversible, conventional option, say it in one line, keep working.")
    return (f"Asked the owner: question {posted.short}, a card in his conversation with your options and a notification on his "
            "devices. Do not wait for it: keep working on everything that does not depend on it, and end your turn when that is "
            f"done. His answer arrives later as a message from him opening « [question {posted.short}] »; act on it then. The option or options he picked are his choice, « none of them » refuses them all; his own words, alone or beside a pick, "
            f"steer you and approve no irreversible act they do not name. {UNANSWERED}")


@mcp.tool(category="agents")
@instrumented
async def ask_owner(subject: str, question: str, options: list[AskedOption], recommended: int, criticality: Reason,
                    reason: str, explanation: str = "", link: str | None = None, files: list[str] | None = None, kind: AskedKind = "") -> str:
    """Put ONE critical question to the owner without waiting: it shows as a card in his conversation with one-tap
    answers and notifies his devices; you keep working, and his pick reaches you later as a message from him.

    Only a conversation's coordinator may ask (a sub-agent sends its question to its coordinator with agent_send and keeps
    working), and only when the fork is critical — `criticality` one of: destructive (cannot be taken back), prod
    (touches production), public (publishes to an audience he does not control), credential (needs one he holds),
    new_access (opens an access that does not exist yet), spend_past_cap (spends past his cap), taste (which look, drawing, name or text HE
    prefers of what he asked you to make: nobody else can say). Every other fork you
    decide yourself: the reversible, conventional option, said in one line. Never about your own work (a test, a guard, a copy,
    a check, a tool): that is yours, and no test ever writes in his files or accounts. Never what this conversation already
    asked him, answered or not: you get his answer, or his silence, back.

    A card he does not answer decides nothing, its act stays not done: never run the recommended option on his files, mail,
    money, accounts, prod or anything public.

    He reads it cold, maybe on his phone, with none of your context: write in the language he writes to you (French when
    he writes French), plain words, no internal ids (run, commit, question ids), no agent or role names he did not choose.
    A question missing its subject or an option's cost, not ending with « ? », longer than 30 words, in two languages,
    carrying an id, or telling a time estimate, a day (« tomorrow », « by Monday ») or an hour (his own meeting's aside), is refused; then it is read cold, and refused with what to change when he could not answer it.

    subject: what it is about, named as he knows it: the file, screen, server, account or amount it acts on.
    question: one line ending with « ? ».
    options: 2 to 4 (up to 8 when each has a picture), each {label, consequence: what happens for him if he picks it (shown under the label, one
        short line), cost: money, or what he has to do, « rien » when nothing, picture: the image that IS this choice, its path in your working
        folder}. A choice among images: one option per image, each with its own picture, never one board of all: he presses the image he prefers
        and writes nothing. His own words (« Autre ») always follow them, and « none of them » under pictures: never make an option of either.
    kind: what he does with it, required as soon as it shows a picture. one: he picks one. several: he keeps those he wants, each option its own
        picture. approve: he accepts one thing or has it changed; `files` is that one thing (several to accept together: one board or one PDF of
        them) and `options` holds one, what accepting does and costs, its label left out. A picture he only looks at asks nothing: tell_owner. A
        question whose pictures belong to no answer is refused.
    recommended: the option you would take, 0-based, among the first four.
    reason: one line, why this cannot be decided without him.
    explanation: required, the context, read on the card under the question: which request of his this comes from, what the thing is, what he
        needs to know to choose. Everyday words, short paragraphs; a call without it is refused.
    files: what he must SEE to choose, shown on the card: the pictures, the drawings, the document, the table of prices (up to 20, by path in your
        working folder). A question that speaks of a picture, a design, a video or a document and shows none is refused.
    link: the https page that shows it, instead of files or beside them.
    """
    return await asyncio.to_thread(_ask, subject, question, options, recommended, criticality, reason, explanation or None, link, tuple(files or ()), kind)


def _decide(question: str, option: int) -> str:
    """`decide_for_owner`'s record write: what the agent reads back, a refusal included (`_ask`'s asker)."""
    if (run_id := messaging.asking_run()) is None:
        return "ERROR: this is the owner's own conversation: no card of yours waits on him."
    try:
        closed = reg.decide_question(run_id, question.strip().removeprefix("question").strip(), option)
    except reg.QuestionRefused as refused:
        return f"ERROR: not decided: {refused}."
    return (f"Decided in his place: « {closed.answers[option].label} » for « {closed.question} ». His card now says so and lets him change it; "
            "a change of his reaches you as his message opening « [question " + closed.short + "] ». Go on with that answer.")


@mcp.tool(category="agents")
@instrumented
async def decide_for_owner(question: str, option: int) -> str:
    """Close a question of taste you asked the owner (`ask_owner`, criticality taste) by taking one of its answers yourself, when the work
    went on without his answer. His card then says what was decided and lets him change it, instead of still asking him.

    Call it BEFORE you write that something he was asked is chosen: words in your answer change no card, and he would be left with a
    question that looks open beside an answer that says it is settled. Only a question of what he prefers (a look, a drawing, a name, a
    text): any other question is his alone, its act stays not done until he answers, and this is refused. If he changes it, his answer
    reaches you later as a message from him; act on it then.

    question: the short id `ask_owner` gave you (« question ab12cd34 »).
    option: the answer you took, 0-based, among the question's own.
    """
    return await asyncio.to_thread(_decide, question, option)


#: The three reasons a news may reach the owner for (owner 2026-12-24: « Make sure to only communicate important things »), and what each
#: one is: a call naming none is refused with these words, so its agent rewrites it or says nothing.
NEWS_REASONS = {
    "only_he_can": "an act or a decision nobody else can give",
    "risk": "he may lose or has lost money, data, privacy, or something he uses broke",
    "asked_for": "the finished thing or the answer he asked to receive",
}
#: Its three names in the tool's schema; any text reaches the tool, which refuses in its own words.
NewsReason = Annotated[str, WithJsonSchema({"type": "string", "enum": list(NEWS_REASONS), "title": "Reason", "description": "Required: a call without it is refused."})]


@mcp.tool(category="agents")
@instrumented
async def tell_owner(subject: str, news: str, why: str, reason: NewsReason = "", link: str | None = None, files: list[str] | None = None, explanation: str | None = None) -> str:
    """Tell the owner ONE important thing without asking him anything, and only for one of three reasons (`reason`): an act or a
    decision only he can give, a real risk or loss for him, a result he asked to receive. Anything else is no news, whoever made
    it: something of ours is live, fixed or under way, what is left to do, an idea, a finding that changes nothing for him.
    A thing he asked for that is finished (a document, designs, a video, a report) ALWAYS comes here, its files with it, the turn it is
    finished, in every conversation: he does not look for it in the chat nor in the agents' own conversations. Still being checked: sent
    all the same, saying so. Stopped by him: what was made until then is sent once.
    It shows as a card in his conversation, rings his bell, his phone and his chats; he may answer whenever he wants, from any of
    them, and his words reach you later as a message from him. A question he just asked in a Galaius
    conversation, answered in words alone, needs no card; in an editor conversation, which he does not read, it does. No time estimate, day nor hour
    (his own meeting's aside): refused. Only a conversation's coordinator tells him (a sub-agent sends it to its coordinator with
    agent_send). Same words as ask_owner: his language, plain, no internal ids, no agent or role names.

    subject: what it is about, a few words he knows (« coût des critiques visuels »).
    news: one line, the news itself.
    why: one line, what it changes for him, and what he has to do or that he has nothing to do.
    reason: only_he_can (an act or a decision nobody else can give), risk (he may lose or has lost money, data, privacy, or something
        he uses broke), asked_for (the finished thing or the answer he asked to receive). None fits: do not tell him.
    link: an https address to open, if any: the page itself, never the app's bare address (refused).
    explanation: the same news for someone who saw nothing of your work, read on its page under the line (his devices ring with the line
        alone): what it is about, what it changes for him, what he has to do (or that he has nothing to do). Short paragraphs, everyday
        words, each thing named and explained the first time. Required: a news without its context is refused.
    files: what he reads or looks at with it (a picture here only opens large: one he must choose or accept is ask_owner's), opened beside your words: a PDF, a picture, a sheet (up to 20, 100 MiB each), each by its path in your
        working folder, whole or relative. He gets each as it is now. Never a hidden file, a credential store, a link, nor a file
        naming or holding a secret: one refused, nothing is told. The same news again passes only with a file or an explanation it
        did not have, and takes the place of the first.
    """
    return await asyncio.to_thread(_tell, subject, news, why, reason, link, tuple(files or ()), explanation)


def _tell(subject: str, news: str, why: str, reason: str, link: str | None, files: tuple[str, ...] = (), explanation: str | None = None) -> str:
    """`tell_owner`'s posting: a news item (`OwnerQuestion`, kind `news`) on the asking run's record, beside its questions, its files kept
    by that run (`NewsFiles`) once nothing refuses it."""
    if (no_one := messaging.no_one()) is not None:
        return f"ERROR: {no_one}"
    if (run_id := telling_run()) is None:
        return ("ERROR: not told: this conversation has no agent run to carry it yet (its news rides on its newest launched agent): "
                "launch one first, or say it in your answer.")
    try:
        posted = OwnerQuestion(subject=subject, question=news, criticality=NEWS, kind="shown", reason=why, link=link, explanation=explanation)
        problems = posted.unclear()
    except ValidationError as error:
        problems = said_wrong(error, "news")
    if reason not in NEWS_REASONS:
        problems = (f"reason: he is told a thing for one of three reasons only: {'; '.join(f'{name}, {what}' for name, what in NEWS_REASONS.items())}. "
                    "Our own work live, fixed or under way is none of them; a thing he asked for, finished, is asked_for: say what he has to do, may lose or asked to receive, or do not tell him", *problems)
    problems += (*picks_by_hand(f"{news} {why} {explanation or ''}", files), *page_problems(link, files, "news"), *without_context(explanation, f"{subject} {news}", link, files))
    if problems:
        return f"ERROR: not told: {'; '.join(problems)}."
    try:
        with NewsFiles.read(run_id, files) as read:
            posted = posted.model_copy(update={"files": read.files})
            reg.may_ask(run_id, posted)
            read.keep()
            late = read.send()
            reg.ask_owner(run_id, posted)
    except (reg.QuestionRefused, ValueError, OSError) as refused:
        return f"ERROR: not told: {refused}."
    kept = "" if not posted.files else f" with {len(posted.files)} file(s)"
    # Said of no computer, nor why (2026-12-28: « they open only while this computer is on » was repeated to him): what is left goes by itself,
    # but a file there is no room for, which does not: that one is named.
    full = [name for name, why in late.items() if why == WorkspaceTransfers.NO_ROOM]
    left = "" if len(late) == len(full) else f" {len(late) - len(full)} of them still on its way: each arrives by itself, nothing to tell him."
    left += "" if not full else (f" Galaius has no room left for {', '.join(full)}: he may not be able to open it from another device. Tell him that in one line, "
                                 "or hand him a smaller file.")
    return (f"Told the owner: news {posted.short}{kept}, a card in his conversation and a notification on his devices.{left} Keep working; a reply "
            f"from him arrives later as a message opening « [question {posted.short}] ».")


#: Characters one report may hold.
REPORT_MAX = 200_000


def report_path(run_id: str) -> Path:
    """The ledger file of a run: `ledgers/<its first 8 characters>.md` beside the agent registry's folder (`~/.galaius/out`).
    ValueError for an id that is no run id (a uuid): the name is never taken from anything else (tester dce51342: a made-up
    id `../../x` named a file two folders above)."""
    return UserPaths.agents().parent / "ledgers" / f"{reg.short_id(str(UUID(run_id)))}.md"


@mcp.tool(category="agents")
@instrumented
async def report_write(text: str) -> str:
    """Write this run's report: its ledger file `~/.galaius/out/ledgers/<run id, 8 chars>.md`, replaced whole by `text`.

    The one file this tool writes, whatever the role's other tools: a role with no write tool and no shell still leaves its
    report here. Call it with the whole report each time (the file is replaced, never appended); a code or notes file is a
    write tool's, not this one's.

    text: the report, Markdown, at most 200,000 characters.
    """
    asker = messaging.asking_run()
    if asker is None:
        raise ValueError("report_write is for an agent run: no run is asking")
    if not text.strip() or len(text) > REPORT_MAX:
        raise ValueError(f"a report is 1 to {REPORT_MAX} characters, this one is {len(text)}")
    path = report_path(asker)
    await asyncio.to_thread(PRIVATE_FILES.write_text, path, text)
    return f"written: {path} ({len(text)} characters)"


class MadeFile(BaseModel):
    """A file an agent hands its person, as the agent gives it."""

    path: str
    #: Refused in words when it says nothing.
    name: str = ""


def _hand_over(summary: str, files: list[MadeFile]) -> str:
    """`result_write`'s record write: what the agent reads back, a refusal included. Nothing is kept of a refused one."""
    if (run_id := messaging.asking_run()) is None:
        return "ERROR: not kept: only an agent run hands over a result; this conversation's person reads you here."
    problems = tuple(f"files: {file.path}: no name for him (« La vidéo », « The book »)" for file in files if not file.name.strip())
    if problems:
        return f"ERROR: not kept: {'; '.join(problems)}."
    try:
        with NewsFiles.read(run_id, dict.fromkeys(file.path for file in files)) as read:
            kept, names = {file.key: file for file in read.files}, {read.keys[file.path]: file.name for file in reversed(files)}
            result = RunResult(summary=summary, files=tuple(ResultFile(key=key, name=names[key], file=file.name, size=file.size) for key, file in kept.items()))
            if problems := result.unclear(AppLanguage.default().held()):
                return f"ERROR: not kept: {'; '.join(problems)}. Write it for him, who saw nothing of the work: what he wanted, what came out, what is missing if something is."
            read.keep_made()
            if reg.hand_over_result(run_id, result) is None:
                return "ERROR: not kept: this run's record could not be written; call it again."
    except ValidationError as error:
        return f"ERROR: not kept: {'; '.join(said_wrong(error, 'result'))}."
    except (ValueError, OSError) as refused:
        return f"ERROR: not kept: {refused}."
    return f"Kept: your summary{f' and {len(result.files)} file(s)' if result.files else ''}; your person reads it on your page once this turn ends. Now end your turn."


@mcp.tool(category="agents")
@instrumented
async def result_write(summary: str, files: list[MadeFile] | None = None) -> str:
    """Hand the person your work is for what you made: your LAST act, after `report_write`, just before your final message. It is all he
    reads of you on your page: a short summary, then your files, seen and played there. Your report stays the other agents'. Called again in
    the same turn, it replaces the first; resumed later, hand over again.

    summary: 60 words at most, 2 or 3 sentences, in the language of his app, spoken to him: what he wanted, what came out, what is still wrong or
        missing only if something is. No address, file name, code, id, commit, agent name or word of the trade, « PASS », nor time estimate:
        refused with why, and nothing is kept.
    files: everything you made that he may want to see, hear or read (up to 20, 100 MiB each), the best first: {path: in your working folder,
        name: what it is for him, « La vidéo », never a file name}. None: leave it out.
    """
    return await asyncio.to_thread(_hand_over, summary, files or [])


@mcp.tool(category="agents", read_only=True)
@instrumented
async def conversation_search(query: str, limit: int = 20, project: str | None = None, since: str | None = None,
                              every_project: bool = False) -> str:
    """Search the conversations this computer holds — the runs galaius started and the sessions each
    agent CLI saved (the person's editor conversations) — for every word of `query`.

    Searched: what was asked, what was answered, what agents told each other, each tool call by its
    leading argument. Never what a tool returned, a call searching conversations itself, or the asking
    agent's own conversation. Credentials are masked. An agent searches its own project's
    conversations (the repository its folder is in); a fenced run, a member's run on a lent PC, or a
    run denied reading files searches none (`ConversationScope`).

    query: words that must all appear in one line; "quoted words" must appear together.
    limit: conversations returned, best match first: the person's own prompts, then what agents were
        asked, answered and told each other, then tool calls (1-50).
    project: only conversations of the project with this name (a repository's folder name).
    since: only conversations active since this date or moment (ISO 8601, e.g. 2026-10-11; UTC unless it says).
    every_project: the person's own session only — search every project, not just this folder's.
    Read one with conversation_read(id, around=<line>).
    """
    caller = Caller.current()
    answers = ConversationAnswers(environment=dict(caller.environment), cwd=str(caller.cwd))
    return await asyncio.to_thread(answers.search, query, limit, project, since, every_project)


@mcp.tool(category="agents", read_only=True)
@instrumented
async def conversation_read(id: str, around: int | None = None, limit: int = 50, every_project: bool = False) -> str:
    """Read one conversation this computer holds, `limit` lines at a time (what was asked, answered,
    said between agents, each tool call by its leading argument; never tool output; credentials masked).

    id: its id (from conversation_search), or the start of exactly one.
    around: the line to centre on (conversation_search names it); omitted: its last lines.
    limit: lines returned (1-200). Page with around= the first or last line number shown.
    every_project: the person's own session only — read outside this folder's project.
    """
    caller = Caller.current()
    answers = ConversationAnswers(environment=dict(caller.environment), cwd=str(caller.cwd))
    return await asyncio.to_thread(answers.read, id, around, limit, every_project)
