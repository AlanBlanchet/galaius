"""The conversation index: what a search finds, what it never shows, and whose conversations it reads."""

import asyncio
import json
import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import pytest

from galaius.agents import registry as reg
from galaius.agents.conversations import SCHEMA, TIERS, TYPED, ConversationAnswers, ConversationIndex, ConversationScope
from galaius.agents.transport.events import AgentEvent, instant
from galaius.agents.limits.subscriptions import Subscription
from galaius.agents.limits.subscriptions import RunSubscription
from galaius.isolation.fence import FenceSpec
from galaius.machine.agents import MachineAgents
from galaius.diagnostics.redaction import redact
from galaius.server.tools import agents as tools_agents

# Built in pieces so no secret scanner mistakes the fixture for a real key.
SECRET = "sk-" + "proj" + "A1b2C3d4E5f6G7h8I9j0"
ENV_SECRET = "hunter" + "2-correct-horse"
EVERYWHERE = ConversationScope(root="")


def _claude_session(home: Path, project: Path, session: str, records: list[dict]) -> Path:
    # The CLI's own folder name for a project: every character but a letter or digit as "-".
    path = home / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(project)) / f"{session}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    base = {"cwd": str(project), "sessionId": session}
    path.write_text("".join(json.dumps(base | record) + "\n" for record in records), encoding="utf-8")
    return path


def _turns(prompt: str, answer: str) -> list[dict]:
    """A saved Claude session as the CLI writes it: one record per block of an answer."""
    return [
        {"type": "user", "timestamp": "2026-10-11T09:00:00Z", "message": {"role": "user", "content": prompt}},
        {"type": "assistant", "timestamp": "2026-10-11T09:00:05Z", "message": {"role": "assistant", "content": [{"type": "text", "text": answer}]}},
        {"type": "assistant", "timestamp": "2026-10-11T09:00:05Z", "message": {"role": "assistant", "content": [
            {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": f"curl -H 'Authorization: Bearer {SECRET}' https://api.example.test"}}]}},
        {"type": "user", "timestamp": "2026-10-11T09:00:06Z", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "t1", "content": "zanzibar tool output never indexed"}]}},
    ]


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    project, other = tmp_path / "work" / "billing", tmp_path / "work" / "website"
    for folder in (project, other):
        (folder / ".git").mkdir(parents=True)
    # As the scope resolves them (a temporary folder's 8.3 short name on Windows is not its resolved one).
    project, other = project.resolve(), other.resolve()
    monkeypatch.setenv("SERVICE_PASSWORD", ENV_SECRET)
    claude = tmp_path / ".claude"
    _claude_session(claude, project, str(uuid4()), _turns("why does the invoice rounding drift", f"rounding drifts in cents; the key {ENV_SECRET} was in the log"))
    _claude_session(claude, other, str(uuid4()), _turns("make the landing hero bigger", "the invoice page is elsewhere"))
    codex = tmp_path / ".codex" / "sessions" / "2026" / "10" / "11"
    codex.mkdir(parents=True)
    thread = str(uuid4())
    (codex / f"rollout-2026-10-11T10-00-00-{thread}.jsonl").write_text("".join(json.dumps(record) + "\n" for record in (
        {"type": "session_meta", "timestamp": "2026-10-11T10:00:00Z", "payload": {"cwd": str(project)}},
        {"type": "response_item", "timestamp": "2026-10-11T10:00:01Z", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "<environment_context>harness</environment_context>"}]}},
        {"type": "response_item", "timestamp": "2026-10-11T10:00:02Z", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "port the invoice exporter to parquet"}]}},
        {"type": "response_item", "timestamp": "2026-10-11T10:00:03Z", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "the exporter now writes parquet"}]}},
    )), encoding="utf-8")
    run_id = str(uuid4())
    reg.save_run(reg.AgentRun(run_id=run_id, provider="claude", name="fixer", agent="backend-engineer", cwd=str(project),
                              task="fix the invoice total", started_at=1_760_000_000.0, pid=None, lifecycle_token="t" * 32))
    for event in (AgentEvent(kind="text", text="invoice total fixed in the ledger", at=1_760_000_010.0),
                  AgentEvent(kind="tool_result", text="invoice zanzibar result"),
                  AgentEvent(kind="tool", tool="Write", tool_input=f"file_path='/x/.env' content='TOKEN={SECRET}'", at=1_760_000_020.0)):
        reg.append_event(run_id, event)
    index = ConversationIndex()
    assert index.refresh(None).pending == 0
    return {"project": project, "other": other, "run_id": run_id, "thread": thread, "claude": claude, "index": index}


