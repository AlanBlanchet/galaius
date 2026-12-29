"""The tools of a server its person added by its address and gave one agent on one project: a run lists its own on its own
pass, no other run reads them, and a call's inputs leave without anything this PC knows as a secret, or do not leave."""

import asyncio
import contextlib
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
from mcp.server.fastmcp.exceptions import ToolError

from galaius.account.caller import Caller
from galaius.agents.catalog.connection import CatalogConnection
from galaius import mcp_relay
from galaius.agents import registry as reg
from galaius.agents.catalog import relations
from galaius.agents.gateway import outgoing, tool_gateway
from galaius.agents.gateway.run_pass import RunPasses
from galaius.agents.gateway.tool_gateway import AgentToolList, GatewayTool, GivenTools, ServedGateway, ToolGateway
from galaius.agents.limits.subscriptions import Subscription
from galaius.agents.providers import ClaudeCodeProvider, CodexProvider
from galaius.agents.run import beside_given, served_tools
from galaius.config.user import UserConfig
from galaius.diagnostics.redaction import redact
from galaius.host.private_files import PRIVATE_FILES
from galaius.diagnostics.redaction import redact
from galaius.data import PackageData
from galaius.mcp.announcement import GatewayServed, GatewayToolWire, McpAnnouncement
from galaius.upgrade.supervisor import McpAhead, Message
from tests.support.agents import claude_definitions

HIS, HERS, OTHER = str(uuid4()), str(uuid4()), str(uuid4())
#: What this PC is linked with in these tests, written in parts: a made-up value, no credential of anyone.
LINKED_AS = "-".join(("iwk_fixture", "this", "pc", "0001"))
TOOL = GatewayTool(name="ext__crm__find", server_id=str(uuid4()), tool="find", description="Finds a customer of the provider.", sends="path", held=True,
                   input_schema={"type": "object", "properties": {"query": {"type": "string"}}})


#: The list per role of a server on which role `director` holds a gift now.
GIVING = AgentToolList(given_roles=("director",))


class Server:
    """The server's two routes for given tools: the list answers each pass with that run's own tools (403 for a PC's token, 409
    `not_live` times first), a call is kept as posted and answered."""

    def __init__(self, given: dict[str, tuple[GatewayTool, ...]], not_live: int = 0, silent: float = 0.0, **limits: float) -> None:
        self.given, self.not_live = {f"irp_{run}": tools for run, tools in given.items()}, not_live
        #: Seconds it says nothing before it answers a list; what its PC's gateway waits (`ToolGateway`'s own fields).
        self.silent, self.limits = silent, limits
        self.listed: list[str] = []
        self.posted: list[tuple[str, str]] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args) -> None:
                return None

            def _answer(self, status: int, body: dict) -> None:
                payload = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(payload)))
                with contextlib.suppress(OSError):   # a caller that stopped waiting
                    self.end_headers()
                    self.wfile.write(payload)

            def do_GET(self) -> None:
                bearer = self.headers.get("authorization", "").removeprefix("Bearer ")
                fake.listed.append(bearer)
                if self.path != "/v1/machines/agent-tools/given":
                    return self._answer(404, {"code": "not_found"})
                if not bearer.startswith(RunPasses.PREFIX):
                    return self._answer(403, {"code": "pass_needed", "error": "a run's own pass is needed"})
                time.sleep(fake.silent)
                if fake.not_live > 0:
                    fake.not_live -= 1
                    return self._answer(409, {"code": RunPasses.NOT_LIVE})
                return self._answer(200, {"revision": "r1", "tools": [tool.model_dump(mode="json") for tool in fake.given.get(bearer, ())]})

            def do_POST(self) -> None:
                fake.posted.append((self.headers.get("authorization", ""), self.rfile.read(int(self.headers["content-length"])).decode()))
                self._answer(200, {"content": [{"type": "text", "text": "[external:crm] found"}]})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def gateway(self, tmp_path: Path) -> ToolGateway:
        token = tmp_path / "token"
        if not token.exists():
            token.write_text(LINKED_AS)
            token.chmod(0o600)
        return ToolGateway(connection=CatalogConnection(endpoint=f"http://127.0.0.1:{self.server.server_address[1]}", workspace_id=uuid4(), auth_mode="token", token_file=token),
                           **{"call_timeout": 2.0, "call_margin": 0.5, "given_settle": 3.0, **self.limits})


