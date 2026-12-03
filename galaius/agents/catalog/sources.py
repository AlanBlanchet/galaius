"""What a package registry states of a package's releases, read before a judge's version, release or existence claim counts
(C7, `assessment.Assessor.correctness`). A judge answers from its training: a release made after its cutoff « does not exist »
to it, and two judges sharing that cutoff agree. « Train sentence transformers » was refused on « Version 5.0 does not exist on
PyPI, current is 3.x », Gemini and Mistral agreeing, while PyPI lists 5.0.0 (2025-07-01) and 6.3.0 (2026-12-02).

A claim is one of these when its judge says something does not exist or was not released (« does not exist », « not
released », « fails to resolve », « exceeds the latest release »); « the latest version of WCAG is 2.2 » or « the latest
Python image is 3.13 » rules on a document, judged as before (tester 9a1b9cec: such wording took a wrong Docker line past the
refusal). Its line's `name <op> version` pins are read from the registry the
judge named (PyPI, npm, crates.io, GitHub releases), else the one the line installs from (`pip install`, `npm install`,
`cargo add`, a requirements / package.json / Cargo.toml line), never a file's own keys (`version = "5.0.0"`,
`requires-python`): a version some stable release matches refutes the claim, one no release of a package the registry holds
matches confirms it, anything else (a prerelease alone matching, no registry, no pin, a package it does not hold,
the registry unreachable) leaves it unread: the claim cannot refuse, it stays disputed unless a majority of judges drops it.

A pin's name is a package only when the text declares it (installs it on some line: `declared`) or the judge's words name
it, never a common word before an operator: « [MultiVectorEncoder] requires >=6.0 » was read as the PyPI package `requires`
(latest 0.13.0) and refused a correct skill (product-critic 77f22414). Such a line's version is the one package the text
declares and the judge names (sentence-transformers, installed the line above), else it is unread.

A judge saying a package « is at version 3.x » or « the latest release is 0.110 » is read the same way, only on a line that
installs from a registry: on any other line (« the latest Python image is 3.13 » against a FROM line) it rules on a document.

`reference` reads a file a community text cites (`references/training_args.md`) at the commit its origin pins, for the judges
weighing a claim in its context (`assessment.Assessor.correctness`).

`library` reads the code a disputed API claim is about: the latest release's own files (a PyPI wheel, else its sdist; an npm
tarball; a crate) of the packages the text installs or imports, the judge's named one first, as data, never run. Two judges
sharing a training cutoff said « `warmup_steps` takes an int, `warmup_ratio` is not deprecated »: transformers 5.25.1 has
`warmup_steps: float` and no `warmup_ratio` at all, sentence-transformers 6.3.0 keeps it with « transformers will remove it »
(product-critic 457d731d); and « there is no SparseEncoder class » of a package defining it. A judge saying a name does not
exist is refuted by its definition there (code); every other claim is decided by the third judge handed the lines naming it
(`assessment.Assessor.settled_claims`)."""

import hashlib
import io
import json
import re
import sys
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict

TIMEOUT = 15
KEPT_SECONDS = 24 * 3600
"""A registry's answer is kept a day: a search re-judging the same entries reads it once."""
PINS_MAX = 3
READ_MAX = 40_000_000
"""Bytes read of one registry answer at most (PyPI's JSON of a package with thousands of files runs to tens of MB)."""

Registry = Literal["pypi", "npm", "crates", "github"]
WHERE: dict[str, str] = {"pypi": "PyPI", "npm": "npm", "crates": "crates.io", "github": "GitHub releases"}

_RELEASE = re.compile(
    r"\b(?:(?:does|do)(?:n'?t| not) (?:yet )?exist|never existed|there (?:is|are) no (?:such )?(?:version|release)s?\b|is not (?:a )?(?:valid|real|published) (?:version|release)"
    r"|no such (?:version|release|package|crate|module|tag)|non-?existent|(?:has |have )?not (?:yet )?(?:been )?(?:released|published)"
    r"|never (?:been )?(?:released|published)|unreleased|not (?:yet )?available on|only (?:goes|exists?) up to|fails? to resolve|cannot be (?:resolved|installed)"
    r"|no matching (?:distribution|version)|not found on (?:pypi|npm|crates)|(?:exceeds|beyond|newer than|higher than|above) the (?:latest|current|newest|highest))", re.IGNORECASE)
"""A judge saying a version or package does not exist: the claim its training cutoff gets wrong."""
_CURRENT = re.compile(r"\b(?:is|are) (?:currently |still |only )?(?:at|on) (?:version |release |v)?\d|\b(?:current|latest|newest|highest) (?:stable |major )?(?:version|release)s? (?:is|are|was)\b"
                      r"|\bthe (?:current|latest) (?:stable )?(?:version|release) of \S+ is\b", re.IGNORECASE)
"""A judge saying which version a package is at: read at the registry only on a line installing from one (`Sources.read`)."""
_REGISTRY_NAMED = re.compile(r"\b(pypi|npm(?:js)?|crates(?:\.io)?|github)\b", re.IGNORECASE)
_INSTALLS: tuple[tuple[Registry, re.Pattern[str]], ...] = (
    ("pypi", re.compile(r"\b(?:pip3?|uv pip|uv|poetry|pipx) (?:install|add)\b|requirements[\w.-]*\.txt|pyproject\.toml", re.IGNORECASE)),
    ("npm", re.compile(r"\b(?:npm (?:i|install|add)|yarn add|pnpm (?:add|install)|npx|bunx?(?: add)?)\b|package\.json", re.IGNORECASE)),
    ("crates", re.compile(r"\bcargo (?:add|install)\b|Cargo\.toml", re.IGNORECASE)))
