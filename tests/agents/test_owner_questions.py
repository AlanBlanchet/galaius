"""`ask_owner`: a critical question reaches the owner from his conversation's coordinator only, never pauses the asker,
and closes on the one message of his that carries its answer id (owner 2026-11-02 « only ask for critical things »;
15:24 « a sub-agent shoudl'nt be allowed to ask question to the user, only the coordinator »)."""

import json
import os
import re
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from galaius_core import OPEN_MAX, OwnerQuestion, QuestionAnswer, QuestionVerdict, spoken

import galaius.server.tools.agents as tools_agents
from galaius.server import core
from galaius import close_hook
from galaius.account.caller import Caller
from galaius.agents import agent_queue, messaging
from galaius.agents import run as agent_run
from galaius.agents.providers import ClaudeCodeProvider, ClaudeTurnSettings
from galaius.agents.transport.events import NO_REPLY
from galaius.isolation.fence import FenceSpec
from galaius.agents import registry as reg
from galaius.agents.catalog import relations
from galaius.agents.catalog.connection import CatalogConnectionError
from galaius.cli.commands.agents.runs import agents_page
from galaius.machine.connection.store import MachineFile
from galaius.machine.projects.workspace_copy import WorkspaceRefused, WorkspaceTransfers
from galaius.media.files import NewsFiles
from tests.support import ScriptedProvider, install_provider, register_run, use_policy

SUBJECT = "base de données preprod (serveur galaius)"
OPTIONS = [{"label": "Supprimer", "consequence": "la base preprod repart vide", "cost": "tu te reconnectes"},
           {"label": "Garder", "consequence": "rien ne change, la migration attend", "cost": "rien"}]
CONTEXT = "Tu as demandé un serveur plus léger. Cette base ne sert qu'aux essais, personne d'autre ne la lit, et rien de ton site n'en dépend."
TOLD = "You asked for this. It says what was made, what it changes for you, and what you can do now."
PLAIN = [{"label": "Oui", "consequence": "c'est fait", "cost": "rien"}, {"label": "Non", "consequence": "rien ne change", "cost": "rien"}]
#: Owner 2026-12-21 « these quetions just make no sens for a user »: one card of five in two hours (names changed).
OURS = {"subject": "Dossier Martin dans ton Drive pro", "question": "Je fais un test d'écriture dans ton Drive pro et j'archive le devis MARTIN-01 ?",
        "options": [{"label": "Oui, test et archivage", "consequence": "Le garde est essayé sur le vrai Drive.", "cost": "rien"},
                    {"label": "Test seul", "consequence": "Le devis reste où il est.", "cost": "rien"}]}


class _Resumable(ScriptedProvider):
    name = "fake"
    can_resume = True
    can_queue = True

    def validate_tool_policy(self, allowed_tools, denied_tools, *, coarse_accepted=False):
        pass


@pytest.fixture(autouse=True)
def reader(monkeypatch):
    """The platform's cold reader, which finds nothing to say unless a row sets its verdict or its failure; what it read."""
    class Reader:
        said, read = QuestionVerdict(), []

        def read_question(self, asked):
            self.read.append(asked)
            if isinstance(self.said, Exception):
                raise self.said
            return self.said
    held = Reader()
    held.read = []
    monkeypatch.setattr(tools_agents.ServerWorkspace, "configured", classmethod(lambda cls: held))
    return held


def _asking(monkeypatch, run_id: str | None) -> None:
    """The run the calling process belongs to, as its scope resolves it (never an environment variable it could clear)."""
    monkeypatch.setattr(messaging, "asking_run", lambda: run_id)


async def _ask(criticality: str = "destructive", subject: str = SUBJECT, question: str = "Supprimer la base preprod ?", options=OPTIONS, explanation: str = CONTEXT, **shown) -> str:
    return await tools_agents.ask_owner(subject, question, [tools_agents.AskedOption(**option) for option in options], 1, criticality, "irréversible", explanation, **shown)


async def _tell(*said: str, explanation: str = TOLD, **shown) -> str:
    return await tools_agents.tell_owner(*said, explanation=explanation, **shown)


@pytest.mark.asyncio
async def test_the_coordinator_posts_its_question_and_keeps_working(monkeypatch):
    register_run("main-1", name="main", provider_session_id="vendor-main")
    _asking(monkeypatch, "main-1")

    said = await _ask()

    asked = reg.get_run("main-1").asking
    assert said.startswith("Asked the owner") and "Do not wait" in said
    assert [question.question for question in asked] == ["Supprimer la base preprod ?"] and asked[0].recommended == 1
    assert reg.get_run("main-1").status == "running"  # nothing paused it


@pytest.mark.asyncio
async def test_a_card_without_an_answer_decides_nothing(monkeypatch):
    """The reply and the tool's own text say it alike: silence never runs the recommended option."""
    register_run("main-1", name="main", provider_session_id="vendor-main")
    _asking(monkeypatch, "main-1")

    said = await _ask()

    for text in (said, " ".join(tools_agents.ask_owner.__doc__.split())):
        assert tools_agents.UNANSWERED in text
    assert "decides nothing" in tools_agents.UNANSWERED and "stays not done" in tools_agents.UNANSWERED


@pytest.mark.asyncio
@pytest.mark.parametrize(("criticality", "refusal"), [
    pytest.param("style", "Only these reasons reach him", id="not-critical"),
    pytest.param("", "Only these reasons reach him", id="no-reason"),
])
async def test_a_question_without_a_critical_reason_is_refused(monkeypatch, criticality, refusal):
    register_run("main-1", name="main")
    _asking(monkeypatch, "main-1")

    said = await _ask(criticality)

    assert said.startswith("ERROR") and refusal in said and "decide yourself" in said
    assert reg.get_run("main-1").asking == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("unclear", [
    # Owner 2026-11-12 « I don't understand what the question is about. You must make your questions more concret »
    pytest.param({"subject": ""}, id="names-nothing"),
    pytest.param({"options": [{"label": "Supprimer", "consequence": "la base repart vide"}, OPTIONS[1]]}, id="option-without-cost"),
    pytest.param({"question": "Community agent « T » asks for the browser signed in on the site lent to it"}, id="not-a-question"),
    pytest.param({"question": "Relancer 0c62da1e sur galaius ?"}, id="internal-id"),
    pytest.param({"subject": "renommage"}, id="one-word-subject"),
    pytest.param({"question": "Le backend-engineer peut-il redémarrer le serveur ?"}, id="agent-talk"),
    pytest.param({"options": [{**OPTIONS[0], "cost": "2 min de coupure"}, OPTIONS[1]]}, id="time-estimate"),
])
async def test_a_question_he_could_not_understand_cold_is_refused(monkeypatch, unclear):
    register_run("main-1", name="main")
    _asking(monkeypatch, "main-1")

    said = await _ask(**unclear)

    assert said.startswith("ERROR: not asked") and "name the thing it acts on" in said
    assert reg.get_run("main-1").asking == ()


