"""The rules this CLI and the native programs share (`galaius/data/place_rules.json`): each Python reader takes them
from that one file, the lean waiter included, which reads it with the standard library alone."""

from galaius.agents import registry as reg
from galaius.agents import spawn_line, spawn_wait
from galaius.agents.policy import TOOL_PREFIX
from galaius.config.place_rules import PLACE_RULES


def test_the_lean_waiter_and_the_line_read_the_same_figures():
    line = PLACE_RULES.line
    assert (spawn_wait.POLL_SECONDS, spawn_wait.READY_TTL, spawn_wait.STALE_SECONDS, spawn_wait.HOLD_RECHECK_SECONDS, spawn_wait.YIELDED) == (
        line.poll_seconds, line.ready_ttl_seconds, line.stale_seconds, line.hold_recheck_seconds, line.yielded_exit)
    assert (spawn_line.READY_STATE, spawn_line.READY_REFRESH_SECONDS) == (line.ready_state, line.ready_refresh_seconds)
    assert (spawn_line.ASIDE_GRACE_SECONDS, spawn_line.REST_SECONDS) == (PLACE_RULES.aside_grace_seconds, PLACE_RULES.rest_seconds)
    assert reg.TERMINAL_STATUSES == frozenset(PLACE_RULES.terminal_statuses)


def test_galaius_s_light_tools_are_named_after_its_tool_prefix():
    assert TOOL_PREFIX == PLACE_RULES.tool_prefix
    assert {f"{TOOL_PREFIX}{name}" for name in PLACE_RULES.light_own_tools} <= spawn_line.LIGHT_TOOLS
    assert spawn_line.light([f"{TOOL_PREFIX}{PLACE_RULES.light_own_prefixes[0]}a__b"]) and not spawn_line.light([f"{TOOL_PREFIX}navigate"])


def test_a_head_writes_its_publication_again_before_it_goes_stale():
    line = PLACE_RULES.line
    assert line.poll_seconds + line.ready_refresh_seconds < line.ready_ttl_seconds < line.stale_seconds
