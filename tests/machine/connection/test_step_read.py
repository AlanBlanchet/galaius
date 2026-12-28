"""A call of a run read whole from its PC: for every line of a run's stream that says a call or its answer, a read at that
line's instant gives the call it says, with what it was given and what it answered as its program wrote them."""

import json
from pathlib import Path
from uuid import uuid4

import pytest
from galaius_core import MACHINE_STEP_PART

from galaius.agents import recorded_calls
from galaius.agents import registry as reg
from galaius.machine.web_runs import WebRun
from tests.machine.test_machine_agents import _agents, _answer, _request, base  # noqa: F401  (`base`: the fixture)

LONG = "".join(chr(0x61 + n % 26) if n % 89 else "é\n" for n in range(2 * MACHINE_STEP_PART + 4321))
COMMAND = "printf %s " + "y" * 9000


def claude(*blocks: dict, role: str = "assistant") -> dict:
    return {"type": role, "message": {"id": f"m{uuid4().hex[:6]}", "content": list(blocks)}, "session_id": "s"}


def use(call: str, tool: str, **given: object) -> dict:
    return claude({"type": "tool_use", "id": call, "name": tool, "input": given})


def result(call: str, content: object, failed: bool = False) -> dict:
    return claude({"type": "tool_result", "tool_use_id": call, "content": content, "is_error": failed}, role="user")


def item(stage: str, call: str, kind: str, **said: object) -> dict:
    return {"type": f"item.{stage}", "item": {"id": call, "type": kind, **said}}


INIT = {"type": "system", "subtype": "init", "cwd": "/w", "tools": [], "session_id": "s"}
#: Each program's own stream, then every call it holds: (id, which call of that id, what it was given, what it answered or None).
RECORDS = {
    "claude": ([
        INIT,
        use("t-long", "Bash", command=COMMAND, description="print"), result("t-long", LONG),
        use("t-a", "Read", file_path="/w/a.py"), use("t-b", "Read", file_path="/w/b.py"),   # two calls made together
        result("t-a", [{"type": "text", "text": "one"}, {"type": "image", "source": {}}, {"type": "text", "text": "two"}]), result("t-b", "", failed=True),
        use("t-find", "ToolSearch", query="select:Read"),   # answered with blocks that hold no text: nothing, never a blank line a block
        result("t-find", [{"type": "tool_reference", "tool_name": "Read"}, {"type": "tool_reference", "tool_name": "Edit"}]),
        use("t-open", "Bash", command="sleep 9"),   # never answered: its run ended there
    ], [
        ("t-long", 0, json.dumps({"command": COMMAND, "description": "print"}), LONG),
        ("t-a", 0, json.dumps({"file_path": "/w/a.py"}), "one\n[image]\ntwo"), ("t-b", 0, json.dumps({"file_path": "/w/b.py"}), ""),
        ("t-find", 0, json.dumps({"query": "select:Read"}), ""), ("t-open", 0, json.dumps({"command": "sleep 9"}), None),
    ]),
    "codex": ([
        {"type": "thread.started", "thread_id": "s"}, {"type": "turn.started"},
        item("started", "item_0", "command_execution", command=COMMAND, status="in_progress"),
        item("completed", "item_0", "command_execution", command=COMMAND, aggregated_output=LONG, exit_code=0, status="completed"),
        item("started", "item_1", "command_execution", command="sleep 9", status="in_progress"),   # cut with its turn
        {"type": "turn.started"},
        item("started", "item_0", "command_execution", command="ls", status="in_progress"),   # its ids start again
        item("completed", "item_0", "command_execution", command="ls", aggregated_output="a\nb", exit_code=0, status="completed"),
        item("started", "item_1", "mcp_tool_call", server="mail", tool="find", arguments={"query": "tea"}, status="in_progress"),
        item("completed", "item_1", "mcp_tool_call", server="mail", tool="find", arguments={"query": "tea"}, status="completed",
             result={"content": [{"type": "text", "text": "two letters"}]}),
        item("completed", "item_2", "file_change", changes=[{"path": "/w/a.py", "kind": "update"}], status="completed"),
        item("completed", "exec-1", "web_search", query="a kettle", action={"type": "search"}),
    ], [
        ("item_0", 0, COMMAND, LONG), ("item_1", 0, "sleep 9", None), ("item_0", 1, "ls", "a\nb"),
        ("item_1", 1, json.dumps({"query": "tea"}), "two letters"), ("item_2", 0, json.dumps([{"path": "/w/a.py", "kind": "update"}]), "completed"),
        ("exec-1", 0, json.dumps({"query": "a kettle"}), ""),
    ]),
}