def test_a_question_an_older_version_asked_keeps_its_run_and_its_card(monkeypatch):
    register_run("main-1", name="main")
    old = {"id": "a" * 32, "question": "Supprimer ?", "options": [{"label": "Oui", "consequence": "x"}, {"label": "Non", "consequence": "y"}],
           "recommended": 0, "allow_custom": False, "criticality": "destructive", "reason": "r"}
    record = reg._record_path("main-1")
    record.write_text(json.dumps({**json.loads(record.read_text()), "asking": [old]}))

    run = reg.get_run("main-1")

    assert run is not None and [question.id for question in run.asking] == ["a" * 32]


@pytest.mark.asyncio
async def test_a_sub_agent_is_sent_to_its_coordinator(monkeypatch):
    register_run("main-1", name="main")
    register_run("child-1", name="backend-engineer", parent_run_id="main-1")
    _asking(monkeypatch, "child-1")  # its process scope (tests/account/test_caller_scope.py), whatever its environment says

    said = await _ask()

    assert said.startswith("ERROR") and "only the coordinator" in said and "main-1" in said and "keep working" in said
    assert reg.get_run("child-1").asking == () and reg.get_run("main-1").asking == ()


@pytest.mark.asyncio
async def test_the_owners_own_conversation_asks_him_in_its_answer(monkeypatch):
    _asking(monkeypatch, None)
    assert "ask him in your answer" in await _ask()


@pytest.mark.asyncio
async def test_his_editor_coordinators_news_rides_on_its_sessions_newest_root(monkeypatch):
    # Owner 2026-12-09 « It never gets up to me »: an editor coordinator has no record, and every news of it was refused.
    session = "0b9d2c4e-7a51-4f3e-9c2a-5e8f1d6a3b70"
    _asking(monkeypatch, None)
    editor = Caller(environment={"CLAUDE_CODE_SESSION_ID": session}, cwd=Path("/"), pid=os.getpid())  # as his editor's relay says it
    with editor.bound():
        assert "no agent run to carry it" in await _tell("coût des critiques", "Il double.", "Ton budget.", "risk", explanation=CONTEXT)
    register_run("root-old", session_id=session)
    register_run("root-new", session_id=session)
    register_run("child", session_id=session, parent_run_id="root-new")

    with editor.bound():
        said = await _tell("coût des critiques", "Il double.", "Ton budget.", "risk", explanation=CONTEXT)

    assert said.startswith("Told the owner")
    assert [item.question for item in reg.get_run("root-new").asking] == ["Il double."] and not reg.get_run("root-old").asking


@pytest.mark.asyncio
@pytest.mark.parametrize(("news", "refused"), [
    pytest.param("The popup fix is live by tomorrow", "« by tomorrow »", id="estimate"),
    pytest.param("La correction est en ligne depuis 18h30", "« 18h30 »", id="hour"),
    pytest.param("La suite arrive demain", "« demain »", id="day-alone"),
    pytest.param("Your meeting is at 14:00 and the fix lands within 3 hours", "« 3 hours »", id="estimate-beside-his-meeting"),
    pytest.param("The page works by Monday", "« by Monday »", id="deadline"),
    pytest.param("Le panneau des réunions ouvre dans 2 heures", "« 2 heures »", id="a-work-named-after-meetings"),
    pytest.param("Your meeting with Martin is on Monday at 14:00", None, id="his-meetings-day"),
    pytest.param("Ta réunion avec Martin est à 14h", None, id="his-meeting"),
])
async def test_news_telling_a_time_is_refused_with_its_words(monkeypatch, news, refused):
    # Owner 2026-12-23 « Stop talking about time also, you don't have a great notion of it »
    register_run("main-1", name="main")
    _asking(monkeypatch, "main-1")

    said = await _tell("agenda pro" if refused is None else "popup windows", news, "OK", "risk", explanation=TOLD if spoken(news) == "en" else CONTEXT)

    assert said.startswith("Told the owner") if refused is None else said.startswith("ERROR: not told") and refused in said
    assert len(reg.get_run("main-1").asking) == (refused is None)


#: Owner 2026-12-24: « see the message / details / pdfs of the graphical charts ». A news with files, told from the agent's own folder.
MACHINE = "7f0f6c54-54f4-4a0c-8a3e-0f7f4b6f2f10"
CHARTS = "Graphic charts of the site", "Ten charts are ready to read.", "You pick the one to build.", "only_he_can"


STEP = {"explain": "The file is signed.\n\nDrop it on the page.", "link": "https://play.example/console"}


#: What reached Galaius, by key.
SENT: list[tuple[str, bytes]] = []


@pytest.fixture
def folder(tmp_path, monkeypatch) -> Path:
    """The telling run's working folder, on a computer linked to an account."""
    register_run("main-1", name="main")
    _asking(monkeypatch, "main-1")
    monkeypatch.setattr(MachineFile, "read", staticmethod(lambda _path: SimpleNamespace(machine_id=MACHINE, server_url="https://app.example",
                                                                                         endpoint=lambda path: f"https://app.example{path}", authorization={})))
    monkeypatch.setattr(WorkspaceTransfers, "push_file", lambda _self, key, source, _run: SENT.append((key, source.read_bytes())))
    SENT.clear()
    (own := tmp_path / "own").mkdir()
    monkeypatch.chdir(own)
    return own


def _kept() -> list[str]:
    return sorted(path.name for path in reg.agents_dir().glob("*.file.*"))


