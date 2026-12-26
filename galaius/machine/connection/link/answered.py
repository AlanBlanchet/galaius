"""What this computer last answered its server's repeated reads (its runs, its programs), so the next one says only what changed since."""

import json
import threading
from collections import OrderedDict
from typing import ClassVar

from galaius_core import MachineAgentAnswer, Repeated


class Answered:
    """The answers the server may name as the one it holds (`{"type": "agent_request", "held": name}`; "": it holds none of that read yet
    and will keep this one). A server that names nothing, one released before, gets each answer whole, and nothing is kept for it."""

    #: The most answers kept, and their most characters: a computer answers a handful of reads over and over.
    KEPT: ClassVar[int] = 24
    LARGEST: ClassVar[int] = 8 * 1024**2

    def __init__(self) -> None:
        self._kept: OrderedDict[str, str] = OrderedDict()
        self._one = threading.Lock()

    def message(self, answer: MachineAgentAnswer, held: object) -> str:
        """The channel's message carrying `answer`: what changed since the one named `held` where that is shorter, else all of it."""
        value = answer.model_dump(mode="json")
        said = json.dumps(value)
        whole = f'{{"type": "agent_answer", "result": {said}}}'
        if not isinstance(held, str) or answer.error is not None:
            return whole
        with self._one:
            before = self._kept.get(held)
        since = None if before is None else Repeated.since(json.loads(before), value)
        with self._one:
            if before is not None:
                self._kept.move_to_end(held)   # the server may not hear this one, and name that one again
            self._kept[since.now if since is not None else Repeated.name(value)] = said
            while len(self._kept) > self.KEPT or len(self._kept) > 1 and sum(map(len, self._kept.values())) > self.LARGEST:
                self._kept.popitem(last=False)
        if since is None:
            return whole
        part = json.dumps({"type": "agent_answer", "request_id": str(answer.request_id), "repeated": since.model_dump(mode="json")})
        return part if len(part) < len(whole) else whole
