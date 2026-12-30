"""Files an agent writes in any format the person opens (`create_file`): one registry entry per format, each turning the
same few fields — text, a table, sheets, a mail's header — into its bytes, locally and at no cost.

The formats and the content type each is served with are the contract's (`galaius_core.FILE_TYPES`); a format missing
here, or one here the contract does not name, fails at import."""

import csv
import io
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from abc import ABC, abstractmethod
from contextlib import contextmanager, suppress
from collections.abc import Iterable, Iterator
from email import message_from_bytes
from email.message import EmailMessage
from email.policy import default
from pathlib import Path, PurePosixPath
from typing import Annotated, BinaryIO, ClassVar, Literal, NamedTuple, Self
from unicodedata import category

from docx import Document
from galaius_core import ATTACHED_FILE_MAX, CREATE_FILE_TYPES, FILE_CONTENT_TYPES, FILE_KEY, KEPT_FILE_MAX, FileStory, HandedFile, NewsFile, file_key, key_suffix, project_hidden
from docx.shared import Mm
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font
from pptx import Presentation
from pydantic import AfterValidator, BaseModel, Field, model_validator

from galaius.agents import registry as reg
from galaius.agents.messaging import asking_run
from galaius.agents.providers import PROVIDERS
from galaius.agents.catalog.vocabulary import TouchScope
from galaius.account.caller import Caller
from galaius.isolation.fence import INSTRUCTIONS, STEERING
from galaius.host.pinned_directory import PinnedDirectory

logger = logging.getLogger(__name__)

#: One cell of a table: what a spreadsheet keeps as a value of its own type.
Cell = str | int | float | bool | None
Rows = list[list[Cell]]


def kept_path(path: str, suffixes: Iterable[str] | None = FILE_CONTENT_TYPES) -> str:
    """Relative to the working folder, '/'-separated and written plainly, never climbing, hidden, absolute or an agent's
    steering file (a CLAUDE.md written here would steer the next agent), with one of `suffixes` (every kept file's,
    `FILE_TYPES`, by default; None: any)."""
    allowed = None if suffixes is None else set(suffixes)
    parts = PurePosixPath(path).parts
    if (not parts or str(PurePosixPath(path)) != path or path.startswith(("/", "~")) or "\\" in path or ":" in path
            or any(part.startswith(".") or part.casefold() in STEERING | INSTRUCTIONS for part in parts)
            or (allowed is not None and PurePosixPath(path).suffix.lower() not in allowed)):
        raise ValueError(f"{path!r}: a path inside your working folder" + ("" if allowed is None else f" ending in one of {', '.join(sorted(allowed))}"))
    return path


def _address(address: str) -> str:
    """One plain address on one line: a line break would add a mail header of its own (a hidden Bcc)."""
    if not re.fullmatch(r"[^@\s<>,;\"]+@[^@\s<>,;\"]+\.[^@\s<>,;\"]+", address):
        raise ValueError(f"{address!r}: each recipient is one plain address (name@domain.tld)")
    return address


def _one_line(text: str) -> str:
    if re.search(r"[\r\n]", text):
        raise ValueError("a mail subject holds no line break")
    return text


#: A path `create_file` writes: one of its own formats (`CREATE_FILE_TYPES`).
PlainPath = Annotated[str, AfterValidator(lambda path: kept_path(path, dict(CREATE_FILE_TYPES)))]
Address = Annotated[str, AfterValidator(_address)]


class FileSpec(BaseModel):
    """What an agent asks `create_file` for. `path`'s suffix picks the format; each format reads the fields it takes."""

    path: PlainPath
    #: Text: the whole file (txt, md, json), the body (eml), Markdown-lite (docx, pptx: `#` headings, `-` bullets,
    #: paragraphs; a pptx slide per `#` heading), or Typst markup (pdf).
    content: str = ""
    #: A file a community agent this run started wrote in its own folder (`passed_on`), whose text is `content`: passed
    #: on to the person unread by the run asking, a stranger's words never in its context.
    content_from: str | None = Field(default=None, max_length=4096)
    #: A table: its first row is the header (csv, xlsx, docx, pdf).
    rows: Rows = Field(default_factory=list)
    #: Several named sheets (xlsx), each a table.
    sheets: dict[str, Rows] = Field(default_factory=dict)
    #: A mail draft's subject, recipients and attachments (eml); never sent. An attachment is a file this run wrote with
    #: create_file (`write` checks it), by its path.
    subject: Annotated[str, AfterValidator(_one_line)] = ""
    to: list[Address] = Field(default_factory=list)
    cc: list[Address] = Field(default_factory=list)
    attach: list[PlainPath] = Field(default_factory=list, max_length=10)
    #: The attachments' bytes by file name, as `write` read them (never given by an agent).
    attached: dict[str, bytes] = Field(default_factory=dict, exclude=True)

    @model_validator(mode="after")
    def attached_to_a_mail(self) -> "FileSpec":
        if self.attach and self.suffix != ".eml":
            raise ValueError("only a mail draft (.eml) takes attachments")
        if self.content_from is not None and self.content:
            raise ValueError("give content or content_from, not both")
        return self

    @property
    def suffix(self) -> str:
        return PurePosixPath(self.path).suffix.lower()


