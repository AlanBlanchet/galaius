"""The connection to a Playwright driver in the middle of its life (`handover.HandedBrowser.opened`). It is made of Playwright's own
inner classes, those of the version a release of galaius carries: an install that took another may not have them, and imports this
only where it takes a session over (`handover.takes_over`)."""

import asyncio
from types import SimpleNamespace

from playwright._impl._async_base import mapping
from playwright._impl._browser import Browser as BrowserImpl
from playwright._impl._connection import Connection
from playwright._impl._object_factory import create_remote_object
from playwright._impl._transport import PipeTransport
from playwright.async_api import Browser, Playwright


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
