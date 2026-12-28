"""A run's calls whole, for a reader that holds one of its lines: what each was given and what it answered, read where its program
wrote them. The run's stream (`registry.events_path`) keeps a short form of both, with the place of the program's own line
(`raw_index`); the program's stream (`registry.raw_events_path`) keeps them whole, as long as it is kept.

A line is asked by its instant (`at`) and, when its reader knows it, its call's id: every such call the stream holds at that
instant, or answered at it, is returned with the stream lines that say it (a stream read in one go gives all its lines one
instant: the id then tells them apart). Both files are searched for the bytes that name what is asked, never parsed whole: one
of 100 MB is common."""

import bisect
import json
import mmap
import threading
from collections import OrderedDict
from collections.abc import Iterable
from dataclasses import dataclass
from typing import BinaryIO

from galaius.agents import registry as reg
from galaius.agents.providers import PROVIDERS, clipped

#: Calls one instant gives at most (calls made together are recorded together).
CALLS_MAX = 16
#: Answered calls kept between the parts of one read, the oldest dropped first, and the characters they may hold together.
_KEPT, _KEPT_CHARS = 8, 8_000_000
#: Bytes one answer carries at most, its calls as the message to the platform writes them (`written`): a call past it is left
#: out, and read when asked by its id. Counted as written, never in characters: one character takes 1 to 12 bytes there (an
#: emoji 12), the first call is carried whatever it weighs (two parts of 256 KiB characters: 6.3 MB at most, with its lines),
#: and a message to the platform stays under 16 MB.
ANSWER_BYTES = 2 * 1024 * 1024
_CHUNK = 16 * 1024 * 1024


@dataclass(frozen=True)
class Said:
    """One text of a call. `whole` false: the program's own line is gone, `text` is the stream's short form."""

    text: str
    whole: bool = True


@dataclass(frozen=True)
class RecordedCall:
    """One call: its id, the stream lines that say it (its own, then its answer's), and its two texts (`answer` None: not answered)."""

    call: str
    lines: tuple[str, ...]
    given: Said
    answer: Said | None = None

    @property
    def weight(self) -> int:
        return len(self.given.text) + len(self.answer.text if self.answer else "") + sum(map(len, self.lines))


class _Lines:
    """One JSON-lines file searched by bytes."""

    def __init__(self, file: BinaryIO) -> None:
        self._file = file
        try:
            self.bytes: mmap.mmap | bytes = mmap.mmap(self._file.fileno(), 0, access=mmap.ACCESS_READ)
        except ValueError:   # an empty file maps to nothing
            self.bytes = b""
        self._counted: list[tuple[int, int]] = []   # (a byte, the lines before it), in order

    def close(self) -> None:
        if isinstance(self.bytes, mmap.mmap):
            self.bytes.close()
        self._file.close()

    def __enter__(self) -> "_Lines":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def line(self, at: int) -> tuple[int, int]:
        """The whole line holding byte `at`: where it starts and ends; one still being written (no newline yet) ends at its start."""
        start, end = self.bytes.rfind(b"\n", 0, at) + 1, self.bytes.find(b"\n", at)
        return (start, start) if end < 0 else (start, end)

    def starts(self, needle: bytes, start: int = 0, end: int | None = None, backwards: bool = False):
        """Where each whole line holding `needle` between `start` and `end` starts, once; from the end first when `backwards`."""
        end = len(self.bytes) if end is None else end
        while start < end:
            found = self.bytes.rfind(needle, start, end) if backwards else self.bytes.find(needle, start, end)
            if found < 0:
                return
            first, last = self.line(found)
            if last > first:
                yield first
            if backwards:
                end = first
            else:
                start = max(last, found) + 1

    def holding(self, needle: bytes, start: int = 0, end: int | None = None, backwards: bool = False):
        """Each whole line holding `needle` between `start` and `end`, once, as (its start, its value); from the end first when `backwards`."""
        for first in self.starts(needle, start, end, backwards):
            try:
                value = json.loads(self.bytes[first:self.line(first)[1]])
            except ValueError:
                value = None
            if isinstance(value, dict):
                yield first, value

    def text(self, start: int) -> str:
        """The line starting at byte `start`, as written."""
        return self.bytes[start:self.line(start)[1]].decode("utf-8", "replace")

    def number(self, offset: int) -> int:
        """How many lines stand before byte `offset`: counted on from the nearest place already counted, so the lines of one
        read cost one pass of the file together, whatever their number."""
        known = bisect.bisect_right(self._counted, (offset, len(self.bytes)))
        at, count = self._counted[known - 1] if known else (0, 0)
        while at < offset:
            upto = min(offset, at + _CHUNK)
            count += self.bytes[at:upto].count(b"\n")
            at = upto
        if not known or self._counted[known - 1][0] != offset:
            self._counted.insert(known, (offset, count))
        return count


