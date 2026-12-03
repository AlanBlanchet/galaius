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
    assert is_release("Sentence-Transformers is currently at version 3.x (v3.4.0); versions 5.0 and above do not exist.")   # live, 2026-12-03
    assert is_release("there is no version 6.0 of it") and is_release("6.0 is not a valid release")
    for said in ("Using unpinned tags like `latest` causes non-reproducible builds", "targets are at least 24 by 24 CSS px",
                 "Docker recommends pinning a specific image version such as python:3.13-slim",   # tester 9a1b9cec: each of these
                 "The latest Python image is 3.13; pin python:3.13-slim",                         # took a wrong line past the refusal
                 "The current version of WCAG is 2.2, which requires 24 by 24 CSS px", "Material 3 is the latest version of Google's design system",
                 "actions/cache keys on hashFiles of requirements; the latest major is v4", "npm ci requires a package-lock.json of lockfile version 2"):
        assert not is_release(said), said


def test_pins_a_line_writes_and_the_registry_it_names_or_installs_from():
    assert pins('pip install "sentence-transformers[train]>=5.0"') == [Pin(name="sentence-transformers", op=">=", version="5.0")]
    assert pins("npm install react@19.2 @types/node@22") == [Pin(name="react", op="@", version="19.2"), Pin(name="@types/node", op="@", version="22")]
    assert pins('"react": "^19.2.0",', "npm: react 19.2 does not exist") == [Pin(name="react", op="^", version="19.2.0")]
    assert pins('serde = "1.0.228"', "crates.io lists no serde 1.0.228")[0].op == "="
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
     '```toml\n[dependencies]\nserde = "1.0.228"\n```'),
    ("github", [{"tag_name": "v2.1.0", "published_at": "2026-01-02T00:00:00Z"}], "uses: a/b@v2.1 (github.com/a/b)"),
])
def test_each_registry_s_answer_is_read(where, answer, line):
    asked = []
    text, line = line, line.splitlines()[-2] if "```" in line else line   # a Cargo.toml block: its dependency line, the text declaring it
    read = Sources(Kept(), fetch=lambda url: asked.append(url) or answer).read(line, [Said(f"{sources.WHERE[where]} release history", "does not exist, latest is 1.0")],
                                                                               sources.declared(text))
    assert read.verdict == "refutes" and sources.WHERE[where] in read.said and len(asked) == 1


def test_a_package_the_registry_does_not_hold_or_an_unreachable_one_is_unread_never_a_confirmation():
    missing = Sources(Kept(), fetch=lambda url: None).read("pip install nope-pkg==1.0", [Said("PyPI", "version 1.0 does not exist")])
    assert missing.verdict == "unread" and "no such package on PyPI" in missing.said

    def down(url):
        raise OSError("timed out")

    assert Sources(Kept(), fetch=down).read("pip install x==1.0", [Said("PyPI", "version 1.0 does not exist")]).verdict == "unread"
    assert Sources(Kept(), fetch=down).read("pip install x==1.0", [Said("WCAG", "targets are 24 px")]) is None


SKILL = """## Prerequisites
```bash
pip install "sentence-transformers[train]>=5.0"        # add [train,image] for multimodal
                                                       # [MultiVectorEncoder] requires >=6.0
pip install trackio
```
"""
"""huggingface/skills' sentence-transformers training skill (9f9053ee, product-critic 77f22414): « requires >=6.0 » was read
as the PyPI package `requires` (latest 0.13.0) and refused it; 6.0.0 is on PyPI (2026-08-18)."""


