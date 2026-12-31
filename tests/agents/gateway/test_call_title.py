"""Each call to an agent carries its title, written by the caller for the person: what he reads beside the agent called is never
guessed from the task. Owner 2026-12-29: « A user still needs to know what is happening, what agents have been called by who for what »."""

import asyncio
import json
import uuid

import pytest
from galaius_core import AgentRelation, AgentRevisionRef
from galaius_core.locale import Locale

from galaius.account.app_language import AppLanguage
from galaius.agents import messaging, registry as reg, spawn_line
from galaius.agents.turns import call_title, commands
from galaius.agents.policy import Policy
from galaius.agents.spawn_line import Continued, Spawn
from galaius.data import PackageData
from galaius.server.tools import agents as tools
from tests.support import register_run

LEAD, MAKER, OTHER = (str(uuid.UUID(int=n << 96 | 0xB)) for n in (0x2A2B3C41, 0x2A2B3C42, 0x2A2B3C43))
REVISION = AgentRevisionRef(id=uuid.UUID(int=1), revision=uuid.UUID(int=3))
AGENT, PERSON = messaging.Asker(kind="run", run_id=LEAD, role="main"), messaging.Asker(kind="person")


@pytest.fixture
def app(monkeypatch, tmp_path):
    """Sets the language of the person's app on this computer."""
    held = AppLanguage(path=tmp_path / "app-language")
    monkeypatch.setattr(AppLanguage, "default", classmethod(lambda cls: held))
    return held.keep


@pytest.mark.parametrize(("language", "title", "refused"), [
    (Locale.FR, "Titre de chaque appel", None),
    (Locale.FR, "Fix the login page", "reads as English: the person's app is in French"),
    (Locale.EN, "Corriger la page de connexion", "reads as French: the person's app is in English"),
    (Locale.EN, "Fix the login page", None),
    (None, "Fix the login page", None),                                   # the app's language not known here: none is asked
    # A few English words holding none of the small ones a sentence has: they passed for any language.
    *((Locale.FR, title, "reads as English: the person's app is in French") for title in ("Fix login", "Review pricing page", "Missing titles", "Slow reads", "Add tests")),
    *((Locale.FR, title, None) for title in ("Relire facture", "Audit Drive", "Build cassé sur Windows", "Report du paiement", "New York : hôtels", "Test paiement", "Page contact")),
    (Locale.EN, "Fix login", None),
    (Locale.FR, "Galaius", None),                                         # a name tells no language
    (Locale.FR, "Les quatre images de sa carte ouvertes", "has 7 words: 6 at most"),
    (Locale.FR, "Les images de sa carte — ouvertes", None),               # a dash is no word
    (Locale.FR, "Lire notes/brief.md", "carries a path (notes/brief.md)"),
    (Locale.FR, "Lire brief.md", "carries a path (brief.md)"),
    (Locale.FR, "Relire le commit 5f3c2b1a9", "carries an id (5f3c2b1a9)"),
    (Locale.FR, f"Suite de {LEAD}", "carries an id"),
    (Locale.FR, "Corriger agent_spawn", "carries code (agent_spawn)"),
    (Locale.FR, "Corriger `titre`", "carries code (`titre`)"),
    (Locale.FR, "Décembre 2026 : la façade", None),                        # a number, an accent, a colon are plain words
    (Locale.FR, "Titre\nsur deux lignes", "one line of 6 words at most"),
    (Locale.FR, "x" * 81, "one line of 6 words at most"),
])
def test_a_title_is_a_few_plain_words_in_the_language_of_the_persons_app(language, title, refused):
    said = call_title.refusal(title, language)
    assert (said is None) if refused is None else (said is not None and refused in said and title in said), said


def test_an_agent_owes_a_title_and_a_person_at_his_terminal_may_give_none(app):
    app("fr")
    with pytest.raises(ValueError, match=r"title missing: add one \(title=\.\.\., --title at a terminal\), 6 words at most, in French"):
        Spawn.titled(None, AGENT)
    with pytest.raises(ValueError, match="title missing"):
        Spawn.titled(None, messaging.Asker(kind="session", role="main"))
    assert Spawn.titled(None, PERSON) == "" and Spawn.titled(None, messaging.Asker(kind="anonymous")) == ""
    assert Spawn.titled("", AGENT) == ""   # a program starting one for a run says it gives none: the role's name alone
    assert Spawn.titled("  Titre de   chaque appel ", AGENT) == "Titre de chaque appel"
    for asker in (AGENT, PERSON):   # given, it is held to the same rule whoever gives it
        with pytest.raises(ValueError, match="reads as English"):
            Spawn.titled("Fix the login page", asker)