def test_search_finds_every_source_and_never_tool_output(world: dict) -> None:
    index = world["index"]
    assert sorted(hit.conversation.source for hit in index.search("invoice", EVERYWHERE)) == ["claude", "claude", "codex", "galaius"]
    assert index.search("zanzibar", EVERYWHERE) == []  # what a tool returned
    assert index.search("content", EVERYWHERE) == []  # a tool call past its leading argument
    assert [hit.conversation.id for hit in index.search('"invoice exporter"', EVERYWHERE)] == [world["thread"]]


def test_credentials_are_masked_in_lines_titles_and_snippets(world: dict) -> None:
    index = world["index"]
    shown = [hit.line.text for hit in index.search("invoice", EVERYWHERE)] + [hit.line.text for hit in index.search("curl", EVERYWHERE)]
    for talk in (hit.conversation for hit in index.search("invoice", EVERYWHERE)):
        shown += [talk.title, *(line.text for line in index.read(talk, None, 200))]
    assert not [text for text in shown if SECRET in text or ENV_SECRET in text]
    started = time.thread_time()  # its own work, not how busy the computer is
    redact("a." * 20000)  # a long run of name characters: linear, never a stalled refresh
    assert time.thread_time() - started < 1.0


def test_a_scope_holds_reads_and_lookups(world: dict) -> None:
    index, inside = world["index"], ConversationScope(root=str(world["project"]))
    assert {hit.conversation.cwd for hit in index.search("invoice", inside)} == {str(world["project"])}
    with pytest.raises(LookupError, match="no conversation"):  # outside the scope reads as absent
        index.conversation(index.search("hero", EVERYWHERE)[0].conversation.id, inside)
    run = index.conversation(world["run_id"][:8], inside)
    assert (run.agent, run.title) == ("backend-engineer", "fix the invoice total")
    assert [line.kind for line in index.read(run, None, 50)] == ["prompt", "text", "tool"]
    assert [line.n for line in index.read(run, around=2, limit=2)] == [1, 2]
    # Active since: by its last line's moment, never its record file's (rewritten long after the run).
    assert "galaius" not in {hit.conversation.source for hit in index.search("invoice", EVERYWHERE, since=instant("2026-01-01"))}


def test_a_pinned_login_lists_every_login_and_drops_nothing(world: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    """The index is shared: a run whose CLI login is a subscription's folder must still list the
    default folder's sessions, or its refresh would drop them as deleted."""
    before = len(world["index"].search("invoice", EVERYWHERE))
    pinned = Subscription.create(uuid4(), "claude")
    _claude_session(pinned.folder, world["project"], str(uuid4()), _turns("invoice in the pinned login", "seen"))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(pinned.folder))
    assert ConversationIndex(environment=dict(os.environ)).refresh(None).pending == 0
    assert len(world["index"].search("invoice", EVERYWHERE)) == before + 1


def test_a_file_grows_is_rewritten_breaks_and_goes(world: dict) -> None:
    index = world["index"]
    path = next((world["claude"] / "projects").glob("*billing/*.jsonl"))
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"type": "user", "cwd": str(world["project"]), "message": {"role": "user", "content": "and the gazpacho rate"}}) + "\n")
    index.refresh(None)
    assert len(index.search("gazpacho", EVERYWHERE)) == 1
    path.write_text(json.dumps({"type": "user", "cwd": str(world["project"]), "message": {"role": "user", "content": "a fresh start entirely"}}) + "\n", encoding="utf-8")
    unreadable = _claude_session(world["claude"], world["project"], str(uuid4()), _turns("never read", "-"))
    unreadable.chmod(0)
    # Records of a shape the reader never met: skipped, the lines around them kept.
    _claude_session(world["claude"], world["project"], str(uuid4()), [{"type": "user", "message": "x"}, {"type": "assistant", "message": {"content": [None]}},
                                                                      *_turns("the odd record survivor", "-")])
    assert index.refresh(None).pending == 0  # one file it cannot open stops none of the others
    assert (index.search("gazpacho", EVERYWHERE), len(index.search("fresh", EVERYWHERE)), len(index.search("survivor", EVERYWHERE))) == ([], 1, 1)
    path.unlink()
    index.refresh(None)
    assert index.search("fresh", EVERYWHERE) == []