@pytest.mark.asyncio
@pytest.mark.parametrize("names", [
    pytest.param([f"charts/chart {number}.pdf" for number in range(10)], id="ten-pdfs"),
    pytest.param(["shot.png"], id="one-picture"),
    pytest.param(["budget.xlsx"], id="one-spreadsheet"),
])
async def test_a_news_comes_with_its_files_kept_for_the_web(folder, names, monkeypatch):
    monkeypatch.setitem(globals(), "CHARTS", (*CHARTS[:2], "They are yours to read.", CHARTS[3]))   # to read, nothing to choose
    for name in names:
        (folder / name).parent.mkdir(exist_ok=True)
        (folder / name).write_bytes(name.encode())

    said = await _tell(*CHARTS, files=[str(folder / name) for name in names[1:]] + [names[0], str(folder / names[0])])

    (news,) = reg.get_run("main-1").asking
    assert said.startswith("Told the owner") and [file.name for file in news.files] == [Path(name).name for name in (*names[1:], names[0])]
    for file, name in zip(news.files, (*names[1:], names[0]), strict=True):
        (folder / name).write_bytes(b"changed afterwards")
        assert reg.RunFiles.path("main-1", file.key).read_bytes() == name.encode() and file.size == len(name.encode())
        assert reg.RunFiles.handed_over("main-1", file.key, MACHINE)
    assert "arrives by itself" not in said and "computer" not in said and [key for key, _bytes in SENT] == [file.key for file in news.files]


@pytest.mark.asyncio
@pytest.mark.parametrize(("sent", "why"), [
    pytest.param(lambda: time.sleep(30), "still being sent", id="a slow line"),
    pytest.param(lambda: (_ for _ in ()).throw(WorkspaceRefused("transfer_failed", "its hourly limit is spent")), "its hourly limit is spent", id="refused"),
    pytest.param(lambda: (_ for _ in ()).throw(httpx.ConnectError("no route")), "Galaius was not reached", id="offline"),
])
async def test_a_file_still_on_its_way_arrives_by_itself_and_its_agent_has_nothing_to_tell(folder, monkeypatch, caplog, sent, why):
    """2026-12-28: an agent told that a file opened « only while this computer is on » repeated it to the person."""
    caplog.set_level("INFO")
    monkeypatch.setattr(WorkspaceTransfers, "push_file", lambda _self, _key, _source, _run: sent())
    monkeypatch.setattr(NewsFiles, "SENT_WITHIN", 0.2)
    (folder / "deck.pdf").write_bytes(b"%PDF deck")
    said = await _tell(*CHARTS, files=["deck.pdf"])
    assert said.startswith("Told the owner") and "arrives by itself" in said and "nothing to tell him" in said
    assert why not in said and not re.search(r"computer|\bPC\b|\bon and\b", said), said
    assert why == "still being sent" or why in caplog.text, "its reason is this computer's log's"
    assert [file.name for file in reg.get_run("main-1").asking[0].files] == ["deck.pdf"]


@pytest.mark.asyncio
async def test_a_file_there_is_no_room_for_is_named_never_said_to_arrive(folder, monkeypatch):
    def full(_self, _key, _source, _run):
        raise WorkspaceRefused("transfer_failed", WorkspaceTransfers.NO_ROOM)
    monkeypatch.setattr(WorkspaceTransfers, "push_file", full)
    (folder / "deck.pdf").write_bytes(b"%PDF deck")
    said = await _tell(*CHARTS, files=["deck.pdf"])
    assert said.startswith("Told the owner") and "no room left for deck.pdf" in said and "arrives by itself" not in said


@pytest.mark.asyncio
async def test_an_editor_coordinators_files_ride_with_its_news(tmp_path, monkeypatch):
    """Its session is no agent run: the file is kept by the run its news rides on, read from the folder its editor works in."""
    session = "0b9d2c4e-7a51-4f3e-9c2a-5e8f1d6a3b70"
    register_run("root", session_id=session)
    _asking(monkeypatch, None)
    (project := tmp_path / "project").mkdir()
    (project / "chart.pdf").write_bytes(b"%PDF chart")
    with Caller(environment={"CLAUDE_CODE_SESSION_ID": session}, cwd=project, pid=os.getpid()).bound():
        said = await _tell(*CHARTS, files=[str(project / "chart.pdf")])
    assert said.startswith("Told the owner") and reg.RunFiles.holds("root", reg.get_run("root").asking[0].files[0].key)
    with Caller(environment={"CLAUDE_CODE_SESSION_ID": session}, cwd=Path("/"), pid=os.getpid()).bound():
        said = await _tell("another subject here", "Another thing entirely.", "OK", "risk", files=[str(project / "chart.pdf")])
    assert said.startswith("ERROR: not told") and "working folder" in said, "a session with no folder of its own sends none"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    with Caller(environment={"CLAUDE_CODE_SESSION_ID": session}, cwd=tmp_path, pid=os.getpid()).bound():
        assert "working folder" in await _tell("another subject here", "Another thing entirely.", "OK", "risk", files=["project/chart.pdf"]), "nor one opened on the whole home"


@pytest.mark.asyncio
@pytest.mark.parametrize(("path", "why"), [
    pytest.param("../outside.pdf", "working folder", id="climbs-out"),
    pytest.param("{outside}", "outside your working folder", id="absolute-outside"),
    pytest.param("link.pdf", "", id="link-out"),
    pytest.param("linked/outside.pdf", "", id="folder-linked-out"),
    pytest.param(".env", "credential store", id="hidden"),
    pytest.param("credentials.json", "", id="credential-store"),
    pytest.param("api_token.txt", "holds a secret", id="named-a-secret"),
    pytest.param("notes.txt", "private key", id="holds-a-key"),
    pytest.param("gone.pdf", "no such file", id="gone"),
    pytest.param("charts", "", id="a-folder"),
    pytest.param("heavy.pdf", "100 MiB", id="too-heavy"),
    pytest.param("pgp.txt", "private key", id="holds-a-pgp-key"),
    pytest.param("report\u202efdp.exe", "nobody sees", id="a-name-that-reads-backwards"),
])
async def test_a_file_it_may_not_send_stops_the_whole_news(folder, path, why):
    """All or nothing: the news is not told, and no file of it, the good one included, is kept."""
    outside = folder.parent / "outside.pdf"
    for file in (outside, folder / "good.pdf", folder / ".env", folder / "credentials.json", folder / "api_token.txt"):
        file.write_text("x")
    (folder / "notes.txt").write_text("a\n-----BEGIN OPENSSH " + "PRIVATE KEY-----\n")
    (folder / "pgp.txt").write_text("-----BEGIN PGP " + "PRIVATE KEY BLOCK-----\n")
    (folder / "report\u202efdp.exe").write_text("x")
    (folder / "link.pdf").symlink_to(outside)
    (folder / "linked").symlink_to(folder.parent)
    (folder / "charts").mkdir()
    with open(folder / "heavy.pdf", "wb") as heavy:
        heavy.truncate(100 * 1024 * 1024 + 1)

    said = await _tell(*CHARTS, files=["good.pdf", path.format(outside=outside)])

    assert said.startswith("ERROR: not told") and why in said and "good.pdf" not in said
    assert not reg.get_run("main-1").asking and not _kept()


