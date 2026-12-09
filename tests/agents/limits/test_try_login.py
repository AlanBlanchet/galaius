"""A try of a login (`try_login`): read by the launch walk's own readers, one per outcome, and remembered as a launch remembers it."""

import asyncio
from uuid import uuid4

import pytest

from galaius.agents import run as launcher
from galaius.agents.limits import quota
from galaius.agents.providers import PROVIDERS
from galaius.agents.limits.try_login import classified, try_login

WEEK = "You've hit your weekly limit · resets Dec 14, 9am (UTC)"


def test_a_refused_login_reads_login_refused_and_pauses_that_login():
    one = uuid4()
    tried = classified(PROVIDERS["claude"], "OAuth token has expired. Please run /login", model="m", subscription_id=one, login="")
    assert (tried.outcome, tried.detail) == ("login_refused", "OAuth token has expired. Please run /login")
    assert quota.login_pause("claude", subscription=one).reason == "login_lost"


def test_a_vendor_limit_reads_limit_reached_with_its_reset():
    tried = classified(PROVIDERS["claude"], f"starting\n{WEEK}\n", model="m", subscription_id=uuid4(), login="")
    assert tried.outcome == "limit_reached" and (tried.resets_at.month, tried.resets_at.day, tried.resets_at.hour) == (12, 14, 9)
    assert tried.detail == WEEK


def test_words_no_reader_knows_are_no_refusal():
    assert classified(PROVIDERS["claude"], "some other failure", model="m", subscription_id=None, login="") is None


@pytest.mark.parametrize(("code", "outcome"), [("provider_off", "program_off"), ("unauthenticated", "login_refused"), ("cli_missing", "failed")])
def test_the_launch_walks_pre_start_check_decides_before_anything_runs(monkeypatch, code, outcome):
    """Its program switched off, its login signed out, its CLI absent: answered from the launch walk's own check, nothing started."""
    async def refused(*_args, **_kwargs):
        return launcher._skip(code, f"{code} here")
    monkeypatch.setattr(launcher, "_unavailable", refused)
    monkeypatch.setattr("galaius.agents.limits.try_login.cheapest_models", lambda *_: pytest.fail("a refused try runs nothing"))
    tried = asyncio.run(try_login("claude", None, {"HOME": "/nonexistent", "PATH": ""}, 60))
    assert (tried.outcome, tried.detail) == (outcome, f"{code} here")


def test_a_subscription_with_no_folder_here_reads_login_refused():
    assert asyncio.run(try_login("claude", uuid4(), {"PATH": ""}, 60)).outcome == "login_refused"