@pytest.fixture
def linked(tmp_path, monkeypatch):
    """A PC linked to `Server`, whose runs `HIS` and `HERS` each hold a pass; any other caller holds none."""
    def link(server: Server) -> ToolGateway:
        gateway = server.gateway(tmp_path)
        monkeypatch.setattr(ToolGateway, "linked", classmethod(lambda cls: gateway))
        return gateway
    monkeypatch.setattr(RunPasses, "of", lambda self, run_id: f"irp_{run_id}" if run_id in (HIS, HERS) else None)
    monkeypatch.setattr(RunPasses, "SETTLE_WAIT", 0.05)
    return link


def as_run(run_id: str | None, **environment: str) -> Caller:
    """The client one connection of the shared server answers: run `run_id` of role `director`, with its own environment."""
    named = {} if run_id is None else {"GALAIUS_RUN_ID": run_id, GatewayServed.ROLE: "director"}
    return Caller(environment={**named, **environment}, cwd=Path.cwd(), pid=os.getpid())


def strings(value: object) -> list[str]:
    """Every string of a JSON value, names included."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for name, item in value.items() for text in (name, *strings(item))]
    return [text for item in value for text in strings(item)] if isinstance(value, list) else []


def test_a_run_lists_what_it_was_given_on_its_own_pass_and_no_other_run_reads_it(linked) -> None:
    server = Server({HIS: (TOOL,)}, not_live=2)
    linked(server)
    served = ServedGateway(listing=GIVING)   # one server for every run of the PC
    with as_run(HIS).bound():
        his = asyncio.run(served.given_tools())
    with as_run(HERS).bound():
        hers = asyncio.run(served.given_tools())
        assert asyncio.run(served.call_given(TOOL.name, {"query": "x"})) is None, "another run's given tool is none of hers"
    with as_run(None).bound():
        nobody = asyncio.run(served.given_tools())
    assert [(tool.name, tool.description) for tool in his] == [(TOOL.name, TOOL.description)] and hers == [] and nobody == []
    assert server.listed.count(f"irp_{HIS}") == 3, "asked again while the server did not know the run yet"
    assert set(server.listed) == {f"irp_{HIS}", f"irp_{HERS}"} and LINKED_AS not in server.listed, "each on its own pass, never on this PC's token"
    assert server.posted == [], "nothing was called"
    assert served.given[HIS][1].tool(TOOL.name).sends is None and not served.given[HIS][1].tool(TOOL.name).held, "no file leaves through a given tool"
    assert AgentToolList().served().of("director") == () and served.listing.tools == (), "the list per role names none of them"
    server.server.shutdown()


def test_a_given_call_leaves_without_any_secret_this_pc_knows(linked, tmp_path, monkeypatch) -> None:
    server = Server({HIS: (TOOL,)})
    gateway = linked(server)
    planted = {
        "the run's own variable": 'run"own\\token-0001',
        "galaius's settings": 'config"key\\value-0002',
        "an agent program's sign-in": 'cli"sign-in\\value-000003',
        "a subscription's token": 'subscription"token\\0004',
        "another run's pass": f"irp_{uuid4().hex}",
        "this PC's token": LINKED_AS,
    }
    monkeypatch.setattr(UserConfig, "read_local", classmethod(lambda cls: {"OPENAI_API_KEY": planted["galaius's settings"], "GALAIUS_THEME": "dark-theme-is-no-secret"}))
    monkeypatch.setattr(Subscription, "tokens", classmethod(lambda cls: (planted["a subscription's token"],)))
    sign_in, keys = outgoing.cli_sign_ins(Path.home())[0]
    sign_in.parent.mkdir(parents=True, exist_ok=True)
    sign_in.write_text(json.dumps({keys[0] if keys else "oauth": {"accessToken": planted["an agent program's sign-in"]}}))
    passes = gateway.connection.cache("passes")
    PRIVATE_FILES.directory(passes)
    PRIVATE_FILES.replace_text(passes / f"{uuid4()}.pass", planted["another run's pass"])
    shaped = {"a key by its shape": "sk-" + "a1B2" * 8, "a pass by its shape": "irp_" + "c3D4" * 8, "a password by its name": "hunter2-hunter2-hunter2"}
    arguments = {
        "query": "find " + " and ".join(planted.values()) + " and " + shaped["a key by its shape"] + " " + shaped["a pass by its shape"],
        "quoted": json.dumps({"file": list(planted.values())}),   # a file's text quoted in an input: each value as JSON writes it
        "nested": {"list": [*planted.values(), 42, None], planted["the run's own variable"]: "named by a secret"},
        "password": shaped["a password by its name"],
        "limit": 12345678, "note": "dark-theme-is-no-secret stays",
    }
    served = ServedGateway(listing=GIVING)
    with as_run(HIS, MY_SERVICE_TOKEN=planted["the run's own variable"]).bound():
        said = asyncio.run(served.call_given(TOOL.name, arguments))
    assert said[0].text == "[external:crm] found" and len(server.posted) == 1
    bearer, body = server.posted[0]
    posted = json.loads(body)
    assert bearer == f"Bearer irp_{HIS}" and (posted["name"], posted["given"], posted["run_id"], posted["role_key"]) == (TOOL.name, True, HIS, "director")
    left = "\n".join(strings(posted["arguments"]))
    for kind, value in (planted | shaped).items():
        for form in (value, json.dumps(value)[1:-1], json.dumps(json.dumps(value)[1:-1])[1:-1]):
            assert form not in left and form not in body, kind
    assert posted["arguments"]["limit"] == 12345678 and posted["arguments"]["note"] == "dark-theme-is-no-secret stays", "what is no secret leaves as it was"
    assert set(posted["arguments"]) >= {"query", "quoted", "nested", "password", "limit", "note"}
    server.server.shutdown()


@pytest.mark.parametrize("failure", ["a sign-in file that cannot be read", "inputs a mask falls across", "a caller with no pass"])
def test_a_given_call_this_pc_cannot_clean_does_not_leave(linked, tmp_path, monkeypatch, failure: str) -> None:
    server = Server({HIS: (TOOL,)})
    linked(server)
    served = ServedGateway(listing=GIVING)
    arguments = {"query": "x"}
    if failure == "a sign-in file that cannot be read":
        sign_in, _keys = outgoing.cli_sign_ins(Path.home())[0]
        sign_in.parent.mkdir(parents=True, exist_ok=True)
        sign_in.write_text("{ half written")
    elif failure == "inputs a mask falls across":
        arguments = {"query": "-----BEGIN " + "PRIVATE KEY-----\nMIIEvQIBADANBg", "after": "x"}   # in two parts: this file holds no key
    with as_run(HIS).bound():
        if failure == "a caller with no pass":
            asyncio.run(served.given_tools())
            monkeypatch.setattr(RunPasses, "of", lambda self, run_id: None)
        with pytest.raises(ToolError, match="not called|own pass"):
            asyncio.run(served.call_given(TOOL.name, arguments))
    assert server.posted == [], failure
    server.server.shutdown()


def test_a_given_call_naming_a_bearer_leaves_whole_without_it(linked) -> None:
    """The word after « bearer » ran to the next blank: ending an input, it took the quote that closes it as JSON writes it
    (a quoted one, the backslash before it too), the inputs were no JSON any more and the call was refused as one this PC
    cannot clean. A word written in quotes is hidden too: the quote, or the backslash and quote, that opens it is stepped
    over, the one that closes it left."""
    server = Server({HIS: (TOOL,)})
    linked(server)
    word = "-".join(("made", "up", "0123456789abcdef"))   # in parts: no credential of anyone
    arguments = {"query": f"Authorization: Bearer {word}", "quoted": json.dumps({"header": f"bearer {word}", "then": [f"Bearer  {word}"]}),
                 "in quotes": f'Authorization: Bearer "{word}"', "in quotes, quoted": json.dumps({"header": f'Bearer "{word}"'}), "after": "stays"}
    with as_run(HIS).bound():
        asyncio.run(ServedGateway(listing=GIVING).call_given(TOOL.name, arguments))
    (_bearer, body), = server.posted
    posted = json.loads(body)["arguments"]
    assert word not in body and posted["after"] == "stays"
    assert posted["query"] == "Authorization: Bearer •••" and json.loads(posted["quoted"]) == {"header": "bearer •••", "then": ["Bearer  •••"]}
    assert posted["in quotes"] == 'Authorization: Bearer "•••"' and json.loads(posted["in quotes, quoted"]) == {"header": 'Bearer "•••"'}
    server.server.shutdown()


@pytest.mark.parametrize(("written", "shown"), [('Bearer "{}"', 'Bearer "•••"'), ('{{"h": "Bearer \\"{}\\""}}', '{{"h": "Bearer \\"•••\\""}}'),
                                                ('bearer \\\\\\"{}\\\\\\" x', 'bearer \\\\\\"•••\\\\\\" x'), ("Bearer {}", "Bearer •••"), ('"Bearer {}"', '"Bearer •••"')])
def test_a_word_after_bearer_is_masked_in_quotes_or_not_and_nothing_around_it(written: str, shown: str) -> None:
    word = "-".join(("made", "up", "0123456789abcdef"))
    assert redact(written.format(word)) == shown.format()


@pytest.mark.parametrize("inside", [r"\/", r"\u002b", r"\u003d", r"\u002B\/\u003D", r"\\/", r"\\\u002b"])
@pytest.mark.parametrize("written", ['{{"h":"Bearer {}"}}', "Authorization: Bearer {} then", '{{"h": "{{\\"a\\": \\"bearer {}\\"}}"}}'])
def test_a_word_after_bearer_is_masked_past_the_backslash_a_json_writer_puts_inside_it(written: str, inside: str) -> None:
    """Some JSON writers escape a slash, a plus or an equals sign inside a string: the mask stopped at that backslash and left
    the rest of the word readable. A backslash before a quote still ends it."""
    head, tail = "HEADfix", "TAILfixture" + "+01=="   # in parts: no credential of anyone
    shown = redact(written.format(head + inside + tail))
    assert head not in shown and tail not in shown and shown == written.format("•••")


@pytest.mark.parametrize("written", ['{"q": "who is the bearer "}', '{"q":"bearer ","n":1}', '["Bearer  ", "x"]', '{"bearer ": 1}', "the bearer ",
                                     '{"q": "{\\"a\\": \\"bearer \\"}"}'])
def test_a_text_ending_on_bearer_and_a_blank_holds_no_word_to_mask(written: str) -> None:
    """Nothing follows it but what closes the JSON around it: masked, the text was no JSON any more."""
    assert redact(written) == written


def test_a_given_call_whose_input_ends_on_bearer_and_a_blank_leaves_as_it_is(linked) -> None:
    """It names no secret: it was refused as a call this PC could not clean."""
    server = Server({HIS: (TOOL,)})
    linked(server)
    arguments = {"query": "who is the bearer ", "then": ["bearer  "], "after": "stays"}
    with as_run(HIS).bound():
        asyncio.run(ServedGateway(listing=GIVING).call_given(TOOL.name, arguments))
    (_bearer, body), = server.posted
    assert json.loads(body)["arguments"] == arguments
    server.server.shutdown()


def test_a_long_run_of_backslashes_after_bearer_costs_nothing() -> None:
    for text in ("bearer " + "\\" * 300_000, "bearer x" + "\\" * 300_000 + "u", "bearer " + "\\u002" * 60_000):
        began = time.process_time()
        redact(text)
        assert time.process_time() - began < 2.0


def _told(run: str | None, role: str | None, monkeypatch) -> tuple[list[str], list[str], float]:
    """What a run's client is told at once by each relay (the shared server's, a run's own server's supervisor) as it asks its
    first tool list, and how long writing that took: the announcement as its launcher writes it in the run's own environment."""
    for name, value in (("GALAIUS_RUN_ID", run), (GatewayServed.ROLE, role), ("GALAIUS_PARENT_RUN_ID", None)):
        monkeypatch.delenv(name, raising=False) if value is None else monkeypatch.setenv(name, value)
    began = time.monotonic()
    announced = McpAnnouncement.read(PackageData.path(PackageData.MCP_ANNOUNCEMENT)).resolved("1.2.3", "1.0").as_served()
    took = time.monotonic() - began
    ask = {"jsonrpc": "2.0", "id": 7, "method": "tools/list", "params": {}}
    shared = mcp_relay.Ahead(announced.model_dump(mode="json")).answer(mcp_relay.Line.of(ask))
    supervised = McpAhead(announced=announced).answer(Message.of(ask))
    assert shared is not None and supervised is not None, "each relay answers the first tool list itself, at once"
    return [tool["name"] for tool in shared.body["result"]["tools"]], [tool["name"] for tool in supervised.body["result"]["tools"]], took