_PIN = re.compile(r"(?P<name>@?[A-Za-z0-9][\w.\-]*(?:/[\w.\-]+)?)(?:\[[^\]]*\])?\s*(?P<op>===|==|>=|~=|\^|~|@[\^~]?|=)\s*[\"']?v?(?P<version>\d+(?:\.\d+){0,3})")
_JSON_PIN = re.compile(r"\"(?P<name>@?[A-Za-z0-9][\w.\-]*(?:/[\w.\-]+)?)\"\s*:\s*\"(?P<op>[\^~]|>=|=)?v?(?P<version>\d+(?:\.\d+){0,3})")
_NAMED_PIN = re.compile(r"(?P<name>[A-Za-z][\w.\-]+)\s+v?(?P<version>\d+\.\d+(?:\.\d+){0,2})\b")
_INSTALLED = re.compile(r"\b(?:pip3?|uv pip|uv|poetry|pipx|npm|yarn|pnpm|bun|cargo) (?:install|add|i)\s+(?P<args>.+)", re.IGNORECASE)
_NAME = re.compile(r"@?[A-Za-z0-9][\w.\-]*(?:/[\w.\-]+)?")
_DEPENDENCIES = re.compile(r"[\"\[]?\b(?:dev-|build-|dev|peer|optional)?[dD]ependencies\b[\"\]]?\s*[:=\]]|^\s*\[(?:[\w-]+\.)*(?:dev-|build-)?dependencies\]")
_LISTED = re.compile(r"[\"'](?P<name>@?[A-Za-z][\w.\-]*(?:/[\w.\-]+)?)(?:\[[^\]]*\])?\s*(?:[<>=!~^]=?|[\"'](?!\s*:))")
"""A quoted requirement in a dependencies list (`"sentence-transformers>=5.0"`, `"torch"`)."""
_HEADER = re.compile(r"^\s*\[[\w.\-\"' ]+\]\s*(?:#.*)?$")
"""A TOML table header (`[dependencies]`, `[tool.poetry.dependencies]`, `[server]`)."""
_QUOTED = re.compile(r"«\s*(.+?)\s*»|“(.+?)”|\"(.+?)\"|`(.+?)`")
_COMMENT = re.compile(r"\s(?:#|//)\s.*$")
_CITED = re.compile(r"(?<![\w/.:-])((?:\./)?[\w-]+(?:/[\w.-]+)*/[\w.-]+\.(?:md|mdx|txt|py|ts|js|sh|ya?ml|toml|json))\b")
"""A relative path a text cites (`references/training_args.md`, `scripts/train.py`): one of its own files."""
_BLOB = re.compile(r"^https://github\.com/(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+)/blob/(?P<commit>[0-9a-f]{40})/(?P<path>.+)$")
SCAN = "2026-12-03.3"
"""What a library read keeps (its places, their order and neighbours): a new one reads every package again."""
LIBRARIES_MAX = 3
"""Packages read for one claim at most."""
ARCHIVE_MAX = 40_000_000
"""Bytes of one release archive at most (transformers' wheel is 13.8 MB; torch's, hundreds, is never read)."""
FILE_MAX = 2_000_000
CODE = (".py", ".pyi", ".js", ".mjs", ".cjs", ".ts", ".mts", ".cts", ".rs")
NAMES_MAX = 6
LIBRARY_CHARS = 12_000
"""Characters of the source lines handed to the judges for one claim at most."""
HITS_MAX = 3
"""Places shown for one name in one package, its definitions first."""
_IDENT = re.compile(r"(?<![\w./-])([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)(?![\w/-])")
_CODE_LIKE = re.compile(r"_|[a-z][A-Z][a-z]")
"""A word that is code (`warmup_steps`, `torchDtype`, `SparseEncoder`), never a plain one (`Transformers`, `PyPI`)."""
_BRANDS = frozenset({"github", "gitlab", "javascript", "typescript", "youtube", "pytorch", "tensorflow", "numpy", "fastapi", "openai", "huggingface",
                     "postgresql", "mysql", "graphql", "wordpress", "linkedin", "nodejs", "macos", "devops", "deepspeed", "onnxruntime"})
"""Names a judge writes CamelCased that are products, never a code name to look up."""
_ABSENT = re.compile(r"\bthere (?:is|are) no (?:such )?`?(?P<a>[A-Za-z_]\w+)`?"
                     r"|\bno (?:such )?(?:class|function|method|parameter|argument|attribute|field|option|module|property|type|keyword)s? (?:named |called )?`?(?P<b>[A-Za-z_]\w+)`?"
                     r"|`?(?P<c>[A-Za-z_]\w+)`? (?:class |function |method |parameter |argument |attribute |field |option |module |property |type )?(?:does not|doesn't|do not|don't|never) exists?",
                     re.IGNORECASE)
"""A judge saying a name does not exist: refuted by its top-level definition in the package's own code."""
_SCOPED = re.compile(r"\b(?:has no|have no|takes no|accepts? no|parameters?|arguments?|attributes?|fields?|options?|propert(?:y|ies)|keywords?|kwargs?|methods?|flags?|keys?)\b",
                     re.IGNORECASE)
"""An absence scoped to an owner (« SparseEncoderTrainer has no parameter `trust_remote_code` »): the code read cannot tell
which class a name belongs to, so a definition elsewhere never refutes it (tester e1426a10: `trust_remote_code` defined in
transformers' configuration_utils.py refuted a judge right about the trainer)."""
_SUPPORTED = re.compile(r"\b(?:not (?:been )?deprecated|(?:still|actively|fully|officially) (?:supported|available|valid)|is (?:supported|available|current)\b|remains? (?:supported|available|valid))", re.IGNORECASE)
"""A judge saying a name is current: refuted when the library its source names never mentions it at its latest release."""
_CLAUSE = re.compile(r";|\.\s|,?\s+(?:while|whereas|but)\s+")
_IMPORT = re.compile(r"^\s*(?:from\s+(?P<a>[A-Za-z_]\w*)[\w.]*\s+import\b|import\s+(?P<b>[A-Za-z_]\w*)(?![\w.]*(?:\s*,\s*\{[^}]*\})?\s+from\b))|\bfrom\s+[\"'](?P<c>@?[\w.-]+(?:/[\w.-]+)*)[\"']|"
                     r"\brequire\(\s*[\"'](?P<d>@?[\w.-]+(?:/[\w.-]+)*)[\"']\s*\)|^\s*use\s+(?P<e>[a-z_]\w*)::", re.MULTILINE)