class Block(NamedTuple):
    """One block of Markdown-lite text: a heading (its level), a bullet, a numbered item, or a paragraph (level 0)."""

    kind: Literal["heading", "bullet", "numbered", "paragraph"]
    text: str
    level: int = 0


class Span(NamedTuple):
    """A stretch of a block's text in one style: `**bold**`, `*italic*`, `` `code` `` or plain."""

    text: str
    bold: bool = False
    italic: bool = False
    code: bool = False


_INLINE = re.compile(r"\*\*\*(?P<both>.+?)\*\*\*|\*\*(?P<bold>.+?)\*\*|`(?P<code>[^`]+)`|(?<![\w*])\*(?P<italic>[^*\s][^*]*?)\*(?![\w*])")
#: The face a `code` span is set in, in a document and a deck alike.
CODE_FONT = "Consolas"


def spans(text: str) -> Iterator[Span]:
    """`text` cut into its styled stretches, the marks themselves dropped: a document shows bold, never `**`."""
    at = 0
    for found in _INLINE.finditer(text):
        if found.start() > at:
            yield Span(text[at:found.start()])
        yield Span(found["both"] or found["bold"] or found["code"] or found["italic"], bold=found["both"] is not None or found["bold"] is not None,
                   italic=found["both"] is not None or found["italic"] is not None, code=found["code"] is not None)
        at = found.end()
    if at < len(text):
        yield Span(text[at:])


def styled(font, span: Span) -> None:
    """`span`'s style on a run's `font` (a document's and a deck's take the same attributes)."""
    font.bold, font.italic = span.bold or None, span.italic or None
    if span.code:
        font.name = CODE_FONT


def plain(text: str) -> str:
    """`text` without its inline marks (a slide title, a sheet's words)."""
    return "".join(span.text for span in spans(text))


def blocks(text: str) -> Iterator[Block]:
    """`text` as headings (`#`..`######`), bullets (`-`, `*`), numbered items (`1.`, `1)`) and paragraphs (consecutive
    lines joined, a blank line between two)."""
    paragraph: list[str] = []
    for line in [*text.splitlines(), ""]:
        stripped = line.strip()
        heading = re.match(r"(#{1,6})\s+(.*)", stripped)
        bullet = re.match(r"[-*]\s+(.*)", stripped)
        numbered = re.match(r"\d{1,3}[.)]\s+(.*)", stripped)
        if paragraph and (not stripped or heading or bullet or numbered):
            yield Block("paragraph", " ".join(paragraph))
            paragraph = []
        if heading:
            yield Block("heading", heading[2], len(heading[1]))
        elif bullet:
            yield Block("bullet", bullet[1])
        elif numbered:
            yield Block("numbered", numbered[1])
        elif stripped:
            paragraph.append(stripped)


class FileFormat(ABC):
    """One format `create_file` writes: its suffixes and how a spec becomes its bytes. A leaf registers itself."""

    suffixes: ClassVar[tuple[str, ...]]
    #: The spec fields it needs filled, at least one of them.
    reads: ClassVar[tuple[str, ...]] = ("content",)
    registry: ClassVar[dict[str, "FileFormat"]] = {}

    def __init_subclass__(cls) -> None:
        super().__init_subclass__()
        for suffix in cls.suffixes:
            FileFormat.registry[suffix] = cls()

    @classmethod
    def of(cls, spec: FileSpec) -> "FileFormat":
        return cls.registry[spec.suffix]

    def bytes(self, spec: FileSpec) -> bytes:
        if not any(getattr(spec, field) for field in self.reads):
            raise ValueError(f"a {spec.suffix} file needs {' or '.join(self.reads)}")
        return self.render(spec)

    @abstractmethod
    def render(self, spec: FileSpec) -> bytes: ...


class Text(FileFormat):
    suffixes = (".txt", ".md")

    def render(self, spec: FileSpec) -> bytes:
        return spec.content.encode()


class Json(FileFormat):
    suffixes = (".json",)

    def render(self, spec: FileSpec) -> bytes:
        return json.dumps(json.loads(spec.content), indent=2, ensure_ascii=False).encode() + b"\n"


def _inert(cell: Cell) -> Cell:
    """A text cell a spreadsheet would run as a formula (`=`, `+`, `-`, `@`, a tab or a carriage return first) kept as
    text, as written; numbers stay numbers."""
    return "'" + cell if isinstance(cell, str) and cell[:1] in ("=", "+", "-", "@", "\t", "\r") else cell


class Csv(FileFormat):
    suffixes = (".csv",)
    reads = ("rows",)

    def render(self, spec: FileSpec) -> bytes:
        out = io.StringIO()
        csv.writer(out).writerows(["" if cell is None else _inert(cell) for cell in row] for row in spec.rows)
        return ("\ufeff" + out.getvalue()).encode()  # a byte-order mark: a spreadsheet reads it as UTF-8


