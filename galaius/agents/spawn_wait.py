"""The lean waiter of a spawn in line (`SpawnLine._hold`): a process of a few MB where `spawn_line`'s costs ~300.

A spawn waiting for a place used to be held by a full galaius process, 258-290 MB each (2026-11-20: 6 queued spawns,
~1.7 GB, on a PC whose agents' memory cap is what the line protects). Only the run that may start next needs the
real thing. This module imports the standard library alone: it reads the line's state (`#spawn-line.state`, written whole
at each change, read here with no lock) and the ready file its head publishes (`#spawn-ready.state`), and starts the
full waiter (`python -m galaius.agents.spawn_line RUN_ID --yields`) as its child once `verdict` says its run may be next.
That child decides as it always did (`SpawnLine._turn`); a wake that proves wrong costs one full process until it
looks, then it hands the place back (`SpawnLine.wait`, exit `YIELDED`) and this process sleeps again. Where the
runtime holds the native waiter (`rust/front`, `line wait`), that program waits instead of this one.

Who wakes (`verdict`): a run of a role no place nor the memory holds (`UNQUEUED_ROLES`, the deployer); the first run waiting
only for a place (the head: the one full waiter that stays); a run the head
published as startable ahead of the line (a child sharing its parent's place, or whose parent set its place aside); a run
held at launch (`Place.holds`) once the reopening its hold names has passed, or at once when a hold names none; every
run when no head has published for `STALE_SECONDS` (an older galaius's head never does, a dead head neither), which is the
former behaviour, one full waiter each.

Held at launch, a usage-limit hold is read here at its named reopening only: a login that reopened earlier (`quota.lifted_after`)
starts the run when that time comes. A hold naming none (the memory, a lost login) is looked at by a full waiter every `HOLD_RECHECK_SECONDS`. Windows and macOS: not exercised.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from typing import Literal

#: The line's figures (`galaius.config.place_rules.LineRules`, the native waiter's too), read here from their one file
#: with the standard library alone.
with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "place_rules.json"), "rb") as _rules:
    _RULES = json.load(_rules)
_LINE = _RULES["line"]
#: The roles neither a place nor the memory holds (`SpawnLine.unqueued_roles`' default): their waiter always wakes.
UNQUEUED_ROLES: frozenset[str] = frozenset(_RULES["unqueued_roles"])
#: How often a lean waiter, a full one, or a resume looks whether its turn came (`SpawnLine.wait`, `agent_queue.dispatch`).
POLL_SECONDS: float = _LINE["poll_seconds"]
#: A ready file (`SpawnLine._publish`) older than this names nobody: its head is gone.
READY_TTL: float = _LINE["ready_ttl_seconds"]
#: With no head publishing for this long since the lean waiter began, or since its last publication, every run wakes.
STALE_SECONDS: float = _LINE["stale_seconds"]
#: A run held by a cause naming no reopening (the memory, a lost login) is looked at by a full waiter this often.
HOLD_RECHECK_SECONDS: float = _LINE["hold_recheck_seconds"]
#: One held by the switch rule (a lower reading may end it before any reset), this often: a full waiter costs 2.5 s of CPU and
#: 94 MB to start (2026-11-28).
SWITCH_RECHECK_SECONDS: float = _LINE["switch_recheck_seconds"]
#: What the full waiter exits with when its run may not start yet and its waiter keeps the place: the waiter takes it back.
YIELDED: int = _LINE["yielded_exit"]

Verdict = Literal["gone", "wake", "sleep"]


def _entries(raw: bytes | None) -> list[dict] | None:
    """The line's places as dicts; None when the state is not JSON of a list (the full waiter judges)."""
    try:
        listed = json.loads(raw) if raw else []
    except ValueError:
        return None
    return [entry for entry in listed if isinstance(entry, dict)] if isinstance(listed, list) else None


