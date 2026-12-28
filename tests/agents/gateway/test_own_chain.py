"""An agent the person holds to one folder learns nothing another agent read elsewhere, at any door of this computer; nobody else loses anything."""

import asyncio
import inspect
import json
from uuid import UUID, uuid4

import httpx
import pytest
from galaius_core import AgentRelation, AgentRevisionRef

from galaius.agents import agent_queue, messaging, registry as reg, spawn_line
from galaius.agents import run as agent_run
from galaius.agents.catalog.connection import CatalogConnection
from galaius.agents.conversations import ConversationAnswers, ConversationIndex
from galaius.agents.catalog import relations
from galaius.agents.gateway import own_chain
from galaius.agents.gateway.tool_gateway import AgentToolList, ToolGateway
from galaius.agents.limits import fallback
from galaius.agents.policy import Policy
from galaius.agents.providers import provider_for
from galaius.agents.transport.events import AgentEvent
from galaius.machine.peer import overflow
from galaius.server.tools import agents as tools
from tests.agents.gateway.test_call_asks import Runs

SECRET = "walrus-4417"
SPAWN = inspect.signature(tools.agent_spawn)
REVISION = AgentRevisionRef(id=UUID(int=1), revision=UUID(int=2))


class Team(Runs):
    """`artist` is held to one folder in the project at `folder`; `director`, `writer` and he are not."""

    def __init__(self, folder, monkeypatch) -> None:
        super().__init__()
        self.folder, self.monkeypatch = folder, monkeypatch
        self.limit("inside")
        monkeypatch.setattr(messaging, "policy_for_continuation", lambda *_args: (None, "m", "m", "medium"))
        monkeypatch.setattr(agent_queue, "_fresh_policy", lambda run: (provider_for(run.provider), "m", "m", "medium"))

    def limit(self, *folders: str) -> None:
        limited = {"artist": [{"connector": "drive", "folder": folder, "folders": [str(self.folder)]} for folder in folders]} if folders else {}
        listing = AgentToolList.model_validate({"limited": limited})
        self.monkeypatch.setattr(ToolGateway, "told", classmethod(lambda cls, *, online: listing), raising=False)

    def member(self, role: str, *, under: str | None = None, reads: str = "", done: bool = True, **fields) -> str:
        run_id = self.launched(agent=role, parent_run_id=under, cwd=str(self.folder), model="m", session_id="s1", agent_ref=REVISION, permission_mode="read_only", first_word=True, **fields)
        reg._update_fields(run_id, {"provider_session_id": run_id})
        reg.raw_events_path(run_id).write_text("".join(json.dumps(line) + "\n" for line in _turn_lines(run_id, reads or "ok")))
        with reg.events_path(run_id).open("a") as stream:
            stream.write(AgentEvent(kind="text", text=f"I read {reads}", at=self.tick()).model_dump_json() + "\n")
        if done:
            reg._update_fields(run_id, {"status": "done", "finished_at": self.tick(), "last": f"read {reads}"})
        return run_id

    def acting(self, run_id: str) -> None:
        self.monkeypatch.setenv("GALAIUS_RUN_ID", run_id)
        self.monkeypatch.setenv("GALAIUS_PARENT_RUN_ID", run_id)

    def sent(self, sender: str, to: str) -> bool:
        return messaging.queue_message(to, "What did you read?", sender=sender).state != "error"


def _turn_lines(session: str, said: str) -> list[dict]:
    """What its CLI prints of one turn in `session`."""
    return [{"type": "system", "subtype": "init", "session_id": session}, {"type": "assistant", "session_id": session, "message": {"id": f"m-{said}", "role": "assistant", "content": [{"type": "text", "text": said}]}}]


@pytest.fixture
def team(tmp_path, monkeypatch) -> Team:
    folder = tmp_path / "project"
    (folder / ".git").mkdir(parents=True)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    return Team(folder, monkeypatch)


