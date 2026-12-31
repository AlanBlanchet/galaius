"""What a vendor said about its own quota, remembered past the run that heard it.

A quota refusal is a fact about the ACCOUNT for a period, not about one launch: the model that
answered "you've reached your Fable limit" answers the same thing to the next agent a second
later. Without a memory, every launch pays the same tax — spawn, wait, die at $0.00, fall
through — and a refusal arriving after the probe's window kills the run outright (#181).

So the refusal is written down, and a model under cooldown is passed over BEFORE anything is
spawned — to the END of the ranked walk: it is tried only once every other candidate refused or
could not start, because a stale note must never be the reason an agent cannot run.

How LONG is earned, never read off the vendor alone. The instant a refusal names (`resetsAt`) is
when the period RESETS, an upper bound: a rolling window reopens as old usage ages out — a
seven-day refusal on 2026-10-04 06:54Z named 2026-10-05 22:00Z while the same account served the
same model again hours later, and the remembered block kept it benched 39 h. So one refusal
blocks for at most `DEFAULT_COOLDOWN`; a model refused AGAIN right after its block ended is
blocked twice as long, and so on — never past what the vendor named, never past seven days. A
model coming off a block is tried with a longer startup look (`PROBATION_WINDOW`), so a late
refusal falls through to the next candidate instead of killing the run; and any sign the model
serves again (a turn it wrote, a run that finishes) clears the memory at once.

All of it is kept in ONE typed record per provider login (`LoginUsage`, file `quota-usage.json`): what the vendor refused for
that login's models and model families, whether the login as a whole takes turns, and when it last answered — so a resume asks
one place which of his logins can take a turn (`agents.limits.walk`).
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, Self
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from galaius_core import POOL_WINDOWS, ShutEntry, ShutReason, UsageWindow
from pydantic import BaseModel, ConfigDict, Field

from galaius.agents.transport.events import instant
from galaius.host.atomic_file import replace_held_open
from galaius.host.file_lock import exclusive
from galaius.host.paths import UserPaths

#: A vendor CLI's own refusal for QUOTA or RATE LIMIT — provider-neutral by construction, keyed
#: on (provider, model) by the caller, so one shared pattern never needs to tell providers apart.
#: Claude Code: "You've reached your <model> limit. Switch to another model." Codex (source:
#: `codex-rs/protocol/src/error.rs`, `CodexErrorDetails::UsageLimitReached` display strings,
#: verified 2026-09-21): "You've hit your usage limit[. ...]", "You hit your spend cap...", "Your
#: workspace is out of credits." — worded with "hit", not "reached", so the Claude line alone
#: would miss it. OpenAI's real API body (litellm `RateLimitError.message`, verified 2026-09-21
#: against OpenAI's own GitHub issue threads + docs —
#: `~/.github/research/openai-429-insufficient-quota-message-2026-09.md`): "You exceeded your
#: current quota..." (EXCEEDED before QUOTA — the literal substring "quota exceeded" would miss
#: it), and its newer per-org/per-project 429s speak in THIRD person — "Your organization/project
#: reached ITS ... limit", "Your organization has no prepaid credits remaining" — never "reached
#: YOUR", so a pattern anchored only on second person misses those too. `ServerOverloaded`
#: ("Selected model is at capacity") and a plain rate-limit-per-minute notice ("You are sending
#: requests too quickly") are deliberately excluded: transient load, not an account quota, and
#: do not deserve an hour cooldown.
#: The vendor refusing this MODEL for this account's kind of access — a subscription login that cannot
#: use an API-only model ("The 'gpt-6-astra' model is not supported when using Codex with a ChatGPT
#: account."), an account without access to a model. Not a quota: a fact about the LOGIN, remembered
#: against that login (`record_unsupported`) for `UNSUPPORTED_RECHECK`, and never retried as a last
#: resort the way a model under a quota block is.
#: Claude Code's line for a model id its vendor no longer serves this account: « There's an issue with the selected model
#: (claude-opus-4-7-20260416). It may not exist or you may not have access to it. » It is also an `UNSUPPORTED` refusal
#: (read before: a start answered by it was no refusal at all and ran dead, 2026-09-22), and beyond the login's day it
#: takes the model out of every ranking until its catalogue entry changes (`withdraw`).
WITHDRAWN = re.compile(r"issue with the selected model\b[^\n]{0,120}?\bmay not exist", re.IGNORECASE)
UNSUPPORTED = re.compile(
    rf"{WITHDRAWN.pattern}"
    r"|model is not supported when using"
    r"|not supported when using .{0,60}account"
    r"|does not have access to (?:the )?model"
    r"|model_not_found"
    r"|you do not have access to .{0,80}\bmodel\b"
    # Mistral's chat API (2026-11-14, a Free / Student key asked `mistral-large-3`): « Invalid model: <id> », type `invalid_model`.
    r"|\binvalid[ _]model\b",
    re.IGNORECASE,
)
REFUSAL = re.compile(
    r"reached (?:your|its) .{0,80}\b(limit|quota)\b"
    r"|exceeded (?:your|its) current quota"
    r"|no prepaid credits remaining"
    # Both apostrophes: Codex renders its own refusal with a CURLY one ("You’ve hit your
    # usage limit"), which the straight-quote pattern missed entirely — a refusal nobody
    # recognises has no window to read and no cooldown at all.
    r"|(?:you(?:['’]ve|r| have)?|your workspace) (?:hit|is out of credits)"
    r"[^\n]{0,80}?\b(usage limit|spend cap|credits)\b"
    # Claude Code's own refusal names the pool, not "usage": « You've hit your weekly limit ·
    # resets 9pm (Europe/Paris) » (every quota-failed run on record, 2026-10).
    # Anchored on its « · resets » tail: a child QUOTING the words (reading this file) is no refusal.
    r"|you(?:['’]ve| have) hit your [\w -]{0,20}\blimit\s*[·•]\s*resets\b"
    # galaius's own launcher, passing over a model whose recorded window is still open.
    r"|\bquota intent: \S+ is still exhausted;"
    r"|usage limit reached"
    r"|quota exceeded"
    r"|switch to another model"
    # A vendor's own rate-limit line only counts when it says the request was REFUSED: a healthy
    # child opens its stream with `rate_limit_info: {"status":"allowed"}`, and reading that as a
    # refusal skipped every candidate on the list.
    r"|rate[ _-]?limit(?:ed)?\b[^\n]{0,80}?\b(exceeded|rejected|reached)"
    r"|\"status\"\s*:\s*\"rejected\""
    # galaius's OWN normalised rate-limit line (`providers.py`), which is all a downstream
    # reader gets once the vendor payload has been folded into an `AgentEvent`. It is also the
    # only line that still NAMES the exhausted window at that point, so failing to match it here
    # is what left the window unread and every refusal on a flat hour.
    r"|\blimit:\s*rejected\b",
    re.IGNORECASE,
)

#: Nominal length of each period a vendor NAMES in its own refusal, keyed on the vendor's literal
#: token. Anthropic's Claude Code writes these in `rate_limit_info.rateLimitType` and repeats them
#: as the keys of `rate_limit_info.unifiedWindows` — read off 1831 captured lines in
#: `~/.galaius/out/agents/*.raw.jsonl`, where the only values ever seen are these three.
#: `seven_day_overage_included` is the same seven-day period with the overage pool counted in:
#: every captured payload gives it and `seven_day` the SAME `resetsAt`, which is why it maps to
#: the same length rather than a guessed longer one.
#:
#: An UPPER bound on a block, like a named instant: a window cannot stay shut longer than itself.
WINDOWS: dict[str, float] = {
    "five_hour": 5 * 3600.0,
    "seven_day": 7 * 86400.0,
    "seven_day_overage_included": 7 * 86400.0,
    "seven_day_opus": 7 * 86400.0,
    "seven_day_sonnet": 7 * 86400.0,
}

#: The weekly pools Claude Code meters per MODEL FAMILY beside the account's whole week (`seven_day`), keyed on the vendor's
#: literal `rateLimitType` / `unifiedWindows` key, valued with the token every model id of that family carries. Primary source:
#: the installed Claude Code 2.1.319 names them `{seven_day_opus: "Opus limit", seven_day_sonnet: "Sonnet limit",
#: seven_day_overage_included: "Fable limit"}` and words the refusal « You've reached your Fable limit. Switch to another model »
#: (refusals on record pair that sentence with `seven_day_overage_included` at 100 % while `seven_day` was still under it).
#: A pool refused shuts that family on that login only: the login's other models, and every other login, still run. Never
#: read as the account's week (`WINDOWS` only gives its length).
POOLS: dict[str, str] = {"seven_day_opus": "opus", "seven_day_sonnet": "sonnet", "seven_day_overage_included": "fable"}
POOL_TOKENS = frozenset(POOLS.values())
#: Both wordings name the pool: « You've reached your Fable limit », and since 2026-12 « You've hit your Fable limit · resets Dec 27,
#: 8pm ». The second, read as the account's window, held the whole login: no Opus start for days (2026-12-21).
_POOL_IN_TEXT = re.compile(rf"\b(?:reached|hit) your (?:\w+ )?({'|'.join(sorted(POOL_TOKENS))}) limit", re.IGNORECASE)

#: Where a pool's reading stops new runs on its login, in percent: a weekly default. The
#: wire carries no pool window, so the account's own thresholds (`SubscriptionPolicy`) cannot hold it; this PC does, for this
#: one, overridable per machine through `POOL_STOP_ENV`.
POOL_STOP_PERCENT = 95.0
POOL_STOP_ENV = "GALAIUS_POOL_STOP_PERCENT"

#: The longest block ONE refusal earns; each refusal heard right after the previous block ended
#: doubles it. Overridable for one machine through `COOLDOWN_ENV`.
DEFAULT_COOLDOWN = 3600.0
COOLDOWN_ENV = "GALAIUS_QUOTA_COOLDOWN_SECONDS"

#: How long a model coming off a block gets to refuse at startup before a run commits to it — far
#: past a healthy launch's few seconds, paid only on that one launch. A vendor can take longer than
#: those few seconds to say "still refused", and that late refusal killed the run (#181).
PROBATION_WINDOW = 30.0

#: Added past an instant the vendor named, so the next launch does not race the boundary it was
#: just refused at: their clock and this machine's are not the same clock.
RESET_SLACK = 60.0
#: How far behind `now` a spoken bare-hour reset (« resets 5:20pm ») still names TODAY's: the vendor keeps
#: refusing right after the boundary it names (heard at 17:24), and a five-hour window never reopens a day later.
SPOKEN_PAST = 300.0

#: No period any of these vendors names is longer than seven days: no block is ever longer.
MAX_COOLDOWN = max(WINDOWS.values())

#: How long a model the vendor refused for a login stays passed over for that login before one launch
#: asks again (one refused start, a few seconds). Nothing about it reopens on the hour; it changes when
#: the vendor opens the model to that plan — which a login that reads the same across plans (Codex says
#: only « Logged in using ChatGPT ») cannot show — so the question is asked again daily.
UNSUPPORTED_RECHECK = 86400.0

#: Why a provider login takes no new turn on this computer (`login_pause`): its usage window refused one and named
#: when it reopens (`usage_limit`), or its program said the login was lost (`login_lost`).
PauseReason = Literal["usage_limit", "login_lost"]

#: The vendor refusing the CONVERSATION'S OWN SIZE, not the account: the prompt is past the model's
#: window, or the compaction that would have cut it down did not go through. A fact about THIS run's
#: context and about no model at all — every other model has the same window or a smaller one, so the
#: ranked walk a quota refusal earns is exactly the wrong answer to it (2026-10-23, the owner's main
#: conversation: « Prompt is too long · automatic compaction failed: You've hit your session limit ·
#: resets 5:20pm » benched opus-5.5, opus-5 and haiku-5.5 an hour each and resumed the conversation on
#: haiku, which Claude Code then refused to compact with — `{"model":"claude-haiku-5-5",
#: "query_source":"compact"}`). Read BEFORE `REFUSAL`, whose words such a line also carries: what the
#: vendor refused is the size, whatever pool it names in the same breath.
CONTEXT_FULL = re.compile(
    r"prompt is too long"
    r"|automatic compaction failed"
    r"|input length and `?max_tokens`? exceed"
    r"|exceeds? the (?:maximum|model's) context"
    r"|context (?:window|length) (?:is )?(?:full|exceeded)",
    re.IGNORECASE,
)

#: What a vendor refusal IS, as `classify` reads it: a fact about the account's quota, about this
#: login's access to that model, or about this conversation's own size. Each is recorded in its own
#: place and for its own length — the last in no place at all, there being no model to remember it against.
RefusalKind = Literal["quota_exceeded", "model_capability_unsupported", "context_exhausted", "overloaded"]

#: A vendor API that answered it could not take the turn now (`RunCut.overloaded`): the CLI's own sentence (Claude Code, recorded
#: 2026-11-23: « API Error: 529 Overloaded. This is a server-side issue, usually temporary ») or the vendor's error type. Never the
#: bare word « overloaded »: a tool's or a worker pool's own message says it too.
OVERLOADED = re.compile(r"\bAPI Error: (?:500|502|503|529)\b|\boverloaded_error\b", re.IGNORECASE)
#: How long a model the vendor's API overloaded is passed over on its login: the first refusal, then twice as long for each one in a
#: row, never past `OVERLOAD_BENCH_MAX`. A bench, never the earned hour (`Block.length`): the vendor recovers in minutes.
OVERLOAD_BENCH = 120.0
OVERLOAD_BENCH_MAX = 1800.0

#: Every key any of these vendors uses to say WHEN the exhausted period reopens, as an absolute
#: instant. Verified against primary sources 2026-09-22 (`.github/research/
#: llm-rate-limit-window-vocabulary-2026-09.md`): Anthropic's Claude Code writes `resetsAt` in
#: epoch seconds on its own stream; Codex writes `resetsAt` (app-server `RateLimitWindow`, serde
#: camelCase) and `resets_at` (core protocol), both epoch seconds, pinned at `rust-v0.155.1`;
#: Anthropic's HTTP API writes its `anthropic-ratelimit-*-reset` headers in RFC 3339. Both
#: spellings of each, because one vendor uses camelCase over its CLI and snake_case in payloads.
_RESET_AT_KEYS = ("resetsAt", "resets_at", "resetAt", "reset_at",
                  "anthropic-ratelimit-requests-reset", "anthropic-ratelimit-tokens-reset",
                  "anthropic-ratelimit-input-tokens-reset",
                  "anthropic-ratelimit-output-tokens-reset")

#: The same thing counted DOWN instead of named: seconds from now. `Retry-After` is documented in
#: seconds by both OpenAI and Anthropic; `resets_in_seconds` is Codex's own field, confirmed at
#: `rust-v0.46.0` and replaced by `resets_at` since.
#:
#: Deliberately absent, each for a stated reason rather than an oversight: `retry-after-ms`
#: (milliseconds — only the OpenAI SDK's PARSER is confirmed, not that any server emits it, and
#: reading a millisecond count as seconds would block a model for weeks); OpenAI's
#: `x-ratelimit-reset-requests` / `-tokens` family (Go duration strings like `6m0s`, and they
#: describe the per-minute rate limit `REFUSAL` deliberately excludes, not an account quota);
#: Codex's own "Try again at 3:45 PM" suffix (local display time, often without a date and always
#: without an offset — unparseable without guessing a zone, and the payload carries an epoch).
_RESET_IN_KEYS = ("resets_in_seconds", "resetsInSeconds", "retry_after", "retryAfter",
                  "retry-after", "Retry-After")

#: How long the exhausted period IS, stated by the vendor as a number of minutes instead of a
#: name — Codex's `windowDurationMins` (app-server) and `window_minutes` (core protocol), whose
#: real values are 300 and 10080. Better evidence than `WINDOWS` below, which only exists because
#: Anthropic names its periods instead of measuring them.
_WINDOW_MINUTES_KEYS = ("windowDurationMins", "window_minutes", "windowMinutes")


def _key_pattern(keys: tuple[str, ...], value: str) -> re.Pattern[str]:
    """One regex per key family, built FROM the key tuples above so a token is spelled once."""
    return re.compile(rf"(?:{'|'.join(re.escape(k) for k in keys)})\W{{0,4}}({value})",
                      re.IGNORECASE)


#: The same keys again, for a line too mangled to parse as JSON — `_child_output` reads the TAIL
#: of the child's stream, so the first line it hands over is routinely cut in half.
_RESET_AT_IN_TEXT = _key_pattern(_RESET_AT_KEYS, r"\d{9,11}")
_RESET_IN_IN_TEXT = _key_pattern(_RESET_IN_KEYS, r"\d{1,7}")
#: An ISO-8601 instant anywhere in the line — how galaius renders a reset into its own event
#: text, and how an HTTP-dated refusal spells one.
_ISO_INSTANT = re.compile(
    r"\b(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)")
#: A reset said the way a person reads it, in a named zone: « resets 9pm (Europe/Paris) », « resets
#: Oct 6, 12am (Europe/Paris) », « resets 3:30pm (UTC) », and in another year « resets Jan 3, 2027, 8pm (Europe/Paris) »
#: (Claude Code's own refusal line).
_RESET_SPOKEN = re.compile(
    r"\bresets\s+(?:(?P<month>[A-Za-z]{3})[a-z]*\s+(?P<day>\d{1,2}),?\s+(?:(?P<year>\d{4}),?\s+)?)?(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<half>am|pm)"
    r"\s*\((?P<zone>[A-Za-z_]+(?:/[A-Za-z_+\-]+)*)\)", re.IGNORECASE)
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
#: Longest first, so `seven_day_overage_included` is never read as a bare `seven_day`.
_WINDOW_IN_TEXT = re.compile(
    "|".join(re.escape(name) for name in sorted(WINDOWS, key=len, reverse=True)), re.IGNORECASE)


class Refusal(BaseModel):
    """What ONE line of a vendor's refusal said about the period it is refusing for.

    Read straight out of text, because text is the only substrate every call site shares: a JSONL
    line off the child's own stream, a provider exception's message, galaius's own rendered
    event line. A caller hands over whatever it has and gets back one answer.
    """

    model_config = ConfigDict(extra="forbid")

    #: The vendor's LITERAL token for the exhausted period ("seven_day"); empty when it named none.
    window: str = ""
    #: The instant the vendor said that period reopens, absolute epoch seconds. None when it named
    #: only the period, or nothing at all.
    reopens_at: float | None = None
    #: How long the period IS, when the vendor stated its length as a number instead of a name.
    #: Beats `WINDOWS`, which can only look a name up in a table this code maintains.
    window_seconds: float | None = None

    @classmethod
    def read(cls, said: str, *, now: float) -> Self | None:
        """The refusal in `said` naming the latest reopening, or None when nothing in it refused.

        Per LINE, never over the whole blob: a healthy child's stream is mostly `allowed` lines,
        each carrying a five-hour `resetsAt` an hour away, and grepping the blob for a reset
        instant finds one of those first — cutting a live seven-day block back to an hour, which
        is the bug in a new costume. A line that did not itself refuse is never read for a reset.

        Inside a JSON line the same rule holds per STRING: a reset written in words (« resets 5:20pm
        (Europe/Paris) », an ISO instant) is read only from a string that itself refuses, so the
        line's own `timestamp` is never taken for one; and it stands in for a refusing object that
        names no reset key of its own.
        """
        refusals = [found for line in said.splitlines()
                    if (found := cls._from_line(line, now=now)) is not None]
        if not refusals:
            return None
        return max(refusals, key=lambda found: found.latest(now=now) or 0.0)

    @property
    def pool(self) -> str:
        """The model family's pool token (`POOLS`) this refusal names; "" when it names the account's own window (or none)."""
        return POOLS.get(self.window, "")

    def latest(self, *, now: float) -> float | None:
        """The LAST moment this refusal can still hold: the instant the vendor named, else one
        full period of the window it named or measured. None when it named neither.

        An upper bound, never the block itself: a rolling window reopens as usage falls under the
        cap, measured over the captured runs anywhere from three minutes to six days before it.
        An instant up to `RESET_SLACK` behind `now` still counts: a vendor refuses right up to the
        boundary it names, and hearing that refusal seconds after it is no reason for an hour.
        """
        if self.reopens_at is not None and self.reopens_at + RESET_SLACK > now:
            return self.reopens_at + RESET_SLACK
        length = self.window_seconds if self.window_seconds is not None else WINDOWS.get(self.window)
        return None if length is None else now + length

    @classmethod
    def _from_line(cls, line: str, *, now: float) -> Self | None:
        try:
            parsed = json.loads(line)
        except ValueError:
            if not REFUSAL.search(line):
                return None
            return cls(window=cls._window_in(line), reopens_at=cls._instant_in(line, now=now))
        words = "\n".join(node for node in cls._nodes(parsed)
                          if isinstance(node, str) and REFUSAL.search(node))
        refused = cls._refused_object(parsed)
        if refused is None:
            if not words and not REFUSAL.search(line):
                return None
            said = words or line
            return cls(window=cls._window_in(said), reopens_at=cls._instant_in(said, now=now))
        window = refused.get("rateLimitType") or refused.get("rate_limit_type") or cls._window_in(words)
        reopens_at = cls._instant_of(refused, now=now)
        return cls(window=str(window),
                   reopens_at=reopens_at if reopens_at is not None else cls._instant_in(words, now=now),
                   window_seconds=cls._length_of(refused))

    @staticmethod
    def _nodes(parsed: Any) -> list[Any]:
        """Every value anywhere in a parsed JSON line, the line itself first. Strings come back
        decoded: an escaped `\\u00b7` is the refusal's `·` again."""
        found: list[Any] = []
        pending: list[Any] = [parsed]
        while pending:
            node = pending.pop()
            found.append(node)
            if isinstance(node, dict):
                pending.extend(node.values())
            elif isinstance(node, list):
                pending.extend(node)
        return found

    @classmethod
    def _refused_object(cls, parsed: Any) -> dict[str, Any] | None:
        """The object that itself says it was refused, anywhere in a parsed JSON line.

        Its OWN `resetsAt` is the one that matters. The same payload also carries a
        `unifiedWindows` map holding every window's reset, including pools that are nowhere near
        exhausted — borrowing a reset from those blocks a model for days it never refused for.
        """
        return next((node for node in cls._nodes(parsed) if isinstance(node, dict)
                     and str(node.get("status", "")).lower() == "rejected"), None)

    @classmethod
    def _instant_of(cls, refused: dict[str, Any], *, now: float) -> float | None:
        for key in _RESET_AT_KEYS:
            if (moment := instant(refused.get(key))) is not None:
                return moment
        for key in _RESET_IN_KEYS:
            if (seconds := cls._as_number(refused.get(key))) is not None:
                return now + seconds
        return None

    @classmethod
    def _length_of(cls, refused: dict[str, Any]) -> float | None:
        for key in _WINDOW_MINUTES_KEYS:
            if (minutes := cls._as_number(refused.get(key))) is not None and minutes > 0:
                return minutes * 60.0
        return None

    @classmethod
    def _instant_in(cls, line: str, *, now: float) -> float | None:
        if (found := _RESET_AT_IN_TEXT.search(line)) is not None:
            return instant(found.group(1))
        if (found := _RESET_IN_IN_TEXT.search(line)) is not None:
            return now + float(found.group(1))
        if (found := _ISO_INSTANT.search(line)) is not None:
            return instant(found.group(1))
        if (found := _RESET_SPOKEN.search(line)) is not None:
            return cls._spoken_instant(found, now=now)
        return None

    @staticmethod
    def _spoken_instant(found: re.Match[str], *, now: float) -> float | None:
        """The first instant matching a spoken reset no more than `SPOKEN_PAST` before `now` (a bare
        hour: today or tomorrow; with a date: that date in the year it names, else this year or next), in the zone it names."""
        try:
            zone = ZoneInfo(found["zone"])
        except (ZoneInfoNotFoundError, ValueError):
            return None
        hour = int(found["hour"]) % 12 + (12 if found["half"].lower() == "pm" else 0)
        minute = int(found["minute"] or 0)
        today = datetime.fromtimestamp(now, zone)
        try:
            if found["month"] is None:
                moment = today.replace(hour=hour, minute=minute, second=0, microsecond=0)
                candidates = (moment, moment + timedelta(days=1))
            else:
                # A date is this year's unless it lies more than half a year back (« Jan 2 » said on
                # Dec 30): a date just gone stays this year's — already past, never a year's block.
                month, day = _MONTHS.index(found["month"].lower()[:3]) + 1, int(found["day"])
                if found["year"] is not None:
                    return datetime(int(found["year"]), month, day, hour, minute, tzinfo=zone).timestamp()
                moment = datetime(today.year, month, day, hour, minute, tzinfo=zone)
                return (moment.replace(year=today.year + 1) if moment.timestamp() < now - 183 * 86400 else moment).timestamp()
        except ValueError:
            return None
        return next(moment.timestamp() for moment in candidates if moment.timestamp() > now - SPOKEN_PAST)

    @staticmethod
    def _window_in(line: str) -> str:
        if (pool := _POOL_IN_TEXT.search(line)) is not None:
            return next(window for window, token in POOLS.items() if token == pool.group(1).lower())
        found = _WINDOW_IN_TEXT.search(line)
        return found.group(0).lower() if found else ""

    @staticmethod
    def _as_number(value: Any) -> float | None:
        """A non-negative count of seconds, however the vendor typed it."""
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            return float(value) if value >= 0 else None
        if isinstance(value, str):
            with suppress(ValueError):
                return max(0.0, float(value.strip()))
        return None


