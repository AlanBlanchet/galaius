"""The text written in base64 inside the text on standard input, one decoded line per line, so that the hooks read it against the same rules
as plain text. Each line opens with the start of its encoded run, which `git grep` finds.

A run is read in the standard and the url-safe alphabet, padded or not, wrapped over several lines or not, in a JSON string or not, and what it
decodes to is read once more. Bytes that are not text (a picture, a digest, an ordinary word that happens to decode) print nothing."""

import base64
import codecs
import re
import sys
from collections.abc import Iterator

#: Six characters hold four bytes: the shortest word worth a rule. A run of both alphabets at once (`sha512-ab/cd`, a path) is no single
#: encoding: each alphabet, then their common part, finds its own piece of it.
RUNS = [re.compile(alphabet + "{6,}") for alphabet in ("[A-Za-z0-9+/]", "[A-Za-z0-9_-]", "[A-Za-z0-9]")]
#: A line of an encoding wrapped at 60 columns or more (`base64` wraps at 76, PEM at 64) goes on with the next one.
WRAP = re.compile(r"(?<=[A-Za-z0-9+/]{60})\r?\n[ \t]*(?=[A-Za-z0-9+/])")
ESCAPE = re.compile(r"\\+(?:u([0-9a-fA-F]{4})|([nrt/]))")
DEPTH = 2


def unescaped(text: str) -> str:
    """``text`` with its JSON escapes read, however many times over they were escaped."""
    return ESCAPE.sub(lambda found: chr(int(found[1], 16)) if found[1] else "/" if found[2] == "/" else "\n", text)


def decoded(run: str) -> str | None:
    """The text ``run`` encodes, a character cut at its end left out; None when it encodes no text."""
    if len(run) % 4 == 1:
        return None
    try:
        text, _ = codecs.utf_8_decode(base64.urlsafe_b64decode(run.translate({43: 45, 47: 95}) + "=" * (-len(run) % 4)))
    except UnicodeDecodeError:
        return None
    return None if "\0" in text else text


def encoded_texts(text: str, depth: int = DEPTH) -> Iterator[tuple[str, str]]:
    """Each encoded run of ``text`` with a text it holds, runs inside that text included."""
    plain = unescaped(text)
    for run in {run for form in {text, plain, WRAP.sub("", plain)} for alphabet in RUNS for run in alphabet.findall(form)}:
        if (inner := decoded(run)) is None:
            continue
        yield from ((run, form) for form in {inner, unescaped(inner)})
        if depth > 1:
            yield from ((run, nested) for _, nested in encoded_texts(inner, depth - 1))


if __name__ == "__main__":
    source = sys.stdin.buffer.read().decode("utf-8", "replace")
    for run, text in encoded_texts(source):
        for line in text.splitlines():
            sys.stdout.buffer.write(f"[in base64 {run[:24]}] {line}\n".encode("utf-8", "replace"))