@pytest.fixture
def clock(monkeypatch):
    """The stream's clock: two lines read together share their instant, as a busy run's do."""
    ticks = iter(1000.0 + n + n / 8 for n in range(10_000))
    monkeypatch.setattr(reg.time, "time", lambda: next(ticks))


def recorded(agents, program: str, tmp_path: Path, raw: bool = True) -> str:
    """A run of `program` the web may read, its stream written by galaius's own reader from `RECORDS`; `raw` false: its program's own stream gone since."""
    run_id = str(uuid4())
    reg.save_run(reg.AgentRun(run_id=run_id, provider=program, name="r", cwd=str(tmp_path), started_at=1.0, exit_code=0))
    agents.runs.add(WebRun(run_id=run_id, root="project"))
    lines = RECORDS[program][0]
    for first in range(0, len(lines), 2):   # read as it is written, two lines at a time
        with reg.raw_events_path(run_id).open("a") as stream:
            stream.write("".join(json.dumps(line) + "\n" for line in lines[first:first + 2]))
        reg.read_events(run_id)
    if not raw:
        reg.raw_events_path(run_id).unlink()
    recorded_calls._kept.clear()
    return run_id


def said(agents, run_id: str, at: float, call: str) -> tuple[str, str | None, tuple[bool, bool | None]]:
    """Call `call` as a read at `at` gives it, each long text joined from its parts."""
    first, = _answer(agents, _request("step", run_id=run_id, at=at, call=call)).calls
    assert first in _answer(agents, _request("step", run_id=run_id, at=at)).calls
    texts = []
    for output, part in ((False, first.input), (True, first.output)):
        if part is None:
            texts.append(None)
            continue
        text = part.text
        while len(text) < part.size:
            more = _answer(agents, _request("step", run_id=run_id, at=at, call=call, output=output, offset=len(text))).calls[0]
            text += (more.output if output else more.input).text
            assert (more.input if output else more.output or more.input).text == "" or not output and more.output is not None
        texts.append(text)
    return texts[0], texts[1], (first.input.whole, None if first.output is None else first.output.whole)


def lines_of(run_id: str) -> list[dict]:
    return [json.loads(line) for line in reg.events_path(run_id).read_text().split("\n") if line]   # a line may hold U+2028, which `splitlines` cuts at


@pytest.mark.parametrize("program", RECORDS)
def test_every_line_of_a_call_reads_that_call_whole_at_its_instant(base, tmp_path, clock, program):  # noqa: F811
    agents = _agents(base, tmp_path)
    run_id = recorded(agents, program, tmp_path)
    seen: dict[str, int] = {}
    asked = 0
    for line in lines_of(run_id):
        if line["kind"] not in ("tool", "tool_result"):
            if line["kind"] == "started":
                opened: set[str] = set()
            continue
        call = line["tool_id"]
        if call not in opened:   # its first line in this turn, its answer's when its program never said it began
            opened.add(call)
            seen[call] = seen.get(call, -1) + 1
        given, answer = next((given, answer) for name, nth, given, answer in RECORDS[program][1] if (name, nth) == (call, seen[call]))
        got = said(agents, run_id, line["at"], call)
        assert got == (given, answer, (True, None if answer is None else True)), (call, seen[call], line["kind"])
        named = next(found for found in _answer(agents, _request("step", run_id=run_id, at=line["at"])).calls if found.call == call)
        assert json.dumps(line, separators=(",", ":"), ensure_ascii=False) in [json.dumps(json.loads(one), separators=(",", ":"), ensure_ascii=False) for one in named.lines] or line["kind"] == "tool"
        assert json.loads(named.lines[0])["tool_id"] == call and len(named.lines) in ((1,) if answer is None else (1, 2))
        asked += 1
    assert asked >= 2 * len(RECORDS[program][1]) - 2 and sum(seen.values()) + len(seen) == len(RECORDS[program][1])