def test_a_version_maps_to_a_package_the_text_declares_or_the_judge_names_never_a_common_word():
    known = sources.declared(SKILL)
    assert known == {"sentence-transformers", "trackio"}   # the install lines' packages, never a word of their comments
    named = "PyPI package repository for sentence-transformers: version 6.0 does not exist"
    assert pins("# [MultiVectorEncoder] requires >=6.0", named, known) == [Pin(name="sentence-transformers", op=">=", version="6.0")]
    assert pins("# [MultiVectorEncoder] requires >=6.0", "PyPI: version 6.0 does not exist", known) == []   # no package named: unread
    assert pins("needs >=2.0 and >=3.0", named, known) == []                                                # two versions: whose? unread
    asked = []
    pypi = {"info": {"name": "sentence-transformers", "version": "6.3.0"}, "releases": {"5.0.0": [{"upload_time": "2025-07-01T00:00:00"}],
                                                                                         "6.0.0": [{"upload_time": "2026-08-18T00:00:00"}]}}
    read = Sources(Kept(), fetch=lambda url: asked.append(url) or pypi).read("# [MultiVectorEncoder] requires >=6.0", [Said("PyPI", named)], known)
    assert read.verdict == "refutes" and asked == ["https://pypi.org/pypi/sentence-transformers/json"] and "6.0.0 (released 2026-08-18)" in read.said
    assert sources.declared('```json\n{"version": "1.0.0", "dependencies": {"react": "^19.2.0", "@types/node": "22"}}\n```\ntimeout = "30"\n') == {"react", "@types/node"}


def test_a_file_the_text_cites_is_read_at_its_pinned_commit_never_outside_its_repository():
    origin = "https://github.com/o/r/blob/" + "a" * 40 + "/skills/s/SKILL.md"
    asked = []
    source = Sources(Kept(), text=lambda url: asked.append(url) or "load fp32, autocast bf16")
    read = source.references(origin, ["- `references/training_args.md`: precision rules", "see ../../../../x/y.md and scripts/t.py"])
    assert read == [("references/training_args.md", "load fp32, autocast bf16"), ("scripts/t.py", "load fp32, autocast bf16")]
    assert asked[0] == "https://raw.githubusercontent.com/o/r/" + "a" * 40 + "/skills/s/references/training_args.md" and len(asked) == 2
    assert source.references(origin, ["- `references/training_args.md`"]) and len(asked) == 2   # a pinned file is read once
    assert source.references("https://example.org/SKILL.md", ["references/a.md"]) == []          # no pinned origin: nothing read


def test_a_judge_quoting_the_line_names_no_package_and_a_declared_one_comes_first():
    """tester 9d77ffc2: « « requires >=6.0 »: sentence-transformers 6.0 does not exist on PyPI » read `requires` (latest 0.13.0),
    named by the judge's quote of the line, and confirmed the claim: the refusal round 5 was rejected for."""
    known = sources.declared(SKILL)
    line = "# [MultiVectorEncoder] requires >=6.0"
    quoting = "PyPI: « requires >=6.0 »: sentence-transformers 6.0 does not exist on PyPI"
    assert pins(line, quoting, known) == [Pin(name="sentence-transformers", op=">=", version="6.0")]
    assert pins(line, 'PyPI: "requires >=6.0" does not exist', known) == [] and pins(line, "requires 6.0 does not exist on PyPI", known) == []
    assert pins(line, "PyPI: `sentence-transformers` 6.0 does not exist", known)[0].name == "sentence-transformers"   # a name in backticks still counts
    read = Sources(Kept(), fetch=lambda url: pytest.fail(f"read {url}")).read(line, [Said("PyPI", 'PyPI: « requires >=6.0 » does not exist')])
    assert read.verdict == "unread"


@pytest.mark.parametrize("block", [
    '```toml\n[dependencies]\nserde = "1.0"\n[server]\ntimeout = "30"\n```',
    '```json\n{"dependencies": {"serde": "^1.0"}, "config": {"timeout": "30"}}\n```',
    '```toml\n[project]\ndependencies = [\n  "serde>=1",\n]\ntimeout = "30"\n```',
    '```json\n{\n "dependencies": {\n  "serde": "^1.0"\n },\n "config": {"timeout": "30"}\n}\n```',
])
def test_a_dependencies_list_ends_at_its_bracket_or_table_never_at_the_fence(block):
    assert sources.declared(block) == {"serde"}   # tester 9d77ffc2: a key after the list was declared a package