"""A package a text's code imports (`from transformers import …`, `import x from "react"`, `use serde::`)."""
_STDLIB = frozenset(sys.stdlib_module_names) | {"std", "core", "alloc", "crate", "self", "super", "__future__"}
REFERENCES_MAX = 3
REFERENCE_CHARS = 20_000
"""Characters of one cited file handed to the judges at most."""
_REPO = re.compile(r"github\.com/(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+?)(?:\.git)?(?:[/#?\s)]|$)")
_RUNTIMES = frozenset({"python", "python3", "node", "nodejs", "rust", "go", "java", "requires-python", "python_requires", "edition", "engines",
                       "wcag", "material", "ios", "android", "macos", "windows"})
"""Names whose version is a runtime's, a standard's or a file's own: never a package's, nor a version a package takes."""
_NOT_NAMES = _RUNTIMES | {"versions", "release", "releases", "v", "name", "since", "from", "and", "or", "to", "is", "at", "the", "api", "step",
                          "phase", "stage", "level", "series", "major", "minor", "requires", "require", "required", "needs", "need",
                          "needed", "use", "uses", "using", "install", "installs", "add", "adds", "upgrade", "pin", "pins", "pinned", "with",
                          "than", "min", "max", "minimum", "maximum", "supports", "support", "on", "for", "in", "of", "via"}
"""Names no pin takes for a package (nor any ending in « version »: `version = "5.0.0"`, `PYTHON_VERSION=3.11`, « Version 5.0 »):
a file's own keys, a runtime, a standard."""
_FINAL = re.compile(r"^\D*\d+(?:\.\d+)*(?:\.post\d+)?$")
"""A stable release (`5.0.0`, `v2.1.0`, `1.0.post1`); anything after its numbers (`rc1`, `-next-…`, `.dev0`) is a prerelease."""
_AT_LEAST = frozenset({">=", "~=", "^", "~", "@^", "@~", "="})
"""Operators a later release satisfies (`=` too: Cargo reads `name = "1.2"` as `^1.2`)."""


class Pin(BaseModel):
    """`name op version` as a line writes it."""

    model_config = ConfigDict(frozen=True)

    name: str
    op: str
    version: str


class Releases(BaseModel):
    """A package's releases as its registry lists them."""

    registry: Registry
    name: str
    versions: tuple[str, ...] = ()
    dated: dict[str, str] = {}
    """A release's date (YYYY-MM-DD) when the registry gives it."""
    latest: str = ""
    missing: bool = False
    """The registry holds no package of that name (a 404)."""
    requires: tuple[str, ...] | None = None
    """The packages its latest release depends on (`package` names; PyPI, npm); None: not read (a reading kept before)."""

    def matching(self, pin: Pin) -> list[str]:
        """Its releases `pin` asks for: the same version (5.0 → 5.0.0, 5.0.1) or, for an at-least operator, a later one; stable
        ones first, then the same version before a later one."""
        wanted = _numbers(pin.version)
        if not wanted:
            return []
        same = [version for version in self.versions if (numbers := _numbers(version)) and numbers[:len(wanted)] == wanted]
        later = [version for version in self.versions if pin.op in _AT_LEAST and version not in same and (numbers := _numbers(version))
                 and _padded(numbers) >= _padded(wanted)]
        return sorted([*same, *later], key=lambda version: (_FINAL.match(version) is None, version not in same))


class Reading(BaseModel):
    """What the registry states of a release claim: `confirms` it (a refusal), `refutes` it (dropped), `unread` (disputed at most)."""

    verdict: Literal["confirms", "refutes", "unread"]
    said: str


class Library(BaseModel):
    """What a package's own code at its latest release states of the names a claim is about (`Sources.library`)."""

    said: str
    """Which packages were read, at which version, and the names each defines or never mentions."""
    text: str = ""
    """The lines naming them (path:line and their neighbours), handed to the judges as data; "" when none was read."""
    refutes: str = ""
    """What the code shows against every judge's claim on the line: where it defines a name said not to exist, or that
    the library a judge's source names never mentions a name it says is current (`warmup_ratio` « is not deprecated »
    against transformers 5.25.1, which defines `warmup_steps` and has no `warmup_ratio`); "" when one claim stands."""


def is_release(says: str) -> bool:
    """Whether a judge contradicts a line saying a version or package does not exist: one its training cutoff can have wrong."""
    return _RELEASE.search(says) is not None


def _named(name: str) -> bool:
    """Whether `name` can be a package (`_NOT_NAMES`)."""
    folded = name.casefold()
    return folded not in _NOT_NAMES and not folded.endswith("version")


def package(name: str) -> str:
    """`name` as registries compare it (PEP 503: `Sentence_Transformers` → `sentence-transformers`), its extras dropped."""
    return re.sub(r"[-_.]+", "-", name.split("[", 1)[0].casefold())


