"""The folder `conftest` puts first on `PYTHONPATH`: its `sitecustomize` keeps a test's child Python processes out of every
run scope (see `sitecustomize`). `python -I` ignores `PYTHONPATH`: `isolated_module` starts a module isolated yet patched."""

import sys
from importlib.util import find_spec
from pathlib import Path

CHILD_SITE = Path(__file__).resolve().parent

_BOOT = ("import sys; sys.path[:0] = {paths!r}; import sitecustomize, runpy; module = sys.argv.pop(1); "
         "runpy.run_module(module, run_name='__main__', alter_sys=True)")


def isolated_module(module: str, *arguments: str) -> list[str]:
    """`python -I -m module arguments`, the child patched as every test child is; `module` stays in its command line. It imports the
    `galaius` and `galaius_core` this test does: `-I` alone finds the interpreter's installed ones, another checkout's where the tests run
    from a folder on `PYTHONPATH` (2026-12-29: 12 scenes red on a sound tree, the child dead at import with an older core)."""
    ours = (str(Path(find_spec(name).origin).parents[1]) for name in ("galaius", "galaius_core"))
    return [sys.executable, "-I", "-c", _BOOT.format(paths=[*dict.fromkeys([str(CHILD_SITE), *ours])]), module, *arguments]