@pytest.mark.parametrize(("folder", "searches"), [
    ("~", None), ("/", None),  # a home folder, one above it or a filesystem root (another drive's on Windows): no project
    ("~/loose", "~/loose"),  # in no repository: the folder itself
    ("~/loose/nested", "~/loose/nested"),  # nested in a folder no repository holds: still itself
    ("~/work/billing/src", "~/work/billing"),  # in a repository: its root
])
def test_a_folder_searches_its_repository_else_itself(world: dict, folder: str, searches: str | None) -> None:
    cwd = Path(folder).expanduser()
    cwd.mkdir(parents=True, exist_ok=True)
    if searches is None:
        with pytest.raises(PermissionError):
            ConversationScope.of_caller({}, str(cwd), False)
        return
    assert ConversationScope.of_caller({}, str(cwd), False).root == str(Path(searches).expanduser().resolve())


@pytest.mark.parametrize("asker", ["person", "agent"])
def test_a_loose_folder_finds_its_own_conversations_only(world: dict, asker: str) -> None:
    loose, beside = (Path.home() / "shops" / "loose").resolve(), (Path.home() / "shops" / "beside").resolve()
    for folder in (loose, beside):
        folder.mkdir(parents=True)
        _claude_session(world["claude"], folder, str(uuid4()), _turns(f"compare the kettle prices in {folder.name}", "-"))
    environment = {}
    if asker == "agent":
        run_id = str(uuid4())
        reg.save_run(reg.AgentRun(run_id=run_id, provider="claude", name="buyer", cwd=str(loose), started_at=1.0, pid=None, lifecycle_token="k" * 32))
        environment = {"GALAIUS_PARENT_RUN_ID": run_id}
    answer = ConversationAnswers(environment=environment, cwd=str(loose), index=world["index"]).search("kettle")
    assert "prices in loose" in answer and "beside" not in answer, answer


@pytest.mark.parametrize("held", ["denied", "lent", "fenced parent", "unknown"])
def test_a_held_run_searches_nothing_and_reads_only_its_team(world: dict, held: str, monkeypatch: pytest.MonkeyPatch) -> None:
    run = reg.get_run(world["run_id"])
    environment = {"GALAIUS_PARENT_RUN_ID": run.run_id}
    assert ConversationScope.of_caller(environment, "/", False).root == str(world["project"])
    with pytest.raises(PermissionError):
        ConversationScope.of_caller(environment, "/", True)  # every project: the person's own session only
    if held == "denied":
        reg.save_run(run.model_copy(update={"denied_tools": ("Read",)}))
    elif held == "lent":
        reg.save_run(run.model_copy(update={"subscription": RunSubscription(lent=True)}))
    elif held == "fenced parent":  # a fenced run in the middle of an unfenced team
        root, parent = str(uuid4()), str(uuid4())
        reg.save_run(reg.AgentRun(run_id=root, provider="claude", name="root", cwd=str(world["project"]), started_at=1.0, pid=None, lifecycle_token="r" * 32))
        reg.save_run(reg.AgentRun(run_id=parent, provider="claude", name="parent", cwd=str(world["project"]), started_at=1.0, pid=None, lifecycle_token="p" * 32,
                                  root_run_id=root, parent_run_id=root, fence=FenceSpec(working_directory=world["project"], start=world["project"], state=world["project"] / "state")))
        reg.save_run(run.model_copy(update={"root_run_id": root, "parent_run_id": parent}))
    else:
        environment = {"GALAIUS_PARENT_RUN_ID": str(uuid4())}
    with pytest.raises(PermissionError):
        ConversationScope.of_caller(environment, "/", False)
    other = str(uuid4())
    reg.save_run(reg.AgentRun(run_id=other, provider="claude", name="other", cwd=str(world["other"]), started_at=1.0, pid=None, lifecycle_token="u" * 32))
    monkeypatch.setenv("GALAIUS_PARENT_RUN_ID", environment["GALAIUS_PARENT_RUN_ID"])
    assert asyncio.run(tools_agents.agent_events(other)).startswith("ERROR:")



