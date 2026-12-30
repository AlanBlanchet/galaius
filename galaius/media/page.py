"""What the person opens of a thing an agent puts to him, besides its one line: an explanation, a link, files. Checked and kept by the one
code here, whatever the thing is: a news (`tell_owner`), a step only he can do (`galaius agents page`)."""

import re
from collections.abc import Iterable
from typing import Self
from urllib.parse import urlsplit

from galaius_core import NEWS_FILES_MAX, NewsFile, OwnerQuestion
from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model

from galaius.account.caller import Caller
from galaius.agents import messaging
from galaius.agents import registry as reg
from galaius.machine.connection.store import MachineFile
from galaius.media.files import NewsFiles

#: Where the app stands on its server: a link that ends there opens it on whatever it shows first.
APP_PATHS = frozenset({"", "/plateform"})
#: A news' own bounds on the two it is given as words (`OwnerQuestion`): read off it, never written again.
_AsTold = create_model("_AsTold", **{name: (OwnerQuestion.model_fields[name].annotation, OwnerQuestion.model_fields[name]) for name in ("explanation", "link")})


def telling_run() -> str | None:
    """The run a news item is posted on: the asking run, else (his editor session's coordinator, which has no record of its own)
    that session's newest root run, so it reaches his bell, phone and chats like any run's news, its card in that conversation;
    his reply reaches that run quoting the news (`OwnerQuestion.answer_text`). None when neither exists. Owner 2026-12-09:
    « Most messages I have not seen from the agents … It never gets up to me »: every editor coordinator was refused here."""
    if (run_id := messaging.asking_run()) is not None or Caller.serves_none():
        return run_id
    session = reg.resolve_session_id(cli_harness=True)  # his editor's own thread id (`Caller.THREAD`), sent by its relay
    roots = [run for run in reg.list_runs(session_id=session) if run.parent_run_id is None] if session is not None else []
    return roots[-1].run_id if roots else None


def _bare(link: str) -> bool:
    """Whether `link` is the app's own address and names nothing in it (the server this computer is linked to)."""
    try:
        app, asked = urlsplit(MachineFile.read(MachineFile.default_config_path()).server_url), urlsplit(link.strip())
    except (OSError, ValueError):
        return False
    return asked.hostname == app.hostname and asked.path.rstrip("/") in APP_PATHS and not asked.query and not asked.fragment


def said_wrong(error: ValidationError, whole: str) -> tuple[str, ...]:
    """What is wrong with each field, by its name (`whole`: with none in particular)."""
    return tuple(f"{'.'.join(map(str, problem['loc'])) or whole}: {problem['msg']}" for problem in error.errors())


#: Fewer words than this explain nothing to someone who saw none of the work.
CONTEXT_WORDS = 12
#: What is judged by looking at it: a card that speaks of one shows it.
_LOOKED_AT = re.compile(r"(?i)\b(?:images?(?! (?:docker|disque|système|disk|iso)\b)|pictures?|photos?|planches?|maquettes?|mock-?ups?|visuels?|dessins?|drawings?|"
                        r"croquis|sketch(?:es)?|illustrations?|affiches?|posters?|logos?|ic[oô]nes?|icons?|personnages?|characters?|captures? d['’]écran|screenshots?|"
                        r"vid[ée]os?|animations?|th[èe]mes?|palettes?|polices? de caract[èe]res?|fonts?|chartes? graphiques?|bandes? dessin[ée]es?)\b|"
                        r"\b[\w-]+\.(?:png|jpe?g|webp|gif|svg|pdf|mp4|mov|webm|glb|pptx?|docx?|xlsx?)\b")