class Eml(FileFormat):
    """A mail DRAFT: opened in a mail program, ready to check and send by the person; galaius never sends it."""

    suffixes = (".eml",)

    def render(self, spec: FileSpec) -> bytes:
        message = EmailMessage()
        for header, addresses in (("To", spec.to), ("Cc", spec.cc)):
            if addresses:
                message[header] = ", ".join(addresses)
        message["Subject"] = spec.subject
        message["X-Unsent"] = "1"  # opened as a draft to send, not a received mail
        message.set_content(spec.content)
        for name, data in spec.attached.items():
            kind, _, subtype = FILE_CONTENT_TYPES[PurePosixPath(name).suffix.lower()].partition("/")
            if kind == "message":  # a mail attached as itself (message/rfc822 takes no base64 encoding)
                message.add_attachment(message_from_bytes(data, policy=default), filename=name)
            else:
                message.add_attachment(data, maintype=kind, subtype=subtype, filename=name)
        return bytes(message)


class Docx(FileFormat):
    suffixes = (".docx",)
    reads = ("content", "rows")

    def render(self, spec: FileSpec) -> bytes:
        document = Document()
        for section in document.sections:  # A4, the page his printer and readers use (python-docx starts on Letter)
            section.page_width, section.page_height = Mm(210), Mm(297)
        for block in blocks(spec.content):
            paragraph = document.add_heading("", level=block.level) if block.kind == "heading" else \
                document.add_paragraph(style={"bullet": "List Bullet", "numbered": "List Number"}.get(block.kind))
            for span in spans(block.text):
                styled(paragraph.add_run(span.text).font, span)
        if spec.rows:
            width = max(len(row) for row in spec.rows)
            table = document.add_table(rows=0, cols=width, style="Table Grid")
            for number, row in enumerate(spec.rows):
                cells = table.add_row().cells
                for cell, value in zip(cells, row):
                    cell.text = "" if value is None else str(value)
                    if number == 0:
                        for run in cell.paragraphs[0].runs:
                            run.bold = True
        out = io.BytesIO()
        document.save(out)
        return out.getvalue()


class Xlsx(FileFormat):
    """A workbook: a sheet per name, its first row the header (bold, kept in view, filterable), each column as wide as
    its longest cell up to `COLUMN_MAX` characters, a longer cell wrapped inside that width; printed on A4, one page wide."""

    suffixes = (".xlsx",)
    reads = ("rows", "sheets")
    COLUMN_MAX: ClassVar[int] = 60

    def render(self, spec: FileSpec) -> bytes:
        book = Workbook()
        book.remove(book.active)
        for name, rows in (spec.sheets or {"Sheet1": spec.rows}).items():
            sheet = book.create_sheet(_sheet_name(name))
            for row in rows:
                sheet.append(row)
                for cell in sheet[sheet.max_row]:
                    if isinstance(cell.value, str) and cell.value.startswith("="):
                        cell.data_type = "s"  # his text, never a formula the sheet runs
            if rows:
                for cell in sheet[1]:
                    cell.font = Font(bold=True)
                sheet.freeze_panes, sheet.auto_filter.ref = "A2", sheet.dimensions
            for column in sheet.columns:
                sheet.column_dimensions[column[0].column_letter].width = min(self.COLUMN_MAX, 2 + max(len(str(cell.value or "")) for cell in column))
                for cell in column:
                    if len(str(cell.value or "")) > self.COLUMN_MAX:
                        cell.alignment = Alignment(wrap_text=True, vertical="top")
            sheet.page_setup.paperSize, sheet.page_setup.orientation = sheet.PAPERSIZE_A4, "landscape"
            sheet.sheet_properties.pageSetUpPr.fitToPage, sheet.page_setup.fitToWidth, sheet.page_setup.fitToHeight = True, 1, 0
        out = io.BytesIO()
        book.save(out)
        return out.getvalue()


def _sheet_name(name: str) -> str:
    """`name` as a sheet may be named: none of `[]:*?/\\`, at most 31 characters, never empty."""
    return re.sub(r"[\[\]:*?/\\]", " ", name).strip()[:31] or "Sheet"


class Pptx(FileFormat):
    """A deck: a slide per `#` heading, its bullets and paragraphs below it."""

    suffixes = (".pptx",)

    def render(self, spec: FileSpec) -> bytes:
        deck = Presentation()
        body = None
        for block in blocks(spec.content):
            if block.kind == "heading" or body is None:
                slide = deck.slides.add_slide(deck.slide_layouts[1])
                slide.shapes.title.text = plain(block.text) if block.kind == "heading" else ""
                body = slide.placeholders[1].text_frame
                body.text = ""
                if block.kind == "heading":
                    continue
            paragraph = body.paragraphs[0] if not body.paragraphs[0].runs else body.add_paragraph()
            for span in spans(block.text):
                run = paragraph.add_run()
                run.text = span.text
                styled(run.font, span)
        out = io.BytesIO()
        deck.save(out)
        return out.getvalue()