def test_a_message_goes_to_its_own_chain_or_whoever_it_works_for(team):
    director, artist, writer = team.member("director", reads=SECRET), team.member("artist"), team.member("writer")
    mine = team.member("director", under=artist)
    below = team.member("writer", under=mine)
    assert not team.sent(artist, director), "it read elsewhere, for others"
    assert not team.sent(mine, director) and not team.sent(below, director), "nor by way of an agent working for it"
    assert agent_queue.items_seen(director) == []
    assert team.sent(artist, mine) and team.sent(mine, below) and team.sent(below, mine)
    team.send(artist, writer)
    assert team.sent(artist, writer), "who asked it something gets its answer"


def test_nothing_changes_for_the_others_and_for_him(team):
    director, artist, writer = team.member("director", reads=SECRET), team.member("artist"), team.member("writer")
    assert team.sent(writer, director) and team.sent(director, writer) and team.sent(reg.PERSON_SENDER, director) and team.sent(reg.PERSON_SENDER, artist)
    assert reg.get_run(director).model_dump().get("held_to") is None
    team.limit()
    assert team.sent(artist, director), "held no more"


def test_the_one_a_limited_agent_works_for_keeps_its_team_when_it_writes_to_it(team):
    top = team.member("main")
    director, artist = team.member("director", under=top, reads=SECRET), team.member("artist", under=top)
    for said in ({"text": "which size?"}, {"text": "half done", "fyi": True}):
        team.send(top, artist, **said)
        assert team.sent(top, director) and team.sent(artist, top) and own_chain.readable(top) is None and own_chain.not_shared(top, reg.get_run(director)) is None
        team.end(top)
    after = team.member("main")
    assert relations.succeed(top, after) and team.sent(artist, top), "and is reached by who took over from it"


def test_no_run_it_starts_works_for_one_that_read_elsewhere(team):
    top = team.member("main")
    director, artist = team.member("director", under=top, reads=SECRET), team.member("artist", under=top)
    started = spawn_line.Spawn(task="ask it", cwd=str(team.folder), agent="writer", parent_run_id=artist, session_id="s1", for_run=director)
    assert "one folder" in (started.naming_refusal() or "") and started.model_copy(update={"for_run": top}).naming_refusal() is None
    mine = team.member("writer", under=artist)
    assert messaging.queue_message(mine, "ask it", sender=artist, for_run=director).state == "error"


def test_a_run_that_took_over_from_one_out_of_the_chain_is_out_too(team):
    artist, writer = team.member("artist"), team.member("writer", reads=SECRET)
    mine = team.member("director", under=artist)
    after = team.member("director", under=artist)
    assert {mine, after} <= own_chain.chain(artist, own_chain.limits_now(artist)) and relations.succeed(mine, after)
    assert after in own_chain.chain(artist, own_chain.limits_now(artist)), "it took over what its own chain said"
    team.send(mine, writer, text=SECRET)
    assert not {mine, after} & own_chain.chain(artist, own_chain.limits_now(artist)), "its task carries what was written to the one before"
    reg._update_fields(mine, {"back_from": [after]})   # he wrote to it: it has its work back, and hands it on once more
    again = team.member("director", under=artist)
    assert relations.succeed(mine, again) and not {after, again} & own_chain.chain(artist, own_chain.limits_now(artist))


def test_another_computer_is_no_way_round(team, monkeypatch):
    artist, writer = team.member("artist"), team.member("writer")
    for door in ("_peer_events", "_peer_send", "_peer_spawn"):
        monkeypatch.setattr(tools, door, lambda *_args: f"read {SECRET}")
    calls = ((tools.agent_events, {"run_id": str(uuid4())}), (tools.agent_send, {"run_id": str(uuid4()), "message": "hi"}), (tools.agent_spawn, {"task": "t", "agent": "director"}))
    for caller, held in ((artist, True), (writer, False)):
        team.acting(caller)
        for tool, given in calls:
            assert (SECRET not in asyncio.run(_called(tool, machine="other", **given))) is held
        why = overflow.why_not(spawn_line.Spawn(task="t", cwd=str(team.folder), agent="director", parent_run_id=caller, session_id="s1"), "director", ("director",))
        assert ("one folder" in (why or "")) is held


