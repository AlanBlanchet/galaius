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

`reference` reads a file a community text cites (`references/training_args.md`) at the commit its origin pins, for the judges
weighing a claim in its context (`assessment.Assessor.correctness`)."""

import hashlib
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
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
                names |= {found.group() for raw in installed["args"].split() if not (word := raw.strip("\"'`")).startswith("-") and (found := _NAME.match(word))}
    return frozenset(package(name) for name in names if _named(name))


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

    def __init__(self, store, fetch=None, text=None) -> None:
        self.store = store
        self.fetch = fetch or _fetch
        self.text = text or _text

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
        if not any(is_release(claim.says) for claim in claims):
            return None
        said = " ".join(f"{claim.source} {claim.says}" for claim in claims)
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

    def releases(self, where: Registry, name: str) -> Releases:
        key = f"source-{where}-{re.sub(r'[^A-Za-z0-9_.-]', '_', name.casefold())}"
        kept = self.store.read(key)
        if kept is not None and time.time() - kept.get("at", 0) < KEPT_SECONDS:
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
        return Releases(registry="pypi", name=(answer.get("info") or {}).get("name") or name, versions=tuple(version for version in files if files[version]),
                        dated=dated, latest=(answer.get("info") or {}).get("version") or "")

    def _npm(self, name: str) -> Releases:
        answer = self.fetch(f"https://registry.npmjs.org/{urllib.parse.quote(name, safe='@')}")
        if answer is None:
            return Releases(registry="npm", name=name, missing=True)
        times = answer.get("time") or {}
        return Releases(registry="npm", name=answer.get("name") or name, versions=tuple(answer.get("versions") or ()),
                        dated={version: str(at)[:10] for version, at in times.items() if version not in ("created", "modified")},
                        latest=(answer.get("dist-tags") or {}).get("latest") or "")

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


def _numbers(version: str) -> tuple[int, ...]:
    """A version's release numbers (`v5.0.0rc1` → (5, 0, 0)); () when it starts with none."""
    match = re.match(r"\D{0,12}?(\d+(?:\.\d+)*)", version)
    return tuple(int(part) for part in match.group(1).split(".")) if match else ()


def _padded(numbers: tuple[int, ...]) -> tuple[int, ...]:
    return (*numbers, *(0,) * (4 - len(numbers)))[:4]


def plain(error: Exception) -> str:
    return " ".join(str(error).split())[:120] or type(error).__name__
