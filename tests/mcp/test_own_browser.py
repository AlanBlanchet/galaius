"""Who the native server may open a browser for, and what it opens it with (`galaius.mcp.own_browser`): each check the
Python server makes of a caller leaves the call to that server here."""

import subprocess
import sys

import pytest

from galaius.account.caller import Caller
from galaius.agents import lending, messaging
from galaius.agents.gateway.tool_gateway import GatewayServed
from galaius.browser.manager import chromium_launch_kwargs
from galaius.catalog.calling_model import CallerModel
from galaius.config.settings import Config
from galaius.mcp import own_browser
from galaius.mcp.own_browser import OwnBrowser

RUN = "11111111-1111-4111-8111-111111111111"


@pytest.fixture(autouse=True)
def asking(monkeypatch):
    """The run calling, none of them a community run unless a test says so: the suite itself may run inside one."""
    monkeypatch.setattr(messaging, "asking_run", lambda: RUN)
    monkeypatch.setattr(lending, "borrower", lambda run: None)
    monkeypatch.setattr(CallerModel, "current", classmethod(lambda cls: cls()))


def opened(config: dict | None = None, **environment: str) -> OwnBrowser | None:
    return OwnBrowser.of(Caller(environment=environment, cwd="/", pid=0), Config(**(config or {})))


def test_a_run_and_the_person_s_own_client_have_their_browser_there(monkeypatch):
    assert opened().run == RUN
    monkeypatch.setattr(messaging, "asking_run", lambda: None)
    assert opened().run is None


def test_a_community_run_is_left_to_the_server_that_knows_its_lent_site(monkeypatch):
    monkeypatch.setattr(lending, "borrower", lambda run: object() if run == RUN else None)
    assert opened() is None


@pytest.mark.parametrize("name", [lending.LENT_RUN, "GALAIUS_MODELS_JSON", "GALAIUS_CONFIGURED_PROVIDERS", GatewayServed.SCRATCH, GatewayServed.MEDIA_RELAY])
def test_a_connection_with_a_server_of_its_own_has_no_browser_there(name):
    assert opened(**{name: RUN}) is None


@pytest.mark.parametrize("config", [{"browser_type": "firefox"}, {"browser_profile_dir": "/somewhere"}])
def test_a_browser_the_native_server_does_not_drive_is_the_python_server_s(config):
    assert opened(config) is None


def test_a_program_from_the_store_opens_none_there(monkeypatch):
    monkeypatch.setattr(own_browser, "from_store", lambda: True)
    assert opened() is None


def test_an_install_with_another_playwright_works_and_has_none_taken_over():
    """2026-12-25: a runtime with Playwright 1.66, whose inner modules are named otherwise, could not import the server."""
    code = ("import sys\nsys.modules['galaius.browser.handed_driver'] = None\n"
            "import galaius.browser.handover as handover, galaius.browser.manager, galaius.server.shared\nprint(handover.takes_over())")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert done.stdout.split() == ["False"], done.stderr[-1500:]


def test_a_model_that_takes_no_picture_is_named(monkeypatch):
    monkeypatch.setattr(CallerModel, "current", classmethod(lambda cls: cls(id="devstral-2512", reads_images=False)))
    assert opened().blind == "devstral-2512"


@pytest.mark.skipif(sys.platform == "win32", reason="the native server is a Unix program")
def test_the_browser_is_launched_as_the_python_server_launches_it():
    """Every launch parameter goes over under its name on the wire; only the environment goes beside."""
    from types import SimpleNamespace

    config = Config(headless=True)
    limits = (None if limit is None else int(limit) for limit in (config.browser_memory_max, config.browser_memory_low))
    python = chromium_launch_kwargs(SimpleNamespace(name="chromium", executable_path=OwnBrowser.EXECUTABLE), True, config.slow_mo, *limits)
    launch = opened({"headless": True}).launch
    assert launch["args"] == python["args"] and launch["headless"] is True and "env" not in launch
    assert len(launch) == len(set(python) - {"env"}) + 1, "a timeout, which the Python client adds by itself"