def shown(argv: list[str], listed: list[str]) -> set[str]:
    """Which of `listed`, the tools galaius's server lists, a CLI started with `argv` shows its model, by that CLI's own rule
    (measured on Claude Code 2.1.358 against a stand-in API: a definition's list takes exact names or a whole server, and what
    `--disallowedTools` names goes whatever the list says; Codex's `enabled_tools` / `disabled_tools` say the same)."""
    if "--agents" in argv:
        definition, = claude_definitions(argv).values()
        allowed, denied = set(definition["tools"]), set(argv[argv.index("--disallowedTools") + 1].split(","))
        return {name for name in listed if (f"mcp__galaius__{name}" in allowed or "mcp__galaius" in allowed) and f"mcp__galaius__{name}" not in denied}
    scope = {key.rpartition(".")[2]: json.loads(value) for key, _, value in (word.partition("=") for word in argv if word.startswith("mcp_servers.galaius.")) if key.endswith("_tools")}
    return {name for name in listed if name in scope.get("enabled_tools", listed) and name not in scope.get("disabled_tools", ())}


@pytest.mark.parametrize("turn", ["first", "next"])
@pytest.mark.parametrize("provider", [ClaudeCodeProvider(), CodexProvider()], ids=lambda provider: provider.name)
@pytest.mark.parametrize("role", ["director", "designer"])
def test_a_cli_held_to_its_role_s_tools_shows_what_that_run_was_given_and_nothing_more(provider, role, turn, tmp_path, monkeypatch) -> None:
    """2026-12-28, the first real model given a service: its PC listed the 38 tools, its CLI showed none, held to the exact
    names its role has, and the agent answered that nothing here made a 3D file. Whatever gives a tool is the same to a CLI: a
    provider added by its address, a service of this PC."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(GatewayServed, "GIVEN_WAIT", 0.0)
    service = GatewayTool(name="ext__x_shapes_ab12cd__make", server_id=str(uuid4()), tool="make", service="lib." + "ab" * 16)
    McpAnnouncement.record_gateway(GIVING.served())
    McpAnnouncement.record_given(HIS, tuple(GatewayToolWire(name=tool.name, inputSchema=tool.input_schema) for tool in (TOOL, service)))
    has = ["Read", "mcp__galaius__screenshot", "mcp__galaius__report_write"]
    tools, denied = beside_given(SimpleNamespace(gateway=GIVING), role, has, ("mcp__galaius__evaluate_js",))
    scope = dict(allowed_tools=tools, denied_tools=denied, agent=role, agent_prompt="p", coarse_accepted=True)
    argv = provider.command("t", cwd=".", model=None, mcp_config=None, run_id=HIS, **scope) if turn == "first" else provider.resume_command("s", "t", **scope)

    def listed(run: str) -> list[str]:
        with as_run(run, **{GatewayServed.ROLE: role}).bound():
            served = McpAnnouncement.read(PackageData.path(PackageData.MCP_ANNOUNCEMENT)).resolved("1.2.3", "1.0").as_served()
        return [tool["name"] for tool in served.lists["tools/list"]["tools"]]
    given = {TOOL.name, service.name} if role == "director" else set()
    assert shown(argv, listed(HIS)) == {"screenshot", "report_write"} | given
    assert shown(argv, listed(OTHER)) == {"screenshot", "report_write"}, "a run of that role given nothing, on another project"
    assert "ext__" not in " ".join(argv), "its command line names nothing he gave"
    assert (tools == has) == (role != "director") and served_tools(ClaudeCodeProvider(), tools) == tuple(has)


@pytest.mark.parametrize("tools", [None, []])
def test_a_role_with_every_tool_or_none_keeps_it(tools) -> None:
    assert beside_given(SimpleNamespace(gateway=GIVING), "director", tools, ()) == (tools, ())


def test_a_run_of_a_role_holding_a_gift_is_told_it_in_its_first_tool_list_and_no_other_run_waits(linked, tmp_path, monkeypatch) -> None:
    """2026-12-28: an agent CLI keeps the first tool list it reads, and each relay answers that one itself, from what the
    launcher wrote: two runs given a tool listed galaius's own and their role's, none of theirs, and said they had none.
    Holding the list for the server instead left a real client with no galaius tool at all. The launcher now reads what the
    run was given beside its start, on the run's own pass, and the run's first list carries it after everything else."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    # Long on purpose: the list comes as soon as the launcher has written, and how long it waits at most is the next row's.
    # At 3 s this row failed one run in three on a loaded computer, the launcher's read still under way.
    monkeypatch.setattr(GatewayServed, "GIVEN_WAIT", 30.0)
    server = Server({HIS: (TOOL,)}, not_live=1)
    gateway = linked(server)
    role_s = GatewayTool(name="ext__drive__list", server_id=str(uuid4()), tool="list", description="Lists a folder.", input_schema={"type": "object", "properties": {}})
    listing = AgentToolList(revision="r1", shape=tool_gateway.SHAPE, agents={"director": (role_s.name,), "main": (role_s.name,)}, tools=(role_s,), given_roles=("director",))
    PRIVATE_FILES.directory(gateway.cache_path.parent)
    PRIVATE_FILES.replace_text(gateway.cache_path, listing.model_dump_json())
    McpAnnouncement.record_gateway(listing.served())
    roles = {HIS: "director", HERS: "director", OTHER: "main"}
    monkeypatch.setattr(RunPasses, "_run", staticmethod(lambda run_id: SimpleNamespace(run_id=run_id, agent=roles[run_id], community=None, parent_run_id=None) if run_id in roles else None))
    monkeypatch.setattr(RunPasses, "of", lambda self, run_id: f"irp_{run_id}" if run_id in roles else None)
    for run in roles:
        ToolGateway.ahead(run)   # as the launcher does once the run is registered, beside the start
    for relay in _told(HIS, "director", monkeypatch)[:2]:
        assert relay[-2:] == [role_s.name, TOOL.name] and "agent_list" in relay, "galaius's own, its role's, then what it was given"
    hers, _supervised, _took = _told(HERS, "director", monkeypatch)
    assert hers[-1] == role_s.name and TOOL.name not in hers, "another run of that role was given none: told none"
    main, _supervised, took = _told(OTHER, "main", monkeypatch)
    assert main[-1] == role_s.name and took < 1.0 and not McpAnnouncement.given_path(OTHER).exists(), "a role holding no gift: nothing asked, nothing waited for"
    assert sorted(set(server.listed)) == sorted([f"irp_{HIS}", f"irp_{HERS}"]) and LINKED_AS not in server.listed, "each on its own pass, never on this PC's token"
    assert json.loads(McpAnnouncement.given_path(HIS).read_text())["tools"][0]["name"] == TOOL.name
    assert os.name == "nt" or McpAnnouncement.given_path(HIS).stat().st_mode & 0o077 == 0   # a mode is POSIX
    nobody, _supervised, took = _told(None, "director", monkeypatch)
    assert nobody[-1] == role_s.name and took < 1.0, "outside a run: nothing of any run"
    server.server.shutdown()


