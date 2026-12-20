"""A draft rewritten for the person who reads it, by the platform's writing model (`galaius_core.media.WritingSpec`): made at
once, no price asked first, charged to him like any media job. The platform checks the rewrite's facts by code; when it
could not keep them, or no writing model answered, what comes back is the draft as given and why (`Rewritten.notice`), so
the caller always has words to show."""

import hashlib

from galaius_core import MediaRequest, WritingSpec
from pydantic import BaseModel, ConfigDict

from galaius.account.workspace import ServerWorkspace
from galaius.media.images import Images


class Rewritten(BaseModel):
    model_config = ConfigDict(frozen=True)

    #: The words to show: the rewrite, or the draft as given when `notice` is set.
    text: str
    #: Why `text` is the draft; None for a rewrite.
    notice: str | None = None
    cost_usd: float | None = None


class Writer:
    @staticmethod
    def rewrite(text: str, *, asked: str = "", language: str | None = None, reader: str = "") -> Rewritten:
        """`text` rewritten for its reader: `asked`, his own words, is what its first line answers. The same draft asked
        again by the same run is the same job, paid once."""
        request = MediaRequest(spec=WritingSpec(text=text, asked=asked, language=language, reader=reader), caller_run=Images.caller())
        key = hashlib.sha256(f"{Images.caller()}:{request.model_dump_json()}".encode()).hexdigest()
        answer = ServerWorkspace.configured().make_media(request, key)
        return Rewritten(text=answer.text or text, notice=answer.notice if answer.text else (answer.notice or "the platform answered no text"), cost_usd=answer.cost_usd)
