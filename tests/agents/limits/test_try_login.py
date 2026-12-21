"""A try of a login (`try_login`): read by the launch walk's own readers, one per outcome, and remembered as a launch remembers it."""

import asyncio
from uuid import uuid4

import pytest

from galaius.agents import run as launcher
from galaius.agents.limits import quota
from galaius.agents.limits.try_login import TRY_ROLE, TRY_ROLE_PROMPT, TRY_TOUCH, cheapest_models, classified, try_login
from galaius.agents.policy import Policy
from galaius.agents.providers import PROVIDERS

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


@pytest.mark.parametrize("name", list(PROVIDERS))
def test_a_try_reaches_every_program(monkeypatch, tmp_path, name):
    """No program refuses the try itself: past the launch walk's own checks (the CLI and its login stood in for), its command is
    built and run, and its answer read. Codex refused a role with no tool, so its try never left Galaius."""
    provider, ran = PROVIDERS[name], []

    async def signed_in(*_args, **_kwargs):
        return True

    async def answered(argv, **_kwargs):
        ran.append(argv)
        return 0.5, "", "", "", 0
    for attribute, stand_in in {"available": lambda: True, "authenticated": signed_in, "login": lambda *_: "", "sandbox_refusal": lambda: None}.items():
        # On its class: undone on the one shared instance, a patch leaves the old method there, over every later class patch.
        monkeypatch.setattr(type(provider), attribute, staticmethod(stand_in), raising=False)
    monkeypatch.setattr("galaius.agents.limits.try_login.Policy.load", lambda: Policy())
    monkeypatch.setattr("galaius.agents.limits.try_login.cheapest_models", lambda *_: (None,))
    monkeypatch.setattr("galaius.agents.limits.try_login._run", answered)
    environment = {"HOME": str(tmp_path), "PATH": "", **{variable: str(tmp_path / "login") for variable in provider.auth_home_env}}
    tried = asyncio.run(try_login(name, None, environment, 60))
    assert (tried.outcome, tried.detail, len(ran)) == ("works", "", 1)


def test_a_codex_try_has_no_shell_and_writes_nothing():
    argv = PROVIDERS["codex"].command("hi", cwd="/tmp", model=None, mcp_config=None, run_id="r", permission_mode=TRY_TOUCH, agent=TRY_ROLE,
                                      agent_prompt=TRY_ROLE_PROMPT, allowed_tools=list(PROVIDERS["codex"].fewest_tools), environment={}, fence_decides=False)
    assert argv[argv.index("--disable") + 1] == "shell_tool" and "workspace-write" not in argv
    assert not any("network_access=true" in item for item in argv)


def test_a_try_asks_only_models_the_login_is_served(monkeypatch):
    """A ChatGPT login refuses the API's cheapest models one program start at a time: the models its program lists come first."""
    provider = PROVIDERS["codex"]
    monkeypatch.setattr(provider, "served_models", lambda *_: None, raising=False)
    every = [model for model in cheapest_models(provider, {}) if model]
    monkeypatch.setattr(provider, "served_models", lambda *_: frozenset({every[-1].rsplit("/", 1)[-1]}), raising=False)
    assert len(every) > 1 and cheapest_models(provider, {}) == (every[-1], None)