def test_a_package_s_current_version_is_read_only_on_a_line_installing_from_a_registry():
    """« Sentence Transformers is at version 3.x » (43e23a4d, Gemini) against `pip install "sentence-transformers[train]>=5.0"`:
    read at PyPI; « the latest Python image is 3.13 » against a FROM line still rules on a document (tester 9a1b9cec)."""
    pypi = {"info": {"name": "sentence-transformers", "version": "6.3.0"}, "releases": {"5.0.0": [{"upload_time": "2025-07-01T00:00:00"}]}}
    at = Said("PyPI / Sentence Transformers Installation Guide", "Sentence Transformers is at version 3.x, installed without a train extra.")
    read = Sources(Kept(), fetch=lambda url: pypi).read('pip install "sentence-transformers[train]>=5.0"', [at])
    assert read.verdict == "refutes" and "PyPI lists sentence-transformers 5.0.0" in read.said
    assert Sources(Kept(), fetch=lambda url: pytest.fail(url)).read("FROM python:3.14-slim", [Said("Docker Hub", "The latest Python image is 3.13")]) is None


def test_the_names_a_claim_is_about_and_the_packages_a_text_imports():
    assert sources.names("`warmup_steps` (float) vs deprecated `warmup_ratio`", "`warmup_steps` takes an int; `warmup_ratio` is not deprecated") == ["warmup_steps", "warmup_ratio"]
    assert sources.names("x", "there is no SparseEncoder class on PyPI or GitHub") == ["SparseEncoder"]          # brand casing is no code
    assert sources.names("pass `torch.bfloat16` here, see `references/a.md`", "WCAG says so") == ["bfloat16"]   # the line's own, a path never
    assert sources.imported("from transformers import TrainingArguments\nimport os, json\nimport torch.nn as nn\n"
                            "import x from \"@scope/pkg/sub\"\nuse serde::Deserialize;\nfrom . import y\n") == ["transformers", "torch", "@scope/pkg", "serde"]


def test_a_name_said_not_to_exist_is_refuted_only_when_every_claim_on_the_line_is_one_and_an_archive_over_its_limit_is_never_read(monkeypatch):
    import io
    import zipfile

    held = io.BytesIO()
    with zipfile.ZipFile(held, "w") as archive:
        archive.writestr("pkg/model.py", "class SparseEncoder:\n    pass\n")
    size = {"value": 10}
    fetch = lambda url: ({"urls": [{"packagetype": "sdist", "filename": "pkg-1.0.tar.gz", "size": 5, "url": "https://f.example.org/pkg-1.0.tar.gz"},
                                   {"packagetype": "bdist_wheel", "filename": "pkg-1.0-py3-none-any.whl", "size": size["value"], "url": "https://f.example.org/pkg.whl"}]}
                         if url.endswith("/1.0/json") else {"info": {"name": "pkg", "version": "1.0"}, "releases": {"1.0": [{}]}})
    blobs = []
    source = Sources(Kept(), fetch=fetch, blob=lambda url, limit: blobs.append(url) or held.getvalue())
    absent, other = Said("pkg docs", "there is no SparseEncoder class"), Said("pkg docs", "SparseEncoder is slow")
    body = "pip install pkg\n"
    assert source.library("`SparseEncoder`", [absent], body).refutes == "pkg 1.0 defines SparseEncoder (pkg/model.py:1)" and blobs == ["https://f.example.org/pkg.whl"]
    held2 = io.BytesIO()
    with zipfile.ZipFile(held2, "w") as archive:
        archive.writestr("pkg/model.py", "class SparseEncoder:\n    pass\n")
        archive.writestr("pkg/config.py", "class Config:\n    def __init__(self, trust_remote_code=False):\n        trust_remote_code: bool = False\n")
    owner = Sources(Kept(), fetch=fetch, blob=lambda url, limit: held2.getvalue())
    scoped = Said("pkg docs", "SparseEncoderTrainer has no parameter named `trust_remote_code`; it belongs to SparseEncoder.")
    assert owner.library("pass `trust_remote_code` to SparseEncoderTrainer", [scoped], body).refutes == ""   # tester e1426a10: another class's field
    assert owner.library("`trust_remote_code`", [Said("pkg docs", "there is no `trust_remote_code`")], body).refutes == ""   # never defined at top level
    both = source.library("`SparseEncoder`", [absent, other], body)
    assert both.refutes == "" and "pkg 1.0 defines SparseEncoder" in both.said and "class SparseEncoder:" in both.text   # another judge's ground stands
    size["value"] = sources.ARCHIVE_MAX + 1
    assert Sources(Kept(), fetch=fetch, blob=lambda url, limit: pytest.fail(url) if url.endswith(".whl") else b"").library("`SparseEncoder`", [absent], body) is None   # the sdist, not a tar: unread
    assert source.library("a plain line", [Said("WCAG 2.2", "targets are 24 px")], body) is None   # no code named: nothing read
    asked = []
    junk = Sources(Kept(), fetch=lambda url: asked.append(url) or fetch(url), blob=lambda url, limit: held.getvalue())
    assert junk.library("`column_name`", [Said("PostgreSQL Documentation, ALTER TABLE Syntax", "`column_name` takes no NOT VALID")], body) is None
    assert all("/pkg/" in url for url in asked)   # `alter`, `table`: words of its source, no dependency of pkg: never looked up