def test_a_file_that_grows_as_it_is_copied_never_passes_the_limit(folder, monkeypatch):
    """threat-modeler dd251143: weighed once, a log still being written was copied whole, 158 MiB for 100."""
    import galaius.media.files as files
    (folder / "log.txt").write_bytes(b"x" * 2048)

    def light(descriptor, real=os.fstat):  # its size alone is faked: what else is read of a file differs by system
        record = real(descriptor)
        return SimpleNamespace(**{key: getattr(record, key) for key in dir(record) if key.startswith("st_")} | {"st_size": 10})

    monkeypatch.setattr(files.os, "fstat", light)
    with pytest.raises(ValueError, match="weighs more"):
        files.copy_working("log.txt", folder / "copy", 1024)


@pytest.mark.asyncio
async def test_a_long_name_keeps_the_ending_that_says_how_it_opens(folder):
    (folder / (name := "a" * 240 + ".pdf")).write_text("%PDF")
    assert (await _tell(*CHARTS, files=[name])).startswith("Told the owner")
    (file,) = reg.get_run("main-1").asking[0].files
    assert len(file.name) == 200 and file.name.endswith("a.pdf") and reg.RunFiles.entry("main-1", file.key).name == file.name


@pytest.mark.asyncio
@pytest.mark.parametrize(("link", "told"), [
    ("https://app.example", False), ("https://app.example/", False), ("https://app.example/plateform/", False),
    ("https://app.example/plateform/#chat?run=1", True), ("https://app.example/da/", True), ("https://other.example/", True)])
async def test_a_link_to_the_bare_app_is_refused(folder, link, told):
    """Owner 2026-12-24 « I don't know why it's showing an HTML file for this news »: the link was the app itself."""
    said = await _tell(*CHARTS, link=link)
    assert said.startswith("Told the owner") if told else said.startswith("ERROR: not told: link")


@pytest.mark.asyncio
@pytest.mark.parametrize(("reason", "told"), [
    ({"reason": "only_he_can"}, True), ({"reason": "risk"}, True), ({"reason": "asked_for"}, True), ({"reason": "it is live"}, False), ({"reason": ""}, False), ({}, False)])
async def test_a_news_reaches_him_for_one_of_three_reasons_only(folder, reason, told):
    """Owner 2026-12-24 « Make sure to only communicate important things » (a news saying a fix was live), called as an agent calls it.
    One with no reason is refused in words its agent can rewrite it by (it read « Field required » and a link to pydantic's site)."""
    said = str(await core.mcp._tool_manager.call_tool("tell_owner", dict(zip(("subject", "news", "why"), CHARTS)) | {"explanation": TOLD} | reason))
    assert said.startswith("Told the owner" if told else "ERROR: not told: reason: ")
    assert told or all(word in said for word in (*tools_agents.NEWS_REASONS, *tools_agents.NEWS_REASONS.values(), "live", "do not tell him"))
    assert len(reg.get_run("main-1").asking) == told


@pytest.mark.asyncio
async def test_a_news_is_explained_at_length_beside_its_line(folder):
    said = await _tell(*CHARTS, explanation="Ten looks for your site, as you asked.\n\nYou open them and answer with one number.")
    (news,) = reg.get_run("main-1").asking
    assert said.startswith("Told the owner") and news.explanation.count("\n\n") == 1 and news.question == CHARTS[1]
    assert "already told" in await _tell(*CHARTS)


#: Owner 2026-12-29, a card asking which of six drawings he wanted and showing none: « Pour les notifications, on a toujours pas compris
#: qu'il faut un contexte », « Tu m'as envoyé aucune image donc je peux pas savoir ».
DRAWN = {"criticality": "public", "subject": "Personnage de la page d'accueil", "question": "Sur la planche « six-personnages », quel personnage veux-tu pour ton site ?",
         "options": [{"label": "Le 3, bande dessinée", "consequence": "Style sérieux et vivant.", "cost": "rien"}, {"label": "Le 4, affiche", "consequence": "Style doux et sobre.", "cost": "rien"}],
         "explanation": "Tu as demandé un personnage qui te ressemble en haut de ton site. Voici six styles dessinés, numérotés ; tu en choisis un."}


@pytest.mark.asyncio
@pytest.mark.parametrize(("card", "missing"), [
    pytest.param(DRAWN, "files: it speaks of", id="a choice among drawings he is not shown"),
    pytest.param({"question": "Garder le document devis.pdf en ligne ?"}, "files: it speaks of", id="a document he is not shown"),
    pytest.param({"explanation": ""}, "explanation: the context", id="no context"),
    pytest.param({"explanation": "Voir la question."}, "explanation: the context", id="a context that says nothing"),
])
async def test_a_question_without_what_he_needs_to_choose_is_refused(folder, card, missing):
    said = await _ask(**card)
    assert said.startswith("ERROR: not asked") and missing in said and reg.get_run("main-1").asking == ()


@pytest.mark.asyncio
@pytest.mark.parametrize(("news", "missing"), [
    pytest.param({"explanation": ""}, "explanation: the context", id="no context"),
    pytest.param({"said": ("Personnage de ton site", "Les six personnages sont dessinés.", "Tu en choisis un.", "asked_for")}, "files: it speaks of", id="drawings he is not shown"),
])
async def test_a_news_without_its_context_is_refused(folder, news, missing):
    said = await _tell(*news.pop("said", CHARTS), **news)
    assert said.startswith("ERROR: not told") and missing in said and reg.get_run("main-1").asking == ()


