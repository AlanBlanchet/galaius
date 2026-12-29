"""The cards a person gets when agents of a conversation of theirs stopped and no agent's turn can say so: they wait in this computer's
line, where a turn would wait too, or no model could start their turn.

Counted over seven days of one computer (2026-12-22 to 12-29): 147 times agents of a conversation waited over a minute to go on, 21 of
them past three quarters of an hour, the longest over three hours. Its coordinator, when at work, read a note (`SpawnLine.report_slow`);
the person read nothing, and asked whether nothing had been done all that time. A turn no model could start was told to nobody.

So this computer posts them itself, with no model: one news per conversation and kind on the run whose conversation it is, like any news
its coordinator tells (`registry.ask_owner`). Each stands while an agent it speaks of is still stopped, and leaves by itself once they
all went on (`leave`): read hours later, « nothing to do » about something over is noise. What it speaks of is kept in one shared state
(`Kept`), whose lock is never held while a run's record is written."""

import platform
import time
from collections.abc import Callable, Mapping
from typing import Literal

from galaius_core import OwnerQuestion
from galaius_core.locale import Locale
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from galaius.account.app_language import AppLanguage
from galaius.account.holdings import AccountHoldings
from galaius.agents import registry as reg

#: What stopped them: no memory left for one more agent, his subscription's usage spent, every place taken (each starts again by itself);
#: no model this computer can run for the agent (nothing starts it again but a press).
Cause = Literal["memory", "usage_limit", "place", "no_model"]
#: The waits he is told of: those he can end himself (another subscription). For a place or for memory the work starts again by itself and
#: his agents' list says who waits: a card about it, « you have nothing to do », asked him to read for nothing (2026-12-29).
TOLD: frozenset[Cause] = frozenset({"usage_limit"})
#: The same conversation held again in the line, its card gone, is told again after this long, never sooner. A refused turn has no such silence: nothing starts it.
AGAIN_SECONDS = 12 * 3600.0
STATE = "held-cards"

#: `{pc}`: this computer's name.
_WHY: dict[Locale, dict[Cause, str]] = {
    Locale.FR: {"memory": "la mémoire que le PC {pc} réserve aux agents est pleine", "usage_limit": "la limite d’usage de votre abonnement est atteinte",
                "place": "le PC {pc} fait déjà travailler autant d’agents qu’il le peut", "no_model": "aucun modèle qu’il peut utiliser n’est disponible sur le PC {pc}"},
    Locale.EN: {"memory": "the memory that {pc} keeps for agents is full", "usage_limit": "your subscription's usage limit is reached",
                "place": "{pc} already has as many agents at work as it can take", "no_model": "no model it can use is available on {pc}"},
}
_FREES: dict[Locale, dict[Cause, str]] = {
    Locale.FR: {"memory": "dès que d’autres agents ont fini et rendu leur mémoire", "usage_limit": "dès que votre abonnement répond de nouveau",
                "place": "dès qu’un autre agent a fini"},
    Locale.EN: {"memory": "as soon as other agents are done and give their memory back", "usage_limit": "as soon as your subscription answers again",
                "place": "as soon as another agent is done"},
}


class Standing(BaseModel):
    """One card on his screen, and the runs it speaks of: those still stopped."""

    model_config = ConfigDict(frozen=True)

    top: str
    #: `OwnerQuestion.id`.
    card: str
    cause: Cause
    runs: tuple[str, ...]

    @property
    def refused(self) -> bool:
        return self.cause == "no_model"


class Kept(BaseModel):
    """What this computer remembers of its cards: those standing, and each run whose turn no model could start, with when."""

    model_config = ConfigDict(frozen=True)

    standing: tuple[Standing, ...] = ()
    refused: Mapping[str, float] = Field(default_factory=dict)


def _read(raw: bytes | None) -> Kept:
    try:
        return Kept.model_validate_json(raw) if raw else Kept()
    except ValidationError:   # another version's: the cards it held stay until he reads them
        return Kept()


def _change(change: Callable[[Kept], Kept]) -> None:
    with reg.shared_state(STATE) as (raw, write, _keep):
        if (after := change(before := _read(raw))) != before:
            write(after.model_dump_json().encode())


