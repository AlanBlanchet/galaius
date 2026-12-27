"""Trait: what the runner does on a timer: prompts, policy, heartbeat, presence, reports."""

import asyncio
import json
import os
import platform
import time
import sys
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID
import httpx
from galaius import USER_AGENT, __version__
from galaius.prompts import mirror as prompt_mirror
from galaius.prompts import projection as prompt_projection
from galaius.agents.catalog.connection import CatalogConnection
from galaius.cli.commands.prompts import PromptMode
from galaius.account.tls import server_tls
from galaius.desktop.screen.session import FrameGrabber
from galaius.machine.tray.launch import TrayLauncher
from galaius.agents.run import load_policy
from galaius.agents import registry as reg
from galaius.diagnostics import error_events
from galaius.host.console_watch import ConsoleWatch
from galaius.host import person_desktop
from galaius.host.line import LINE
from galaius.host.suspend import SuspendClock
from galaius.upgrade.release import BuildIdentity
from galaius.machine.peer.seal import INSTANCE
from galaius.machine.copies_up import CopiesUp
from galaius.machine.files_up import FilesUp
from galaius.machine.presence import PresenceWatch
from galaius.machine.projects.workspace_copy import WorkspaceTransfers
import logging

from galaius.machine.connection import inventory, problems, transport
from galaius.mcp import found
from galaius_core.tools.mcp import McpDeclaredServer
from galaius.machine.connection.config import MachineConfig
from galaius.machine.connection.faults import EnrollmentChanged, Paused, Woke
from galaius.machine.connection.runs import Runs

logger = logging.getLogger(__package__)


