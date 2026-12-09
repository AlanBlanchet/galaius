"""A PC leaving its link on purpose says why first (`MachineRunner.say_leaving`): the server keeps it for the PC's page while it is away."""

import asyncio
import json

import pytest
import websockets

from galaius.machine.connection.runner import MachineRunner


class Socket:
    def __init__(self, failure: BaseException | None = None, hang: bool = False) -> None:
        self.sent: list[dict] = []
        self.failure, self.hang = failure, hang

    async def send(self, text: str) -> None:
        if self.hang:
            await asyncio.Event().wait()
        if self.failure is not None:
            raise self.failure
        self.sent.append(json.loads(text))


def test_it_says_updating_on_the_link() -> None:
    socket = Socket()
    asyncio.run(MachineRunner.say_leaving(socket, "updating"))
    assert socket.sent == [{"type": "leaving", "why": "updating"}]


@pytest.mark.parametrize("socket", [Socket(failure=websockets.ConnectionClosed(None, None)), Socket(failure=OSError("reset")), Socket(hang=True)])
def test_a_link_that_is_gone_or_stuck_never_holds_the_leaving(socket) -> None:
    asyncio.run(asyncio.wait_for(MachineRunner.say_leaving(socket, "updating", within=0.1), 2))
    assert socket.sent == []
