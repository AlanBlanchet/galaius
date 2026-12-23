"""The app language of the account a PC works for reaches its runs: told on the machine link, kept on the PC, named on each turn's card."""

import asyncio
import json
import os
import uuid

import pytest
import websockets

from galaius.account.app_language import AppLanguage
from galaius.agents.catalog import relations
from galaius.host.paths import UserPaths
from galaius.machine.connection import inventory, transport
from galaius.machine.connection.config import MachineConfig
from galaius.machine.connection.runner import MachineRunner
from tests.support import register_run


@pytest.mark.asyncio
async def test_the_language_the_server_tells_is_on_the_next_card_and_in_the_next_hello(tmp_path, monkeypatch):
    """Owner 2026-12-23: his app was in English, his agents titled their work in French. Told « en », then « fr » as he changes it; a language
    this release does not know leaves the one held; a card says nothing before the first."""
    for name in ("runtimes", "accelerators", "functions"):
        monkeypatch.setattr(inventory, name, lambda *_: [])
    monkeypatch.setattr(inventory, "resources", lambda _: {})
    monkeypatch.setattr("galaius.machine.connection.runner.available", lambda: (False, ""))
    run = register_run(str(uuid.uuid4()), agent="main", name="main", task="ship it", pid=os.getpid())
    # Not the machine file's own name: a card then reads the agents from no server.
    runner = MachineRunner(UserPaths.config() / "link.json")
    config = MachineConfig(server_url="http://127.0.0.1:9", workspace_id=uuid.uuid4(), machine_id=uuid.uuid4(), token="iwm_" + "x" * 48,
                           permission_ceiling="full_access", working_directory=tmp_path)
    runner.save(config)
    finished, hellos = asyncio.get_running_loop().create_future(), []

    def on_card() -> list[str]:
        return [line for line in relations.card(run).splitlines() if line.startswith("App language")]

    async def server(socket):
        try:
            hellos.append(json.loads(await socket.recv())["app_language"])
            if len(hellos) == 2:
                await socket.send(json.dumps({"type": "revoked"}))
                return finished.set_result(None)
            assert on_card() == []
            for told, named in (("en", "English"), ("fr", "French"), ("de", "French")):
                await socket.send(json.dumps({"type": "app_language", "language": told}))
                async with asyncio.timeout(3):
                    while on_card() != [f"App language: {named}."]:
                        await asyncio.sleep(0.01)
        except BaseException as error:
            finished.set_exception(error)

    async with websockets.serve(server, "127.0.0.1", 0) as endpoint:
        monkeypatch.setattr(transport, "channel_url", lambda _: f"ws://127.0.0.1:{endpoint.sockets[0].getsockname()[1]}")
        connection = asyncio.create_task(runner.connect(config))
        try:
            await asyncio.wait_for(asyncio.shield(finished), 15)
        finally:
            connection.cancel()
            await asyncio.gather(connection, return_exceptions=True)
    assert hellos == [None, "fr"]
    AppLanguage.default().forget()
    assert on_card() == []
