"""The directors of a project speak before the work starts, and read what was decided (`gateway/directors_thread.py`). Owner 2026-12-27:
« they're the ones who decide, with each director knowing what is happening, as if they were in a meeting, and for subjects they may be
responsible, they have their word to say »."""

import asyncio
import json
import uuid
from types import SimpleNamespace

import httpx
import pytest

from galaius.account.app_language import AppLanguage
from galaius.agents import messaging, spawn_line
from galaius.agents import registry as reg
from galaius.agents import run as run_module
from galaius.agents.catalog import relations
from galaius.agents.catalog.entries import AgentCatalog
from galaius.agents.gateway import directors_thread
from galaius.agents.gateway.directors_thread import Ask, AskRefused, DirectorsThread, Unreached
from galaius.agents.gateway.project_team import ProjectTeams
from galaius.agents.messaging import Asker
from galaius.agents.spawn_line import Spawn, SpawnLine, StartNew
from galaius.agents.turns import commands
from galaius.server.tools import agents as tool
from tests.agents.gateway.test_direction import _policy, _team
from tests.support import register_run

HEAD, OWNER = (str(uuid.UUID(int=n << 96)) for n in (1, 2))
PROJECT = str(uuid.UUID(int=7))
SENTENCE = "Refaire la page de prix"


class Server:
    """The thread as its server keeps it, for one project; `down`: no answer; `none`: a conversation in no project."""

    def __init__(self) -> None:
        self.asks: dict[str, dict] = {}
        self.calls: list[tuple[str, str, str, dict | None]] = []
        self.unread: list[str] = []
        self.down = self.none = self.shared = False
        self.starting = SimpleNamespace(agent=None)

    def sent(self, method: str, run_id: str, path: str = "", *, body: dict | None = None, proven: bool = True, **params) -> httpx.Response:
        self.calls.append((method, run_id, path, body))
        if self.down:
            raise Unreached("down")
        if method == "GET":
            role = (reg.get_run(run_id) or self.starting).agent
            assert params["role"] == role and params["conversation"] == HEAD, "a run the server does not know yet is told by its PC"
            asks = [] if self.none else [{key: value for key, value in ask.items() if key != "owner"} for ask in self.asks.values() if ask["owner"] == role]
            project = {"id": PROJECT, "name": "Shop", "may_write": not self.shared, "unread": self.unread, "older": 3 if self.unread else 0, "last": len(self.unread)}
            return httpx.Response(200, json={"projects": [] if self.none else [project], "asks": asks})
        if path == "/asks":
            if self.none:
                return httpx.Response(409, json={"code": "no_project"})
            if self.shared:
                return httpx.Response(403, json={"code": "read_only"})
            if "nobody" in body["concerned"]:
                return httpx.Response(422, json={"code": "no_such_agent", "detail": "no director here plays: nobody"})
            ask = self.asks.setdefault(body["id"], {"id": body["id"], "seq": len(self.asks) + 1, "sentence": body["sentence"], "project": PROJECT, "decided": False, "owner": body["owner"], "hard_to_undo": body.get("hard_to_undo"),
                                                    "concerned": [{"role": role, "name": role.capitalize(), "run": None, "spoke": False} for role in body["concerned"]]})
            return httpx.Response(201, json={"id": ask["id"], "seq": ask["seq"]})
        if path.endswith("/concerned"):
            held = self.asks[path.split("/")[2]]["concerned"]
            if not any(one["role"] == body["role"] for one in held):   # the main agent that asked adds one it had not named
                assert run_id == HEAD
                held.append({"role": body["role"], "name": body["role"].capitalize(), "run": None, "spoke": False})
            next(one for one in held if one["role"] == body["role"])["run"] = body["run"]
        return httpx.Response(204)

    @property
    def ask(self) -> dict:
        (ask,) = self.asks.values()
        return ask

    def speaks(self, *roles: str) -> None:
        for one in self.ask["concerned"]:
            one["spoke"] = one["spoke"] or one["role"] in roles


