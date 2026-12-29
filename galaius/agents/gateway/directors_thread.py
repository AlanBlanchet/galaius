"""The thread the directors of a project share, on this PC (`/v1/machines/runs/{run}/directors`). Owner 2026-12-27: « we should have the
directors for those, for the project, they're the ones who decide, with each director knowing what is happening, as if they were in a
meeting, and for subjects they may be responsible, they have their word to say ».

New work the agent heading a conversation gives a director, by a start or by a message, is an ask that stands there (`Ask.given`, the one way
in for both). The directors it concerns are asked their word by runs of their own reporting to the one who has the work (`Ask.gather`), which
starts at once and gets each word as a message. Only an ask nobody can take back (`HardToUndo`) waits for them: its owner then starts nobody
before each has spoken, or ended without a word, and before it said what it decided (`held`). No clock: what ends a wait is an entry of the
thread or the end of a run. A server that cannot be reached holds nothing; an ask it did not take is said to who gives the work.

Each of them reads what it has not read as a turn of it starts and with each message (`DirectorsThread.said`), kept as read once that turn
runs (`told`)."""

import logging
import time
import uuid
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, ClassVar, Literal, Self
from uuid import UUID

import httpx
from galaius_core.locale import Locale
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from galaius.account.app_language import NAMES, AppLanguage
from galaius.agents.catalog.connection import CatalogConnection, CatalogConnectionError
from galaius.agents.gateway.run_pass import PassRefused, RunPasses
from galaius.agents.gateway.project_team import ProjectTeams
from galaius.lazy import deferred

if TYPE_CHECKING:
    from galaius.agents.messaging import Asker
    from galaius.agents.policy import Policy
    from galaius.agents.registry import AgentRun

#: What reads this module as it loads, read at its first use.
direction = deferred("galaius.agents.gateway.direction")
reg = deferred("galaius.agents.registry")
relations = deferred("galaius.agents.catalog.relations")
lines = deferred("galaius.agents.spawn_line")
queue = deferred("galaius.agents.agent_queue")
messaging = deferred("galaius.agents.messaging")
logger = logging.getLogger(__name__)

#: Seconds one request may take: a card is written while its turn waits.
SECONDS = 4.0
#: The same for an ask to write and for what holds a start: a server starting again answers its first requests in more than `SECONDS`.
START_SECONDS = 15.0
#: The longest sentence an ask takes, as its server reads it.
SENTENCE_MAX = 300
#: What opens, under its task, the lines about its ask of the director who has the work.
NOTE = "\n\n[The directors' thread"
#: What every director is told of the numbers it reads here: the person is shown none.
UNNUMBERED = "In what the person reads, there or in a message, name the thing asked in their words, never by its number."
#: The role heading a conversation (`messaging.Asker.COORDINATOR`).
HEAD = "main"
#: What stands before an ask's sentence in the title of a run asked its word.
ASKED = {Locale.EN: "Opinion asked: ", Locale.FR: "Avis demandé : "}
#: What work does that nobody can take back, the one reason it waits for the word of those it concerns: money is spent, something is published or
#: sent outside, something is deleted for good, a client's file is changed.
HardToUndo = Literal["money", "public", "deletion", "client_file"]


class Unreached(ValueError):
    """The thread could not be read or written now: the words say why."""


class AskRefused(ValueError):
    """New work that does not go as it was said: nothing is written nor sent, the words say why."""


class Concerned(BaseModel):
    model_config = ConfigDict(frozen=True)

    role: str | None = None
    name: str
    #: The run asked its word; None: nobody asked it yet.
    run: str | None = None
    spoke: bool = False

    def said(self) -> str:
        return f"{' '.join(self.name.split())[:80]} ({self.role})"