class Pdf(FileFormat):
    """Typst markup compiled here, a table after it when `rows` are given. Compiled apart (`COMPILE`): in a process of
    its own that bounds its own memory (on Linux), stopped after `SECONDS`, from an empty folder (`#read` and `#image` reach no
    file of his), with no package and no network: every proxy points nowhere, which is what stops a package fetch
    (`@preview/…`); the `"@` check before only says so in plain words."""

    suffixes = (".pdf",)
    reads = ("content", "rows")
    #: The compiler's process, run with the source's file, its (empty) root folder and its memory bound in bytes. Exit 3:
    #: no compiler here (never the markup's fault).
    COMPILE: ClassVar[str] = (
        "import sys\n"
        # Linux alone enforces an address-space bound: Windows has no `resource`, macOS refuses the call (2026-11-01
        # runner: « current limit exceeds maximum limit »), so the bound there is the timeout alone.
        "if sys.platform.startswith('linux'):\n    import resource\n    resource.setrlimit(resource.RLIMIT_AS, (int(sys.argv[3]),) * 2)\n"
        "try:\n    import typst\nexcept ImportError:\n    sys.exit(3)\n"
        "sys.stdout.buffer.write(typst.compile(sys.argv[1], root=sys.argv[2], package_path=sys.argv[2], package_cache_path=sys.argv[2]))\n")
    SECONDS: ClassVar[float] = 60.0
    MEMORY: ClassVar[int] = 2 * 1024**3

    def render(self, spec: FileSpec) -> bytes:
        source = spec.content
        if re.search(r'"@', source):
            raise ValueError("a PDF here imports no Typst package (`@preview/...`): write the markup itself")
        if spec.rows:
            width = max(len(row) for row in spec.rows)
            cells = ", ".join(_typst_string(cell) for row in spec.rows for cell in [*row, *[None] * (width - len(row))])
            source += f"\n\n#table(columns: {width}, {cells})\n"
        with tempfile.TemporaryDirectory(prefix="galaius-typst-") as root:
            main = Path(root) / "main.typ"
            main.write_text(source, encoding="utf-8")
            try:
                done = subprocess.run([sys.executable, "-I", "-c", self.COMPILE, str(main), root, str(self.MEMORY)], capture_output=True,
                                      timeout=self.SECONDS, env=offline_environment())
            except subprocess.TimeoutExpired:
                raise ValueError(f"the PDF did not compile within {self.SECONDS:.0f} s") from None
        if done.returncode == 3:
            raise OSError("this computer's galaius has no PDF compiler (typst): reinstall galaius")
        if done.returncode or not done.stdout.startswith(b"%PDF"):
            said = done.stderr.decode(errors="replace").strip().splitlines()
            raise ValueError("the Typst markup did not compile: " + (said[-1] if said else f"exit {done.returncode}"))
        return done.stdout


def _typst_string(value: Cell) -> str:
    """`value` as a Typst string literal: quoted, its backslashes and quotes escaped, control characters dropped."""
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", "" if value is None else str(value))
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


if FileFormat.registry.keys() != dict(CREATE_FILE_TYPES).keys():
    raise RuntimeError(f"create_file formats {sorted(FileFormat.registry)} differ from the contract's {sorted(dict(CREATE_FILE_TYPES))}")


class Written(NamedTuple):
    path: Path
    size: int
    #: Its kept copy's key (`reg.RunFiles`) when an agent run asked; None for a person's own session.
    key: str | None
    #: What its key carries (`FileStory`): the run that made it, from which kept files, in place of which.
    story: FileStory | None = None


def write(spec: FileSpec, *, replace: bool, sources: Iterable[str] = (), replaces: str | None = None) -> Written:
    """`spec` written as its format in the caller's working folder (`save`), a mail draft's attachments read first
    (`_attachments`: for an agent run, only files it wrote itself)."""
    if spec.attach:
        spec = spec.model_copy(update={"attached": _attachments(spec.attach, asking())})
    if spec.content_from is not None:
        spec = spec.model_copy(update={"content": passed_on(spec.content_from, asking())})
    return save(spec.path, FileFormat.of(spec).bytes(spec), replace=replace, sources=sources, replaces=replaces)


#: The most a community agent's file weighs that its caller passes on (`passed_on`).
PASSED_ON_MAX = 1024 * 1024


def passed_on(path: str, run: "reg.AgentRun | None") -> str:
    """The text of file `path` a community agent `run` started wrote in its own folder (`CommunityAgent.work`), for `run`
    to pass on unread: the only file of a community agent an agent's file tool reads. PermissionError for any other file,
    a person's own session included; ValueError: not a UTF-8 text file of at most `PASSED_ON_MAX` bytes."""
    if run is None:
        raise PermissionError("content_from passes on the file of a community agent your agent run started; this session is none")
    # This system's own path rules (a Windows `C:\…` is no POSIX path), normalised without following a link.
    target = Path(os.path.normpath(Path(path).expanduser()))
    works = [child.community.work.resolve() for child in reg.children_of(run.run_id) if child.community is not None and child.community.work is not None]
    work = next((work for work in works if target.is_absolute() and target.is_relative_to(work)), None)
    if work is None or target == work:
        raise PermissionError(f"{path}: content_from reads only a file in the folder of a community agent this run started")
    with _plain_file(work, target.relative_to(work).as_posix(), "that community agent's folder") as handle:
        data = handle.read(PASSED_ON_MAX + 1)
    if len(data) > PASSED_ON_MAX:
        raise ValueError(f"{path} weighs more than the {PASSED_ON_MAX // 1024} KiB content_from passes on")
    try:
        return data.decode()
    except UnicodeDecodeError as error:
        raise ValueError(f"{path} is not UTF-8 text") from error


def asking() -> "reg.AgentRun | None":
    """The agent run asking (`asking_run`: its process ancestry first, never only what its environment claims); None for a
    person's own session. PermissionError: this process names a run this computer does not know."""
    asked = asking_run()
    if asked is None and Caller.current().environment.get("GALAIUS_RUN_ID"):
        raise PermissionError("this process names an agent run this computer does not know")
    return reg.get_run(asked) if asked is not None else None