@pytest.fixture
def thread(monkeypatch):
    server, started = Server(), []
    monkeypatch.setattr(DirectorsThread, "sent", staticmethod(server.sent))
    for module in (spawn_line, commands, tool):
        monkeypatch.setattr(module, "load_policy", _policy)
    monkeypatch.setattr(ProjectTeams, "read", classmethod(lambda cls, run_id, project=None: cls()))
    monkeypatch.setattr(Spawn, "relation", lambda self: (self.agent, None if self.asker.role != "main" else object()))
    monkeypatch.delenv("GALAIUS_PARENT_RUN_ID", raising=False)

    def asked_apart(_line, spawn: Spawn) -> str:
        run = str(uuid.uuid4())
        started.append(spawn)
        register_run(run, agent=spawn.agent, parent_run_id=spawn.parent_run_id, task=spawn.task)
        return run
    monkeypatch.setattr(SpawnLine, "asked_apart", asked_apart)
    register_run(HEAD, agent="main")
    register_run(OWNER, agent="production-manager", parent_run_id=HEAD)

    def reach(by: str, role: str) -> str | None:
        return Spawn.reach(Asker(kind="run", run_id=by, role=reg.get_run(by).agent), None, None, agent=role)[1]
    main = Asker(kind="run", run_id=HEAD, role="main")
    given = lambda *concerns, ask=SENTENCE, role="production-manager", asker=main, **more: Ask.given(asker, _policy(), role, "The whole brief", ask, concerns, **more)  # noqa: E731
    return SimpleNamespace(server=server, started=started, reach=reach, given=given, main=main)



@pytest.mark.parametrize("hard_to_undo", [None, "money"])
def test_an_ask_that_concerns_one_director_starts_at_once(thread, hard_to_undo):
    ask, task = thread.given(hard_to_undo=hard_to_undo)
    assert task.startswith("The whole brief") and SENTENCE in task and "No other director" in task and "Start now" in task
    assert ask.gather(OWNER, thread.main) == {} and not thread.started
    assert thread.reach(OWNER, "backend-engineer") is None, "nobody else has a word to say: nothing to wait for"


def test_work_that_can_be_taken_back_starts_while_those_it_touches_are_asked(thread):
    """Main agent, 2026-12-28, on his « everything is slow »: work a director can start alone starts at once, the others' word joins it."""
    ask, task = thread.given("finance-director", "legal-director")
    assert "Start now" in task and "finance-director, legal-director" in task and "wait for none" in task and "You start nobody" not in task
    assert len(ask.gather(OWNER, thread.main)) == 2 and all("while the work starts" in spawn.task for spawn in thread.started)
    assert thread.reach(OWNER, "backend-engineer") is None and len(thread.started) == 2
    thread.given("marketing-director", ask="Une autre page")   # cut before anyone was asked
    assert thread.reach(OWNER, "backend-engineer") is None and thread.started[-1].agent == "marketing-director", "asked then, waited for by nothing"


@pytest.mark.parametrize(("language", "title"), [("fr", "Avis demandé : "), ("en", "Opinion asked: "), (None, "Opinion asked: ")])
def test_the_title_of_a_run_asked_its_word_is_in_his_language(thread, monkeypatch, tmp_path, language, title):
    """A list names a run by its task's first line: an English sentence stood on a French page (0.91.0)."""
    held = AppLanguage(path=tmp_path / "app-language")
    held.keep(language)
    monkeypatch.setattr(AppLanguage, "default", classmethod(lambda cls: held))
    thread.given("finance-director")[0].gather(OWNER, thread.main)
    assert thread.started[0].task.splitlines()[0] == title + SENTENCE