@pytest.mark.asyncio
async def test_a_question_shows_its_pictures_and_comes_back_only_with_one_he_did_not_have(folder):
    (folder / "six.png").write_bytes(b"six")
    (folder / "one.png").write_bytes(b"one")
    drawn = {**DRAWN, "options": DRAWN["options"][:1], "kind": "approve"}
    assert (await _ask(**drawn, files=["six.png"])).startswith("Asked the owner")
    (asked,) = reg.get_run("main-1").asking
    assert [file.name for file in asked.files] == ["six.png"] and asked.explanation == DRAWN["explanation"] and reg.RunFiles.handed_over("main-1", asked.files[0].key, MACHINE)
    assert "already asked" in await _ask(**drawn, files=["six.png"])

    def answered(answer: QuestionAnswer) -> None:
        (waiting,) = reg.get_run("main-1").asking
        with reg.record_lock("main-1"):
            reg.settle_question_locked("main-1", waiting, waiting.answer_text(answer))

    answered(QuestionAnswer(text="Je ne vois pas les personnages"))
    assert (await _ask(**drawn, files=["one.png"])).startswith("Asked the owner")
    answered(QuestionAnswer(option=0))
    (folder / "more.png").write_bytes(b"more")
    assert "already asked and answered" in await _ask(**drawn, files=["more.png"]), "he picked: it is over"


@pytest.mark.asyncio
async def test_more_files_than_a_news_holds_is_refused(folder):
    said = await _tell(*CHARTS, files=[f"{number}.pdf" for number in range(21)])
    assert said.startswith("ERROR: not told") and "20 at most" in said and not _kept()


@pytest.mark.asyncio
async def test_the_same_news_is_told_again_only_with_a_file_it_did_not_have(folder):
    for name in ("one.pdf", "two.pdf"):
        (folder / name).write_text(name)
    assert (await _tell(*CHARTS)).startswith("Told the owner")
    assert (await _tell(*CHARTS, files=["one.pdf"])).startswith("Told the owner")
    (news,) = reg.get_run("main-1").asking
    assert [file.name for file in news.files] == ["one.pdf"], "one card, the one that carries the file"

    for again in ({"files": ["one.pdf"]}, {}):
        assert "already told" in await _tell(*CHARTS, **again)
    assert (await _tell(*CHARTS, files=["two.pdf"])).startswith("Told the owner")
    assert [[file.name for file in item.files] for item in reg.get_run("main-1").asking] == [["two.pdf"]]


@pytest.mark.asyncio
async def test_past_the_open_cap_it_decides_itself(monkeypatch):
    register_run("main-1", name="main")
    _asking(monkeypatch, "main-1")
    for subject, question in (("site public galaius.ai", "Publier la page d'accueil ?"), ("facture Exemple de décembre", "Payer 40 € maintenant ?"),
                              ("compte Stripe de ton entreprise", "Ouvrir un accès en lecture ?"))[:OPEN_MAX]:
        assert (await _ask(subject=subject, question=question, options=PLAIN)).startswith("Asked")

    assert "decide this one yourself" in await _ask()
    assert len(reg.get_run("main-1").asking) == OPEN_MAX


@pytest.mark.parametrize(("message_id", "closes"), [pytest.param("answer", True, id="his-answer"), pytest.param(None, False, id="another-message")])
def test_his_message_under_the_answer_id_closes_the_question_and_reaches_the_run(monkeypatch, message_id, closes):
    install_provider(monkeypatch, _Resumable())
    use_policy(monkeypatch, messaging, agents={"main": "fresh-model"}, reasoning={"main": "high"}, providers={"fake": True})
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)
    register_run("main-1", name="main", provider="fake", agent="main", provider_session_id="vendor-main")
    question = OwnerQuestion(subject="site galaius.ai", question="Publier le site ?", options=OPTIONS, recommended=0, criticality="public", reason="public")
    reg.ask_owner("main-1", question)
    text = question.answer_text(QuestionAnswer(option=1))

    delivery = messaging.deliver_message("main-1", text, sender=reg.PERSON_SENDER, message_id=question.answer_id if message_id else None)
    again = messaging.deliver_message("main-1", text, sender=reg.PERSON_SENDER, message_id=question.answer_id) if closes else None

    assert delivery.state == "queued" and len(agent_queue.items("main-1")) == 1  # his answer reaches the run like any message of his
    assert (reg.get_run("main-1").asking == ()) is closes
    if again is not None:  # a retried tap is the same message: queued once
        assert again.repeated and len(agent_queue.items("main-1")) == 1


@pytest.mark.asyncio
async def test_a_question_about_our_own_tests_is_refused_with_what_to_do_instead(monkeypatch, reader):
    register_run("main-1", name="main")
    _asking(monkeypatch, "main-1")

    said = await _ask("prod", **OURS)

    assert said.startswith("ERROR: not asked") and "not his to answer" in said and "Check on a copy" in said
    assert reg.get_run("main-1").asking == () and reader.read == []   # code refused it: no model read it


FIRST, NEXT = "0b9d2c4e-7a51-4f3e-9c2a-5e8f1d6a3b71", "0b9d2c4e-7a51-4f3e-9c2a-5e8f1d6a3b72"


def _handed_over(monkeypatch) -> OwnerQuestion:
    """A run asked, then was cut and the next one took over, as a usage limit does."""
    register_run(FIRST, name="main", agent="main", provider="fake", session_id="web-pc", provider_session_id="vendor-1")
    question = OwnerQuestion(subject=SUBJECT, question="Supprimer la base preprod ?", options=OPTIONS, recommended=0, criticality="destructive", reason="irréversible")
    reg.ask_owner(FIRST, question)
    register_run(NEXT, name="main", session_id="web-pc", provider="fake", agent="main", provider_session_id="vendor-2")
    assert relations.succeed(FIRST, NEXT, cross_project=True)
    _asking(monkeypatch, NEXT)
    return question


@pytest.mark.asyncio
@pytest.mark.parametrize(("settled", "said_back"), [
    pytest.param(None, "still waiting for him", id="waiting"),
    pytest.param("withdrawn", "he did not answer", id="withdrawn"),
    pytest.param("answered", "B : Garder", id="answered"),
])
async def test_the_next_run_of_the_conversation_never_asks_it_again(monkeypatch, settled, said_back):
    question = _handed_over(monkeypatch)
    if settled == "withdrawn":
        assert reg.withdraw_questions(FIRST) == (question,)
    elif settled == "answered":
        with reg.record_lock(FIRST):
            reg.settle_question_locked(FIRST, question, question.answer_text(QuestionAnswer(option=1)))

    said = await _ask(question="On supprime maintenant la base de données preprod ?")

    assert said.startswith("ERROR: not asked: already asked") and said_back in said
    assert reg.get_run(NEXT).asking == ()
    assert len(reg.get_run(FIRST).asking) == (settled is None)


