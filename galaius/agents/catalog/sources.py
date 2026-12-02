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
the registry unreachable) leaves it unread: the claim cannot refuse, it stays disputed unless a majority of judges drops it."""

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
    r"\b(?:does(?:n'?t| not) exist|no such (?:version|release|package|crate|module|tag)|non-?existent|(?:has |have )?not (?:yet )?(?:been )?(?:released|published)"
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
_REPO = re.compile(r"github\.com/(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+?)(?:\.git)?(?:[/#?\s)]|$)")
_NOT_NAMES = frozenset({"versions", "release", "releases", "v", "python", "python3", "node", "nodejs", "rust", "go", "java", "requires-python",
                        "python_requires", "edition", "engines", "name", "since", "from", "and", "or", "to", "is", "at", "the", "api", "step",
                        "phase", "stage", "level", "series", "major", "minor", "wcag", "material", "ios", "android", "macos", "windows"})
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


def pins(line: str, said: str = "") -> list[Pin]:
    """The `name op version` pins `line` writes (`name[extras]>=5.0`, `react@18.2`, `"react": "^18.2.0"`, `name = "1.2"`), else a
    `Name 1.2` it writes whose name `said` (the judge's words) names too, its operator "" (a guess: it may refute a claim,
    never confirm one); at most `PINS_MAX`."""
    found = [Pin(name=match["name"], op=match["op"] or "^", version=match["version"]) for pattern in (_PIN, _JSON_PIN) for match in pattern.finditer(line)
             if _named(match["name"])]
    if not found:
        found = [Pin(name=match["name"], op="", version=match["version"]) for match in _NAMED_PIN.finditer(line)
                 if _named(match["name"]) and re.search(rf"(?<![\w-]){re.escape(match['name'])}(?![\w-])", said, re.IGNORECASE)]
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

    def __init__(self, store, fetch=None) -> None:
        self.store = store
        self.fetch = fetch or _fetch

    def read(self, line: str, claims: Sequence) -> Reading | None:
        """The registry's word on a line the judges contradict (`claims`: theirs, each with `source` and `says`); None when no
        judge's claim on it is a release claim (judged as before)."""
        if not any(is_release(claim.says) for claim in claims):
            return None
        said = " ".join(f"{claim.source} {claim.says}" for claim in claims)
        where = registry(line, said)
        if where is None:
            return Reading(verdict="unread", said="source not read: no package registry named nor installed from on this line")
        asked = pins(line, said)
        if where == "github":
            repo = _REPO.search(f"{line} {said}")
            asked = [pin.model_copy(update={"name": f"{repo['owner']}/{repo['repo']}"}) for pin in asked if repo is not None and pin.name.casefold() != "github.com"]
        if not asked:
            return Reading(verdict="unread", said=f"source not read: no package version written on this line to look up on {WHERE[where]}")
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


def _numbers(version: str) -> tuple[int, ...]:
    """A version's release numbers (`v5.0.0rc1` → (5, 0, 0)); () when it starts with none."""
    match = re.match(r"\D{0,12}?(\d+(?:\.\d+)*)", version)
    return tuple(int(part) for part in match.group(1).split(".")) if match else ()


def _padded(numbers: tuple[int, ...]) -> tuple[int, ...]:
    return (*numbers, *(0,) * (4 - len(numbers)))[:4]


def plain(error: Exception) -> str:
    return " ".join(str(error).split())[:120] or type(error).__name__