def test_those_it_touches_speak_before_the_owner_starts_anyone(thread, monkeypatch):
    ask, task = thread.given("finance-director", "legal-director", "production-manager", hard_to_undo="public")
    assert "cannot be taken back (public)" in task and "You start nobody before that" in task and "Start now" not in task
    assert "finance-director, legal-director" in task
    finance, legal = ask.gather(OWNER, thread.main).values()
    assert [(spawn.agent, spawn.parent_run_id, spawn.holder) for spawn in thread.started] == [("finance-director", OWNER, False), ("legal-director", OWNER, False)], "they report to it"
    assert SENTENCE in thread.started[0].task and "The whole brief" in thread.started[0].task and "start nobody" in thread.started[0].task
    assert ask.gather(OWNER, thread.main) == {} and len(thread.started) == 2, "asked once"
    thread.server.ask["decided"] = True
    refused = thread.reach(OWNER, "backend-engineer")
    assert "Finance-director" in refused and "Legal-director" in refused
    thread.server.speaks("finance-director")
    assert "Finance-director" not in (refused := thread.reach(OWNER, "backend-engineer")) and "Legal-director" in refused
    monkeypatch.setattr(directors_thread, "over", lambda run: run == legal)
    assert thread.reach(OWNER, "backend-engineer") is None, "it ended without a word: nothing waits for it"
    thread.server.ask["decided"] = False
    assert "say first what you decided" in thread.reach(OWNER, "backend-engineer")


def test_one_that_cannot_be_asked_holds_nothing_and_the_owner_is_told(thread, monkeypatch):
    """A failure there reached the agent that gave the work, its director already at work: it gave the same work to a second one."""
    told = []

    def broken(_line, spawn):
        raise IndexError("tuple index out of range")
    monkeypatch.setattr(SpawnLine, "asked_apart", broken)
    monkeypatch.setattr(messaging, "deliver_message", lambda run_id, said, **rest: told.append((run_id, said, rest["sender"])))
    ask, _task = thread.given("finance-director", hard_to_undo="money")
    assert ask.gather(OWNER, thread.main) == {}
    ((run, said, sender),) = told
    assert run == OWNER and "finance-director could not be asked" in said and "Decide without it" in said and sender == reg.SPAWN_LOST_SENDER
    assert "asked as you first start one of your people" in thread.given("legal-director", hard_to_undo="money", elsewhere=True)[1], "nobody asks them from here: it is not told to wait"
    thread.server.asks.popitem()
    assert "say first what you decided" in thread.reach(OWNER, "backend-engineer"), "nothing waits for a word that cannot come"


def test_who_is_asked_waits_for_its_place_like_any_start_and_starts_by_itself(monkeypatch):
    """Through the line itself, not a stand-in for it: a place that could start at once is handed to a waiter of its own, held by nothing."""
    held = []
    monkeypatch.setattr(SpawnLine, "_hold", lambda self, run_id, spawn, asker: held.append(run_id))
    monkeypatch.setattr(Spawn, "hand_over", lambda self, sender=None: StartNew())
    register_run(OWNER, agent="production-manager")
    line = SpawnLine.here()
    run = line.asked_apart(Spawn(task="your word", cwd=".", agent="finance-director", parent_run_id=OWNER, session_id="s1"))
    (place,) = [place for place in line._places_seen() if place.run_id == run]
    assert held == [run] and (place.state, place.said, place.holds) == ("waiting", "", ())


def test_one_nobody_asked_yet_is_asked_when_the_owner_first_starts_someone(thread):
    """The process that gave the work ended between the two: nothing waits for good."""
    thread.given("finance-director", hard_to_undo="deletion")
    assert "Finance-director" in thread.reach(OWNER, "backend-engineer")
    assert [(spawn.agent, spawn.parent_run_id, spawn.holder) for spawn in thread.started] == [("finance-director", OWNER, True)]
    assert "Finance-director" in thread.reach(OWNER, "backend-engineer") and len(thread.started) == 1


