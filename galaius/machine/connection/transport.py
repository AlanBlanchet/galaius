"""The machine channel: its address on the server and the websocket opened to it."""

import asyncio
import logging
import socket
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import TypeVar
import websockets
from websockets.uri import get_proxy, parse_uri
from galaius import USER_AGENT
from galaius.account.tls import server_tls
from galaius.machine.connection.config import MachineConfig

logger = logging.getLogger(__name__)
T = TypeVar("T")

#: The link's own threads: what it needs to get in and say so (its socket, a heartbeat's content, the report of why it is down) never
#: waits for the loop's shared pool, which a loaded computer's other work fills (2026-12-09 12:43-12:52 UTC, load 40-62: no try for
#: 9 min). A heartbeat and a report keep one call in flight each; a socket open, one per try, can queue behind a hung
#: name resolver, the retry schedule (at most 20 s apart) keeping that queue short, and every caller waits a bounded time.
LINK_THREADS = ThreadPoolExecutor(max_workers=4, thread_name_prefix="galaius-link")


def channel_url(server_url: str) -> str:
    return MachineConfig.endpoint_on(server_url, "/v1/machine-channel", socket=True)


def channel(endpoint: str, token: str, open_timeout: float = 10, close_timeout: float = 3, ping_interval: float | None = 20, max_size: int = 1024 * 1024,
            sock: socket.socket | None = None) -> websockets.connect:
    """The machine channel at `endpoint`, trusting what every HTTP call to the server trusts (`server_tls`), over `sock` when
    `opened` gave one."""
    return websockets.connect(endpoint, additional_headers={"Authorization": f"Bearer {token}"}, user_agent_header=USER_AGENT,
                              ssl=server_tls() if endpoint.startswith("wss:") else None, open_timeout=open_timeout,
                              close_timeout=close_timeout, ping_interval=ping_interval, max_size=max_size, **({"sock": sock} if sock else {}))


def opened(endpoint: str, timeout: float) -> socket.socket | None:
    """The TCP socket to `endpoint`'s server, its name resolved on the calling thread: the loop resolves names on its shared pool,
    where a full pool failed every try (`LINK_THREADS`). None when a proxy carries the link: websockets opens that one."""
    uri = parse_uri(endpoint)
    return None if get_proxy(uri) is not None else socket.create_connection((uri.host, uri.port), timeout=timeout)


async def off_loop(within: float, call: Callable[..., T], *args: object, late: Callable[[T], object] | None = None) -> T:
    """`call(*args)` on `LINK_THREADS`, waited `within` s at most: past that TimeoutError, the call goes on alone and `late` gets what
    it returns then (a socket nobody took is closed there)."""
    done = asyncio.get_running_loop().run_in_executor(LINK_THREADS, call, *args)
    try:
        return await asyncio.wait_for(asyncio.shield(done), within)
    except (TimeoutError, asyncio.CancelledError):
        done.add_done_callback(lambda finished: _after(finished, late))
        raise


def _after(finished: "asyncio.Future[T]", late: Callable[[T], object] | None) -> None:
    if finished.cancelled():
        return
    if (error := finished.exception()) is not None:
        logger.info("link work given up on ended later in %s: %s", type(error).__name__, error)
    elif late is not None:
        late(finished.result())