class Block(BaseModel):
    """One model's (or one model family's) remembered refusals on one login: until when it is passed over, how many
    refusals in a row earned that, when the last one was heard, and what the vendor said of the period it refused for."""

    model_config = ConfigDict(extra="forbid")

    until: float
    count: int = Field(ge=1)
    at: float
    #: The vendor's LITERAL token for the exhausted period (`WINDOWS`); "" when none was named (a pool read at his stop).
    window: str = ""
    #: The instant the vendor named that period reopening at; None when it named none. `until` is what this PC passes over
    #: for, never past it (`Refusal.latest`): a rolling window reopens before the instant it names.
    reopens_at: float | None = None
    #: What shut it (`ShutReason`): a usage window (`limit`), a model family's pool (`pool`), the vendor's API overloaded
    #: (`overload`: the vendor's, not the login's, so forgetting the login never ends it), a model the vendor refuses this
    #: account kind (`unsupported`: keyed `<model>@<login>`, read by the launch alone, never a shut entry).
    reason: ShutReason | Literal["unsupported"] = "limit"

    @staticmethod
    def length(count: int) -> float:
        """The longest block `count` refusals in a row earn: the first one `_cooldown()`, each
        next twice the last, never past seven days."""
        return min(_cooldown() * 2 ** min(count - 1, 32), MAX_COOLDOWN)

    def remembered(self, now: float) -> bool:
        """Still worth keeping: blocking, or ended so recently that a refusal now means the window
        really is still shut (and earns a longer block), and a launch now is a re-check."""
        return now <= self.until + self.length(self.count)