@pytest.mark.asyncio
async def test_another_conversation_of_the_same_computer_may_ask_the_same(monkeypatch):
    _handed_over(monkeypatch)
    register_run("other", name="main", session_id="web-pc")
    _asking(monkeypatch, "other")
    assert (await _ask()).startswith("Asked the owner")


def test_his_answer_to_a_run_handed_off_reaches_the_one_that_took_over(monkeypatch):
    install_provider(monkeypatch, _Resumable())
    use_policy(monkeypatch, messaging, agents={"main": "fresh-model"}, reasoning={"main": "high"}, providers={"fake": True})
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)
    question = _handed_over(monkeypatch)
    text = question.answer_text(QuestionAnswer(option=1))

    deliveries = [messaging.deliver_message(FIRST, text, sender=reg.PERSON_SENDER, message_id=question.answer_id) for _tap in range(2)]

    assert [delivery.state for delivery in deliveries] == ["queued", "queued"] and deliveries[1].repeated
    assert len(agent_queue.items(NEXT)) == 1 and agent_queue.items(FIRST) == []
    asked = reg.get_run(FIRST)
    assert asked.asking == () and [item.answer for item in asked.settled_questions] == [text]


@pytest.mark.asyncio
@pytest.mark.parametrize(("verdict", "posted", "said_back"), [
    pytest.param(QuestionVerdict(fault="not_his", why="test"), False, "not his to answer", id="not-his"),
    pytest.param(QuestionVerdict(fault="not_his", why="a review of ours: your coordinator decides it"), False, "your coordinator decides it", id="not-his-and-who-decides"),
    pytest.param(QuestionVerdict(fault="unclear", why="dis ce qu'est la preprod"), False, "dis ce qu'est la preprod", id="unclear"),
    pytest.param(QuestionVerdict(fault="effect", why="A et B sont inversés"), False, "A et B sont inversés", id="label-and-effect"),
    pytest.param(QuestionVerdict(fault="same", same=7), True, "Asked", id="names-no-question"),
    pytest.param(CatalogConnectionError("down"), True, "Asked", id="reader-down"),
    pytest.param(httpx.ReadTimeout("slow"), True, "Asked", id="reader-slow"),
])
async def test_every_question_is_read_cold_and_a_silent_reader_refuses_nothing(monkeypatch, reader, verdict, posted, said_back):
    register_run("main-1", name="main")
    _asking(monkeypatch, "main-1")
    reader.said = verdict

    said = await _ask()

    assert said_back in said and said.startswith("Asked") is posted
    assert len(reg.get_run("main-1").asking) == posted and len(reader.read) == 1


@pytest.mark.asyncio
async def test_the_card_is_in_the_language_he_writes(monkeypatch):
    register_run("main-1", name="main")
    _asking(monkeypatch, "main-1")
    with reg.record_lock("main-1"):
        reg.record_message_event_locked(from_run=reg.PERSON_SENDER, to_run="main-1", text="Can you clean the servers for me, please?", event_id="m1")
    assert "he writes to you in English" in await _ask()


# ---- a step he does holds its page as a news does (`galaius agents page`) --------------------------------------------


def _paged(capsys, **given) -> tuple[dict | None, str]:
    """(what the command printed, None when it refused; what it said of a refusal)."""
    try:
        agents_page(**given)
    except SystemExit as stopped:
        assert stopped.code == 1
        printed = capsys.readouterr()
        assert printed.out == ""
        return None, printed.err
    return json.loads(capsys.readouterr().out), ""


def test_a_step_page_keeps_its_files_as_a_news_does_and_tells_nobody(folder, capsys):
    (folder / "app.aab").write_bytes(b"signed")
    page, _ = _paged(capsys, **STEP, file=["app.aab", str(folder / "app.aab")])
    (kept,) = page["files"]
    assert (page["explanation"], page["link"], page["run"], page["late"]) == (*STEP.values(), "main-1", {})
    assert (kept["name"], kept["size"]) == ("app.aab", 6) and reg.RunFiles.path("main-1", kept["key"]).read_bytes() == b"signed"
    assert reg.RunFiles.handed_over("main-1", kept["key"], MACHINE) and SENT == [(kept["key"], b"signed")]
    assert reg.get_run("main-1").asking == ()


@pytest.mark.parametrize(("given", "why"), [
    ({"link": "https://app.example/plateform/"}, "nothing of this step"), ({"link": "http://play.example"}, "link: "), ({"explain": "x" * 4001}, "explanation: "),
    ({"file": ["missing.pdf"]}, "missing.pdf"), ({"file": [".env"]}, "hidden file"), ({"file": [f"{number}.pdf" for number in range(21)]}, "20 at most in one step")])
def test_a_step_page_that_does_not_open_is_refused_and_nothing_is_kept(folder, capsys, given, why):
    (folder / ".env").write_text("x")
    page, said = _paged(capsys, **given)
    assert page is None and said.startswith("ERROR: ") and why in said and not _kept() and not SENT


def test_only_a_file_needs_a_run_to_keep_it(folder, capsys, monkeypatch):
    (folder / "app.aab").write_bytes(b"signed")
    _asking(monkeypatch, None)
    monkeypatch.setattr(reg, "resolve_session_id", lambda *_args, **_named: None)
    assert _paged(capsys, **STEP)[0] == {"explanation": STEP["explain"], "link": STEP["link"], "files": [], "run": None, "late": {}}
    assert "no agent run to keep them" in _paged(capsys, file=["app.aab"])[1]


#: Owner 2026-12-29, six drawings on one board, « dis-moi le numéro que tu préfères »: « s'il y a un choix à faire à partir d'une image, je
#: dois manuellement écrire laquelle je préfère... ».
def _styles(folder: Path, count: int) -> list[dict]:
    for number in range(1, count + 1):
        (folder / f"style-{number}.png").write_bytes(f"drawing {number}".encode())
    return [{"label": f"Style {number}", "consequence": "Ton site prend ce dessin.", "picture": f"style-{number}.png"} for number in range(1, count + 1)]


