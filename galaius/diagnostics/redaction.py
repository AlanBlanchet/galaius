"""What a line shown off this PC never carries: credential shapes, and the exact secret values the PC knows."""

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass


#: Most characters of a private key's body a mask covers past its BEGIN line.
PEM_BODY = 32 * 1024
#: Credential shapes never shown on the web, whatever line carries them: each pattern's first group
#: (what names the secret) is kept, the rest masked.
_SECRET_SHAPES = (
    # A key's body masked up to its END line (a PEM or an OpenPGP key), or (none within PEM_BODY) its next PEM_BODY
    # characters: no real key is longer, and a mask reaching no further lets a page of a file be redacted from a bounded
    # window around it. A PuTTY key alike, from its first line to its MAC.
    re.compile(rf"(-----BEGIN [A-Z ]{{0,40}}PRIVATE KEY(?: BLOCK)?-----)(?:[\s\S]{{0,{PEM_BODY}}}?-----END [A-Z ]{{0,40}}PRIVATE KEY(?: BLOCK)?-----|[\s\S]{{0,{PEM_BODY}}})"),
    re.compile(rf"(PuTTY-User-Key-File-\d+:)(?:[\s\S]{{0,{PEM_BODY}}}?Private-MAC:[ \t]*[0-9A-Fa-f]+|[\s\S]{{0,{PEM_BODY}}})"),
    # Bounded on each side of the word: unbounded, a long run of name characters backtracks quadratically.
    re.compile(r"(?i)(\b[\w.-]{0,40}(?:api[_-]?key|secret|token|password|passwd|credential|private[_-]?key|key[_-]?data)[\w.-]{0,40}[\"']?\s*[:=]\s*[\"']?)"
               r"(?![\d.]+(?:[\s\"',;]|$))[^\s\"',;]{8,}"),
    re.compile(r"(?i)\b(AGE-SECRET-KEY-1)[0-9A-Z]{20,}"),
    re.compile(r"(?i)(bearer\s+)\S+"),
    re.compile(r"\b(iwm_|iwk_|irp_|sk-|sk_live_|rk_live_|ghp_|gho_|github_pat_|glpat-|xox[bpas]-)[A-Za-z0-9_\-]{6,}"),
    re.compile(r"\b(AIza)[0-9A-Za-z_\-]{30,}|\b(hf_)[A-Za-z0-9]{30,}|\b(AKIA)[0-9A-Z]{16}\b|\b(eyJ)[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,}"),
    re.compile(r"\b(\d{8,10}:)[A-Za-z0-9_-]{35}\b"),
    re.compile(r"(://[^/\s:@]{1,256}:)[^@\s]{1,512}(?=@)"),
)


def redact(text: str, secrets: tuple[str, ...] = (), start: int = 0, end: int | None = None) -> str:
    """`text[start:end]` with credential shapes and the exact `secrets` (this runner's own key values) masked, each
    found in the whole of `text`: a mask crossing either edge still covers the part inside."""
    end = len(text) if end is None else end
    shown, at = [], start
    for left, right in masks(text, secrets):
        if right <= start or left >= end:
            continue
        shown += [text[at:max(left, start)], "•••"]
        at = min(right, end)
    return "".join((*shown, text[at:end]))


def masks(text: str, secrets: tuple[str, ...] = ()) -> list[tuple[int, int]]:
    """The character spans of `text` masked, in order, overlapping ones merged: each credential shape past its first
    group (what names the secret), each exact secret."""
    spans = []
    for shape in _SECRET_SHAPES:
        for found in shape.finditer(text):
            named = next((index for index, group in enumerate(found.groups(), 1) if group), None)
            spans.append((found.start() if named is None else found.end(named), found.end()))
    for secret in filter(None, secrets):
        at = text.find(secret)
        while at >= 0:
            spans.append((at, at + len(secret)))
            at = text.find(secret, at + 1)
    merged: list[tuple[int, int]] = []
    for left, right in sorted(span for span in spans if span[0] < span[1]):
        if merged and left <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], right))
        else:
            merged.append((left, right))
    return merged