@pytest.mark.parametrize("program", RECORDS)
def test_a_record_whose_program_stream_is_gone_reads_the_short_form_and_says_so(base, tmp_path, clock, program):  # noqa: F811
    agents = _agents(base, tmp_path)
    run_id = recorded(agents, program, tmp_path, raw=False)
    long_call = "t-long" if program == "claude" else "item_0"
    first = next(line for line in lines_of(run_id) if line["kind"] == "tool")
    given, answer, whole = said(agents, run_id, first["at"], long_call)
    assert whole == (False, False) and given == first["tool_input"] and len(answer) < 3000 and "chars)" in answer
    short = next(line for line in lines_of(run_id) if line["kind"] == "tool" and "sleep 9" in line["tool_input"])
    assert said(agents, run_id, short["at"], short["tool_id"])[2] == (True, None)


def test_a_message_the_run_sent_reads_whole_and_an_instant_with_no_call_reads_nothing(base, tmp_path, clock):  # noqa: F811
    agents = _agents(base, tmp_path)
    run_id = recorded(agents, "claude", tmp_path)
    other = str(uuid4())
    reg.save_run(reg.AgentRun(run_id=other, provider="claude", name="o", cwd=str(tmp_path), started_at=1.0, exit_code=0))
    words = "Please check b.py. " * 400
    reg.record_message(from_run=run_id, to_run=other, text=words)
    reg.read_events(run_id)
    sent = next(line for line in lines_of(run_id) if line["kind"] == "message")
    found = _answer(agents, _request("step", run_id=run_id, at=sent["at"])).calls
    assert [(json.loads(call.lines[0])["kind"], call.input.text, call.output) for call in found if call.call == sent["event_id"]] == [("message", words.strip(), None)] \
        or [call.input.text.strip() for call in found if call.call == sent["event_id"]] == [words.strip()]
    text = next(line for line in lines_of(run_id) if line["kind"] == "started")
    assert all(json.loads(call.lines[0])["kind"] != "started" for call in _answer(agents, _request("step", run_id=run_id, at=text["at"])).calls)
    assert _answer(agents, _request("step", run_id=run_id, at=5.0)).calls == ()
    assert _answer(agents, _request("step", run_id=run_id, at=lines_of(run_id)[1]["at"], call="no-such-call", offset=3)).calls == ()


def test_an_instant_is_searched_whole_never_by_its_first_digits(base, tmp_path, clock, monkeypatch):  # noqa: F811
    """Every instant of a stream opens with the same digits: a read at instant 1 parses none of its lines."""
    agents = _agents(base, tmp_path)
    run_id = recorded(agents, "claude", tmp_path)
    parsed: list[bytes] = []
    holding = recorded_calls._Lines.holding

    def counted(self, needle, *where, **how):
        for found in holding(self, needle, *where, **how):
            parsed.append(needle)
            yield found
    monkeypatch.setattr(recorded_calls._Lines, "holding", counted)
    for instant in (1.0, 10.0, 100.0):
        assert _answer(agents, _request("step", run_id=run_id, at=instant)).calls == () and parsed == [], instant
    first = next(line for line in lines_of(run_id) if line["kind"] == "tool")
    assert _answer(agents, _request("step", run_id=run_id, at=first["at"])).calls and parsed