def declared(text: str) -> frozenset[str]:
    """The packages `text` installs (`package` names): on a line installing (`pip install`, `npm i`, `cargo add`, a
    requirements / package.json / Cargo.toml line), its pins and the install command's arguments, its comment aside; in a
    code block, the pins inside its dependencies list (`"dependencies": {…}`, `dependencies = […]` up to its closing bracket,
    a `[dependencies]` table up to the next table), never a key after it (`"config": {"timeout": "30"}`, tester 9d77ffc2)."""
    names: set[str] = set()
    fenced, table, depth = False, False, 0
    for line in text.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fenced, table, depth = not fenced, False, 0
            continue
        listed = ""
        if fenced and _HEADER.match(line):
            table = _DEPENDENCIES.search(line) is not None
            continue
        if fenced and depth:
            listed, depth = _inside(line, depth)
        elif fenced and table:
            listed = line
        elif fenced and (key := _DEPENDENCIES.search(line)) is not None and (opened := re.search(r"[\[{]", line[key.end() - 1:])) is not None:
            listed, depth = _inside(line[key.end() - 1 + opened.start() + 1:], 1)
        if listed:
            listed = _COMMENT.sub("", listed)
            names |= {match["name"] for pattern in (_PIN, _JSON_PIN, _LISTED) for match in pattern.finditer(listed)}
        if any(pattern.search(line) for _, pattern in _INSTALLS):
            command = _COMMENT.sub("", line)
            names |= {match["name"] for pattern in (_PIN, _JSON_PIN) for match in pattern.finditer(command)}
            if (installed := _INSTALLED.search(command)) is not None:
                names |= set(_arguments(installed["args"], command[:installed.start()].count("`") % 2 == 1))
    return frozenset(package(name) for name in names if _named(name))


_TAKES_VALUE = frozenset({"-r", "--requirement", "-c", "--constraint", "-e", "--editable", "-i", "--index-url", "--extra-index-url", "-f",
                          "--find-links", "-t", "--target", "--prefix", "--root", "--registry", "--path", "--git", "--branch", "--tag", "--rev", "--features"})


def _arguments(args: str, quoted: bool) -> list[str]:
    """The package names an install command's `args` give: up to its inline-code span's end when it sits in one (`quoted`:
    « `RUN pip install -r requirements.txt` AFTER `COPY . /app`, so the dependency layer… » names no `dependency`, tester
    probe 2026-12-03), a shell separator or a sentence's punctuation; an option and the value it takes skipped (`-r FILE`)."""
    if quoted:
        args = args.split("`", 1)[0]
    args = re.split(r"&&|\|\||[;|`)]|\s\\\s*$", args, maxsplit=1)[0]
    found, skip = [], False
    for raw in args.split():
        word = raw.strip("\"'")
        if skip:
            skip = False
            continue
        if word.startswith("-"):
            skip = word in _TAKES_VALUE
            continue
        if re.search(r"[,.:!?]$", word) and not re.search(r"\d$", word.rstrip(",.:!?")):
            break   # prose after the command
        if (name := _NAME.match(word)) is not None and not word.endswith((".txt", ".toml", ".cfg", ".lock", ".json")):
            found.append(name.group())
    return found


def _inside(text: str, depth: int) -> tuple[str, int]:
    """The part of `text` inside a bracket opened `depth` deep before it, and the depth left at its end (0: it closed)."""
    for at, char in enumerate(text):
        depth += {"[": 1, "{": 1, "]": -1, "}": -1}.get(char, 0)
        if depth == 0:
            return text[:at], 0
    return text, depth


def _says(name: str, said: str) -> bool:
    """Whether the judge's words `said` name package `name`."""
    return re.search(rf"(?<![\w-]){re.escape(package(name))}(?![\w-])", re.sub(r"[_.]", "-", said.casefold())) is not None


def _own_words(said: str, line: str) -> str:
    """The judge's words `said` without its quotes of `line` (« requires >=6.0 »: a quote names no package): a quoted span
    holding one of the line's `op version` pins, or the line itself."""
    written = {f"{match['op']}{match['version']}" for match in _PIN.finditer(line)} | {match["version"] for match in _PIN.finditer(line)}
    flat = " ".join(line.split()).casefold()

    def quoted(span: re.Match) -> str:
        text = next(group for group in span.groups() if group is not None)
        inner = re.sub(r"\s+", "", text)
        return " " if any(pin in inner for pin in written) or (flat and len(text) > 12 and " ".join(text.split()).casefold() in flat) else span.group()

    return _QUOTED.sub(quoted, said)


def pins(line: str, said: str = "", known: frozenset[str] = frozenset()) -> list[Pin]:
    """The `name op version` pins `line` writes (`name[extras]>=5.0`, `react@18.2`, `"react": "^18.2.0"`, `name = "1.2"`) whose
    name is a package, first one the text declares (`known`, with the packages `line` installs); else the one version an
    ordinary word pins (`requires >=6.0`) taken for the one package `known` holds that the judge's own words `said` name;
    else a pin whose name those words name; else a `Name 1.2` they name, its operator "" (a guess: it may refute a claim,
    never confirm one). The judge's words never count with its quotes of the line (`_own_words`). At most `PINS_MAX`."""
    known, said = known | declared(line), _own_words(said, line)
    matches = [match for pattern in (_PIN, _JSON_PIN) for match in pattern.finditer(line)]
    found = [Pin(name=match["name"], op=match["op"] or "^", version=match["version"]) for match in matches if _named(match["name"]) and package(match["name"]) in known]
    if not found:
        versions = {(match["op"] or "^", match["version"]) for match in matches
                    if (name := match["name"].casefold()) not in _RUNTIMES and not name.endswith("version") and package(name) not in known}
        named = [name for name in sorted(known) if _says(name, said)]
        if len(versions) == 1 and len(named) == 1:
            (op, version), = versions
            found = [Pin(name=named[0], op=op, version=version)]
    if not found:
        found = [Pin(name=match["name"], op=match["op"] or "^", version=match["version"]) for match in matches if _named(match["name"]) and _says(match["name"], said)]
    if not found:
        found = [Pin(name=match["name"], op="", version=match["version"]) for match in _NAMED_PIN.finditer(line)
                 if _named(match["name"]) and _says(match["name"], said)]
    return list(dict.fromkeys(found))[:PINS_MAX]