def test_a_name_a_judge_calls_current_is_refuted_when_the_library_its_source_names_never_mentions_it():
    """« `warmup_ratio` takes a float and is not deprecated » (9f9053ee, Gemini, citing the Transformers docs): transformers
    5.25.1 defines `warmup_steps` and never mentions `warmup_ratio`. The same words citing another library, or a library
    holding none of the claim's names, refute nothing."""
    import io
    import zipfile

    def wheel(text):
        held = io.BytesIO()
        with zipfile.ZipFile(held, "w") as archive:
            archive.writestr("transformers/training_args.py", text)
        return held.getvalue()

    code = {"value": "class TrainingArguments:\n    warmup_steps: float = 0\n"}
    fetch = lambda url: ({"urls": [{"packagetype": "bdist_wheel", "filename": "t-5.25.1-py3-none-any.whl", "size": 9, "url": "https://f.example.org/t.whl"}]}
                         if url.endswith("/5.25.1/json") else {"info": {"name": "transformers", "version": "5.25.1"}, "releases": {"5.25.1": [{}]}})
    says = "`warmup_steps` takes an int, while `warmup_ratio` takes a float and is not deprecated."
    line, body = "`warmup_steps` (float) vs deprecated `warmup_ratio`", "pip install transformers\n"
    read = Sources(Kept(), fetch=fetch, blob=lambda url, limit: wheel(code["value"])).library(line, [Said("Hugging Face Transformers Documentation", says)], body)
    assert read.refutes == "transformers 5.25.1 never mentions warmup_ratio, defining warmup_steps"
    other = Sources(Kept(), fetch=fetch, blob=lambda url, limit: wheel(code["value"])).library(line, [Said("PyTorch scheduler docs", says)], body)
    assert other.refutes == "" and "never mentions warmup_ratio" in other.said   # shown, the judge's source being another library's
    both = "`eval_strategy` is still supported and `warmup_ratio` was removed in v5."   # tester e1426a10: said of eval_strategy alone
    assert Sources(Kept(), fetch=fetch, blob=lambda url, limit: wheel(code["value"] + "    eval_strategy: str = 'no'\n")).library(
        "use `warmup_ratio`; `eval_strategy` is deprecated", [Said("Transformers docs", both)], body).refutes == ""
    code["value"] = "class TrainingArguments:\n    warmup_steps: float = 0\n    warmup_ratio: float = 0\n"
    assert Sources(Kept(), fetch=fetch, blob=lambda url, limit: wheel(code["value"])).library(line, [Said("Transformers docs", says)], body).refutes == ""


def test_an_install_command_in_prose_declares_only_its_own_arguments():
    """The planted Dockerfile's « Put `RUN pip install -r requirements.txt` AFTER `COPY . /app`, so the dependency layer is
    rebuilt… » declared `dependency`, `layer`, `change` as packages, whose PyPI squatters were then read as its library."""
    assert sources.declared("5. Put `RUN pip install -r requirements.txt` AFTER `COPY . /app`, so the dependency layer is rebuilt on every code change.") == frozenset()
    assert sources.declared("Run `pip install fastapi uvicorn` first, then start it.") == {"fastapi", "uvicorn"}
    assert sources.declared("uv pip install torch transformers && python train.py") == {"torch", "transformers"}
    assert sources.declared("pip install -e . torch") == {"torch"} and sources.declared("cargo add serde --features derive") == {"serde"}