#: Bytes of a file read as raw: every one but printable ASCII, tab and line ends read as a line end, so no shape runs
#: across a binary file's structure.
_PLAIN = bytes(byte if 0x20 <= byte < 0x7f or byte in b"\t\n\r" else 0x0a for byte in range(256))
#: What every credential shape holds (lower case; a bot token's `:` after its digits): a raw scan runs the shapes only
#: around them, SHAPE_REACH characters on (a whole megabyte through every shape takes a quarter second).
_TRIGGERS = ("-----begin ", "putty-user-key-file-", "age-secret-key-1", "private_key", "private-key", "privatekey", "key_data", "key-data", "keydata", "api_key", "api-key", "apikey", "secret", "token", "password", "passwd", "credential", "bearer", "iwm_", "iwk_", "irp_", "sk-", "sk_live_",
             "rk_live_", "ghp_", "gho_", "github_pat_", "glpat-", "xoxb-", "xoxp-", "xoxa-", "xoxs-", "aiza", "hf_", "akia", "eyj", "://", ":")
SHAPE_REACH = 4096


def holds_secret(data: bytes, needles: tuple[bytes, ...]) -> bool:
    """Whether a file's raw `data` carries one of `needles` (secret values, as each encoding writes them) or a
    credential shape, written in ASCII / UTF-8 or in UTF-16 (either byte order: both alignments)."""
    if any(needle in data for needle in needles):
        return True
    views = (data.translate(_PLAIN).decode("ascii"),
             *(data[at:].decode("utf-16-le", errors="replace").encode("ascii", errors="replace").translate(_PLAIN).decode("ascii") for at in (0, 1)))
    return any(shape.search(view, left, right) is not None for view in views for left, right in _around(view) for shape in _SECRET_SHAPES)


def _around(view: str) -> list[tuple[int, int]]:
    """The spans of `view` a credential shape may lie in: around each trigger, merged."""
    lower, found = view.lower(), []
    for trigger in _TRIGGERS:
        at = lower.find(trigger)
        while at >= 0:
            if trigger != ":" or view[max(at - 8, 0):at].isdigit():
                found.append(at)
            at = lower.find(trigger, at + 1)
    spans: list[tuple[int, int]] = []
    for at in sorted(found):
        left, right = max(at - 64, 0), at + SHAPE_REACH
        if spans and left <= spans[-1][1]:
            spans[-1] = (spans[-1][0], right)
        else:
            spans.append((left, right))
    return spans


def mask(text: str, secrets: tuple[str, ...]) -> str:
    """`text` with each of the exact `secrets` masked, nothing else touched."""
    for secret in secrets:
        text = text.replace(secret, "•••")
    return text


#: What JSON writes with a backslash and a letter, by character (a quote and a backslash apart: `_as_json_writes`). A slash
#: is looked for as it is only: the writers that escape it (`\\/`) may do so each time over, which no count of backslashes says.
_SHORT = {"\b": "b", "\f": "f", "\n": "n", "\r": "r", "\t": "t"}
#: Characters some writers of JSON give by their number (`\\u003c`) though they could stand as they are.
_BY_NUMBER = "<>&'"
#: How many times over a secret is looked for as JSON writes it: what a call was given is JSON, kept as a string in a line of a
#: run that is JSON again, and it may hold a file of JSON that holds another (four times); two more for what is not foreseen.
WRITTEN_DEPTH = 6


def _escaped(character: str, backslashes: int) -> list[str]:
    """The patterns of `character` written with an escape after exactly `backslashes` backslashes: its letter when it has one,
    and its number (each UTF-16 unit as `uXXXX`, in either case) when a writer gives it so."""
    run = rf"\\{{{backslashes}}}"
    found = [run + re.escape(_SHORT[character])] if character in _SHORT else []
    if ord(character) < 0x20 or ord(character) >= 0x7f or character in _BY_NUMBER:
        units = character.encode("utf-16-be", "surrogatepass")
        found.append("".join(run + "u" + "".join(f"[{digit}{digit.upper()}]" if digit.isalpha() else digit for digit in units[at:at + 2].hex())
                             for at in range(0, len(units), 2)))
    return found


def _as_json_writes(secret: str) -> re.Pattern[str] | None:
    """The pattern of `secret` inside a JSON string, written once or up to `WRITTEN_DEPTH` times over, one group per depth, the
    deepest first (group 1); None when JSON writes it only as it is.

    Each time over doubles the backslashes. A quote, a backslash and a control character are escaped the first time, so after n
    times a quote stands after 2^n - 1 backslashes, a backslash is 2^n of them and a line end's letter follows 2^(n-1); any
    other character is given by its number at whichever time its writer chooses, or never. Counted exactly, for the whole
    secret at one depth: a match takes the secret and nothing of what stands next to it (`_Shaped.mask` reads the backslashes
    before it), so a text that was JSON, at each depth, stays JSON."""
    if all(character not in '"\\' and not _escaped(character, 1) for character in secret):
        return None
    depths = []
    for deep in range(WRITTEN_DEPTH, 0, -1):   # the deepest first: of two depths that fit a run of backslashes, the one that takes whole ones
        parts = []
        for character in secret:
            if character == '"':
                choices = [rf'\\{{{2 ** deep - 1}}}"']
            elif character == "\\":
                choices = [rf"\\{{{2 ** deep}}}"]
            elif ord(character) < 0x20:
                choices = _escaped(character, 2 ** (deep - 1))
            else:
                choices = [re.escape(character), *(form for since in range(1, deep + 1) for form in _escaped(character, 2 ** (deep - since)))]
            parts.append(choices[0] if len(choices) == 1 else f"(?:{'|'.join(choices)})")
        depths.append(f"({''.join(parts)})")
    return re.compile("|".join(depths))