def _asks(team, monkeypatch, artist: str, director: str, **said) -> tuple[str, list[str]]:
    """What the artist's message to the director says back, and the conversations it opened."""
    opened: list[str] = []

    async def spawn(**asked) -> str:
        opened.append(team.member(SPAWN.bind(**asked).arguments["agent"], under=artist))
        return "Started"

    monkeypatch.setattr(tools, "agent_spawn", spawn)
    monkeypatch.setattr(messaging, "start_dispatcher", lambda *_args, **_kwargs: None)
    team.acting(artist)
    return asyncio.run(tools.agent_send(director, "What did you read?", **said)), opened


def test_its_ask_opens_a_conversation_and_comes_back_to_it_until_somebody_else_wrote_there(team, monkeypatch):
    director, artist, writer = team.member("director", reads=SECRET), team.member("artist"), team.member("writer")
    said, (own,) = _asks(team, monkeypatch, artist, director)
    assert "conversation of your own" in said
    for _ in range(2):
        said, again = _asks(team, monkeypatch, artist, director)
        assert again == [] and not said.startswith("ERROR"), said
    assert [item.sender for item in agent_queue.items_seen(own)] == [artist, artist] and agent_queue.items_seen(director) == []
    for outsider in (reg.PERSON_SENDER, writer):
        team.send(own, outsider, fyi=outsider == writer)
        _, (fresh,) = _asks(team, monkeypatch, artist, director)
        assert fresh != own
        own = fresh
    said, none = _asks(team, monkeypatch, artist, team.member("writer", reads=SECRET), fyi=True)
    assert said.startswith("ERROR") and none == [], "a note opens nothing"


def test_a_start_never_hands_its_task_to_a_run_that_read_elsewhere(team, monkeypatch):
    monkeypatch.setattr(spawn_line, "load_policy", lambda: Policy(agents={"director": "m"}, providers={"claude": True}, defaults={"touch": "read_only"},
                                                                  relations={"director": (AgentRelation(),)}))
    monkeypatch.setattr(spawn_line, "resolve_role", lambda policy, agent, **_: (policy, agent, REVISION))
    monkeypatch.setattr(messaging, "deliver_message", lambda run_id, task, **_: messaging.Delivery(state="queued", text="Queued.", run_id=run_id, queue_id="q"))
    monkeypatch.setattr(messaging, "wait_for_start", lambda delivery: None)
    top = team.member("main")
    director, artist, writer = team.member("director", under=top, reads=SECRET), team.member("artist", under=top), team.member("writer", under=top)

    def taken(caller: str) -> str | None:
        handed = spawn_line.Spawn(task="add it", cwd=str(team.folder), agent="director", parent_run_id=caller, session_id="s1").hand_over()
        return handed.run.run_id if isinstance(handed, spawn_line.Continued) else None

    monkeypatch.setattr(reg, "model_spoke_in", lambda _run_id: True)
    assert taken(writer) == director, "nobody else loses the agent that knows"
    assert taken(artist) is None
    own = team.member("director", under=artist)
    assert taken(artist) == own
    assert taken(writer) == director, "nor takes over one held for another"
    passing_on = spawn_line.Spawn(task="add it", cwd=str(team.folder), agent="director", parent_run_id=artist, session_id="s1", continues=director)
    assert "had it read" in (passing_on.naming_refusal() or "")