class ModelPool(BaseModel):
    """One model family's weekly pool as its vendor last reported it for one login (`POOLS`): the family's token ("fable"),
    the share used (vendor scale 0-100) and when it reopens. Kept beside a subscription's windows (`Subscription.pools`), and
    reported with them as windows of their own (`window`)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pool: str
    used_percent: float = Field(ge=0)
    resets_at: datetime | None = None
    observed_at: datetime

    @property
    def window(self) -> UsageWindow:
        """It as the wire's window (`galaius_core.POOL_WINDOWS`): `weekly_fable`."""
        name = next(window for window, family in POOL_WINDOWS.items() if family == self.pool)   # one table (`galaius_core.POOL_WINDOWS`), never a spelled-out name
        return UsageWindow(window=name, used_percent=self.used_percent, resets_at=self.resets_at, observed_at=self.observed_at)

    def open(self, now: datetime) -> bool:
        """Its reading still stands: the pool has not reopened since (a reading past its reset is no evidence)."""
        return self.resets_at is None or self.resets_at > now


def pool_stop_percent() -> float:
    """Where a pool's reading stops new runs on its login (`POOL_STOP_PERCENT`, or this machine's `POOL_STOP_ENV`)."""
    try:
        return min(100.0, max(1.0, float(os.environ[POOL_STOP_ENV])))
    except (KeyError, ValueError):
        return POOL_STOP_PERCENT


