"""What runs INSIDE the fetch fence, as a file of its own (`python -I inside.py <op>`): it imports nothing of galaius, reaches
the package index and nothing else (the fence's proxy), reads one JSON job on its standard input and prints one JSON line.

    plan     the exact release, every wheel it needs with the index's own sha256 and size, its entry point, the web hosts
             its own code names: nothing installed
    install  each wheel of a kept plan downloaded, its digest checked BEFORE it is unpacked, then unpacked while the whole
             stays under the weight the job allows: never run
    app      one application archive downloaded, its digest checked before it is unpacked

No package code runs here: uv resolves from the wheels' metadata (`--only-binary :all:`), a wheel is a zip that is unpacked.
A refusal is `{"refused": <ServiceRefusalCode>, "why": <sentence>}`; the caller trusts none of this output unchecked."""

import ast
import hashlib
import json
import os
import re
import subprocess
import sys
import tarfile
import urllib.error
import urllib.request
import zipfile
from email.parser import Parser
from pathlib import Path

from packaging.tags import sys_tags
from packaging.utils import InvalidWheelFilename, canonicalize_name, parse_wheel_filename

#: The index's own hosts: what a plan resolves from, and where every file of a plan comes from.
INDEX, FILES = "https://pypi.org", "https://files.pythonhosted.org/"
PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([A-Za-z0-9][A-Za-z0-9.!+_-]*)\s*\\?$")
#: The most of one index answer, and of one read.
ANSWER_MAX, CHUNK = 8 << 20, 1 << 20
#: A web address in a string of a package's code, as far as its host (`named`).
ADDRESS = re.compile(r"https?://([A-Za-z0-9.-]+)")
#: The most of a package's code read for addresses (one file, all of them, the files), and the hosts said of it.
CODE_FILE, CODE_MAX, CODE_FILES, HOSTS_MAX = 4 << 20, 32 << 20, 4000, 32
#: The most entries one wheel unpacks to.
ENTRIES_MAX = 100_000


class Refused(Exception):
    def __init__(self, code: str, why: str) -> None:
        super().__init__(why)
        self.code = code


def fetched(url: str, most: int) -> bytes:
    try:
        with urllib.request.urlopen(url, timeout=60) as answer:  # noqa: S310 — https to the index, through the fence's proxy
            data = answer.read(most + 1)
    except (urllib.error.URLError, OSError, ValueError) as error:
        raise Refused("index_unreachable", f"the package index did not answer ({type(error).__name__})") from None
    if len(data) > most:
        raise Refused("too_big", "the package index sent more than a plan may hold")
    return data


def downloaded(url: str, digest: str, size: int, to: Path) -> None:
    """`url` written to `to`, refused unless it is exactly `size` bytes of sha256 `digest`: checked before anyone opens it."""
    seen, read = hashlib.sha256(), 0
    try:
        with urllib.request.urlopen(url, timeout=120) as answer, to.open("wb") as file:  # noqa: S310
            while chunk := answer.read(CHUNK):
                read += len(chunk)
                if read > size:
                    break
                seen.update(chunk)
                file.write(chunk)
    except (urllib.error.URLError, OSError, ValueError) as error:
        to.unlink(missing_ok=True)
        raise Refused("index_unreachable", f"a download did not end ({type(error).__name__})") from None
    if read != size or seen.hexdigest() != digest:
        to.unlink(missing_ok=True)
        raise Refused("digest_differs", "a downloaded file is not the one the plan names")


def wheel_of(name: str, version: str) -> dict:
    """The one wheel of that release this interpreter runs, as the index states it; `no_wheel` when it has none."""
    try:
        release = json.loads(fetched(f"{INDEX}/pypi/{name}/{version}/json", ANSWER_MAX))
        files = [file for file in release["urls"] if file["packagetype"] == "bdist_wheel" and not file.get("yanked")]
    except (ValueError, KeyError, TypeError):
        raise Refused("index_unreachable", "the package index answered something that is not a release") from None
    wanted = {tag: rank for rank, tag in enumerate(sys_tags())}
    ranked = []
    for file in files:
        try:
            tags = parse_wheel_filename(file["filename"])[3]
        except (InvalidWheelFilename, KeyError):
            continue
        if (rank := min((wanted[tag] for tag in tags if tag in wanted), default=None)) is not None:
            ranked.append((rank, file))
    if not ranked:
        raise Refused("no_wheel", f"{name} {version} has no ready-made file for this computer: it would have to be built here")
    file = min(ranked, key=lambda pair: pair[0])[1]
    if not str(file.get("url", "")).startswith(FILES) or not re.fullmatch(r"[0-9a-f]{64}", str(file.get("digests", {}).get("sha256", ""))):
        raise Refused("not_locked", f"{name} {version} has no digest from its index, or comes from elsewhere")
    return {"name": canonicalize_name(name), "version": version, "digest": f"sha256:{file['digests']['sha256']}", "bytes": int(file["size"]), "url": file["url"]}


