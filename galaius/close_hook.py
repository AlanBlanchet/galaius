"""The hook a Claude agent turn runs as it ends (`Stop`): a close saying « RUNNING » with no run reporting back to it is
refused, with the reason (`galaius.agents.turns.running_claim.refusal`), so the agent dispatches the work or closes on
what is true. So is a close saying « DONE » while its folder's HEAD is on no remote and a child of the run passed it
(`galaius.agents.turns.unshipped`): only a close in such a folder (`unpushed`) pays for the records' read.

Called as `python -m galaius.close_hook RUN_ID` (`registry.close_hook`), with the hook's event on stdin. Standard library
only, like `galaius.inbox_hook`: it runs at every turn's end, and only a close stating RUNNING (`claimed`) pays for the
runtime's run records, read by `running_claim` in its own process. Refused at most `CAP` times in a row: a close the
agent keeps after that stands, never a turn looping on its own end."""

import json
import re
import subprocess
import sys
from pathlib import Path

CAP = 2
#: What the CLI's own small model may take to read a coordinator's closing message (`WAITS_CHECK`).
WAITS_SECONDS = 30
#: Put to the CLI's small model as a coordinator's turn ends (a `prompt` hook of `Stop`, `$ARGUMENTS` the hook's event): does the
#: closing message make the work wait for the person? Owner 2026-12-27, on an answer ending « Es-tu d'accord ? »: « je regarde pas
#: toujours le chat. Là ya une question important que je pourrais ne pas voir »; 2026-12-29, a conversation that read « Terminée » on
#: « ton feu vert pour corriger »: « where a user, on a page would think "oh, what do i do now ?" ». A turn sent back files its
#: question itself (`ask_owner`): what the app shows as waiting is always a question an agent asked, never words read in its answer.
#: Sent back once a turn at most (`stop_hook_active`); a model that does not answer lets the close stand.
WAITS_CHECK = """You check how one turn of an AI agent ends, in a conversation with the person it works for. The JSON below is the \
event of that ending; `last_assistant_message` is the agent's closing message, in any language.

$ARGUMENTS

Once this turn ends nothing happens until the person writes again, and the app shows them this conversation as finished, with nothing \
waiting for them. Only a question card the agent opens with its `ask_owner` tool shows there as waiting for their answer.

Answer {"ok": true} when `stop_hook_active` is true, when there is no closing message, when it is « [no reply] », or when it leaves the \
person nothing they must do for the work to go on: it gives a result, answers them, says a card or a file was sent, or offers things \
they may take or leave.

Answer {"ok": false, "reason": "<the reason below, word for word>"} only when the closing message makes the work wait for the person \
(it asks for an answer, a choice, a go-ahead or an approval before going on) or promises work for later while nothing is said to be at work.

The reason: TURN END CHECK (galaius runtime): your closing message leaves the person something to answer, or work promised that \
nothing is doing, in prose only. The app shows them this conversation as finished, nothing waiting for them: they may never see it. \
Do one of these now. What only they can decide: call `ask_owner` with the question, its context in `explanation` and the answers they \
can press, then end with exactly « [no reply] ». Anything else: decide it yourself, the reversible, conventional option, and do the \
work now, or dispatch it. If an open card already asks it, or nothing waits on them, end with exactly « [no reply] »."""
#: What the records' read may take; past it the close stands (the CLI's own limit for this hook is `TIMEOUT` + 15).
TIMEOUT = 45
#: A status cell or stamp line saying RUNNING, after a list mark or one label (« 1. », « Stamp: »), never the word inside
#: prose (« a RUNNING close never … ») nor a name it begins (`RUNNING-CHECK.md`).
STATUS = re.compile(r"(?:^|\|)[\s*_`>-]*(?:\d+[.)]\s*)?(?:[A-Za-z]+[*_`]*\s*:[\s*_`]*)?RUNNING[*_`]*(?:\s*[:(—|]|\s+-|\s*$)")


def claimed(text: str) -> tuple[str, ...]:
    """The lines of `text` stating RUNNING."""
    return tuple(line.strip() for line in text.splitlines() if STATUS.search(line))