def _short_name(node: str) -> str:
    """This computer's name as a card says it: its network's end and what follows its second word cut off. Whole, a long one is most of a
    card's words, and two news about different things then read as the same thing (`OwnerQuestion.same_thing`): the second erased the first."""
    return "-".join(node.split(".")[0].split("-")[:2])


def card(cause: Cause, held: int, language: Locale, *, pc: str = "") -> OwnerQuestion:
    """The news of `held` agents of one conversation stopped by `cause`, in `language`."""
    why, many, french = _WHY[language][cause].format(pc=_short_name(pc or platform.node())), held > 1, language == Locale.FR
    if cause == "no_model":
        if french:
            who = f"{held} agents de ce projet se sont arrêtés" if many else "Un agent de ce projet s’est arrêté"
            why = why.replace("qu’il peut", "qu’ils peuvent") if many else why
            return OwnerQuestion(criticality="news", subject="agent arrêté faute de modèle", question=f"{who} : {why}.",
                                 reason=f"{'Leur travail est gardé, mais ils ne repartent' if many else 'Son travail est gardé, mais il ne repart'} pas tout seul{'s' if many else ''}.",
                                 explanation="Dans cette conversation, appuyez sur « Reprendre » sur sa ligne. S’il s’arrête encore, regardez dans Organisation, "
                                             "page Abonnements, qu’un abonnement est connecté et permis.")
        who = f"{held} agents of this project stopped" if many else "An agent of this project stopped"
        return OwnerQuestion(criticality="news", subject="agent stopped without a model", question=f"{who}: {why.replace('it can', 'they can') if many else why}.",
                             reason=f"{'Their' if many else 'Its'} work is kept, but nothing starts {'them' if many else 'it'} again by itself.",
                             explanation="In this conversation, press « Resume » on its line. If it stops again, check in Organisation, "
                                         "Subscriptions page, that a subscription is connected and allowed.")
    frees = _FREES[language][cause]
    if french:
        spent = "\n\nPour ne pas attendre, choisissez un autre abonnement à côté de « Envoyer », si vous en avez un." if cause == "usage_limit" else ""
        return OwnerQuestion(criticality="news", subject="travail en attente dans ce projet",
                             question=f"{f'{held} agents de ce projet attendent' if many else 'Un agent de ce projet attend'} pour continuer : {why}.",
                             reason="Rien n’est perdu et vous n’avez rien à faire : le travail repart tout seul.",
                             explanation=f"{'Leurs tours sont gardés : ils partent tout seuls' if many else 'Son tour est gardé : il part tout seul'} {frees}.{spent}")
    spent = "\n\nNot to wait, choose another subscription beside « Send », if you have one." if cause == "usage_limit" else ""
    return OwnerQuestion(criticality="news", subject="work on hold in this project",
                         question=f"{f'{held} agents of this project wait' if many else 'An agent of this project waits'} to go on: {why}.",
                         reason="Nothing is lost and you have nothing to do: the work starts again by itself.",
                         explanation=f"{'Their turns are kept: they start by themselves' if many else 'Its turn is kept: it starts by itself'} {frees}.{spent}")


def carrier(run_id: str | None, session: str | None = None) -> reg.AgentRun | None:
    """The run whose conversation the person reads for `run_id` (a start with no record yet: the run that asked it): the top of its
    launch tree, else, asked from an editor's thread `session`, that thread's newest root run, as its news ride on (`telling_run`). None
    when no conversation of this computer's owner shows it: a run lent to or started by someone else, a program's own."""
    run = reg.get_run(reg.conversation_of(run_id)) if run_id is not None else next(
        (run for run in reversed(reg.list_runs(session_id=session)) if run.parent_run_id is None), None) if session is not None else None
    if run is None or run.kind != "process" or run.foreign or run.community is not None or AccountHoldings().others(run.session_id):
        return None
    return run


def _standing(kept: Kept, one: Standing) -> bool:
    """Whether `one` is still put to him: neither pushed out by newer news nor let go."""
    run = reg.get_run(one.top)
    return one in kept.standing and run is not None and any(question.id == one.card for question in run.asking)


