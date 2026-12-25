"""A browser session under way, driven by the native MCP server (`rust/front`, `mcp::browser`) until a call needed this one:
taken over live, page, script state and all, by connecting to its Playwright driver in the middle of its life."""

import asyncio
import os

from playwright.async_api import Browser, Playwright
from pydantic import BaseModel, ConfigDict, Field


def takes_over() -> bool:
    """Whether the Playwright installed here is one whose sessions can be taken over: the native server opens none where not."""
    try:
        from galaius.browser import handed_driver  # noqa: F401, PLC0415 - see its own words
    except ImportError:
        return False
    return True


class HandedBrowser(BaseModel):
    """What the native server says of the session it hands over (`mcp_relay.TAKEN`)."""

    model_config = ConfigDict(frozen=True)
    session: str
    #: Where its driver answers; None: its browser is closed, and opens again with `state`.
    socket: str | None = None
    #: Its cookies, storage and address (`BrowserManager.save_state`).
    state: dict | None = None
    #: Where its last call left it.
    left_on: str | None = None
    #: `emulate_device`'s profile, and the forced media features.
    device: dict = Field(default_factory=dict)
    media: dict = Field(default_factory=dict)
    #: How the next dialog is answered.
    dialog: dict | None = None
    notes: list[str] = Field(default_factory=list)
    network: list[dict] = Field(default_factory=list)
    console: list[dict] = Field(default_factory=list)
    #: Why its page is dead.
    crashed: str | None = None

    async def opened(self) -> tuple[Playwright, Browser]:
        """Its driver, connected to, and its browser; the socket is this user's alone."""
        if self.socket is None or os.stat(self.socket).st_uid != os.getuid():
            raise ConnectionError("no driver of this user's to take the browser session over from")
        from galaius.browser.handed_driver import HandedDriver  # noqa: PLC0415 - see its own words

        return await HandedDriver(asyncio.get_running_loop(), self.socket).opened()
