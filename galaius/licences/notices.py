"""The notices of one program: what is inside it, read where each kind of package says it."""

import base64
import hashlib
import json
import re
import subprocess
import textwrap
from collections.abc import Iterable, Iterator
from importlib.metadata import Distribution, distributions
from pathlib import Path
from typing import ClassVar, Self

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from pydantic import BaseModel, ConfigDict

from galaius.licences.terms import Asks, Terms

LICENCE_FILE = re.compile(r"(licen[cs]es?|copying|copyright|notices?|unlicense|third-?party-?notices?)([-_.].*)?", re.IGNORECASE)
CODE = {".py", ".pyc", ".pyi", ".js", ".ts", ".rs", ".so", ".html", ".json", ".toml"}
#: Our own packages: no third party's, and the notices some carry inside are read as they are.
OURS = re.compile(r"galaius([-_].*)?")


def is_licence(path: Path) -> bool:
    return bool(LICENCE_FILE.fullmatch(path.name)) and path.suffix.lower() not in CODE


def text_of(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n").strip("\n")


class Standard:
    """The published text of a licence (SPDX's list 3.27.0), for a package that declares it and ships no text of its own."""

    folder: ClassVar[Path] = Path(__file__).parent / "texts"
    files: ClassVar[dict[str, str]] = {"MIT": "mit.txt", "Apache-2.0": "apache.txt", "BSD-3-Clause": "bsd.txt", "MPL-2.0": "mpl.txt", "GPL-3.0": "gpl.txt"}

    @classmethod
    def of(cls, terms: Terms, authors: str) -> str | None:
        name = next((name for name in cls.files if re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", terms.expression)), None)
        if name is None:
            return None
        text = text_of(cls.folder / cls.files[name])
        holders = re.compile(r"(\n*Copyright \(c\) )<year> <(?:copyright holders|owner)>\.?")
        return holders.sub(lambda found: found[1] + authors if authors else "", text).strip("\n")


class Notice(BaseModel):
    """One package of a program: its licence, that licence's text and where this very version is published."""

    model_config = ConfigDict(frozen=True)
    name: str
    version: str
    terms: Terms
    texts: tuple[str, ...]
    source: str = ""
    #: The package's text is the published one: it ships none.
    standard: bool = False
    #: What the notice says of a weak copyleft package beyond its source.
    remark: str = ""
    #: What the person got differs from what was published (a weak copyleft package only).
    changed: bool = False

    @property
    def label(self) -> str:
        return f"{self.name} {self.version}".strip()

    @classmethod
    def package(cls, name: str, version: str, terms: Terms, texts: Iterable[str], source: str, authors: str = "", **more) -> Self:
        texts, standard = tuple(dict.fromkeys(text for text in texts if text.strip())), False
        if not texts and (text := Standard.of(terms, authors)) is not None:
            texts, standard = (text,), True
        if "LGPL-3.0" in terms.expression:   # it adds to the GPL's text, which must come with it
            texts += (text_of(Standard.folder / Standard.files["GPL-3.0"]),)
        return cls(name=name, version=version, terms=terms, texts=texts, source=source, standard=standard, **more)

    def problem(self) -> str | None:
        if self.terms.asks is Asks.UNKNOWN:
            return f"{self.label}: « {self.terms.expression} » is no licence judged yet (galaius/licences/terms.py)"
        if self.terms.asks is Asks.WHOLE:
            return f"{self.label}: {self.terms.expression} asks for the source of the whole program; it cannot be handed out"
        if not self.texts:
            return f"{self.label}: {self.terms.expression}, and no text of it: neither the package's own nor a published one here"
        if self.terms.asks is Asks.SOURCE and (self.changed or not self.source):
            return f"{self.label}: {self.terms.expression} asks for the source of what we ship, and " + ("ours is changed" if self.changed else "no address names it")
        return None

    def lines(self) -> str:
        said = f"{self.label}\n    Licence: {self.terms.expression}"
        if self.source:
            said += f"\n    Source: {self.source}"
        if self.standard:
            said += "\n    It ships no licence text: the published one is given."
        if self.terms.asks is Asks.SOURCE:
            said += "\n    Unmodified: the source of this exact version is at the address above."
        return said + (f"\n    {self.remark}" if self.remark else "")


class Notices(BaseModel):
    """Every notice of one program, in one text."""

    model_config = ConfigDict(frozen=True)
    program: str
    notices: tuple[Notice, ...]
    #: Notices one of our own packages already carries (a native program's), by its name.
    inside: tuple[tuple[str, str], ...] = ()
    #: What the program uses of the computer's own, never shipped.
    system: str = ""

    def problems(self) -> list[str]:
        return [problem for notice in self.notices if (problem := notice.problem())]

    def text(self) -> str:
        """The packages, then each text once with the packages it covers."""
        held: dict[str, tuple[str, list[str]]] = {}
        listed = sorted(set(self.notices), key=lambda notice: (notice.name.lower(), notice.version))
        for notice in listed:
            for text in notice.texts:
                held.setdefault(" ".join(text.split()), (text, []))[1].append(notice.label)
        rule = "=" * 80
        parts = [f"{self.program}: the software of others it contains, and their licences.", *([self.system] if self.system else []),
                 "\n\n".join(notice.lines() for notice in listed)]
        for text, names in held.values():
            parts.append(f"{rule}\n{textwrap.fill('Licence of: ' + ', '.join(names), 100, break_long_words=False, break_on_hyphens=False)}\n{rule}\n\n{text}")
        parts += [f"{rule}\nInside {name}\n{rule}\n\n{text}" for name, text in self.inside]
        return "\n\n".join(parts) + "\n"

    def written(self, path: Path) -> Path:
        """The notices at `path`; refused when one package has none, or may not be handed out."""
        if problems := self.problems():
            raise SystemExit("licence notices refused:\n" + "\n".join(problems))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.text(), encoding="utf-8", newline="\n")
        return path


class PythonPackages:
    """The packages installed in a `site-packages` folder (this program's own when none is named)."""

    @classmethod
    def found(cls, site: Path | None = None) -> Iterator[Distribution]:
        seen = set()
        for package in distributions(path=[str(site)]) if site is not None else distributions():
            name = canonicalize_name(package.metadata["Name"] or "")
            if name and name not in seen:
                seen.add(name)
                yield package

    @staticmethod
    def texts(package: Distribution) -> Iterator[str]:
        for file in sorted(package.files or (), key=str):
            if is_licence(Path(file.name)) and (path := Path(str(package.locate_file(file)))).is_file():
                yield text_of(path)

    @staticmethod
    def changed(package: Distribution) -> bool:
        """Whether a file of its wheel is gone or other than the wheel's (RECORD holds each one's sha256)."""
        for file in package.files or ():
            if file.hash is None or file.hash.mode != "sha256" or ".dist-info/" in file.as_posix() or ".." in file.parts:
                continue
            path = Path(str(package.locate_file(file)))
            if not path.is_file() or base64.urlsafe_b64encode(hashlib.sha256(path.read_bytes()).digest()).decode().rstrip("=") != file.hash.value:
                return True
        return False

    @classmethod
    def notice(cls, package: Distribution) -> Notice:
        about = package.metadata
        said = (about.get("License") or "").strip().splitlines()
        kinds = [kind.split(" :: ")[-1] for kind in about.get_all("Classifier") or () if kind.startswith("License :: OSI Approved ::")]
        terms = Terms.first([about.get("License-Expression") or "", *said[:1], " AND ".join(Terms.older.get(kind.lower(), kind) for kind in kinds)])
        name, version = about["Name"], package.version
        remark, changed = "", False
        if terms.asks is Asks.SOURCE:
            changed = cls.changed(package)
            if "LGPL" in terms.expression:
                folders = sorted({file.parts[0] for file in package.files or () if len(file.parts) > 1 and file.suffix == ".py"})
                remark = f"You may use your own version of it: replace its folder ({', '.join(folders)}) in the program's site-packages, __pycache__ included."
        authors = about.get("Author") or about.get("Author-email") or ""
        return Notice.package(name, version, terms, cls.texts(package), f"https://pypi.org/project/{name}/{version}/", authors, remark=remark, changed=changed)

    @classmethod
    def needed(cls, program: str) -> set[str]:
        """`program` and every package it needs on this system: an environment may hold others (a checkout's development tools)."""
        installed, wanted = {canonicalize_name(package.metadata["Name"]): package for package in cls.found()}, set()
        waiting = [(program, "")]
        while waiting:
            asked = waiting.pop()
            if asked in wanted or asked[0] not in installed:
                continue
            wanted.add(asked)
            for line in installed[asked[0]].requires or ():
                need = Requirement(line)
                if need.marker is None or need.marker.evaluate({"extra": asked[1]}):
                    waiting += [(canonicalize_name(need.name), extra) for extra in ("", *need.extras)]
        return {name for name, _ in wanted}

    @classmethod
    def notices(cls, program: str, site: Path | None = None, carried: Iterable[Notice] = ()) -> Notices:
        """Everything a `site` folder holds, or what this running galaius needs of its own environment."""
        names = cls.needed("galaius") if site is None else None
        listed, inside = [], []
        for package in cls.found(site):
            name = canonicalize_name(package.metadata["Name"])
            if OURS.fullmatch(name):
                inside += [(name, text_of(Path(str(package.locate_file(file))))) for file in package.files or () if file.name == NOTICES]
            elif names is None or name in names:
                listed.append(cls.notice(package))
        return Notices(program=program, notices=(*listed, *carried), inside=tuple(inside))


#: What the file is called wherever a program carries it.
NOTICES = "NOTICES.txt"


class Interpreter:
    """The Python our self-contained program runs on, with the libraries built into it: their licences as its builders publish them
    (`interpreter.txt`, written by `python -m galaius.licences interpreter` from the build `scripts/bundle.py` pins)."""

    path: ClassVar[Path] = Path(__file__).parent / "interpreter.txt"
    terms: ClassVar[Terms] = Terms(expression="PSF-2.0, and each library's own", asks=Asks.NOTICE)

    @classmethod
    def notice(cls) -> Notice:
        head, _, text = text_of(cls.path).partition("\n")
        name, version, source = head.split(" | ")
        return Notice(name=name, version=version, terms=cls.terms, texts=(text.strip("\n"),), source=source)


class Carried:
    """Fonts and pictures kept in a source folder, each beside the licence file it came with."""

    said: ClassVar[dict[str, str]] = {"SIL Open Font License": "OFL-1.1", "Creative Commons Zero": "CC0-1.0", "Bitstream Vera": "Bitstream-Vera"}

    @classmethod
    def notices(cls, folder: Path) -> Iterator[Notice]:
        inner = {path.parent for path in (*folder.glob("*/**/Cargo.lock"), *(path for path in folder.glob("*/Cargo.toml") if (path.parent / "LICENSE").is_file()))}   # programs, and crates: noticed as such
        for path in sorted(folder.rglob("*")):
            if not is_licence(path) or path.parent == folder or inner.intersection(path.parents) or {"target", "node_modules", "crates"}.intersection(path.parts):
                continue
            text = text_of(path)
            stated = re.search(r"Copyright \d+ The (.+?) Project Authors|^Upstream-Name: (.+)$", text, re.MULTILINE)
            own = re.sub(r"^licen[cs]e[-_]?", "", path.stem, flags=re.IGNORECASE) or path.parent.name
            name = (stated[1] or stated[2]) if stated else own.replace("-", " ").capitalize()
            terms = Terms.read(next((licence for words, licence in cls.said.items() if words in text), "none recognised"))
            yield Notice(name=name, version="", terms=terms, texts=(text,))


class Crates:
    """The crates a native program is linked from: its lock file's, for one system (none named: every one), development and build tools left out."""

    #: Beside a workspace: the text of something a crate holds and its package does not say (`crates/<crate>.txt`).
    extra: ClassVar[str] = "crates"
    #: The standard library every program here is linked with.
    std: ClassVar[str] = "The Rust Project contributors"
    #: What a program linking one of these uses of the computer's own libraries.
    system: ClassVar[dict[str, str]] = {
        "webkit2gtk-sys": "It uses the web view and toolkit already on this system (WebKitGTK, GTK, libsoup) and contains none of them: their notices are the system's.",
        "webview2-com-sys": "It uses the web view already on this system (Microsoft Edge WebView2) and contains only its loader.",
    }

    @classmethod
    def linked(cls, folder: Path, program: str, target: str | None, environment: dict[str, str] | None = None) -> tuple[Path, list[dict]]:
        told = json.loads(subprocess.run(["cargo", "metadata", "--locked", "--format-version", "1", *(("--filter-platform", target) if target else ())], cwd=folder,
                                         env=environment, check=True, stdout=subprocess.PIPE, encoding="utf-8").stdout)
        packages = {package["id"]: package for package in told["packages"]}
        needs = {node["id"]: [need["pkg"] for need in node["deps"] if any(kind["kind"] is None for kind in need["dep_kinds"])] for node in told["resolve"]["nodes"]}
        waiting = [key for key, package in packages.items() if package["name"] == program and package["source"] is None]
        if not waiting:
            raise SystemExit(f"{folder} builds no {program}")
        seen: set[str] = set()
        while waiting:
            if (key := waiting.pop()) not in seen:
                seen.add(key)
                waiting += needs[key]
        return Path(told["workspace_root"]), [packages[key] for key in seen if packages[key]["source"] or packages[key]["repository"]]

    @classmethod
    def notice(cls, crate: dict, extra: Path) -> Notice:
        folder, name, version = Path(crate["manifest_path"]).parent, crate["name"], crate["version"]
        files = {path for path in folder.rglob("*") if is_licence(path) and path.is_file()}
        if crate["license_file"] and (named := folder / crate["license_file"]).is_file():
            files.add(named)
        registry = (crate["source"] or "").startswith(("registry+", "sparse+"))
        source = f"https://crates.io/crates/{name}/{version}" if registry else (crate["source"] or crate["repository"] or "").removeprefix("git+")
        terms = Terms.first([crate["license"] or "", "Apache-2.0" if crate["license_file"] and "Apache License" in "".join(map(text_of, files)) else ""])
        texts = [text_of(path) for path in sorted(files)]
        found = Notice.package(name, version, terms, texts, source, ", ".join(re.sub(r"\s*<[^>]*>", "", author) for author in crate["authors"]))
        if (more := extra / f"{name}.txt").is_file():
            return found.model_copy(update={"texts": (*found.texts, text_of(more))})
        return found

    @classmethod
    def notices(cls, folder: Path, program: str, target: str | None, compiler: str, environment: dict[str, str] | None = None) -> Notices:
        root, crates = cls.linked(folder, program, target, environment)
        both = Terms.read("MIT OR Apache-2.0")
        std = Notice(name="Rust standard library", version=compiler, terms=both, source="https://github.com/rust-lang/rust",
                     texts=tuple(text for name in ("MIT", "Apache-2.0") if (text := Standard.of(Terms.read(name), cls.std))))
        carried, linked = Carried.notices(root), {crate["name"] for crate in crates}
        return Notices(program=program, system=" ".join(said for name, said in cls.system.items() if name in linked), notices=(std, *(cls.notice(crate, root / cls.extra) for crate in crates), *carried))