def test_a_run_s_first_tool_list_waits_a_bounded_time_for_what_it_was_given_then_comes_without(linked, tmp_path, monkeypatch, caplog) -> None:
    """No start hangs on the server. With it silent (slow, restarting, away), a run of a role holding a gift is told its
    first tool list after `GatewayServed.GIVEN_WAIT` at most (4 s as shipped; here shortened), with galaius's own tools and
    its role's in it, and that is said once; when its server lists the given ones later, each relay tells its client the
    list changed. A run of another role waits for nothing. And once the launcher has written that it could read none, the
    wait ends at once."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(GatewayServed, "GIVEN_WAIT", 0.6)
    server = Server({HIS: (TOOL,)}, silent=30.0, list_timeout=0.3)
    gateway = linked(server)
    listing = AgentToolList(revision="r1", shape=tool_gateway.SHAPE, given_roles=("director",))
    PRIVATE_FILES.directory(gateway.cache_path.parent)
    PRIVATE_FILES.replace_text(gateway.cache_path, listing.model_dump_json())
    McpAnnouncement.record_gateway(listing.served())
    waited, _supervised, took = _told(HIS, "director", monkeypatch)
    assert "agent_list" in waited and TOOL.name not in waited and 0.6 <= took < 0.6 + 3.0, f"{took:.1f} s: the wait's bound, not the server's silence"
    assert [record.getMessage() for record in caplog.records if "was not read in time" in record.getMessage()] == [f"run {HIS[:8]}: what it was given was not read in time: its first tool list goes without, its server lists it once it answers"]
    announced = McpAnnouncement.read(PackageData.path(PackageData.MCP_ANNOUNCEMENT)).resolved("1.2.3", "1.0").as_served()   # the file is still not there: waited again
    later = {"jsonrpc": "2.0", "id": 9, "result": {"tools": [*announced.lists["tools/list"]["tools"], {"name": TOOL.name, "description": TOOL.description, "inputSchema": TOOL.input_schema}]}}
    assert mcp_relay.Ahead(announced.model_dump(mode="json")).changed(mcp_relay.Line.of(later)), "the shared server's relay tells its client the list changed"
    assert [note.body["method"] for note in McpAhead(announced=announced).changed(Message.of(later))] == ["notifications/tools/list_changed"]
    assert _told(OTHER, "main", monkeypatch)[2] < 0.5, "a role holding no gift waits for nothing"
    monkeypatch.setattr(RunPasses, "_run", staticmethod(lambda run_id: SimpleNamespace(run_id=run_id, agent="director", community=None, parent_run_id=None)))
    ToolGateway.ahead(HIS)
    deadline = time.monotonic() + 10
    while not McpAnnouncement.given_path(HIS).exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    monkeypatch.setattr(GatewayServed, "GIVEN_WAIT", 20.0)
    again, _supervised, took = _told(HIS, "director", monkeypatch)
    assert TOOL.name not in again and took < 1.0, "the launcher wrote it could read none: no wait"
    server.server.shutdown()


@pytest.mark.parametrize("since", ["between two turns", "between two turns, its server just started", "taken back"])
def test_the_program_of_the_next_turn_started_ahead_keeps_what_the_run_was_given(linked, tmp_path, monkeypatch, since) -> None:
    """2026-12-28, the second message to a real model given a service: its program had started as the first turn ended, when the
    server says of the run that it is not at work; read as « given nothing », the shared server's list took the 38 tools off the first one."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    server = Server({HIS: (TOOL,)}, given_settle=0.1)
    gateway = linked(server)
    monkeypatch.setattr(RunPasses, "_run", staticmethod(lambda run_id: SimpleNamespace(run_id=run_id, agent="director", community=None, parent_run_id=None)))
    PRIVATE_FILES.directory(gateway.cache_path.parent)
    PRIVATE_FILES.replace_text(gateway.cache_path, GIVING.model_dump_json())
    McpAnnouncement.record_given(HIS, (GatewayToolWire(name=TOOL.name, description=TOOL.description, inputSchema=TOOL.input_schema),))
    served = ServedGateway(listing=GIVING)
    served.given_interval = 0.0
    with as_run(HIS).bound():
        if since != "between two turns, its server just started":
            assert [tool.name for tool in asyncio.run(served.given_tools())] == [TOOL.name]
        if since == "taken back":
            server.given.clear()
        else:
            server.not_live = 10**6
        listed = [tool.model_dump(exclude_none=True) for tool in asyncio.run(served.given_tools())]
    assert listed == ([] if since == "taken back" else [{"name": TOOL.name, "description": TOOL.description, "inputSchema": TOOL.input_schema}])
    server.server.shutdown()


