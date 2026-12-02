"""A release claim read at its registry (`galaius.agents.catalog.sources`): which claims are release claims, the pins a line
writes, the registry it names, and what each registry's answer makes of a pin."""

import pytest

from galaius.agents.catalog import sources
from galaius.agents.catalog.sources import (
    Pin,
    Releases,
    Sources,
    is_release,
    pins,
    registry,
)


class Kept:
    def __init__(self) -> None:
        self.held: dict = {}

    def read(self, key):
        return self.held.get(key)

    def write(self, key, value):
        self.held[key] = value


class Said:
    def __init__(self, source: str, says: str) -> None:
        self.source, self.says = source, says


def test_a_release_claim_is_one_saying_a_version_does_not_exist_never_a_document_s_latest_version():
    assert is_release("The current major version series is 3.x. Version 5.0 does not exist on PyPI")
    assert is_release("serde 2.0 has not been released") and is_release("pip install fails to resolve: no matching distribution")
    assert is_release("19.9 exceeds the latest release, 19.3.1")
    for said in ("Using unpinned tags like `latest` causes non-reproducible builds", "targets are at least 24 by 24 CSS px",
                 "Docker recommends pinning a specific image version such as python:3.13-slim",   # tester 9a1b9cec: each of these
                 "The latest Python image is 3.13; pin python:3.13-slim",                         # took a wrong line past the refusal
                 "The current version of WCAG is 2.2, which requires 24 by 24 CSS px", "Material 3 is the latest version of Google's design system",
                 "actions/cache keys on hashFiles of requirements; the latest major is v4", "npm ci requires a package-lock.json of lockfile version 2"):
        assert not is_release(said), said


def test_pins_a_line_writes_and_the_registry_it_names_or_installs_from():
    assert pins('pip install "sentence-transformers[train]>=5.0"') == [Pin(name="sentence-transformers", op=">=", version="5.0")]
    assert pins("npm install react@19.2 @types/node@22") == [Pin(name="react", op="@", version="19.2"), Pin(name="@types/node", op="@", version="22")]
    assert pins('"react": "^19.2.0",') == [Pin(name="react", op="^", version="19.2.0")] and pins('serde = "1.0.228"')[0].op == "="
    assert pins("Version 5.0 is required", "Version 5.0 does not exist") == []                     # « Version » names no package
    assert pins('version = "5.0.0"') == [] and pins("ENV PYTHON_VERSION=3.11") == [] and pins('requires-python = ">=3.13"') == []   # a file's own keys
    assert pins("python>=3.13") == [] and pins('"engines": {"node": ">=20"}') == []
    assert pins("Use FastAPI 0.115 or later", "FastAPI latest is 0.110") == [Pin(name="FastAPI", op="", version="0.115")]
    assert registry("x>=1", "PyPI release history") == "pypi" and registry("cargo add serde@1", "the docs") == "crates"
    assert registry("x@1", "GitHub README") is None and registry("x@1 github.com/a/b", "GitHub releases") == "github"


def test_a_release_some_version_matches_refutes_none_confirms_a_guess_never_confirms():
    held = Releases(registry="pypi", name="p", versions=("3.4.1", "5.0.0", "6.3.0"), latest="6.3.0")
    assert held.matching(Pin(name="p", op=">=", version="5.0")) == ["5.0.0", "6.3.0"] and held.matching(Pin(name="p", op=">=", version="5.5")) == ["6.3.0"]
    assert held.matching(Pin(name="p", op="==", version="5.5")) == [] and held.matching(Pin(name="p", op="==", version="5")) == ["5.0.0"]
    react = Releases(registry="npm", name="react", versions=("18.2.0-next-9f80a48ad-20220427", "18.2.0", "19.3.1"))
    assert react.matching(Pin(name="react", op="@", version="18.2"))[0] == "18.2.0"           # stable first, never a canary build
    canary = Sources(Kept(), fetch=lambda url: {"name": "react", "versions": {"19.9.0-canary-1": {}, "19.3.1": {}}, "dist-tags": {"latest": "19.3.1"}})
    only = canary.read("npm install react@19.9", [Said("npm", "react 19.9 has not been released")])
    assert only.verdict == "unread" and "only a prerelease on npm matches 19.9 (19.9.0-canary-1)" in only.said
    source = Sources(Kept(), fetch=lambda url: {"info": {"name": "fastapi", "version": "0.110.0"}, "releases": {"0.110.0": [{}]}})
    guess = source.read("Use FastAPI 0.115 or later", [Said("PyPI", "FastAPI 0.115 has not been released")])
    assert guess.verdict == "unread" and "no pin to be sure" in guess.said


@pytest.mark.parametrize(("where", "answer", "line"), [
    ("npm", {"name": "react", "versions": {"18.3.1": {}, "19.2.0": {}}, "time": {"19.2.0": "2025-10-01T00:00:00Z", "modified": "x"},
             "dist-tags": {"latest": "19.2.0"}}, "npm install react@19.2"),
    ("crates", {"crate": {"name": "serde", "max_stable_version": "1.0.228"}, "versions": [{"num": "1.0.228", "created_at": "2025-09-27T00:00:00Z"}]},
     'serde = "1.0.228"'),
    ("github", [{"tag_name": "v2.1.0", "published_at": "2026-01-02T00:00:00Z"}], "uses: a/b@v2.1 (github.com/a/b)"),
])
def test_each_registry_s_answer_is_read(where, answer, line):
    asked = []
    read = Sources(Kept(), fetch=lambda url: asked.append(url) or answer).read(line, [Said(f"{sources.WHERE[where]} release history", "does not exist, latest is 1.0")])
    assert read.verdict == "refutes" and sources.WHERE[where] in read.said and len(asked) == 1


def test_a_package_the_registry_does_not_hold_or_an_unreachable_one_is_unread_never_a_confirmation():
    missing = Sources(Kept(), fetch=lambda url: None).read("pip install nope-pkg==1.0", [Said("PyPI", "version 1.0 does not exist")])
    assert missing.verdict == "unread" and "no such package on PyPI" in missing.said

    def down(url):
        raise OSError("timed out")

    assert Sources(Kept(), fetch=down).read("pip install x==1.0", [Said("PyPI", "version 1.0 does not exist")]).verdict == "unread"
    assert Sources(Kept(), fetch=down).read("pip install x==1.0", [Said("WCAG", "targets are 24 px")]) is None
