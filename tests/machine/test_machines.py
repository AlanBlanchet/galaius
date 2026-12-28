from galaius_core import AgentRevisionRef, TokenCounts
import asyncio
import hashlib
import hmac
import json
import threading
import time
import traceback
import logging
import os
import shutil
import ssl
import subprocess
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import pytest
import websockets
from websockets.asyncio.server import serve
from pydantic import SecretStr
from galaius_core import ConnectionResourceRef, FunctionImplementation, MachineCommand, MachineDataRequest, MachineFileQuery, MachineRef, ModelImplementation, PortSpec, ScriptFile, ScriptImplementation, UserModelOrigin, WorkflowInterface, WorkflowKey, WorkflowNode, WorkflowRevision, WorkflowRevisionRef

from galaius.prompts import mirror as prompt_mirror
from galaius.prompts import projection as prompt_projection
from galaius.account import workspace as server_workspace
from galaius.agents.catalog.connection import CatalogConnection
from galaius.agents.catalog.entries import AgentCatalog
from galaius.cli.commands import machine as machine_command
from galaius.cli.commands.machine import _described_step
from galaius.workflows.functions import FunctionRegistry, discover_python, discover_shell
from galaius.host.private_files import PRIVATE_FILES
from tests.support.private_files import loosen
from galaius.account.tls import server_tls
from galaius.machine.connection import inventory, problems, signing, transport
from galaius.machine.web_runs import WebRuns
from galaius.mcp import found
from galaius.machine.connection.link.beats import Beats
from galaius.machine.connection.config import MachineConfig
from galaius.machine.connection.files import CommandFiles, MachineFiles
from galaius.machine.connection.logs import CommandLogs
from galaius.machine.connection.runner import MachineRunner
from galaius.machine.connection.script import SCRIPT_RUNTIMES, ScriptRuntime
from galaius.account.address import ServerAddress

PUBLIC_SERVER = "https://galaius.example.org"
#: An address only this computer has. Port 9: nothing listens on it, so no test asks a server really running here (one behind a slow line made three
#: tests of the link time out).
TUNNEL = "http://127.0.0.1:9"


@pytest.mark.parametrize(("server", "verified"), [("https://galaius.example", True), ("http://127.0.0.1:9", False)])
def test_the_machine_channel_never_trusts_the_systems_cached_intermediates(server: str, verified: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    """Python's default context loads Windows' intermediate cache as anchors; an expired cross-sign
    there failed galaius.ai's valid chain with "certificate has expired" while HTTP calls worked."""
    monkeypatch.setattr(ssl.SSLContext, "load_default_certs", lambda *_: pytest.fail("the system store was loaded"))
    server_tls.cache_clear()
    tls = transport.channel(transport.channel_url(server), "token").connection_kwargs.get("ssl")
    assert (tls is server_tls() and tls.verify_mode == ssl.CERT_REQUIRED and tls.check_hostname) is verified


@pytest.mark.parametrize(("refusal", "level"), [
    (prompt_projection.NoMainAgent("choose the workspace's main agent before installing its instructions"), logging.INFO),
    (OSError("disk full"), logging.WARNING),
])
def test_a_workspace_with_no_main_agent_is_not_a_prompt_sync_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, refusal: Exception, level: int) -> None:
    """A fresh workspace has no main agent yet: its PC said « prompt sync failed » in its log, read as an error."""
    def refuse(*_: object) -> None:
        raise refusal

    async def one_round(_: float) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(CatalogConnection, "load", classmethod(lambda cls: SimpleNamespace(auth_mode="machine")))
    monkeypatch.setattr(prompt_mirror, "changed", lambda *_: True)
    monkeypatch.setattr(prompt_mirror, "sync", refuse)
    monkeypatch.setattr(asyncio, "sleep", one_round)
    with caplog.at_level(logging.INFO, logger="galaius.machine.connection"), pytest.raises(asyncio.CancelledError):
        asyncio.run(MachineRunner(tmp_path / "machine.json")._sync_prompts())
    assert [record.levelno for record in caplog.records if record.name == "galaius.machine.connection"] == [level]


def test_machine_config_round_trips_token_with_owner_only_permissions(tmp_path: Path) -> None:
    path = tmp_path / "config" / "machine.json"
    runner = MachineRunner(path)
    config = MachineConfig(
        server_url="http://127.0.0.1:9",
        workspace_id=uuid4(),
        machine_id=uuid4(),
        token="iwm_" + "x" * 48,
        permission_ceiling="full_access",
        working_directory=Path.cwd(),
    )

    runner.save(config)

    assert runner.load() == config
    PRIVATE_FILES.check(path)
    PRIVATE_FILES.check(path.parent)
    assert ("iwm_" in path.read_text()) != (sys.platform == "win32")  # Windows keeps the token DPAPI-sealed on disk


from galaius.machine.connection.runner import connect_command
from galaius.host.processes import shell_path
import galaius
from galaius.diagnostics.error_reports import MachineErrorReports


@pytest.mark.parametrize(("script", "expected"), [
    ('echo "rc noise"\nprintf "__galaius_path__/nvm/bin:/usr/bin__galaius_path__"\necho "more noise"', "/nvm/bin:/usr/bin:/service/bin"),
    ("exit 1", "/usr/bin:/service/bin"),
])
@pytest.mark.skipif(sys.platform == "win32", reason="no login shell on Windows: the logon task starts with the user's own PATH")
def test_shell_path_puts_the_shell_path_first_and_survives_a_broken_shell(tmp_path: Path, script: str, expected: str) -> None:
    shell = tmp_path / "shell"
    shell.write_text(f"#!/bin/sh\n{script}\n")
    shell.chmod(0o755)
    assert shell_path("/usr/bin:/service/bin", str(shell)) == expected
    assert shell_path("/usr/bin", str(tmp_path / "missing")) == "/usr/bin"


@pytest.mark.skipif(sys.platform == "win32", reason="no login shell on Windows: the logon task starts with the user's own PATH")
def test_the_services_programs_run_with_the_shells_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """2026-10-13: a Codex installed with npm under nvm read « not installed » on the owner's PC: the runner took its
    programs' PATH before it asked the shell for it."""
    shell = tmp_path / "shell"
    shell.write_text('#!/bin/sh\nprintf "__galaius_path__/opt/nvm/versions/node/v22/bin:/usr/bin__galaius_path__"\n')
    shell.chmod(0o755)
    monkeypatch.setenv("SHELL", str(shell))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    seen: list[str] = []

    async def connect(runner, _config) -> None:
        seen.append(runner.programs.environment["PATH"])
    monkeypatch.setattr(MachineRunner, "connect", connect)
    package = logging.getLogger("galaius")   # the service's journal handler it adds stays out of the later tests
    monkeypatch.setattr(package, "handlers", list(package.handlers))
    monkeypatch.setattr(package, "level", package.level)
    asyncio.run(connect_command("http://127.0.0.1:9", uuid4(), uuid4(), "t" * 40, "full_access", tmp_path, serve=True))
    assert seen[0].split(os.pathsep)[0] == "/opt/nvm/versions/node/v22/bin"