def test_an_answer_carries_no_more_than_its_size_and_says_it_holds_more(base, tmp_path, clock, monkeypatch):  # noqa: F811
    agents = _agents(base, tmp_path)
    run_id = recorded(agents, "claude", tmp_path)
    together = next(line for line in lines_of(run_id) if line["kind"] == "tool" and line["tool_id"] == "t-b")   # read with t-a's answer
    both = _answer(agents, _request("step", run_id=run_id, at=together["at"]))
    assert [call.call for call in both.calls] == ["t-a", "t-b"] and not both.truncated
    monkeypatch.setattr(recorded_calls, "ANSWER_BYTES", 1)
    recorded_calls._kept.clear()
    cut = _answer(agents, _request("step", run_id=run_id, at=together["at"]))
    assert [call.call for call in cut.calls] == ["t-a"] and cut.truncated, "its first call always, and that it holds others"
    named = _answer(agents, _request("step", run_id=run_id, at=together["at"], call="t-b"))
    assert [call.call for call in named.calls] == ["t-b"] and not named.truncated, "a call left out is read by its id"


#: What the platform takes in one message from a PC: past it the PC's link is dropped.
ONE_MESSAGE = 16 * 1024 * 1024


@pytest.mark.parametrize("letter", ["a", "é", "\U0001f600"])
def test_an_answer_is_weighed_in_the_bytes_it_is_written_in_whatever_its_letters(base, tmp_path, clock, letter):  # noqa: F811
    agents = _agents(base, tmp_path)
    run_id, text = str(uuid4()), letter * MACHINE_STEP_PART
    reg.save_run(reg.AgentRun(run_id=run_id, provider="claude", name="r", cwd=str(tmp_path), started_at=1.0, exit_code=0))
    agents.runs.add(WebRun(run_id=run_id, root="project"))
    reg.raw_events_path(run_id).write_text("".join(json.dumps(line) + "\n" for line in (
        INIT, *(line for n in range(4) for line in (use(f"t-{n}", "Write", content=text), result(f"t-{n}", text))))))
    reg.read_events(run_id)
    recorded_calls._kept.clear()
    answer = _answer(agents, _request("step", run_id=run_id, at=next(line for line in lines_of(run_id) if line["kind"] == "tool")["at"]))
    sent = len(json.dumps({"type": "agent_answer", "result": answer.model_dump(mode="json")}))   # as `machine.connection.answers` sends it
    carried = [len(json.dumps(call.model_dump(mode="json"))) for call in answer.calls]
    assert sent < ONE_MESSAGE and answer.truncated and carried, (sent, len(carried))
    assert len(carried) == 1 or sum(carried) <= recorded_calls.ANSWER_BYTES, "past its first call, never more than its size"
    assert sum(carried) + carried[0] > recorded_calls.ANSWER_BYTES, "and no call left out that fitted (each weighs the same here)"