PHRASE = "the teal kettle which is not allowed"


def _run(project: Path, task: str, *events: AgentEvent) -> str:
    run_id = str(uuid4())
    reg.save_run(reg.AgentRun(run_id=run_id, provider="claude", name="critic", agent="product-critic", cwd=str(project), task=task,
                              started_at=1_760_100_000.0, pid=None, lifecycle_token="c" * 32))
    for event in (*events, AgentEvent(kind="text", text="Done.", at=1_760_100_200.0)):
        reg.append_event(run_id, event)
    return run_id


def _said(entrypoint: str, *blocks: str | dict) -> list[dict]:
    """A saved Claude session written by `entrypoint`: a typed prompt (a string) or an answer's tool call (a dict)."""
    return [{"type": "user" if isinstance(block, str) else "assistant", "entrypoint": entrypoint, "timestamp": "2026-10-11T23:48:00Z",
             "message": {"role": "user", "content": block} if isinstance(block, str) else {"role": "assistant", "content": [block]}} for block in blocks]


@pytest.mark.parametrize("asker", ["person", "run quoting the phrase"])
def test_the_persons_prompt_ranks_first_and_no_search_finds_a_search(world: dict, asker: str) -> None:
    """Agents searching for the person's words: his typed prompt first, an agent's brief or answer
    next, a tool call last; a search or read call never matches, nor the asking run's own conversation."""
    project, at, index = world["project"], 1_760_100_100.0, world["index"]
    said = f"why does the dashboard keep showing {PHRASE} every morning"
    person = str(uuid4())
    summary = {"type": "user", "entrypoint": "claude-vscode", "isCompactSummary": True,
               "message": {"role": "user", "content": f"This session is being continued from a previous conversation. Summary: {PHRASE}."}}
    _claude_session(world["claude"], project, person, [*_said("claude-vscode", said), summary])
    # A headless session quoting him (a run whose galaius record is gone): an agent's brief, not his prompt.
    headless = str(uuid4())
    _claude_session(world["claude"], project, headless, _said("sdk-cli", f"Owner words: « {said} »"))
    # Three other agents' searches for his words: the MCP tool, the command, a read of what it found.
    command = str(uuid4())
    searching = _said("sdk-cli", "check the command", {"type": "tool_use", "id": "t1", "name": "Bash",
                                                       "input": {"command": f"cd {project} && /opt/bin/galaius agents search \"{PHRASE}\" --limit 2"}})
    searches = _claude_session(world["claude"], project, command, searching)
    searchers = [
        _run(project, "check the search", AgentEvent(kind="tool", tool="mcp__galaius__conversation_search", tool_input=f"query='{PHRASE}' limit=2", at=at)),
        command,
        _run(project, "check the read", AgentEvent(kind="tool", tool="Bash", tool_input=f"command='galaius agents read {person[:8]} --around 0 | grep \"{PHRASE}\"'", at=at)),
    ]
    answer = _run(project, "why is a model picked", AgentEvent(kind="text", text=f"The run used {PHRASE}: the policy picked it by score.", at=at))
    grep = _run(project, "find the decision", AgentEvent(kind="tool", tool="Bash", tool_input=f"command='grep -rn \"{PHRASE}\" decisions.md'", at=at))
    asking = _run(project, f"Owner words: « {said} » Find where he said it.")
    index.refresh(None)
    environment = {} if asker == "person" else {"GALAIUS_PARENT_RUN_ID": asking}
    found = [hit.conversation.id for hit in index.search(PHRASE, ConversationScope.of_caller(environment, str(project), False))]
    briefed = [headless, answer, *([asking] if asker == "person" else [])]
    assert (found[0], sorted(found[1:-1]), found[-1]) == (person, sorted(briefed), grep)
    assert not set(searchers) & set(found)
    assert index.conversation(person, EVERYWHERE).lines == 1  # the harness's summary of earlier turns is not his prompt
    assert "«" + PHRASE + "»" in index.search(PHRASE, EVERYWHERE, limit=1)[0].line.text  # the words in a row, never a word inside another
    read = index.read(index.conversation(command, EVERYWHERE), None, 50)
    assert [(line.kind, line.tier) for line in read] == [("prompt", 1), ("tool", None)]  # kept for reading, never found
    # Read again whole, then gone: the full-text index stays exactly what its lines say.
    searches.write_text("".join(json.dumps({"cwd": str(project), "sessionId": command} | record) + "\n" for record in reversed(searching)), encoding="utf-8")
    index.refresh(None)
    searches.unlink()
    index.refresh(None)
    with index.connect() as db:
        db.execute("INSERT INTO lines_text(lines_text, rank) VALUES ('integrity-check', 1)")


