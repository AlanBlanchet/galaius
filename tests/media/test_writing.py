"""`galaius write` and the `write` tool: a draft goes to the platform's writing model as one `writing` media job, asked at
once with no cost cap; the rewrite comes back alone, and a draft the platform could not rewrite comes back as given with
the reason — the caller always has words to show."""

import asyncio
from pathlib import Path

import pytest
from galaius_core import MediaAnswer, MediaQuote

from galaius.account.workspace import PlatformRefused, ServerWorkspace
from galaius.cli.commands.write import write as write_command
from galaius.server.tools import media as tools_media

DRAFT = "DONE — build 0.55.0 live at https://galaius.ai/plateform. Card not rewritten yet."
PLAIN = "Yes: build 0.55.0 is at https://galaius.ai/plateform.\nThe card is not rewritten yet."


class Platform:
    def __init__(self, text: str | None = PLAIN, notice: str | None = None, refusal: str | None = None) -> None:
        self.text, self.notice, self.refusal, self.asked = text, notice, refusal, []

    def make_media(self, request, idempotency_key):
        self.asked.append(request)
        if self.refusal:
            raise PlatformRefused(self.refusal)
        return MediaAnswer(kind="writing", quote=MediaQuote(provider="mistral", model="mistral-large-2512", low_usd=0, high_usd=0.001),
                           cost_usd=0.0004, text=self.text, notice=self.notice)


@pytest.fixture
def platform(monkeypatch: pytest.MonkeyPatch):
    def installed(**said) -> Platform:
        made = Platform(**said)
        monkeypatch.setattr(ServerWorkspace, "configured", classmethod(lambda cls: made))
        return made
    return installed


def test_the_command_prints_the_rewrite_alone_asked_at_once_with_his_words(platform, tmp_path: Path, capsys):
    made, draft = platform(), tmp_path / "close.md"
    draft.write_text(DRAFT, encoding="utf-8")

    write_command(draft, asked="Is it live?", language="en")

    assert capsys.readouterr().out == PLAIN + "\n"
    [request] = made.asked
    assert (request.spec.kind, request.spec.text, request.spec.asked, request.spec.language, request.max_cost_usd) == ("writing", DRAFT, "Is it live?", "en", None)


REFUSED = {
    "facts lost twice": ({"text": DRAFT, "notice": "the rewrite changed facts of the draft (number missing: 0.55.0): this is the draft as given"}, "number missing: 0.55.0"),
    "the platform refuses": ({"refusal": "paid use of Mistral is off"}, "paid use of Mistral is off"),
}


@pytest.mark.parametrize(("said", "reason"), REFUSED.values(), ids=REFUSED.keys())
def test_a_draft_not_rewritten_comes_back_as_given_with_the_reason(platform, tmp_path: Path, capsys, said, reason):
    platform(**said)
    draft = tmp_path / "close.md"
    draft.write_text(DRAFT, encoding="utf-8")

    with pytest.raises(SystemExit) as ended:
        write_command(draft, asked="Is it live?")

    printed = capsys.readouterr()
    assert ended.value.code == 2 and printed.out == DRAFT + "\n" and reason in printed.err
    assert asyncio.run(tools_media.write(DRAFT, asked="Is it live?")) .startswith("NOT REWRITTEN: ") and DRAFT in asyncio.run(tools_media.write(DRAFT))


def test_the_tool_returns_the_rewrite_alone(platform):
    platform()
    assert asyncio.run(tools_media.write(DRAFT, asked="Is it live?")) == PLAIN