@dataclass(frozen=True)
class _Shaped:
    """One secret JSON writes otherwise than as it is."""

    secret: str
    pattern: re.Pattern[str]
    #: Its longest stretch every writer leaves as it is: the pattern is read only around it (it is slow, and a text is megabytes).
    stretch: str
    #: Whether it holds a character a JSON string never carries as it is.
    never_bare: bool

    @classmethod
    def of(cls, secret: str) -> "_Shaped | None":
        if (pattern := _as_json_writes(secret)) is None:
            return None
        return cls(secret, pattern, max(re.split(r"[^A-Za-z0-9_.:=+@~/ -]+", secret), key=len), any(character in '"\\' or ord(character) < 0x20 for character in secret))

    def _found(self, text: str, start: int, end: int) -> re.Match[str] | None:
        """Its first written form between `start` and `end` that begins where an escape begins: one that starts with a
        backslash stands after whole escaped backslashes of its depth only, never inside one."""
        while (found := self.pattern.search(text, start, end)) is not None:
            run = first = found.start()
            while run and text[run - 1] == "\\":
                run -= 1
            if text[first] != "\\" or (first - run) % 2 ** (WRITTEN_DEPTH + 1 - found.lastindex) == 0:
                return found
            start = first + 1
        return None

    def mask(self, text: str) -> str:
        """`text` with each written form of the secret masked."""
        reach = 80 * len(self.secret)   # no written form of one character is longer (a backslash at the last depth: 64)
        shown, done, near = [], 0, text.find(self.stretch)
        while near >= 0:
            found = self._found(text, max(done, near - reach), min(len(text), near + len(self.stretch) + reach) if self.stretch else len(text))
            if found is None:
                near = text.find(self.stretch, near + 1) if self.stretch else -1
                continue
            shown += [text[done:found.start()], "•••"]
            done = found.end()
            near = text.find(self.stretch, done)
        return "".join((*shown, text[done:])) if shown else text


@dataclass(frozen=True)
class Written:
    """Secret values as a text may carry them: as they are, and as JSON writes them inside a string (one holding a quote, a
    backslash, a line end, or a letter outside ASCII stands there escaped)."""

    #: Each value, the longest first.
    exact: tuple[str, ...]
    shaped: tuple[_Shaped, ...]

    @classmethod
    def of(cls, secrets: Iterable[str]) -> "Written":
        exact = tuple(sorted(set(filter(None, secrets)), key=len, reverse=True))
        return cls(exact=exact, shaped=tuple(shaped for secret in exact if (shaped := _Shaped.of(secret)) is not None))

    def mask(self, text: str, json_text: bool | None = None) -> str:
        """`text` with each value masked in every form it may stand in there, nothing else touched. `json_text`: `text` is one
        JSON value (None: found out by reading it, only when a value could tell the difference): a value holding a character a
        JSON string never carries as it is can then only stand across two strings, where it is not that value and masking it
        would break the text."""
        across: set[str] = set()
        for shaped in self.shaped:
            if shaped.stretch not in text:
                continue
            text = shaped.mask(text)
            if shaped.never_bare:
                json_text = _is_json(text) if json_text is None else json_text
                if json_text:
                    across.add(shaped.secret)
        for secret in self.exact:
            if secret not in across:
                text = text.replace(secret, "•••")
        return text


def _is_json(text: str) -> bool:
    if text[:1] not in ("{", "[", '"'):
        return False
    try:
        json.loads(text)
    except ValueError:
        return False
    return True


def secret_values(environment: dict[str, str]) -> tuple[str, ...]:
    """The values in `environment` that are credentials (their names say so), longest first."""
    named = (value for key, value in environment.items() if re.search(r"KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL", key, re.I) and len(value) >= 8)
    return tuple(sorted(set(named), key=len, reverse=True))