def published(raw: bytes | None) -> tuple[float, frozenset[str]]:
    """The head's publication: when, and the runs it found startable ahead of the line; (0, none) when absent or unreadable."""
    try:
        said = json.loads(raw) if raw else {}
        at, ids = said.get("at"), said.get("ids")
        return (float(at), frozenset(str(run_id) for run_id in ids)) if isinstance(at, (int, float)) and isinstance(ids, list) else (0.0, frozenset())
    except (ValueError, AttributeError, TypeError):
        return 0.0, frozenset()


def verdict(places_raw: bytes | None, ready_raw: bytes | None, run_id: str, *, now: float, since: float) -> Verdict:
    """What the waiter of `run_id` does now: `gone` (its place is not waiting any more: nothing to hold), `wake` (a full
    waiter judges its turn), or `sleep`. `since`: when this waiter began, the earliest a missing head counts from."""
    places = _entries(places_raw)
    if places is None:
        return "wake"
    mine = next((place for place in places if place.get("run_id") == run_id), None)
    if mine is None or mine.get("state") != "waiting" or not isinstance(mine.get("spawn"), dict):
        return "gone"
    if mine.get("role") in UNQUEUED_ROLES and not mine.get("holds"):
        return "wake"
    if mine.get("said"):  # held at launch: any one hold lifting starts it, so it wakes at the earliest reopening named
        holds = [hold if isinstance(hold, dict) else {} for hold in mine.get("holds") or []]
        untils = [(hold.get("cause") or {}).get("until") for hold in holds]
        named = [until for until in untils if isinstance(until, (int, float))]
        # A reopening passed, or a cause naming none, is looked at again soon; a hold of the switch rule less often.
        soon = bool(named and now >= min(named)) or not holds or any(until is None and not hold.get("switch") for hold, until in zip(holds, untils))
        every = HOLD_RECHECK_SECONDS if soon else SWITCH_RECHECK_SECONDS if any(hold.get("switch") for hold in holds) else None
        return "wake" if every is not None and now - since > every else "sleep"
    head = next((place for place in places if place.get("state") == "waiting" and not place.get("said")), None)
    if head is not None and head.get("run_id") == run_id:
        return "wake"
    at, ready = published(ready_raw)
    if run_id in ready and now - at <= READY_TTL:
        return "wake"
    return "wake" if now - max(at, since) > STALE_SECONDS else "sleep"


def _seen(path: str) -> bytes | None:
    try:
        with open(path, "rb") as source:
            return source.read()
    except FileNotFoundError:
        return None


def wait(run_id: str, places_path: str, ready_path: str) -> int:
    """Hold `run_id`'s place until it may start, the full waiter its child meanwhile; the exit code ends the process."""
    since = time.time()
    while True:   # rate-bound: a full waiter starts only on a `wake` verdict, and sleeps POLL_SECONDS after each one that yields
        said = verdict(_seen(places_path), _seen(ready_path), run_id, now=time.time(), since=since)
        if said == "gone":
            return 0
        if said == "sleep":
            time.sleep(POLL_SECONDS)
            continue
        child = subprocess.run([sys.executable, "-P", "-m", "galaius.agents.spawn_line", run_id, "--yields", str(os.getpid())], check=False)
        if child.returncode != YIELDED:
            return child.returncode  # started, gone, or failed: its place says which
        since = time.time()
        time.sleep(POLL_SECONDS)


def main() -> None:
    if len(sys.argv) != 4:
        raise SystemExit("usage: python -m galaius.agents.spawn_wait RUN_ID PLACES_FILE READY_FILE")
    if sys.platform != "linux":  # Linux sees a runtime in use from /proc (`RuntimeStore.in_use`); the others only from this record
        from galaius.upgrade.store import Runtime, RuntimeStore

        RuntimeStore.default().register(Runtime.own(), os.getpid())
    raise SystemExit(wait(*sys.argv[1:]))


if __name__ == "__main__":
    main()