async def _called(tool: str, **given) -> str:
    """As an agent calls it, through the tool's schema."""
    return str(await core.mcp._tool_manager.call_tool(tool, given))


TASTE = {"subject": DRAWN["subject"], "question": "Quel personnage veux-tu pour ton site ?", "recommended": 2, "criticality": "taste", "reason": "C'est ton image devant tes clients.",
         "explanation": DRAWN["explanation"]}


@pytest.mark.asyncio
async def test_each_of_six_drawings_is_an_answer_he_presses(folder):
    said = await _called("ask_owner", **TASTE, options=_styles(folder, 6), kind="one")
    (asked,) = reg.get_run("main-1").asking
    assert "Asked the owner" in said and len(asked.answers) == 6 and asked.his_taste
    assert [option.picture for option in asked.answers] == [file.key for file in asked.files]
    assert all(reg.RunFiles.handed_over("main-1", option.picture, MACHINE) for option in asked.answers)


@pytest.mark.asyncio
@pytest.mark.parametrize(("given", "why"), [
    pytest.param(lambda folder: {"options": [{key: value for key, value in style.items() if key != "picture"} for style in _styles(folder, 3)], "files": ["style-1.png"]}, "its own `picture`", id="one board"),
    pytest.param(lambda folder: {"options": [{**style, "picture": None} if at == 5 else style for at, style in enumerate(_styles(folder, 6))]}, "each has its picture", id="a fifth answer without one"),
    pytest.param(lambda folder: {"options": [*_styles(folder, 2), {"label": "Style 9", "consequence": "Ton site prend ce dessin.", "picture": "none.png"}]}, "none.png", id="a picture that is not there"),
    pytest.param(lambda folder: {"options": _styles(folder, 3), "kind": ""}, "kind: it shows pictures", id="pictures and no kind"),
    pytest.param(lambda folder: {"options": _styles(folder, 2), "kind": "shown"}, "tell_owner", id="a kind that is no question"),
    pytest.param(lambda folder: {"options": _styles(folder, 2), "kind": "approve"}, "an approval takes one", id="an approval of two"),
    pytest.param(lambda folder: {"options": [{key: value for key, value in style.items() if key != "picture"} for style in _styles(folder, 3)], "files": ["style-1.png"], "kind": "several"}, "its own picture", id="several without pictures"),
])
async def test_a_choice_by_eye_he_could_not_press_is_refused(folder, given, why):
    said = await _called("ask_owner", **TASTE, **{"kind": "one", **given(folder)})
    assert "ERROR: not asked" in said and why in said and reg.get_run("main-1").asking == ()


@pytest.mark.asyncio
@pytest.mark.parametrize(("given", "kind", "labels", "files"), [
    pytest.param(lambda folder: {"options": _styles(folder, 3), "kind": "several"}, "several", ["Style 1", "Style 2", "Style 3"], 3, id="several"),
    pytest.param(lambda folder: {"options": [{"consequence": "Il part sur ton site.", "cost": "rien"}], "files": [_styles(folder, 1)[0]["picture"]], "kind": "approve", "recommended": 0}, "approve",
                 ["Ça me va", "À changer"], 1, id="approve"),
    pytest.param(lambda folder: {"options": [{"label": "Sombre", "consequence": "Ton site est sombre.", "cost": "rien"}, {"label": "Clair", "consequence": "Ton site est clair.", "cost": "rien"}],
                                 "question": "Quelle couleur pour ton site ?", "subject": "Couleur de ton site", "recommended": 0, "explanation": "Tu as demandé une couleur pour ton site. Elle se voit sur toutes ses pages et se change plus tard."},
                 "one", ["Sombre", "Clair"], 0, id="words alone"),
])
async def test_a_question_says_what_it_asks_of_him(folder, given, kind, labels, files):
    said = await _called("ask_owner", **{**TASTE, **given(folder)})
    assert "Asked the owner" in said, said
    (asked,) = reg.get_run("main-1").asking
    assert (asked.kind, [option.label for option in asked.answers], len(asked.files)) == (kind, labels, files)


@pytest.mark.asyncio
@pytest.mark.parametrize(("news", "told"), [
    ("Six personnages sont prêts en images : dis-moi le numéro que tu préfères.", False),
    ("Six drawings are ready: tell me which one you prefer.", False),
    ("Six personnages sont prêts en images, celui du site est le 3.", True),
])
async def test_a_news_never_makes_him_write_which_picture_he_prefers(folder, news, told):
    _styles(folder, 1)
    said = await _tell("Personnage de ton site" if "sont" in news else "Drawings of your site", news, "OK", "asked_for", explanation=DRAWN["explanation"].replace(" ; tu en choisis un", "") if "sont" in news else TOLD, files=["style-1.png"])
    assert said.startswith("Told the owner") is told and ("use ask_owner" in said) is not told, said
    assert not told or reg.get_run("main-1").asking[0].kind == "shown"


# Owner 2026-12-29: an answer said « Le personnage 2 est choisi » beside a card that still asked him which one he preferred.
@pytest.mark.asyncio
async def test_a_choice_its_agent_took_in_his_place_is_written_on_the_question_and_never_asked_again(folder):
    await _called("ask_owner", **TASTE, options=_styles(folder, 6), kind="one")
    (asked,) = reg.get_run("main-1").asking

    said = await _called("decide_for_owner", question=f"question {asked.short}", option=1)
    again = await _called("ask_owner", **TASTE, options=_styles(folder, 6), kind="one")
    twice = await _called("decide_for_owner", question=asked.short, option=2)

    (closed,) = reg.get_run("main-1").settled_questions
    assert "Decided in his place: « Style 2 »" in said and reg.get_run("main-1").asking == ()
    assert closed.question == asked and closed.decided == 1 and closed.answer is None
    assert again.startswith("ERROR: not asked: already asked") and "decided in his place: Style 2" in again, again
    assert twice.startswith("ERROR: not decided") and "holds no open question" in twice