def plan(job: dict) -> dict:
    name, version = job["name"], job["version"]
    asked = f"{name}=={version}" if version else name
    resolved = subprocess.run([job["uv"], "pip", "compile", "--no-config", "--only-binary", ":all:", "--no-header", "--no-annotate", "--quiet",
                               "--python-version", f"{sys.version_info.major}.{sys.version_info.minor}", "-"], input=asked + "\n", capture_output=True, text=True, timeout=70)
    if resolved.returncode != 0:
        said = resolved.stderr.lower()
        code = "index_unreachable" if "connect" in said or "network" in said or "dns" in said else "no_wheel"
        raise Refused(code, "the package could not be resolved from ready-made files alone" if code == "no_wheel" else "the package index could not be reached")
    pins = [match.groups() for line in resolved.stdout.splitlines() if (match := PIN.match(line.strip()))]
    if len(pins) != len([line for line in resolved.stdout.splitlines() if line.strip() and not line.startswith((" ", "#"))]):
        raise Refused("not_locked", "part of the package comes from elsewhere than its index (a repository, a file, an address)")
    parts = [wheel_of(pin, release) for pin, release in pins]
    root = next((part for part in parts if part["name"] == canonicalize_name(name)), None)
    if root is None:
        raise Refused("not_locked", "the package is not part of its own plan")
    if sum(part["bytes"] for part in parts) > job["most"]:
        raise Refused("too_big", "the package and what it needs are larger than a service may be")
    held = Path(job["scratch"]) / "root.whl"
    downloaded(root["url"], root["digest"].partition(":")[2], root["bytes"], held)
    with zipfile.ZipFile(held) as wheel:
        about = {Path(entry).name: wheel.read(entry).decode("utf-8", "replace") for entry in wheel.namelist()
                 if Path(entry).parent.name.endswith(".dist-info") and Path(entry).name in {"entry_points.txt", "METADATA"} and entry.count("/") == 1}
        hosts = named(wheel)
    held.unlink()
    scripts, inside = {}, False
    for line in about.get("entry_points.txt", "").splitlines():
        if line.strip().startswith("["):
            inside = line.strip() == "[console_scripts]"
        elif inside and "=" in line:
            scripts[line.partition("=")[0].strip()] = line.partition("=")[2].strip().partition("[")[0].strip()
    if not scripts:
        raise Refused("no_wheel", "the package names no program to start")
    command = name if name in scripts else sorted(scripts)[0]
    facts = Parser().parsestr(about.get("METADATA", ""))
    return {"parts": parts, "command": command, "entry": scripts[command], "hosts": hosts,
            "words": " ".join(filter(None, (name, facts.get("Summary"), facts.get("Keywords")))).lower()}


def named(wheel: zipfile.ZipFile) -> list[str]:
    """The hosts of the web addresses a package's own code holds in its strings, the text that documents a module, a class
    or a function left out (a link to a manual is not a call): read, never run. A sign and no proof: code can build an
    address this reading does not see, and nothing is opened on its word — a service has no way out either way."""
    hosts: set[str] = set()
    read = 0
    for entry in wheel.infolist()[:CODE_FILES]:
        if not entry.filename.endswith(".py") or entry.file_size > CODE_FILE:
            continue
        read += entry.file_size
        if read > CODE_MAX:
            break
        try:
            tree = ast.parse(wheel.read(entry))
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            continue
        manuals = {id(node.body[0].value) for node in ast.walk(tree)
                   if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef) and node.body
                   and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant)}
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in manuals:
                hosts.update(host.lower().strip(".") for host in ADDRESS.findall(node.value))
    return sorted(hosts)[:HOSTS_MAX]


def unpacked(archive: zipfile.ZipFile, into: Path, most: int) -> int:
    """Every entry written beneath `into`, and the bytes that took: one that would land elsewhere, or is a link, is refused,
    and so is an archive that unpacks to more than `most` bytes or `ENTRIES_MAX` entries, before a byte of it is written
    (an archive is weighed as it was downloaded; unpacked, 199 KB can be 201 MB). An entry is read up to the size it
    states and no further, so the sizes stated bound what is written."""
    top, entries = into.resolve(), archive.infolist()
    for entry in entries:
        target = (into / entry.filename).resolve()
        if not target.is_relative_to(top) or (entry.external_attr >> 16) & 0o170000 == 0o120000:
            raise Refused("not_locked", "a downloaded file would write outside its own folder")
    weight = sum(entry.file_size for entry in entries)
    if weight > most or len(entries) > ENTRIES_MAX:
        raise Refused("too_big", "the package unpacks to more than a service may be")
    archive.extractall(into)
    return weight


def install(job: dict) -> dict:
    target, held, left = Path(job["target"]), Path(job["target"]) / "wheel.part", int(job["unpacked"])
    (target / "site").mkdir(parents=True, exist_ok=True)
    for part in job["parts"]:
        if not part["url"].startswith(FILES):
            raise Refused("not_locked", "part of the plan comes from elsewhere than its index")
        downloaded(part["url"], part["digest"].partition(":")[2], part["bytes"], held)
        with zipfile.ZipFile(held) as wheel:
            left -= unpacked(wheel, target / "site", left)
        held.unlink()
    return {"installed": len(job["parts"])}


def app(job: dict) -> dict:
    target, held = Path(job["target"]), Path(job["target"]) / "archive.part"
    downloaded(job["url"], job["sha256"], job["bytes"], held)
    with tarfile.open(held) as archive:
        archive.extractall(target, filter="data")
    held.unlink()
    return {"unpacked": sorted(os.listdir(target))}


if __name__ == "__main__":
    try:
        print(json.dumps({"plan": plan, "install": install, "app": app}[sys.argv[1]](json.load(sys.stdin))))
    except Refused as refused:
        print(json.dumps({"refused": refused.code, "why": str(refused)}))
    except (zipfile.BadZipFile, tarfile.TarError, OSError, KeyError, subprocess.TimeoutExpired) as error:
        print(json.dumps({"refused": "digest_differs" if isinstance(error, zipfile.BadZipFile | tarfile.TarError) else "index_unreachable", "why": f"the download could not be used ({type(error).__name__})"}))
