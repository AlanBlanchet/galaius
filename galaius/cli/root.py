"""The root command registry (implementations resolve only when selected) and how a command line runs in this process
(`run`); the program's entry is `galaius.cli.app.main`."""

import os
import sys

from cyclopts import App, CycloptsError, CycloptsPanel
from rich.console import Console, RenderableType
from rich.text import Text

from galaius import installed_version
from galaius.host import person_desktop
from galaius.host.uploads import leave_relay
from galaius.mcp.endpoint import SharedEndpoint
from galaius.machine.connection.link import first_of_all
from galaius.upgrade.quiet import UpgradeReady
from galaius.upgrade.handoff import Handoff
from galaius.upgrade.release import BuildIdentity
from galaius.upgrade.store import Addressed, Runtime, RuntimeStore
from galaius.upgrade.supervisor import Supervisor
from galaius.versioning import force_utf8_io



def plain_error(error: CycloptsError) -> RenderableType:
    """A command line the CLI cannot read, said as its other refusals are: one `ERROR:` line wherever no terminal reads
    it (the PC relaying a web message, the editor, an agent), which showed the framed panel's top edge alone
    (« ╭─ Error ───╮ », 2026-10-27); the framed panel at a terminal."""
    return CycloptsPanel(error) if error.console is not None and error.console.is_terminal else Text(f"ERROR: {error}")


#: What `--version` and `version` call this package: the client line (CLI, VS Code extension, installer), numbered apart from the
#: server line a Galaius site runs (its « Galaius server » version), never one bare number both could be.
CLIENT = "galaius client"

app = App(
    name="galaius",
    version=f"{CLIENT} {installed_version()}",
    version_flags=["--version", "-v"],
    help="Browser + desktop automation MCP server, plus tools to install and configure it.",
    error_formatter=plain_error,
    # Off a terminal one line however long: a relay keeps the first. No stderr at all under pythonw (the Windows logon
    # task starting the background service).
    error_console=Console(stderr=True, soft_wrap=not (sys.stderr and sys.stderr.isatty())),
)

app.command(
    "galaius.cli.commands.mcp:mcp", name="mcp",
    help="Run the MCP server over stdio.",
)
app.command(
    "galaius.cli.commands.status:status", name="status",
    help="Show registrations, model setup, desktop readiness, and recent usage.",
)
app.command(
    "galaius.cli.commands.install:install", name="install",
    help="Register the galaius MCP server with a coding client.",
)
app.command(
    "galaius.licences.command:licences", name="licences",
    help="Print the licences of the software galaius contains.",
)
app.command(
    "galaius.cli.commands.status:providers", name="providers",
    help="List subscription CLIs plus API/local providers and grounding models.",
)
app.command(
    "galaius.cli.commands.status:dashboard", name="dashboard",
    help="Show the status dashboard in the terminal.",
)
app.command(
    "galaius.cli.commands.usage:usage", name="usage",
    help="Summarise local VLM spend, tokens, and calls.",
)
app.command(
    "galaius.cli.commands.upgrade:upgrade_app", name="upgrade",
    help="Automatic upgrades: status, check now, pin, turn off, go back.",
)
app.command(
    "galaius.cli.commands.feedback:report", name="report",
    help="Report a problem or idea about galaius.",
)
app.command(
    "galaius.cli.commands.debug.doctor:doctor", name="doctor",
    help="What is wrong with this PC and its app now (findings, exit code = their count); --environment for the install setup.",
)
app.command(
    "galaius.cli.commands.refresh:refresh_live_data", name="refresh",
    help="Refresh the live model catalog and benchmark scores.",
)
app.command(
    "galaius.cli.commands.config:config_app", name="config",
    help="Manage personal server preferences and local machine settings.",
)
app.command(
    "galaius.cli.commands.agents:agents_app", name="agents",
    help="Spawn and supervise agent runs across providers.",
)
app.command(
    "galaius.cli.commands.debug.conversation:conversation_app", name="conversation",
    help="Read what ran in a conversation: recent runs, how one ended, counts and spend, limits.",
)
app.command(
    "galaius.cli.commands.debug.run:run", name="run",
    help="Describe one run from its record: how it ended and why, its model, tree, queue, last report.",
)
app.command(
    "galaius.cli.commands.login:login", name="login",
    help="Connect this computer to your Galaius account.",
)
app.command(
    "galaius.cli.commands.login:logout", name="logout",
    help="Disconnect this computer from your Galaius account.",
)
app.command(
    "galaius.cli.commands.window:window", name="window",
    help="Open Galaius in its GPU-drawn desktop window.",
)
app.command(
    "galaius.cli.commands.machine:machine_app", name="machine",
    help="Connect this computer as a workflow machine.",
)
app.command(
    "galaius.cli.commands.function:function_app", name="functions",
    help="Register and test typed functions this machine can run from a workflow.",
)
app.command(
    "galaius.cli.commands.workflows:workflows_app", name="workflows",
    help="Run a server workflow from this machine.",
)
app.command(
    "galaius.cli.commands.images:images_app", name="images",
    help="Draw images on the Galaius platform, charged to you.",
)
app.command(
    "galaius.cli.commands.write:write", name="write",
    help="Rewrite a draft in easy words for the person who reads it.",
)
app.command(
    "galaius.cli.commands.prompts:prompts_app", name="prompts",
    help="Author and synchronize prompts through a local Git worktree.",
)
app.command(
    "galaius.cli.commands.screen:screen_app", name="screen",
    help="Let this computer's screen be watched from the web, or stop it.",
)
app.command(
    "galaius.cli.commands.workspace:workspace_app", name="workspace",
    help="Inspect and edit the connected server workspace.",
)
app.command(
    "galaius.cli.commands.tui:tui", name="_tui", show=False,
    help="Open the interactive configuration dashboard.",
)