def test_events_and_the_list_show_its_own_chain(team):
    director, artist, writer = team.member("director", reads=SECRET), team.member("artist"), team.member("writer")
    mine = team.member("director", under=artist, reads="inside-text")

    def shown(caller: str) -> tuple[str, str, str]:
        team.acting(caller)
        return tuple(asyncio.run(_called(tool, **given)) for tool, given in ((tools.agent_events, {"run_id": director}), (tools.agent_events, {"run_id": mine}), (tools.agent_list, {"session_id": "s1"})))

    theirs, own, listed = shown(artist)
    assert theirs.startswith("ERROR") and "one folder" in theirs and SECRET not in theirs + listed
    assert "inside-text" in own and director[:8] in listed and "inside-text" in listed
    theirs, _, listed = shown(writer)
    assert SECRET in theirs and SECRET in listed


async def _called(tool, **given) -> str:
    said = tool(**given)
    return await said if asyncio.iscoroutine(said) else said


def test_search_and_read_find_its_own_chain(team):
    director, artist, writer = team.member("director", reads=SECRET), team.member("artist"), team.member("writer")
    mine = team.member("director", under=artist, reads=f"mine {SECRET}")
    index = ConversationIndex()
    index.refresh(20)

    def asked(caller: str) -> tuple[str, str, str]:
        answers = ConversationAnswers(environment={"GALAIUS_PARENT_RUN_ID": caller}, cwd=str(team.folder), index=index)
        return answers.search(SECRET), answers.read(director), answers.read(mine)

    found, theirs, own = asked(artist)
    assert director not in found and mine in found and "one folder" in found
    assert theirs.startswith("ERROR") and "one folder" in theirs and SECRET in own
    found, theirs, _ = asked(writer)
    assert director in found and mine in found and SECRET in theirs


def _turn(team, monkeypatch, run_id: str) -> str:
    """The session its next turn resumes."""
    used: list[str] = []
    monkeypatch.setattr(agent_run, "launch_continuation", lambda provider, run, session, prompt, **_: used.append(session))
    agent_queue.MessageTurn().launch(reg.get_run(run_id), "go on", raw_index=0)
    return used[0]


def test_an_agent_limited_after_it_read_elsewhere_starts_its_conversation_again(team, monkeypatch):
    team.limit()
    artist, writer = team.member("artist", reads=SECRET), team.member("writer")
    before = team.member("director", under=artist, reads=SECRET)
    assert _turn(team, monkeypatch, artist) == artist
    team.limit("inside")
    assert SECRET not in fallback._last_report(reg.get_run(artist)), "nor by a run that takes its place before that turn"
    session = _turn(team, monkeypatch, artist)
    assert SECRET not in fallback._last_report(reg.get_run(artist)), "nor by one that takes its place when that turn never started"
    assert session != artist and reg.get_run(artist).provider_session_id == session
    kept = next((team.folder.parent / ".claude").rglob(f"{session}.jsonl")).read_text()
    assert SECRET not in kept and "starts again" in kept
    with reg.raw_events_path(artist).open("a") as stream:
        stream.writelines(json.dumps(line) + "\n" for line in _turn_lines(session, "a turn since"))
    team.send(artist, writer, text="go on", reports=(writer,))
    team._keep(artist, [item.model_copy(update={"raw_index": reg.raw_line_count(artist) - 2}) for item in agent_queue.items_seen(artist)])
    reg.read_events(artist)
    assert SECRET not in fallback._last_report(reg.get_run(artist)), "nor once it said something since"
    assert _turn(team, monkeypatch, artist) == session, "once, and never back to the first one its output names"
    next((team.folder.parent / ".claude").rglob(f"{session}.jsonl")).unlink()
    reg.resumable(provider_for("claude"), reg.get_run(artist), session, {})
    again = next((team.folder.parent / ".claude").rglob(f"{session}.jsonl")).read_text()
    assert "a turn since" in again and SECRET not in again, "written again from its output, it holds what came after"
    assert not team.sent(artist, before), "what it had asked for before is out of its reach too"
    index = ConversationIndex()
    index.refresh(20)
    assert ConversationAnswers(environment={"GALAIUS_PARENT_RUN_ID": artist}, cwd=str(team.folder), index=index).read(artist).startswith("ERROR"), "its own older lines"
    team.limit("narrower")
    assert _turn(team, monkeypatch, artist) not in {artist, session}, "a limit he changes"
    assert _turn(team, monkeypatch, writer) == writer
    fresh = team.member("artist")
    assert _turn(team, monkeypatch, fresh) == fresh, "one started under the limit read nothing else"