def _path() -> Path:
    return UserPaths.agents() / "quota-usage.json"


def _cooldown() -> float:
    """The block one refusal earns (`DEFAULT_COOLDOWN`, or this machine's `COOLDOWN_ENV`)."""
    raw = os.environ.get(COOLDOWN_ENV)
    if raw is None:
        return DEFAULT_COOLDOWN
    try:
        return max(0.0, float(raw))
    except ValueError:
        return DEFAULT_COOLDOWN


def _login(provider: str, subscription: UUID | None) -> str:
    """One provider login: a subscription's own (`#<id>`), else the PC's default login: subscription A exhausted never
    passes over subscription B or the default login."""
    return provider + (f"#{subscription}" if subscription is not None else "")


def _family(pool: str) -> str:
    """One model family's block under a login (`POOLS`): beside the models' own, `~` keeping it from any model id."""
    return f"~{pool}"


def _read(now: float) -> dict[str, LoginUsage]:
    """Every login's record, with what is still remembered at `now`: a block that ended too long ago to mean anything, a
    usage pause past its reopening, a lift older than any block, each gone. An entry that is not what its place holds — a
    corrupt file, a bare deadline — is no evidence and reads as nothing."""
    found: dict[str, LoginUsage] = {}
    with suppress(Exception):
        raw = json.loads(_path().read_text(encoding="utf-8"))
        for login, record in (raw if isinstance(raw, dict) else {}).items():
            if not isinstance(record, dict):
                continue
            usage = LoginUsage()
            for key, value in (record.get("blocks") if isinstance(record.get("blocks"), dict) else {}).items():
                with suppress(ValueError):
                    if (block := Block.model_validate(value)).remembered(now):
                        usage.blocks[str(key)] = block
            for value in (record.get("pauses") if isinstance(record.get("pauses"), dict) else {}).values():
                with suppress(ValueError):
                    if (pause := Pause.model_validate(value)).until is None or pause.until > now:
                        usage.pauses[pause.reason] = pause
            lifted = record.get("lifted_at")
            if isinstance(lifted, (int, float)) and not isinstance(lifted, bool) and lifted >= now - MAX_COOLDOWN:
                usage.lifted_at = float(lifted)
            if not usage.empty:
                found[str(login)] = usage
    return found


