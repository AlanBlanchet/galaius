"""A draft rewritten for the person who reads it, by the platform's writing model (`galaius_core.media.WritingSpec`): made at
once, no price asked first, charged to him like any media job. The platform checks the rewrite's facts by code; when it
could not keep them, no writing model answered or the platform cannot be reached, what comes back is the draft as given and
why (`Rewritten.notice`). A draft that tells times he did not ask for (`galaius_core.times_told`) is never handed back to be
sent as it is: no text, the notice names the words to take out (cutting them here could break a sentence or lose a fact)."""

import hashlib

from galaius_core import MediaRequest, WritingSpec, asks_time, times_told
from pydantic import BaseModel, ConfigDict

from galaius.account.workspace import ServerWorkspace
from galaius.agents.catalog.connection import CatalogConnectionError
from galaius.media.images import Images


class Rewritten(BaseModel):
    model_config = ConfigDict(frozen=True)

    #: The words to show: the rewrite, or the draft as given when `notice` is set; "" for a draft telling times he did not ask for.
    text: str
    #: Why `text` is no rewrite; None for a rewrite.
    notice: str | None = None
    cost_usd: float | None = None


class Writer:
    @staticmethod
    def rewrite(text: str, *, asked: str = "", language: str | None = None, reader: str = "") -> Rewritten:
        """`text` rewritten for its reader: `asked`, his own words, is what its first line answers. The same draft asked
        again by the same run is the same job, paid once."""
        try:
            made = Writer._made(text, asked, language, reader)
        except (CatalogConnectionError, ValueError, OSError) as error:
            made = Rewritten(text=text, notice=str(error))
        told = [words for words in times_told(text, asked) if words.casefold() not in asked.casefold()] if made.notice is not None and not asks_time(asked) else []
        if not told:
            return made
        return made.model_copy(update={"text": "", "notice": f"{made.notice}. Your draft is not given back: it tells him times he did not ask for "
                                       f"({', '.join(f'« {words} »' for words in told)}). Take each one out, then ask again or send it"})

    @staticmethod
    def _made(text: str, asked: str, language: str | None, reader: str) -> Rewritten:
        """The platform's answer to one draft."""
        request = MediaRequest(spec=WritingSpec(text=text, asked=asked, language=language, reader=reader), caller_run=Images.caller())
        key = hashlib.sha256(f"{Images.caller()}:{request.model_dump_json()}".encode()).hexdigest()
        answer = ServerWorkspace.configured().make_media(request, key)
        return Rewritten(text=answer.text or text, notice=answer.notice if answer.text else (answer.notice or "the platform answered no text"), cost_usd=answer.cost_usd)