class Upkeep(Runs):
    """Periodic work of a connected machine."""

    heartbeat_seconds = 3
    #: How long a heartbeat waits for what it says (`_beat`, on the link's own threads) at most: past that it goes out bare, proving
    #: the link (the server shows this PC online only while beats arrive), and the next one says what this one came back with.
    beat_within = 2.0
    #: How long what the beats say may stay missing before it is logged: one slow `_beat` (the minute's `nvidia-smi` on a loaded
    #: computer) is said by the next beat, and a warning each minute filled the log lines a problem report carries (2026-12-09).
    beat_late_seconds = 30.0
    #: The `_beat` a heartbeat gave up waiting for, taken by the next one.
    _beat_making: "asyncio.Future[dict[str, object]] | None" = None
    _beat_asked = 0.0
    #: Seconds this computer spent suspended during one wait (`SuspendClock`) that mean it slept: connect again at once
    #: rather than wait ~35 s for a ping to fail.
    woke_after_seconds = 10.0
    #: How often the prompt check looks again whether it is due (`prompt_sync_seconds`), and a subscription signed in since is installed.
    prompt_tick_seconds = 5
    #: How often this PC checks whether the prompts it runs changed (a company granted or withdrew
    #: it, a prompt or agent was saved); a check is one 304 per workspace when nothing moved.
    prompt_sync_seconds = 300
    #: How often this PC renews the agent catalog and tool list a start reads (a 304 each while
    #: nothing changed): a start reads them from memory instead of waiting on the server.
    policy_renew_seconds = 15
    #: How often this PC looks whether its owner accepted an error report it prepared (only while one waits).
    deliver_seconds = 60
    files_seconds = 60
    #: How often the tray icon's presence is looked at (written only when it changed), and its run count read again.
    presence_seconds = 1.0
    presence_runs_seconds = 10.0
    #: How often the tray icon is looked for, and started again when it ended (`TrayLauncher.ensure`).
    tray_seconds = 60.0
    #: What the tray icon shows (`_present`), and the presence lock this runner holds once it took it.
    presence: PresenceWatch
    _presence_lock: int | None

    async def _sync_prompts(self) -> None:
        """Keep this PC's agents on the prompts of the workspace it runs, and its ~/galaius copies
        current, without anyone running `galaius prompts sync` (`prompt_mirror.sync`); a subscription
        signed in since the last install gets it within `prompt_tick_seconds`. A failed check is
        logged and retried next round; it never touches the machine channel."""
        seen: dict[UUID, str] = {}
        waited, failed = self.prompt_sync_seconds, False
        while True:
            due = waited >= self.prompt_sync_seconds
            if due:
                waited, failed = 0, False
            try:
                connection = CatalogConnection.load()
                if connection is not None and connection.auth_mode == "machine" and (
                        (due and await asyncio.to_thread(prompt_mirror.changed, connection, seen))
                        or (not failed and await asyncio.to_thread(prompt_projection.unprojected_subscriptions))):
                    report = await asyncio.to_thread(prompt_mirror.sync, connection, prompt_mirror.mirror_root(), PromptMode.installed)
                    logger.info("prompts synced: %s", "; ".join(report.notes))
            except prompt_projection.NoMainAgent:
                seen.clear()
                failed = True  # asked again next full round, once a main agent may be chosen
                logger.info("no agent instructions to install yet: this workspace has no main agent chosen")
            except (OSError, ValueError, httpx.HTTPError) as error:
                seen.clear()
                failed = True  # a failed sync waits for the next full round
                logger.warning("prompt sync failed: %s", error)
            await asyncio.sleep(self.prompt_tick_seconds)
            waited += self.prompt_tick_seconds

    async def _renew_policy(self) -> None:
        """Keep what a start reads first (`load_policy`: the agent catalog, the tool list) renewed in
        the background, every `policy_renew_seconds`. A failed renewal is logged; starts keep the last
        renewed read for up to `CatalogConnection.RENEWALS_REUSED` periods, then read the server themselves."""
        CatalogConnection.renew_every(self.policy_renew_seconds)
        while True:
            try:
                await asyncio.to_thread(self._renewed_policy)
            except Exception:  # one failed renewal never stops the next; starts then read the server themselves
                logger.exception("agent catalog not renewed")
            await asyncio.sleep(self.policy_renew_seconds)

    @staticmethod
    def _renewed_policy() -> None:
        with CatalogConnection.renewing():
            if (notice := load_policy().ignored_notice()) is not None:
                logger.warning(notice)

    async def _heartbeat(self, socket, config: MachineConfig) -> None:
        """A beat every `heartbeat_seconds`, the first one at once (the hello carries none of the probes), each followed by a ping whose
        answer is what the tray icon calls connected (`PresenceWatch.hear`); leaves the connection when the computer slept (`Woke`) or the
        owner paused it (`Paused`). A beat that cannot be made is that failure's to show (`_beat_said`): the link stays up."""
        # From one look to the next, the beat's own send and ping included: a suspend landing while a beat is made is seen too.
        first, suspended_from = True, SuspendClock.seconds()
        while True:
            if not first:
                await asyncio.sleep(self.heartbeat_seconds)
                if self.behind is None and self.slept(suspended_from):
                    raise Woke(f"this computer slept about {SuspendClock.seconds() - suspended_from:.0f} s")
                suspended_from = SuspendClock.seconds()
                if self.behind is None and self.presence.files.paused:
                    raise Paused
            first = False
            self._look_beside_beats()
            await socket.send(json.dumps({"type": "heartbeat", "peer": {"instance": str(INSTANCE)}, **await self._beat_said(config)}))
            (await socket.ping()).add_done_callback(self._ponged)

    async def _beat_said(self, config: MachineConfig) -> dict[str, object]:
        """What a beat says (`_beat`), or nothing when it raised or is still being made past `beat_within`: the heartbeat then only
        proves the link, the server keeps what this PC said last. The fault is logged and its owner asked about a report once per cause, never once per beat."""
        if self._beat_making is None:
            self._beat_making = asyncio.get_running_loop().run_in_executor(transport.LINK_THREADS, self._beat, config)
            self._beat_asked = time.monotonic()
            # Read once it ends even when no later beat takes it (the runner ended): its error is then nobody's, never an asyncio warning.
            self._beat_making.add_done_callback(lambda made: made.cancelled() or made.exception())
        try:
            beat = await asyncio.wait_for(asyncio.shield(self._beat_making), self.beat_within)
        except TimeoutError:
            said = f"no heartbeat content for {self.beat_late_seconds:.0f} s"
            if time.monotonic() - self._beat_asked >= self.beat_late_seconds and said != self._beat_fault:
                self._beat_fault = said
                logger.warning("%s: the beats go out bare, proving the link", said)
            return {}
        except EnrollmentChanged:
            self._beat_making = None
            raise                           # the machine file names another enrollment: `_connect` reconnects as it
        except Exception as error:
            self._beat_making = None
            said = f"{type(error).__name__}: {error}"
            if said != self._beat_fault:
                self._beat_fault = said
                logger.error("heartbeat could not be made; the link stays up", exc_info=error)
                self._report_fault(config, "heartbeat", said, error)
            return {}
        self._beat_making, self._beat_fault = None, ""
        return beat

    def _ponged(self, answer: asyncio.Future) -> None:
        if not answer.cancelled() and answer.exception() is None:
            self.presence.hear()

    @staticmethod
    def _sees_screen() -> bool:
        """Whether this computer has a screen to share now, its owner's desktop joined first and left again when it shows none."""
        filled = person_desktop.join(os.environ)
        if not (seen := FrameGrabber.possible()):
            for name in filled:
                os.environ.pop(name, None)
        return seen

    async def _present(self, config: MachineConfig) -> None:
        """What the tray icon shows (`galaius.machine.presence`), written whenever it changed by the runner holding the
        presence lock; another (an older release still leaving) holds it until it exits, and this one waits for it."""
        while self._presence_lock is None:
            if (held := await asyncio.to_thread(self.presence.files.hold)) is None:
                await asyncio.sleep(self.presence_seconds)
            self._presence_lock = held
        # The page the last connection found, until this one asks (seconds when the server is away): the first look
        # replaces whatever the last process left, never shown as this one's.
        page = await asyncio.to_thread(lambda: self.presence.files.read().page)
        asked = asyncio.create_task(asyncio.to_thread(self._page, config))
        screen, looked, wait = False, float("-inf"), 1.0
        pc, runs, read_at, written, iconed = platform.node().split(".")[0], 0, float("-inf"), None, time.monotonic()
        try:
            while True:
                if asked is not None and asked.done():
                    if asked.exception() is None:
                        page = asked.result() or page
                    else:
                        logger.warning("this computer's page not read: %s", asked.exception())
                    asked = None
                if sys.platform != "win32" and time.monotonic() - iconed >= self.tray_seconds:
                    # An icon that ended (a crash) comes back; on Windows this process sits in a job barred from the
                    # taskbar, so its icon is started by the service only (`WindowsMachineService.run`).
                    iconed = time.monotonic()
                    await asyncio.to_thread(TrayLauncher.ensure)
                if not screen and time.monotonic() - looked >= wait:
                    # Started at sign-in, it is there before the desktop is: looked for again until found, less and less often.
                    screen, looked, wait = await asyncio.to_thread(self._sees_screen), time.monotonic(), min(wait * 2, self.tray_seconds)
                if time.monotonic() - read_at >= self.presence_runs_seconds:
                    runs, read_at = await asyncio.to_thread(self._live_runs, runs), time.monotonic()
                shown = self.presence.presence(runs=runs, update_waiting=self._quiet is not None and self._quiet.waiting(), screen=screen, pc=pc, page=page, version=__version__)
                if shown != written:
                    try:
                        await asyncio.to_thread(self.presence.files.write, shown)
                        written = shown
                    except OSError as error:  # the next look writes it
                        logger.warning("tray presence not written: %s", error)
                await asyncio.sleep(self.presence_seconds)
        finally:
            if asked is not None:
                asked.cancel()
            if written is not None and self.presence.link == "refused":  # said before the process ends: only a sign-in brings it back
                self.presence.files.write(written.model_copy(update={"link": "refused"}))

    @staticmethod
    def _page(config: MachineConfig) -> str:
        with httpx.Client(verify=server_tls(), timeout=10, headers={"User-Agent": USER_AGENT}) as http:
            return config.page(http)

    @staticmethod
    def _live_runs(before: int) -> int:
        """Agent runs alive on this computer now (every galaius run, from the web or an editor); `before` when unreadable."""
        try:
            return len(reg.running_runs())
        except (OSError, ValueError) as error:
            logger.warning("runs unreadable for the tray: %s", error)
            return before

    #: How long a heartbeat reuses the GPUs it listed: a GPU does not come and go within a minute, and every beat (3 s) started `nvidia-smi`
    #: (17 starts a minute from a 700 MB process, 2026-11-28).
    accelerators_seconds = 60.0
    _accelerated: tuple[float, list[dict[str, object]]] | None = None
    #: When the GPUs were last looked at, found or not.
    _accelerated_at: float | None = None

    def _accelerators(self) -> list[dict[str, object]] | None:
        """The GPUs the last look found (`_renew_looks`); None before the first: the beat then leaves them out and the server keeps
        what it holds."""
        return None if self._accelerated is None else [dict(item) for item in self._accelerated[1]]

    #: How long a heartbeat reuses the MCP servers it found (`galaius.mcp.found`: configs read, local addresses asked).
    members_seconds = 60.0
    _members: tuple[float, list[dict[str, object]]] | None = None
    #: When the MCP servers were last looked for, found or not.
    _members_at: float | None = None

    def _found_servers(self) -> list[dict[str, object]] | None:
        """The MCP servers the last look found on this PC, by name (`McpDeclaredServer`; `_renew_looks`); None before the first: the
        beat then leaves them out and the server keeps what it holds."""
        return None if self._members is None else [dict(server) for server in self._members[1]]

    #: Whether this computer's line was paid by the byte at the last look (`LINE`): its server then asks for no copy that can wait.
    _line_paid: bool | None = None

    #: The looks `_renew_looks` makes while it runs, on this runner's own thread (`_look_thread`): one at a time, never on the link's
    #: threads, which a beat or a try waits for.
    _looking: "asyncio.Future[None] | None" = None
    _look_thread: ThreadPoolExecutor | None = None

    def _look_beside_beats(self) -> None:
        """Renews what the beats say from slow looks (the GPUs, the MCP servers found here, whether a web run works: `busy`) beside
        the beats, never inside one: inside `_beat` on a loaded PC they held beats past `beat_within`, sent bare (2026-12-09: the MCP
        look alone took 2.05 s at load 9, once a minute). A beat says the last of each."""
        self._look_runs_working()
        if self._looking is None or self._looking.done():
            if self._look_thread is None:
                self._look_thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="galaius-beat-looks")
            self._looking = asyncio.get_running_loop().run_in_executor(self._look_thread, self._renew_looks)

    def _renew_looks(self) -> None:
        """The GPUs every `accelerators_seconds`, the MCP servers every `members_seconds`. A look that fails, whatever broke it (an
        unreadable /proc or config, a name the contract refuses, a tool gone), is logged and made again at its next turn; until then the
        beats say its last answer, or leave it out when there is none (the server keeps what it holds: never an empty list over it)."""
        now = time.monotonic()
        self._line_paid = LINE.metered
        if self._accelerated_at is None or now - self._accelerated_at >= self.accelerators_seconds:
            self._accelerated_at = now
            try:
                self._accelerated = now, inventory.accelerators()
            except Exception as error:  # noqa: BLE001 — a broken look never stops the beats
                logger.warning("looking for this PC's GPUs failed: %s", error)
        if self._members_at is None or now - self._members_at >= self.members_seconds:
            self._members_at = now
            try:
                self._members = now, [McpDeclaredServer(name=server.name).model_dump(mode="json") for server in found.found()]
            except Exception as error:  # noqa: BLE001 — a broken look never stops the beats
                logger.warning("looking for this PC's MCP servers failed: %s", error)

    def _beat(self, connected: MachineConfig) -> dict[str, object]:
        """What every heartbeat says (the hello leaves before it): this PC's runtimes, resources, its file roots and
        agent settings as its machine file says NOW (a change made here reaches the server with the
        next beat), whether work of its own is going on (`busy`), the build it runs (`build`: none
        from a source checkout), so its server knows which release each PC is on, and the console windows
        its service hid lately (`console_windows`, `galaius.host.console_watch`), whether its line is paid by the byte (`metered`) and the MCP servers found here (`mcp_servers`, by name)."""
        current = self._current_config(connected)
        build = BuildIdentity.installed()
        return {"build": build.model_dump(mode="json") if build is not None else None,
                "console_windows": [shown.model_dump(mode="json") for shown in ConsoleWatch.recent()[-5:]], "runtimes": inventory.runtimes(current), **({"accelerators": gpus} if (gpus := self._accelerators()) is not None else {}), "functions": inventory.functions(), "resources": inventory.resources(current.working_directory),
                "file_roots": current.reported_file_roots(), "agent_settings": current.agent_state(self._settings_detail, self._settings_refused).model_dump(mode="json"),
                "busy": self.busy(), **({"metered": self._line_paid} if self._line_paid is not None else {}), **({"mcp_servers": members} if (members := self._found_servers()) is not None else {})}

    async def _deliver_reports(self, config: MachineConfig) -> None:
        """Every `deliver_seconds`, the report its owner accepted on the PC's page goes up (`deliver`)."""
        while True:
            try:
                if await asyncio.to_thread(problems.drafts().deliver, config):
                    logger.info("error report sent: its owner accepted it on this computer's page")
                await asyncio.to_thread(error_events.install().deliver, config)
            except Exception:  # one failed look never stops the next
                logger.exception("delivering an error report failed")
            await asyncio.sleep(self.deliver_seconds)

    async def _send_files(self, config: MachineConfig) -> None:
        """Every `files_seconds`, what the server does not hold yet goes up: the news' files (`FilesUp.sweep`) and the copies of
        conversations cut half-way (`CopiesUp.sweep`), each on a thread of its own that never holds this service's exit: one on a slow line
        takes minutes, and the next start goes on with it."""
        copies = CopiesUp(transfers=WorkspaceTransfers(endpoint=config.endpoint, headers=config.authorization), machine=config.machine_id)
        sweeps: dict[str, Callable[[], object]] = {"files-up": lambda: FilesUp.sweep(config), "copies-up": copies.sweep}
        senders: dict[str, threading.Thread] = {}
        while True:
            for name, sweep in sweeps.items():
                if name not in senders or not senders[name].is_alive():
                    senders[name] = threading.Thread(target=self._swept, args=(name, sweep), name=name, daemon=True)
                    senders[name].start()
            await asyncio.sleep(self.files_seconds)

    @staticmethod
    def _swept(name: str, sweep: Callable[[], object]) -> None:
        try:
            sweep()
        except Exception:  # one failed look never stops the next
            logger.exception("%s: sending what the server does not hold failed", name)

    def slept(self, suspended_from: float) -> bool:
        """Whether this computer was suspended over `woke_after_seconds` since `SuspendClock` read `suspended_from`. Never a wait that
        merely ran long: a loop held up 10 s or more on a loaded PC was read as a sleep and dropped a live link (2026-12-07: 10 times
        in 2 h, the PC never asleep)."""
        return SuspendClock.seconds() - suspended_from > self.woke_after_seconds
