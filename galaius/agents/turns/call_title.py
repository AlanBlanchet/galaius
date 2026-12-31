"""The title a call to an agent carries: what that work is, in the few words the person reads beside the agent called.

Every way a task reaches an agent takes one (`agent_spawn`, `galaius agents spawn`, a task handed to a run of the role already
there, a message giving new work), written by the one calling: a name read off the task's first line or its brief's heading is
written for the agent, often in another language than the person's app. Kept on the run's record per call (`AgentRun.titles`), the
newest standing for the task it holds (`AgentRun.title`). No title: the role's name stands alone."""

import re
from typing import Literal

from galaius_core.locale import Locale
from galaius_core.workflows.questions import spoken
from pydantic import BaseModel, ConfigDict, Field

from galaius.account.app_language import NAMES, AppLanguage

#: The most words a title holds: it stands on one line beside a role's name.
WORDS_MAX = 6
#: The most characters it holds, whatever its words.
CHARS_MAX = 80
#: The calls a record keeps the title of, the newest.
TITLES_KEPT = 40

#: What a title never carries, each with how its refusal names it: the person reads it and knows no file, run or function.
_NEVER: tuple[tuple[Literal["a path", "an id", "code"], re.Pattern[str]], ...] = (
    ("a path", re.compile(r"\S*[/\\]\S*|~\S+|\S+\.[a-z][a-z0-9]{1,4}(?=$|\s)", re.IGNORECASE)),
    ("an id", re.compile(r"\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,}\b|\b[0-9a-f]{8}-[0-9a-f]{4}-\S+", re.IGNORECASE)),
    ("code", re.compile(r"`[^`]*`|\w+_\w+|\S*(?:\(\)|::|->|=>|[{}$=<>])\S*")),
)


#: English words a title of a few words opens on. `spoken` reads a sentence by its small words: « Fix login » holds none, and passed for
#: any language. None of them is a French word.
_OPENS_ENGLISH = frozenset("add allow answer ask blocked broken build check clean close count cut delete draft draw drop explain failed fetch find fix follow "
                           "get give handle hide improve keep launch learn list look make measure merge missing move name old pick polish prepare price prove "
                           "publish push put read rebuild remove rename repair replace research restore review rewrite run save scrub send ship show slow "
                           "speed split start study sync take tell track try turn update upgrade verify wait watch write wrong".split())


def language_of(title: str) -> Literal["fr", "en"] | None:
    """The language `title` is written in (`spoken`), one of a few words read by the word it opens on; None when it does not tell. One word
    of it with a French accent and it is not English."""
    if (told := spoken(title)) is not None:
        return told
    first = re.match(r"\W*([a-z]+)\b", title, re.IGNORECASE)
    return "en" if first is not None and first[1].lower() in _OPENS_ENGLISH and not re.search(r"[à-ÿ]", title, re.IGNORECASE) else None


class CallTitle(BaseModel):
    """The title one call to a run carried, as its record keeps it."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    #: The message that handed it the call (its id in the run's queue); "": the launch.
    message: str = Field(default="", max_length=160)
    title: str = Field(min_length=1, max_length=CHARS_MAX)
    at: float


def refusal(title: str, language: Locale | None) -> str | None:
    """Why `title` is not taken, with what to change; None when it stands. `language`: the app's, for the person who reads it."""
    quoted = f"title « {title} »"
    if not title.strip() or "\n" in title or len(title) > CHARS_MAX:
        return f"{quoted}: one line of {WORDS_MAX} words at most, saying what this call is for"
    if (words := len(re.findall(r"\S*\w\S*", title))) > WORDS_MAX:
        return f"{quoted} has {words} words: {WORDS_MAX} at most"
    for what, found in _NEVER:
        if (carried := found.search(title)) is not None:
            return f"{quoted} carries {what} ({carried.group()}): say what the work is in plain words, the person reading it knows no file, run or function"
    if language is not None and (told := language_of(title)) is not None and told != language:
        return f"{quoted} reads as {NAMES[Locale(told)]}: the person's app is in {NAMES[language]} (your card's « App language »), write it in {NAMES[language]}"
    return None


def _wanted(language: Locale | None) -> str:
    """What a title is, as the agent that gave none is told."""
    return f"{WORDS_MAX} words at most{f', in {NAMES[language]}' if language is not None else ''}, saying what this call is for (no path, id or code)"


def next_time() -> str:
    """What the answer to an agent's call through the tool says when it gave no title: the call went on without one. A CLI keeps a tool as
    the conversation first loaded it, releases later: an agent's list may show no `title` at all, so its call is never refused for that."""
    return (f"No title given: the person reads its role's name alone. Next time add title=..., {_wanted(AppLanguage.default().held())}; "
            "if your tool shows no title field, `galaius agents spawn --title` takes one.")


def asked(title: str | None, *, of_agent: bool) -> str:
    """`title` as a call gives it, checked (`refusal`: `ValueError`, its words what to change); "" when the call gives none.
    `of_agent`: an agent calls at a terminal, which owes one: left out (None), it is refused; through the tool it is told instead (`next_time`). A person at his terminal may leave it out; a
    program starting an agent for a run says it gives none (an empty one), and the role's name stands alone."""
    language = AppLanguage.default().held()
    if title is not None and not title.strip():
        return ""
    if title is None:
        if not of_agent:
            return ""
        raise ValueError(f"title missing: add one (title=..., --title at a terminal), {_wanted(language)}. The person reads it beside the agent called")
    title = " ".join(title.split()) if "\n" not in title.strip() else title.strip()
    if (refused := refusal(title, language)) is not None:
        raise ValueError(refused)
    return title


def kept(titles: tuple[CallTitle, ...], title: str, message: str, at: float) -> list[dict[str, object]]:
    """`titles` with this call's `title` added, the newest `TITLES_KEPT`, as a record stores them; unchanged when it gave none."""
    held = [*titles, CallTitle(message=message, title=title, at=at)] if title else list(titles)
    return [each.model_dump(mode="json") for each in held[-TITLES_KEPT:]]
