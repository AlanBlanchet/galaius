"""What Codex does on the web and on an MCP server, recorded as the steps every other program's are: one call, one answer, whichever
of its two ways it runs. Its own printed lines leave the links out; its session file holds them under the same id."""

import json
import os
from pathlib import Path

import pytest

from galaius.agents import registry as reg
from galaius.agents.providers import CodexProvider
from galaius.agents.transport.codex import _CodexTransport
from galaius.agents.transport.codex_items import ItemStep
from galaius.agents.transport.events import AgentEvent, TurnOutput
from tests.support.agents import register_run

SESSION = "0190-session"


def links(count: int) -> list[dict]:
    return [{"type": "text_result", "domain": "example.org", "snippet": "…", "title": f'Page "{n}"', "url": f"https://example.org/{n}"} for n in range(count)]


def shown(answer: str) -> list[dict]:
    return json.loads(answer.split("Links: ", 1)[1])


FAILED_PAGE = [{"type": "text_result", "title": "Internal Error", "url": "", "snippet": ""}]
SEARCH = {"type": "search", "query": "a kettle", "queries": None}
#: Each act: the whole item as Codex keeps it, then the step it reads as (tool, input, addresses answered, failed).
ACTS = {
    "a search": ({"query": "a kettle", "action": SEARCH, "results": links(15)}, "WebSearch", "query='a kettle'", 15, False),
    "one address found twice": ({"query": "a kettle", "action": SEARCH, "results": links(3) + links(2)}, "WebSearch", "query='a kettle'", 3, False),
    "several searches together": ({"query": "a kettle ...", "action": {"type": "search", "query": None, "queries": ["a kettle", "a teapot"]}, "results": links(4)},
                                  "WebSearch", "query='a kettle · a teapot'", 4, False),
    "a search that found nothing": ({"query": "a kettle", "action": SEARCH, "results": []}, "WebSearch", "query='a kettle'", 0, False),
    "a search that failed": ({"query": "a kettle", "action": SEARCH, "results": FAILED_PAGE}, "WebSearch", "query='a kettle'", None, True),
    "links not known": ({"query": "a kettle", "action": SEARCH, "results": None}, "WebSearch", "query='a kettle'", None, False),
    "a page opened": ({"query": "https://example.org/0", "action": {"type": "openPage", "url": "https://example.org/0"}, "results": links(1)},
                      "WebFetch", "url='https://example.org/0'", None, False),
    "a page that would not open": ({"query": "https://example.org/0", "action": {"type": "open_page", "url": "https://example.org/0"}, "results": FAILED_PAGE},
                                   "WebFetch", "url='https://example.org/0'", None, True),
    "a word looked for": ({"query": "'tea' in https://example.org/0", "action": {"type": "findInPage", "url": "https://example.org/0", "pattern": "tea"}, "results": links(1)},
                          "WebFetch", "url='https://example.org/0' prompt='find: tea'", None, False),
}


def printed(item_id: str, query: str, action: str = "other") -> str:
    """The line `codex exec --json` prints: its own id written twice, the act and the results left out."""
    return f'{{"type":"item.completed","item":{{"id":"item_1","type":"web_search","id":{json.dumps(item_id)},"query":{json.dumps(query)},"action":{{"type":"{action}"}}}}}}'


def keep(*items: tuple[str, dict], shape: str = "web.search", session: str = SESSION) -> Path:
    """Codex's own file of the session, holding `items`, in the spelling of one of its versions."""
    file = Path(os.environ["CODEX_HOME"]) / "sessions" / "2026" / "01" / "02" / f"rollout-2026-01-02T00-00-00-{session}.jsonl"
    file.parent.mkdir(parents=True, exist_ok=True)
    kind = {"type": "WebSearch"} if shape == "WebSearch" else {"type": "Extension", "kind": shape}
    with file.open("a") as out:
        out.write('{"type":"event_msg","payload":{"type":"agent_message","message":"nothing of the \\"WebSearch\\" kind"}}\nnot json "WebSearch"\n')
        for item_id, item in items:
            out.write(json.dumps({"type": "event_msg", "payload": {"type": "item_completed", "item": {**kind, "id": item_id, **item}}}) + "\n")
    return file


@pytest.fixture(autouse=True)
def codex_home(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))