@pytest.mark.parametrize("case", ["another_ask_s_owner", "an_engineer", "the_main_agent", "server_down", "no_project", "its_own_successor"])
def test_nothing_else_is_held(thread, case):
    thread.given("finance-director", hard_to_undo="money")
    if case == "another_ask_s_owner":
        register_run(other := str(uuid.uuid4()), agent="marketing-director", parent_run_id=HEAD)
        assert thread.reach(other, "writer") is None
    elif case == "an_engineer":
        register_run(other := str(uuid.uuid4()), agent="backend-engineer", parent_run_id=OWNER)
        calls = len(thread.server.calls)
        thread.reach(other, "tester")
        assert len(thread.server.calls) == calls, "nothing is asked of the server for it"
    elif case == "the_main_agent":
        assert thread.reach(HEAD, "finance-director") is None
    elif case == "its_own_successor":
        assert thread.reach(OWNER, "production-manager") is None
    else:
        setattr(thread.server, "down" if case == "server_down" else "none", True)
        assert thread.reach(OWNER, "backend-engineer") is None


def test_a_start_says_its_ask_and_a_conversation_in_no_project_needs_none(thread):
    with pytest.raises(ValueError, match="ask="):
        thread.given(ask=None)
    with pytest.raises(ValueError, match="300 characters"):
        thread.given(ask="x" * 301)
    with pytest.raises(ValueError, match="nobody"):
        thread.given("nobody")
    with pytest.raises(ValueError, match="leave them out"):
        thread.given(role="backend-engineer")
    with pytest.raises(ValueError, match="leave them out"):
        thread.given(role="backend-engineer", ask=None, hard_to_undo="money")
    with pytest.raises(ValueError, match="ask="):
        thread.given(ask=None, message=True, hard_to_undo="money")
    with pytest.raises(ValueError, match="leave them out"):
        thread.given(asker=Asker(kind="run", run_id=OWNER, role="production-manager"), role="finance-director")
    assert thread.given(ask=None, role="backend-engineer") == (None, "The whole brief")
    assert thread.given(ask=None, message=True) == (None, "The whole brief"), "a message may be a precision"
    assert thread.given()[0] == thread.given()[0] and len(thread.server.asks) == 1, "the same start again is the same ask"
    thread.server.none = True
    assert thread.given(ask=None) == (None, "The whole brief") == thread.given()
    thread.server.none, thread.server.shared = False, True
    assert thread.given(ask=None) == (None, "The whole brief") == thread.given(), "someone else's project keeps its own directors' asks alone"
    thread.server.shared, thread.server.down = False, True
    assert thread.given(ask=None) == (None, "The whole brief"), "a server that answers nothing stops no work"
    before = len(thread.server.calls)
    with pytest.raises(AskRefused, match="nothing was given. Give it again"):
        thread.given()   # it was started without its ask, and nobody was told
    assert len(thread.server.calls) == before + 2, "sent once more before that is said"


@pytest.mark.parametrize("way", ["tool", "terminal"])
def test_new_work_given_by_message_to_a_director_already_open_is_the_same_ask(thread, monkeypatch, way):
    """production-manager, 2026-12-28: a director has one run per project, so new work reaches it by a message more than by a start."""
    said: list[tuple[str, str]] = []

    def deliver(run_id, message, **_more):
        said.append((run_id, message))
        return messaging.Delivery(state="queued", text="Sent.", run_id=run_id)
    monkeypatch.setattr(messaging, "deliver_message", deliver)
    monkeypatch.setattr(messaging, "wait_for_start", lambda delivery: None)
    monkeypatch.setattr(messaging, "send_refusal", lambda *_a, **_k: None)
    monkeypatch.setattr(Asker, "asking", classmethod(lambda cls: thread.main))

    def send(message: str, **more) -> str:
        if way == "tool":
            return asyncio.run(tool.agent_send(OWNER, message, **{key: list(value) if key == "concerns" else value for key, value in more.items()}))
        return commands.send(OWNER, message, **more).out
    assert Ask.NEW_WORK in send("One more thing about the last page") and said == [(OWNER, "One more thing about the last page")] and not thread.server.asks
    answer = send("The whole brief", ask=SENTENCE, concerns=("finance-director",), hard_to_undo="client_file")
    assert "Sent." in answer and Ask.NEW_WORK not in answer
    assert said[-1][1].startswith("The whole brief") and "finance-director" in said[-1][1]
    assert [(spawn.agent, spawn.parent_run_id) for spawn in thread.started] == [("finance-director", OWNER)]
    assert "Finance-director" in thread.reach(OWNER, "backend-engineer"), "held as for a start"
    refused = send("The whole brief", ask=SENTENCE, concerns=("nobody",))
    assert "ERROR" in refused and "nobody" in refused and len(said) == 2, "nothing is sent on an ask that is refused"


