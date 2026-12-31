"""A vendor's quota refusal, remembered past the run that heard it.

"three research agents died on your Fable 7-day quota, twice each": the refusal is a fact about
the ACCOUNT for a period, so hearing it once must spare every later launch the same dead child.
"""

from galaius_core import TokenCounts
import json
import time
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from galaius_core import UsageWindow

from galaius.agents.limits import quota
from galaius.agents import registry as reg
from galaius.agents.transport.events import AgentEvent
from tests.support.agents import register_run


@pytest.fixture(autouse=True)
def _own_store(tmp_path, monkeypatch):
    """Every test writes its own cooldown file, never the developer's."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv(quota.COOLDOWN_ENV, raising=False)
    quota.forget()


@pytest.mark.parametrize(
    ("said", "refusal"),
    [
        ("You've reached your Fable limit. Switch to another model", True),
        ('{"rate_limit_info":{"status":"rejected"}}', True),
        ("Error: usage limit reached", True),
        ("openai: rate limit exceeded, retry later", True),
        ('{"rate_limit_info":{"status":"allowed"},"type":"system"}', False),
        ('{"type":"system","subtype":"rate_limit_event"}', False),
        # A real warning line (2026-10-05): the pool is nearly spent and overage is off — still
        # allowed, and the model still answers.
        ('{"type":"rate_limit_event","rate_limit_info":{"status":"allowed_warning","resetsAt":'
         '1791237600,"rateLimitType":"seven_day","utilization":0.99,"overageStatus":"rejected",'
         '"isUsingOverage":false,"surpassedThreshold":0.75}}', False),
        ("check the rate limit dashboard when you have a moment", False),
        # Codex's own wording (`codex-rs/protocol/src/error.rs`, `UsageLimitReached` display
        # strings, verified 2026-09-21): "hit", never "reached" — the Claude line alone misses it.
        ("You've hit your usage limit. Upgrade to Pro (https://chatgpt.com/explore/pro), "
         "visit https://chatgpt.com/codex/settings/usage to purchase more credits Try again later.", True),
        ("You've hit your usage limit for gpt-5.6-luna. Switch to another model now, "
         "or try again at 3:45 PM.", True),
        # Codex writes a CURLY apostrophe; the straight-quote pattern matched neither the
        # refusal nor, therefore, the window behind it.
        ("You’ve hit your usage limit. Upgrade to Pro to continue.", True),
        # Claude Code names the pool it refused for (every quota-failed run on record, 2026-10), and
        # galaius's own launcher says a recorded window is still open.
        ("You've hit your weekly limit · resets Oct 6, 12am (Europe/Paris)", True),
        ("You've hit your limit · resets 9pm (Europe/Paris)", True),
        ("quota intent: claude/claude-opus-5-5 is still exhausted; the recorded window clears after 2026-10-05T22:01:00+00:00.", True),
        ("if you hit the wall, check your limits", False),
        # A child quoting the words (reading the launcher's code, a brief about it) refused nothing.
        ("the server reads « You've hit your weekly limit » and « … is still exhausted »", False),
        ("You’ve reached your Fable limit. Switch to another model.", True),
        ("Your workspace is out of credits. Add credits to continue.", True),
        ("You hit your spend cap set in your workspace. Increase your spend cap to continue.", True),
        ("Quota exceeded. Check your plan and billing details.", True),
        # OpenAI's own real wording (litellm RateLimitError.message; verified 2026-09-21 against
        # OpenAI's own GitHub issue thread + docs — `~/.github/research/
        # openai-429-insufficient-quota-message-2026-09.md`): EXCEEDED before QUOTA, and the
        # newer per-org/per-project 429s say "reached ITS ... limit", never "reached YOUR" —
        # third person, not second — which the original pattern only matched in second person.
        ("You exceeded your current quota, please check your plan and billing details.", True),
        ("Your organization reached its enforced spend limit.", True),
        ("Your project reached its enforced spend limit.", True),
        ("Your organization reached its OpenAI-assigned usage limit.", True),
        ("Your organization has no prepaid credits remaining.", True),
        # Transient server-side overload, not an account quota — must not earn an hour cooldown.
        ("Selected model is at capacity. Please try a different model.", False),
        ("You are sending requests too quickly.", False),
        ("Your request rate increased too quickly.", False),
    ],
)
def test_only_a_refusal_reads_as_one(said, refusal):
    """A healthy child OPENS its stream with a rate-limit line saying `allowed`; reading that as
    a refusal passed over every candidate on the ranked list."""
    assert bool(quota.REFUSAL.search(said)) is refusal


HOUR = quota.DEFAULT_COOLDOWN
NOW = 1_791_096_843.0  # 2026-10-04 06:54Z, when the refusal below was heard

# The verbatim line that benched claude-opus-5-5 for 39 h (run d675c2c7, 2026-10-04 06:54:03Z): a
# GENUINE refusal — the seven-day pool at 100 %, overage off — naming the pool's reset, 2026-10-05
# 22:00Z. Hours later the same account served the same model again (utilisation back to 0.62).
SEVEN_DAY_REFUSAL = json.dumps({
    "type": "rate_limit_event",
    "rate_limit_info": {
        "status": "rejected", "resetsAt": 1791237600, "rateLimitType": "seven_day",
        "overageStatus": "rejected", "overageDisabledReason": "org_level_disabled",
        "isUsingOverage": False,
        "unifiedWindows": {"five_hour": {"utilization": 0.05, "resetsAt": 1791111000},
                           "seven_day": {"utilization": 1, "resetsAt": 1791237600}},
    },
})
# The healthy line every child opens with — `allowed`, and a five-hour reset ten minutes away.
ALLOWED_LINE = json.dumps({
    "type": "rate_limit_event",
    "rate_limit_info": {"status": "allowed", "resetsAt": NOW + 600, "rateLimitType": "five_hour"},
})


def _rejected(**fields) -> str:
    return json.dumps({"rate_limit_info": {"status": "rejected", **fields}})


@pytest.mark.parametrize(("said", "blocked_for"), [
    pytest.param(SEVEN_DAY_REFUSAL, 1791237600 + quota.RESET_SLACK - NOW, id="a stated reset holds the block until it, the 39 h included"),
    pytest.param("seven_day limit: rejected", HOUR, id="a named window alone: an hour"),
    pytest.param("You've reached your Fable limit. Switch to another model.", HOUR, id="no window named"),
    pytest.param(_rejected(rateLimitType="five_hour", resetsAt=NOW + 600), 600 + quota.RESET_SLACK,
                 id="a reset sooner than an hour wins"),
    pytest.param(_rejected(resets_in_seconds=900), 900 + quota.RESET_SLACK, id="a countdown wins too"),
    pytest.param(json.dumps({"status": "rejected", "anthropic-ratelimit-tokens-reset":
                             datetime.fromtimestamp(NOW + 1800, UTC).isoformat()}),
                 1800 + quota.RESET_SLACK, id="an RFC 3339 reset header"),
    pytest.param(json.dumps({"status": "rejected", "windowDurationMins": 20}), 20 * 60,
                 id="a measured window shorter than an hour"),
    pytest.param(_rejected(resetsAt=NOW - 5000), HOUR, id="a reset already past is ignored"),
    pytest.param(_rejected(resetsAt=NOW + 99 * 86400), quota.MAX_COOLDOWN, id="an absurd reset is held no longer than the longest window"),
    pytest.param(json.dumps({"status": "rejected", "retry-after-ms": 60000}), HOUR,
                 id="a millisecond hint is not read as seconds"),
    pytest.param("\n".join([ALLOWED_LINE, "seven_day limit: rejected", ALLOWED_LINE]), HOUR,
                 id="the healthy lines around a refusal lend it no reset"),
])
def test_a_refusal_blocks_until_the_reset_the_vendor_stated_else_an_hour(said, blocked_for):
    """A family's pool the vendor said shut for days was benched some minutes and the next turn asked Fable
    again: the block lasts until the STATED reset (owner 2026-10-05 « A warning or one refusal must never block a model for
    10 h » stands for a refusal that stated none: an hour, doubled by each refusal heard right after it ended)."""
    assert quota.record_refusal("claude", "m", said=said, now=NOW) == pytest.approx(NOW + blocked_for)


def test_a_model_this_login_cannot_run_is_never_unblocked_early_by_a_later_reader():
    """The 24 h the vendor's « not supported … with a ChatGPT account. » earns is written by whoever
    hears it first — the launch probe. A later reader of the same run (`registry._derive` times a
    refusal when the vendor WROTE it, which can be hours earlier) must not shorten it, exactly as a
    quota block is never lowered; otherwise the next launch spends another child on that model."""
    now = time.time()
    first = quota.record_unsupported("codex", "gpt-6-astra", login="chatgpt-account", now=now)
    assert quota.record_unsupported("codex", "gpt-6-astra", login="chatgpt-account", now=now - 7200) == first
    assert quota.unsupported_until("codex", "gpt-6-astra", login="chatgpt-account", now=now) == first


def test_refusals_in_a_row_double_the_block_and_a_quiet_spell_resets_it():
    """Refused again at the re-check, the window really is still shut: twice as long each time,
    never past what the vendor named. Refused again much later, it is a new story."""
    blocks, moment = [], NOW
    for _ in range(4):
        until = quota.record_refusal("claude", "m", said="seven_day limit: rejected", now=moment)
        blocks.append(until - moment)
        moment = until  # tried again the moment the block ends, refused again
    assert blocks == pytest.approx([HOUR, 2 * HOUR, 4 * HOUR, 8 * HOUR])
    # the fifth would earn 16 h; a reset the vendor names 5 h out still bounds it
    capped = quota.record_refusal("claude", "m", said=_rejected(resetsAt=moment + 5 * HOUR), now=moment)
    assert capped == pytest.approx(moment + 5 * HOUR + quota.RESET_SLACK)
    later = 1791237600 + 30 * 86400
    assert quota.record_refusal("claude", "m", said="seven_day limit: rejected", now=later) == pytest.approx(later + HOUR)


def test_a_refusal_heard_inside_its_block_neither_escalates_nor_shortens_it():
    """The error line that follows every rate-limit line says the same thing again."""
    until = quota.record_refusal("claude", "m", said=SEVEN_DAY_REFUSAL, now=NOW)
    again = quota.record_refusal("claude", "m", said=_rejected(resetsAt=NOW + 120), now=NOW + 60)
    assert again == pytest.approx(until)
    assert quota.record_refusal("claude", "m", now=until) == pytest.approx(until + 2 * HOUR)


def test_a_model_coming_off_its_block_is_on_probation_then_forgotten():
    until = quota.record_refusal("claude", "m", now=NOW)
    assert quota.blocked_until("claude", "m", now=NOW + 1) == pytest.approx(until)
    assert not quota.on_probation("claude", "m", now=NOW + 1)
    assert quota.blocked_until("claude", "m", now=until + 1) is None
    assert quota.on_probation("claude", "m", now=until + 1)
    assert not quota.on_probation("claude", "m", now=until + HOUR + 1)
    assert not quota.on_probation("claude", "never-refused", now=NOW)


def test_the_model_serving_again_clears_its_block_at_once():
    quota.record_refusal("claude", "m", said=SEVEN_DAY_REFUSAL)
    quota.record_refusal("claude", "other")
    quota.served("claude", "m")
    assert quota.blocked_until("claude", "m") is None and not quota.on_probation("claude", "m")
    assert quota.blocked_until("claude", "other") is not None


def test_only_the_model_answering_clears_its_block(tmp_path, monkeypatch):
    """A warning, or the five-hour pool allowing while the seven-day one refuses, proves nothing;
    a turn the model wrote (it read tokens; the CLI's own notice reads none) does."""
    monkeypatch.setenv("GALAIUS_AGENTS_DIR", str(tmp_path / "agents"))
    register_run("r1", provider="claude", model="claude-opus-5-5")
    reg.append_event("r1", AgentEvent(kind="rate_limit", text="seven_day limit: rejected"))
    assert quota.blocked_until("claude", "claude-opus-5-5") is not None
    reg.append_event("r1", AgentEvent(kind="rate_limit", text="five_hour limit: allowed"))
    reg.append_event("r1", AgentEvent(kind="rate_limit", text="seven_day limit: allowed_warning"))
    reg.append_event("r1", AgentEvent(kind="text", text="You've hit your weekly limit", usage=TokenCounts(input=0)))
    assert quota.blocked_until("claude", "claude-opus-5-5") is not None
    reg.append_event("r1", AgentEvent(kind="text", text="Looking at the code now.", usage=TokenCounts(input=1200)))
    assert quota.blocked_until("claude", "claude-opus-5-5") is None


def test_an_answer_clears_only_the_quota_heard_before_it_never_a_model_refused_to_a_login():
    heard = time.time()
    quota.record_refusal("codex", "m", now=heard)
    quota.record_unsupported("codex", "m", login="chatgpt", now=heard)
    quota.served("codex", "m", at=heard - 1)
    assert quota.blocked_until("codex", "m") is not None, "an answer older than the refusal cleared it"
    quota.served("codex", "m", at=heard + 1)
    assert quota.blocked_until("codex", "m") is None
    assert quota.unsupported_until("codex", "m", login="chatgpt") == heard + quota.UNSUPPORTED_RECHECK
    assert quota.unsupported_until("codex", "m", login="api key") is None


def test_the_memory_is_per_model_not_per_vendor():
    """Falling through to another model of the same vendor is the whole point."""
    quota.record_refusal("claude", "claude-fable-5-1")
    assert quota.blocked_until("claude", "claude-fable-5-1") is not None
    assert quota.blocked_until("claude", "claude-opus-5") is None


@pytest.mark.parametrize(("setting", "block"), [("120", 120.0), ("soon please", HOUR)])
def test_the_first_block_is_configurable_per_machine(monkeypatch, setting, block):
    monkeypatch.setenv(quota.COOLDOWN_ENV, setting)
    assert quota.record_refusal("claude", "m", now=NOW) == pytest.approx(NOW + block)


def test_forgotten_notes_do_not_accumulate():
    """The file is rewritten from what is still worth remembering, so it cannot grow without bound."""
    quota.record_refusal("claude", "stale", now=time.time() - 10 * HOUR)
    quota.record_refusal("claude", "fresh")
    assert set(quota._read(time.time())["claude"].blocks) == {"fresh"}


@pytest.mark.parametrize("stored", ["{not json", '{"claude": 1891237660.0}', '{"claude": {"blocks": {"m": 1891237660.0}}}', '{"claude": {"blocks": {"m": {"until": "soon"}}}}'])
def test_anything_but_a_block_in_the_store_reads_as_nothing(stored):
    """A corrupt file, or an older galaius's bare deadline — the 39 h kind — is no evidence."""
    quota._path().parent.mkdir(parents=True, exist_ok=True)
    quota._path().write_text(stored, encoding="utf-8")
    assert quota.blocked_until("claude", "m", now=NOW) is None
    quota.record_refusal("claude", "m")
    assert quota.blocked_until("claude", "m") is not None


def test_text_that_never_refused_is_not_a_refusal():
    """`said` is whatever the vendor wrote; a healthy stream names nothing to remember."""
    assert quota.Refusal.read(ALLOWED_LINE, now=NOW) is None


@pytest.mark.parametrize(("said", "now", "reopens"), [
    # 18:00 Paris (16:00 UTC) on 5 Oct: « 9pm » is tonight; « 12am » on Oct 6 is midnight Paris.
    ("You've hit your weekly limit · resets 9pm (Europe/Paris)", "2026-10-05T16:00:00+00:00", "2026-10-05T19:00:00+00:00"),
    ("You've hit your weekly limit · resets Oct 6, 12am (Europe/Paris)", "2026-10-05T16:00:00+00:00", "2026-10-05T22:00:00+00:00"),
    # Past 9pm, « 9pm » is tomorrow's; a date already gone this year is next year's.
    ("You've hit your limit · resets 9pm (Europe/Paris)", "2026-10-05T20:30:00+00:00", "2026-10-06T19:00:00+00:00"),
    ("You've hit your limit · resets 3:30pm (UTC)", "2026-10-05T10:00:00+00:00", "2026-10-05T15:30:00+00:00"),
    # « Jan 2 » said on Dec 30 is next year's.
    ("You've hit your weekly limit · resets Jan 2, 9am (UTC)", "2026-12-30T10:00:00+00:00", "2027-01-02T09:00:00+00:00"),
    # A reset in another year is said with it; its year is the one it names.
    ("You've hit your Fable limit · resets Jan 3, 2027, 8pm (Europe/Paris). Switch to another model to continue.",
     "2026-12-30T10:00:00+00:00", "2027-01-03T19:00:00+00:00"),
])
def test_a_spoken_reset_in_a_named_zone_is_read_as_its_instant(said, now, reopens):
    """Claude Code's refusal names neither a window this code knows nor an epoch, only a time in
    a zone — read as the instant it says, the latest the block may last."""
    moment = datetime.fromisoformat(now).timestamp()
    assert quota.Refusal.read(said, now=moment).latest(now=moment) == pytest.approx(
        datetime.fromisoformat(reopens).timestamp() + quota.RESET_SLACK)


@pytest.mark.parametrize(("now", "reopens"), [
    ("2026-10-09T15:24:00+00:00", "2026-10-09T15:20:00+00:00"),  # 4 min past « 5:20pm »: still refused at its boundary, today's
    ("2026-10-09T15:26:00+00:00", "2026-10-10T15:20:00+00:00"),  # past `SPOKEN_PAST`: tomorrow's
])
def test_a_spoken_reset_just_passed_is_todays_not_tomorrows(now, reopens):
    """A resumed turn refused just after « resets 5:20pm » once read it as a day away and paused the run a day."""
    said = "You've hit your session limit · resets 5:20pm (Europe/Paris)"
    assert quota.Refusal.read(said, now=datetime.fromisoformat(now).timestamp()).reopens_at == datetime.fromisoformat(reopens).timestamp()


@pytest.mark.parametrize(("said", "now", "blocked_for"), [
    pytest.param("You've hit your limit · resets 3:30pm (UTC)", "2026-10-05T15:10:00+00:00",
                 20 * 60 + quota.RESET_SLACK, id="a spoken reset sooner than an hour wins"),
    pytest.param("You've hit your weekly limit · resets Oct 6, 12am (Europe/Paris)", "2026-10-05T22:02:00+00:00",
                 HOUR, id="a dated reset just gone is never next year's"),
    pytest.param("You've hit your weekly limit · resets 9pm (Mars/Olympus)", "2026-10-05T10:00:00+00:00",
                 HOUR, id="an unknown zone names nothing"),
])
def test_a_spoken_reset_only_ever_shortens_the_block(said, now, blocked_for):
    moment = datetime.fromisoformat(now).timestamp()
    assert quota.record_refusal("claude", "m", said=said, now=moment) == pytest.approx(moment + blocked_for)


# Claude Code's five-hour refusal of 2026-10-09, the three lines its stream ends on (usage trimmed):
# the pool reopened at 15:20:00Z (« 5:20pm » Paris) and the model answered again right then.
SESSION_RESET = 1791559200.0
SESSION_SAID = "You've hit your session limit · resets 5:20pm (Europe/Paris)"
SESSION_LINES = {
    "rate-limit line": json.dumps({"type": "rate_limit_event", "rate_limit_info": {
        "status": "rejected", "resetsAt": 1791559200, "rateLimitType": "five_hour",
        "overageStatus": "rejected", "isUsingOverage": False,
        "unifiedWindows": {"five_hour": {"utilization": 1, "resetsAt": 1791559200},
                           "seven_day": {"utilization": 0.61, "resetsAt": 1791842400}}}}),
    # The CLI's own notice: the line's `timestamp` is when it was written, not when anything resets.
    "synthetic assistant line": json.dumps({
        "type": "assistant", "message": {"model": "<synthetic>", "role": "assistant",
                                         "content": [{"type": "text", "text": SESSION_SAID}]},
        "timestamp": "2026-10-09T15:15:34.961Z", "error": "rate_limit", "is_api_error_message": True}),
    "result line": json.dumps({"type": "result", "subtype": "success", "is_error": True,
                               "api_error_status": 429, "terminal_reason": "api_error",
                               "result": SESSION_SAID}),
    "galaius event text": SESSION_SAID,
    # A refusing object that names no reset of its own: the words beside it still do.
    "refusal object without a reset key": json.dumps({
        "type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "rateLimitType": "five_hour"},
        "message": SESSION_SAID}),
    "ISO reset beside a keyless refusal object": json.dumps({
        "rate_limit_info": {"status": "rejected"}, "text": "five_hour limit: rejected; resets 2026-10-09T15:20:00+00:00"}),
}


@pytest.mark.parametrize("heard", [
    pytest.param("2026-10-09T15:15:35+00:00", id="heard when refused"),
    # The block that benched the model until 18:20 Paris: heard 25 s after the instant it names.
    pytest.param("2026-10-09T15:20:25+00:00", id="heard at the reset it names"),
])
@pytest.mark.parametrize("said", SESSION_LINES.values(), ids=SESSION_LINES.keys())
def test_a_refusal_naming_its_reset_blocks_until_then_never_the_flat_hour(said, heard):
    moment = datetime.fromisoformat(heard).timestamp()
    assert quota.record_refusal("claude", "m", said=said, now=moment) == pytest.approx(
        SESSION_RESET + quota.RESET_SLACK)


def test_a_probe_refused_for_quota_never_blocks_the_owners_own_runs(tmp_path, monkeypatch):
    """A measurement run in its own registry (`GALAIUS_AGENTS_DIR`) keeps its cooldown there."""
    owner, probe = tmp_path / "owner-agents", tmp_path / "probe-agents"
    monkeypatch.setenv("GALAIUS_AGENTS_DIR", str(probe))
    quota.record_refusal("claude", "claude-opus-5-5", said="You've reached your limit")
    assert quota.blocked_until("claude", "claude-opus-5-5") is not None

    monkeypatch.setenv("GALAIUS_AGENTS_DIR", str(owner))
    assert quota.blocked_until("claude", "claude-opus-5-5") is None
    assert (probe / "quota-usage.json").exists() and not (owner / "quota-usage.json").exists()


@pytest.mark.parametrize("login, key, ended", [
    ("claude", "claude-opus-5-5", True),  # the PC's default login
    ("claude", "", True),  # a run naming no model
    ("claude", "~fable", True),  # a model family's pool
    ("claude#7f9c4f0e-0000-4000-8000-000000000001", "claude-opus-5-5", False),  # a subscription's own login
    ("claude", "claude-opus-5-5@0123abcd", False),  # a model the vendor refuses to a login, not a quota block
    ("codex", "gpt-6-sol", False),  # another provider
])
def test_his_continue_ends_the_blocks_of_one_login_only(login, key, ended):
    """« Continuer » asks the vendor again on the run's own login (2026-10-13: refused on « resumes at 13:40 » while the
    login answered from 13:10): every other block stands."""
    now = 1_791_890_000.0
    with quota._usage(now) as entries:
        entries[login] = quota.LoginUsage(blocks={key: quota.Block(until=now + 3600, count=1, at=now - 60)})

    quota.forget_login("claude", now=now)

    assert (quota._read(now)[login].blocks[key].until == now) is ended


# ── A conversation too long to compact is no model's quota ─────────────────────────────────────
# 2026-10-23, a long-lived coordinator conversation: the CLI could not compact it and said so
# in the same breath as the pool whose window that compaction call spent. Read as a quota refusal, it
# benched opus-5.5, opus-5 and haiku-5.5 an hour each, walked the resume down to haiku — which Claude
# Code then refused to compact with (`{"model":"claude-haiku-5-5","query_source":"compact"}`) — and
# left his typed « continue » answered « every model 'claude' can run … is in quota cooldown ».

#: The line that ended it, as `stream_digest.ending_text` kept it.
CONTEXT_FULL_LINE = ("Prompt is too long · automatic compaction failed: You've hit your session "
                     "limit · resets 5:20pm (Europe/Paris)")
#: 2026-10-23 16:17:23 Europe/Paris — when it was heard, so « resets 5:20pm » reads as that hour.
HEARD_AT = 1_792_765_043.0


@pytest.mark.parametrize("said", [
    CONTEXT_FULL_LINE,
    "API Error: 400 {\"message\":\"Prompt is too long: 1050000 tokens > 1000000 maximum\"}",
    "automatic compaction failed: You've hit your weekly limit · resets Oct 6, 12am (Europe/Paris)",
])
def test_a_conversation_too_long_to_compact_is_no_models_quota(said):
    """What refused is the SIZE, not the account's pool for one model: every other model has the same
    window or a smaller one, so benching this one and walking down the ranking is the wrong answer."""
    assert quota.classify(said) == "context_exhausted"

    quota.remember("context_exhausted", "claude", "claude-opus-5-5", said=said, login="0123abcd", now=HEARD_AT)

    assert quota.blocked_until("claude", "claude-opus-5-5", now=HEARD_AT) is None
    assert quota.unsupported_until("claude", "claude-opus-5-5", login="0123abcd", now=HEARD_AT) is None


def test_a_conversation_too_long_to_compact_still_holds_the_window_the_vendor_named():
    """The pool the compaction call spent IS a fact about the account: that login takes no new turn
    until the instant it named, which is when the cut run's automatic resume comes back (it did, 16:43)."""
    quota.remember("context_exhausted", "claude", "claude-opus-5-5", said=CONTEXT_FULL_LINE,
                   login="0123abcd", now=HEARD_AT)

    pause = quota.login_pause("claude", now=HEARD_AT)

    assert pause is not None and pause.reason == "usage_limit"
    assert pause.until is not None and pause.until > HEARD_AT


# ── A block belongs to the account that was refused ────────────────────────────────────────────
# The account of a login folder is switched, then « continue » typed: the blocks are
# keyed on (provider, model), never on who was logged in, so another account's refusals answered it.


def test_switching_the_logged_in_account_voids_what_the_old_one_was_refused():
    """A refusal is a fact about ONE account's pool. Signing the login folder into another account
    makes every block and hold remembered under the old one say nothing about this one."""
    quota.note_login("claude", "0123abcd", now=HEARD_AT)
    quota.record_refusal("claude", "claude-opus-5-5", said=CONTEXT_FULL_LINE.split("·", 1)[1], now=HEARD_AT)
    assert quota.blocked_until("claude", "claude-opus-5-5", now=HEARD_AT) is not None
    assert quota.login_pause("claude", now=HEARD_AT) is not None

    changed = quota.note_login("claude", "99887766", now=HEARD_AT + 180)

    assert changed is True
    assert quota.blocked_until("claude", "claude-opus-5-5", now=HEARD_AT + 180) is None
    assert quota.login_pause("claude", now=HEARD_AT + 180) is None


def test_the_same_account_signing_in_again_voids_nothing():
    """Only a CHANGE voids: every launch notes the login it authenticated as, and the usual answer is
    the same account — which must leave what the vendor refused it standing."""
    quota.note_login("claude", "0123abcd", now=HEARD_AT)
    quota.record_refusal("claude", "claude-opus-5-5", said="You've reached your limit", now=HEARD_AT)

    assert quota.note_login("claude", "0123abcd", now=HEARD_AT + 180) is False
    assert quota.blocked_until("claude", "claude-opus-5-5", now=HEARD_AT + 180) is not None


def test_a_login_no_launch_ever_noted_voids_nothing():
    """The first launch to authenticate has nothing to compare against: it notes the account and
    leaves the memory alone (voiding there would drop every block on each PC restart)."""
    quota.record_refusal("claude", "claude-opus-5-5", said="You've reached your limit", now=HEARD_AT)

    assert quota.note_login("claude", "0123abcd", now=HEARD_AT + 10) is False
    assert quota.blocked_until("claude", "claude-opus-5-5", now=HEARD_AT + 10) is not None


def test_his_continue_also_lifts_the_hold_the_same_refusal_put_on_his_login():
    """`forget_login` ended the per-model blocks and left the login's own usage hold standing, so his
    « Continuer » still met « en pause : limite d'usage claude jusqu'à 17:21 » (2026-10-23 16:29)."""
    quota.record_refusal("claude", "claude-opus-5-5", said=CONTEXT_FULL_LINE, now=HEARD_AT)
    assert quota.login_pause("claude", now=HEARD_AT) is not None

    quota.forget_login("claude", now=HEARD_AT + 60)

    assert quota.login_pause("claude", now=HEARD_AT + 60) is None


def test_his_continue_never_lifts_a_lost_login():
    """A login the program said was lost comes back by signing in again, never by asking the vendor again."""
    quota.pause_login("claude", "login_lost", said="OAuth token revoked", now=HEARD_AT)

    quota.forget_login("claude", now=HEARD_AT + 60)

    pause = quota.login_pause("claude", now=HEARD_AT + 60)
    assert pause is not None and pause.reason == "login_lost"


def test_a_conversation_too_long_to_compact_is_still_a_usage_LIMIT_cut_that_resumes_itself():
    """What saved the owner's conversation at 16:43 was its own automatic resume, scheduled because its
    ending read as a usage-limit CUT naming an instant (`registry.limit_resume_at`). That reading comes
    from `AgentProvider.cut_words`, not from `classify`: making the line no model's quota must not take
    the resume away with it."""
    from galaius.agents.transport.events import RunCut
    from galaius.agents.providers import ClaudeCodeProvider

    assert ClaudeCodeProvider.cut_of(CONTEXT_FULL_LINE) is RunCut.usage_limit
    refusal = quota.Refusal.read(CONTEXT_FULL_LINE, now=HEARD_AT)
    assert refusal is not None and refusal.reopens_at is not None and refusal.reopens_at > HEARD_AT


def _window(name: str, used: float, observed: float) -> UsageWindow:
    return UsageWindow(window=name, used_percent=used, resets_at=None, observed_at=datetime.fromtimestamp(observed, UTC))


@pytest.mark.parametrize("subscription", [None, "5f0c8a52-3d55-4c3e-9b8e-1f2a3b4c5d6e"])
@pytest.mark.parametrize(
    ("readings", "lifted"),
    [
        ((("five_hour", 44.0), ("weekly", 51.0)), True),    # 2026-10-31: the week reopened before the day it named
        ((("five_hour", 28.0), ("weekly", 100.0)), False),  # the refused window still full
        ((), False),                                         # signed out: no window to read
    ],
)
def test_a_usage_reading_under_every_allowance_lifts_the_login_pause(readings, lifted, subscription):
    """A paused login starts no turn, so no answer ever lifted it: a weekly limit heard once held the login until
    its named reset though its vendor read it back well under it."""
    login = UUID(subscription) if subscription else None
    heard = time.time() - 12 * 3600  # the lift store keeps a week of wall-clock time
    quota.pause_login("claude", "usage_limit", subscription=login, said="You've hit your weekly limit · resets Nov 1, 8pm",
                      now=heard, until=heard + 42 * 3600)
    read_at = heard + 12 * 3600 - 60

    quota.usage_heard("claude", tuple(_window(name, used, read_at) for name, used in readings), asked=read_at, subscription=login)

    assert (quota.login_pause("claude", subscription=login, now=read_at + 60) is None) is lifted


def test_a_usage_reading_asked_before_the_pause_lifts_nothing():
    """The question must postdate the refusal: a reading on its way when the refusal was heard says nothing about the
    window that refusal closed, even when it arrives after."""
    heard = time.time()
    quota.pause_login("claude", "usage_limit", said="You've hit your weekly limit", now=heard, until=heard + 3600)

    quota.usage_heard("claude", (_window("weekly", 51.0, heard + 5),), asked=heard - 1)

    assert quota.login_pause("claude", now=heard + 60) is not None


# A refusal as the vendor writes it (trimmed): Fable's own weekly pool at 100 % while the
# account's week is still under it, then the CLI's notice naming the model. `seven_day_overage_included` is « Fable limit » in Claude
# Code 2.1.319 (`quota.POOLS`).
FABLE_REFUSAL = json.dumps({"type": "rate_limit_event", "rate_limit_info": {
    "status": "rejected", "resetsAt": NOW + 2 * 86400, "rateLimitType": "seven_day_overage_included", "overageStatus": "rejected",
    "overageDisabledReason": "org_level_disabled", "isUsingOverage": False,
    "unifiedWindows": {"seven_day": {"utilization": 0.66, "resetsAt": NOW + 2 * 86400, "status": "allowed"},
                       "seven_day_overage_included": {"utilization": 1, "resetsAt": NOW + 2 * 86400, "status": "rejected", "surpassedThreshold": 1}}}})
FABLE_TEXT = ("You've reached your Fable limit. Switch to another model, or manage usage credits at "
              "https://claude.ai/settings/usage?from=cc_cli_limit_message, to continue.")


def _pool_refusal(window: str, family: str, base: float) -> str:
    """A pool refusal on the REAL clock (a login pause reads it): the vendor's lines naming `window`, then its notice naming `family`."""
    reset = base + 2 * 86400
    return json.dumps({"type": "rate_limit_event", "rate_limit_info": {
        "status": "rejected", "resetsAt": int(reset), "rateLimitType": window, "unifiedWindows": {
            "seven_day": {"utilization": 0.66, "resetsAt": int(reset), "status": "allowed"}, window: {"utilization": 1, "resetsAt": int(reset), "status": "rejected"}}}}) \
        + f"\nYou've reached your {family} limit. Switch to another model."


@pytest.mark.parametrize(("window", "family", "refused", "sibling", "free"), [
    pytest.param("seven_day_overage_included", "Fable", "claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5", id="fable"),
    pytest.param("seven_day_opus", "Opus", "claude-opus-5-5", "claude-opus-5", "claude-fable-5-2", id="opus"),
    pytest.param("seven_day_sonnet", "Sonnet", "claude-sonnet-5-5", "claude-sonnet-5", "claude-opus-5-5", id="sonnet"),
])
@pytest.mark.parametrize("lines", ["both", "event", "notice"], ids=["the event and the notice", "the event alone", "the notice alone"])
def test_a_model_family_pool_refused_shuts_that_family_on_that_login_only_and_holds_no_login(window, family, refused, sibling, free, lines):
    """A subscription « reached the limit » while its week was still under it. The vendor refused FABLE only (class: a
    pool beside the account's week, `quota.POOLS`, one per model family): that family's models on that login wait, while that
    login's other models, its other logins and this PC's own login still run, and no login is paused for the pool's days-away
    reset. On the real clock: a login pause that did not exist could not otherwise be told from one already over."""
    now = time.time()
    event, notice = _pool_refusal(window, family, now).splitlines()
    said = {"both": f"{event}\n{notice}", "event": event, "notice": notice}[lines]
    mine, other = uuid4(), uuid4()
    until = quota.record_refusal("claude", refused, said=said, subscription=mine, now=now)
    assert quota.blocked_until("claude", refused, subscription=mine) == pytest.approx(until)
    assert quota.blocked_until("claude", sibling, subscription=mine) == pytest.approx(until)   # its sibling
    for open_ in ((refused, other), (refused, None), (free, mine)):
        assert quota.blocked_until("claude", open_[0], subscription=open_[1]) is None, open_
    assert quota.login_pause("claude", subscription=mine) is None


def test_the_accounts_whole_week_refused_still_pauses_the_whole_login():
    """The other side of the pool: `seven_day` is every model of the login."""
    mine = uuid4()
    now = time.time()
    quota.record_refusal("claude", "m", said=_pool_refusal("seven_day", "weekly", now).replace("You've reached your weekly limit. Switch to another model.", ""), subscription=mine, now=now)
    pause = quota.login_pause("claude", subscription=mine)
    assert pause is not None and pause.reason == "usage_limit"
    assert quota.blocked_until("claude", "another-model", subscription=mine) is None   # the model walk reads the pause (`admission`), not a note per model


@pytest.mark.parametrize(("percent", "held"), [(94.9, False), (95, True), (100, True)])
def test_a_pool_read_at_his_stop_passes_its_family_over_on_that_login_until_it_reopens_and_a_lower_reading_lifts_it(percent, held):
    """His 95 % of the weekly default (owner 2026-10-27) reaches the pool the wire carries no window for: held before the
    vendor refuses, so no run starts on a model it is about to refuse."""
    login = uuid4()
    reopens = datetime.fromtimestamp(time.time() + 3 * 86400, UTC)   # `hold_pool` stamps the real clock, so the reopening is real-clock too
    pool = quota.ModelPool(pool="fable", used_percent=percent, resets_at=reopens, observed_at=datetime.now(UTC))
    from galaius.agents.limits.subscriptions import Subscription  # noqa: PLC0415 — only this row needs it
    Subscription.stop_pools((pool,), provider="claude", subscription=login)
    until = quota.blocked_until("claude", "claude-fable-5-2", subscription=login)
    assert (until is not None) is held and (not held or until == pytest.approx(reopens.timestamp() + quota.RESET_SLACK))
    if held:
        Subscription.stop_pools((pool.model_copy(update={"used_percent": 10}),), provider="claude", subscription=login)
        assert quota.blocked_until("claude", "claude-fable-5-2", subscription=login) is None


# ── A model family's OWN pool refusing costs that family, never the login or the conversation ───
# A long conversation: « Prompt is too long · automatic compaction failed: You've reached your
# Fable limit » read as a size (nothing benched), and the resume floor then kept the conversation on Fable.

FABLE_POOL_EVENT = ('{"type":"rate_limit_event","rate_limit_info":{"status":"rejected","resetsAt":1795471200,'
                    '"rateLimitType":"seven_day_overage_included","unifiedWindows":{"seven_day":{"utilization":0.77,'
                    '"resetsAt":1795471200,"status":"allowed_warning"},"seven_day_overage_included":{"utilization":1,'
                    '"resetsAt":1795471200,"status":"rejected"}}}}')
UNRECOGNIZED = '[claude-code:unrecognized_model] {"model":"claude-fable-5-2","query_source":"sdk"}'
POOL_LINES = {
    "a-words": "You've reached your Fable limit. Switch to another model to continue.",
    "b-compaction": "Prompt is too long · automatic compaction failed: You've reached your Fable limit. Switch to another model to continue.",
    "c-stream-event": FABLE_POOL_EVENT,
    "d-after-the-model-warning": UNRECOGNIZED + "\n" + FABLE_POOL_EVENT,
}


@pytest.mark.parametrize("said", POOL_LINES.values(), ids=POOL_LINES.keys())
def test_a_model_familys_own_pool_benches_that_family_alone_whatever_else_the_line_says(said):
    now = 1795200861.0

    quota.remember(quota.classify(said), "claude", "claude-fable-5-2", said=said, login="", now=now)

    assert quota.blocked_until("claude", "claude-fable-5-2", now=now) is not None
    assert (held := quota.shut("claude", "claude-fable-5-1", now=now)) is not None and held.family == "fable"
    assert quota.blocked_until("claude", "claude-opus-5-5", now=now) is None
    assert quota.login_pause("claude", now=now) is None


@pytest.mark.parametrize("said, kind", [
    (UNRECOGNIZED, None),
    ("You've hit your weekly limit · resets Oct 6, 12am (Europe/Paris)", "quota_exceeded"),
    (CONTEXT_FULL_LINE, "context_exhausted"),
])
def test_a_model_name_warning_is_no_refusal_and_the_accounts_own_limits_keep_their_kind(said, kind):
    """`unrecognized_model` is the CLI warning about a model name; the account's own windows and a conversation's size are
    read as before."""
    assert quota.classify(said) == kind


def test_his_continue_keeps_a_model_familys_pool_until_its_reset_but_another_account_voids_it():
    now = 1795200861.0
    quota.remember("quota_exceeded", "claude", "claude-fable-5-2", said=FABLE_POOL_EVENT, login="", now=now)
    quota.remember("quota_exceeded", "claude", "claude-opus-5-5", said="Error: usage limit reached", login="", now=now)

    quota.forget_login("claude", keep_pools=True, now=now + 1)

    assert quota.blocked_until("claude", "claude-fable-5-2", now=now + 2) is not None
    assert quota.blocked_until("claude", "claude-opus-5-5", now=now + 2) is None

    quota.forget_login("claude", now=now + 3)
    assert quota.blocked_until("claude", "claude-fable-5-2", now=now + 4) is None


def test_forgetting_a_login_never_ends_an_overload_bench_but_ends_a_usage_block_it_was_heard_over() -> None:
    now = 1795200861.0
    quota.record_refusal("claude", "claude-fable-5-2", now=now, bench=600.0)
    quota.record_refusal("claude", "claude-opus-5-5", said="Error: usage limit reached", now=now)
    quota.record_refusal("claude", "claude-haiku-5", said="Error: usage limit reached", now=now)
    quota.record_refusal("claude", "claude-haiku-5", now=now + 1, bench=600.0)   # an overload heard over a limit still standing: the limit's

    for keep_pools in (False, True):
        quota.forget_login("claude", keep_pools=keep_pools, now=now + 2)
        assert quota.blocked_until("claude", "claude-fable-5-2", now=now + 3) == now + 600.0
        assert quota.blocked_until("claude", "claude-opus-5-5", now=now + 3) is None
        assert quota.blocked_until("claude", "claude-haiku-5", now=now + 3) is None
    assert quota.blocked_until("claude", "claude-fable-5-2", now=now + 601) is None, "the bench ends by itself"


def test_a_block_says_what_shut_it_and_reads_back() -> None:
    now = 1795200861.0
    quota.record_refusal("claude", "m-overloaded", now=now, bench=600.0)
    quota.record_refusal("claude", "m-limited", said="Error: usage limit reached", now=now)
    blocks = {key: block.model_dump(exclude_none=True) for key, block in quota._read(now).get("claude", quota.LoginUsage()).blocks.items()}
    assert blocks["m-overloaded"]["reason"] == "overload" and blocks["m-limited"]["reason"] == "limit"


def test_every_pool_the_pc_reads_has_its_window_on_the_wire() -> None:
    """One table: a family `quota.POOLS` names without a `galaius_core.POOL_WINDOWS` entry would raise inside the report loop."""
    from galaius_core import POOL_WINDOWS
    assert {family for family in quota.POOLS.values()} == set(POOL_WINDOWS.values())
    for family in quota.POOLS.values():
        pool = quota.ModelPool(pool=family, used_percent=96, observed_at=datetime.now(UTC))
        assert pool.window.family == family