def names(line: str, says: str) -> list[str]:
    """The code names a claim is about: those of the judge's words (backticked or code-like), else the line's backticked
    ones; a dotted name by its last part (`torch.bfloat16` → `bfloat16`), a path never. At most `NAMES_MAX`."""
    def found(text: str, backticked_only: bool) -> list[str]:
        spans = [span for span in re.findall(r"`([^`]+)`", text) if "/" not in span]   # a path is a file, never a name
        named = [part for span in spans for part in re.split(r"[^\w.]+", span) if part]
        if not backticked_only:
            named += [word for word in _IDENT.findall(re.sub(r"`[^`]*`", " ", text))
                      if _CODE_LIKE.search(word.rsplit(".", 1)[-1]) and word.casefold() not in _BRANDS]
        return [word.rsplit(".", 1)[-1] for word in named if re.fullmatch(r"[A-Za-z_][\w.]*", word) and not word[0].isdigit()]
    chosen = [name for name in found(says, False) if len(name) >= 3]
    chosen = chosen or [name for name in found(line, True) if len(name) >= 3]
    return list(dict.fromkeys(chosen))[:NAMES_MAX]


_NOT_PACKAGES = _NOT_NAMES | _BRANDS | {
    "documentation", "docs", "doc", "reference", "references", "api", "apis", "guide", "guides", "official", "package", "packages", "library",
    "libraries", "notes", "manual", "specification", "spec", "page", "website", "site", "source", "code", "of", "for", "in", "on", "a", "an",
    "hugging", "face", "pypi", "npm", "readme", "changelog", "tutorial", "index", "installation", "install", "user", "developer", "model",
    "models", "class", "classes", "function", "method", "parameter", "parameters", "argument", "arguments", "current", "latest", "section",
    "standard", "rfc", "mdn", "web", "learn", "quickstart", "overview", "configuration", "usage", "history", "blog", "issue", "issues", "pull"}
CITED_MAX = 4


def cited(source: str) -> list[str]:
    """The packages a judge's named source may be (`package` names): two adjacent words first (« Sentence Transformers » →
    sentence-transformers), then one (« Hugging Face Transformers Documentation » → transformers); never a code name
    (`TrainingArguments`), a product or a word of documents. At most `CITED_MAX`, each looked up before it is read."""
    words = re.findall(r"[A-Za-z][A-Za-z0-9.+-]*|[^\sA-Za-z]+", source)
    plain = [word if re.fullmatch(r"[A-Za-z][\w.+-]*", word) and word.casefold() not in _NOT_PACKAGES and not _CODE_LIKE.search(word) else "" for word in words]
    pairs = [f"{a}-{b}" for a, b in zip(plain, plain[1:]) if a and b]
    return list(dict.fromkeys(package(word) for word in [*pairs, *filter(None, plain)]))[:CITED_MAX]


def _last_name(text: str) -> str:
    """The last code name `text` writes (backticked, or code-like as `names` reads one); "" when none."""
    found = [match.group(1) or match.group(2) for match in re.finditer(r"`([A-Za-z_][\w.]*)`|(?<![\w./-])([A-Za-z_]\w*)(?![\w/-])", text)
             if match.group(1) or (_CODE_LIKE.search(match.group(2)) and match.group(2).casefold() not in _BRANDS)]
    return found[-1].rsplit(".", 1)[-1] if found else ""


def imported(text: str) -> list[str]:
    """The packages `text`'s code imports (`package` names), in order, the standard library aside."""
    found = []
    for match in _IMPORT.finditer(text):
        name = next(group for group in match.groups() if group is not None)
        root = name.split("/", 1)[0] if not name.startswith("@") else "/".join(name.split("/", 2)[:2])
        if root.split(".")[0] not in _STDLIB and not root.startswith("."):
            found.append(package(root))
    return list(dict.fromkeys(found))


def _top(name: str) -> re.Pattern[str]:
    """A line defining `name` at a module's top level: a class, function, struct or type, an export, a module-level assignment."""
    at = re.escape(name)
    return re.compile(rf"^(?:(?:export\s+(?:default\s+)?|pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:class|def|fn|function|struct|enum|trait|interface|type|const|mod)\s+{at}\b"
                      rf"|{at}\s*=(?!=))")


def _defines(name: str) -> re.Pattern[str]:
    """A line defining `name`: a class, function, struct, field or assignment, or an export of it."""
    at = re.escape(name)
    return re.compile(rf"^\s*(?:(?:export\s+(?:default\s+)?|pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:class|def|fn|function|struct|enum|trait|interface|type|const|let|var|static|mod)\s+{at}\b"
                      rf"|^\s*{at}\s*(?::(?!:)|=(?!=))|^\s*export\s*\{{[^}}]*\b{at}\b)")


def registry(line: str, said: str) -> Registry | None:
    """The registry the judge named (`said`: its source and what it states; GitHub only with a github.com/<owner>/<repo> in
    the line or its words), else the one `line` installs from."""
    named = {word.casefold()[:3] for word in _REGISTRY_NAMED.findall(said)}
    for word, where in (("pyp", "pypi"), ("npm", "npm"), ("cra", "crates")):
        if word in named:
            return where
    if "git" in named and _REPO.search(f"{line} {said}") is not None:
        return "github"
    return next((name for name, pattern in _INSTALLS if pattern.search(line)), None)


