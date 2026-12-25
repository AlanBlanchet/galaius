"""A browser session under way, driven by the native MCP server (`rust/front`, `mcp::browser`) until a call needed this one:
taken over live, page, script state and all, by connecting to its Playwright driver in the middle of its life."""

import asyncio
import os
from types import SimpleNamespace

from playwright._impl._async_base import mapping
from playwright._impl._browser import Browser as BrowserImpl
from playwright._impl._connection import Connection
from playwright._impl._object_factory import create_remote_object
from playwright._impl._transport import PipeTransport
from playwright.async_api import Browser, Playwright
from pydantic import BaseModel, ConfigDict, Field


class HandedDriver(PipeTransport):
    """Playwright's own transport, over a socket at whose other end the driver runs already."""

    def __init__(self, loop: asyncio.AbstractEventLoop, socket: str) -> None:
        super().__init__(loop)
        self._socket = socket

    async def connect(self) -> None:
        self._stopped_future = asyncio.Future()
        try:
            reader, writer = await asyncio.open_unix_connection(self._socket)
        except OSError as error:
            self.on_error_future.set_exception(error)
            raise

        async def ended() -> None:
            writer.close()

        self._proc = SimpleNamespace(stdin=writer, stdout=reader, communicate=ended)
        self._output = writer

    async def opened(self) -> tuple[Playwright, Browser]:
        """What `async_playwright().start()` gives, of this driver (`PlaywrightContextManager.__aenter__`), and the browser it runs
        (as `BrowserType.connect` finds one launched elsewhere)."""
        connection = Connection(None, create_remote_object, self, self._loop)
        running = self._loop.create_task(connection.run())
        await asyncio.wait({self.on_error_future, connection.playwright_future, running}, return_when=asyncio.FIRST_COMPLETED)
        if not connection.playwright_future.done():
            connection.playwright_future.cancel()
            raise ConnectionError("the browser session's driver did not answer")
        playwright = connection.playwright_future.result()
        browser = next(found for found in connection._objects.values() if isinstance(found, BrowserImpl))
        browser._connect_to_browser_type(playwright.chromium)
        opened = Playwright(playwright)
        opened.stop = connection.stop_async
        return opened, mapping.from_impl(browser)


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
        return await HandedDriver(asyncio.get_running_loop(), self.socket).opened()
