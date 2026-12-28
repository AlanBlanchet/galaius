"""What a line shown off this PC never carries: credential shapes, and the exact secret values the PC knows."""

import json
import re
from bisect import bisect_right
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from functools import lru_cache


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
    # The word after it, in quotes or not: past the quote (or the backslash and quote) that opens it, up to the one that ends
    # it where it is written as JSON. Taken to the next blank, it took the quote closing a JSON string with it. A backslash a
    # JSON writer puts inside the word (before a slash, or a \u escape of anything but a quote, a backslash or a control
    # character) is part of it; what closes the JSON around a « bearer » ending a text is no word. Both runs of backslashes are
    # possessive: read once, never tried again shorter. Limit: what follows a quote inside the word stays as it is.
    re.compile(r"(?i)(bearer\s+[\"\\]*+)(?![,:}\]])(?:[^\s\"\\]|\\++(?:/|u(?!0022|005c|00[01])[0-9a-f]{4}))+"),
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


#: What JSON writes with a backslash and a letter, by character (a quote and a backslash apart: `_ways`). A slash
#: is looked for as it is only: the writers that escape it (`\\/`) may do so each time over, which no count of backslashes says.
_SHORT = {"\b": "b", "\f": "f", "\n": "n", "\r": "r", "\t": "t"}
#: Characters some writers of JSON give by their number (`\\u003c`) though they could stand as they are.
_BY_NUMBER = "<>&'"
#: How many times over a secret is looked for as JSON writes it: what a call was given is JSON, kept as a string in a line of a
#: run that is JSON again, and it may hold a file of JSON that holds another (four times); two more for what is not foreseen.
WRITTEN_DEPTH = 6


def _escaped(character: str, backslashes: int) -> list[list[int | str]]:
    """The ways `character` is written with an escape after exactly `backslashes` backslashes: its letter when it has one, and
    its number (each UTF-16 unit as `uXXXX`, in either case) when a writer gives it so. Each way in parts: a count of
    backslashes, or the pattern of one character."""
    found: list[list[int | str]] = [[backslashes, re.escape(_SHORT[character])]] if character in _SHORT else []
    if ord(character) < 0x20 or ord(character) >= 0x7f or character in _BY_NUMBER:
        units = character.encode("utf-16-be", "surrogatepass")
        found.append([part for at in range(0, len(units), 2)
                      for part in (backslashes, "u", *(f"[{digit}{digit.upper()}]" if digit.isalpha() else digit for digit in units[at:at + 2].hex()))])
    return found


def _ways(character: str, deep: int) -> list[list[int | str]]:
    """The ways `character` stands in a string written `deep` times over (`_escaped`'s parts), as it is first when it may.

    Each time over doubles the backslashes. A quote, a backslash and a control character are escaped the first time, so after n
    times a quote stands after 2^n - 1 backslashes, a backslash is 2^n of them and a line end's letter follows 2^(n-1); any
    other character is given by its number at whichever time its writer chooses, or never."""
    if character == '"':
        return [[2 ** deep - 1, '"']]
    if character == "\\":
        return [[2 ** deep]]
    if ord(character) < 0x20:
        return _escaped(character, 2 ** (deep - 1))
    return [[re.escape(character)], *(way for since in range(1, deep + 1) for way in _escaped(character, 2 ** (deep - since)))]


def _written(secret: str, deep: int) -> str:
    """The pattern of `secret` inside a string written `deep` times over. Counted exactly, for the whole secret at one depth: a
    match takes the secret and nothing of what stands next to it (`_Shaped._found` reads the backslashes before it), so a text
    that was JSON, at each depth, stays JSON."""
    parts = []
    for character in secret:
        ways = ["".join(rf"\\{{{part}}}" if isinstance(part, int) else part for part in way) for way in _ways(character, deep)]
        parts.append(ways[0] if len(ways) == 1 else f"(?:{'|'.join(ways)})")
    return "".join(parts)


_NO_BACKSLASH = re.compile(r"[^\\]")


class _Backslashes:
    """How many backslashes stand right before a place of one text, a run of them read once however often it is asked."""

    def __init__(self, text: str) -> None:
        self.text, self.first, self.last = text, 0, 0   # `text[first:last]` is backslashes, none before it

    def before(self, place: int) -> int:
        run = place
        while run and self.text[run - 1] == "\\":
            if self.first < run <= self.last:
                run = self.first
                break
            run -= 1
        if run < place:
            self.first, self.last = run, max(place, self.last) if run == self.first else place
        return place - run


