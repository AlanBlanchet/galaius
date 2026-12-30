"""What held the link's loop while it answered nothing: every thread's stack, written by a thread of our own."""

import logging
import sys
import threading
import time
from typing import IO

logger = logging.getLogger(__package__)


def stacks() -> str:
    """Every other thread's stack, as faulthandler prints it. Python hands out the frames under the interpreter lock and keeps each one while it is
    read: `faulthandler.dump_traceback_later` reads them as they run, without that lock, and crashed its process within 0.7 s, 6 times of 6, beside one busy thread
    (3.12.8, 2026-12-29, one dump each 4 ms): the link of a PC must outlive what is written about it."""
    names = {thread.ident: thread.name for thread in threading.enumerate()}
    written = []
    for ident, frame in sys._current_frames().items():
        if ident == threading.get_ident():
            continue
        written.append(f"Thread 0x{ident:016x} [{names.get(ident, '?')}] (most recent call first):")
        while frame is not None:
            written.append(f'  File "{frame.f_code.co_filename}", line {frame.f_lineno} in {frame.f_code.co_name}')
            frame = frame.f_back
        written.append("")
    return "\n".join(written) + "\n"


class StallWatch:
    """Writes `stacks` to `written` once the loop missed its `beat` for `seconds`, once per stall. The file is the watch's own until `close`.

    Native code that keeps the interpreter lock keeps this thread waiting too: the stacks are then taken as it lets go, the call that held it
    still the line its thread stands on, and how long the watch itself was held is written above them."""

    def __init__(self, written: IO[str], seconds: float, cap: int) -> None:
        self._written, self._seconds, self._cap = written, seconds, cap
        self._beat, self._ended = time.monotonic(), threading.Event()
        threading.Thread(target=self._watch, name="galaius-loop-stalls", daemon=True).start()

    def beat(self) -> None:
        self._beat = time.monotonic()

    def close(self) -> None:
        """Ends the watch, which closes its file: the loop never waits for a stack being written."""
        self._ended.set()

    def _watch(self) -> None:
        said = None   # the beat whose stall is written already
        with self._written:
            while True:
                beat = self._beat
                due = time.monotonic() + self._seconds / 4 if beat == said else beat + self._seconds
                if self._ended.wait(max(0.0, due - time.monotonic())):
                    return
                if beat != said and beat == self._beat:
                    said = beat
                    self._write(time.monotonic() - due)

    def _write(self, held: float) -> None:
        try:
            if self._written.tell() > self._cap:   # a long-lived link stays under the cap: it starts over
                self._written.seek(0)
                self._written.truncate()
            late = f" This watch was itself held {held:.0f} s more: by native code keeping the interpreter lock, or by the PC." if held >= 1 else ""
            self._written.write(f"Timeout ({self._seconds:g} s) at {time.strftime('%Y-%m-%d %H:%M:%S')}!{late}\n{stacks()}")
            self._written.flush()
        except OSError as error:   # a full disk: the stall is still said in the log
            logger.warning("a loop stall could not be traced: %s", error)