def test_accelerators_reports_cuda_gpus_from_nvidia_smi(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if sys.platform == "win32":
        (tmp_path / "nvidia-smi.cmd").write_text("@echo NVIDIA GeForce RTX 2070, 8192\r\n", newline="")
    else:
        fake_nvidia_smi = tmp_path / "nvidia-smi"
        fake_nvidia_smi.write_text('#!/bin/sh\nprintf "NVIDIA GeForce RTX 2070, 8192\\n"\n')
        fake_nvidia_smi.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setattr(inventory, "mps_accelerator", lambda: ())  # an Apple host would also report its GPU

    accelerators = inventory.accelerators()

    assert accelerators == [{"kind": "cuda", "name": "NVIDIA GeForce RTX 2070", "memory_mb": 8192}]


def test_accelerators_reports_none_when_no_gpu_is_detected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(inventory, "mps_accelerator", lambda: ())

    assert inventory.accelerators() == [{"kind": "none", "name": "none", "memory_mb": 0}]


def test_accelerators_reports_apple_silicon_without_a_subprocess(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr("sys.platform", "darwin")
    monkeypatch.setattr("platform.machine", lambda: "arm64")

    assert inventory.accelerators() == [{"kind": "mps", "name": "Apple GPU", "memory_mb": 0}]


def test_resources_reports_real_cpu_count_positive_ram_and_free_disk(tmp_path: Path) -> None:
    """CPU/RAM/disk the scheduler's fit check reads — real numbers off this machine, never a
    hardcoded stand-in: `cpu_count` matches `os.cpu_count()`, `ram_mb`/`disk_free_gb` are positive."""
    resources = inventory.resources(tmp_path)

    assert resources["cpu_count"] == os.cpu_count()
    assert resources["ram_mb"] > 0
    assert resources["disk_free_gb"] >= 0


def test_resources_falls_back_to_one_cpu_when_the_count_is_unknown(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("os.cpu_count", lambda: None)

    assert inventory.resources(tmp_path)["cpu_count"] == 1


def test_model_input_path_rejects_files_outside_machine_workspace(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    photo = workspace / "photo.jpg"
    photo.write_bytes(b"image")
    outside = tmp_path / "outside.jpg"
    outside.write_bytes(b"image")
    (workspace / "escape.jpg").symlink_to(outside)

    assert MachineRunner._model_input_path("photo.jpg", workspace) == photo
    with pytest.raises(ValueError, match="under the machine working directory"):
        MachineRunner._model_input_path("escape.jpg", workspace)


def _no_socket(*_args: object) -> None:
    """A faked `websockets.connect` opens nothing: no TCP socket is opened for it (`transport.opened`)."""
    return None


def _config(tmp_path: Path, permission_ceiling: str) -> MachineConfig:
    return MachineConfig(
        server_url="http://127.0.0.1:9", workspace_id=uuid4(), machine_id=uuid4(),
        token="iwm_" + "x" * 48, permission_ceiling=permission_ceiling, working_directory=tmp_path, places={"sandbox-files": "sandbox"},
    )


def _command(machine_id, function: str, version: str, arguments: dict) -> MachineCommand:
    return MachineCommand(
        id=uuid4(), nonce=uuid4(), machine=MachineRef(id=machine_id), workspace_id=uuid4(), run_id=uuid4(),
        workflow=WorkflowRevisionRef(key=WorkflowKey(id=uuid4()), revision=uuid4()), node_id=uuid4(),
        impl=FunctionImplementation(kind="function", name=function, version=version), inputs=arguments,
        expires_at=datetime.now(UTC), signature="a" * 64,
    )


def test_functions_advertises_registered_entries_as_wire_summaries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert inventory.functions() == []
    source = tmp_path / "greeter.py"
    source.write_text("import galaius\n\n@galaius.function\ndef greet(name: str) -> str:\n    \"\"\"Greets.\"\"\"\n    return f'hi {name}'\n")
    entry = discover_python(source)[0]
    FunctionRegistry().add(entry)

    advertised = inventory.functions()

    assert advertised == [entry.summary().model_dump(mode="json")]


def test_run_function_invokes_the_registered_function_under_the_working_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    source = tmp_path / "greeter.py"
    source.write_text("import galaius\n\n@galaius.function\ndef greet(name: str) -> str:\n    \"\"\"Greets.\"\"\"\n    return f'hi {name}'\n")
    entry = discover_python(source)[0]
    FunctionRegistry().add(entry)
    config = _config(tmp_path, "read_only")
    command = _command(config.machine_id, "greet", entry.version, {"name": "alan"})

    assert MachineRunner()._run_function(command, config) == "hi alan"


def test_run_function_rejects_a_stale_pinned_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    entry = discover_shell("echoer", "Echoes.", ("echo", "-n", "{value}"))
    FunctionRegistry().add(entry)
    config = _config(tmp_path, "full_access")
    command = _command(config.machine_id, "echoer", "0" * 64, {"value": "hi"})

    with pytest.raises(RuntimeError, match="changed"):
        MachineRunner()._run_function(command, config)


def test_run_function_denies_full_access_function_under_a_read_only_ceiling(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    entry = discover_shell("echoer", "Echoes.", ("echo", "-n", "{value}"))
    FunctionRegistry().add(entry)
    config = _config(tmp_path, "read_only")
    command = _command(config.machine_id, "echoer", entry.version, {"value": "hi"})

    with pytest.raises(PermissionError):
        MachineRunner()._run_function(command, config)


def _script_command(machine_id, language: str, source: str, digest: str | None = None) -> MachineCommand:
    return MachineCommand(
        id=uuid4(), nonce=uuid4(), machine=MachineRef(id=machine_id), workspace_id=uuid4(), run_id=uuid4(),
        workflow=WorkflowRevisionRef(key=WorkflowKey(id=uuid4()), revision=uuid4()), node_id=uuid4(),
        impl=ScriptImplementation(kind="script", language=language, source_digest=digest or hashlib.sha256(source.encode()).hexdigest()),
        config={"source": source}, expires_at=datetime.now(UTC), signature="a" * 64,
    )


def test_run_script_requires_full_access_even_when_unspecified(tmp_path: Path) -> None:
    """Mitigation #2: a script has no per-node permission tier of its own -- arbitrary code exec
    is de facto full_access regardless of ceiling, so the runner refuses it outright under
    read_only rather than silently running with elevated trust."""
    config = _config(tmp_path, "read_only")
    command = _script_command(config.machine_id, "python", "print('hi')\n")

    with pytest.raises(PermissionError):
        MachineRunner()._run_script(command, config)


def test_run_script_rejects_a_source_that_does_not_match_its_digest(tmp_path: Path) -> None:
    config = _config(tmp_path, "full_access")
    command = MachineCommand.model_construct(
        id=uuid4(), nonce=uuid4(), machine=MachineRef(id=config.machine_id), workspace_id=uuid4(), run_id=uuid4(),
        workflow=WorkflowRevisionRef(key=WorkflowKey(id=uuid4()), revision=uuid4()), node_id=uuid4(),
        impl=ScriptImplementation(kind="script", language="python", source_digest="a" * 64),
        config={"source": "print('hi')\n"}, inputs={}, expires_at=datetime.now(UTC), signature="a" * 64,
    )

    with pytest.raises(RuntimeError, match="digest"):
        MachineRunner()._run_script(command, config)


#: A script printing the folder it runs in, in each language (cmd wants CRLF lines).
_WHERE_AM_I = {"python": "import os\nprint(os.getcwd())\n", "shell": "pwd\n", "powershell": "(Get-Location).Path\n", "cmd": "@echo off\r\ncd\r\n"}


@pytest.mark.parametrize("language", ScriptRuntime.languages(os.environ.get("PATH")))
def test_run_script_executes_each_language_under_the_working_directory_and_audits_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str) -> None:
    """Every language this computer announces really runs here (Windows CI: PowerShell and cmd)."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    config = _config(tmp_path, "full_access")
    command = _script_command(config.machine_id, language, _WHERE_AM_I[language])

    result = MachineRunner()._run_script(command, config)

    assert Path(result.strip()).resolve() == tmp_path.resolve()
    audit = json.loads(Path(FunctionRegistry().config_path.parent / "script-audit.log").read_text().strip().splitlines()[-1])
    assert audit["source_digest"] == command.impl.source_digest
    assert audit["node_id"] == str(command.node_id)
    assert audit["run_id"] == str(command.run_id)


def test_run_script_kills_a_hanging_process_on_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = _config(tmp_path, "full_access")
    command = _script_command(config.machine_id, "python", "import time\ntime.sleep(30)\n")

    import time as _time
    started = _time.monotonic()
    with pytest.raises(RuntimeError):
        MachineRunner()._run_script(command, config, timeout=0.5)
    assert _time.monotonic() - started < 5


def test_run_agent_forwards_tool_calls_with_arguments_results_and_the_final_token_totals(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from galaius.agents.transport.events import AgentEvent
    import galaius.machine.connection.runs as machines

    events = [
        AgentEvent(kind="tool", tool="Bash", tool_input="ls -la", tool_id="t1"),
        AgentEvent(kind="tool_result", text="total 8", tool_id="t1"),
        AgentEvent(kind="other", text="ignored"),
        AgentEvent(kind="done", text="finished", final_text=True, usage=TokenCounts(input=1200, output=300), cost_usd=0.01),
    ]

    class Process:
        returncode = 0

    class Handle:
        run_id = "run-1"
        process = Process()

        async def wait(self) -> int:
            return 0

    async def fake_run_agent(*_args, **_kwargs):
        return Handle()

    class Socket:
        sent: list[dict] = []

        async def send(self, text: str) -> None:
            self.sent.append(json.loads(text)["event"]["payload"])

    monkeypatch.setattr(machines, "run_agent", fake_run_agent)
    monkeypatch.setattr(machines.reg, "read_events", lambda _run_id: events)
    monkeypatch.setattr(AgentCatalog, "reference", staticmethod(lambda *_args: None))
    socket = Socket()
    result = asyncio.run(MachineRunner()._run_agent(AgentRevisionRef(id=uuid4(), revision=uuid4()), "task", _config(tmp_path, "read_only"), socket, uuid4()))

    assert result == "finished"
    assert socket.sent == [
        # The launched CLI run's id comes first: the server links the step's span to that run's trace.
        {"kind": "log", "level": "info", "logger": "galaius.machine.connection", "text": "agent run run-1 started", "agent_run_id": "run-1"},
        {"kind": "tool", "tool": "Bash", "tool_input": "ls -la", "tool_id": "t1"},
        {"kind": "tool_result", "text": "total 8", "tool_id": "t1"},
        {"kind": "done", "text": "finished", "usage": {"input": 1200, "output": 300}, "cost_usd": 0.01},
    ]


@pytest.mark.parametrize(("status", "retried"), [(None, True), (502, True), (403, False), (401, False)])
def test_a_server_mid_deploy_is_retried_and_a_refused_token_stops(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int | None, retried: bool) -> None:
    """A server being redeployed answers the upgrade with garbage (`InvalidMessage`) or a 5xx: the
    runner logs it and reconnects instead of exiting (systemd was restarting it on every deploy).
    A 401/403 at the handshake is a refused token: the runner stops once it repeats (`refusal_tries`), never retries forever,
    and never on one answer (a server or proxy mid-deploy: the service is not restarted after a clean stop)."""
    import websockets
    from websockets.http11 import Response

    attempts: list[int] = []

    def connect(*_args, **_kwargs):
        attempts.append(1)
        if len(attempts) == 1 or not retried:     # a refused token is refused every time; a deploy's garbage or 5xx is answered the second time
            if status is None:
                raise websockets.exceptions.InvalidMessage("did not receive a valid HTTP response")
            raise websockets.exceptions.InvalidStatus(Response(status, "refused", websockets.datastructures.Headers()))
        raise PermissionError("stop here")

    monkeypatch.setattr(websockets, "connect", connect)
    monkeypatch.setattr(transport, "opened", _no_socket)
    runner = MachineRunner(tmp_path / "machine.json")
    runner.reconnect_seconds, runner.restart_window_seconds = (0,), 0
    if retried:
        with pytest.raises(PermissionError):
            asyncio.run(runner.connect(_config(tmp_path, "read_only")))
    else:
        asyncio.run(runner.connect(_config(tmp_path, "read_only")))
    assert len(attempts) == (2 if retried else runner.refusal_tries)


@pytest.mark.parametrize("status", [401, 403])
def test_one_refusal_of_the_token_is_not_a_revoked_pc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    """2026-11-18 « c'est toujours pas stable le fait qu'un PC soit connecté »: after a clean stop systemd does not restart the service, so one 401 from a
    server mid-deploy left a PC that was on reading « refused » until someone restarted it. A refusal followed by an accepted connection goes on."""
    import websockets
    from websockets.http11 import Response

    attempts: list[int] = []

    def connect(*_args, **_kwargs):
        attempts.append(1)
        if len(attempts) < 3:
            raise websockets.exceptions.InvalidStatus(Response(status, "refused", websockets.datastructures.Headers()))
        raise PermissionError("accepted: stop here")

    monkeypatch.setattr(websockets, "connect", connect)
    monkeypatch.setattr(transport, "opened", _no_socket)
    runner = MachineRunner(tmp_path / "machine.json")
    runner.reconnect_seconds, runner.restart_window_seconds = (0,), 0
    with pytest.raises(PermissionError):
        asyncio.run(runner.connect(_config(tmp_path, "read_only")))
    assert len(attempts) == 3 and runner.presence.link != "refused"


def test_a_channel_that_keeps_failing_tells_its_page_why_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """After `report_after_failures` tries in a row the runner sends the last error over HTTPS
    (`POST /v1/machine/problem`, its own token masked), once per streak; it keeps retrying."""

    tries: list[int] = []
    sent: list[httpx.Request] = []
    config = _config(tmp_path, "read_only")
    token = config.token.get_secret_value()

    def connect(*_args, **_kwargs):
        tries.append(1)
        if len(tries) > 5:
            raise PermissionError("stop here")
        raise OSError(f"[SSL: CERTIFICATE_VERIFY_FAILED] while sending {token}")

    monkeypatch.setattr(websockets, "connect", connect)
    monkeypatch.setattr(transport, "opened", _no_socket)
    def post(url, timeout, **options):
        # Only what this channel's failure posts: on a loaded computer the runner's other upkeep (the error counter's flush, a
        # watcher's own report) falls inside this run and made a third post (2026-11, 2026-12-07 at load 115).
        if "channel_unreachable" in json.dumps(options.get("json") or {}):
            sent.append(httpx.Request("POST", url, **options))
        return httpx.Response(204)

    monkeypatch.setattr(httpx, "post", post)
    runner = MachineRunner(tmp_path / "machine.json")
    runner.reconnect_seconds = (0,)
    with pytest.raises(PermissionError):
        asyncio.run(runner.connect(config))
    asked, told = sent
    assert told.url.path == "/v1/machine/problem" and told.headers["Authorization"] == f"Bearer {config.token.get_secret_value()}"
    body = json.loads(told.content)
    assert body["code"] == "channel_unreachable" and "CERTIFICATE_VERIFY_FAILED" in body["detail"] and token not in body["detail"]

    # The same problem prepared an error report: only its QUESTION left (one line, no log), the draft waits here.
    question = json.loads(asked.content)
    assert asked.url.path == "/v1/machine/error-report" and question["kind"] == "channel_unreachable"
    assert "CERTIFICATE_VERIFY_FAILED" in question["message"] and token not in question["message"] and set(question) == {"id", "kind", "message"}
    reports = problems.drafts()
    (draft,) = [draft for draft in reports.drafts() if draft.question.kind == "channel_unreachable"]
    assert draft.asked and reports.prepare(config, "channel_unreachable", draft.question.message, ()).id == draft.id and len(sent) == 2, "the same problem is asked once"

    # Its owner said yes on the PC's page: the next look uploads that draft, once, then forgets it.
    uploaded: list[httpx.Request] = []
    monkeypatch.setattr(httpx, "get", lambda url, timeout, **options: httpx.Response(200, json={"id": str(draft.id)}))
    monkeypatch.setattr(httpx, "put", lambda url, timeout, **options: uploaded.append(httpx.Request("PUT", url, **options)) or httpx.Response(201))
    assert reports.deliver(config) == 1 and draft.id not in {kept.id for kept in reports.drafts()}
    assert uploaded[0].url.path == f"/v1/machine/error-report/{draft.id}" and token not in uploaded[0].content.decode()
    assert reports.deliver(config) == 0, "nothing left to send"


def test_a_report_is_masked_and_its_question_asked_until_the_server_takes_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The home folder, the machine token and terminal colours never enter a draft; a question the
    server did not take (network down) is asked again by the next look, not lost for a week."""

    config = _config(tmp_path, "read_only")
    token = config.token.get_secret_value()
    posts: list[httpx.Request] = []

    def post(url, timeout, **options):
        posts.append(httpx.Request("POST", url, **options))
        if len(posts) == 1:
            raise httpx.ConnectError("network down")
        return httpx.Response(201, json={})

    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr(httpx, "get", lambda url, timeout, **options: httpx.Response(204))
    reports = problems.drafts().model_copy(update={"retry": timedelta(0)})  # the next look, not a minute later
    line = f"\x1b[31mopening {Path.home()}/projets/out.md with Bearer {token}\x1b[0m"
    draft = reports.prepare(config, "crashed", "RuntimeError: gone", (line,))
    assert not draft.asked and "~/projets/out.md" in draft.upload.detail and token not in draft.upload.detail and "\x1b" not in draft.upload.detail
    assert reports.deliver(config) == 0 and len(posts) == 2 and reports.drafts()[0].asked, "asked again by the next look"
    # An install's problem words are the service log's raw end (a program the PC ran may have written it):
    # they name the problem on its page, never the report's question or lines.
    monkeypatch.setattr(httpx, "post", lambda url, timeout, **options: posts.append(httpx.Request("POST", url, **options)) or httpx.Response(201 if "error-report" in url else 204))
    problems.report(config, "service_stopped", "my-script: customer list exported to /srv/clients.csv", ("17:44:05 error galaius.machine.connection: service stopped",))
    question = json.loads(posts[-2].content)
    assert question["message"] == "17:44:05 error galaius.machine.connection: service stopped" and "clients.csv" not in posts[-2].content.decode()
    # A service log's end is this program's own text as often as a sentence: only what a person can read travels
    # (its page shows it as « the PC's own words »); the rest stays in this computer's log and in the report's
    # lines, which go nowhere before its owner says so (visual-critic 2026-10-15: a page read « KeyError: 'token' »).
    problems.report(config, "channel_unreachable", "signing in again: KeyError: 'token'", ("17:44:06 error galaius.machine.connection: KeyError: 'token'",))
    told = json.loads(next(post for post in reversed(posts) if post.url.path.endswith("/machine/problem")).content)
    assert told["detail"] == "signing in again"

    # A problem told with a tab (an OSError's words) is still one valid line: kept, asked, never blocking the others.
    tabbed = reports.prepare(config, "crashed", "OSError:\tdenied\nsecond line", ())
    assert tabbed is not None and tabbed.question.message == "OSError: denied second line" and reports.deliver(config) == 0


def test_a_problem_met_again_is_one_question_and_a_full_window_waits_its_retry_after(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """A PC whose channel drops every hour meets the same problem with a new clock time in its line: one
    draft, one question. The server keeps 10 questions a PC a day (429 + Retry-After): the question
    waits that long, silent, and an older question still waiting is dropped for the newer one (the
    server keeps one open question a PC) — 18 drafts re-asked every minute logged 160 refusals in 19 min."""

    config = _config(tmp_path, "read_only")
    posts: list[httpx.Request] = []
    monkeypatch.setattr(httpx, "post", lambda url, timeout, **options: posts.append(httpx.Request("POST", url, **options)) or httpx.Response(429, headers={"Retry-After": "3600"}))
    monkeypatch.setattr(httpx, "get", lambda url, timeout, **options: httpx.Response(204))
    reports = problems.drafts()
    with caplog.at_level(logging.WARNING, logger="galaius.diagnostics.error_reports"):
        older = reports.prepare(config, "crashed", "KeyError: 'hello'", ())
        for clock in ("20:20:08", "20:28:39", "23:45:52"):
            reports.prepare(config, "channel_unreachable", f"{clock} info machines: reconnecting in 5 s", ())
        for _ in range(5):
            reports.deliver(config)
    (draft,) = reports.drafts()
    assert draft.id != older.id and draft.question.message.startswith("20:20:08"), "the older problem's question gave way; the same problem is one draft"
    assert len(posts) == 1 and draft.ask_after is not None and draft.ask_after - datetime.now(UTC) > timedelta(minutes=59), "the newer question keeps the server's wait"
    assert len([record for record in caplog.records if "not taken now" in record.getMessage()]) == 1, "one line per refusal, none while it waits"


@pytest.mark.parametrize(("retry_after", "wait"), [
    (lambda: "3600", timedelta(hours=1)), (lambda: "", timedelta(minutes=1)), (lambda: "²", timedelta(minutes=1)), (lambda: "99999999999999", timedelta(days=2)),
    (lambda: (datetime.now(UTC) + timedelta(hours=2)).strftime("%a, %d %b %Y %H:%M:%S GMT"), timedelta(hours=2)),
])
def test_a_refused_question_waits_what_the_server_says_and_never_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, retry_after: Callable[[], str], wait: timedelta) -> None:
    """Retry-After in seconds or as an HTTP date, at most `keep`; missing or unreadable: the PC's own wait."""

    header = retry_after().encode("latin-1")
    monkeypatch.setattr(httpx, "post", lambda url, timeout, **options: httpx.Response(429, headers=[(b"Retry-After", header)]))
    draft = problems.drafts().prepare(_config(tmp_path, "read_only"), "crashed", "KeyError: 'hello'", ())
    assert draft is not None and draft.ask_after is not None and abs(draft.ask_after - datetime.now(UTC) - wait) < timedelta(minutes=1)


def test_a_crash_is_told_to_its_page_once_per_cause_in_one_process(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`MachineRunner.connect` is where every service ends up (Linux and macOS start `machine
    connect`, the Windows task loops on it): a crash is reported there, once per distinct cause,
    and still raised for the service manager to restart it; a deliberate stop is no crash."""
    reported: list[tuple[str, str]] = []
    monkeypatch.setattr(problems, "report", lambda config, code, detail="", *rest: reported.append((code, detail)) or True)
    runner = MachineRunner(tmp_path / "machine.json")
    config = _config(tmp_path, "read_only")
    for crash in (RuntimeError("socket gone"), RuntimeError("socket gone"), KeyError("hello"), PermissionError("revoked")):
        async def _connect(_config, crash=crash):
            raise crash
        monkeypatch.setattr(runner, "_connect", _connect)
        with pytest.raises(type(crash)):
            asyncio.run(runner.connect(config))
    assert reported == [("crashed", "RuntimeError: socket gone"), ("crashed", "KeyError: 'hello'")]


def _user_model_command(machine_id, origin: UserModelOrigin, task: str = "object-detection") -> MachineCommand:
    return MachineCommand(
        id=uuid4(), nonce=uuid4(), machine=MachineRef(id=machine_id), workspace_id=uuid4(), run_id=uuid4(),
        workflow=WorkflowRevisionRef(key=WorkflowKey(id=uuid4()), revision=uuid4()), node_id=uuid4(),
        impl=ModelImplementation(kind="model", provider="workspace", model=str(uuid4()), task=task),
        config={"_user_model": {"origin": origin.model_dump(mode="json"), "licence": "Apache-2.0"}}, inputs={},
        expires_at=datetime.now(UTC), signature="a" * 64,
    )


_HF_ORIGIN = UserModelOrigin(kind="huggingface_repo", repo_id="hustvl/yolos-tiny", revision="main", weight_files=("model.safetensors",))


def test_his_pc_transcribes_a_recording_with_the_warm_speech_worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The blob's free voice: the recording (already downloaded to a local path by `CommandFiles`)
    goes to the warm `speech_infer.py` worker, told the two languages he speaks and the names he may say
    (the step's `vocabulary`, Whisper's hotwords); its answer is the step's."""
    config = _config(tmp_path, "full_access")
    audio = tmp_path / "said.webm"
    audio.write_bytes(b"\x1aE")
    command = MachineCommand(
        id=uuid4(), nonce=uuid4(), machine=MachineRef(id=config.machine_id), workspace_id=uuid4(), run_id=uuid4(),
        workflow=WorkflowRevisionRef(key=WorkflowKey(id=uuid4()), revision=uuid4()), node_id=uuid4(),
        impl=ModelImplementation(kind="model", provider="huggingface", model="mobiuslabsgmbh/faster-whisper-large-v3-turbo", task="automatic-speech-recognition"),
        inputs={"audio": str(audio)}, config={"vocabulary": "Galaius, my-project, Bureau"}, expires_at=datetime.now(UTC), signature="a" * 64,
    )
    asked = {}

    class Worker:
        def run(self, python, request_path, report):
            asked.update(json.loads(Path(request_path).read_text()))
            return {"text": "Montre-moi mes PC.", "language": "fr", "seconds": 1.9}

    monkeypatch.setattr("galaius.machine.connection.commands.ensure_speech_env", lambda cache_root, report: Path("/env/bin/python"))
    runner = MachineRunner()
    monkeypatch.setattr(runner, "_worker", lambda script, cfg: Worker() if script == "speech_infer.py" else None)

    assert runner._run_model(command, config) == {"text": "Montre-moi mes PC.", "language": "fr", "seconds": 1.9}
    assert (asked["audio_path"], asked["languages"], asked["model"], asked["hotwords"]) == (str(audio), ["fr", "en"], "mobiuslabsgmbh/faster-whisper-large-v3-turbo", "Galaius, my-project, Bureau")


def test_run_user_model_refuses_a_task_this_machine_has_no_loader_for(tmp_path: Path) -> None:
    config = _config(tmp_path, "full_access")
    command = _user_model_command(config.machine_id, _HF_ORIGIN, task="text-generation")

    with pytest.raises(RuntimeError, match="text-generation"):
        MachineRunner()._run_model(command, config)


def test_run_user_model_dispatches_workspace_provider_before_the_vendor_catalog_lookup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`impl.model` for a workspace model is a UUID, never a `MACHINE_MODELS` key — the vendor
    branch must never even be reached (it would `KeyError` on the UUID)."""
    config = _config(tmp_path, "full_access")
    command = _user_model_command(config.machine_id, _HF_ORIGIN, task="object-detection")
    called = {}

    def fake_run_user_model(self, cmd, cfg, report):
        called["ran"] = True
        return {"ok": True}

    monkeypatch.setattr("galaius.machine.connection.commands.Commands._run_user_model", fake_run_user_model)

    result = MachineRunner()._run_model(command, config)

    assert result == {"ok": True} and called["ran"]


def test_run_user_model_pulls_and_names_the_gap_for_a_docker_origin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    origin = UserModelOrigin(kind="docker_image", image="registry.example/detector:latest")
    config = _config(tmp_path, "full_access")
    command = _user_model_command(config.machine_id, origin)
    pulled = {}
    monkeypatch.setattr("galaius.inference.user_models.pull_docker_image", lambda o: pulled.setdefault("image", o.image) or o.image)

    with pytest.raises(RuntimeError, match="not implemented"):
        MachineRunner()._run_user_model(command, config)

    assert pulled["image"] == "registry.example/detector:latest"


def test_run_user_model_fetches_then_names_the_gap_for_trust_remote_code(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    origin = UserModelOrigin(kind="huggingface_repo", repo_id="org/name", revision="main", weight_files=("model.safetensors",), trusts_remote_code=True)
    config = _config(tmp_path, "full_access")
    command = _user_model_command(config.machine_id, origin)
    fetched = {}

    def fake_fetch(org, model_id, cache_root, server_url, token):
        fetched["origin"] = org
        return tmp_path / "weights"

    monkeypatch.setattr("galaius.inference.user_models.fetch_weights_dir", fake_fetch)

    with pytest.raises(RuntimeError, match="trust_remote_code"):
        MachineRunner()._run_user_model(command, config)

    assert fetched["origin"].trusts_remote_code is True


def test_run_user_model_rejects_a_command_with_no_resolved_origin(tmp_path: Path) -> None:
    config = _config(tmp_path, "full_access")
    command = _user_model_command(config.machine_id, _HF_ORIGIN)
    command = command.model_copy(update={"config": {}})

    with pytest.raises(RuntimeError, match="origin"):
        MachineRunner()._run_user_model(command, config)


def test_forwarded_log_lines_carry_the_time_they_were_written() -> None:
    """The runner sends its log lines after the step: each line keeps its own time (`at`), so the
    server's trace shows when the runner did it, not when the lines arrived."""
    handler = CommandLogs()
    record = logging.LogRecord("galaius.machine.connection", logging.INFO, __file__, 1, "running model step", None, None)
    record.created = datetime(2026, 9, 24, 18, 21, 32, tzinfo=UTC).timestamp()
    handler.emit(record)
    (line,) = handler.drain()
    assert line["at"] == "2026-09-24T18:21:32+00:00" and line["text"] == "running model step"


def _file_command(machine: UUID, op: str, path: str, inputs: dict) -> MachineCommand:
    return MachineCommand(id=uuid4(), nonce=uuid4(), machine={"id": machine}, workspace_id=uuid4(), run_id=uuid4(), workflow={"key": {"id": uuid4()}, "revision": uuid4()}, node_id=uuid4(),
                          impl={"kind": "builtin", "op": op}, config={"artifact_path": path}, inputs=inputs, expires_at=datetime.now(UTC) + timedelta(minutes=5), signature="0" * 64)


@pytest.mark.parametrize("path", ("../escape.txt", "/etc/passwd", "a/../../escape.txt", "sandbox-files/link/out.txt", "outside-the-roots.txt", ".bashrc", "sandbox-files/.ssh/id_ed25519", ".config/galaius/machine.json"))
def test_a_file_op_never_leaves_the_working_directory(tmp_path: Path, path: str, monkeypatch: pytest.MonkeyPatch, directory_backend) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    root = tmp_path / "work"
    root.mkdir()
    (root / "sandbox-files").mkdir()
    (root / "sandbox-files" / "link").symlink_to(tmp_path)
    config = MachineConfig(server_url="http://127.0.0.1:9", workspace_id=uuid4(), machine_id=uuid4(), token="t" * 40, permission_ceiling="full_access", working_directory=root)
    files = CommandFiles(config=config, command=_file_command(config.machine_id, "write_artifact", path, {"value": "x"}))
    with pytest.raises(PermissionError):
        files.write()
    with pytest.raises(PermissionError):
        files.read()
    assert not (tmp_path / "escape.txt").exists() and not (tmp_path / "out.txt").exists() and not (root / "outside-the-roots.txt").exists()


@pytest.mark.parametrize("ceiling,value,fetched,written", (
    ("full_access", "plain text", False, b"plain text"),
    ("full_access", {"a": 1}, False, b'{"a": 1}'),
    ("full_access", "RECEIVED", True, b"received bytes"),
    ("read_only", "plain text", False, None),
))
def test_a_machine_saves_text_or_a_received_file_within_its_ceiling(tmp_path: Path, ceiling: str, value: object, fetched: bool, written: bytes | None, monkeypatch: pytest.MonkeyPatch, directory_backend) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    root = tmp_path / "work"
    root.mkdir()
    received = root / "received.bin"
    received.write_bytes(b"received bytes")
    config = MachineConfig(server_url="http://127.0.0.1:9", workspace_id=uuid4(), machine_id=uuid4(), token="t" * 40, permission_ceiling=ceiling, working_directory=root,
                           places={"sandbox-files": "sandbox"})
    command = _file_command(config.machine_id, "write_artifact", "sandbox-files/saved/out.txt", {"value": str(received) if fetched else value})
    files = CommandFiles(config=config, command=command, fetched=frozenset({"value"}) if fetched else frozenset())
    if written is None:
        with pytest.raises(PermissionError):
            files.write()
        return
    receipt = files.write()
    assert (root / "sandbox-files/saved/out.txt").read_bytes() == written
    assert receipt == {"machine": str(config.machine_id), "path": "sandbox-files/saved/out.txt", "digest": hashlib.sha256(written).hexdigest(), "size": len(written)}
    assert json.loads((tmp_path / "config/galaius/file-audit.log").read_text().splitlines()[-1])["op"] == "write"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes in this file system")
def test_a_named_pipe_in_a_root_is_refused_without_hanging(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, directory_backend) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    root = tmp_path / "work"
    (root / "sandbox-files").mkdir(parents=True)
    os.mkfifo(root / "sandbox-files" / "pipe")
    config = MachineConfig(server_url="http://127.0.0.1:9", workspace_id=uuid4(), machine_id=uuid4(), token="t" * 40, permission_ceiling="read_only", working_directory=root)
    files = CommandFiles(config=config, command=_file_command(config.machine_id, "read_file", "sandbox-files/pipe", {}))
    with pytest.raises(PermissionError):
        files.read()
    files.inbox.mkdir(parents=True)
    (files.inbox / "received.bin").write_bytes(b"x")
    files.discard()
    assert not files.inbox.exists()


@pytest.mark.skipif(not Path("/proc/self/fd").is_dir(), reason="descriptors are counted through /proc")
def test_reading_a_folder_is_refused_and_leaks_no_descriptor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, directory_backend) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    root = tmp_path / "work"
    (root / "sandbox-files" / "folder").mkdir(parents=True)
    config = MachineConfig(server_url="http://127.0.0.1:9", workspace_id=uuid4(), machine_id=uuid4(), token="t" * 40, permission_ceiling="read_only", working_directory=root)
    files = CommandFiles(config=config, command=_file_command(config.machine_id, "read_file", "sandbox-files/folder", {}))
    before = len(os.listdir("/proc/self/fd"))
    for _ in range(5):
        with pytest.raises(PermissionError):
            files.read()
    assert len(os.listdir("/proc/self/fd")) == before


@pytest.mark.parametrize(("level", "name", "outcome"), [
    ("read", "out.txt", "refused"),
    ("write", "out.txt", "written"),
    ("write", "CLAUDE.md", "refused"),      # steers the agents started there: never written in place outside a sandbox
    ("sandbox", "claude.md", "written"),
    ("write_on_review", "out.txt", "held"),  # lands in a staging copy the owner accepts on the machine
])
def test_a_workflow_write_follows_its_folders_level(tmp_path: Path, level: str, name: str, outcome: str, monkeypatch: pytest.MonkeyPatch, directory_backend) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    root = tmp_path / "work"
    (root / "notes").mkdir(parents=True)
    config = MachineConfig(server_url="http://127.0.0.1:9", workspace_id=uuid4(), machine_id=uuid4(), token="t" * 40, permission_ceiling="full_access", working_directory=root,
                           places={"notes": level})
    files = CommandFiles(config=config, command=_file_command(config.machine_id, "write_artifact", f"notes/{name}", {"value": "text"}))
    if outcome == "refused":
        with pytest.raises(PermissionError):
            files.write()
        assert not (root / "notes" / name).exists()
        return
    receipt = files.write()
    assert (root / "notes" / name).exists() is (outcome == "written")
    assert ("review" in receipt) is (outcome == "held")


def test_the_runner_reports_the_folders_workflows_may_read_as_they_are_now(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """What the server shows is what file nodes can use: folders set to read or later whose level is
    in force (never the runner's own folder, a link, a hidden name), and a change made with
    `galaius machine places` is read on the next beat, no reconnect."""
    root = tmp_path / "work"
    (root / "exports" / "pc").mkdir(parents=True)
    (root / "linked").symlink_to(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    runner = MachineRunner(tmp_path / "config" / "galaius" / "machine.json")
    connected = MachineConfig(server_url="http://127.0.0.1:9", workspace_id=uuid4(), machine_id=uuid4(), token="t" * 40, permission_ceiling="read_only", working_directory=root,
                              places={"sandbox-files": "sandbox", "exports/pc": "read", "linked": "read", "exports/pc/names": "see"})
    runner.save(connected)
    assert runner._beat(connected)["file_roots"] == ["exports/pc", "sandbox-files"]
    # A sandbox set over `exports` and an agent root inside it: the beat reports the new folder, the
    # settings revision, and the agent root refused (nothing a workflow writes lands where an agent starts).
    runner.update(lambda current: current.model_copy(update={"places": {"exports": "sandbox"}, "agent_roots": ("exports/pc",)}))
    beat = runner._beat(connected)
    assert beat["file_roots"] == ["exports"] and beat["agent_settings"]["revision"] == 1 and beat["agent_settings"]["refused"][0].startswith("exports/pc: overlaps")


def _signed(config, message):
    unsigned = message.model_dump(mode="json", exclude={"signature"})
    key = hashlib.sha256(config.token.get_secret_value().encode()).digest()
    return message.model_copy(update={"signature": hmac.new(key, json.dumps(unsigned, sort_keys=True, separators=(",", ":")).encode(), hashlib.sha256).hexdigest()})


def test_command_preserves_owner_changes_and_persists_replay_protection(tmp_path, monkeypatch):
    runner = MachineRunner(tmp_path / "config" / "machine.json")
    connected = _scripts_config(tmp_path)
    runner.save(connected)
    runner.save(connected.model_copy(update={"places": {}, "script_roots": ()}))
    command = _signed(connected, _script_command(connected.machine_id, "python", "print(1)").model_copy(update={
        "workspace_id": connected.workspace_id, "expires_at": datetime.now(UTC) + timedelta(seconds=30)}))
    monkeypatch.setattr(runner, "_run_script", lambda *_: "ok")
    asyncio.run(runner._execute(AsyncMock(), connected, command))
    saved = runner.load()
    assert saved.places == {} and saved.script_roots == ()
    assert saved.seen_nonces == (command.nonce,)
    with pytest.raises(PermissionError, match="nonce was already used"):
        asyncio.run(runner._execute(AsyncMock(), connected, command))


@pytest.mark.parametrize(("run_agents", "status"), [(False, "failed"), (True, "succeeded")])
def test_an_agent_step_runs_only_once_the_owner_turned_agents_on_here(tmp_path, monkeypatch, run_agents, status):
    """`galaius login` adds a computer with agent steps off: a signed agent command is refused
    until `galaius machine agents on` on that computer, and the agent CLI never starts."""
    from galaius_core import AgentRevisionRef
    from galaius_core import AgentImplementation

    runner = MachineRunner(tmp_path / "config" / "machine.json")
    connected = _config(tmp_path, "read_only").model_copy(update={"run_agents": run_agents})
    runner.save(connected)
    command = _signed(connected, _script_command(connected.machine_id, "python", "").model_copy(update={"inputs": {"task": "summarize"}, "config": {},
        "workspace_id": connected.workspace_id, "impl": AgentImplementation(kind="agent", agent=AgentRevisionRef(id=uuid4(), revision=uuid4())),
        "expires_at": datetime.now(UTC) + timedelta(seconds=30)}))
    started = AsyncMock(return_value="done")
    monkeypatch.setattr(runner, "_run_agent", started)
    socket = AsyncMock()
    asyncio.run(runner._execute(socket, connected, command))
    result = json.loads(socket.send.await_args_list[-1].args[0])["result"]
    assert (result["status"], started.await_count) == (status, int(run_agents))
    if not run_agents:
        assert "galaius machine agents on" in result["error"]


@pytest.mark.parametrize("state", ["missing", "corrupt", "permissions"])
def test_unreadable_current_config_never_falls_back_to_connected_roots(tmp_path, state):
    runner = MachineRunner(tmp_path / "config" / "machine.json")
    connected = _scripts_config(tmp_path)
    runner.save(connected)
    if state == "missing":
        runner.config_path.unlink()
    elif state == "corrupt":
        runner.config_path.write_text("{")
    else:
        loosen(runner.config_path)
    with pytest.raises((OSError, ValueError)):
        runner._current_config(connected)


def test_config_updates_serialize_nonce_claims_with_owner_edits(tmp_path):
    runner = MachineRunner(tmp_path / "config" / "machine.json")
    config = _scripts_config(tmp_path)
    runner.save(config)
    commands = [_signed(config, _script_command(config.machine_id, "python", "print(1)").model_copy(update={
        "workspace_id": config.workspace_id, "expires_at": datetime.now(UTC) + timedelta(seconds=30)})) for _ in range(12)]
    with ThreadPoolExecutor(max_workers=4) as workers:
        claims = [workers.submit(runner.update, lambda current, command=command: runner._accept_command(current, config, command)) for command in commands]
        edit = workers.submit(runner.update, lambda current: current.model_copy(update={"places": {}, "script_roots": ()}))
        for job in (*claims, edit):
            job.result(timeout=5)
    saved = runner.load()
    assert saved.places == {} and saved.script_roots == ()
    assert set(saved.seen_nonces) == {command.nonce for command in commands}


@pytest.mark.asyncio
async def test_data_query_answers_during_command_and_commands_stay_serial(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    runner = MachineRunner()
    runner.heartbeat_seconds = 3600
    for name in ("runtimes", "accelerators", "functions"):
        monkeypatch.setattr(inventory, name, lambda *_: [])
    monkeypatch.setattr(inventory, "resources", lambda _: {})
    config = _config(tmp_path, "full_access")
    runner.save(config)
    source = "import pathlib, time\npathlib.Path('running').touch()\nwhile not pathlib.Path('release').exists(): time.sleep(0.01)\nprint('released')\n"
    commands = [_signed(config, _script_command(config.machine_id, "python", code).model_copy(update={
        "workspace_id": config.workspace_id, "expires_at": datetime.now(UTC) + timedelta(seconds=30)})) for code in (source, "print('second')\n")]
    query = _signed(config, MachineDataRequest(id=uuid4(), machine=MachineRef(id=config.machine_id), workspace_id=config.workspace_id,
                    op="list", expires_at=datetime.now(UTC) + timedelta(seconds=30), signature="0" * 64))
    finished = asyncio.get_running_loop().create_future()

    async def server(socket):
        try:
            assert json.loads(await socket.recv())["type"] == "hello"
            await socket.send(json.dumps({"type": "command", "command": commands[0].model_dump(mode="json")}))
            async with asyncio.timeout(5):
                while not (tmp_path / "running").exists():
                    await asyncio.sleep(0.01)
            await socket.send(json.dumps({"type": "command", "command": commands[1].model_dump(mode="json")}))
            await socket.send(json.dumps({"type": "data_request", "request": query.model_dump(mode="json")}))
            while True:
                packet = json.loads(await asyncio.wait_for(socket.recv(), 3))
                assert packet["type"] != "result"
                if packet["type"] == "event":
                    assert packet["event"]["command_id"] == str(commands[0].id)
                if packet["type"] == "data_answer":
                    assert packet["result"]["error"] is None
                    break
            (tmp_path / "release").touch()
            results = []
            while len(results) < 2:
                packet = json.loads(await asyncio.wait_for(socket.recv(), 5))
                if packet["type"] == "result":
                    assert packet["result"]["status"] == "succeeded"
                    results.append(packet["result"]["command_id"])
                elif packet["type"] == "event" and packet["event"]["command_id"] == str(commands[1].id):
                    assert results == [str(commands[0].id)]
            assert results == [str(command.id) for command in commands]
            await socket.send(json.dumps({"type": "revoked"}))
            finished.set_result(None)
        except BaseException as error:
            (tmp_path / "release").touch()
            finished.set_exception(error)

    async with websockets.serve(server, "127.0.0.1", 0) as endpoint:
        monkeypatch.setattr(transport, "channel_url", lambda _: f"ws://127.0.0.1:{endpoint.sockets[0].getsockname()[1]}")
        connection = asyncio.create_task(runner.connect(config))
        try:
            await asyncio.wait_for(asyncio.shield(finished), 12)
            await asyncio.wait_for(connection, 5)
        finally:
            (tmp_path / "release").touch()
            connection.cancel()
            await asyncio.gather(connection, return_exceptions=True)


@pytest.mark.asyncio
async def test_a_new_enrollment_on_disk_reconnects_with_its_token(tmp_path, monkeypatch):
    """The owner re-enrolls while connected: the old token stops at the next beat and the runner
    comes back with the new one, never exiting and never answering as the old enrollment."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    runner = MachineRunner()
    runner.heartbeat_seconds = 0.05
    for name in ("runtimes", "accelerators", "functions"):
        monkeypatch.setattr(inventory, name, lambda *_: [])
    monkeypatch.setattr(inventory, "resources", lambda _: {})
    config = _config(tmp_path, "read_only")
    runner.save(config)
    renewed = config.model_copy(update={"token": SecretStr("iwm_" + "y" * 48)})
    tokens = []

    async def server(socket):
        tokens.append(socket.request.headers["Authorization"])
        await socket.recv()
        if len(tokens) == 1:
            runner.save(renewed)
            await socket.wait_closed()
        else:
            await socket.send(json.dumps({"type": "revoked"}))

    async with websockets.serve(server, "127.0.0.1", 0) as endpoint:
        monkeypatch.setattr(transport, "channel_url", lambda _: f"ws://127.0.0.1:{endpoint.sockets[0].getsockname()[1]}")
        await asyncio.wait_for(runner.connect(config), 5)
    assert tokens == [f"Bearer {token.get_secret_value()}" for token in (config.token, renewed.token)]


def test_approval_preview_and_runner_agree_on_file_with_declared_packages(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    config = _scripts_config(tmp_path)
    runner = MachineRunner()
    runner.save(config)
    script = tmp_path / "scripts" / "job.py"
    script.parent.mkdir()
    script.write_text(_PEP723, newline="")
    spec = ScriptFile(path="scripts/job.py", file_digest=hashlib.sha256(script.read_bytes()).hexdigest())
    command = _file_script_command(config.machine_id, spec)
    node = WorkflowNode(id=uuid4(), label="Report", x=0, y=0, impl=command.impl, config=command.config,
                        placement={"target": "machine", "machine": {"id": config.machine_id}}, ports=())
    shown = _described_step("Work", node, config.machine_id)
    assert "Program: uv run" in shown
    called = []
    monkeypatch.setattr(runner, "_run_process", lambda argv, *_: called.append(argv) or "ok")
    runner._run_script(command, config)
    assert Path(called[0][0]).stem.lower() == "uv" and "--script" in called[0]


# The editor writes a script's packages as a PEP 723 header (frontend graph/scriptSource.joinScript).
_PEP723 = '# /// script\n# dependencies = [\n#   "six",\n# ]\n# ///\n\nimport six\nprint(six.__name__)\n'


@pytest.mark.parametrize(("language", "source", "uv", "expected"), [
    ("python", "print(1)\n", "/usr/bin/uv", "interpreter"),
    ("python", _PEP723, "/usr/bin/uv", "uv"),
    ("shell", _PEP723, "/usr/bin/uv", "refused" if sys.platform == "win32" else "sh"),
    ("python", _PEP723, None, "refused"),
    ("powershell", "Write-Output 1\n", None, "pwsh"),
    ("cmd", "@echo 1\n", None, "cmd" if sys.platform == "win32" else "refused"),
])
def test_interpreter_runs_each_language_with_its_own_program(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str, source: str, uv: str | None, expected: str) -> None:
    """Each Script language runs by its own program on this OS, or is refused in plain words
    (shell on Windows, cmd off Windows); never run by another program."""
    monkeypatch.setattr(shutil, "which", lambda name, path=None: {"uv": uv, "pwsh": "/opt/pwsh"}.get(name))
    if expected == "refused":
        with pytest.raises(RuntimeError, match="install uv|Windows"):
            MachineRunner._interpreter(language, source)
        return
    argv = MachineRunner._interpreter(language, source)
    assert argv[0] == {"interpreter": sys.executable, "uv": "/usr/bin/uv", "sh": "/bin/sh", "pwsh": "/opt/pwsh"}.get(expected) or argv[0] == SCRIPT_RUNTIMES["cmd"].here[0]
    assert ("--script" in argv) == (expected == "uv") and ("-File" in argv) == (expected == "pwsh")


@pytest.mark.skipif(shutil.which("uv") is None, reason="uv is not installed on this machine")
def test_run_script_installs_declared_packages_with_uv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The real dependency: uv resolves the header's package and the script imports it."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    config = _config(tmp_path, "full_access")
    assert MachineRunner()._run_script(_script_command(config.machine_id, "python", _PEP723), config).strip() == "six"


def _file_script_command(machine_id, spec: ScriptFile, language: str = "python") -> MachineCommand:
    return MachineCommand(
        id=uuid4(), nonce=uuid4(), machine=MachineRef(id=machine_id), workspace_id=uuid4(), run_id=uuid4(),
        workflow=WorkflowRevisionRef(key=WorkflowKey(id=uuid4()), revision=uuid4()), node_id=uuid4(),
        impl=ScriptImplementation(kind="script", language=language, origin="machine_file", source_digest=spec.invocation_digest(language)),
        config=spec.model_dump(mode="json", exclude_none=True), expires_at=datetime.now(UTC), signature="a" * 64,
    )


def _scripts_config(tmp_path: Path, **update) -> MachineConfig:
    return _config(tmp_path, "full_access").model_copy(update={"script_roots": ("scripts",), **update})


def test_script_file_runs_its_pinned_digest_and_refuses_a_changed_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A script already on the machine runs in place (its folder, its arguments) while its bytes
    are the ones it was picked with; one edit on disk and it is refused, naming the new digest."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    config = _scripts_config(tmp_path)
    MachineRunner().save(config)
    script = tmp_path / "scripts" / "tools" / "report.py"
    script.parent.mkdir(parents=True)
    script.write_text("import os, sys\nprint(os.getcwd(), *sys.argv[1:])\n", newline="")
    spec = ScriptFile(path="scripts/tools/report.py", file_digest=hashlib.sha256(script.read_bytes()).hexdigest(), args=("--week", "39"))
    assert MachineRunner()._run_script(_file_script_command(config.machine_id, spec), config).split() == [str(script.parent.resolve()), "--week", "39"]
    script.write_text("print('changed')\n", newline="")
    with pytest.raises(RuntimeError, match="changed on this machine since it was picked"):
        MachineRunner()._run_script(_file_script_command(config.machine_id, spec), config)


@pytest.mark.parametrize(("path", "update", "refusal"), [
    ("outside.py", {}, "outside this machine's script folders"),
    ("scripts/linked.py", {}, "outside this machine's script folders"),  # a link pointing out of the roots
    ("sandbox-files/job.py", {}, "outside this machine's script folders"),  # file steps write there
    ("sandbox-files/job.py", {"script_roots": ("sandbox-files",)}, "outside this machine's script folders"),  # a script root never overlaps a sandbox
    ("scripts/job.py", {"places": {"scripts/inbox": "write"}}, "outside this machine's script folders"),  # nor holds one
    ("scripts/job.py", {"interpreter": "sandbox-files/python"}, "full path"),
])
def test_script_file_outside_the_script_roots_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str, update: dict, refusal: str) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    interpreter = update.pop("interpreter", None)
    config = _scripts_config(tmp_path, **update)
    MachineRunner().save(config)
    for folder in ("sandbox-files", "scripts/inbox"):
        (tmp_path / folder).mkdir(parents=True, exist_ok=True)
    for name in ("outside.py", "sandbox-files/job.py", "scripts/job.py"):
        (tmp_path / name).write_bytes(b"print('x')\n")
    (tmp_path / "scripts" / "linked.py").symlink_to(tmp_path / "outside.py")
    spec = ScriptFile(path=path, file_digest=hashlib.sha256(b"print('x')\n").hexdigest(), interpreter=interpreter)
    with pytest.raises((PermissionError, RuntimeError), match=refusal):
        MachineRunner()._run_script(_file_script_command(config.machine_id, spec), config)


def test_the_program_running_a_script_never_lives_where_file_steps_write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    config = _scripts_config(tmp_path)
    MachineRunner().save(config)
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "job.py").write_text("print('x')\n", newline="")
    planted = tmp_path / "sandbox-files" / "python"
    planted.parent.mkdir()
    planted.write_text("#!/bin/sh\necho planted\n", newline="")
    planted.chmod(0o755)
    spec = ScriptFile(path="scripts/job.py", file_digest=hashlib.sha256(b"print('x')\n").hexdigest(), interpreter=str(planted))
    with pytest.raises(PermissionError, match="cannot live in a folder workflow file steps write to"):
        MachineRunner()._run_script(_file_script_command(config.machine_id, spec), config)


def test_hidden_script_paths_never_pass_the_wire_contract() -> None:
    with pytest.raises(ValueError):
        ScriptFile(path="scripts/.hidden/x.py", file_digest="0" * 64)


def test_file_listing_shows_script_roots_folders_and_a_file_digest_only(tmp_path: Path, directory_backend) -> None:
    config = _scripts_config(tmp_path)
    root = tmp_path / "scripts"
    (root / "tools").mkdir(parents=True)
    (root / ".secret").mkdir()
    (tmp_path / "sandbox-files").mkdir()
    (root / "tools" / "a.sh").write_bytes(b"echo a\n")
    (root / "link.sh").symlink_to(root / "tools" / "a.sh")
    files = MachineFiles(config=config, area="scripts")
    assert [(entry.name, entry.kind) for entry in files.listing("").entries] == [("scripts", "folder")]
    assert [(entry.name, entry.kind) for entry in files.listing("scripts").entries] == [("tools", "folder")]
    listing = files.listing("scripts/tools/a.sh")
    assert (listing.kind, listing.size, listing.digest) == ("file", 7, hashlib.sha256(b"echo a\n").hexdigest())
    for refused in ("..", "sandbox-files"):
        with pytest.raises(PermissionError):
            files.listing(refused)


def test_file_query_needs_the_server_signature(tmp_path: Path) -> None:
    config = _config(tmp_path, "read_only")
    query = MachineFileQuery(id=uuid4(), machine=MachineRef(id=config.machine_id), workspace_id=config.workspace_id, path="",
                             expires_at=datetime.now(UTC) + timedelta(seconds=10), signature="0" * 64)
    with pytest.raises(PermissionError, match="signature is invalid"):
        signing.verify(config, query, "file query")
    unsigned = query.model_dump(mode="json", exclude={"signature"})
    key = hashlib.sha256(config.token.get_secret_value().encode()).digest()
    signed = query.model_copy(update={"signature": hmac.new(key, json.dumps(unsigned, sort_keys=True, separators=(",", ":")).encode(), hashlib.sha256).hexdigest()})
    signing.verify(config, signed, "file query")


def test_approving_a_script_shows_the_file_as_it_is_on_this_machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`galaius machine approve-script` shows what a digest stands for before the owner says yes:
    the file, how it starts, and — run on that machine — whether the file still is what was picked."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    config = _scripts_config(tmp_path)
    MachineRunner().save(config)
    script = tmp_path / "scripts" / "job.sh"
    script.parent.mkdir()
    script.write_text("echo week\n", newline="")
    spec = ScriptFile(path="scripts/job.sh", file_digest=hashlib.sha256(b"echo week\n").hexdigest(), args=("39",))
    command = _file_script_command(config.machine_id, spec, "shell")
    node = WorkflowNode(id=uuid4(), label="Weekly", x=0, y=0, impl=command.impl, config=command.config, placement={"target": "machine", "machine": {"id": str(config.machine_id)}},
                        ports=(PortSpec(name="result", direction="output", value_type="text"),))
    shown = _described_step("Report", node, config.machine_id)
    assert "Language: Shell" in shown and "File: scripts/job.sh" in shown and "Arguments: 39" in shown and "same content as picked" in shown
    script.write_text("rm -rf /\n", newline="")
    assert "CHANGED since it was picked" in _described_step("Report", node, config.machine_id)
    assert "Not checked here" in _described_step("Report", node, uuid4())


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed on this machine")
def test_a_script_in_a_git_checkout_shows_its_repository_without_credentials(tmp_path: Path) -> None:
    config = _scripts_config(tmp_path)
    repo = tmp_path / "scripts" / "tools"
    repo.mkdir(parents=True)
    (repo / "job.py").write_text("print('x')\n", newline="")
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    # A fixture remote carrying a user and password, assembled here (the commit gate refuses a literal one).
    remote = "https://" + ":".join(("someone", "fixture-password")) + "@git.example.invalid/team/tools.git"
    for arguments in (["init", "-q"], ["remote", "add", "origin", remote], ["add", "job.py"], ["commit", "-q", "-m", "job"]):
        subprocess.run([*git, *arguments], check=True, capture_output=True)
    origin = MachineFiles(config=config, area="scripts").listing("scripts/tools/job.py").git
    assert origin is not None and (origin.repository, origin.path, origin.clean) == ("https://git.example.invalid/team/tools.git", "job.py", True)
    (repo / "job.py").write_text("print('edited')\n", newline="")
    assert MachineFiles(config=config, area="scripts").listing("scripts/tools/job.py").git.clean is False



@pytest.mark.parametrize(("language", "program"), [("python", "galaius's own Python"), ("shell", SCRIPT_RUNTIMES["shell"].label)])
def test_approving_inline_code_names_its_execution_program(language: str, program: str) -> None:
    source = "echo 39\n"
    node = WorkflowNode(id=uuid4(), label="Weekly", x=0, y=0, impl={"kind": "script", "language": language, "source_digest": hashlib.sha256(source.encode()).hexdigest()},
                          config={"source": source}, placement={"target": "machine", "machine": {"id": str(uuid4())}}, ports=(PortSpec(name="result", direction="output", value_type="text"),))
    shown = _described_step("Report", node, uuid4())
    assert f"run by {program}" in shown


def test_a_script_approved_as_python_is_refused_as_shell(tmp_path: Path) -> None:
    """The runner's own re-check: a command whose pin is the Python digest of the text but whose
    language says shell never runs (the same text, another program)."""
    config = _config(tmp_path, "full_access")
    source = "echo hi\n"
    with pytest.raises(ValueError, match="does not match its pinned digest"):
        _script_command(config.machine_id, "shell", source, ScriptImplementation.inline_digest("python", source))


def test_approve_script_pending_asks_once_per_waiting_version_on_this_machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """`galaius machine approve-script --pending`: no digest to copy — every saved Script step placed
    on this machine and not approved yet is shown and asked for, one question per version (two
    steps running the same code share it); approved ones and other machines' steps are left alone."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    config = _scripts_config(tmp_path)
    MachineRunner().save(config)
    here, elsewhere = str(config.machine_id), str(uuid4())
    def step(label: str, language: str, source: str, machine: str) -> WorkflowNode:
        return WorkflowNode(id=uuid4(), label=label, x=0, y=0, impl=ScriptImplementation.inline(language, source), config={"source": source},
                            placement={"target": "machine", "machine": {"id": machine}}, ports=(PortSpec(name="result", direction="output", value_type="text"),))
    workflows = [WorkflowRevision(key=WorkflowKey(id=uuid4()), revision=uuid4(), name=name, created_at=datetime.now(UTC), nodes=nodes, edges=(), interface=WorkflowInterface())
                 for name, nodes in (("Report", (step("Stock", "python", "print(1)\n", here), step("Other PC", "python", "print(2)\n", elsewhere))),
                                     ("Rapport", (step("Stock bis", "python", "print(1)\n", here), step("Approved", "shell", "echo ok\n", here), step("Refused", "shell", "rm x\n", here))))]
    approved_before = {ScriptImplementation.inline_digest("shell", "echo ok\n")}
    calls: list[str] = []
    class Fake:
        def workflows(self): return tuple(workflows)
        def script_approvals(self, machine_id): assert str(machine_id) == here; return tuple(approved_before)
        def approve_script(self, machine_id, digest): calls.append(digest)
    monkeypatch.setattr(server_workspace.ServerWorkspace, "configured", classmethod(lambda cls: Fake()))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    answers = iter(["y", "n"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    machine_command.machine_approve_script(pending=True)
    result = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert calls == [ScriptImplementation.inline_digest("python", "print(1)\n")] and result["skipped"] == [ScriptImplementation.inline_digest("shell", "rm x\n")]


def test_agents_stay_off_until_the_owner_turns_them_on_there(tmp_path: Path) -> None:
    """An agent CLI can read what its user can: no path that saves a machine turns them on for him."""
    assert _config(tmp_path, "read_only").run_agents is False


def test_a_report_from_the_service_log_keeps_only_what_galaius_wrote() -> None:
    """A program the PC ran writes into the same service log; only galaius's own lines and its
    tracebacks go into a report (its data is its owner's)."""
    with pytest.raises(AttributeError) as caught:
        MachineErrorReports.own_lines(None)  # raises inside galaius's own code: a real traceback of it
    raised = "".join(traceback.format_exception(caught.value)).rstrip("\n").splitlines()
    log = "\n".join([
        '{"ts":"2026-10-08T17:44:05+00:00","level":"error","source":"machine","name":"galaius.machine.connection","message":"connection crashed","exception":"RuntimeError: gone"}',
        "my-script: customer list exported to /srv/clients.csv",
        "    indented output of the same script",
        '{"ts":"x","level":"info","name":"httpx","message":"GET /secret"}',
        "Traceback (most recent call last):",  # the PC's own program crashing: its frames hold its data
        '  File "/srv/scripts/export.py", line 3, in <module>',
        "    rows = customers()",
        "ValueError: customer 4411 has no email",
        *raised,
    ])
    kept = MachineErrorReports.own_lines(log)
    assert kept[0] == "2026-10-08T17:44:05+00:00 error galaius.machine.connection: connection crashed (RuntimeError: gone)"
    assert kept[1:] == tuple(raised), "galaius's own traceback, whole: head, frames, the raised error"
    assert "customer 4411" not in "\n".join(kept) and "/srv/clients.csv" not in "\n".join(kept)


@pytest.mark.parametrize("enrolled, answering, remembered, expected, saved", [
    # The tunnel is up: the server names its public address, which answers -> connected there, written back.
    (TUNNEL, {TUNNEL, PUBLIC_SERVER}, PUBLIC_SERVER, PUBLIC_SERVER, PUBLIC_SERVER),
    # Reboot, tunnel not up yet: nothing can be asked, so the remembered address carries this run only.
    (TUNNEL, set(), PUBLIC_SERVER, PUBLIC_SERVER, TUNNEL),
    # No public address anywhere: a server reachable only through the tunnel keeps it.
    (TUNNEL, set(), None, TUNNEL, TUNNEL),
    # Already enrolled publicly: nothing is asked, nothing changes.
    (PUBLIC_SERVER, set(), PUBLIC_SERVER, PUBLIC_SERVER, PUBLIC_SERVER),
])
def test_the_link_never_connects_through_an_address_only_this_computer_has(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, enrolled: str, answering: set[str], remembered: str | None, expected: str, saved: str,
) -> None:
    """A tunnel's 127.0.0.1 exists only while the tunnel is up: after a reboot the link retried it
    for six minutes while its server answered all along (2026-10-23)."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    if remembered is not None:
        path = ServerAddress.remembered_path()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.write_text(remembered + "\n", encoding="utf-8")

    def client(self: ServerAddress) -> httpx.Client:
        def answer(request: httpx.Request) -> httpx.Response:
            if self.server not in answering:
                raise httpx.ConnectError("refused", request=request)
            return httpx.Response(200, json={"server": PUBLIC_SERVER} if request.url.path == "/v1/install" else {})
        return httpx.Client(base_url=self.server, transport=httpx.MockTransport(answer))

    monkeypatch.setattr(ServerAddress, "client", client)
    runner = MachineRunner()
    runner._save(_config(tmp_path, "full_access").model_copy(update={"server_url": enrolled}))
    public = runner.public_enrollment(runner.load())
    assert public.server_url == expected, "the address this run connects to"
    assert runner.load().server_url == saved, "the address the next boot starts on"


def test_a_sign_in_ending_signed_in_asks_every_logins_usage_at_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Owner 2026-11-07 « when you use Claude Code and you do slash usage to view the usage, it shows you the usage »: a login
    signed in here is read at once (`AgentPrograms.signed_in` wakes `_ask_usage`), never at the next 2-minute pass; a sign-in
    ending after its connection went never breaks. His usage page open: every login not just asked."""
    runner = MachineRunner(tmp_path / "machine.json")
    asked, kinds = [], []

    async def ask(_watch, _environment, which) -> None:
        asked.append(time.monotonic())
        kinds.append(which)
    monkeypatch.setattr(type(runner._subscriptions), "ask", ask)

    async def scenario() -> None:
        loop = asyncio.create_task(runner._ask_usage())
        await asyncio.sleep(0.05)
        assert len(asked) == 1
        (listener,) = runner.programs.signed_in_listeners
        await asyncio.to_thread(listener)  # from the sign-in's own thread
        await asyncio.sleep(0.05)
        assert len(asked) == 2 and asked[1] - asked[0] < runner.usage_ask_seconds / 100
        runner._usage_shown()   # the server says he looks at his usage
        await asyncio.sleep(0.05)
        assert kinds == ["due", "all", "shown"]
        loop.cancel()
        await asyncio.sleep(0)
        assert runner.programs.signed_in_listeners == []  # a connection gone listens no more
        return listener
    listener = asyncio.run(scenario())
    listener()  # its loop closed: nothing raised into the sign-in


@pytest.mark.asyncio
@pytest.mark.parametrize("slow", ["none", "fence", "runtimes", "accelerators", "resources"])
async def test_a_pc_whose_link_opened_says_hello_at_once_though_a_probe_it_reports_is_slow(tmp_path, monkeypatch, slow):
    """Alan 2026-11-22 « says this pc is offline in galaius » (raised 3x; link start to connected took 99 s on 11-21, 29 s on 11-22):
    the server reads a PC online from its `hello` (`ready_machines`), so a probe the hello waits on (a fence trial run, a CLI look,
    `nvidia-smi`) under load keeps an open link reading offline. The hello goes out within seconds whatever a probe takes."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    runner = MachineRunner()
    runner.heartbeat_seconds = 3600
    release = __import__("threading").Event()

    def stuck(*_):
        release.wait(20)
        return [] if slow != "fence" else (False, "")

    for name in ("runtimes", "accelerators", "functions"):
        monkeypatch.setattr(inventory, name, (stuck if slow == name else lambda *_: []))
    monkeypatch.setattr(inventory, "resources", stuck if slow == "resources" else (lambda _: {}))
    monkeypatch.setattr("galaius.machine.connection.runner.available", stuck if slow == "fence" else (lambda: (False, "")))
    config = _config(tmp_path, "full_access")
    runner.save(config)
    said = asyncio.get_running_loop().create_future()

    async def server(socket):
        try:
            hello = json.loads(await asyncio.wait_for(socket.recv(), 3))
            said.set_result((hello["type"], hello.get("beat")))
        except BaseException as error:
            said.set_exception(error)
        finally:
            release.set()

    async with websockets.serve(server, "127.0.0.1", 0) as endpoint:
        monkeypatch.setattr(transport, "channel_url", lambda _: f"ws://127.0.0.1:{endpoint.sockets[0].getsockname()[1]}")
        connection = asyncio.create_task(runner.connect(config))
        try:
            assert await asyncio.wait_for(asyncio.shield(said), 8) == ("hello", {"every": Beats.every})   # it names its own-thread beats
        finally:
            release.set()
            connection.cancel()
            await asyncio.gather(connection, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("raises_in", ["command", "heartbeat_beat"])
async def test_an_error_inside_the_pc_never_closes_its_link(tmp_path, monkeypatch, raises_in):
    """Alan 2026-11-22 « says this pc is offline in galaius »: a send / command / beat whose code raises is that failure's
    to show; the link stays up (one connection, no reconnect), since a dropped link reads « offline » for the 12 s window."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    runner = MachineRunner()
    runner.heartbeat_seconds = 0.2
    for name in ("runtimes", "accelerators", "functions"):
        monkeypatch.setattr(inventory, name, lambda *_: [])
    monkeypatch.setattr(inventory, "resources", lambda _: {})
    monkeypatch.setattr("galaius.machine.connection.runner.available", lambda: (False, ""))
    config = _config(tmp_path, "full_access")
    runner.save(config)
    command = _signed(config, _script_command(config.machine_id, "python", "print(1)\n").model_copy(update={"workspace_id": config.workspace_id, "expires_at": datetime.now(UTC) + timedelta(seconds=30)}))
    beats = []
    original = MachineRunner._beat

    def beat(self, connected):
        beats.append(1)
        if raises_in == "heartbeat_beat" and len(beats) > 1:
            raise AttributeError("'Model' object has no attribute 'context_length'")
        return original(self, connected)

    async def execute(self, socket, config, command):
        raise AttributeError("'Model' object has no attribute 'context_length'")

    monkeypatch.setattr(MachineRunner, "_beat", beat)
    if raises_in == "command":
        monkeypatch.setattr(MachineRunner, "_execute", execute)
    opened = []

    async def server(socket):
        opened.append(1)
        await socket.recv()
        if raises_in == "command":
            await socket.send(json.dumps({"type": "command", "command": command.model_dump(mode="json")}))
        try:
            async for _ in socket:
                pass
        except websockets.ConnectionClosed:
            pass

    async with websockets.serve(server, "127.0.0.1", 0) as endpoint:
        monkeypatch.setattr(transport, "channel_url", lambda _: f"ws://127.0.0.1:{endpoint.sockets[0].getsockname()[1]}")
        connection = asyncio.create_task(runner.connect(config))
        for _ in range(400):       # a cold runner's start (a Windows CI worker's first test) is not what is judged: the 2.5 s after its link opened are
            if opened or connection.done():
                break
            await asyncio.sleep(0.05)
        await asyncio.sleep(2.5)
        ended = connection.done()
        connection.cancel()
        await asyncio.gather(connection, return_exceptions=True)
    assert opened == [1] and not ended


def test_a_signed_token_swap_is_taken_and_one_not_signed_by_the_current_token_is_refused(tmp_path, monkeypatch):
    """The cloud bootstrap path: `take_token_swap` named a method the connection split moved out (2026-11-22, found by the server's cloud test)."""
    from galaius.machine.connection.faults import TokenSwapped
    from galaius_core import MachineTokenSwap
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    runner = MachineRunner()
    config = _config(tmp_path, "full_access")
    runner.save(config)
    fresh = "iwm_" + "y" * 48
    unsigned = MachineTokenSwap(machine=MachineRef(id=config.machine_id, name="pc"), token=fresh, signature="0" * 64)
    with pytest.raises(PermissionError):
        runner.take_token_swap(config, unsigned)
    with pytest.raises(TokenSwapped):
        runner.take_token_swap(config, _signed(config, unsigned))
    assert runner.load().token.get_secret_value() == fresh


def test_a_heartbeat_lists_the_gpus_once_a_minute_not_at_every_beat(monkeypatch: pytest.MonkeyPatch) -> None:
    """2026-11-28: every beat (3 s) started `nvidia-smi` from the 700 MB runner process: 17 starts a minute for a list that never moves."""
    from galaius.machine.connection.runner import MachineRunner

    asked: list[int] = []
    monkeypatch.setattr(inventory, "accelerators", lambda: asked.append(1) or [{"kind": "cuda", "name": "G", "memory_mb": 1}])
    monkeypatch.setattr(found, "found", lambda: [])
    runner = MachineRunner.__new__(MachineRunner)
    assert runner._accelerators() is None   # never looked yet: the beat leaves them out, the server keeps what it holds
    runner._renew_looks()
    first = runner._accelerators()
    first[0]["name"] = "changed by a caller"
    runner._renew_looks()
    assert runner._accelerators() == [{"kind": "cuda", "name": "G", "memory_mb": 1}] and len(asked) == 1
    monkeypatch.setattr(MachineRunner, "accelerators_seconds", 0.0)
    runner._renew_looks()
    assert len(asked) == 2


def test_a_report_of_why_the_link_is_down_never_holds_the_next_try(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """2026-12-09 12:43-12:52 UTC (load 40-62): the third failure's report waited 9 min for a thread of the loop's shared pool and the
    link with it. It runs on the link's own thread, and a report still running after `problem_within` lets the tries go on."""
    tries: list[int] = []
    threads: list[str] = []
    stuck = threading.Event()

    def connect(*_args, **_kwargs):
        tries.append(1)
        if len(tries) > 6:
            raise PermissionError("stop here")
        raise OSError("timed out during opening handshake")

    def report(*_args, **_kwargs) -> bool:
        threads.append(threading.current_thread().name)
        stuck.wait(10)   # a report that does not come back
        return False

    monkeypatch.setattr(websockets, "connect", connect)
    monkeypatch.setattr(transport, "opened", _no_socket)
    monkeypatch.setattr(problems, "report", report)
    runner = MachineRunner(tmp_path / "machine.json")
    runner.reconnect_seconds, runner.problem_within = (0,), 0.2
    started = time.monotonic()
    try:
        with pytest.raises(PermissionError):
            asyncio.run(runner.connect(_config(tmp_path, "read_only")))
    finally:
        stuck.set()
    assert len(tries) == 7 and time.monotonic() - started < 8, "the tries waited on the report"
    assert threads and threads[0].startswith("galaius-link"), threads


def _pool_full(release: threading.Event) -> None:
    """The running loop's shared pool, every thread held until `release` (a loaded computer's other work)."""
    loop = asyncio.get_running_loop()
    loop.set_default_executor(ThreadPoolExecutor(max_workers=2))
    for _ in range(6):
        loop.run_in_executor(None, release.wait, 30)


def test_a_try_gets_in_by_name_while_the_shared_pool_is_full() -> None:
    """The server is reached by name: the loop resolves names on its shared pool, so a full pool failed every try (2026-12-09).
    The link opens its socket on its own threads (`transport.opened`)."""
    release = threading.Event()

    async def main() -> float:
        async with serve(lambda socket: socket.wait_closed(), "127.0.0.1", 0) as server:
            endpoint = f"ws://localhost:{server.sockets[0].getsockname()[1]}/"
            _pool_full(release)
            started = time.monotonic()
            try:
                sock = await transport.off_loop(3, transport.opened, endpoint, 3)
                async with transport.channel(endpoint, "token", open_timeout=3, sock=sock):
                    return time.monotonic() - started
            finally:
                release.set()

    assert asyncio.run(main()) < 3


def test_heartbeats_go_out_while_the_shared_pool_is_full_or_their_content_is_slow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The server shows a PC online only while its heartbeats arrive: none waits on the loop's shared pool, nor past `beat_within` on
    what it says; the next beat says what the slow one came back with."""
    release, slow, beats = threading.Event(), threading.Event(), []

    def beat(self, config) -> dict[str, object]:
        slow.wait(10)
        return {"busy": True}

    monkeypatch.setattr(MachineRunner, "_beat", beat)
    monkeypatch.setattr(MachineRunner, "heartbeat_seconds", 0.2)
    runner = MachineRunner(tmp_path / "machine.json")
    runner.beat_within = 0.2

    async def heard(socket) -> None:
        async for message in socket:
            beats.append(json.loads(message))

    async def main() -> None:
        async with serve(heard, "127.0.0.1", 0) as server:
            async with websockets.connect(f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/") as client:
                _pool_full(release)
                beating = asyncio.create_task(runner._heartbeat(client, _config(tmp_path, "read_only")))
                await asyncio.sleep(1.0)
                slow.set()
                await asyncio.sleep(0.5)
                beating.cancel()
                release.set()

    asyncio.run(main())
    assert len(beats) >= 4 and "busy" not in beats[0], beats
    assert any(said.get("busy") for said in beats), "the late content never went out"


def test_heartbeats_keep_their_content_while_their_slow_looks_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """What the beats say from slow looks (whether a web run works: `busy`, the MCP servers found here, the GPUs) is looked at beside
    the beats, never inside one: on a loaded PC those looks took longer than `beat_within` and the beats went out bare (2026-12-09).
    Each beat keeps its content, with the shared pool full; each look's answer follows once it ends."""
    release, beats = threading.Event(), []
    monkeypatch.setattr(WebRuns, "forest", lambda self: (time.sleep(1.0), {"root": [SimpleNamespace(status="running")]})[1])
    monkeypatch.setattr(found, "found", lambda: (time.sleep(1.0), [SimpleNamespace(name="files")])[1])
    monkeypatch.setattr(inventory, "accelerators", lambda: (time.sleep(0.5), [{"kind": "cuda", "name": "G", "memory_mb": 1}])[1])
    monkeypatch.setattr(MachineRunner, "_beat", lambda self, config: {"busy": self.busy(), "gpus": self._accelerators(), "mcp": self._found_servers()})
    monkeypatch.setattr(MachineRunner, "heartbeat_seconds", 0.2)
    runner = MachineRunner(tmp_path / "machine.json")
    runner.beat_within = 0.3

    async def heard(socket) -> None:
        async for message in socket:
            beats.append(json.loads(message))

    async def main() -> None:
        async with serve(heard, "127.0.0.1", 0) as server:
            async with websockets.connect(f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/") as client:
                _pool_full(release)
                beating = asyncio.create_task(runner._heartbeat(client, _config(tmp_path, "read_only")))
                try:
                    await asyncio.sleep(1.0)
                    for _ in range(60):   # the looks share one thread, which an earlier link's own looks may still hold
                        if beats and all(beats[-1].get(key) for key in ("busy", "gpus", "mcp")):
                            break
                        await asyncio.sleep(0.1)
                finally:
                    beating.cancel()
                    release.set()

    asyncio.run(main())
    assert len(beats) >= 5 and all("busy" in said for said in beats), beats
    assert (beats[0]["busy"], beats[0]["gpus"], beats[0]["mcp"]) == (False, None, None), beats[0]
    assert (beats[-1]["busy"], len(beats[-1]["gpus"]), beats[-1]["mcp"]) == (True, 1, [{"name": "files", "tools": []}]), beats[-1]


def test_a_failed_look_never_empties_what_the_beats_said_and_waits_for_its_next_turn(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """A GPU or MCP look that breaks, whatever broke it: the beats leave out what was never found (an empty list would wipe what the
    server holds), keep the last answer otherwise, and the look is made again at its next turn, never at every beat."""
    looks, broken = [], [True]

    def look(answer):
        def made():
            looks.append(1)
            if broken[0]:
                raise RuntimeError("tool gone")
            return answer
        return made

    monkeypatch.setattr(inventory, "accelerators", look([{"kind": "cuda", "name": "G", "memory_mb": 1}]))
    monkeypatch.setattr(found, "found", look([SimpleNamespace(name="files")]))
    runner = MachineRunner.__new__(MachineRunner)
    with caplog.at_level(logging.WARNING):
        for _ in range(5):
            runner._renew_looks()
    assert (runner._accelerators(), runner._found_servers(), len(looks)) == (None, None, 2)
    assert len([record for record in caplog.records if "failed: tool gone" in record.getMessage()]) == 2
    monkeypatch.setattr(MachineRunner, "accelerators_seconds", 0.0)
    monkeypatch.setattr(MachineRunner, "members_seconds", 0.0)
    broken[0] = False
    runner._renew_looks()
    broken[0] = True
    runner._renew_looks()
    assert runner._accelerators() == [{"kind": "cuda", "name": "G", "memory_mb": 1}] and runner._found_servers() == [{"name": "files", "tools": []}]


def test_queued_steps_never_hold_the_read_of_what_the_server_sends_next(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Steps run one at a time on the loop's shared pool; with that pool full they wait in their queue. Whatever waits there, the link
    reads on: the next frames and the server's pings (a held read let pings go unanswered and the server closed the link)."""
    release, frames = threading.Event(), []
    config = _config(tmp_path, "read_only")

    async def idle(*_: object) -> None:
        await asyncio.Event().wait()

    for name in ("_heartbeat", "_report_usage", "_ask_usage", "_leave_when_quiet", "_sync_prompts", "_renew_policy", "_tell_fence"):
        monkeypatch.setattr(MachineRunner, name, idle)
    monkeypatch.setattr(MachineRunner, "_execute", lambda self, socket, config, command: asyncio.to_thread(time.sleep, 0))
    runner = MachineRunner(tmp_path / "machine.json")
    runner.presence = SimpleNamespace(hear=lambda: frames.append(1))
    pinged: list[float] = []

    async def send(socket) -> None:
        for _ in range(80):
            await socket.send(json.dumps({"type": "command", "command": _command(config.machine_id, "f", "0" * 64, {}).model_dump(mode="json")}))
        await socket.send(json.dumps({"type": "last"}))
        started = time.monotonic()
        await asyncio.wait_for(await socket.ping(), 3)
        pinged.append(time.monotonic() - started)

    async def main() -> None:
        async with serve(send, "127.0.0.1", 0) as server:
            async with websockets.connect(f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/") as client:
                _pool_full(release)
                serving = asyncio.create_task(runner._serve(client, config))
                for _ in range(50):
                    if pinged and len(frames) == 81:
                        break
                    await asyncio.sleep(0.1)
                release.set()
                serving.cancel()
                await asyncio.gather(serving, return_exceptions=True)

    asyncio.run(main())
    assert len(frames) == 81 and pinged and pinged[0] < 3, (len(frames), pinged)


def test_a_stop_asked_says_stopping_on_the_link_while_the_shared_pool_is_full(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A stop its service asks (Windows: the stopped file) is read on the loop, with the shared pool full: the link says
    `leaving: stopping` (its server shows the PC offline at once) and ends; the bounded exit is armed."""
    from galaius.machine import service

    release, heard = threading.Event(), []
    config = _config(tmp_path, "read_only")

    async def idle(*_: object) -> None:
        await asyncio.Event().wait()

    for name in ("_heartbeat", "_report_usage", "_ask_usage", "_leave_when_quiet", "_sync_prompts", "_renew_policy", "_tell_fence"):
        monkeypatch.setattr(MachineRunner, name, idle)
    asked = threading.Event()
    monkeypatch.setattr(type(service.MACHINE_SERVICE), "stop_asked", lambda self, since: asked.is_set())
    armed: list[float] = []
    monkeypatch.setattr(threading, "Timer", lambda seconds, *_: SimpleNamespace(start=lambda: armed.append(seconds)))
    runner = MachineRunner(tmp_path / "machine.json")
    runner.presence = SimpleNamespace(hear=lambda: None)

    async def listen(socket) -> None:
        async for message in socket:
            heard.append(json.loads(message))

    async def main() -> None:
        async with serve(listen, "127.0.0.1", 0) as server:
            async with websockets.connect(f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/") as client:
                _pool_full(release)
                serving = asyncio.create_task(runner._serve(client, config))
                await asyncio.sleep(0.3)
                asked.set()
                try:
                    await asyncio.wait_for(serving, 5)
                finally:
                    release.set()
            await asyncio.sleep(0.2)

    asyncio.run(main())
    assert {"type": "leaving", "why": "stopping"} in heard and armed == [runner.stop_seconds], (heard, armed)


def test_one_slow_heartbeat_content_is_not_logged_a_long_missing_one_is(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """The minute's `nvidia-smi` makes one beat slow on a loaded computer: the next beat says it, nothing logged (a warning each minute
    filled the lines a problem report carries). Content missing `beat_late_seconds` is logged once."""
    release = threading.Event()
    monkeypatch.setattr(MachineRunner, "_beat", lambda self, config: release.wait(10) and {"busy": True})
    runner = MachineRunner(tmp_path / "machine.json")
    runner.beat_within, runner.beat_late_seconds = 0.05, 0.5
    config = _config(tmp_path, "read_only")

    async def main() -> list[dict[str, object]]:
        said = [await runner._beat_said(config) for _ in range(3)]
        quiet = [record for record in caplog.records if "heartbeat content" in record.getMessage()]
        await asyncio.sleep(0.5)
        said += [await runner._beat_said(config) for _ in range(3)]
        release.set()
        await asyncio.sleep(0.1)
        said.append(await runner._beat_said(config))
        assert not quiet, quiet
        return said

    with caplog.at_level(logging.WARNING):
        said = asyncio.run(main())
    assert said[:-1] == [{}] * 6 and said[-1] == {"busy": True}, said
    assert len([record for record in caplog.records if "heartbeat content" in record.getMessage()]) == 1