#: The characters every writer of JSON leaves as they are.
_AS_IT_IS = "A-Za-z0-9_.:=+@~/ -"


@dataclass(frozen=True)
class _Shaped:
    """One secret JSON writes otherwise than as it is, looked for written once or up to `WRITTEN_DEPTH` times over.

    What it costs is bounded by the text, read once. A secret that begins with characters left as they are is found by its
    pattern alone, which begins with them. Another one is tried only where a written form may begin (`_starts`), within
    reach before a place the text holds its `stretch`, each place once and the pattern read from there alone. (Read over a
    window around each such place, a stretch standing all over a text cost seconds per 100 kB.)"""

    secret: str
    #: Its written forms, one group per depth, the deepest first (group 1): of two depths that fit a run of backslashes, the
    #: one that takes whole ones. After `plain`, what every form begins with.
    pattern: re.Pattern[str]
    plain: str
    #: Its longest stretch every writer leaves as it is: no written form stands where the text does not hold it.
    stretch: str
    #: Fewest and most characters a written form holds before that stretch.
    ahead: tuple[int, int]
    #: Without `plain`, what a written form begins with: its first character as it is (in `begins`), or one of these counts
    #: of backslashes (None: any, it is backslashes only) and then one of `follows`.
    begins: re.Pattern[str]
    leads: tuple[int, ...] | None
    follows: re.Pattern[str]
    #: Whether it holds a character a JSON string never carries as it is.
    never_bare: bool
    #: Whether it is one JSON value itself (a service account's file kept in a variable): a JSON text carries it as it is.
    json_itself: bool

    @classmethod
    @lru_cache(maxsize=256)   # asked again at each read of a run, of the same few values: a key's patterns take 0.2 s to write
    def of(cls, secret: str) -> "_Shaped | None":
        if all(character not in '"\\' and not _escaped(character, 1) for character in secret):
            return None   # JSON writes it only as it is
        plain = re.match(f"[{_AS_IT_IS}]*", secret).group()
        pattern = re.compile(re.escape(plain) + "(?:" + "|".join(f"({_written(secret[len(plain):], deep)})" for deep in range(WRITTEN_DEPTH, 0, -1)) + ")")
        stretch = max(re.split(f"[^{_AS_IT_IS}]+", secret), key=len)
        before = secret[:secret.find(stretch)]
        longest = sum(max(sum(part if isinstance(part, int) else 1 for part in way) for way in _ways(character, WRITTEN_DEPTH)) for character in before)
        rest = secret.lstrip("\\")
        own = len(secret) - len(rest)
        first = [(own * 2 ** deep, way) for deep in range(1, WRITTEN_DEPTH + 1) for way in _ways(rest[0], deep)] if rest else []
        leads = {count + (way[0] if isinstance(way[0], int) else 0) for count, way in first}
        as_it_is = re.escape(rest[0]) if 0 in leads else ""
        follows = {str(way[1] if isinstance(way[0], int) else way[0]) for _count, way in first}
        return cls(secret, pattern, plain, stretch, (len(before), longest), re.compile(rf"[{as_it_is}\\]"), tuple(sorted(leads - {0}, reverse=True)) if rest else None,
                   re.compile("|".join(sorted(follows)) or "(?!)"), any(character in '"\\' or ord(character) < 0x20 for character in secret), _is_json(secret))

    def _starts(self, text: str, first: int, last: int) -> Iterator[int]:
        """Each place from `first` up to `last` a written form may begin at, in order: where its first character stands as it
        is, and in a run of backslashes that ends on what such a form goes on with, as many of them before the run's end as
        it begins with (a run of thousands gives a handful of places, not one per backslash)."""
        at = first
        while (found := self.begins.search(text, at, last)) is not None:
            at = found.start()
            if text[at] != "\\" or self.leads is None:
                yield at
                at += 1
                continue
            ends = _NO_BACKSLASH.search(text, at)
            end = len(text) if ends is None else ends.start()
            if self.follows.match(text, end) is not None:
                for lead in self.leads:
                    if at <= end - lead < last:
                        yield end - lead
            at = end

    def _found(self, text: str, backslashes: _Backslashes, first: int, last: int) -> re.Match[str] | None:
        """Its first written form beginning from `first` up to `last`, at a place an escape begins: one that starts with a
        backslash stands after whole escaped backslashes of its depth only, never inside one. Where the deepest form that
        fits stands inside one, a shallower one may not."""
        for start in self._starts(text, first, last):
            if (found := self.pattern.match(text, start)) is None:
                continue
            deep = WRITTEN_DEPTH + 1 - found.lastindex
            if text[start] != "\\" or (before := backslashes.before(start)) % 2 ** deep == 0:
                return found
            for shallower in range(deep - 1, 0, -1):
                if before % 2 ** shallower == 0 and (found := re.compile(_written(self.secret, shallower)).match(text, start)) is not None:
                    return found
        return None

    def mask(self, text: str) -> str:
        """`text` with each written form of the secret masked."""
        if self.plain:
            return self.pattern.sub("•••", text)
        shown, done, tried, backslashes = [], 0, 0, _Backslashes(text)
        near = text.find(self.stretch)
        while near >= 0:
            first, last = (max(done, tried, near - self.ahead[1]), near - self.ahead[0] + 1) if self.stretch else (done, len(text))
            found = self._found(text, backslashes, first, last)
            if found is None:
                tried = max(tried, last)
                near = text.find(self.stretch, near + 1) if self.stretch else -1
                continue
            shown += [text[done:found.start()], "•••"]
            done = tried = found.end()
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
        """`text` with each value masked in every form it may stand in there, nothing else touched. `json_text`: whether
        `text` is one JSON value (False: it is not; otherwise read to find out, only when a value stands in it that could
        tell the difference, so a text wrongly said to be JSON is masked as any text). In a JSON text, a value holding a
        character a JSON string never carries as it is can only stand across two strings, where it is not that value and
        masking it would break the text: left there. Unless that value is JSON itself: a JSON text carries it whole as one of
        its own values (a command printing a service account's file), masked as one (`_as_a_value`)."""
        written = dict((shaped.secret, shaped) for shaped in self.shaped)
        one_value = None if json_text is not False else False   # read once, at the first value that could tell the difference
        for secret in self.exact:   # the longest first, each in all its forms before the next: masked first, a key held in a file's text would cut the file
            shaped = written.get(secret)
            if shaped is not None and shaped.stretch in text:
                text = shaped.mask(text)
            if shaped is not None and shaped.never_bare and secret in text:
                one_value = _is_json(text) if one_value is None else one_value
                if one_value:
                    text = _as_a_value(text, secret) if shaped.json_itself else text
                    continue
            text = text.replace(secret, "•••")
        return text