def test_the_record_keeps_each_calls_title_and_the_newest_stands_for_its_task():
    run = register_run(run_id=MAKER, agent="maker", title="Titre du lancement")
    assert (run.title, [(each.message, each.title) for each in run.titles]) == ("Titre du lancement", [("", "Titre du lancement")])
    assert run.titles[0].at == run.started_at

    again = reg.task_taken(MAKER, "the next task", "Deuxième appel", "m2")
    assert (again.task, again.title, [(each.message, each.title) for each in again.titles]) == ("the next task", "Deuxième appel", [("", "Titre du lancement"), ("m2", "Deuxième appel")])
    untitled = reg.task_taken(MAKER, "a task with no title")   # the earlier task's title never stands for this one
    assert (untitled.title, len(untitled.titles)) == ("", 2)
    sent = reg.call_titled(MAKER, "Travail donné par message", "m4")
    assert (sent.task, sent.title, sent.titles[-1].message) == ("a task with no title", "Travail donné par message", "m4")

    for index in range(call_title.TITLES_KEPT + 5):
        reg.call_titled(MAKER, f"Appel {index}", f"k{index}")
    kept = reg.get_run(MAKER).titles
    assert len(kept) == call_title.TITLES_KEPT and kept[-1].title == f"Appel {call_title.TITLES_KEPT + 4}"
    assert register_run(run_id=OTHER, agent="maker").model_dump(mode="json").keys().isdisjoint({"title", "titles"})   # none given: nothing written
    assert reg.task_taken("no-such-run", "t", "Titre") is None and reg.call_titled("no-such-run", "Titre", "m") is None


@pytest.fixture
def idle(monkeypatch, tmp_path):
    """An idle maker in the conversation of LEAD, and the messages handed to it: (message, message id)."""
    handed: list[tuple[str, str | None]] = []
    monkeypatch.setattr(spawn_line, "load_policy", lambda: Policy(agents={"maker": "m"}, providers={"claude": True}, defaults={"touch": "read_only"},
                                                                  relations={"maker": (AgentRelation(callees="many", callers="one"),)}, departments={"maker": "engineering"}))
    monkeypatch.setattr(spawn_line, "resolve_role", lambda policy, agent, **_: (policy, agent, REVISION))

    def deliver(run_id, text, *, message_id=None, **_):
        handed.append((text, message_id))
        return messaging.Delivery(state="queued", text="Queued.", run_id=run_id, queue_id="q")

    monkeypatch.setattr(spawn_line.messaging, "deliver_message", deliver)
    monkeypatch.setattr(spawn_line.messaging, "wait_for_start", lambda delivery: None)
    for run_id, fields in ((LEAD, dict(agent="main", parent_run_id=None)),
                           (MAKER, dict(agent="maker", parent_run_id=LEAD, model="m", agent_ref=REVISION, permission_mode="read_only", title="Premier appel"))):
        run = register_run(run_id=run_id, session_id="s1", cwd=str(tmp_path), **fields)
        reg.finish(run_id, exit_code=0, first=0, expected_pid=run.pid, expected_lifecycle_token=run.lifecycle_token)
    return handed


def test_an_agent_called_twice_keeps_the_title_of_each_call(idle, tmp_path):
    spawn = Spawn(task="Do the next thing", cwd=str(tmp_path), agent="maker", parent_run_id=LEAD, session_id="s1", title="Deuxième appel")
    assert isinstance(spawn.hand_over(), Continued)
    (_text, word), run = idle[-1], reg.get_run(MAKER)
    assert word and (run.task, run.title) == ("Do the next thing", "Deuxième appel")
    assert [(each.message, each.title) for each in run.titles] == [("", "Premier appel"), (word, "Deuxième appel")]   # each by the message that handed it

    assert isinstance(Spawn(task="A third thing", cwd=str(tmp_path), agent="maker", parent_run_id=LEAD, session_id="s1").hand_over(), Continued)
    run = reg.get_run(MAKER)
    assert idle[-1][1] is None and (run.task, run.title, len(run.titles)) == ("A third thing", "", 2)   # none given: its role's name alone