def written(value: object) -> int:
    """The bytes `value` takes in a message to the platform, which writes JSON in ASCII (`machine.connection.answers`)."""
    return len(json.dumps(value))


def fitting(weights: Iterable[int]) -> int:
    """How many calls of an answer, in their order, it carries, `weights` the bytes each takes as written (`written`; read one
    at a time, none past the first left out): its first always, then each one while they all stay within `ANSWER_BYTES`."""
    total = count = 0
    for weight in weights:
        total += weight
        if count and total > ANSWER_BYTES:
            break
        count += 1
    return count


def _key(name: str, value: str) -> bytes:
    """`"name":"value"` as a stream line writes it."""
    return f'"{name}":{json.dumps(value, ensure_ascii=False)}'.encode()


def _instant(value: dict) -> float | None:
    try:
        return float(value.get("at"))
    except (TypeError, ValueError):
        return None


def _written(instant: float) -> tuple[bytes, ...]:
    """What a line recorded at `instant` holds, each way a stream writes it: its whole part up to its dot, never its first digits
    alone (every instant of a stream opens with the same ones: a read at instant 1 parsed each of its lines); a whole number
    also as one written with no dot."""
    said = repr(instant)
    whole, dot, _rest = said.partition(".")
    ends = (said,) if not dot else (f"{whole}.", *((f"{whole},", f"{whole}}}") if instant.is_integer() else ()))
    return tuple(f'"at":{space}{end}'.encode() for end in ends for space in ("", " "))


class _Stream:
    """A run's stream read for the calls of one instant."""

    def __init__(self, run: reg.AgentRun, lines: _Lines) -> None:
        self.run, self.lines = run, lines

    def at(self, instant: float, call: str = "") -> list[tuple[int, dict]]:
        """Every line of a call, of a call's answer or of a message it sent, recorded at `instant`; `call`: of that id only."""
        needles = (_key("tool_id", call), _key("event_id", call)) if call else _written(instant)
        found: dict[int, dict] = {}
        for needle in needles:
            for start, value in self.lines.holding(needle):
                sent = value.get("kind") == "message" and value.get("from_run") == self.run.run_id and value.get("to_run") != self.run.run_id
                named = not call or call == (value.get("event_id") if sent else value.get("tool_id"))
                if named and _instant(value) == instant and (value.get("kind") in ("tool", "tool_result") or sent):
                    found[start] = value
        return sorted(found.items())

    def call_of(self, start: int, answer: dict) -> tuple[int, dict] | None:
        """The call an answer line answers: the last line of that call before it."""
        call = str(answer.get("tool_id") or "")
        found = next(((first, value) for first, value in self.lines.holding(_key("tool_id", call), end=start, backwards=True)
                      if value.get("kind") == "tool" and value.get("tool_id") == call), None) if call else None
        return None if found is None or self._turned(found[0], start) else found

    def _turned(self, start: int, end: int) -> bool:
        """Whether a turn (or its program) started between two lines: a call still open there was never answered, and its id may be given again."""
        return self.lines.bytes.find(b'"kind":"started"', start, end) >= 0

    def answer_of(self, start: int, call: dict) -> tuple[int, dict] | None:
        """The answer of a call line: the first answer to its id after it, within its turn (the call said again while it runs is the same call)."""
        name = str(call.get("tool_id") or "")
        found = next(((first, value) for first, value in self.lines.holding(_key("tool_id", name), start=self.lines.line(start)[1])
                      if value.get("kind") == "tool_result" and value.get("tool_id") == name), None) if name else None
        return None if found is None or self._turned(start, found[0]) else found


