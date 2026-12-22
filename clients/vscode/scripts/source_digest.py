#!/usr/bin/env python3
"""What the packaged extension is built from, as one digest.

    source_digest.py [REV]            print the digest of REV's tree (no REV: what is staged)
    source_digest.py --write          write it where the Python package keeps it (the commit hook does, then stages it)
    source_digest.py --check [REV]    exit 1 when the kept digest is not the tree's

The `extension` workflow puts this digest inside the package it attests; every release carries the one of its own
commit in the Python package (`KEPT`). A computer replaces its editor's extension only when the two are equal, so it
needs neither git nor the source to know the package was built from what its release holds. The manifest counts as
what it says once its version is left out: a release writes its own version there, and nothing else.
Standard library and git only: it runs in the commit hook, in the workflow and in the tests.
"""

import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
#: Everything the package's bytes depend on: the extension's folder (this script and the compile step included), the
#: data its compile step copies in, and the workflow that builds it.
INPUTS = ("clients/vscode", "galaius/data/models.json", "galaius/data/benchmarks.json", "galaius/data/settings.json",
          ".github/workflows/extension.yml")
MANIFEST = "clients/vscode/package.json"
#: Where a release carries its own digest: a file of the Python package, so of every installed runtime.
KEPT = "galaius/data/extension.json"


def git(*arguments: str) -> bytes:
    return subprocess.run(("git", "-C", str(ROOT), *arguments), check=True, capture_output=True).stdout


def digest(rev: str = "") -> str:
    """The digest of the inputs in commit `rev`, or in what is staged."""
    listed = git("ls-tree", "-r", "-z", rev, "--", *INPUTS) if rev else git("ls-files", "-s", "-z", "--", *INPUTS)
    said = hashlib.sha256()
    for entry in sorted(listed.split(b"\0"), key=lambda entry: entry.partition(b"\t")[2]):
        described, _, path = entry.partition(b"\t")
        if not path:
            continue
        fields = described.split()
        mode, name = fields[0], fields[2] if rev else fields[1]
        if path.decode() == MANIFEST:
            manifest = json.loads(git("show", f"{rev}:{MANIFEST}"))
            manifest.pop("version", None)
            name = hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()).hexdigest().encode()
        said.update(b"%s %s %s\n" % (mode, name, path))
    return said.hexdigest()


def kept(rev: str = "") -> str:
    try:
        return json.loads(git("show", f"{rev}:{KEPT}") if rev else (ROOT / KEPT).read_bytes()).get("source", "")
    except (OSError, ValueError, subprocess.CalledProcessError, AttributeError):
        return ""


def main(arguments: list[str]) -> int:
    if arguments[:1] == ["--write"]:
        (ROOT / KEPT).write_text(json.dumps({"source": digest()}) + "\n", encoding="utf-8")
        return 0
    if arguments[:1] == ["--check"]:
        rev = "".join(arguments[1:2])
        if kept(rev) == digest(rev):
            return 0
        print(f"{KEPT} is not the digest of the extension's source{f' in {rev[:12]}' if rev else ''}: commit again after\n"
              f"  python3 clients/vscode/scripts/source_digest.py --write && git add {KEPT}", file=sys.stderr)
        return 1
    print(digest("".join(arguments[:1])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
