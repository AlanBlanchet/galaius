"""The link's beats on a thread of their own: what tells the server this PC is on while its loop answers nothing."""

import logging
import threading
import time
from types import TracebackType

import httpx
from galaius import USER_AGENT
from galaius.account.tls import server_tls
from galaius.machine.connection.config import MachineConfig

logger = logging.getLogger(__name__)


class Beats:
    """One link's beats, posted to the server every `every` s by their own thread, from `with` (once the hello names them, `said`) to the
    link's end. A loaded PC's loop answered nothing for 5-163 s while on (2026-12-07), and its shared pools fill: neither ever delays a
    beat, so the server tells a PC that is on from one asleep, cut off or frozen within a few beats instead of its 180 s keepalive."""

    every = 5.0

    def __init__(self, config: MachineConfig) -> None:
        self.url = config.endpoint("/v1/machine-channel/beat")
        self._token = config.token.get_secret_value()
        self._ended = threading.Event()
        self._thread = threading.Thread(target=self._run, name="galaius-beat", daemon=True)

    @classmethod
    def said(cls) -> dict[str, float]:
        """What the hello says of them (`{"beat": …}`): a server that reads it ends this link once it heard nothing for a few beats."""
        return {"every": cls.every}

    def __enter__(self) -> "Beats":
        self._thread.start()
        return self

    def __exit__(self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None) -> None:
        self._ended.set()      # never joined: a post in flight ends alone, within its timeout

    def _run(self) -> None:
        """Beats until the link ends, whatever a post raises: a thread that died left a Windows lab PC beating no more while its link
        lived (2026-12-17, right after its loop was held 60 s), and the next stall of its loop would have read it offline."""
        failed, due = "", time.monotonic()
        headers = {"User-Agent": USER_AGENT, "Authorization": f"Bearer {self._token}"}
        while not self._ended.is_set():
            try:
                with httpx.Client(verify=server_tls(), timeout=max(1.0, self.every - 1), headers=headers) as http:
                    while not self._ended.wait(max(0.0, (due := max(due + self.every, time.monotonic() - self.every)) - time.monotonic())):
                        try:
                            answer = http.post(self.url)
                            said = "" if answer.status_code in (204, 404) else f"HTTP {answer.status_code}"   # 404: its hello not read yet, or an older server
                        except httpx.HTTPError as error:
                            said = f"{type(error).__name__}: {error}"
                        if said and said != failed:
                            logger.info("a beat did not reach the server (%s); the next one tries again", said)
                        failed = said
            except Exception as error:      # noqa: BLE001 -- anything else: said once, a new client, the beats go on
                said = f"{type(error).__name__}: {error}"
                if said != failed:
                    logger.warning("a beat failed (%s); the beats go on", said, exc_info=error)
                failed = said
                self._ended.wait(min(1.0, self.every))
