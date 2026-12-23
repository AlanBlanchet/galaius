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


@pytest.mark.parametrize("said", [{"text": None, "notice": "no writing model is connected"}, {"refusal": "paid use of Mistral is off"}], ids=["no-rewrite", "refused"])
@pytest.mark.parametrize(("draft", "asked", "told"), [
    ("The popup fix lands within 3 hours.", "Is it live?", "3 hours"), ("La correction arrive demain.", "C'est en ligne ?", "demain"),
    ("Your meeting is at 14:00 and the fix comes soon.", "Is it live?", "soon"), ("Ta réunion est à 14h, le menu est prêt ce soir.", "", "ce soir"),
    ("Your meeting with Martin is at 14:00.", "Is it live?", None), ("Ta réunion avec Martin est à 14h.", "", None),
    ("The popup fix lands within 3 hours.", "How long for the fix?", None), ("It is not live today.", "Is it live today?", None),
])
def test_a_draft_not_rewritten_never_comes_back_with_a_time_he_did_not_ask_for(platform, tmp_path: Path, capsys, said, draft, asked, told):
    """Owner 2026-12-23 « Stop talking about time also, you don't have a great notion of it »."""
    platform(**{**said, **({"text": draft} if "text" in said else {})})
    file = tmp_path / "close.md"
    file.write_text(draft, encoding="utf-8")

    with pytest.raises(SystemExit) as ended:
        write_command(file, asked=asked)
    printed, answer = capsys.readouterr(), asyncio.run(tools_media.write(draft, asked=asked))

    assert ended.value.code == 2 and answer.startswith("NOT REWRITTEN: ")
    if told is None:
        assert printed.out == draft + "\n" and answer.endswith(draft)
    else:
        assert printed.out == "" and f"« {told} »" in printed.err and f"« {told} »" in answer and draft not in answer


def test_the_tool_returns_the_rewrite_alone(platform):
    platform()
    assert asyncio.run(tools_media.write(DRAFT, asked="Is it live?")) == PLAIN