def readings(now: float | None = None) -> dict[str, LoginUsage]:
    """Every login's remembered refusals and pauses at `now`, keyed `<provider>` or `<provider>#<subscription id>`: what a reader
    (`galaius conversation limits`) shows, a copy it may not write back."""
    return _read(time.time() if now is None else now)


def _write_json(path: Path, data: dict) -> None:
    """`data` replaces `path` in one rename; a failed write leaves the last one."""
    with suppress(Exception):
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
        replace_held_open(tmp, path)


@contextmanager
def _usage(now: float) -> Iterator[dict[str, LoginUsage]]:
    """The records at `now` (`_read`) for the block to change in place, written back after it, all under one lock: every
    process here (a dispatcher, the runner, a spawn) records refusals, pauses and lifts logins, and a lift lost to a concurrent
    write would hold that login's turns for good. Reads take no lock (a write is one rename)."""
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with exclusive(os.open(path.with_name("#quota-usage.lock"), os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)):
        entries = _read(now)
        before = {login: usage.model_copy(deep=True) for login, usage in entries.items()}
        yield entries
        for login in [login for login, usage in entries.items() if usage.empty]:
            del entries[login]
        if entries != before:
            _write_json(path, {login: usage.model_dump(mode="json", exclude_defaults=True) for login, usage in entries.items()})


def _blocks(provider: str, subscription: UUID | None, now: float) -> dict[str, Block]:
    usage = _read(now).get(_login(provider, subscription))
    return {} if usage is None else usage.blocks


def blocked_until(provider: str, model: str | None, *, subscription: UUID | None = None, now: float | None = None) -> float | None:
    """When this model may be tried again on this login, or None when nothing is remembered against it there: the model's own
    block, or its family's pool (`POOLS`) refused or past its stop (`hold_pool`) on this login."""
    moment = time.time() if now is None else now
    blocks = _blocks(provider, subscription, moment)
    keys = [model or "", *(_family(token) for token in sorted(POOL_TOKENS) if token in (model or "").lower())]
    untils = [block.until for key in keys if (block := blocks.get(key)) is not None and block.until > moment]
    return max(untils, default=None)


def not_served(provider: str, model: str | None, *, subscription: UUID | None = None, now: float | None = None) -> float | None:
    """When a turn asks this login for `model` again, its vendor having refused the model to the account it is signed in as
    (`record_unsupported`); None when it never did, or when this PC never learned which account that is. The account is read only when
    the model was refused to one."""
    moment = time.time() if now is None else now
    if not any(key.startswith(f"{model or ''}@") for key in _blocks(provider, None, moment)):
        return None
    account = noted_login(provider, subscription)
    return unsupported_until(provider, model, login=account, now=moment) if account else None


def shut(provider: str, model: str | None, *, subscription: UUID | None = None, now: float | None = None, usage_only: bool = False) -> ShutEntry | None:
    """What holds `model` back on this login at `now`, or None when it can take a turn: the login's own sign-in lost or usage
    window shut (every model of it), else the model's own block or its family's pool (`POOLS`) — the one that ends last — or the
    model its vendor does not serve this account (`not_served`; left out with `usage_only`). The one read the model walk
    (`agents.limits.walk`) takes a row's state from, never a second reading of the blocks."""
    moment = time.time() if now is None else now
    login = str(subscription) if subscription is not None else ""
    if (pause := login_pause(provider, subscription=subscription, now=moment)) is not None:
        return ShutEntry(provider=provider, login=login, reason="login_lost" if pause.reason == "login_lost" else "limit", until=pause.until)
    # The vendor's API overloaded for a model is the vendor's, whichever login asked: the bench on any login of this program shuts it on all.
    overloaded = [block for name, usage in _read(moment).items() if name.partition("#")[0] == provider
                  if (block := usage.blocks.get(model or "")) is not None and block.reason == "overload" and block.until > moment]
    blocks = _blocks(provider, subscription, moment)
    held = [(key, block) for key in [model or "", *(_family(token) for token in sorted(POOL_TOKENS) if token in (model or "").lower())]
            if (block := blocks.get(key)) is not None and block.until > moment]
    if overloaded:
        held.append((model or "", max(overloaded, key=lambda block: block.until)))
    if not held:
        until = None if usage_only else not_served(provider, model, subscription=subscription, now=moment)
        return None if until is None else ShutEntry(provider=provider, login=login, reason="limit", until=until, model=model)
    key, block = max(held, key=lambda found: found[1].until)
    return ShutEntry(provider=provider, login=login, reason=block.reason, until=block.until, count=block.count,
                     **({"family": key.removeprefix("~")} if key.startswith("~") else {"model": model}))


def shut_entries(now: float | None = None) -> list[ShutEntry]:
    """Every entry standing at `now` on every login of this PC: what the PC reports to the server, which merges them per login."""
    moment = time.time() if now is None else now
    found: list[ShutEntry] = []
    for login, usage in _read(moment).items():
        provider, _, subscription = login.partition("#")
        for reason, pause in usage.pauses.items():
            if pause.live(provider, UUID(subscription) if subscription else None, moment):
                found.append(ShutEntry(provider=provider, login=subscription, reason="login_lost" if reason == "login_lost" else "limit", until=pause.until))
        for key, block in usage.blocks.items():
            if block.until > moment and "@" not in key:
                found.append(ShutEntry(provider=provider, login=subscription, reason=block.reason, until=block.until, count=block.count,
                                       **({"family": key.removeprefix("~")} if key.startswith("~") else {"model": key})))
    return found


def hold_pool(provider: str, pool: str, *, until: float, subscription: UUID | None = None, now: float | None = None) -> None:
    """Pass this family's models over on this login until `until` (a pool at his stop, `ModelPool`): every other model and
    every other login of his still runs. Never shortens a block already standing; clearing one early is `release_pool`'s job."""
    moment = time.time() if now is None else now
    with _usage(moment) as entries:
        blocks = entries.setdefault(_login(provider, subscription), LoginUsage()).blocks
        previous = blocks.get(_family(pool))
        blocks[_family(pool)] = Block(until=max(until, previous.until) if previous is not None else until,
                                      count=previous.count if previous is not None else 1, at=moment, reason="pool")


def release_pool(provider: str, pool: str, *, subscription: UUID | None = None, now: float | None = None) -> None:
    """The vendor reads this family's pool under his stop on this login again: the block it put (`hold_pool`) ends now."""
    moment = time.time() if now is None else now
    if (block := _blocks(provider, subscription, moment).get(_family(pool))) is None or block.until <= moment:
        return
    with _usage(moment) as entries:
        blocks = entries[_login(provider, subscription)].blocks if _login(provider, subscription) in entries else {}
        if (block := blocks.get(_family(pool))) is not None and block.until > moment:
            blocks[_family(pool)] = block.model_copy(update={"until": moment})


def on_probation(provider: str, model: str | None, *, subscription: UUID | None = None, now: float | None = None) -> bool:
    """Whether a launch of this model now is the re-check after a block: it gets
    `PROBATION_WINDOW` to refuse at startup."""
    moment = time.time() if now is None else now
    block = _blocks(provider, subscription, moment).get(model or "")
    return block is not None and block.until <= moment