@pytest.mark.parametrize("way", ["tool", "terminal"])
def test_who_was_left_out_is_said_and_added_in_one_call_while_the_work_runs(thread, monkeypatch, way):
    """2026-12-29: a price under the cost was given with nobody named, in silence. The answer says who there is; one more call, no new start of the work."""
    said: list[tuple[str, str]] = []

    def deliver(run_id, message, **_more):
        said.append((run_id, message))
        return messaging.Delivery(state="queued", text="Sent.", run_id=run_id)
    monkeypatch.setattr(messaging, "deliver_message", deliver)
    monkeypatch.setattr(messaging, "wait_for_start", lambda delivery: None)
    monkeypatch.setattr(messaging, "send_refusal", lambda *_a, **_k: None)
    monkeypatch.setattr(Asker, "asking", classmethod(lambda cls: thread.main))
    monkeypatch.setattr(run_module, "load_policy", _policy)

    def send(message: str, **more) -> str:
        if way == "tool":
            return asyncio.run(tool.agent_send(OWNER, message, **{key: list(value) if key == "concerns" else value for key, value in more.items()}))
        return commands.send(OWNER, message, **more).out
    assert "ERROR" in send("Money too", concerns=("finance-director",)) and not said, "no ask to add it to"
    answer = send("The whole brief", ask=SENTENCE)
    assert "something one of them answers for (" in answer and "finance-director" in answer and "production-manager" not in answer and f'agent_send(run_id="{OWNER}"' in answer and not thread.started
    for wrong in ("production-manager", "backend-engineer"):
        assert "ERROR" in send("Him too", concerns=(wrong,)) and len(said) == 1
    answer = send("Money too", concerns=("finance-director",))
    assert "finance-director" in answer and "You named no other director" not in answer and said[-1] == (OWNER, "Money too") and len(thread.server.asks) == 1, "the same ask"
    (asked,) = thread.started
    assert (asked.agent, asked.parent_run_id) == ("finance-director", OWNER) and SENTENCE in asked.task
    assert [call[3]["role"] for call in thread.server.calls if call[2].endswith("/concerned")] == ["finance-director"]
    assert "already" in send("Money too", concerns=("finance-director",)) and len(thread.started) == 1
    assert "You named no other director" not in send("Another page", ask="Une autre page", concerns=("legal-director",)), "one was named"


def test_the_card_of_the_main_agent_alone_says_what_each_director_answers_for(monkeypatch):
    monkeypatch.setattr(run_module, "load_policy", _policy)
    teams = ProjectTeams.model_validate({"projects": [_team(finance_director=None, tester=None)]})
    assert relations._team(teams, None) == f"{teams.said(None)}\n{relations.CONCERNED}\n- finance-director: MONEY is the ask, e.g. an invoice (v1.2)"
    assert relations._team(teams, "finance-director") == teams.said("finance-director") and relations._team(ProjectTeams(), None) == ""


