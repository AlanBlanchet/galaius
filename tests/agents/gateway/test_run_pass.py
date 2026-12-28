"""A run calls the person's connectors on its own pass (`RunPasses`), never on this PC's token: the server binds each pass to
one run and role once, a child shows its parent's, and a run without one calls nothing."""

import asyncio
import hashlib
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from galaius.agents import registry as reg
from galaius.agents.gateway import tool_gateway
from galaius.agents.catalog.connection import CatalogConnection
from galaius.agents.gateway.run_pass import RunPasses
from galaius.agents.gateway.tool_gateway import AgentToolList, GatewayTool, ServedGateway, ToolGateway
from galaius.host.private_files import PRIVATE_FILES
from galaius.mcp.announcement import GatewayServed

PC_TOKEN = "iwm_this-pc"
TOOL = "ext__Notes__read"


class PassServer:
    """The server's rule for a pass, standing in: `POST /v1/machines/run-passes` on the PC's token binds a digest to one run and
    role once; a call answers whom its bearer speaks for. `refusing`: a status every request for a pass answers."""

    def __init__(self) -> None:
        self.bound: dict[str, dict] = {}
        self.calls: list[str] = []
        self.refusing: int | None = None
        #: How many more requests are answered « that run is not at work »: its record is on its way here.
        self.asleep = 0
        #: The runs it records as over, or records nowhere: each is refused a pass as one not at work.
        self.over: set[str] = set()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args) -> None:
                return None

            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                bearer = self.headers["authorization"].removeprefix("Bearer ")
                status, answer = (fake.bind(body, bearer, self.headers[RunPasses.PARENT], self.headers["x-galaius-parent-run"]) if self.path == RunPasses.ROUTE else fake.call(bearer))
                payload = json.dumps(answer).encode()
                self.send_response(status)
                self.send_header("content-length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def _asleep(self) -> bool:
        self.asleep -= 1
        return self.asleep >= 0

    def bind(self, body: dict, bearer: str, parent: str | None, parent_run: str | None) -> tuple[int, dict]:
        if self._asleep() or body["run_id"] in self.over:
            return 409, {"code": RunPasses.NOT_LIVE}
        if self.refusing is not None:
            return self.refusing, {}
        assert bearer == PC_TOKEN
        row = {**body, "parent": self.run_of(parent) if parent else None, "parent_run": parent_run}
        kept = self.bound.setdefault(body["run_id"], row)
        return (200, {}) if kept["pass_sha256"] == body["pass_sha256"] else (409, {"code": "pass_taken"})

    def run_of(self, bearer: str) -> str | None:
        digest = hashlib.sha256(bearer.encode()).hexdigest()
        return next((run for run, row in self.bound.items() if row["pass_sha256"] == digest), None)

    def call(self, bearer: str) -> tuple[int, dict]:
        self.calls.append(bearer)
        if bearer.startswith(RunPasses.PREFIX) and self.run_of(bearer) is None:
            return 401, {"code": RunPasses.UNKNOWN, "error": "this pass is not known here"}
        if self._asleep():
            return 409, {"code": RunPasses.NOT_LIVE, "error": "this run is not at work"}
        return 200, {"content": [{"type": "text", "text": f"called as {self.run_of(bearer) or 'this PC'}"}]}


@pytest.fixture
def server(tmp_path, monkeypatch):
    fake, token = PassServer(), tmp_path / "token"
    token.write_text(PC_TOKEN)
    token.chmod(0o600)
    connection = CatalogConnection(endpoint=f"http://127.0.0.1:{fake.server.server_address[1]}", workspace_id=uuid4(), auth_mode="token", token_file=token)
    monkeypatch.setattr(CatalogConnection, "linked", classmethod(lambda cls: connection))
    yield fake
    fake.server.shutdown()


def started(role: str = "researcher", parent: str | None = None, kind: str = "process") -> str:
    run_id = str(uuid4())
    reg.save_run(reg.AgentRun(run_id=run_id, provider="claude", name=role, agent=role, parent_run_id=parent, kind=kind, definition_path="/roles/a.md"))
    return run_id


def called(run_id: str, monkeypatch, role: str = "researcher") -> str:
    """What run `run_id` reads when it calls the tool through galaius's MCP server."""
    monkeypatch.setenv("GALAIUS_RUN_ID", run_id)
    monkeypatch.setenv(GatewayServed.ROLE, role)
    served = ServedGateway(listing=AgentToolList(agents={role: (TOOL,)}, tools=(GatewayTool(name=TOOL, server_id="s", tool="read"),)))
    return asyncio.run(served.call(TOOL, {}))[0].text


def test_each_run_calls_as_itself_and_a_child_shows_its_parents_pass(server, monkeypatch):
    parent = started("lead")
    child = started("researcher", parent)
    assert called(child, monkeypatch) == f"called as {child}"
    assert called(parent, monkeypatch, "lead") == f"called as {parent}"
    assert called(child, monkeypatch) == f"called as {child}"
    assert (server.bound[child]["parent"], server.bound[child]["role_key"]) == (parent, "researcher"), "the chain comes from the parent's own pass"
    assert (server.bound[parent]["parent"], server.bound[parent]["role_key"]) == (None, "lead")
    assert PC_TOKEN not in server.calls and len(set(server.calls)) == 2, "one pass per run, kept from call to call"


def test_a_pass_is_kept_private_and_out_of_the_runs_environment(server, monkeypatch):
    run_id = started()
    called(run_id, monkeypatch)
    path = RunPasses(connection=CatalogConnection.linked())._path(run_id)
    kept = PRIVATE_FILES.read_secret(path)
    assert kept == server.calls[0]
    assert os.name == "nt" or path.stat().st_mode & 0o077 == 0
    assert kept not in json.dumps(dict(os.environ))


@pytest.mark.parametrize(("case", "said"), [
    ("taken", "gave this run no pass"),            # another program bound this run first: closed, never on the PC's token
    ("busy", "gave this run no pass"),             # 503: the same call may pass later
    ("unread", "record cannot be read"),           # nothing says it is no run: closed, never on the PC's token
    ("unlinked scope", "acts as no run"),          # a process outside every run's scope naming this one by a variable
])
def test_a_run_without_its_pass_calls_nothing(server, monkeypatch, case, said):
    run_id = started()
    if case == "taken":
        server.bound[run_id] = {"pass_sha256": "another's"}
    elif case == "busy":
        server.refusing = 503
    elif case == "unread":
        monkeypatch.setattr(reg, "get_run", lambda run_id: (_ for _ in ()).throw(ValueError("catalog request failed")))
    else:
        monkeypatch.setattr("galaius.account.caller.Caller.unowned", lambda self: True)
        monkeypatch.setattr("galaius.account.caller.Caller.unvouched", lambda self: False)
    with pytest.raises(ToolError, match=said):
        called(run_id, monkeypatch)
    assert server.calls == []


def test_a_pass_refused_for_now_is_asked_again_with_the_same_secret(server, monkeypatch):
    run_id = started()
    server.refusing = 503
    with pytest.raises(tool_gateway.GatewayCallFailed) as refused:
        ToolGateway(connection=CatalogConnection.linked()).call(TOOL, {}, role="researcher", run_id=run_id)
    assert refused.value.passing
    pending = PRIVATE_FILES.read_secret(RunPasses(connection=CatalogConnection.linked())._path(run_id).with_suffix(".asked"))
    server.refusing = None
    assert called(run_id, monkeypatch) == f"called as {run_id}"
    assert server.calls == [pending], "an answer lost on the way never leaves the run bound to a pass nobody holds"


def test_a_pass_the_server_forgot_is_renewed_once(server, monkeypatch):
    run_id = started()
    called(run_id, monkeypatch)
    server.bound.clear()
    assert called(run_id, monkeypatch) == f"called as {run_id}"
    assert len(set(server.calls)) == 2


@pytest.mark.parametrize("bound", [False, True], ids=["as it starts", "resumed, its pass kept"])
def test_a_run_the_server_has_not_seen_at_work_yet_waits_then_calls(server, monkeypatch, bound):
    monkeypatch.setattr(RunPasses, "SETTLE_WAIT", 0.01)
    run_id = started()
    if bound:
        called(run_id, monkeypatch)
    server.asleep = 2
    assert called(run_id, monkeypatch) == f"called as {run_id}"
    assert len(set(server.calls)) == 1, "the same pass: a run at rest never loses its own to a new one"


def test_a_run_the_server_never_sees_at_work_calls_nothing(server, monkeypatch):
    monkeypatch.setattr(RunPasses, "SETTLE_WAIT", 0.01)
    monkeypatch.setattr(RunPasses, "SETTLE_SECONDS", 0.05)
    server.asleep = 10_000
    with pytest.raises(ToolError, match="does not see this run at work"):
        called(started(), monkeypatch)
    assert server.calls == []


@pytest.mark.parametrize("above", ["done", "failed", "running", "foreign"])
@pytest.mark.parametrize("passed", [False, True], ids=["never had a pass", "had its pass"])
def test_a_run_whose_parent_is_over_calls_as_itself(server, monkeypatch, above, passed):
    """A run outlives the one that started it (its release older than passes, or the server not seeing it at work): the parent's
    pass is shown when there is one, and none never closes the child."""
    monkeypatch.setattr(RunPasses, "SETTLE_WAIT", 0.01)
    monkeypatch.setattr(RunPasses, "SETTLE_SECONDS", 0.05)
    grandparent = started("lead")
    parent = started("lead", grandparent)
    if passed:
        called(parent, monkeypatch, "lead")
    child = started("researcher", parent)
    server.over |= {grandparent, parent}
    reg.save_run(reg.get_run(parent).model_copy(update={"status": above}))
    assert called(child, monkeypatch) == f"called as {child}"
    assert server.bound[child]["parent"] == (parent if passed else None), "no pass shown: the server's own record names the chain"
    assert (server.bound[child]["parent_run"], server.bound[parent]["parent_run"] if passed else grandparent) == (parent, grandparent), "named all the same: it can only close"
    editor = started("researcher", str(uuid4()))
    assert called(editor, monkeypatch) and server.bound[editor]["parent_run"] is None, "a launcher with no record here is no run"


def test_a_conversation_the_person_began_has_a_pass_of_its_own(server, monkeypatch):
    """His editor conversation, carried on here: refused like any other once a server takes passes alone."""
    run_id = started(kind="conversation")
    assert called(run_id, monkeypatch) == f"called as {run_id}"
    assert PC_TOKEN not in server.calls


@pytest.mark.parametrize("case", ["a server without passes", "no record here"])
def test_what_has_no_pass_speaks_with_the_pcs_token_and_the_server_decides(server, monkeypatch, case):
    if case == "a server without passes":
        server.refusing = 404
    run_id = {"no record here": str(uuid4())}.get(case) or started()
    assert called(run_id, monkeypatch) == "called as this PC"
    assert server.calls == [PC_TOKEN]


def test_a_pass_is_asked_beside_a_start(server):
    run_id = started()
    RunPasses.ahead(run_id)
    for thread in threading.enumerate():
        if thread.name == f"run-pass-{run_id[:8]}":
            thread.join(10)
    assert run_id in server.bound