def writable(path: str, *, any_suffix: bool = False) -> tuple[str, Caller, "reg.AgentRun | None", Path]:
    """Where `save` would write `path`, refused (ValueError, PermissionError) where it may not: a path of `kept_path`, a
    run that reads only, a fenced run's level that is no `write` / `sandbox`. Asked before a paid job (`galaius.media.platform`),
    so nothing is charged that cannot be kept."""
    path = kept_path(path, None if any_suffix else FILE_CONTENT_TYPES)
    caller = Caller.current()
    run = asking()
    target = caller.cwd.resolve() / path
    if run is not None and (provider := PROVIDERS.get(run.provider)) is not None and provider.touch_of(run.permission_mode) == TouchScope.READ_ONLY:
        raise PermissionError("this run reads only: it writes no file")
    if run is not None and run.fence is not None:
        _reachable(run.fence, target, WRITE_LEVELS, "write")
    return path, caller, run, target


def save(path: str, data: bytes | Path, *, replace: bool, sources: Iterable[str] = (), replaces: str | None = None, any_suffix: bool = False) -> Written:
    """`data` (its bytes, or a private file a tool made them in, copied in parts and hashed as they are written, never read
    whole) saved at `path` (`kept_path`: one of `FILE_TYPES`) in the caller's working folder: only where the caller's
    run may write (its fence's `write` / `sandbox` levels, its project folder; anywhere in that folder for a run with no
    fence, which writes there itself), every folder on the way reached without a link and made when missing, a file
    already there only when `replace`, written whole or not at all; then kept for the web (`reg.RunFiles`) under the run
    asking (`asking`), refused before anything is written when larger than it keeps (`RunFiles.fits`). What `create_file`
    and every file tool write (`galaius.media.platform`, `galaius.media.video`). `any_suffix`: a file of any format (`open_kept`), not only `FILE_TYPES`. `sources` and `replaces`: the kept files (keys
    the run holds) the agent says it made this from and in place of, recorded in its story."""
    path, caller, run, target = writable(path, any_suffix=any_suffix)
    *folders, name = PurePosixPath(path).parts
    suffix, size = key_suffix(path), len(data) if isinstance(data, bytes) else data.stat().st_size
    if run is not None:
        reg.RunFiles.fits(size)
    story = story_of(run, sources, replaces, size)
    with PinnedDirectory.open(caller.cwd.resolve(), *folders, create=True) as folder:
        staged = f".{name}.{os.urandom(6).hex()}.new"
        with os.fdopen(folder.file(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644), "wb") as handle:

            def written() -> Iterator[bytes]:
                for part in (data,) if isinstance(data, bytes) else reg.file_parts(data):
                    handle.write(part)
                    yield part
            key = file_key(written(), suffix)
        try:
            if replace:
                folder.replace(staged, folder, name)
            else:
                folder.link(staged, folder, name)  # fails when the name is taken, even by a file made a moment ago
        except FileExistsError:
            raise ValueError(f"{path} exists already: pass replace to write over it") from None
        finally:
            with suppress(FileNotFoundError):
                folder.unlink(staged)
    kept = reg.RunFiles.keep(run.run_id, data, suffix, key, HandedFile(key=key, name=name, story=story)) if run is not None and story is not None else None
    # The same bytes again (a retried call, a file made twice): the story it was first kept with stays, so the answer is the same.
    held = reg.RunFiles.entry(run.run_id, key) if kept is not None and run is not None else None
    if kept is not None and run is not None:
        _to_the_web(run.run_id, key, size)
    return Written(target, size, kept, held.story if held is not None else story)


def _to_the_web(run_id: str, key: str, size: int) -> None:
    """The file run `run_id` just made shows in its person's chat, there to open with this computer off too: handed to the web
    (`RunFiles.hand_to_web`), whatever started that run, and sent by the machine service (`FilesUp`). What cannot go is said in the log alone:
    the file is made."""
    from galaius.machine.files_up import FilesUp   # noqa: PLC0415 — circular: the link's modules read this one's registry

    if size > FilesUp.LARGEST:
        logger.info("run %s: file %s (%d bytes) is larger than Galaius keeps: read from this computer", run_id[:8], key, size)
        return
    try:
        reg.RunFiles.hand_to_web(run_id, [key])
        FilesUp.note(run_id, key, made=True)
    except (OSError, ValueError) as error:
        logger.info("run %s: file %s stays on this computer: %s", run_id[:8], key, error)


def story_of(run: "reg.AgentRun | None", sources: Iterable[str], replaces: str | None, size: int | None = None) -> FileStory | None:
    """The story a file `run` makes now carries: its maker, the kept files the agent says it made it from and in place of (each
    one `run` holds: made or handed), the time. None for a person's own session, which keeps nothing. ValueError: a key
    it does not hold, or more sources than a story names."""
    if run is None:
        if sources or replaces:
            raise ValueError("from_files and replaces name files an agent run holds: this session is none")
        return None
    named = tuple(dict.fromkeys(sources))
    for key in (*named, *([replaces] if replaces else [])):
        if not reg.RunFiles.holds(run.run_id, key):
            raise ValueError(f"{key}: not a file this run holds (made here, or handed to it by key)")
    try:
        return FileStory(maker=run.run_id, sources=named, replaces=replaces, at=time.time(), size=size)
    except ValueError as error:
        raise ValueError(str(error).splitlines()[0]) from error


