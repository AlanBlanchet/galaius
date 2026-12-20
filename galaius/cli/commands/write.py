"""`galaius write FILE --asked "<his words>"` — a draft rewritten for the person who reads it by the Galaius platform's writing
model: the answer to what he asked first, everyday words, short full sentences, every fact of the draft kept. Prints the
rewritten text alone; exit 0. When the platform could not rewrite it (no writing model, facts lost twice, a refusal), prints
the draft as given, the reason on stderr; exit 2."""

import sys
from pathlib import Path

from galaius.agents.catalog.connection import CatalogConnectionError
from galaius.media.writing import Writer


def write(file: Path, *, asked: str = "", language: str | None = None, reader: str = "") -> None:
    """Rewrite the draft in FILE (- for standard input) in easy words for its reader.

    Parameters
    ----------
    file
        The draft, a text file; - reads standard input.
    asked
        What he asked, in his own words: the first line answers it.
    language
        The language to write in (fr, en…); the draft's own by default.
    reader
        Who reads it and where (« the owner, in a chat », « a question card »).
    """
    try:
        draft = sys.stdin.read() if str(file) == "-" else file.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        print(f"no draft read: {error}", file=sys.stderr)
        raise SystemExit(2) from None
    if not draft.strip():
        print("no draft read: it is empty", file=sys.stderr)
        raise SystemExit(2)
    try:
        made = Writer.rewrite(draft, asked=asked, language=language, reader=reader)
    except (CatalogConnectionError, ValueError, OSError) as error:
        print(draft.rstrip("\n"))
        print(f"not rewritten: {error}", file=sys.stderr)
        raise SystemExit(2) from None
    print(made.text.rstrip("\n"))
    if made.notice is not None:
        print(f"not rewritten: {made.notice}", file=sys.stderr)
        raise SystemExit(2)
