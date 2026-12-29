"""The card a person gets when a conversation of theirs has been held a long while: its agents wait in this computer's line, and no
agent's turn can say so, since a turn would wait there too.

Counted over seven days of one computer (2026-12-22 to 12-29): 147 times agents of a conversation waited over a minute to go on, 26 of
them past half an hour, the longest over three hours. Its coordinator, when at work, read a note (`SpawnLine.report_slow`); the person
read nothing, and asked whether nothing had been done all that time.

So this computer posts it itself, with no model: one news on the run whose conversation it is, like any news its coordinator tells
(`registry.ask_owner`), once per conversation however many of its agents wait, and again only after `AGAIN_SECONDS`."""

import platform
from collections.abc import Sequence
from typing import Literal

from galaius_core import OwnerQuestion
from galaius_core.locale import Locale

from galaius.account.app_language import AppLanguage
from galaius.account.holdings import AccountHoldings
from galaius.agents import registry as reg

#: What holds them: no memory left for one more agent, his subscription's usage spent, every place taken.
Cause = Literal["memory", "usage_limit", "place"]
#: The same conversation held again is told again after this long, never sooner.
AGAIN_SECONDS = 12 * 3600.0

#: The words, true while it lasts and once it is over: a card is read hours later. `{pc}` this computer's name.
_WHY: dict[Locale, dict[Cause, str]] = {
    Locale.FR: {"memory": "la mémoire que le PC {pc} réserve aux agents était pleine", "usage_limit": "la limite d’usage de votre abonnement était atteinte",
                "place": "le PC {pc} faisait déjà travailler autant d’agents qu’il le peut"},
    Locale.EN: {"memory": "the memory that {pc} keeps for agents was full", "usage_limit": "your subscription's usage limit was reached",
                "place": "{pc} already had as many agents at work as it can take"},
}
_FREES: dict[Locale, dict[Cause, str]] = {
    Locale.FR: {"memory": "dès que d’autres agents ont fini et rendu leur mémoire", "usage_limit": "dès que votre abonnement répond de nouveau",
                "place": "dès qu’un autre agent a fini"},
    Locale.EN: {"memory": "as soon as other agents are done and give their memory back", "usage_limit": "as soon as your subscription answers again",
                "place": "as soon as another agent is done"},
}


def card(cause: Cause, held: int, language: Locale, *, pc: str = "") -> OwnerQuestion:
    """The news of `held` agents of one conversation kept waiting by `cause`, in `language`."""
    why, frees = _WHY[language][cause].format(pc=pc or platform.node()), _FREES[language][cause]
    if language == Locale.FR:
        who, theirs = (f"{held} agents de ce projet devaient continuer et n’ont pas pu", "Leur tour est gardé : ils partent") if held > 1 else (
            "Un agent de ce projet devait continuer et n’a pas pu", "Son tour est gardé : il part")
        return OwnerQuestion(criticality="news", subject="travail en attente dans ce projet", question=f"Le travail de ce projet a dû s’arrêter un long moment : {why}.",
                             reason="Rien n’est perdu et vous n’avez rien à faire : il repart tout seul.",
                             explanation=f"{who}, parce que {why}.\n\n{theirs} tout seuls {frees}." if held > 1 else f"{who}, parce que {why}.\n\n{theirs} tout seul {frees}.")
    who, theirs = (f"{held} agents of this project were to go on and could not", "Their turns are kept: they start") if held > 1 else (
        "An agent of this project was to go on and could not", "Its turn is kept: it starts")
    return OwnerQuestion(criticality="news", subject="work on hold in this project", question=f"This project's work had to stop for a long while: {why}.",
                         reason="Nothing is lost and you have nothing to do: it starts again by itself.",
                         explanation=f"{who}, because {why}.\n\n{theirs} by {'themselves' if held > 1 else 'itself'} {frees}.")


def carrier(run_id: str | None, session: str | None = None) -> reg.AgentRun | None:
    """The run whose conversation the person reads for `run_id` (a start with no record yet: the run that asked it): the top of its
    launch tree, else, asked from an editor's thread `session`, that thread's newest root run, as its news ride on (`telling_run`). None
    when no conversation of this computer's owner shows it: a run lent to or started by someone else, a program's own."""
    run = reg.get_run(reg.conversation_of(run_id)) if run_id is not None else next(
        (run for run in reversed(reg.list_runs(session_id=session)) if run.parent_run_id is None), None) if session is not None else None
    if run is None or run.kind != "process" or run.foreign or run.community is not None or AccountHoldings().others(run.session_id):
        return None
    return run


def tell(top: reg.AgentRun, causes: Sequence[Cause]) -> bool:
    """Post the card on `top`; False when its conversation was told the same within `AGAIN_SECONDS`. QuestionRefused when no record takes it."""
    language = AppLanguage.default().held() or Locale.EN
    cause = max(dict.fromkeys(causes), key=list(causes).count)   # several at once: the one that holds most of them
    try:
        reg.ask_owner(top.run_id, card(cause, len(causes), language), again_after=AGAIN_SECONDS)
    except reg.AlreadyPut:
        return False
    return True