class _Program:
    """The program's own stream of one run, for one read of its calls: opened once, and a line read for one call is not read
    again for the next, however many of the calls asked share an id (Codex counts from `item_0` each turn: forty turns, forty
    calls of that name, each said by its own two lines among eighty)."""

    #: Lines holding one id that are all read to find who says a call: past it the id is given again and again, and the lines
    #: the call was read from (`raw_index`) are read first. Also the lines whose texts stay at hand between two looks.
    _FEW = 4

    def __init__(self, run: reg.AgentRun) -> None:
        self._run = run
        self._program = PROVIDERS.get(run.provider)
        self._raw: _Lines | None = None   # None: no reader for this program, or its stream is not kept
        self._holding: dict[str, tuple[int, ...]] = {}
        self._saying: dict[str, tuple[tuple[int, bool], ...]] = {}
        self._texts: OrderedDict[int, tuple[tuple[str, bool, str], ...]] = OrderedDict()

    def __enter__(self) -> "_Program":
        if self._program is not None and (file := reg.raw_stream(self._run.run_id)) is not None:
            try:
                self._raw = _Lines(file)
            except OSError:
                file.close()
            else:
                self._kept = reg.KeptSession(self._run)
        return self

    def __exit__(self, *_exc: object) -> None:
        if self._raw is not None:
            self._raw.close()

    def _said(self, start: int, call: str) -> tuple[tuple[bool, str], ...]:
        """What the line starting at `start` says in full of call `call`, as (the side, the text) in its order; nothing for a
        line that does not read."""
        if (texts := self._texts.get(start)) is None:
            try:
                texts = self._program.whole_texts(self._raw.text(start), self._kept.item)
            except (ValueError, TypeError, AttributeError, KeyError):
                texts = ()
            self._texts[start] = texts
            while len(self._texts) > self._FEW:
                self._texts.popitem(last=False)
        return tuple((side, text) for name, side, text in texts if name == call)

    def _saying_it(self, call: str) -> tuple[tuple[int, bool], ...]:
        """Every line that says call `call`, with the side it says: each read once for the whole read, its text not kept."""
        if (saying := self._saying.get(call)) is None:
            saying = self._saying[call] = tuple((start, side) for start in self._holding[call] for side, _text in self._said(start, call))
        return saying

    def whole(self, call: str, lines: tuple[dict, ...]) -> dict[bool, str]:
        """What the stream says in full of call `call`, by side (False what it was given, True what it answered, when one of
        `lines` is its answer): the text of the program line each of `lines` was read from (`raw_index`), else of the only line
        that says that side."""
        if self._raw is None or not call:
            return {}
        try:
            if (holding := self._holding.get(call)) is None:
                holding = self._holding[call] = tuple(self._raw.starts(json.dumps(call, ensure_ascii=False).encode()))
            wanted = {value.get("raw_index") for value in lines} - {None}
            own = len(holding) > self._FEW   # given again and again: the lines this call was read from, before any other
            saying = (tuple((start, side) for start in holding if self._raw.number(start) in wanted for side, _text in self._said(start, call))
                      if own else self._saying_it(call))
            found: dict[bool, str] = {}
            for asked in (False, True) if any(value.get("kind") == "tool_result" for value in lines) else (False,):
                starts = [start for start, side in saying if side == asked]
                if own and not starts:   # none of its own lines says it (a record that names no line): the only line that does
                    starts = [start for start, side in self._saying_it(call) if side == asked]
                    starts = starts if len(starts) == 1 else []
                elif not own and len(starts) > 1:   # an id its program gives again: the line this call was read from
                    starts = [start for start in starts if self._raw.number(start) in wanted]
                if starts:   # a call said again as it ends says what it was given whole
                    found[asked] = [text for side, text in self._said(starts[-1], call) if side == asked][-1]
            return found
        except OSError:
            return {}


_kept: OrderedDict[tuple[str, float, str], tuple[RecordedCall, ...]] = OrderedDict()
_kept_lock = threading.Lock()


def calls_at(run: reg.AgentRun, instant: float, call: str = "") -> tuple[RecordedCall, ...]:
    """The calls run `run`'s stream holds at `instant` (`call`: of that id only), whole, `CALLS_MAX + 1` at most (one more than
    an answer carries: there are others); none when it holds no call there. Once all are answered they are kept a moment: the
    parts of a long text are each asked on their own."""
    key = (run.run_id, instant, call)
    with _kept_lock:
        if (held := _kept.get(key)) is not None:
            _kept.move_to_end(key)
            return held
    found: dict[int, RecordedCall] = {}
    settled = True
    try:
        with _Lines(reg.events_path(run.run_id).open("rb")) as lines, _Program(run) as program:
            stream = _Stream(run, lines)
            for start, value in stream.at(instant, call):
                if value.get("kind") == "message":
                    found.setdefault(start, RecordedCall(str(value.get("event_id") or ""), (lines.text(start),), Said(str(value.get("text") or ""))))
                    continue
                answered = value.get("kind") == "tool_result"
                call = stream.call_of(start, value) if answered else (start, value)
                answer = (start, value) if answered else stream.answer_of(start, value)
                first = call or answer
                if first[0] in found or len(found) > CALLS_MAX:
                    continue
                said = tuple(pair for pair in (call, answer) if pair is not None)
                name = str(first[1].get("tool_id") or "")
                whole = program.whole(name, tuple(value for _start, value in said))
                given = str(first[1].get("tool_input") or "")
                short = str(answer[1].get("text") or "") if answer is not None else None
                settled = settled and answer is not None
                found[first[0]] = RecordedCall(
                    name, tuple(lines.text(at) for at, _value in said),
                    Said(whole[False]) if False in whole else Said(given, not clipped(given)),
                    None if short is None else Said(whole[True]) if True in whole else Said(short, not clipped(short)))
    except OSError:
        return ()
    calls = tuple(found[start] for start in sorted(found))
    if calls and settled:
        with _kept_lock:
            _kept[key] = calls
            while len(_kept) > _KEPT or (len(_kept) > 1 and sum(call.weight for held in _kept.values() for call in held) > _KEPT_CHARS):
                _kept.popitem(last=False)
    return calls