def test_a_run_taking_over_keeps_the_title_of_the_one_it_continues(app):
    app("fr")
    register_run(run_id=MAKER, agent="maker", title="Titre gardé")
    assert Spawn.titled(None, AGENT, MAKER) == "Titre gardé"
    assert Spawn.titled("Titre nouveau", AGENT, MAKER) == "Titre nouveau"
    assert Spawn.relaunching(reg.get_run(MAKER)).title == "Titre gardé"
    assert "title" not in Spawn.NOT_RUN_ARGUMENTS   # a start hands it to the run it registers


def test_a_message_giving_new_work_names_it_and_any_other_message_does_not(app, monkeypatch):
    app("fr")
    run = register_run(run_id=MAKER, agent="maker", title="Premier appel")
    sent: list[str | None] = []

    def deliver(run_id, text, *, message_id=None, **_):
        sent.append(message_id)
        return messaging.Delivery(state="queued", text="Queued.", run_id=run_id, queue_id="q")

    monkeypatch.setattr(tools.messaging, "deliver_message", deliver)
    monkeypatch.setattr(tools.messaging, "send_refusal", lambda run_id: None)
    monkeypatch.setattr(tools.messaging, "asking_run", lambda: None)
    monkeypatch.setattr(tools.commands, "given_message", lambda run_id, message, ask, concerns, hard_to_undo, deliver: deliver(message))
    monkeypatch.setattr(tools.SpawnLine, "here", classmethod(lambda cls: type("Line", (), {"waits": lambda self, run_id: None, "describe": lambda self, run_id: None})()))

    assert not isinstance(tools._deliver(run.run_id, "a precision", False), str)
    assert sent == [None] and reg.get_run(MAKER).title == "Premier appel"
    assert not isinstance(tools._deliver(run.run_id, "new work", False, title="Travail donné ensuite"), str)
    held = reg.get_run(MAKER)
    assert sent[-1] and (held.title, held.titles[-1].message, held.task) == ("Travail donné ensuite", sent[-1], run.task)
    for refused, words in ((dict(title="Fix the login page"), "reads as English"), (dict(title="Une note", fyi=True), "a note (fyi) gives no work")):
        said = tools._deliver(run.run_id, "more", refused.pop("fyi", False), **refused)
        assert isinstance(said, str) and said.startswith("ERROR: ") and words in said
    assert len(sent) == 2   # a refused title sends nothing


def test_the_send_command_names_new_work_once_however_often_its_message_is_sent_again(app, monkeypatch):
    """`galaius agents send --title`: the tool's rule. The native front asks Python again, under the same message id, when the tool server
    ends before it answered: that message is one call, and never takes the name back from the work given since."""
    app("fr")
    run = register_run(run_id=MAKER, agent="maker", title="Premier appel")
    sent: list[str | None] = []

    def deliver(run_id, text, *, message_id=None, **_):
        sent.append(message_id)
        return messaging.Delivery(state="queued", text="Queued.", run_id=run_id, queue_id="q")

    monkeypatch.setattr(commands.messaging, "deliver_message", deliver)
    monkeypatch.setattr(commands.messaging, "send_refusal", lambda run_id, **_: None)
    monkeypatch.setattr(commands.messaging, "wait_for_start", lambda delivery: None)
    monkeypatch.setattr(commands, "given_message", lambda run_id, message, ask, concerns, hard_to_undo, deliver: deliver(message))
    monkeypatch.setattr(commands.SpawnLine, "here", classmethod(lambda cls: type("Line", (), {"waits": lambda self, run_id: None})()))

    def titles() -> list[str]:
        return [each.title for each in reg.get_run(run.run_id).titles]

    assert commands.send(MAKER, "a precision").code == 0 and sent == [None] and titles() == ["Premier appel"]
    asked = commands.COMMAND.validate_python({"command": "agents send", "run_id": MAKER, "message": "new work", "message_id": "m1", "title": "Travail donné ensuite"})
    said = []
    asyncio.run(asked.run(said.append))
    assert said[0].code == 0 and sent[-1] == "m1" and titles() == ["Premier appel", "Travail donné ensuite"]
    assert commands.send(MAKER, "more work", title="Troisième travail").code == 0 and sent[-1]   # no id of its own: given one, which keeps the title
    assert commands.send(MAKER, "new work", message_id="m1", title="Travail donné ensuite").code == 0
    assert titles() == ["Premier appel", "Travail donné ensuite", "Troisième travail"] and reg.get_run(MAKER).title == "Troisième travail"

    count = len(sent)
    for title, more, words in (("Fix the login page", {}, "reads as English"), ("un deux trois quatre cinq six sept", {}, "6 at most"),
                               ("Lire notes/brief.md", {}, "carries a path"), ("Une note", {"fyi": True}, "a note (fyi) gives no work")):
        printed = commands.send(MAKER, "more", title=title, **more)
        assert printed.code == 1 and printed.out.startswith("ERROR: ") and words in printed.out
    assert len(sent) == count   # a refused title sends nothing