class Sources:
    """Registry reads, kept in `store` a day (`KEPT_SECONDS`); `fetch` reads one URL as JSON (None on a 404)."""

    def __init__(self, store, fetch=None, text=None, blob=None) -> None:
        self.store = store
        self.fetch = fetch or _fetch
        self.text = text or _text
        self.blob = blob or _blob

    def references(self, origin: str, lines: Sequence[str]) -> list[tuple[str, str]]:
        """The files `lines` cite (`_CITED`), read beside the file `origin` pins (a github.com blob at a commit): (path, its
        first `REFERENCE_CHARS` characters), at most `REFERENCES_MAX`; one unreadable, or outside its repository at that
        commit, is left out."""
        pinned = _BLOB.match(origin or "")
        if pinned is None:
            return []
        root = f"https://raw.githubusercontent.com/{pinned['owner']}/{pinned['repo']}/{pinned['commit']}/"
        read = []
        for path in dict.fromkeys(path for line in lines for path in _CITED.findall(line)):
            url = urllib.parse.urljoin(root + pinned["path"], path)
            if not url.startswith(root) or len(read) == REFERENCES_MAX:
                continue
            key = f"reference-{hashlib.sha256(url.encode()).hexdigest()[:32]}"
            if (kept := self.store.read(key)) is None:
                try:
                    kept = {"text": self.text(url)}
                except (OSError, ValueError):
                    continue
                self.store.write(key, kept)   # a pinned commit's file never changes
            if kept.get("text"):
                read.append((path, kept["text"][:REFERENCE_CHARS]))
        return read

    def read(self, line: str, claims: Sequence, known: frozenset[str] = frozenset()) -> Reading | None:
        """The registry's word on a line the judges contradict (`claims`: theirs, each with `source` and `says`; `known`: the
        packages its text declares); None when no judge's claim on it is a release claim (judged as before)."""
        said = " ".join(f"{claim.source} {claim.says}" for claim in claims)
        if not any(is_release(claim.says) for claim in claims) and not (any(_CURRENT.search(claim.says) for claim in claims) and registry(line, "") is not None):
            return None
        where = registry(line, said)
        if where is None:
            return Reading(verdict="unread", said="source not read: no package registry named nor installed from on this line")
        repo = _REPO.search(f"{line} {said}") if where == "github" else None
        asked = pins(line, said, known | ({package(f"{repo['owner']}/{repo['repo']}"), package(repo["repo"])} if repo is not None else set()))
        if where == "github":
            asked = [pin.model_copy(update={"name": f"{repo['owner']}/{repo['repo']}"}) for pin in asked if repo is not None and pin.name.casefold() != "github.com"]
        if not asked:
            return Reading(verdict="unread", said=f"source not read: no version of a package the text installs or the judge names on this line to look up on {WHERE[where]}")
        found, missing, unread = [], [], []
        for pin in asked:
            try:
                releases = self.releases(where, pin.name)
            except (OSError, ValueError) as error:
                unread.append(f"{pin.name}: {WHERE[where]} not read ({plain(error)})")
                continue
            if releases.missing or not releases.versions:
                unread.append(f"{pin.name}: no such package on {WHERE[where]} under that name")
            elif (matched := releases.matching(pin)) and _FINAL.match(matched[0]) is None:
                unread.append(f"{pin.name}: only a prerelease on {WHERE[where]} matches {pin.version} ({matched[0]})")
            elif matched:
                first = matched[0]
                found.append(f"{WHERE[where]} lists {releases.name} {first}" + (f" (released {releases.dated[first]})" if first in releases.dated else "")
                             + (f", latest {releases.latest}" if releases.latest and releases.latest != first else ""))
            elif not pin.op:
                unread.append(f"{pin.name} {pin.version}: no {WHERE[where]} release matches, but the line writes no pin to be sure the name is a package")
            else:
                missing.append(f"{WHERE[where]} lists no {releases.name} release {pin.op if pin.op in _AT_LEAST else ''}{pin.version}"
                               + (f" (latest {releases.latest})" if releases.latest else ""))
        if missing:
            return Reading(verdict="confirms", said="; ".join(missing))
        if found and not unread:
            return Reading(verdict="refutes", said="; ".join(found))
        return Reading(verdict="unread", said="source not read: " + "; ".join(unread or found))

    def library(self, line: str, claims: Sequence, body: str = "") -> Library | None:
        """What the packages a claim is about state of its code names (`names`) at their latest release: those `body` imports
        or installs the judges' words name first, then a dependency of theirs the judge's source names (« Hugging Face
        Transformers Documentation » for a text installing sentence-transformers: transformers), then the others; at most
        `LIBRARIES_MAX` read, one mentioning none of the names left out; None when the claim names no code or no package read
        mentions one."""
        said = " ".join(f"{claim.source} {claim.says}" for claim in claims)
        wanted = list(dict.fromkeys(name for claim in claims for name in names(line, claim.says)))[:NAMES_MAX]
        if not wanted:
            return None
        where = registry(line, said) or next((name for name, pattern in _INSTALLS if pattern.search(body)), None) or "pypi"
        if where == "github":
            where = "pypi"
        text = list(dict.fromkeys([*imported(body), *sorted(declared(body)), *declared(line)]))
        named = [name for name in cited(" ".join(claim.source for claim in claims)) if name not in text]
        if named:   # a package the judge's source names counts only as one the text's own packages depend on (never `alter`, `layer`)
            depends = set()
            for name in text[:LIBRARIES_MAX]:
                try:
                    depends |= set(self.releases(where, name).requires or ()) if where in ("pypi", "npm") else set()
                except (OSError, ValueError):
                    continue
            named = [name for name in named if name in depends]
        candidates = list(dict.fromkeys([*(name for name in text if _says(name, said)), *named, *text]))
        read: list[tuple[str, str, dict]] = []
        for name in candidates:
            if len(read) == LIBRARIES_MAX:
                break
            try:
                found = self._scanned(where, name, wanted)
            except (OSError, ValueError, zipfile.BadZipFile, tarfile.TarError):
                continue
            if found is not None:
                read.append(found)
        read = [one for one in read if any(one[2][name]["hits"] for name in wanted)]   # one mentioning none of them tells nothing
        if not read:
            return None
        parts, shown, refutes = [], [], ""
        for name, version, found in read:
            defined = [one for one in wanted if found[one]["defined"]]
            absent = [one for one in wanted if not found[one]["hits"]]
            parts.append(f"{name} {version}" + (f" defines {', '.join(defined)}" if defined else "")
                         + (f"{';' if defined else ''} never mentions {', '.join(absent)}" if absent else "")
                         + ("" if defined or absent else f" mentions {', '.join(wanted)}"))
            for one in wanted:
                shown += [f"--- {name} {version} {hit}" for hit in found[one]["hits"]]
        refuted = []   # one per judge's claim on the line: every judge saying a name it defines does not exist
        for claim in claims:
            refuted.append(next((f"{name} {version} defines {one} ({found[one]['top'][0]})" for match in _ABSENT.finditer(claim.says)
                                 if (one := next(group for group in match.groups() if group is not None))
                                 and not _SCOPED.search(claim.says[max(0, match.start() - 40):match.end() + 25])
                                 for name, version, found in read if one in found and found[one].get("top")), ""))
        for at, claim in enumerate(claims):
            if refuted[at]:
                continue
            governing = [(name, version, found) for name, version, found in read if _says(name, claim.source)]   # the library its source names
            for clause in _CLAUSE.split(claim.says):
                # the name the phrase is said of: the last one before it (« `eval_strategy` is still supported and
                # `evaluation_strategy` was removed » says it of eval_strategy alone, tester e1426a10)
                current = list(dict.fromkeys(one for match in _SUPPORTED.finditer(clause) if (one := _last_name(clause[:match.start()]))))
                gone = [(f"{name} {version} never mentions {one}, defining {', '.join(other for other in wanted if found[other]['defined'])}")
                        for one in current for name, version, found in governing
                        if one in found and not found[one]["hits"] and any(found[other]["defined"] for other in wanted if other != one)]
                if gone:
                    refuted[at] = gone[0]
                    break
        refutes = "; ".join(dict.fromkeys(refuted)) if refuted and all(refuted) else ""
        text = "\n".join(dict.fromkeys(shown))
        return Library(said="; ".join(parts), text=text[:LIBRARY_CHARS], refutes=refutes)

    def _scanned(self, where: Registry, name: str, wanted: Sequence[str]) -> tuple[str, str, dict] | None:
        """(its registry name, its latest version, per name: its definitions and its places with neighbours) for package
        `name`'s latest release files, kept in the store per version (a release never changes); None when the registry
        holds no such package or no archive within `ARCHIVE_MAX`."""
        if where not in ("pypi", "npm", "crates"):
            return None
        releases = self.releases(where, name)
        if releases.missing or not releases.latest:
            return None
        key = f"library-{SCAN}-{where}-{re.sub(r'[^A-Za-z0-9_.-]', '_', name.casefold())}-{releases.latest}-{hashlib.sha256(chr(0).join(wanted).encode()).hexdigest()[:16]}"
        if (kept := self.store.read(key)) is not None:
            return releases.name, releases.latest, kept["found"]
        url = self._archive(where, name, releases.latest)
        if url is None:
            return None
        found = _scan(_files(url, self.blob(url, ARCHIVE_MAX)), wanted)
        self.store.write(key, {"found": found})
        return releases.name, releases.latest, found

    def _archive(self, where: Registry, name: str, version: str) -> str | None:
        """The URL of `name` `version`'s files: a pure-Python wheel, else any wheel, else the sdist (PyPI); the tarball
        (npm); the .crate (crates.io); None when none is within `ARCHIVE_MAX`."""
        if where == "crates":
            return f"https://static.crates.io/crates/{urllib.parse.quote(name)}/{urllib.parse.quote(name)}-{urllib.parse.quote(version)}.crate"
        if where == "npm":
            answer = self.fetch(f"https://registry.npmjs.org/{urllib.parse.quote(name, safe='@')}/{urllib.parse.quote(version)}") or {}
            dist = answer.get("dist") or {}
            return dist.get("tarball") if int(dist.get("unpackedSize") or 0) <= ARCHIVE_MAX * 4 else None
        answer = self.fetch(f"https://pypi.org/pypi/{urllib.parse.quote(name)}/{urllib.parse.quote(version)}/json") or {}
        files = [one for one in answer.get("urls") or () if isinstance(one, dict) and int(one.get("size") or 0) <= ARCHIVE_MAX and one.get("url")]
        ranked = sorted(files, key=lambda one: (one.get("packagetype") != "bdist_wheel", "none-any" not in str(one.get("filename"))))
        return ranked[0]["url"] if ranked else None

    def releases(self, where: Registry, name: str) -> Releases:
        key = f"source-{where}-{re.sub(r'[^A-Za-z0-9_.-]', '_', name.casefold())}"
        kept = self.store.read(key)
        if kept is not None and time.time() - kept.get("at", 0) < KEPT_SECONDS and (kept["releases"].get("requires") is not None or where not in ("pypi", "npm")):
            return Releases.model_validate(kept["releases"])
        releases = getattr(self, f"_{where}")(name)
        self.store.write(key, {"at": time.time(), "releases": releases.model_dump(mode="json")})
        return releases

    def _pypi(self, name: str) -> Releases:
        answer = self.fetch(f"https://pypi.org/pypi/{urllib.parse.quote(name)}/json")
        if answer is None:
            return Releases(registry="pypi", name=name, missing=True)
        files = answer.get("releases") or {}
        dated = {version: min(str(one.get("upload_time") or "")[:10] for one in uploaded) for version, uploaded in files.items() if uploaded}
        requires = tuple(dict.fromkeys(package(match.group()) for one in (answer.get("info") or {}).get("requires_dist") or ()
                                       if isinstance(one, str) and (match := re.match(r"[A-Za-z0-9][\w.-]*", one))))
        return Releases(registry="pypi", name=(answer.get("info") or {}).get("name") or name, versions=tuple(version for version in files if files[version]),
                        dated=dated, latest=(answer.get("info") or {}).get("version") or "", requires=requires)

    def _npm(self, name: str) -> Releases:
        answer = self.fetch(f"https://registry.npmjs.org/{urllib.parse.quote(name, safe='@')}")
        if answer is None:
            return Releases(registry="npm", name=name, missing=True)
        times = answer.get("time") or {}
        latest = (answer.get("dist-tags") or {}).get("latest") or ""
        depends = ((answer.get("versions") or {}).get(latest) or {}).get("dependencies") or {}
        return Releases(registry="npm", name=answer.get("name") or name, versions=tuple(answer.get("versions") or ()),
                        dated={version: str(at)[:10] for version, at in times.items() if version not in ("created", "modified")},
                        latest=latest, requires=tuple(package(one) for one in depends))

    def _crates(self, name: str) -> Releases:
        answer = self.fetch(f"https://crates.io/api/v1/crates/{urllib.parse.quote(name)}")
        if answer is None:
            return Releases(registry="crates", name=name, missing=True)
        versions = [one for one in answer.get("versions") or () if not one.get("yanked")]
        return Releases(registry="crates", name=(answer.get("crate") or {}).get("name") or name, versions=tuple(one["num"] for one in versions),
                        dated={one["num"]: str(one.get("created_at") or "")[:10] for one in versions},
                        latest=(answer.get("crate") or {}).get("max_stable_version") or "")

    def _github(self, name: str) -> Releases:
        answer = self.fetch(f"https://api.github.com/repos/{name}/releases?per_page=100")
        if answer is None:
            return Releases(registry="github", name=name, missing=True)
        released = [one for one in answer if isinstance(one, dict) and not one.get("draft")]
        return Releases(registry="github", name=name, versions=tuple(str(one.get("tag_name") or "") for one in released),
                        dated={str(one.get("tag_name") or ""): str(one.get("published_at") or "")[:10] for one in released},
                        latest=next((str(one.get("tag_name")) for one in released if not one.get("prerelease")), ""))


