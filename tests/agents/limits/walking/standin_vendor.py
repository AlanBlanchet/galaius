"""The stand-in vendor program: answers like the Claude CLI's stream, and refuses on demand.

`python standin_vendor.py --model M` prints one turn of stream-json and exits as the plan says. The plan is the JSON file
named by `STANDIN_PLAN`: `{"<model or *>": {"<turn>": "<cause>"}}`; a turn is counted per session folder (`STANDIN_STATE`), so « the
Nth turn » is the Nth time any model was asked in that run. Causes: `pool` (a Fable-pool limit), `week` (the login's own window),
`overloaded` (a 529), `login_lost`, `network` (the CLI never reached the API), `refusal0` (the limit said as a finished answer, exit 0),
`codex_model` / `plan_model` / `invalid_model` (the model refused to the login, in Codex's, Claude Code's and Mistral's words). A turn the plan does not name works. `STANDIN_DELAY` seconds pass before a turn answers; with `STANDIN_WORK` it speaks first, so a refusal after it cuts a run that worked.
Never a real vendor, never an account: it reads and writes nothing but those two paths."""

import json
import os
import sys
import time
from datetime import UTC, datetime, timedelta

SAID = {
    "pool": "You've reached your Fable limit. Switch to another model, or manage usage credits at https://claude.ai/settings/usage.",
    "overloaded": "API Error: 529 Overloaded. This is a server-side issue, usually temporary — try again in a moment.",
    "login_lost": "Not logged in · Please run /login",
    "network": "API Error: Can't reach the API server — check your internet or DNS (ENOTFOUND)",
    # Its model refused to the login, each vendor's own words (`{model}` the model asked): Codex on a ChatGPT account (2026-12-09),
    # a Claude plan without that model, Mistral's API for a Free / Student key (2026-11-14).
    "codex_model": '{"type":"error","status":400,"error":{"type":"invalid_request_error","message":"The \'{model}\' model is not supported when '
                   'using Codex with a ChatGPT account.","code":"model_not_found","subreason":"model_not_in_accessible_catalog"}}',
    "plan_model": "There's an issue with the selected model ({model}). It may not exist or you may not have access to it. Run /model to pick a different model.",
    "invalid_model": '{"object":"error","message":"Invalid model: {model}","type":"invalid_model","param":null,"code":"1500"}',
}


def _week() -> str:
    reset = datetime.now(UTC) + timedelta(days=2)
    return f"You've hit your weekly limit · resets {reset:%b} {reset.day}, {reset.hour % 12 or 12}{'am' if reset.hour < 12 else 'pm'} (UTC)"


def main() -> int:
    model = sys.argv[sys.argv.index("--model") + 1] if "--model" in sys.argv else ""
    state = os.environ["STANDIN_STATE"]
    turn = (int(open(state).read()) if os.path.exists(state) else 0) + 1
    open(state, "w").write(str(turn))
    open(state + ".log", "a").write(f"{turn} {model}\n")
    plan = json.load(open(os.environ["STANDIN_PLAN"]))
    time.sleep(float(os.environ.get("STANDIN_DELAY", "0")))   # a refusal that comes after the launch's own probe window: the run is cut mid-work
    login = os.path.basename(os.environ.get("CLAUDE_CONFIG_DIR", "").rstrip("/"))   # a plan key `<model or *>@<login folder>` strikes one login only

    def struck(key: str) -> str | None:
        return (plan.get(key) or {}).get(str(turn)) or (plan.get(key) or {}).get("*")

    cause = struck(model) or struck(f"{model}@{login}") or struck(f"*@{login}") or struck("*")
    sys.stdout.write(json.dumps({"type": "system", "subtype": "init", "session_id": "vendor"}) + "\n")
    if cause is None:
        sys.stdout.write(json.dumps({"type": "assistant", "session_id": "vendor", "message": {"content": [{"type": "text", "text": f"turn {turn} on {model}"}]}}) + "\n")
        sys.stdout.write(json.dumps({"type": "result", "subtype": "success", "is_error": False, "session_id": "vendor", "result": f"turn {turn} on {model}"}) + "\n")
        return 0
    if os.environ.get("STANDIN_WORK"):   # it spoke before it was refused: a run that worked, resumed (never relaunched as a refused first turn)
        sys.stdout.write(json.dumps({"type": "assistant", "session_id": "vendor", "message": {"model": model, "content": [{"type": "text", "text": "working"}]}}) + "\n")
    said = _week() if cause == "week" else SAID.get(cause, SAID["pool"]).replace("{model}", model)
    sys.stdout.write(json.dumps({"type": "result", "subtype": "success" if cause == "refusal0" else "error", "is_error": cause != "refusal0",
                                 "session_id": "vendor", "result": said}) + "\n")
    return 0 if cause == "refusal0" else 1


if __name__ == "__main__":
    raise SystemExit(main())