@pytest.mark.parametrize("answer", ["started", "queued", "handed over"])
def test_an_agent_whose_tool_list_is_older_than_titles_starts_agents_all_the_same(app, idle, tmp_path, monkeypatch, answer):
    """2026-12-30: a CLI keeps a tool as its conversation first loaded it, so one resumed since the day before had an `agent_spawn` with no
    `title` and each of its starts was refused for lacking one."""
    app("fr")
    schema = next(tool for tool in json.loads(PackageData.read(PackageData.MCP_ANNOUNCEMENT))["lists"]["tools/list"]["tools"] if tool["name"] == "agent_spawn")["inputSchema"]
    old = {**schema, "properties": {name: kind for name, kind in schema["properties"].items() if name != "title"}}
    asked = {"task": "Do the next thing", "agent": "maker", "cwd": str(tmp_path), "session_id": "s1"}
    assert len(old["properties"]) == len(schema["properties"]) - 1 and set(old["required"]) <= asked.keys() <= old["properties"].keys()

    async def launch(provider, task, **fields):
        return register_run(run_id=OTHER, agent="maker", title=fields.get("title", ""))

    monkeypatch.setattr(tools, "run_agent", launch)
    monkeypatch.setattr(messaging.Asker, "asking", classmethod(lambda cls: AGENT))
    monkeypatch.setattr(Spawn, "reach", classmethod(lambda cls, *_, **__: (None, None)))
    monkeypatch.setattr(Spawn, "naming_refusal", lambda self: None)
    if answer != "handed over":
        monkeypatch.setattr(Spawn, "hand_over", lambda self: spawn_line.StartNew())
        ahead = 2 if answer == "queued" else None
        monkeypatch.setattr(spawn_line.SpawnLine, "enter", lambda self, spawn: spawn_line.Admission(run_id=OTHER, ahead=ahead, load=spawn_line.Load.model_construct(runs=1, places=1, limit=1, aside=0)))
        monkeypatch.setattr(tools.overflow, "take", lambda line, admission, spawn: (admission, None))
        monkeypatch.setattr(spawn_line.SpawnLine, "launch", lambda self, admission, spawn, runner: runner(None, spawn.task, title=spawn.title))

    def call(**more) -> str:
        content = asyncio.run(tools.mcp.call_tool("agent_spawn", asked | more))
        return json.dumps(content, default=lambda each: each.model_dump(mode="json"), ensure_ascii=False)

    said = call()
    assert "ERROR" not in said and {"started": "Started [maker]", "queued": "Queued [maker]", "handed over": MAKER[:8]}[answer] in said, said
    assert "No title given" in said and "6 words at most, in French" in said and "galaius agents spawn --title" in said
    if answer != "queued":
        assert reg.get_run(MAKER if answer == "handed over" else OTHER).title == ""   # its role's name alone
    assert "No title given" not in call(title="Corriger la page")
    assert "reads as English" in call(title="Fix the login page")   # one given is still held to the rule