class OwnedAsk(BaseModel):
    """An ask whose work the run's agent has."""

    model_config = ConfigDict(frozen=True)

    id: UUID
    seq: int
    sentence: str
    project: UUID
    #: Why its work waits for them; None: it does not.
    hard_to_undo: str | None = None
    decided: bool = False
    concerned: tuple[Concerned, ...] = ()

    def silent(self) -> list[Concerned]:
        """Those it concerns who did not say their word yet."""
        return [one for one in self.concerned if not one.spoke]


class ProjectThread(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: UUID
    name: str
    #: Its person's own project: the thread of one shared with them is read, never written.
    may_write: bool = True
    #: What the run has not read, the newest of it, each on one line.
    unread: tuple[str, ...] = ()
    #: How many more it has not read, older.
    older: int = 0
    last: int = 0


class DirectorsThread(BaseModel):
    """The thread as run `run` finds it: what it has not read, and the asks it has the work of. Empty on a PC linked to no server, a server
    without threads, a conversation in no project, or an agent that is neither the main one nor a director."""

    model_config = ConfigDict(frozen=True)

    projects: tuple[ProjectThread, ...] = ()
    asks: tuple[OwnedAsk, ...] = ()

    #: What this process put before a run, by run and project, until that turn runs (`told`).
    _shown: ClassVar[dict[str, dict[UUID, int]]] = {}

    @staticmethod
    def sent(method: str, run_id: str, path: str = "", *, body: dict[str, Any] | None = None, proven: bool = True, seconds: float = SECONDS, **params: str | None) -> httpx.Response | None:
        """The server's answer about run `run_id`, asked on its own pass (`proven`) or on this PC's token; None: no server, or one that gives no
        passes. Unreached: no answer now."""
        try:
            if (connection := CatalogConnection.linked()) is None:
                return None
            headers = {}
            if proven:
                if (held := RunPasses(connection=connection).of(run_id)) is None:
                    return None
                headers = {"Authorization": f"Bearer {held}"}
            with connection.connect() as client:
                def ask() -> httpx.Response:
                    return client.request(method, f"/v1/machines/runs/{run_id}/directors{path}", params={key: value for key, value in params.items() if value is not None},
                                          json=body, headers=headers, timeout=seconds)
                return RunPasses.settled(ask) if proven else ask()
        except (httpx.HTTPError, CatalogConnectionError, PassRefused, OSError, ValueError) as error:
            raise Unreached(f"the directors' thread could not be reached ({str(error)[:160] or type(error).__name__})") from error

    @classmethod
    def read(cls, run: "AgentRun | str | None", project: UUID | None = None, *, seconds: float = SECONDS) -> Self:
        """As `run` finds it now: its record, or its id. `project`: the one its start named, for a run its server does not know yet."""
        run = reg.get_run(run) if isinstance(run, str) else run
        if run is None:
            return cls()
        answer = cls.sent("GET", run.run_id, proven=False, seconds=seconds, project=None if project is None else str(project), role=run.agent, conversation=reg.conversation_of(run.parent_run_id or run.run_id))
        if answer is None or answer.status_code == 404:
            return cls()
        if answer.status_code != 200:
            raise Unreached(f"the directors' thread could not be read (HTTP {answer.status_code})")
        try:
            return cls.model_validate_json(answer.content)
        except ValidationError as error:
            raise Unreached("the directors' thread is not one this galaius reads") from error

    @classmethod
    def said(cls, run: "AgentRun", project: UUID | None = None) -> str:
        """What the card of a turn of `run` says of it: what that run has not read; "" when nothing is new. From the record handed in: a first
        turn's card is drawn before it can be read back."""
        found, shown = cls.read(run, project), cls._shown.setdefault(run.run_id, {})
        said = []
        for each in found.projects:
            shown[each.id] = each.last
            if each.unread:
                older = f"; {each.older} older ones: directors_read" if each.older else ""
                said.append(f"The directors' thread of « {' '.join(each.name.split())[:80]} », new to you{older}:\n" + "\n".join(each.unread))
        return "\n".join(said)

    @classmethod
    def told(cls, run_id: str) -> None:
        """Run `run_id` has before it what its card said (`said`), its turn running: kept as read. A failure leaves it unread: said again."""
        for project, last in cls._shown.pop(run_id, {}).items():
            if last:
                try:
                    cls.sent("POST", run_id, "/read", body={"project": str(project), "upto": last})
                except Unreached as error:
                    logger.info("run %s: what it read of the directors' thread is not kept (%s)", run_id[:8], error)


def directs(policy: "Policy", role: str | None, head: str) -> bool:
    """Whether `role` is a director: of the direction, or leading someone in the company's chart, below the agent heading a conversation."""
    return role is not None and role != head and policy.catalog is not None and (policy.directs(role) or direction.Drawing.chart(policy, head).leads(role))


class Ask(BaseModel):
    """An ask that stands in the thread, carried by the start or the message giving its work: whom to ask their word once a run has it."""

    model_config = ConfigDict(frozen=True)

    id: UUID
    seq: int
    #: The run that asked, heading its conversation.
    by: str
    owner: str
    sentence: str
    #: What the one who has the work was told, whole.
    brief: str
    concerned: tuple[str, ...] = ()
    hard_to_undo: HardToUndo | None = None

    #: Said to the agent heading a conversation that starts a director without it.
    NEEDED: ClassVar[str] = ("say the ask in one sentence for the thread the directors of this project share, where the person reads it, in the language of his app: "
                             "ask=\"…\" (in a terminal: --ask \"…\"), and each other director in whose subject it sets or changes something: concerns=[roles] (--concerns role, repeated)")
    #: Added to the answer of a message it sends a director without it.
    NEW_WORK: ClassVar[str] = "If this gives new work, send it with ask=\"one sentence\" (--ask) and concerns=[each other director in whose subject it sets or changes something] (--concerns): the directors' thread keeps it."

    @classmethod
    def given(cls, asker: "Asker", policy: "Policy", role: str | None, task: str, ask: str | None, concerns: Sequence[str], hard_to_undo: HardToUndo | None = None, *,
              project: str | None = None, message: bool = False, elsewhere: bool = False) -> tuple[Self | None, str]:
        """(the ask written for new work `asker` gives an agent of `role`, None when none is; what that agent is told: `task`, and where its ask
        stands). One way in for a start and for a message (`message`: a precision or an answer needs none). `elsewhere`: on another PC, where whom it concerns is asked as that agent first
        starts someone (`held`). ValueError: why it is refused."""
        ask = " ".join((ask or "").split())
        heads = asker.role == asker.COORDINATOR and asker.outside != "person" and asker.run_id is not None
        if not heads or not directs(policy, role, asker.COORDINATOR):
            if ask or concerns or hard_to_undo:
                raise AskRefused("ask, concerns and hard_to_undo go with the work the agent heading a conversation gives a director: leave them out")
            return None, task
        if len(ask) > SENTENCE_MAX:
            raise AskRefused(f"the ask is one sentence of {SENTENCE_MAX} characters at most ({len(ask)} here): the task holds the rest")
        if not ask:
            if concerns or hard_to_undo:
                raise AskRefused(cls.NEEDED)
            if message:
                return None, task
            try:
                if any(each.may_write for each in DirectorsThread.read(asker.run_id, seconds=START_SECONDS).projects):
                    raise AskRefused(cls.NEEDED)
            except Unreached as error:
                logger.info("the start of %s goes without an ask: %s", role, error)
            return None, task
        others = tuple(dict.fromkeys(each for each in concerns if each != role))
        identity = uuid.uuid5(UUID(asker.run_id), "\n".join((role, ask, *sorted(others), *filter(None, (hard_to_undo,)))))
        try:
            answer = cls._sent(asker.run_id, {"id": str(identity), "owner": role, "concerned": list(others), "sentence": ask, "project": project}
                               | ({"hard_to_undo": hard_to_undo} if hard_to_undo else {}))
        except Unreached as error:   # never given in silence without its ask: who gives it says which
            raise AskRefused(f"{error}: nothing was given. Give it again; if the thread still does not answer, give it without ask and concerns") from error
        said = cls._answer(answer)
        if said is None:   # a conversation in no project, someone else's project, a server without threads
            return None, task
        found = cls(id=identity, seq=said, by=asker.run_id, owner=role, sentence=ask, brief=task, concerned=others, hard_to_undo=hard_to_undo)
        return found, f"{task}{found._note(elsewhere)}"

    @classmethod
    def joined(cls, asker: "Asker", policy: "Policy", role: str | None, run_id: str, concerns: Sequence[str]) -> Self:
        """The latest ask whose work run `run_id` has, for the directors `asker`, who gave it, had not named: `gather` asks them their word while the
        work goes on. ValueError: why none is asked."""
        if asker.role != asker.COORDINATOR or asker.outside == "person" or asker.run_id is None or not directs(policy, role, asker.COORDINATOR):
            raise AskRefused("concerns goes with the work the agent heading a conversation gives a director: leave it out")
        if wrong := [each for each in concerns if each == role or not directs(policy, each, asker.COORDINATOR)]:
            raise AskRefused(f"no other director of the company: {', '.join(wrong)}. concerns takes their roles")
        try:
            asks = DirectorsThread.read(run_id, seconds=START_SECONDS).asks
        except Unreached as error:
            raise AskRefused(f"{error}: nothing was sent. Send it again") from error
        if not asks:
            raise AskRefused(cls.NEEDED)
        ask, run = max(asks, key=lambda one: one.seq), reg.get_run(run_id)
        known = {one.role for one in ask.concerned}
        return cls(id=ask.id, seq=ask.seq, by=asker.run_id, owner=role or "", sentence=ask.sentence, brief=(run.task if run is not None else "").partition(NOTE)[0],
                   concerned=tuple(dict.fromkeys(each for each in concerns if each not in known)), hard_to_undo=ask.hard_to_undo)

    def left_out(self, run_id: str, *, started: bool = True) -> str:
        """Under the answer of a start or a message that named no other director: who they are and how one is still asked its word; the card says what
        each answers for. "" when it named one, or when there is nobody else. `started`: False while run `run_id` waits for its place."""
        if self.concerned:
            return ""
        from galaius.agents.run import load_policy   # noqa: PLC0415 — circular: the launcher starts what carries an ask
        try:
            teams = ProjectTeams.read(reg.conversation_of(self.by)).projects
        except ValueError as error:
            logger.info("ask %s: the company's directors are said, the project's team was not read: %s", self.seq, error)
            teams = ()
        if not (others := direction.subjects(load_policy(), HEAD, teams, but=(self.owner,))):
            return ""
        return (f"\nYou named no other director for entry {self.seq}, as for most ordinary work. Should its result set or change something one of them answers for "
                f"({', '.join(others)}), ask its word {'now, the work goes on meanwhile' if started else 'once that run has started'}: "
                f"agent_send(run_id=\"{run_id}\", message=\"why\", concerns=[\"role\"], fyi=true) (in a terminal: galaius agents send {run_id} \"why\" --concerns role --fyi).")

    @staticmethod
    def _sent(run_id: str, body: dict[str, Any]) -> httpx.Response | None:
        """The ask sent, once more when nothing answered: the same entry under its id, however many times it is sent."""
        try:
            return DirectorsThread.sent("POST", run_id, "/asks", body=body, seconds=START_SECONDS)
        except Unreached:
            return DirectorsThread.sent("POST", run_id, "/asks", body=body, seconds=START_SECONDS)

    @staticmethod
    def _answer(answer: httpx.Response | None) -> int | None:
        """The number of the entry written; None: there is no thread here. ValueError: refused, in the server's words."""
        if answer is None or answer.status_code == 404:
            return None
        try:
            body = answer.json()
        except ValueError:
            body = {}
        if answer.status_code in (200, 201):
            return int(body["seq"])
        if body.get("code") in ("no_project", "read_only"):
            return None
        raise AskRefused(body.get("detail") or body.get("error") or body.get("message") or f"the directors' thread refused this ask (HTTP {answer.status_code})")

    def _note(self, elsewhere: bool = False) -> str:
        """What the director who has the work reads under its task."""
        others = ", ".join(self.concerned)
        head, said = f"{NOTE}, entry {self.seq}: « {self.sentence} ». {UNNUMBERED} The work is yours.", f"directors_say(kind=\"decided\", about={self.seq})"
        if self.concerned and self.hard_to_undo:
            when = "asked as you first start one of your people, a start that then waits for them" if elsewhere else "asked before the work starts"
            return (f"{head} It cannot be taken back ({self.hard_to_undo}): these directors have their word to say first, {when}: {others}. Each one's report comes to you by itself: "
                    f"end your turn meanwhile; an objection is yours to answer, by what you decide. Then say what you decided and why, in one sentence: {said}. You start nobody before that.]")
        joins = (f"Asked their word meanwhile: {others}. It comes to you by itself, as a message, or as you start someone: wait for none of it; an objection is yours to answer, by what you change or by "
                 "why you do not." if self.concerned else "No other director is concerned.")
        return f"{head} Start now. {joins} Say what you decided and why, in one sentence, as soon as you know it: {said}.]"

    def word(self, owner: str) -> str:
        """What a director it concerns is asked. Its first line is this work's title on the person's pages: in his language, and
        said as a question, never as an order to do it."""
        language = AppLanguage.default().held()
        said = f", in {NAMES[language]}" if language is not None else ""
        brief = f"\n\nWhat {self.owner} was told:\n{self.brief}" if self.brief else ""
        when = "before any work starts" if self.hard_to_undo else "while the work starts"
        return (f"{ASKED[language or Locale.EN]}{self.sentence}\n\nYour word is asked on this in the directors' thread (entry {self.seq}), {when}. {self.owner} (run {owner[:8]}) has the work.\n"
                f"Judge it from what you answer for: read what you need, change nothing, start nobody. Then say your word once: directors_say(about={self.seq}, kind=\"agreed\", or \"objection\" with "
                f"what is wrong and what would settle it, or \"word\" for anything they should know), one plain sentence{said}. {UNNUMBERED} Your report is that same sentence.{brief}")

    def gather(self, owner: str, asker: "Asker") -> dict[str, str]:
        """Each director it concerns that nobody asked yet, asked its word for run `owner`, which has the work: by its idle run of the conversation, else by one of its own
        started for it, reporting to `owner`. The run of each asked now, by role. Never raises, whatever went wrong: `owner` is at work, and its asker
        told of a failure would give the work twice. `owner` is told of whoever could not be asked, so it never waits for that word; asked again when
        it first starts someone (`held`)."""
        if not self.concerned:
            return {}
        asked, done, failed = {}, set(), ""
        try:
            with reg.shared_state(f"directors-{self.id}"):   # the start and the hold never ask the same one twice
                there = next((one for one in DirectorsThread.read(owner, seconds=START_SECONDS).asks if one.id == self.id), None)
                done = {one.role for one in there.concerned if one.run or one.spoke} if there is not None else set()
                for role in self.concerned:
                    if role not in done:
                        asked[role] = lines.SpawnLine.here().asked_apart(self._spawn(role, owner, asker))
                        self._started(role, asked[role], owner)
        except Exception as error:   # noqa: BLE001 — whatever it is, the work is given: said to the one who has it, never raised to who gave it
            failed = str(error)[:200] or type(error).__name__
            logger.warning("ask %s: not every director it concerns was asked", self.seq, exc_info=True)
        if missing := [role for role in self.concerned if role not in done and role not in asked]:
            self._unasked(owner, missing, failed)
        return asked

    def _unasked(self, owner: str, missing: Sequence[str], why: str) -> None:
        said = (f"{', '.join(missing)} could not be asked a word on entry {self.seq} of the directors' thread ({why}): none is coming. Decide without it, "
                "and say so in your decision.")
        try:
            messaging.deliver_message(owner, said, sender=reg.SPAWN_LOST_SENDER, message_id=f"directors-unasked-{self.id}")
        except (OSError, RuntimeError, ValueError) as error:
            logger.warning("ask %s: run %s is not told: %s", self.seq, owner[:8], error)

    def _spawn(self, role: str, owner: str, asker: "Asker"):
        run = reg.get_run(owner)
        if run is None:
            raise ValueError(f"run {owner[:8]}, which has the work, has no record yet")
        spawn = lines.Spawn(task=self.word(owner), cwd=run.cwd or ".", agent=role, parent_run_id=owner, session_id=run.session_id, asker=asker,
                            yields=self.hard_to_undo is None)
        found = spawn.relation()
        return spawn if found is None or found[1] is not None else spawn.model_copy(update={"holder": True, "fresh": True})

    def _started(self, role: str, run: str, owner: str) -> None:
        """The server told which run says `role`'s word, on the pass of whichever of the two is at work."""
        by = self.by if (head := reg.get_run(self.by)) is not None and head.working() else owner
        for _ in range(3):
            try:
                answer = DirectorsThread.sent("PUT", by, f"/asks/{self.id}/concerned", body={"role": role, "run": run})
                if answer is None or answer.status_code < 500:
                    return
            except Unreached as error:
                logger.warning("ask %s: the run of %s is not said yet: %s", self.seq, role, error)
            time.sleep(1.0)


def over(run_id: str) -> bool:
    """Whether the run asked its word will say none any more: no turn of it runs, waits or is about to."""
    if reg.in_line(run_id):
        return False
    live = relations.live(run_id)
    run = reg.get_run(live)
    if run is None:
        return not reg.in_line(live)
    return not run.working() and not any(item.state in ("pending", "running") for item in queue.items(live))


def held(policy: "Policy", asker: "Asker") -> str | None:
    """Why the run asking may start nobody yet: an ask nobody can take back, whose work it has, waits for a director's word, or for its own
    decision. None: nothing holds it. Whoever was asked nothing yet, on any ask of its, is asked now."""
    if asker.run_id is None or asker.role == asker.COORDINATOR or not directs(policy, asker.role, asker.COORDINATOR):
        return None
    try:
        asks = DirectorsThread.read(asker.run_id, seconds=START_SECONDS).asks
    except Unreached as error:
        logger.warning("run %s starts its people without the directors' thread: %s", asker.run_id[:8], error)
        return None
    for ask in asks:
        silent, now = ask.silent(), {}
        if unasked := not ask.decided and any(one.run is None for one in silent):
            now = Ask(id=ask.id, seq=ask.seq, by=asker.run_id, owner=asker.role or "", sentence=ask.sentence, brief="",
                      hard_to_undo=ask.hard_to_undo, concerned=tuple(one.role for one in silent if one.role)).gather(asker.run_id, asker)
        if ask.hard_to_undo is None or not ask.concerned:
            continue
        if unasked:
            try:   # who gave the work may have asked them meanwhile
                silent = next((one.silent() for one in DirectorsThread.read(asker.run_id, seconds=START_SECONDS).asks if one.id == ask.id), silent)
            except Unreached as error:
                logger.info("run %s: %s", asker.run_id[:8], error)
        # One nobody could ask is waited for by nothing.
        waiting = [one for one in silent if (run := one.run or now.get(one.role or "")) is not None and not over(run)]
        about = f"entry {ask.seq} of the directors' thread, « {ask.sentence} »"
        if waiting:
            return (f"your people do not start yet: {', '.join(one.said() for one in waiting)} did not say a word yet on {about}. Each one's report comes to you by itself: "
                    "do what needs nobody else, or end your turn")
        if not ask.decided:
            return f"your people do not start yet: say first what you decided on {about}, and why, in one sentence: directors_say(kind=\"decided\", about={ask.seq})"
    return None