def _fetch(url: str):
    """`url`'s JSON; None on a 404; OSError / ValueError when it gave none."""
    request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "galaius (community entry check)"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as answer:
            return json.loads(answer.read(READ_MAX))
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise


def _text(url: str) -> str:
    """`url`'s text (its first `REFERENCE_CHARS` × 4 bytes); "" on a 404; OSError when it gave none."""
    request = urllib.request.Request(url, headers={"User-Agent": "galaius (community entry check)"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as answer:
            return answer.read(REFERENCE_CHARS * 4).decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return ""
        raise


def _blob(url: str, limit: int) -> bytes:
    """`url`'s bytes, at most `limit`; OSError when it gave none (a 404 included) or more."""
    request = urllib.request.Request(url, headers={"User-Agent": "galaius (community entry check)"})
    with urllib.request.urlopen(request, timeout=TIMEOUT * 4) as answer:
        data = answer.read(limit + 1)
    if len(data) > limit:
        raise OSError(f"{url} is over {limit} bytes")
    return data


def _files(url: str, data: bytes) -> list[tuple[str, str]]:
    """The code files (`CODE`) of a release archive (a wheel or zip, a tar.gz sdist, tarball or crate): (path, text), each
    at most `FILE_MAX` bytes once unpacked, read as data and never run or written out."""
    found = []
    if url.endswith((".whl", ".zip")):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for info in archive.infolist():
                if info.filename.endswith(CODE) and info.file_size <= FILE_MAX:
                    found.append((info.filename, archive.read(info).decode("utf-8", "replace")))
        return found
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as archive:
        for member in archive:
            if member.isfile() and member.name.endswith(CODE) and member.size <= FILE_MAX and (handle := archive.extractfile(member)) is not None:
                found.append((member.name, handle.read(FILE_MAX).decode("utf-8", "replace")))
    return found


def _scan(files: Sequence[tuple[str, str]], wanted: Sequence[str]) -> dict:
    """Per name of `wanted`: `defined` (path:line of its definitions, `top` of those at a module's top level) and `hits` (up to `HITS_MAX` places, definitions
    first in the files naming more of them (a legacy signature elsewhere never leads), each `path:line` with three lines
    before and five after: a field's help text)."""
    found = {name: {"defined": [], "top": [], "places": []} for name in wanted}
    words = {name: re.compile(rf"(?<![\w]){re.escape(name)}(?![\w])") for name in wanted}
    defines, tops = {name: _defines(name) for name in wanted}, {name: _top(name) for name in wanted}
    anyone = re.compile("|".join(re.escape(name) for name in wanted))
    for path, text in files:
        if not anyone.search(text):
            continue
        holds = -sum(1 for name in wanted if words[name].search(text))   # a file naming more of them first
        lines = text.splitlines()
        for at, line in enumerate(lines):
            for name in wanted:
                if words[name].search(line):
                    defining = defines[name].search(line) is not None
                    if defining:
                        found[name]["defined"].append(f"{path}:{at + 1}")
                    if tops[name].search(line):
                        found[name]["top"].append(f"{path}:{at + 1}")
                    found[name]["places"].append((holds, not defining, path, at))
    result, texts = {}, dict(files)
    for name, one in found.items():
        hits = []
        for _, _, path, at in sorted(one["places"])[:HITS_MAX]:
            lines = texts[path].splitlines()
            hits.append(f"{path}:{at + 1}\n" + "\n".join(lines[max(0, at - 3):at + 6]))
        result[name] = {"defined": one["defined"][:HITS_MAX], "top": one["top"][:HITS_MAX], "hits": hits}
    return result


def _numbers(version: str) -> tuple[int, ...]:
    """A version's release numbers (`v5.0.0rc1` → (5, 0, 0)); () when it starts with none."""
    match = re.match(r"\D{0,12}?(\d+(?:\.\d+)*)", version)
    return tuple(int(part) for part in match.group(1).split(".")) if match else ()


def _padded(numbers: tuple[int, ...]) -> tuple[int, ...]:
    return (*numbers, *(0,) * (4 - len(numbers)))[:4]


def plain(error: Exception) -> str:
    return " ".join(str(error).split())[:120] or type(error).__name__