DONE = re.compile(r"(?:^|\|)[\s*_`>-]*(?:\d+[.)]\s*)?(?:[A-Za-z]+[*_`]*\s*:[\s*_`]*)?DONE[*_`]*(?:\s*[:(—|]|\s+-|\s*$)")
#: What a `git` call of `unpushed` may take.
GIT_SECONDS = 10


def says_done(text: str) -> bool:
    """Whether a line of `text` states DONE, as `claimed` reads RUNNING."""
    return any(DONE.search(line) for line in text.splitlines())


def _git(cwd: str, *arguments: str) -> str | None:
    try:
        done = subprocess.run(["git", "-C", cwd, *arguments], capture_output=True, text=True, timeout=GIT_SECONDS, check=False)
    except Exception:   # noqa: BLE001 — a look at git that fails of any cause never turns a close into a crash: the close stands
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def unpushed(cwd: str | None) -> tuple[str, float] | None:
    """`cwd`'s HEAD commit and when it was made, when a remote is configured and no remote-tracking branch holds it (committed,
    delivered nowhere); None otherwise, or for a folder that is no repository."""
    if not cwd:
        return None
    head, made = _git(cwd, "rev-parse", "HEAD"), _git(cwd, "log", "-1", "--format=%ct", "HEAD")
    if not head or not made or not made.isdigit() or not _git(cwd, "remote"):
        return None
    return None if _git(cwd, "branch", "-r", "--contains", head) else (head, float(made))


def _run_folder(records: str, run_id: str) -> str | None:
    """The folder run `run_id` was started in, from its record; None when unreadable."""
    try:
        folder = json.loads((Path(records) / f"{run_id}.json").read_text(encoding="utf-8")).get("cwd")
    except (OSError, ValueError, AttributeError):
        return None
    return folder if isinstance(folder, str) else None


def _closing_words(event: dict) -> str:
    """The turn's last words: the event's, else the newest assistant text of its transcript."""
    if isinstance(said := event.get("last_assistant_message"), str):
        return said
    try:
        lines = Path(str(event.get("transcript_path") or "")).read_text(encoding="utf-8").splitlines()
    except OSError:
        return ""
    for raw in reversed(lines):
        try:
            entry = json.loads(raw)
        except ValueError:
            continue
        content = (entry.get("message") or {}).get("content") if isinstance(entry, dict) and entry.get("type") == "assistant" else None
        texts = [part.get("text", "") for part in content or () if isinstance(part, dict) and part.get("type") == "text"]
        if any(texts):
            return "\n".join(texts)
    return ""


def main() -> None:
    try:
        event = json.load(sys.stdin)
    except ValueError:
        return
    if not isinstance(event, dict):
        return
    words = _closing_words(event)
    run_id, records = sys.argv[1], sys.argv[2]
    # A DONE close is judged where the turn ended, else where the run was started: ending the turn in another folder strips nothing.
    where = next((cwd for cwd in (event["cwd"] if isinstance(event.get("cwd"), str) else None, _run_folder(records, run_id))
                  if says_done(words) and unpushed(cwd)), None)
    if not claimed(words) and where is None:
        return
    count = Path(records) / f"{run_id}.close-refusals"
    said = count.read_text().strip() if event.get("stop_hook_active") and count.is_file() else ""
    refused = int(said) if said.isdigit() else 0
    if refused >= CAP:
        count.unlink(missing_ok=True)
        return
    try:
        reason = subprocess.run([sys.executable, "-P", "-m", "galaius.agents.turns.running_claim", run_id, *([where] if where else [])], input=words,
                                capture_output=True, text=True, timeout=TIMEOUT, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError) as error:
        raise SystemExit(f"galaius: the RUNNING close was not checked: {error}")
    if not reason:
        count.unlink(missing_ok=True)
        return
    count.write_text(str(refused + 1))
    print(json.dumps({"decision": "block", "reason": reason}))


if __name__ == "__main__":
    main()