def test_an_id_its_program_gives_again_each_turn_reads_its_own_turn_from_its_own_lines_only(base, tmp_path, clock, monkeypatch):  # noqa: F811
    agents, turns, run_id = _agents(base, tmp_path), 40, str(uuid4())
    reg.save_run(reg.AgentRun(run_id=run_id, provider="codex", name="r", cwd=str(tmp_path), started_at=1.0, exit_code=0))
    agents.runs.add(WebRun(run_id=run_id, root="project"))
    for turn in range(turns):   # Codex counts its items from `item_0` in every turn
        with reg.raw_events_path(run_id).open("a") as stream:
            stream.write("".join(json.dumps(line) + "\n" for line in (
                *([{"type": "thread.started", "thread_id": "s"}] if not turn else []), {"type": "turn.started"},
                item("started", "item_0", "command_execution", command=f"c{turn}", status="in_progress"),
                item("completed", "item_0", "command_execution", command=f"c{turn}", aggregated_output=f"turn {turn} " + "z" * 20_000, exit_code=0, status="completed"))))
        reg.read_events(run_id)
    program, read = type(recorded_calls.PROVIDERS["codex"]), []
    monkeypatch.setattr(program, "whole_texts", lambda self, line, kept=None, _whole=program.whole_texts: read.append(1) or _whole(self, line, kept))
    made = [line for line in lines_of(run_id) if line["kind"] == "tool"]
    assert len(made) == turns and len({line["at"] for line in made}) == turns
    for turn, line in enumerate(made):
        recorded_calls._kept.clear()
        call, = _answer(agents, _request("step", run_id=run_id, at=line["at"], call="item_0")).calls
        assert (call.input.text, call.input.whole, call.output.whole, call.output.size) == (f"c{turn}", True, True, len(f"turn {turn} ") + 20_000)
        assert call.output.text.startswith(f"turn {turn} z")
    assert len(read) <= 2 * turns, "each read takes its call's own two lines, never the other turns'"


def test_a_run_the_web_may_not_read_is_refused_and_a_secret_of_this_pc_never_leaves(base, tmp_path, clock):  # noqa: F811
    agents = _agents(base, tmp_path, run_agents=False)   # agents off: what the web started stays readable
    agents = agents.model_copy(update={"environment": {**agents.environment, "FIXTURE_API_KEY": "fixture-secret-value-0001"}})
    run_id = str(uuid4())
    reg.save_run(reg.AgentRun(run_id=run_id, provider="claude", name="r", cwd=str(tmp_path), started_at=1.0, exit_code=0))
    reg.raw_events_path(run_id).write_text("".join(json.dumps(line) + "\n" for line in (
        INIT, use("t-env", "Bash", command="echo fixture-secret-value-0001"), result("t-env", "x" * 3000 + " fixture-secret-value-0001 end"))))
    reg.read_events(run_id)
    call = next(line for line in lines_of(run_id) if line["kind"] == "tool")
    with pytest.raises(PermissionError, match="not started from the web"):
        _answer(agents, _request("step", run_id=run_id, at=call["at"]))
    agents.runs.add(WebRun(run_id=run_id, root="project"))
    given, answer, _whole = said(agents, run_id, call["at"], "t-env")
    assert "fixture-secret-value" not in given + answer and answer.endswith("••• end") and len(answer) > 3000


def every_form(secret: str, deep: int = 5) -> set[str]:
    """`secret` as it is and as JSON writes it inside a string, up to `deep` times over: in ASCII or not, the characters HTML
    reads by their number or not, as its writers differ."""
    forms = level = {secret}
    for _ in range(deep):
        level = {json.dumps(form, ensure_ascii=ascii)[1:-1] for form in level for ascii in (True, False)}
        level |= {form.replace("<", "\\u003C").replace("&", "\\u0026").replace("'", "\\u0027") for form in level}
        forms = forms | level
    return forms


@pytest.mark.parametrize("secret", ["plain-fixture-0001", 'quo"te-fixture-0001', "back\\slash-fixture-01", "line-one-fixture\nline-two-fixture", "accentué-fixture-01",
                                    "tab\tand\u2028odd-\U0001f600-fixture", '"edge-fixture-0001\\', "sl/ash<&>'-fixture-01"])