def record_refusal(provider: str, model: str | None, *, said: str = "", subscription: UUID | None = None, now: float | None = None,
                   bench: float | None = None) -> float:
    """Remember that this model refused; returns when it may be tried again. `bench`: the vendor's API overloaded it (the first
    refusal is enough): it is passed over for `bench` seconds, twice as long for each refusal in a row (`OVERLOAD_BENCH_MAX`), never
    the earned hour (`Block.length`).

    `said` is whatever the vendor wrote — the child's raw stream, an exception message, one
    event's text. A reset it STATES holds the block until then; without one the length is earned by refusals in a row
    (`Block.length`), shortened to a window length it named.
    """
    moment = time.time() if now is None else now
    refusal = Refusal.read(said, now=moment)
    named = {"window": refusal.window, "reopens_at": refusal.reopens_at} if refusal is not None else {}
    # ONE key per (login, pool): a refused FAMILY's pool shuts its sibling models on this login, while the login's other models
    # and its other logins stay open; the model's own key would be a second, differing note of the same fact.
    family = _family(refusal.pool) if refusal is not None and refusal.pool else None
    key = family or model or ""
    with _usage(moment) as entries:
        blocks = entries.setdefault(_login(provider, subscription), LoginUsage()).blocks
        previous = blocks.get(key)
        if previous is None:
            count = 1
        elif moment < previous.until:
            # Heard while still blocked — the error line that follows a rate-limit line, a run that
            # started before the block: the same evidence again, never an escalation.
            count = previous.count
        else:
            count = previous.count + 1
        until = moment + (Block.length(count) if bench is None else min(bench * 2 ** min(count - 1, 32), max(bench, OVERLOAD_BENCH_MAX)))
        latest = refusal.latest(now=moment) if refusal is not None else None
        if refusal is not None and refusal.reopens_at is not None and latest is not None:
            # The vendor STATED when it reopens: the block lasts until then, never a shorter default window (owner 2026-11-20:
            # a Fable pool shut until Monday was benched 19 minutes, and the next turn asked Fable again). A reset it did not
            # state, or only the length of a window, keeps the earned length, shortened to that bound (`Block.length`).
            until = min(latest, moment + MAX_COOLDOWN)
        elif latest is not None:
            until = min(until, latest)
        if previous is not None and moment < previous.until:
            # A weaker signal never shortens a live block; clearing one early is `served`'s job.
            until = max(until, previous.until)
        # An overload bench is marked only when it is the whole block: one over a usage limit still standing stays that limit's.
        standing = previous is not None and moment < previous.until
        reason: ShutReason = ("pool" if family is not None else "limit") if bench is None else (previous.reason if standing else "overload")
        blocks[key] = Block(until=until, count=count, at=max(moment, previous.at) if previous else moment, reason=reason, **named)
        if family is not None and model and refusal.pool not in model.lower():
            # A model id that carries no family token (an alias) is not reached by the pool's key: it is noted itself.
            blocks[model] = blocks[key]
    hold_named_window(provider, said, subscription=subscription, now=moment)
    return until


def hold_named_window(provider: str, said: str, *, subscription: UUID | None = None, now: float | None = None) -> float | None:
    """Hold this LOGIN's new turns until the instant the vendor named its window reopens at
    (`pause_login`), and return that instant; None when it named none.

    A fact about the ACCOUNT, not about any model — so the hold is taken the same whether those
    words refused a model's quota (`record_refusal`) or only the size of one conversation
    (`CONTEXT_FULL`, whose line names the same pool in the same breath). It is also what the cut
    run's automatic resume comes back on (`registry.limit_resume_at`).
    """
    moment = time.time() if now is None else now
    refusal = Refusal.read(said, now=moment)
    if refusal is None or refusal.reopens_at is None or refusal.pool:
        return None   # a model family's pool refused (`POOLS`): the login's other models answer, so it is held for none of them
    until = refusal.reopens_at + RESET_SLACK
    pause_login(provider, "usage_limit", subscription=subscription, said=said, now=moment, until=until)
    return until


def record_unsupported(provider: str, model: str | None, *, login: str, now: float | None = None) -> float:
    """Remember that the vendor refuses this model to `login` (`UNSUPPORTED`; "" for a CLI with no
    login to tell apart); returns when one launch under that login asks again (`UNSUPPORTED_RECHECK`). Beside the model's
    quota block, never on it: a reader that knows no login (a resume, a session's model list) sees only the quota."""
    moment = time.time() if now is None else now
    key = f"{model or ''}@{login}"
    with _usage(moment) as entries:
        blocks = entries.setdefault(_login(provider, None), LoginUsage()).blocks
        previous = blocks.get(key)
        # A later reader hearing the same refusal with an EARLIER instant (`_derive` times it when the
        # vendor wrote it) never shortens what is already remembered, as a quota block is never lowered.
        until = max(moment + UNSUPPORTED_RECHECK, previous.until if previous is not None else 0.0)
        blocks[key] = Block(until=until, count=1, at=max(moment, previous.at) if previous is not None else moment, reason="unsupported")
    return until


def classify(said: str) -> RefusalKind | None:
    """What a vendor's words refuse, if anything, read in one place: this CONVERSATION'S SIZE
    (`CONTEXT_FULL`, read first — its line also names the pool the refused call spent, and reading
    that pool instead benches a model that never refused; but a MODEL FAMILY's own pool, `POOLS`, is that family's refusal,
    read before it), then this model for this LOGIN
    (`UNSUPPORTED` — the narrower fact, and no cooldown length answers it), else this account's quota
    or rate limit (`REFUSAL`). Every caller — the launch probe, the three late sites a run's own
    stream reaches (`registry`) — asks here, so one vendor line can never be a different refusal
    depending on who heard it."""
    if (refusal := Refusal.read(said, now=time.time())) is not None and refusal.pool:
        # Before the size: « Prompt is too long · automatic compaction failed: You've reached your Fable limit » is that family's
        # pool refusing the compaction: the family is benched (`record_refusal`) and the conversation moves on, the size is no cause.
        return "quota_exceeded"
    if CONTEXT_FULL.search(said):
        return "context_exhausted"
    if OVERLOADED.search(said):
        return "overloaded"
    if UNSUPPORTED.search(said):
        return "model_capability_unsupported"
    if REFUSAL.search(said):
        return "quota_exceeded"
    return None


def remember(kind: RefusalKind, provider: str, model: str | None, *, login: str, said: str = "",
             subscription: UUID | None = None, now: float | None = None) -> float:
    """Record what `classify` read against what it is a fact about, and return when this model may be
    asked again: the subscription for a quota (`record_refusal`), the login for a model it cannot run
    (`record_unsupported`), NOTHING for a conversation too long for its own window (`context_exhausted`:
    its only durable fact is the hold on the login, `hold_named_window`)."""
    if kind == "model_capability_unsupported":
        if model and WITHDRAWN.search(said):
            withdraw(provider, model, said=said, now=now)
        return record_unsupported(provider, model, login=login, now=now)
    if kind == "overloaded":
        return record_refusal(provider, model, said=said, subscription=subscription, now=now, bench=OVERLOAD_BENCH)
    if kind == "context_exhausted":
        # No model to remember it against: every other one has the same window or a smaller one.
        # Only the pool those words named is held, and only against the login (`hold_named_window`).
        return hold_named_window(provider, said, subscription=subscription, now=now) or (time.time() if now is None else now)
    return record_refusal(provider, model, said=said, subscription=subscription, now=now)


def unsupported_until(provider: str, model: str | None, *, login: str, now: float | None = None) -> float | None:
    """When a launch under `login` asks this model again, or None when it was never refused to it."""
    moment = time.time() if now is None else now
    block = _blocks(provider, None, moment).get(f"{model or ''}@{login}")
    return block.until if block is not None and block.until > moment else None


def _withdrawn_path() -> Path:
    return UserPaths.agents() / "quota-withdrawn.json"


def _entry_of(model: str) -> str:
    """The digest of `model`'s catalogue entry as this galaius reads it now (`Model.entry_digest`; "" for an id no entry
    names). Imported here: the catalogue sits above this leaf module, which only asks it one question."""
    from galaius.models.registry import Model

    return Model.entry_digest(model)


def withdraw(provider: str, model: str, *, said: str = "", now: float | None = None) -> None:
    """The vendor says `model` may not exist: it stays out of every ranking (`withdrawn`) until its catalogue entry changes
    (price, capabilities or id spelling; a new board score alone does not) — the entry's digest is what is remembered, so a
    catalogue that still carries the id unchanged keeps it out and any change to the entry asks the vendor again. Not
    per login (a ranking knows none): `served` lifts it when the model answers."""
    moment = time.time() if now is None else now
    path = _withdrawn_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with exclusive(os.open(path.with_name("#quota-withdrawn.lock"), os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)):
        entries = _read_withdrawn()
        entries[f"{provider}/{model}"] = {"entry": _entry_of(model), "at": moment, "said": " ".join(said.split())[:200]}
        _write_json(path, entries)