def _web_run(project: Path, task: str, *events: AgentEvent, parent: str | None = None) -> str:
    """A run in the web launcher session of this computer: the chat the person opened there, or (`parent`) one an agent of it started."""
    run_id = str(uuid4())
    reg.save_run(reg.AgentRun(run_id=run_id, provider="claude", name="main", agent="main", cwd=str(project), task=task, parent_run_id=parent,
                              session_id=MachineAgents.web_session(str(uuid4())), started_at=1_760_200_000.0, pid=None, lifecycle_token="w" * 32))
    for event in (*events, AgentEvent(kind="text", text="Done.", at=1_760_200_200.0)):
        reg.append_event(run_id, event)
    return run_id


def _codex(project: Path, source: str | dict, prompt: str) -> str:
    """A saved Codex session its `source` opened (`vscode`: his editor; `exec`: headless; a sub-agent thread)."""
    thread = str(uuid4())
    folder = project.parent.parent / ".codex" / "sessions" / "2026" / "10" / "12"
    folder.mkdir(parents=True, exist_ok=True)
    meta = {"cwd": str(project), "originator": "codex_vscode", "source": source} | ({"parent_thread_id": str(uuid4())} if isinstance(source, dict) else {})
    (folder / f"rollout-2026-10-12T01-00-00-{thread}.jsonl").write_text("".join(json.dumps(record) + "\n" for record in (
        {"type": "session_meta", "timestamp": "2026-10-12T01:00:00Z", "payload": meta},
        {"type": "response_item", "timestamp": "2026-10-12T01:00:01Z", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": prompt}]}},
    )), encoding="utf-8")
    return thread


@pytest.mark.parametrize("who, typed", [
    ("web chat prompt", True), ("web chat message", True), ("web chat continue button", False), ("agent of a web chat", False),
    ("codex editor", True), ("codex approval review", False), ("codex headless", False),
])
def test_the_person_typed_it_in_the_web_or_his_editor_never_an_agent_quoting_him(world: dict, who: str, typed: bool) -> None:
    project, said = world["project"], f"can we stop {PHRASE} today"
    quoted = f"The following is the Codex agent history whose request action you are assessing. >>> {said}"
    chat = _web_run(project, "first thing he asked")
    made = {
        "web chat prompt": lambda: _web_run(project, said),
        "web chat message": lambda: _web_run(project, "something else", AgentEvent(kind="message", text=said, from_run="operator", to_run="x", at=1_760_200_100.0)),
        "web chat continue button": lambda: _web_run(project, "something else", AgentEvent(kind="message", text=reg.RESUME_BRIEF, from_run="operator", to_run="x", at=1_760_200_100.0)),
        "agent of a web chat": lambda: _web_run(project, f"Owner words: « {said} »", parent=chat),
        "codex editor": lambda: _codex(project, "vscode", said),
        "codex approval review": lambda: _codex(project, {"subagent": {"other": "guardian"}}, quoted),
        "codex headless": lambda: _codex(project, "exec", f"AGENT_ROLE: tester. Owner words: « {said} »"),
    }[who]()
    index = world["index"]
    index.refresh(None)
    sought = reg.RESUME_BRIEF.split(".")[0] if who == "web chat continue button" else PHRASE
    line = next(line for line in index.read(index.conversation(made, EVERYWHERE), None, 50) if sought in line.text)
    assert line.tier == (TYPED if typed else TIERS[line.kind])


def _sent(text: str | list[str], sent: str | None, **attachment: object) -> dict:
    """A message queued while a turn ran, as Claude Code saves it where that turn took it in."""
    prompt = text if isinstance(text, str) else [{"type": "image", "source": {}}, *({"type": "text", "text": part} for part in text)]
    return {"type": "attachment", "entrypoint": "claude-vscode", "timestamp": "2026-10-11T09:30:00Z",
            "attachment": {"type": "queued_command", "prompt": prompt, "commandMode": "prompt", "timestamp": sent, **attachment}}


def test_what_the_person_sent_mid_turn_is_his_prompt_at_the_time_he_sent_it(world: dict) -> None:
    human, opened = {"kind": "human"}, "<ide_opened_file>The user opened notes.md</ide_opened_file>"
    session = str(uuid4())
    _claude_session(world["claude"], world["project"], session, [
        _said("claude-vscode", "paint the shed green")[0] | {"timestamp": "2026-10-11T09:20:00Z"},
        _sent(["the shed door too", "and its hinges"], "2026-10-11T09:20:59Z", origin=human),
        _sent([opened, "then the fence"], None, origin=human),
        _sent("<task-notification>build over</task-notification>", "2026-10-11T09:21:00Z", commandMode="task-notification", origin=None),
        _sent("the kettle is free", "2026-10-11T09:22:00Z", origin={"kind": "peer"}, isMeta=True),
        _sent("[Cross-session delivery notice] held", "2026-10-11T09:23:00Z", isMeta=True),
        {"type": "user", "entrypoint": "claude-vscode", "timestamp": "2026-10-11T09:40:00Z",
         "message": {"role": "user", "content": [{"type": "text", "text": opened}, {"type": "text", "text": "now the gate"}]}},
    ])
    index = world["index"]
    index.refresh(None)
    lines = index.read(index.conversation(session, EVERYWHERE), None, 50)
    assert [(line.text, line.at) for line in lines] == [(text, instant(f"2026-10-11T09:{at}Z")) for text, at in (
        ("paint the shed green", "20:00"), ("the shed door too\nand its hinges", "20:59"), ("then the fence", "30:00"), ("now the gate", "40:00"))]
    assert {(line.kind, line.tier) for line in lines} == {("prompt", TYPED)}


@pytest.mark.parametrize("before", ["read by the schema before", "damaged"])
def test_a_new_schema_keeps_what_it_need_not_read_again(world: dict, before: str) -> None:
    index = world["index"]
    held = sorted(hit.conversation.id for hit in index.search("invoice", EVERYWHERE))
    older = index.path.with_name(f"conversations.v{SCHEMA - 1}.sqlite3")
    if before == "damaged":
        index.path.write_bytes(b"not an index" * 1000)
    else:  # each line at a moment no file says: one read again is told from one kept
        with closing(sqlite3.connect(index.path, isolation_level=None)) as db:
            db.execute("UPDATE lines SET at = 1.0")
            db.execute(f"PRAGMA user_version={SCHEMA - 1}")
    index.path.rename(older)
    with index.connect() as db:
        carried = {source for source, in db.execute("SELECT DISTINCT source FROM conversations")}
    assert carried == (set() if before == "damaged" else {"claude", "codex", "galaius"})  # found at once, before anything is read again
    assert index.refresh(None).pending == 0
    with index.connect() as db:
        kept = {source for source, in db.execute("SELECT DISTINCT c.source FROM conversations c JOIN lines l ON l.conversation = c.id WHERE l.at = 1.0")}
    assert kept == (set() if before == "damaged" else {"codex", "galaius"})
    assert sorted(hit.conversation.id for hit in index.search("invoice", EVERYWHERE)) == held
    assert [path.name for path in index.folder.glob(".conversations*")] == []