def test_a_start_carries_its_ask_to_whichever_run_takes_it(thread, monkeypatch):
    monkeypatch.setattr(Spawn, "naming_refusal", lambda self: None)
    monkeypatch.setattr(Spawn, "_role", lambda self: (_policy(), self.agent, None))
    spawn = Spawn.asked(task="The whole brief", cwd="/", agent="production-manager", parent_run_id=HEAD, asker=thread.main, ask=SENTENCE, concerns=["finance-director"], hard_to_undo="money",
                        title="The quote")
    assert spawn.ask is not None and spawn.ask.hard_to_undo == "money" and spawn.task.startswith("The whole brief\n\n[The directors' thread")
    assert Spawn.model_validate_json(spawn.model_dump_json()).ask == spawn.ask, "kept while it waits in line"
    assert "ask" not in json.loads(Spawn(task="t", cwd="/").model_dump_json()), "an older galaius reads the line"
    spawn._continued(reg.get_run(OWNER), messaging.Delivery(state="queued", text="", run_id=OWNER), keeps_one=True)
    assert [each.parent_run_id for each in thread.started] == [OWNER], "the run already there takes it: those it concerns are asked too"
    with pytest.raises(ValueError, match="ask="):
        Spawn.asked(task="The whole brief", cwd="/", agent="production-manager", parent_run_id=HEAD, asker=thread.main, title="The quote")


@pytest.mark.parametrize("mid_turn", [False, True])
def test_a_director_reads_what_is_new_at_its_start_and_with_a_message_and_it_is_kept_as_read_once_it_runs(thread, monkeypatch, mid_turn):
    monkeypatch.setattr(AgentCatalog, "active", classmethod(lambda cls: None))
    monkeypatch.setattr("galaius.agents.run.load_policy", _policy)
    thread.server.unread = ["4. 2026-12-28 Main, ask to Finance-director: Baisser les prix", "5. 2026-12-28 Finance-director, decided, on 4: Non, on garde."]
    card = relations.card(reg.get_run(OWNER), mid_turn=mid_turn)
    assert "« Shop », new to you; 3 older ones: directors_read" in card and "decided, on 4: Non, on garde." in card
    assert not [call for call in thread.server.calls if call[2] == "/read"], "a card drawn is no turn that ran"
    DirectorsThread.told(OWNER)
    DirectorsThread.told(OWNER)
    assert [call for call in thread.server.calls if call[2] == "/read"] == [("POST", OWNER, "/read", {"project": PROJECT, "upto": 2})]
    register_run(engineer := str(uuid.uuid4()), agent="backend-engineer", parent_run_id=OWNER)
    calls = len(thread.server.calls)
    assert "directors' thread" not in relations.card(reg.get_run(engineer), mid_turn=mid_turn) and len(thread.server.calls) == calls


def test_a_director_reads_the_thread_on_the_very_card_it_starts_on(thread, monkeypatch):
    """That card is drawn before its run has a record: it read nothing, and one started after a decision went against it."""
    monkeypatch.setattr(AgentCatalog, "active", classmethod(lambda cls: None))
    monkeypatch.setattr("galaius.agents.run.load_policy", _policy)
    thread.server.unread = ["5. 2026-12-28 Finance-director, decided, on 4: Non, on garde."]
    starting = reg.AgentRun(run_id=str(uuid.uuid4()), provider="claude", name="", agent="legal-director", task="Write the terms", parent_run_id=HEAD, started_at=0.0)
    thread.server.starting = starting
    assert reg.get_run(starting.run_id) is None and "decided, on 4: Non, on garde." in relations.card(starting)


@pytest.mark.parametrize(("state", "is_over"), [("at_work", False), ("ended", True), ("message_waiting", False), ("in_line", False), ("gone", True)])
def test_a_run_asked_its_word_is_over_only_once_nothing_of_it_is_to_come(monkeypatch, state, is_over):
    run = str(uuid.uuid4())
    if state != "gone" and state != "in_line":
        register_run(run, agent="finance-director", **({} if state == "at_work" else {"pid": None}))
    monkeypatch.setattr(reg, "in_line", lambda run_id: state == "in_line")
    if state == "message_waiting":
        monkeypatch.setattr(directors_thread.queue, "items", lambda _run: [SimpleNamespace(state="pending")])
    if state in ("ended", "message_waiting"):
        monkeypatch.setattr(reg.AgentRun, "working", lambda self: False)
    assert directors_thread.over(run) is is_over
