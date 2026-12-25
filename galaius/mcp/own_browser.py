"""What the native MCP server (`rust/front`, `mcp serve`) opens a caller's own browser session with, when that caller may
have one there: the checks a call goes through in `galaius.server.core`, asked by `python -m galaius.mcp.own_browser` with the
caller's hello on its input. `null`, or no answer at all, leaves the call to the Python server, which does it or refuses it."""

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

from playwright._impl._driver import compute_driver_executable, get_driver_env
from pydantic import BaseModel, ConfigDict

from galaius.account.caller import Caller
from galaius.actions.models import CLOSEST_CANDIDATES_JS, HAS_TEXT_JS
from galaius.agents import lending, messaging
from galaius.browser.handover import takes_over
from galaius.browser.manager import chromium_launch_kwargs
from galaius.browser.settle import ANIMATIONS_OVER_JS, SETTLE_JS
from galaius.browser.state import FOCUS_JS, PAGE_TEXT_JS, VISIBLE_TEXT_JS
from galaius.catalog.calling_model import CallerModel
from galaius.config.settings import Config
from galaius.config.user import UserConfig
from galaius.host.paths import from_store
from galaius.mcp.endpoint import SharedEndpoint
from galaius.runtime import config as live


class DriverStart(BaseModel):
    """Playwright's driver, as its Python client starts it."""

    command: list[str]
    env: dict[str, str]


class PageScripts(BaseModel):
    """The scripts a step runs in the page, each written once in the module that runs it here."""

    settle: str = SETTLE_JS
    animations: str = ANIMATIONS_OVER_JS
    visible_text: str = VISIBLE_TEXT_JS
    focus: str = FOCUS_JS
    page_text: str = PAGE_TEXT_JS
    closest: str = CLOSEST_CANDIDATES_JS
    has_text: str = HAS_TEXT_JS


class OwnBrowser(BaseModel):
    """`rust/front` `mcp::browser::session::Settings`."""

    model_config = ConfigDict(frozen=True)
    #: Stands for the browser's program in `env`: the driver names it.
    EXECUTABLE: ClassVar[str] = "{executable}"
    #: The run calling; None: the person's own client.
    run: str | None
    #: The calling model when it takes no picture.
    blind: str | None
    driver: DriverStart
    #: `BrowserType.launch`'s parameters on the wire, but its environment.
    launch: dict
    env: dict[str, str]
    viewport: tuple[int, int]
    timeout: int
    idle: int
    picture_width: int
    out: Path
    scripts: PageScripts = PageScripts()

    @classmethod
    def of(cls, caller: Caller, config: Config) -> "OwnBrowser | None":
        """`caller`'s, or None when the Python server is to open it: a community run's (its lent site alone), a read-only or fenced
        run's (a server of its own), a browser the native server does not drive (another engine, a profile kept on disk), or whose
        session it could not hand over (`takes_over`)."""
        if any(caller.environment.get(name) for name in (lending.LENT_RUN, *SharedEndpoint.CONFIGURING)) or config.scratch is not None:
            return None
        if config.browser_type != "chromium" or config.browser_profile_dir or from_store() or not takes_over():
            return None
        with caller.bound():
            run = messaging.asking_run()
            if lending.borrower(run) is not None:
                return None
            model = CallerModel.current()
        kwargs = cls._launch(config)
        env = kwargs.pop("env", {})
        node, script = compute_driver_executable()
        return cls(run=run, blind=None if model.reads_images else model.id, driver=DriverStart(command=[node, script, "run-driver"], env=cls._added(get_driver_env())),
                   launch={cls._wired(name): value for name, value in kwargs.items()} | {"timeout": 180_000}, env=cls._added(env),
                   viewport=(config.viewport_width, config.viewport_height), timeout=config.wait_timeout, idle=max(config.session_idle_ttl, 0),
                   picture_width=config.screenshot_max_width, out=Path(config.debug_dir).expanduser().absolute())

    @classmethod
    def _launch(cls, config: Config) -> dict:
        launcher = SimpleNamespace(name="chromium", executable_path=cls.EXECUTABLE)
        limits = (None if limit is None else int(limit) for limit in (config.browser_memory_max, config.browser_memory_low))
        return chromium_launch_kwargs(launcher, config.headless, config.slow_mo, *limits)

    @staticmethod
    def _wired(name: str) -> str:
        first, *rest = name.split("_")
        return first + "".join(part.capitalize() for part in rest)

    @staticmethod
    def _added(env: dict[str, str]) -> dict[str, str]:
        """What `env` says that this process's own environment does not."""
        return {name: value for name, value in env.items() if os.environ.get(name) != value}

    @classmethod
    def main(cls) -> None:
        said = json.load(sys.stdin)
        UserConfig.apply(portable=False)
        found = cls.of(Caller.model_validate(said), live.refresh())
        print("null" if found is None else found.model_dump_json())


if __name__ == "__main__":
    OwnBrowser.main()