#: What says a file holds a secret, refused by `keep` (a card is read by everyone who reads the conversation): a word in its name, or a name
#: that ends on « key » as a word (`key.txt`, `serverKey.json`; never « key figures » nor « turkey »); the same of a folder it is in, but
#: for « token » (a folder of design tokens holds colours); the line that opens a private key. The fence blanks credential files by their
#: exact names only; this adds the names and contents a person would not share.
SECRET_WORDS = ("secret", "token", "passw", "credential", "apikey", "api_key", "api-key", "private_key", "private-key", "privatekey")
_KEY_NAME = re.compile(r"(?:^|[^A-Za-z]|(?<=[a-z])(?=K))(?i:keys?)[\W\d_]*?(?:\.|$)")
_PRIVATE_KEY = re.compile(rb"-----BEGIN [A-Z ]{0,40}PRIVATE KEY(?: BLOCK)?-----")
#: The most `_PRIVATE_KEY` matches: what one part of a file is searched with of the part before.
_PRIVATE_KEY_MOST = 80


def secret_refusal(path: str) -> str | None:
    """Why file `path` (by its name and its folders') is never kept, None when they say nothing."""
    *folders, name = PurePosixPath(path).parts
    for part, words in ((name, SECRET_WORDS), *((folder, tuple(word for word in SECRET_WORDS if word != "token")) for folder in folders)):
        said = next((word for word in words if word in part.casefold()), None) or ("key" if _KEY_NAME.search(part) else None)
        if said is not None:
            whose = "its name says it holds" if part is name else f"its folder « {part} » says it holds"
            return f"{path}: {whose} a secret (« {said} »): a kept file is shown to everyone who reads this conversation"
    return None


def _holds_private_key(path: Path) -> bool:
    """Whether the file at `path` opens a private key anywhere in it, read in parts."""
    last = b""
    for part in reg.file_parts(path):
        if _PRIVATE_KEY.search(last + part):
            return True
        last = part[-_PRIVATE_KEY_MOST:]
    return False


def _screened(path: str, into: Path, max_bytes: int) -> tuple[str, int]:
    """The file at `path` in the caller's working folder copied to `into`: its key and its size. What leaves an agent's folder for the
    person is read through this one gate: as any working file is (`_working`: no link, no hidden or credential-store name, its
    fence's levels), neither its name nor its folder's saying a secret, no private key anywhere in it, at most `max_bytes`. ValueError / PermissionError: why not."""
    if any(project_hidden(part) for part in PurePosixPath(path).parts):
        raise ValueError(f"{path}: a hidden file or a credential store is never kept")
    if any(category(char) == "Cf" and char != "\u200d" for char in path):   # joins an emoji's parts; any other one hides or turns what is read
        raise ValueError(f"{path!a}: its name holds a character nobody sees: rename it")
    if (said := secret_refusal(path)) is not None:
        raise ValueError(said)
    size = copy_working(path, into, max_bytes)
    if _holds_private_key(into):
        raise ValueError(f"{path}: it holds a private key: never kept")
    return file_key(reg.file_parts(into), key_suffix(PurePosixPath(path).name)), size


def _shown_name(path: str) -> str:
    """The name of the file at `path` as its reader sees it: 200 characters at most, its ending kept (it says how the file opens)."""
    name = PurePosixPath(path)
    return name.name if len(name.name) <= 200 else name.stem[:200 - len(name.suffix[:20])] + name.suffix[:20]


def _handed(path: str, key: str, story: FileStory) -> HandedFile:
    """The copy of `path` (`_screened`) as it is kept. Where it was found stays with it: a card showing it says so, whatever name the
    agent gives it."""
    return HandedFile(key=key, name=_shown_name(path), story=story.model_copy(update={"kept_from": path}))


def keep(path: str, *, sources: Iterable[str] = (), replaces: str | None = None) -> Written:
    """The file at `path` in the caller's working folder, of any format, kept under its key for the run asking (`reg.RunFiles`):
    what a file made any other way (a shell, a program, another tool) becomes a file other agents are handed by key and the
    person sees as a card. Read through `_screened`, at most `KEPT_FILE_MAX`. ValueError / PermissionError: why not; a person's own
    session keeps nothing."""
    run = asking()
    if run is None:
        raise PermissionError("keep_file keeps a file for an agent run; this session is none")
    story_of(run, sources, replaces)  # refused before anything is copied when it names a file this run does not hold
    with _scratch() as scratch:
        key, size = _screened(path, scratch / "copy", KEPT_FILE_MAX)
        story = story_of(run, sources, replaces, size)
        assert story is not None
        reg.RunFiles.keep(run.run_id, scratch / "copy", key_suffix(key), key, _handed(path, key, story))
    held = reg.RunFiles.entry(run.run_id, key)
    _to_the_web(run.run_id, key, size)
    return Written(Caller.current().cwd.resolve() / path, size, key, held.story if held is not None else story)