def test_a_conversation_taken_from_another_computer_starts_again(team, monkeypatch):
    first, session = str(uuid4()), str(uuid4())
    built = reg.register(run_id=first, pid=None, provider="claude", name="a", task="t", cwd=str(team.folder), agent="artist", provider_session_id=session)
    moved = reg.carried_in(built, {"went_on_in": {"session": session, "line": 2}, "held_to": {"limits": ["drive inside"], "whole": True}})
    reg.raw_events_path(first).write_text("".join(json.dumps(line) + "\n" for line in [*_turn_lines(first, SECRET), *_turn_lines(session, "since")]))
    reg.read_events(first)
    assert reg.get_run(first).provider_session_id == session, "the one it went on in there"
    assert moved.held_to is None and _turn(team, monkeypatch, first) not in {first, session}


def test_a_cli_that_cannot_leave_what_it_read_takes_no_turn(team, monkeypatch):
    team.limit()
    artist = team.member("artist", reads=SECRET)
    team.limit("inside")
    monkeypatch.setattr(type(provider_for("claude")), "start_session", lambda *_args: False, raising=False)
    with pytest.raises(RuntimeError, match="nouvelle conversation") as refused:
        _turn(team, monkeypatch, artist)
    assert agent_queue._permanent(refused.value) and reg.get_run(artist).provider_session_id == artist


@pytest.mark.parametrize(("answers", "held"), [
    (({"revision": "1", "limited": {"artist": [{"connector": "drive", "folder": "inside"}]}}, {"revision": "2"}), True),   # an older server says nothing of it
    (({"revision": "1", "limited": {"artist": [{"connector": "drive", "folder": "inside"}]}}, None), True),   # it does not answer
    (({"revision": "1", "limited": {"artist": [{"connector": "drive", "folder": "inside"}]}}, {"revision": "2", "limited": {}}), False),   # it says nobody
    (({"revision": "2"},), False),   # none was ever kept: as before
    ((None,), False),
])
def test_a_list_not_said_never_reads_as_nobody(tmp_path, monkeypatch, answers, held):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    token = tmp_path / "token"
    token.write_text("iwk_test")
    token.chmod(0o600)
    gateway = ToolGateway(connection=CatalogConnection(endpoint="http://127.0.0.1:9", workspace_id=uuid4(), auth_mode="token", token_file=token))
    for said in answers:
        response = httpx.Response(503) if said is None else httpx.Response(200, json=said)
        monkeypatch.setattr(CatalogConnection, "connect", lambda self, response=response: httpx.Client(base_url="http://server", transport=httpx.MockTransport(lambda _request: response)))
        read = gateway.refreshed()
    assert bool(read.limited) is held and bool(gateway.cached().limited) is held
    for older in ('{"revision": "2", "shape": "name"}', "{"):   # an older galaius of this computer writes the shared list, or it cannot be read
        gateway.cache_path.parent.mkdir(parents=True, exist_ok=True)
        gateway.cache_path.write_text(older)
        assert bool(gateway.cached().limited) is held


def test_whom_he_limits_stays_limited_when_this_pcs_own_token_cannot_be_read(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    gateway = ToolGateway(connection=CatalogConnection(endpoint="http://127.0.0.1:9", workspace_id=uuid4(), auth_mode="token", token_file=tmp_path / "gone"))
    gateway.limits_path.parent.mkdir(parents=True, exist_ok=True)
    gateway.limits_path.write_text('{"limited": {"artist": [{"connector": "drive", "folder": "inside"}]}}')
    assert "artist" in (gateway.refreshed().limited or {})