def without_context(explanation: str | None, words: str, link: str | None, files: Iterable[str]) -> tuple[str, ...]:
    """Why he could not understand a card from the card alone (owner 2026-12-29, asked to pick among six drawings the card did not show: « il
    faut un contexte », « aucune image donc je peux pas savoir »). `words`: what its line and its answers say."""
    problems = ()
    if len((explanation or "").split()) < CONTEXT_WORDS:
        problems += (f"explanation: the context, {CONTEXT_WORDS} words at least, for someone who saw nothing of your work: which request of his this comes from, what the thing is, "
                     "what each answer or this result changes for him",)
    if link is None and not tuple(files) and (seen := _LOOKED_AT.search(words)):
        problems += (f"files: it speaks of « {seen.group()} » and he sees none on it: attach it (each choice as he will tell them apart), or give the https page that shows it",)
    return problems


_PICTURE = re.compile(r"(?i)\.(?:png|jpe?g|webp|gif|svg|avif)$")
#: A news that asks him to say which one he prefers.
_PICKS = re.compile(r"(?i)\b(?:lequel|laquelle|lesquel(?:le)?s)\b.{0,30}\b(?:pr[ée]f[èe]re|veux|voulez|choisi|pla[iî]t|garde)|"
                    r"\b(?:dis|dites|donne|donnez|indique|r[ée]ponds?|r[ée]pondez|[ée]cris)\b.{0,30}\b(?:num[ée]ro|lequel|laquelle|celui|celle)\b|\bchoisis(?:sez)?\b|"
                    r"\b(?:tell me|say|answer with|reply with|write)\b.{0,25}\b(?:which|number|the one)\b|\b(?:you |to )?(?:pick|choose)\b.{0,20}\b(?:one|which|number)\b|"
                    r"\bwhich (?:one )?(?:do|would|did) you (?:prefer|want|like)\b")


def is_picture(path: str) -> bool:
    return _PICTURE.search(path) is not None


def picks_by_hand(words: str, files: Iterable[str]) -> tuple[str, ...]:
    """Why a news is the question it asks: shown pictures, he would have to write which one he prefers (owner 2026-12-29: « s'il y a un choix à
    faire à partir d'une image, je dois manuellement écrire laquelle je préfère »)."""
    if not any(map(is_picture, files)) or not (asked := _PICKS.search(words)):
        return ()
    return (f"« {asked.group()} »: he would have to write his choice: use ask_owner, criticality « taste », one option per picture with its own `picture`, "
            "so he presses the one he prefers",)


def page_problems(link: str | None, files: Iterable[str], thing: str) -> tuple[str, ...]:
    """Why he could not open the page of `thing` (« news », « step »), before any file is read."""
    count, problems = len(tuple(files)), ()
    if link is not None and _bare(link):
        problems += (f"link: the app's own address shows him nothing of this {thing}: give the page it is about, or no link",)
    if count > NEWS_FILES_MAX:
        problems += (f"files: {count}, {NEWS_FILES_MAX} at most in one {thing}",)
    return problems


class StepPage(BaseModel):
    """The page of a step he is asked to do, checked, its files kept: what the ledger of his requests writes beside the step."""

    model_config = ConfigDict(frozen=True)

    explanation: str | None = None
    link: str | None = None
    files: tuple[NewsFile, ...] = ()
    #: The run that keeps `files`; None: there are none.
    run: str | None = None
    #: Each file Galaius does not hold yet, by name, and why: it goes on being sent.
    late: dict[str, str] = Field(default_factory=dict)

    @classmethod
    def keep(cls, explanation: str | None, link: str | None, files: tuple[str, ...]) -> Self:
        """ValueError, OSError: why nothing of it is kept."""
        if (no_one := messaging.no_one()) is not None:
            raise ValueError(no_one)
        try:
            told, problems = _AsTold(explanation=explanation, link=link), ()
        except ValidationError as error:
            told, problems = _AsTold(), said_wrong(error, "page")
        if problems := (*problems, *page_problems(link, files, "step")):
            raise ValueError("; ".join(problems))
        if not files:
            return cls(explanation=told.explanation, link=told.link)
        if (run := telling_run()) is None:
            raise ValueError("files: this conversation has no agent run to keep them yet: launch one first")
        with NewsFiles.read(run, files) as read:
            read.keep()
            return cls(explanation=told.explanation, link=told.link, files=read.files, run=run, late=read.send())