@contextmanager
def _scratch() -> Iterator[Path]:
    """A private folder of the registry's, gone at the end."""
    scratch = Path(tempfile.mkdtemp(prefix="keep-", dir=reg.agents_dir()))
    try:
        yield scratch
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _in_folder(path: str) -> str:
    """`path` as the caller's working folder names it, whether given whole or from that folder. ValueError: it is outside, or the
    caller works in no folder of its own (a disk's root; for an editor's session, the person's home or a folder above it)."""
    folder = Caller.current().cwd
    if folder.resolve() == Path(folder.resolve().anchor) or (asking() is None and Path.home().resolve().is_relative_to(folder.resolve())):
        raise ValueError(f"{path}: you work in no working folder of your own")
    whole = Path(path) if Path(path).is_absolute() else folder / path
    root = next((root for root in (folder, folder.resolve()) if whole.is_relative_to(root)), None)
    if root is None or ".." in whole.parts:
        raise ValueError(f"{path}: outside your working folder ({folder}): copy it there first")
    return whole.relative_to(root).as_posix()


class NewsFiles:
    """The files a news comes with, copied out of its agent's folder (`_screened`) for run `run_id`, which carries it, and kept nowhere yet:
    what is wrong with one stops the news with nothing of it kept."""

    def __init__(self, run_id: str, copies: tuple[tuple[Path, HandedFile], ...], keys: dict[str, str]) -> None:
        self.run_id = run_id
        #: Each path as it was given -> the key its file is kept under.
        self.keys = keys
        self._copies = copies
        self.files = tuple(NewsFile(key=file.key, name=file.name, size=file.story.size) for _copied, file in copies)

    @classmethod
    @contextmanager
    def read(cls, run_id: str, paths: Iterable[str]) -> "Iterator[Self]":
        """Each file at `paths` (whole, or from the working folder), in order, the same bytes once, each at most `ATTACHED_FILE_MAX`.
        ValueError: every one refused, and why."""
        with _scratch() as scratch:
            found: dict[str, tuple[Path, HandedFile]] = {}
            keys: dict[str, str] = {}
            refused = []
            for number, given in enumerate(paths):
                try:
                    path, copied = _in_folder(given), scratch / str(number)
                    key, size = _screened(path, copied, ATTACHED_FILE_MAX)
                    keys[given] = key
                    found.setdefault(key, (copied, _handed(path, key, FileStory(maker=run_id, at=time.time(), size=size))))
                except (ValueError, OSError) as error:
                    refused.append(str(error) if given in str(error) else f"{given!a}: {error}")
            if refused:
                raise ValueError("; ".join(refused))
            yield cls(run_id, tuple(found.values()), keys)

    def keep(self) -> None:
        """Kept by the run, and handed to the web (`RunFiles.hand_to_web`), whatever started that run."""
        for copied, file in self._copies:
            reg.RunFiles.keep(self.run_id, copied, key_suffix(file.key), file.key, file)
        try:
            reg.RunFiles.hand_to_web(self.run_id, [file.key for file in self.files])
        except (OSError, ValueError) as error:
            logger.warning("run %s: its news' files are not recorded as handed to the web: %s", self.run_id[:8], error)

    def keep_made(self) -> None:
        """Kept by the run that made them, and sent to Galaius as any file it makes (`_to_the_web`): nobody waits for them."""
        self.keep()
        for file in self.files:
            _to_the_web(self.run_id, file.key, file.size or 0)

    #: How long a news waits for its files to reach Galaius, under the minute an agent CLI gives a tool; what is left goes on after it is told.
    SENT_WITHIN: ClassVar[float] = 45.0

    def send(self) -> dict[str, str]:
        """Each file put in Galaius's own keeping: the name of each not there within `SENT_WITHIN`, and why (this computer's log has it too, its
        agent nothing to say of it). One left goes on being sent, by this process then by the machine service (`FilesUp`)."""
        from galaius.machine.connection.store import MachineFile   # noqa: PLC0415 — circular: the link's modules read this one's registry
        from galaius.machine.files_up import FilesUp   # noqa: PLC0415

        late = {file.name: FilesUp.ON_ITS_WAY for file in self.files}
        for file in self.files:
            FilesUp.note(self.run_id, file.key)

        def sending() -> None:
            for file in self.files:
                try:
                    why = FilesUp.send(self.run_id, file.key, MachineFile.read(MachineFile.default_config_path()))
                except (OSError, ValueError) as error:
                    logger.warning("run %s: its news' file %s is not sent: %s", self.run_id[:8], file.key, error)
                    why = "this computer is linked to no account"
                if why is None:
                    late.pop(file.name, None)
                else:
                    late[file.name] = why
                    logger.info("run %s: its news' file %s goes on by itself: %s", self.run_id[:8], file.key, why)

        if self.files:
            (sender := threading.Thread(target=sending, name="news-files", daemon=True)).start()
            sender.join(self.SENT_WITHIN)
        return dict(late)


def open_kept(key: str, path: str, *, replace: bool) -> Written:
    """The file kept under `key` for the run asking (made by it, or handed to it) written at `path` in the caller's working
    folder as `save` writes any file: its bytes exactly the key's. ValueError / PermissionError: why not."""
    run = asking()
    if run is None or not reg.RunFiles.holds(run.run_id, key):
        raise ValueError(f"{key}: not a file this run holds (made here, or handed to it by key)")
    written = save(path.strip(), reg.RunFiles.path(run.run_id, key), replace=replace, any_suffix=True)
    held = reg.RunFiles.entry(run.run_id, key)
    return written._replace(story=held.story if held is not None else written.story)


