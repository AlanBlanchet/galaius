"""The stand-in for a program whose provider never answers: one turn in the words and lines of a real one, each recorded against a
local server that stays silent or hangs up (Claude Code 2.1.351, Codex 0.155.1, Vibe 3.1.0).

`python standin_silent.py PROGRAM PROMPT`: the plan is the JSON list in the file `SILENT_PLAN` names, one word per turn: `silent` (its
provider never answers), `hung_up` (Codex: it drops the request), `after_tool`, `after_mcp` (Codex), `after_thinking`, `after_text` (the same sentence once the turn did
something), `ok` (it answers with the turn's number). Past the list: `ok`. Each prompt is kept in `<plan>.asked`, one JSON string a line."""

import json
import os
import sys

NO_RESPONSE = ("API Error: No response from API (waited 6m, then 10m on the retry). If a proxy or gateway on your network holds responses until they "
               "complete, raise API_TIMEOUT_MS or CLAUDE_STREAM_FIRST_BYTE_TIMEOUT_MS to wait longer.")
CODEX = {"silent": "stream disconnected before completion: idle timeout waiting for SSE",
         "hung_up": "stream disconnected before completion: error sending request for url (http://127.0.0.1:9/v1/responses)"}
VIBE = "The model produced no output within 5 seconds"


def say(**line: object) -> None:
    sys.stdout.write(json.dumps(line) + "\n")


def claude(turn: int, how: str) -> int:
    def assistant(block: dict, model: str = "claude-x") -> None:
        say(type="assistant", session_id="s-1", message={"id": f"m{turn}", "model": model, "content": [block]})
    say(type="system", subtype="init", session_id="s-1", cwd="/w", tools=[])
    if how == "ok":
        assistant({"type": "text", "text": f"answer {turn}"})
        say(type="result", subtype="success", is_error=False, session_id="s-1", result=f"answer {turn}")
        return 0
    if how == "after_tool":
        assistant({"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}})
        say(type="user", session_id="s-1", message={"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "a"}]})
    elif how == "after_thinking":
        assistant({"type": "thinking", "thinking": "hm"})
    elif how == "after_text":
        assistant({"type": "text", "text": "Let me look."})
    assistant({"type": "text", "text": NO_RESPONSE}, model="<synthetic>")
    say(type="result", subtype="success", is_error=True, session_id="s-1", result=NO_RESPONSE)
    return 1


def codex(turn: int, how: str) -> int:
    say(type="thread.started", thread_id="s-1")
    say(type="item.completed", item={"id": "i0", "type": "error", "message": "Model metadata not found."})   # its own warning, no output
    say(type="turn.started")
    if how == "ok":
        say(type="item.completed", item={"id": "i1", "type": "agent_message", "text": f"answer {turn}"})
        say(type="turn.completed", usage={"input_tokens": 1, "cached_input_tokens": 0, "output_tokens": 1})
        return 0
    if how == "after_tool":
        call = {"id": "i1", "type": "command_execution", "command": "ls", "aggregated_output": "a", "exit_code": 0, "status": "completed"}
        say(type="item.started", item=call)
        say(type="item.completed", item=call)
    elif how == "after_thinking":
        say(type="item.completed", item={"id": "i1", "type": "reasoning", "text": "hm"})
    elif how == "after_mcp":
        say(type="item.completed", item={"id": "i1", "type": "mcp_tool_call", "server": "mail", "tool": "send", "status": "completed"})
    elif how == "after_text":
        say(type="item.completed", item={"id": "i1", "type": "agent_message", "text": "Let me look."})
    said = CODEX.get(how, CODEX["silent"])
    say(type="error", message=f"Reconnecting... 1/1 ({said})")
    say(type="error", message=said)
    say(type="turn.failed", error={"message": said})
    return 1


def vibe(turn: int, how: str) -> int:
    say(type="message", role="user", sessionId="s-1", content=[])
    if how == "after_tool":
        say(type="effect", sessionId="s-1", id="e1", title="bash", state={"status": "completed", "outputText": "a"})
    if how in ("ok", "after_text"):
        say(type="message", role="assistant", sessionId="s-1", generationStatus="completed", content=[{"type": "text", "text": f"answer {turn}"}])
    if how == "ok":
        say(type="galaius.turn_end", sessionId="s-1", outcome="finished", error=None, stop_reason=None, usage={"input_tokens": 1, "output_tokens": 1})
        return 0
    say(type="galaius.turn_end", sessionId="s-1", outcome="infrastructure_failure", error={"message": VIBE, "code": "backend_error"}, stop_reason=None,
        usage={"input_tokens": 0, "output_tokens": 0})
    return 2


if __name__ == "__main__":
    asked = os.environ["SILENT_PLAN"] + ".asked"
    with open(asked, "a", encoding="utf-8") as kept:
        kept.write(json.dumps(sys.argv[2]) + "\n")
    with open(asked, encoding="utf-8") as kept:
        number = sum(1 for _ in kept)
    with open(os.environ["SILENT_PLAN"], encoding="utf-8") as plan:
        hows = json.load(plan)
    raise SystemExit({"claude": claude, "codex": codex, "mistral": vibe}[sys.argv[1]](number, hows[number - 1] if number <= len(hows) else "ok"))