#: A string of a JSON text.
_STRING = re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"', re.DOTALL)


def _as_a_value(text: str, secret: str) -> str:
    """The JSON `text` with `secret`, one JSON value itself, masked (`"•••"`: the text stays JSON) where it stands as a value
    of the text: begun outside any string, or beginning one. Begun inside a string it is not that value: what it takes for
    its first quote is one the string holds escaped, or the one that closes it."""
    strings = [found.span() for found in _STRING.finditer(text)]
    starts = [left for left, _right in strings]
    shown, done, at = [], 0, text.find(secret)
    while at >= 0:
        inside = bisect_right(starts, at) - 1
        if inside >= 0 and strings[inside][0] < at < strings[inside][1]:
            at = text.find(secret, at + 1)
            continue
        shown += [text[done:at], '"•••"']
        done = at + len(secret)
        at = text.find(secret, done)
    return "".join((*shown, text[done:]))


def _is_json(text: str) -> bool:
    if text[:1] not in ("{", "[", '"'):
        return False
    try:
        json.loads(text)
    except (ValueError, RecursionError):   # nested deeper than it can be read: masked as any text
        return False
    return True


def secret_values(environment: dict[str, str]) -> tuple[str, ...]:
    """The values in `environment` that are credentials (their names say so), longest first."""
    named = (value for key, value in environment.items() if re.search(r"KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL", key, re.I) and len(value) >= 8)
    return tuple(sorted(set(named), key=len, reverse=True))
