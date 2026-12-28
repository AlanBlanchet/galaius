"""A run's calls whole, for a reader that holds one of its lines: what each was given and what it answered, read where its program
wrote them. The run's stream (`registry.events_path`) keeps a short form of both, with the place of the program's own line
(`raw_index`); the program's stream (`registry.raw_events_path`) keeps them whole, as long as it is kept.

A line is asked by its instant (`at`) and, when its reader knows it, its call's id: every such call the stream holds at that
instant, or answered at it, is returned with the stream lines that say it (a stream read in one go gives all its lines one
instant: the id then tells them apart). Both files are searched for the bytes that name what is asked, never parsed whole: one
of 100 MB is common."""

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

    def holding(self, needle: bytes, start: int = 0, end: int | None = None, backwards: bool = False):
        """Each whole line holding `needle` between `start` and `end`, once, as (its start, its value); from the end first when `backwards`."""
        end = len(self.bytes) if end is None else end
        while start < end:
            found = self.bytes.rfind(needle, start, end) if backwards else self.bytes.find(needle, start, end)
            if found < 0:
                return
            first, last = self.line(found)
            if last > first:
                try:
                    value = json.loads(self.bytes[first:last])
                except ValueError:
                    value = None
                if isinstance(value, dict):
                    yield first, value
            if backwards:
                end = first
            else:
                start = max(last, found) + 1

    def text(self, start: int) -> str:
        """The line starting at byte `start`, as written."""
        return self.bytes[start:self.line(start)[1]].decode("utf-8", "replace")

    def number(self, offset: int) -> int:
        """How many lines stand before byte `offset`."""
        count, at = 0, 0
        while at < offset:
            count += self.bytes[at:min(offset, at + _CHUNK)].count(b"\n")
            at += _CHUNK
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


def _whole(run: reg.AgentRun, call: str, lines: tuple[dict, ...]) -> dict[bool, str]:
    """What the program's own stream says in full of call `call`, by side (False what it was given, True what it answered): the text
    of the program line each of `lines` was read from (`raw_index`), else of the only line that says that side."""
    program = PROVIDERS.get(run.provider)
    if program is None or not call or (file := reg.raw_stream(run.run_id)) is None:
        return {}
    kept = reg.KeptSession(run)
    wanted = {value.get("raw_index") for value in lines} - {None}
    said: dict[bool, list[tuple[int, str]]] = {False: [], True: []}
    try:
        with _Lines(file) as raw:
            for start, value in raw.holding(json.dumps(call, ensure_ascii=False).encode()):
                try:
                    texts = program.whole_texts(raw.text(start), kept.item)
                except (ValueError, TypeError, AttributeError, KeyError):
                    continue
                for name, side, text in texts:
                    if name == call:
                        said[side].append((start, text))
            found: dict[bool, str] = {}
            for side, texts in said.items():
                if len(texts) > 1:   # an id its program gives again (Codex counts from `item_0` each turn): the line this call was read from
                    texts = [(start, text) for start, text in texts if raw.number(start) in wanted]
                if texts:
                    found[side] = texts[-1][1]   # a call said again as it ends says what it was given whole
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
        with _Lines(reg.events_path(run.run_id).open("rb")) as lines:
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
                whole = _whole(run, name, tuple(value for _start, value in said))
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