#: The most a mail draft's attachments weigh together: the draft stays under what its chat card downloads
#: (`MACHINE_AGENT_MEDIA`, once base64-encoded inside the mail).
ATTACHED_MAX = 4 * 1024 * 1024


def _attachments(paths: list[str], run: "reg.AgentRun | None") -> dict[str, bytes]:
    """The files a mail draft attaches, by name, read from the working folder (`read_working`). For an agent run, only a file it wrote
    itself with create_file (its kept copy, `reg.RunFiles`, holds the same bytes): the draft is downloadable from the
    web, and must never carry out a file of his it merely found in the folder (an `.env`, his taxes)."""
    found: dict[str, bytes] = {}
    for path in paths:
        name = PurePosixPath(path).name
        data = read_working(path, ATTACHED_MAX)
        if name in found:
            raise ValueError(f"two attachments are named {name}")
        if run is not None and not reg.RunFiles.path(run.run_id, file_key(data, PurePosixPath(name).suffix.lower())).is_file():
            raise PermissionError(f"{path}: a draft attaches only a file you wrote with create_file in this run")
        found[name] = data
    if sum(map(len, found.values())) > ATTACHED_MAX:
        raise ValueError(f"the attachments weigh more than {ATTACHED_MAX // (1024 * 1024)} MiB together")
    return found


#: The levels at which a fenced run writes a file of its working folder (`save`), and reads one (`read_working`).
WRITE_LEVELS: frozenset[str] = frozenset({"write", "sandbox"})
READ_LEVELS: frozenset[str] = frozenset({"read", "write_on_review", "sandbox", "write"})


def read_working(path: str, max_bytes: int) -> bytes:
    """File `path` of the caller's working folder, read whole (`_working`), at most `max_bytes`. What a mail draft attaches
    and what a media job reads (`galaius.media.platform`)."""
    with _working(path) as handle:
        data = handle.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(f"{path} weighs more than the {max_bytes / (1024 * 1024):g} MiB it may")
    return data


def copy_working(path: str, into: Path, max_bytes: int) -> int:
    """File `path` of the caller's working folder (`_working`) copied in parts to the new file `into`, at most
    `max_bytes`; its size. What a video edit reads (`galaius.media.video`): a clip is never held whole."""
    with _working(path) as handle:
        size = os.fstat(handle.fileno()).st_size
        with open(into, "xb") as target:
            while size <= max_bytes and (part := handle.read(8 * 1024 * 1024)):   # one still being written may outgrow what it weighed
                target.write(part)
                size = target.tell()
            if size > max_bytes:
                raise ValueError(f"{path} weighs more than the {max_bytes / (1024 * 1024):g} MiB it may")
            return target.tell()


@contextmanager
def _working(path: str) -> Iterator[BinaryIO]:
    """File `path` of the caller's working folder, open to read: a plain path below it (`kept_path`, any suffix), reached
    without a link, a plain file; for a fenced run only where its levels let agents read (`READ_LEVELS`, its project
    folder). ValueError / PermissionError: why not."""
    path = kept_path(path, None)
    root = Caller.current().cwd.resolve()
    run = asking()
    if run is not None and run.fence is not None:
        _reachable(run.fence, root / path, READ_LEVELS, "read")
    with _plain_file(root, path, "your working folder") as handle:
        yield handle


@contextmanager
def _plain_file(root: Path, path: str, where: str) -> Iterator[BinaryIO]:
    """File `path` below `root` (`where` it is, said when it is missing), open to read: every folder on the way and the
    file reached without a link, opened without waiting (a FIFO never blocks), a plain file. ValueError: why not."""
    *folders, name = PurePosixPath(kept_path(path, None)).parts
    try:
        with PinnedDirectory.open(root, *folders) as folder, os.fdopen(folder.file(name, os.O_RDONLY | PinnedDirectory.NONBLOCK), "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise ValueError(f"{path} is not a plain file")
            yield handle
    except FileNotFoundError:
        raise ValueError(f"{path}: no such file in {where}") from None


#: The address every proxy variable names for a program run offline (`offline_environment`): nothing listens there.
NOWHERE = "http://127.0.0.1:9"


def offline_environment() -> dict[str, str]:
    """This process's environment for a program run on an agent's input with no network: every proxy names `NOWHERE`,
    so a fetch (a Typst package, a font, a model) fails at once."""
    return {**os.environ, **dict.fromkeys(("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"), NOWHERE),
            "NO_PROXY": "", "no_proxy": ""}


def _reachable(fence, target: Path, levels: frozenset[str], verb: str) -> None:
    """Refuse `target` unless the fenced run may `verb` it: one of `levels`, or its project folder."""
    places = fence.places()
    if fence.project is not None and target.is_relative_to(fence.project):
        return
    try:
        parts = target.relative_to(places.base).parts
    except ValueError:
        raise PermissionError(f"{target} is outside this PC's working directory") from None
    level = places.reach(parts)
    if level not in levels:
        raise PermissionError(f"{'/'.join(parts[:-1]) or '.'} is at level « {level} » on this PC: agents {verb} only where it is « {' » or « '.join(sorted(levels))} »")