@pytest.mark.asyncio
@pytest.mark.parametrize(("asked", "named", "option", "why"), [
    pytest.param("destructive", None, 0, "is his alone", id="not-his-taste"),
    pytest.param("taste", None, 6, "has 6 answers", id="no-such-answer"),
    pytest.param("taste", "0000aaaa", 0, "holds no open question", id="no-such-question"),
    pytest.param("news", None, 0, "holds no open question", id="a-news"),
])
async def test_only_an_open_question_of_his_taste_is_decided_in_his_place(folder, asked, named, option, why):
    if asked == "taste":
        await _called("ask_owner", **TASTE, options=_styles(folder, 6), kind="one")
    elif asked == "news":
        assert (await _tell(*CHARTS)).startswith("Told")
    else:
        assert (await _ask(asked)).startswith("Asked")
    (held,) = before = reg.get_run("main-1").asking

    said = await _called("decide_for_owner", question=named or held.short, option=option)

    assert said.startswith("ERROR: not decided") and why in said, said
    assert reg.get_run("main-1").asking == before and reg.get_run("main-1").settled_questions == ()


def test_his_change_of_what_was_decided_reaches_the_run_once(monkeypatch):
    install_provider(monkeypatch, _Resumable())
    use_policy(monkeypatch, messaging, agents={"main": "fresh-model"}, reasoning={"main": "high"}, providers={"fake": True})
    monkeypatch.setattr(agent_queue, "ensure_dispatcher_locked", lambda *args, **kwargs: 1)
    register_run("main-1", name="main", provider="fake", agent="main", provider_session_id="vendor-main")
    question = OwnerQuestion(subject="site galaius.ai", question="Quel bleu pour le site ?", options=OPTIONS, recommended=0, criticality="public", reason="ton image", his_taste=True)
    reg.ask_owner("main-1", question)
    assert reg.decide_question("main-1", question.short, 0) == question
    text = question.answer_text(QuestionAnswer(option=1))

    first = messaging.deliver_message("main-1", text, sender=reg.PERSON_SENDER, message_id=question.answer_id)
    again = messaging.deliver_message("main-1", text, sender=reg.PERSON_SENDER, message_id=question.answer_id)

    assert first.state == "queued" and again.repeated and len(agent_queue.items("main-1")) == 1
    assert [item.decided for item in reg.get_run("main-1").settled_questions] == [0]   # what its agent took stays on record: his change is his message


# A close that makes the work wait for him, in prose only. Owner 2026-12-27, an answer ending « Es-tu d'accord ? » with no card:
# « je regarde pas toujours le chat. Là ya une question important que je pourrais ne pas voir »; 2026-12-29, a conversation
# reading « finished » on an answer ending « ton feu vert pour corriger »: « where a user, on a page would think "oh, what do i do now ?" ».

def _stop_hooks(turn: ClaudeTurnSettings) -> list[dict]:
    arguments = turn.arguments()
    return [hook for group in json.loads(arguments[arguments.index("--settings") + 1]).get("hooks", {}).get("Stop", []) for hook in group["hooks"]]


@pytest.mark.parametrize(("coordinator", "isolated", "fenced", "read"), [
    pytest.param(True, False, False, True, id="heads-its-conversation"),
    pytest.param(True, False, True, True, id="heads-it-in-a-fence"),
    pytest.param(False, False, False, False, id="launched-by-another-run"),
    pytest.param(True, True, False, False, id="community-agent"),
])
def test_a_close_that_waits_for_him_is_read_as_the_turn_ends_for_the_run_that_may_ask(monkeypatch, tmp_path, coordinator, isolated, fenced, read):
    """The one run that may ask him (`reg.may_ask`: no run launched it) has its closing message read as each turn ends, by its CLI's
    own small model, and sent back once when the work waits for him: its agent then files the question. No other run's close is."""
    monkeypatch.setattr(reg, "active_interpreter", lambda: sys.executable)
    fence = FenceSpec(working_directory=tmp_path, levels={"work": "write"}, start=tmp_path, state=tmp_path / "state") if fenced else None
    turn = agent_run.AheadLaunch.turn_arguments(ClaudeCodeProvider(), FIRST, fence, role="main", isolated=isolated, coordinator=coordinator)["turn"]
    checks = [hook for hook in _stop_hooks(turn) if hook["type"] == "prompt"]
    assert len(checks) == read
    assert any(hook["type"] == "command" for hook in _stop_hooks(turn)) is not fenced   # the runtime's own check needs its interpreter
    for check in checks:
        assert check["prompt"] == close_hook.WAITS_CHECK and check["timeout"] == close_hook.WAITS_SECONDS


def test_a_turn_sent_back_is_told_to_file_the_question_itself_once():
    """What the reader is asked, and what it sends back: the event of the ending is what it reads, a turn already sent back stands,
    a silent close stands, and the agent is told to ask with the context and the answers he presses, or to go on by itself."""
    asked, _, told = close_hook.WAITS_CHECK.partition("The reason: ")
    assert "$ARGUMENTS" in asked and "last_assistant_message" in asked and "stop_hook_active" in asked and NO_REPLY in asked
    assert '{"ok": true}' in asked and '{"ok": false, "reason":' in asked
    for word in ("`ask_owner`", "`explanation`", "answers they can press", "decide it yourself", NO_REPLY):
        assert word in told, word


def test_a_first_turn_and_a_resumed_one_both_know_whether_their_run_heads_its_conversation(monkeypatch, tmp_path):
    monkeypatch.setattr(reg, "active_interpreter", lambda: sys.executable)
    for coordinator in (True, False):
        launch = agent_run.ChildLaunch(provider=ClaudeCodeProvider(), cwd=str(tmp_path), environment={}, arguments={}, meshed=False, role="main", coordinator=coordinator)
        assert launch.command_arguments(FIRST, FIRST)["turn"].waits_check is coordinator


@pytest.mark.parametrize("last", ["J'attends ton feu vert pour corriger, d'abord en preprod.", "Es-tu d'accord ?", "Shall I publish the site?"])
def test_words_alone_never_make_a_question(last):
    """A question is one an agent asked (`reg.ask_owner`): nothing reads an ended run's answer to make one, so a version that
    arrives on a computer full of old conversations raises none, and reading the records again raises none."""
    register_run(FIRST, name="main", agent="main")
    reg.save_run(reg.get_run(FIRST).model_copy(update={"last": last, "status": "done", "finished_at": time.time() - 60, "exit_code": 0, "pid": None}))
    assert [run.asking for run in reg.list_runs() if run.run_id == FIRST] == [()]
    assert reg.get_run(FIRST).asking == () and not reg.questions_put(FIRST)