def _read_withdrawn() -> dict[str, dict[str, Any]]:
    with suppress(Exception):
        raw = json.loads(_withdrawn_path().read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {str(key): value for key, value in raw.items() if isinstance(value, dict) and isinstance(value.get("entry"), str)}
    return {}


def withdrawn() -> frozenset[tuple[str, str]]:
    """Every (provider, model) the vendor said may not exist whose catalogue entry is still the one it said it of."""
    return frozenset(tuple(key.split("/", 1)) for key, found in _read_withdrawn().items()  # type: ignore[misc]
                     if "/" in key and found["entry"] == _entry_of(key.split("/", 1)[1]))


def _unwithdraw(provider: str, model: str | None, *, at: float) -> None:
    """An answer from `model` at `at` ends a withdrawal heard before it; one heard after it stands."""
    found = _read_withdrawn().get(f"{provider}/{model}") if model else None
    if found is None or found.get("at", 0.0) > at:   # every answer asks: the lock only when there is something remembered
        return
    path = _withdrawn_path()
    with exclusive(os.open(path.with_name("#quota-withdrawn.lock"), os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)):
        entries = _read_withdrawn()
        if entries.pop(f"{provider}/{model}", None) is not None:
            _write_json(path, entries)


def _overload_answered(provider: str, model: str, *, at: float) -> None:
    """The vendor's API answered `model` at `at`: its overload bench, whichever login heard it, is over (the overload is the API's, `shut`)."""
    def benched(entries: dict[str, LoginUsage]) -> list[LoginUsage]:
        return [usage for name, usage in entries.items() if name.partition("#")[0] == provider
                and (block := usage.blocks.get(model)) is not None and block.reason == "overload" and block.at <= at]

    if benched(_read(time.time())):   # every answer asks: the lock only when there is a bench to end
        with _usage(time.time()) as entries:
            for usage in benched(entries):
                del usage.blocks[model]


def served(provider: str, model: str | None, *, subscription: UUID | None = None, at: float | None = None) -> None:
    """This model answered (a turn it wrote, a run that finishes) at `at` (default now): whatever
    was remembered against it BEFORE that is over, and its login answered past every refusal
    remembered under it then (`lifted_after`). Writes only when there was something to forget or a
    lift to note; a refusal heard after the answer stands."""
    moment = time.time() if at is None else at
    _unwithdraw(provider, model, at=moment)
    login_back(provider, subscription=subscription, at=moment)
    _overload_answered(provider, model or "", at=moment)
    login = _login(provider, subscription)
    if login not in _read(time.time()):   # every answer asks: the lock only when there is something remembered
        return
    with _usage(time.time()) as entries:
        usage = entries.get(login)
        if usage is None:
            return
        found = usage.blocks.get(model or "")
        refused = max((block.at for block in usage.quota_blocks().values() if block.at <= moment), default=None)
        if found is not None and found.at <= moment:
            del usage.blocks[model or ""]
        # Its family's pool, refused before this answer: the vendor serves the pool again (the block sat under the family's key,
        # so the model's own key above never ended it). A pool read at his stop (`hold_pool`: no period, no reopening named) is
        # his rule, not a refusal: an answer on a login still under 100 % never lifts it (`release_pool` does, on a reading).
        for key in [_family(token) for token in sorted(POOL_TOKENS) if token in (model or "").lower()]:
            pool = usage.blocks.get(key)
            if pool is not None and pool.at <= moment and (pool.window or pool.reopens_at is not None):
                del usage.blocks[key]
        if refused is not None and (usage.lifted_at or 0.0) < refused:
            usage.lifted_at = moment


def lifted_after(provider: str, since: float, *, subscription: UUID | None = None) -> float | None:
    """When this provider login answered again after `since` (a refusal it gave then), whichever model answered: the
    limit is over from that moment, whatever reset the vendor named (« session limit · resets 1:40pm » heard, the
    same login answering well before). The server's `_lifted_at` counts the same answers. None when it has not."""
    usage = _read(time.time()).get(_login(provider, subscription))
    at = None if usage is None else usage.lifted_at
    return at if at is not None and at > since else None


def usage_heard(provider: str, usage: tuple[UsageWindow, ...], *, asked: float, subscription: UUID | None = None) -> None:
    """The vendor's own usage reading of this login, asked at `asked` (`SubscriptionWatch.ask`): every window it reports
    under its allowance lifts a usage pause heard before the question (`lifted_after`), as an answer would. A paused
    login starts no turn, so no answer could lift it: a weekly limit heard once, then read back
    well under it, held every turn of that login until its named reopening. A refusal heard while the reading was on
    its way stands; a reading with a window at or past its allowance, or none, lifts nothing; a wrong lift costs one
    refused start, which pauses again."""
    if usage and subscription is None:
        keep_own_readings(provider, usage)
    if not usage or any(window.used_percent >= 100 for window in usage):
        return
    login = _login(provider, subscription)
    record = _read(asked).get(login)
    pause = None if record is None else record.pauses.get("usage_limit")
    if pause is not None and pause.at < asked:
        _note_lift(login, asked, past=pause.at)


def _own_readings_path() -> Path:
    return UserPaths.agents() / "own-login-usage.json"


def _own_readings() -> dict[str, list]:
    with suppress(OSError, ValueError):
        if isinstance(raw := json.loads(_own_readings_path().read_text(encoding="utf-8")), dict):
            return raw
    return {}


def keep_own_readings(provider: str, usage: tuple[UsageWindow, ...]) -> None:
    """The last usage reading of `provider`'s login of this PC's own, for a start in another process (a subscription's is in its folder)."""
    _write_json(_own_readings_path(), {**_own_readings(), provider: [window.model_dump(mode="json") for window in usage]})


def own_readings(provider: str) -> tuple[UsageWindow, ...]:
    """This PC's own `provider` login's last reading per window; none read: empty."""
    try:
        return tuple(UsageWindow.model_validate(window) for window in _own_readings().get(provider, ()))
    except (TypeError, ValueError):
        return ()


def _note_lift(login: str, at: float, *, past: float) -> None:
    """`login` answered (or read open) at `at`, past a refusal remembered at `past` (`lifted_after`), under the store's lock."""
    with _usage(time.time()) as entries:
        record = entries.setdefault(login, LoginUsage())
        if (record.lifted_at or 0.0) < past:
            record.lifted_at = at


def forget_login(provider: str, *, subscription: UUID | None = None, now: float | None = None, keep_pools: bool = False) -> None:
    """End now every block remembered against `provider`'s models under one login, and the usage hold the same
    refusals put on the login itself (`pause_login`): his « Continuer » asks the vendor again, and a hold left
    standing refuses that question before it is asked (« en pause : limite d'usage claude
    jusqu'à … »: the blocks ended by hand, the hold still stopped the next conversation). A login
    its program said was LOST is not lifted here: only signing in again, or an answer, brings that one back.

    `keep_pools`: a model family's pool the vendor refused (`POOLS`) stays: asking again cannot reopen it before its reset,
    only another account does (`note_login`).

    An overload bench (`Block.reason` overload) always stays: the vendor's API was overloaded for that model, whoever asks and
    whichever login: his « Continuer » or message is taken at once by the next ranked model, never by the overloaded one.

    Blocks are ended, never dropped: the answer that follows still notes the login's lift (`served`) for its
    other paused runs."""
    moment = time.time() if now is None else now
    login = _login(provider, subscription)
    if login not in _read(moment):
        return
    with _usage(moment) as entries:
        usage = entries.get(login)
        if usage is None:
            return
        for key, block in usage.quota_blocks().items():
            if block.until > moment and block.reason != "overload" and not (keep_pools and key.startswith("~")):
                usage.blocks[key] = block.model_copy(update={"until": moment})
        usage.pauses.pop("usage_limit", None)


def _logins_path() -> Path:
    return UserPaths.agents() / "quota-logins.json"


def known_login(provider: str, subscription: UUID | None = None) -> str:
    """The login digest a launch last found `provider`'s login (`subscription`'s, else this PC's own) signed in as (`note_login`); "" none."""
    with suppress(Exception):
        found = json.loads(_logins_path().read_text(encoding="utf-8")).get(_login(provider, subscription))
        return found if isinstance(found, str) else ""
    return ""


def note_login(provider: str, login: str, *, subscription: UUID | None = None, now: float | None = None) -> bool:
    """Record which ACCOUNT this PC is authenticated as for one provider login (`LoginStatus.login`: a digest
    of what its own status command says, never a token), and return whether that changed.

    What a vendor refuses is a fact about the account it refused, and the blocks are keyed on
    (provider, model[, subscription]) — on who was logged in, never. So signing the login folder into
    another account left another account's refusals answering the turns after it (the account
    of `~/.claude` changed and a typed « continue » was still refused « every model 'claude'
    can run for 'aa.intelligence' is in quota cooldown »). A CHANGE voids them exactly as his
    « Continuer » does (`forget_login`); the first launch to authenticate has nothing to compare against
    and voids nothing — a PC restart must not drop a live block.
    """
    moment = time.time() if now is None else now
    if not login:
        return False
    key = _login(provider, subscription)
    known: dict[str, str] = {}
    with suppress(Exception):
        raw = json.loads(_logins_path().read_text(encoding="utf-8"))
        known = {str(name): str(value) for name, value in raw.items() if isinstance(value, str)}
    if known.get(key) == login:
        return False
    changed = key in known
    _write_json(_logins_path(), {**known, key: login})
    if changed:
        forget_login(provider, subscription=subscription, now=moment)
    return changed


def noted_login(provider: str, subscription: UUID | None) -> str:
    """Which account this PC last found one provider login signed in as (`note_login`'s digest); "" when never noted."""
    with suppress(Exception):
        raw = json.loads(_logins_path().read_text(encoding="utf-8"))
        value = raw.get(_login(provider, subscription)) if isinstance(raw, dict) else None
        return value if isinstance(value, str) else ""
    return ""


class Pause(BaseModel):
    """Why one provider login takes no new turn here (`login_pause`), heard `at`: a usage window that refused a turn
    and named its reopening (`until`), or a lost login (until it answers or is signed in again, `login_back`)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reason: PauseReason
    at: float
    #: `usage_limit`: the reopening the vendor named, plus `RESET_SLACK` (`registry.limit_resume_at` resumes a cut run then).
    until: float | None = None
    #: The vendor's words, first line, for the waiting run's line.
    said: str = ""

    def live(self, provider: str, subscription: UUID | None, now: float) -> bool:
        """Still pausing at `now`: a lost login until `login_back`; a usage limit until its reopening, or until the login
        answered after the refusal (`lifted_after`: a vendor reopens before the instant it names)."""
        if self.reason == "login_lost":
            return True
        if _POOL_IN_TEXT.search(self.said):
            return False   # one model family's pool, kept by an older galaius as the login's window: its other models answer
        return self.until is not None and now < self.until and lifted_after(provider, self.at, subscription=subscription) is None


class LoginUsage(BaseModel):
    """EVERYTHING this PC remembers of one provider login's usage (`_login`), in one record: what its vendor refused and
    until when, at the scope it refused it, and whether the login as a whole takes turns.

    `blocks` by scope: a MODEL id (« You've hit your weekly limit »: the account's window, read against that model), a model
    FAMILY (`~fable`: the vendor's own pool, `POOLS`, shut for every model of it while the login's other models answer), a model the
    vendor refuses to an account kind (`<model>@<login>`, `record_unsupported`: no quota, never lifted by an answer). `pauses`:
    the whole login (`Pause`): its usage window shut, or its sign-in lost. `lifted_at`: the login answered again at that
    instant past a refusal remembered under it (`served`). A quota/pool reading in percent lives in the subscription's own
    folder (`SubscriptionState`), and only the block it earns is written here (`hold_pool`)."""

    model_config = ConfigDict(extra="forbid")

    blocks: dict[str, Block] = Field(default_factory=dict)
    pauses: dict[PauseReason, Pause] = Field(default_factory=dict)
    lifted_at: float | None = None

    @property
    def empty(self) -> bool:
        return not self.blocks and not self.pauses and self.lifted_at is None

    def quota_blocks(self) -> dict[str, Block]:
        """The blocks a quota put on this login's models or families, never a model the vendor refuses to the account kind."""
        return {key: block for key, block in self.blocks.items() if "@" not in key}


def pause_login(provider: str, reason: PauseReason, *, subscription: UUID | None = None, said: str = "",
                now: float | None = None, until: float | None = None) -> None:
    """Pause this login's new turns here (`login_pause`): a usage limit until `until` (the reopening it named, past
    `now`; a live one is never shortened), a lost login until it answers again. A later reader hearing the same words
    again rewrites nothing older."""
    moment = time.time() if now is None else now
    if reason == "usage_limit" and (until is None or until <= moment):
        return
    with _usage(moment) as entries:
        pauses = entries.setdefault(_login(provider, subscription), LoginUsage()).pauses
        previous = pauses.get(reason)
        if previous is not None and previous.at >= moment:
            return
        if reason == "usage_limit" and previous is not None and until is not None and previous.until is not None:
            until = max(until, previous.until) if previous.live(provider, subscription, moment) else until
        line = next((part.strip() for part in said.splitlines() if part.strip()), "")[:200]
        pauses[reason] = Pause(reason=reason, at=moment, until=until, said=line)


def login_pause(provider: str, *, subscription: UUID | None = None, now: float | None = None) -> Pause | None:
    """Why this login takes no new turn now (a lost login first: no reset brings it back), else None."""
    moment = time.time() if now is None else now
    usage = _read(moment).get(_login(provider, subscription))
    reasons = {} if usage is None else usage.pauses
    return next((pause for reason in ("login_lost", "usage_limit")
                 if (pause := reasons.get(reason)) is not None and pause.live(provider, subscription, moment)), None)


def lost_logins(now: float | None = None) -> list[tuple[str, UUID | None]]:
    """Each login paused as lost (provider, subscription): the runner asks whether it is signed in again."""
    found = []
    for login, usage in _read(time.time() if now is None else now).items():
        if "login_lost" in usage.pauses:
            provider, _, subscription = login.partition("#")
            with suppress(ValueError):
                found.append((provider, UUID(subscription) if subscription else None))
    return found


def login_back(provider: str, *, subscription: UUID | None = None, at: float | None = None) -> None:
    """This login answered, or is signed in again, at `at`: a lost login heard before then is over."""
    moment = time.time() if at is None else at
    login = _login(provider, subscription)
    record = _read(time.time()).get(login)
    if record is None or "login_lost" not in record.pauses:   # every answer asks: the lock only when there is one to lift
        return
    with _usage(time.time()) as entries:
        lost = entries[login].pauses.get("login_lost") if login in entries else None
        if lost is not None and lost.at <= moment:
            del entries[login].pauses["login_lost"]


def forget(provider: str | None = None, model: str | None = None) -> None:
    """Drop one remembered refusal, or every block of every login when called bare (pauses stay)."""
    if provider is None:
        with _usage(time.time()) as entries:
            for usage in entries.values():
                usage.blocks.clear()
        _write_json(_withdrawn_path(), {})
        return
    served(provider, model)
