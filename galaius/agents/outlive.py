"""A job a run starts to outlive its turn: `python -m galaius.agents.outlive [systemd-run scope options] -- COMMAND...`.

A run's own scope ends with its turn, and everything in it. A job that must go on (a deploy pass shipping what the run
merged) runs in one more scope named for the run, so what it starts still acts as that run once the turn's scope is gone.
A name proves nothing (`processes.RunScope.unmade`): the scope counts as the run's because a process verified as the run
announced it on the run's record before moving into it (`registry.announce_scope`). Only such a process may: asked from
anywhere else, this refuses (exit 3) and starts nothing.

`python -m galaius.agents.outlive --ready` exits 0 where this computer can start such a job (a script choosing between
this and its own way asks first), 1 where it cannot.

One process throughout, so its caller's `$!` stays the command's pid: `start` announces and becomes `systemd-run
--scope`, which becomes `land` inside the new scope, which reads itself as the run (the record learns the scope there)
and becomes the command.
"""

from __future__ import annotations

import os
import shutil
import sys
from typing import ClassVar, NoReturn

from pydantic import BaseModel, ConfigDict, Field

from galaius.account.caller import Caller
from galaius.agents import registry as reg
from galaius.agents.limits.ceiling import run_scope_name

#: Its exit when who asks is not the run (the role gates' own: `galaius agents require-role`).
REFUSED = 3


class Outlive(BaseModel):
    """One command started in one more scope of the run asking."""

    model_config = ConfigDict(frozen=True)

    command: tuple[str, ...] = Field(min_length=1)
    #: `systemd-run`'s own options for the scope (`--slice=…`, `--property=…`): where it runs and under which caps.
    scope: tuple[str, ...] = ()
    #: What `land` is told on its command line, before the command.
    LANDING: ClassVar[str] = "--landed-as"
    #: The one argument that asks whether this computer can start such a job (`systemd_run`), starting none.
    READY: ClassVar[str] = "--ready"

    @staticmethod
    def systemd_run() -> str | None:
        """The program that starts a scope here; None where there is none (no Linux, no systemd)."""
        return shutil.which("systemd-run") if sys.platform == "linux" else None

    @classmethod
    def parsed(cls, arguments: list[str]) -> tuple[Outlive, str | None]:
        """`arguments` as this module's command line: the job, and the run it lands as when it is the second stage."""
        if "--" not in arguments:
            raise SystemExit("usage: python -m galaius.agents.outlive [--slice=… --property=… …] -- COMMAND [ARGUMENT …]")
        cut = arguments.index("--")
        options, command = arguments[:cut], arguments[cut + 1:]
        landed = options[1] if len(options) == 2 and options[0] == cls.LANDING else None
        if not command or (landed is None and not all(option.startswith(("--slice=", "--property=")) for option in options)):
            raise SystemExit("usage: python -m galaius.agents.outlive [--slice=… --property=… …] -- COMMAND [ARGUMENT …]")
        return cls(command=tuple(command), scope=() if landed is not None else tuple(options)), landed

    def start(self) -> NoReturn:
        """Announce one more scope of the run this process is verified as (`Caller.scope_run`: the run scope it lives in,
        whatever its variables say), then become `systemd-run --scope` starting `land` in it."""
        me = os.getpid()
        run = Caller.scope_run(me)
        systemd_run = self.systemd_run()
        if run is None or systemd_run is None:
            self._refuse("it is asked from no run's own scope" if run is None else "this computer has no systemd-run")
        unit = run_scope_name(run)
        if not reg.announce_scope(run, unit, me):
            self._refuse(f"run {reg.short_id(run)} has no record on this computer")
        os.execv(systemd_run, [systemd_run, "--user", "--scope", "--quiet", "--collect", f"--unit={unit}", *self.scope, "--",
                               sys.executable, *(("-I",) if sys.flags.isolated else ()), "-m", __spec__.name, self.LANDING, run, "--", *self.command])

    def land(self, run: str) -> NoReturn:
        """In the scope `start` announced: read as run `run` there (the record learns the scope at this read), become the
        command. Anything else (started by hand, a scope the user manager does not answer for) starts nothing."""
        if Caller.scope_run(os.getpid()) != run:
            self._refuse(f"its scope is not one run {reg.short_id(run)} announced, or this computer's user manager does not answer for it")
        os.execvp(self.command[0], list(self.command))

    def _refuse(self, why: str) -> NoReturn:
        print(f"REFUSED: {self.command[0]} is not started to outlive a run's turn: {why}.", file=sys.stderr)
        raise SystemExit(REFUSED)


def main_for(arguments: list[str]) -> NoReturn:
    if arguments == [Outlive.READY]:
        raise SystemExit(0 if Outlive.systemd_run() is not None else 1)
    job, landed = Outlive.parsed(arguments)
    if landed is None:
        job.start()
    job.land(landed)


if __name__ == "__main__":
    main_for(sys.argv[1:])