def test_a_secret_never_leaves_in_any_form_json_writes_it_in_a_call_s_texts_or_a_run_s_lines(base, tmp_path, clock, secret):  # noqa: F811
    agents = _agents(base, tmp_path)
    agents = agents.model_copy(update={"environment": {**agents.environment, "FIXTURE_API_KEY": secret}})
    run_id = str(uuid4())
    reg.save_run(reg.AgentRun(run_id=run_id, provider="claude", name="r", cwd=str(tmp_path), started_at=1.0, exit_code=0))
    agents.runs.add(WebRun(run_id=run_id, root="project"))
    nested = json.dumps({"file": json.dumps({"key": secret})})   # a file of JSON written by a call: the secret written three times over
    reg.raw_events_path(run_id).write_text("".join(json.dumps(line) + "\n" for line in (
        INIT, use("t-1", "Bash", command=f"use {secret} now"), result("t-1", f"got {secret} " + "x" * 3000),
        use("t-2", "Write", content=nested), result("t-2", f"wrote {nested}"))))
    reg.read_events(run_id)
    recorded_calls._kept.clear()
    forms, at = every_form(secret), next(line for line in lines_of(run_id) if line["kind"] == "tool")["at"]
    assert any(form in reg.events_path(run_id).read_text() for form in forms), "the record on this computer holds it"
    first, second = _answer(agents, _request("step", run_id=run_id, at=at)).calls
    for call in (first, second):
        for text in (call.input.text, call.output.text, *call.lines):
            assert not [form for form in forms if form in text], text[:300]
        assert all(json.loads(line)["kind"] in ("tool", "tool_result") for line in call.lines), "a masked line still reads"
    assert json.loads(first.input.text) == {"command": "use ••• now"} and first.output.text.startswith("got ••• xxx")
    assert json.loads(json.loads(json.loads(second.input.text)["content"])["file"]) == {"key": "•••"}, "masked where it stands, the rest whole"
    tail = _answer(agents, _request("tail", run_id=run_id, cursor=0)).lines
    assert len(tail) >= 4 and not [form for form in forms for line in tail if form in line], "the lines a run shows, too"
    assert [json.loads(line)["kind"] for line in tail].count("tool") == 2


def test_a_secret_that_is_json_itself_never_leaves_where_a_command_printed_it_whole(base, tmp_path, clock):  # noqa: F811
    """A service account's file kept in a variable, printed by a command: the call's output is that JSON, as it is."""
    key = "-----BEGIN " + "PRIVATE KEY-----\\nFIXTUREfixture0123456789\\n-----END " + "PRIVATE KEY-----\\n"   # in parts, a made-up body: no key of anyone
    secret = '{"type": "service_account", "private_key": "' + key + '"}'
    agents = _agents(base, tmp_path)
    agents = agents.model_copy(update={"environment": {**agents.environment, "FIXTURE_CREDENTIALS": secret}})
    run_id = str(uuid4())
    reg.save_run(reg.AgentRun(run_id=run_id, provider="claude", name="r", cwd=str(tmp_path), started_at=1.0, exit_code=0))
    agents.runs.add(WebRun(run_id=run_id, root="project"))
    reg.raw_events_path(run_id).write_text("".join(json.dumps(line) + "\n" for line in (
        INIT, use("t-1", "Bash", command="echo $FIXTURE_CREDENTIALS"), result("t-1", secret), use("t-2", "Bash", command="env"), result("t-2", f"A=1\nFIXTURE_CREDENTIALS={secret}\n"))))
    reg.read_events(run_id)
    recorded_calls._kept.clear()
    at = next(line for line in lines_of(run_id) if line["kind"] == "tool")["at"]
    printed, listed = _answer(agents, _request("step", run_id=run_id, at=at)).calls
    for call in (printed, listed):
        assert not [text for text in (call.input.text, call.output.text, *call.lines) if "FIXTURE" in text.replace("FIXTURE_CREDENTIALS", "")]
        assert all(json.loads(line)["kind"] in ("tool", "tool_result") for line in call.lines), "a masked line still reads"
    assert json.loads(printed.output.text) == "•••" and listed.output.text == "A=1\nFIXTURE_CREDENTIALS=•••\n"
    tail = _answer(agents, _request("tail", run_id=run_id, cursor=0)).lines
    assert len(tail) >= 4 and not [line for line in tail if "FIXTURE" in line.replace("FIXTURE_CREDENTIALS", "")], "the lines a run shows, too"