def record(*lines: str, run_id: str = "r") -> None:
    if not reg.raw_events_path(run_id).exists():
        register_run(run_id=run_id, name=run_id, provider="codex", task="t")
        lines = (json.dumps({"type": "thread.started", "thread_id": SESSION}), '{"type":"turn.started"}', *lines)
    with reg.raw_events_path(run_id).open("a") as raw:
        raw.write("".join(line + "\n" for line in lines))


def written(run_id: str = "r") -> list[dict]:
    return [json.loads(line) for line in reg.events_path(run_id).read_text().splitlines()]


def app_server(item: dict, stage: str, tmp_path: Path) -> list[AgentEvent]:
    run = reg.AgentRun(run_id="run", provider="codex", name="run", cwd=str(tmp_path))
    stamp = {"startedAtMs": 1} if stage == "started" else {"completedAtMs": 2}
    transport = _CodexTransport(provider=CodexProvider(), workspace_root=tmp_path)
    return [update.event for update in transport._normalize_item(run, "thread", {"turnId": "turn", "item": item, **stamp}, "turn", f"item/{stage}")]


def is_step(call, answer, act: str, item_id: str) -> None:
    item, tool, given, addresses, failed = ACTS[act]
    assert (call.kind, call.tool, call.tool_input, call.tool_id) == ("tool", tool, given, item_id)
    assert (answer.kind, answer.tool, answer.tool_input, answer.tool_id) == ("tool_result", tool, given, item_id)
    assert answer.status == ("failed" if failed else "completed")
    if addresses is None:
        assert "Links:" not in answer.text   # never a count nobody gave
    else:
        found = shown(answer.text)
        assert found == [{"title": one["title"], "url": one["url"]} for one in item["results"][:addresses]] and len(found) == addresses


@pytest.mark.parametrize("act", ACTS)
@pytest.mark.parametrize("shape", ["web.search", "WebSearch"])
def test_what_codex_exec_does_on_the_web_is_a_call_and_its_answer(act, shape):
    item = ACTS[act][0]
    keep(("exec-1", item), shape=shape)
    record('{"type":"item.started","item":{"id":"item_1","type":"web_search","id":"exec-1","query":"","action":{"type":"other"}}}', printed("exec-1", item["query"]))
    events = reg.read_events("r")
    assert [event.kind for event in events[2:]] == ["other", "tool", "tool_result"]
    is_step(events[3], events[4], act, "exec-1")


@pytest.mark.parametrize("act", ACTS)
def test_what_the_app_server_does_on_the_web_is_the_same_step(act, tmp_path):
    item = {"type": "webSearch", "id": "ws-1", **ACTS[act][0]}
    begun, (call, answer) = app_server({**item, "query": "", "results": None}, "started", tmp_path), app_server(item, "completed", tmp_path)
    assert [event.kind for event in begun] == ["other"]
    is_step(call, answer, act, "ws-1")
    assert len({event.event_id for event in (*begun, call, answer)}) == 3


@pytest.mark.parametrize(("query", "action", "expected"), [
    ("a kettle", "search", ("WebSearch", "query='a kettle'")),
    ("https://example.org/0", "other", ("WebFetch", "url='https://example.org/0'")),
    ("'tea'", "other", ("WebFetch", "prompt='find: tea'")),
    ("", "other", None),
    ("what is this", "other", None),
])
def test_with_no_session_file_the_printed_line_says_what_was_asked_and_no_link(query, action, expected):
    record(printed("exec-1", query, action))
    events = reg.read_events("r")[2:]
    if expected is None:   # it says nothing of what it did: the quiet line it was, still the model's
        assert [event.kind for event in events] == ["other"]
    else:
        assert [(event.kind, event.tool, event.tool_input, event.text) for event in events] == [("tool", *expected, ""), ("tool_result", *expected, "")]
    produced = TurnOutput()
    for event in reg.read_events("r"):
        produced.feed(event)
    assert produced.produced


CALL = {"server": "mail", "tool": "find", "arguments": {"query": "tea"}}
ENDS = {
    "answered": ({"status": "completed", "result": {"content": [{"type": "text", "text": "two"}, {"type": "image"}, {"type": "text", "text": "letters"}]}}, "two letters", "completed"),
    "answered as data": ({"status": "completed", "result": {"content": [], "structured_content": {"n": 2}}}, '{"n": 2}', "completed"),
    "refused": ({"status": "failed", "result": None, "error": {"message": "not signed in"}}, "not signed in", "failed"),
    "failed saying why": ({"status": "failed", "result": {"content": [{"type": "text", "text": "no such box"}]}, "error": None}, "no such box", "failed"),
}