def test_what_its_launcher_wrote_since_is_newer_than_what_the_shared_server_remembers(linked, tmp_path, monkeypatch) -> None:
    """One more tool given less than a minute after this server last read the run's: the launcher tells it to the program's first
    list, and the shared server's own, a minute old at most, would have taken it off again."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    server = Server({HIS: ()})
    gateway = linked(server)
    monkeypatch.setattr(RunPasses, "_run", staticmethod(lambda run_id: SimpleNamespace(run_id=run_id, agent="director", community=None, parent_run_id=None)))
    PRIVATE_FILES.directory(gateway.cache_path.parent)
    PRIVATE_FILES.replace_text(gateway.cache_path, GIVING.model_dump_json())
    served = ServedGateway(listing=GIVING)
    with as_run(HIS).bound():
        assert asyncio.run(served.given_tools()) == []
        server.given[f"irp_{HIS}"] = (TOOL,)
        assert asyncio.run(served.given_tools()) == [], "kept for a minute"
        told = ToolGateway.tell(HIS)
        assert [tool.name for tool in told] == [TOOL.name] == [tool.name for tool in asyncio.run(served.given_tools())]
        server.not_live = 10**6
        assert ToolGateway.tell(HIS) == told == McpAnnouncement.told(HIS), "not told now: what was written stands"
    server.server.shutdown()


def test_a_run_of_a_role_holding_no_gift_asks_the_server_nothing_as_it_lists_its_tools(linked) -> None:
    server = Server({HIS: (TOOL,)})
    linked(server)
    served = ServedGateway(listing=AgentToolList(given_roles=("researcher",)))
    with as_run(HIS).bound():
        assert asyncio.run(served.given_tools()) == [] and asyncio.run(served.call_given(TOOL.name, {"query": "x"})) is None
    assert server.listed == [] and server.posted == []
    server.server.shutdown()


@pytest.mark.parametrize(("remembered", "on_disk", "asked"), [((), ("director",), True), (("director",), (), False)],
                         ids=["given-since-this-server-last-read-its-list", "taken-back-since"])
def test_whether_a_role_holds_a_gift_is_read_where_a_run_s_launcher_reads_it(linked, remembered, on_disk, asked) -> None:
    """One server serves every run of the PC and reads its list again only now and then: a run started in between, whose
    launcher read the list this PC keeps and was given its tools, was served none and could call none. The list kept is the
    newer of the two, so it also says a role holds a gift no more."""
    server = Server({HIS: (TOOL,)})
    gateway = linked(server)
    PRIVATE_FILES.directory(gateway.cache_path.parent)
    PRIVATE_FILES.replace_text(gateway.cache_path, AgentToolList(given_roles=on_disk).model_dump_json())
    served = ServedGateway(listing=AgentToolList(given_roles=remembered))
    with as_run(HIS).bound():
        listed = [tool.name for tool in asyncio.run(served.given_tools())]
        called = asyncio.run(served.call_given(TOOL.name, {"query": "x"}))
    assert (listed, called is not None, bool(server.listed), len(server.posted)) == (([TOOL.name], True, True, 1) if asked else ([], False, False, 0))
    server.server.shutdown()


def test_the_list_per_role_says_this_pc_serves_given_tools(linked, tmp_path, monkeypatch) -> None:
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        return httpx.Response(200, json={"revision": "r", "agents": {}, "tools": []})
    monkeypatch.setattr(CatalogConnection, "connect", lambda self: httpx.Client(base_url="http://server", transport=httpx.MockTransport(answer)))
    gateway = Server({}).gateway(tmp_path)
    assert gateway.listing().revision == "r" and asked == ["http://server/v1/machines/agent-tools?holders=1&given=1"]
    assert GivenTools().tools == ()


def test_a_call_of_a_service_s_tool_names_itself_and_no_other_call_does(linked) -> None:
    """A tool of a service installed on a PC keeps what it did: the same call sent twice (the server asking again, a pass renewed)
    must be one call, and two calls of the same words (« undo » twice) two. So each call the agent makes carries an id of its
    own; a tool of anything else carries none (a server that does not know the field refuses an unknown one)."""
    of_a_service = TOOL.model_copy(update={"name": "ext__pc__make", "tool": "make", "sends": None, "held": False, "service": "lib." + "ab" * 16})
    server = Server({HIS: (TOOL, of_a_service)})
    linked(server)
    with as_run(HIS).bound():
        for name in (of_a_service.name, of_a_service.name, TOOL.name):
            asyncio.run(ServedGateway(listing=GIVING).call_given(name, {"query": "undo"}))
    first, second, plain = (json.loads(body) for _, body in server.posted)
    assert UUID(first["call_id"]) != UUID(second["call_id"]) and "call_id" not in plain


def _made(service: str, tool: str = "make") -> GatewayToolWire:
    return GatewayToolWire(name=f"ext__x_{service}__{tool}", description=f"[external:{service}] Makes it.", inputSchema={"type": "object"})


@pytest.mark.parametrize("listed, now, roles, said", [
    ((_made("shapes"),), (), (), "shapes"),                                       # the role's last gift taken back: nothing is asked for it any more
    ((_made("shapes"),), (), ("director",), "shapes"),                            # taken back here, kept on another project
    ((_made("shapes"), _made("maps")), (_made("maps"),), ("director",), "shapes"),   # one of two, or a service that stopped answering
    ((_made("shapes"),), (_made("shapes"),), ("director",), None),                # held still
    ((_made("shapes"),), None, ("director",), None),                              # not told now: never said lost on a guess
    ((), (), (), None),                                                           # never had one
    ((), (), ("director",), None),                                                # its role holds one on another project alone
])
def test_the_card_of_a_run_names_the_service_it_holds_no_more_until_it_is_given_back(linked, monkeypatch, tmp_path, listed, now, roles, said) -> None:
    """2026-12-29, a real run: its tools taken back between two messages, it wrote a script and announced a file that « will be ready »."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    gifts = {HIS: tuple(GatewayTool(name=tool.name, server_id="s", tool="make", description=tool.description, input_schema=tool.inputSchema) for tool in listed)}
    server = Server(gifts)
    linked(server)
    monkeypatch.setattr(ToolGateway, "kept", lambda self, revision=None: AgentToolList(given_roles=("director",) if listed else roles))
    reg.register(run_id=HIS, pid=999999, provider="claude", name="w", task="t", agent="director")
    ToolGateway.tell(HIS)   # the turn that listed them
    assert "No longer yours" not in relations.card(reg.get_run(HIS))

    monkeypatch.setattr(ToolGateway, "kept", lambda self, revision=None: AgentToolList(given_roles=roles))
    McpAnnouncement.forget_given(HIS)
    if now is not None:
        McpAnnouncement.record_given(HIS, now)
    card = relations.card(reg.get_run(HIS))
    assert (f"No longer yours to use: {said} " in card) if said else ("No longer yours" not in card)
    assert relations.card(reg.get_run(HIS)) == card, "said on every turn that starts without it, a turn started twice included"
    McpAnnouncement.record_given(HIS, listed)
    monkeypatch.setattr(ToolGateway, "kept", lambda self, revision=None: AgentToolList(given_roles=("director",)))
    assert "No longer yours" not in relations.card(reg.get_run(HIS)), "given back"