@app.command
def version() -> None:
    """Print the running galaius client version and, for a released build, which build it is."""
    build = BuildIdentity.installed()
    print(f"{CLIENT} {installed_version()}" + ("" if build is None else f" {build.commit[:7]} ({build.released_at:%Y-%m-%d %H:%M} UTC)"))


def runs_here(command: tuple[str, ...]) -> bool:
    """Whether `run` runs `command` in this process: no other runtime continues it, no supervisor starts it, it is not
    the MCP relay (`galaius.cli.preloaded` declines the others)."""
    if Supervisor.member(command) is not None or command == ("mcp",):
        return False
    return not Supervisor.eligible() or Handoff(store=RuntimeStore.default()).target(command, False) is None


def run() -> None:
    """Every command continues in the active runtime (`Handoff`). `mcp` then becomes a relay to this
    computer's shared MCP server (`galaius.mcp_relay`, where a Unix socket exists); another
    long-lived one (`machine connect`, the TUI) starts as its supervisor, which runs it again as a
    worker; a worker at its quiet point exits (`UpgradeReady.exit_code`) for the supervisor to start it anew."""
    force_utf8_io()
    Addressed.take()
    leave_relay()
    command = Supervisor.command(tuple(sys.argv[1:]), sys.stdout is not None and sys.stdout.isatty())  # pythonw: no stdout
    if command == ("mcp",):  # galaius's MCP server drives the person's screen, a run's own process never does
        person_desktop.restore(os.environ)
    if Supervisor.eligible():
        handoff, long_lived = Handoff(store=RuntimeStore.default()), Supervisor.member(command) is not None
        if (target := handoff.target(command, long_lived)) is not None:
            handoff.continue_in(target, command, long_lived)
        if command == ("mcp",) and SharedEndpoint.supported():
            SharedEndpoint.relay(Runtime.own())
        if (supervisor := Supervisor.for_command(command)) is not None:
            raise SystemExit(supervisor.run())
    first_of_all(command)
    try:
        app(list(command))
    except UpgradeReady as leaving:
        raise SystemExit(leaving.exit_code) from None


__all__ = ["app", "run", "runs_here", "version"]