@pytest.mark.parametrize("end", ENDS)
def test_a_call_to_a_server_is_a_step_in_both_modes(end, tmp_path):
    result, text, status = ENDS[end]
    record(*(json.dumps({"type": f"item.{stage}", "item": {"id": "item_2", "type": "mcp_tool_call", **CALL, **said}})
             for stage, said in (("started", {"status": "in_progress"}), ("updated", {"status": "in_progress"}), ("completed", result))))
    exec_steps = [event for event in reg.read_events("r") if event.kind in ("tool", "tool_result")]
    item = {"type": "mcpToolCall", "id": "item_2", **CALL}
    server_steps = [*app_server({**item, "status": "inProgress"}, "started", tmp_path), *app_server({**item, **result}, "completed", tmp_path)]
    for call, answer in (exec_steps, server_steps):
        assert (call.kind, call.tool, call.tool_input, call.tool_id, call.text, call.status) == ("tool", "mcp__mail__find", "query='tea'", "item_2", "", "running")
        assert (answer.kind, answer.tool, answer.tool_id, answer.text, answer.status) == ("tool_result", "mcp__mail__find", "item_2", text, status)


def test_searches_side_by_side_and_after_a_resume_keep_their_own_links():
    record(printed("exec-1", "a kettle"), printed("exec-2", "a teapot"))
    keep(("exec-2", {"query": "a teapot", "action": {"type": "search", "query": "a teapot"}, "results": links(2)}), ("exec-1", ACTS["a search"][0]))
    record(json.dumps({"type": "thread.started", "thread_id": SESSION}), '{"type":"turn.started"}', printed("exec-3", "a cup"))
    keep(("exec-3", {"query": "a cup", "action": {"type": "search", "query": "a cup"}, "results": links(5)}))
    answers = {event.tool_id: len(shown(event.text)) for event in reg.read_events("r") if event.kind == "tool_result"}
    assert answers == {"exec-1": 15, "exec-2": 2, "exec-3": 5}


@pytest.mark.parametrize("act", ["a search", "a page opened", "a page that would not open", "a word looked for"])
def test_the_live_mirror_writes_what_a_whole_read_does_and_keeps_the_step_once_codex_removed_its_file(act):
    item = {**ACTS[act][0], "query": {"a word looked for": "'tea'"}.get(act, ACTS[act][0]["query"])}
    file = keep(("exec-1", item))
    record(printed("exec-1", item["query"], "search" if act == "a search" else "other"))
    reg.StreamMirror("r").refresh()
    live = written()
    reg.read_events("r")
    assert written() == live
    is_step(*reg.read_events("r")[-2:], act, "exec-1")
    file.unlink()
    record('{"type":"item.completed","item":{"id":"item_9","type":"agent_message","text":"Done."}}')
    for read in (lambda: reg.read_events("r"), reg.StreamMirror("r").refresh):
        read()
        assert written()[:len(live)] == live and written()[-1]["text"] == "Done."


def test_an_old_record_read_again_gains_its_step_and_moves_no_other_time(monkeypatch):
    """The release before wrote one quiet line where this one writes a call and its answer."""
    said = '{"type":"item.completed","item":{"id":"item_9","type":"agent_message","text":"Done."}}'
    clock = iter(range(1000, 2000))
    monkeypatch.setattr(reg.time, "time", lambda: float(next(clock)))
    with monkeypatch.context() as before:
        before.setattr(CodexProvider, "events", lambda self, line, ledger=None, kept=None: tuple(filter(None, [self.parse(line, ledger)])))
        for line in (printed("exec-1", "a kettle"), said):
            record(line)
            reg.read_events("r")
        old = {event["raw_index"]: event["at"] for event in written()}
        assert [event["kind"] for event in written()][-2:] == ["other", "text"] and len(set(old.values())) > 1
    keep(("exec-1", ACTS["a search"][0]))
    reg.read_events("r")
    assert [event["kind"] for event in written()][-3:] == ["tool", "tool_result", "text"]
    assert all(event["at"] == old[event["raw_index"]] for event in written())


def test_an_item_that_says_nothing_is_no_step():
    assert ItemStep.web({"query": "", "action": None, "results": None}) is None
    assert ItemStep.web({"query": 3, "action": {"type": "later"}, "results": "?"}) is None