def _speaks_of(one: Standing, runs: tuple[str, ...]) -> None:
    """The card `one` speaks of `runs` now: its words follow, in place, and nothing rings again."""
    reg.reword_question(one.top, one.card, card(one.cause, len(runs), AppLanguage.default().held() or Locale.EN))
    _change(lambda now: now.model_copy(update={"standing": tuple(other if other != one else one.model_copy(update={"runs": runs}) for other in now.standing)}))


def tell(top: reg.AgentRun, held: Mapping[str, Cause]) -> bool:
    """Tell of the runs `held`, each with what stopped it, on `top`: they join the card of their kind still standing there, else one is
    posted. False when nothing new was put to him: joined, or told the same within `AGAIN_SECONDS`. QuestionRefused when no record takes it."""
    causes = list(held.values())
    cause = max(dict.fromkeys(causes), key=causes.count)   # several at once: the one that holds most of them
    kept = _read(reg.shared_state_seen(STATE))
    before = next((one for one in kept.standing if one.top == top.run_id and one.refused == (cause == "no_model") and _standing(kept, one)), None)
    if before is not None:
        if (runs := tuple(dict.fromkeys((*before.runs, *held)))) != before.runs:
            _speaks_of(before, runs)
        return False
    news = card(cause, len(held), AppLanguage.default().held() or Locale.EN)
    try:
        reg.ask_owner(top.run_id, news, again_after=0.0 if cause == "no_model" else AGAIN_SECONDS)
    except reg.AlreadyPut:
        return False
    one = Standing(top=top.run_id, card=news.id, cause=cause, runs=tuple(held))
    _change(lambda now: now.model_copy(update={"standing": (*now.standing, one)}))
    return True


def note_refused(run_id: str) -> None:
    """No model could start `run_id`'s turn: told at this computer's next look (`tell_refused`), never by the turn's own dispatcher, whose
    lock on the run's record is held."""
    _change(lambda now: now.model_copy(update={"refused": {**now.refused, run_id: time.time()}}))


def tell_refused() -> list[str]:
    """Post the card of each run whose turn no model could start, at once: nothing starts it again. The conversations that got one."""
    kept = _read(reg.shared_state_seen(STATE))
    known = {run_id for one in kept.standing if one.refused for run_id in one.runs}
    tops: dict[str, tuple[reg.AgentRun, dict[str, Cause]]] = {}
    over: set[str] = set()
    for run_id, at in kept.refused.items():
        if _went_on(run_id, at) or (run_id not in known and (top := carrier(run_id)) is None):
            over.add(run_id)
        elif run_id not in known:
            tops.setdefault(top.run_id, (top, {}))[1][run_id] = "no_model"
    if over:
        _change(lambda now: now.model_copy(update={"refused": {run: at for run, at in now.refused.items() if run not in over or at != kept.refused[run]}}))
    told = []
    for top, held in tops.values():
        try:
            if tell(top, held):
                told.append(top.run_id)
        except reg.QuestionRefused:   # its record took nothing: tried again at the next look
            continue
    return told


def _went_on(run_id: str, at: float) -> bool:
    """Whether the run whose turn no model could start `at` works again, ended otherwise since, or gave its work to another."""
    run = reg.get_run(run_id)
    if run is None or run.working() or run.taken_by is not None:
        return True
    return run.status in reg.TERMINAL_STATUSES and (run.status != "failed" or (run.finished_at or 0.0) > at)


def leave(waits: Callable[[str], bool]) -> list[str]:
    """Take each card off his screen once every run it speaks of went on: none still `waits` in the line, none still stands refused; one
    some went on from speaks of the others. One no longer put to him is forgotten. The conversations a card left."""
    kept, gone = _read(reg.shared_state_seen(STATE)), []
    for one in kept.standing:
        still = tuple(run for run in one.runs if (run in kept.refused if one.refused else one.cause in TOLD and waits(run)))
        if (there := _standing(kept, one)) and still:
            if still != one.runs:
                _speaks_of(one, still)
            continue
        if there:
            reg.withdraw_question(one.top, one.card)
            gone.append(one.top)
        _change(lambda now, one=one: now.model_copy(update={"standing": tuple(other for other in now.standing if other != one)}))
    return gone
