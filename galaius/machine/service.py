"""What keeps `galaius machine connect` running on this computer after `galaius login`, one per
operating system (`MACHINE_SERVICE`), started, stopped and read by `galaius machine service`:

- Linux: a systemd user unit (`galaius-machine.service`), restarted on failure by systemd.
- Windows: a Scheduled Task of this user, started at their logon with their own rights (no
  administrator, no stored password: an interactive-token task) running `pythonw -m galaius
  machine service run` (no console window). Task Scheduler restarts a task only when it fails to
  START, so `run` itself restarts the connection after a crash, and holds every program it starts
  in a job that closes with it: stopping the task stops the scripts and agents it started.
- macOS: a launchd agent of this user (`~/Library/LaunchAgents/ai.galaius.machine.plist`), loaded
  at their login, restarted by launchd after a crash.
- Linux where systemd does not run (a container, WSL without systemd): a process of its own, out
  of the terminal's session, until the computer restarts (`DetachedMachineService`).
- Anywhere else: no background service, said as such; `galaius machine connect` in a terminal
  keeps it connected.

Each says its own last words (`last_words`): what `galaius login` shows, and sends to the
computer's page, when the service does not bring the computer online."""

import asyncio
import ctypes
import getpass
import logging
import os
import plistlib
import shutil
import subprocess
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import ClassVar
from xml.sax.saxutils import escape

from pydantic import BaseModel, ConfigDict

from galaius.diagnostics.error_reports import MachineErrorReports
from galaius.host.atomic_file import replace_held_open
from galaius.machine.connection.link.behind import LinkGone
from galaius.machine.connection.logs import JsonLines
from galaius.machine.connection.runner import MachineRunner
from galaius.host.processes import end_process_tree, end_processes_stopped, process_exited, process_group_options, process_started, processes_below
from galaius.host.private_files import WindowsPrivateFiles
from galaius.upgrade.quiet import UpgradeReady
from galaius.machine.tray.launch import TrayLauncher
from galaius.host.file_lock import FILE_LOCK
from galaius.host.paths import from_store
from galaius.host.windowless import windowless_process

if sys.platform == "win32":
    import pythoncom
    import pywintypes
    import win32api
    import win32con
    import win32job
    import win32security
    import win32com.client


class ServiceUnavailable(Exception):
    """This computer cannot keep the connection running in the background; the words say why."""


class MachineService(BaseModel):
    """The background service keeping the machine connection running, as this system has one: set
    up by `galaius login`, removed by `galaius logout`, read and controlled by `galaius machine
    service`; `run` is the restarting connection itself."""

    model_config = ConfigDict(frozen=True)
    #: A crash restarts the connection after this long.
    restart_seconds: ClassVar[float] = 10
    #: A stop waits this long for the connection to say it leaves and end by itself (`MachineRunner.ask_stop`), then ends it.
    leave_seconds: ClassVar[float] = 8

    @property
    def logs(self) -> str:
        """Where to read what it did, in this operating system's words."""
        return str(self.log_path())

    @staticmethod
    def executable() -> Path:
        """This install's own `galaius` (the service must run the same build as this CLI)."""
        beside = Path(sys.executable).with_name("galaius")
        found = beside if beside.is_file() else Path(shutil.which("galaius") or "")
        if not found.is_file():
            raise ServiceUnavailable("cannot find the galaius program to start at logon; install it with the line from your Galaius page")
        return found.absolute()

    def install(self) -> None:
        """Set up and started; ServiceUnavailable says why it could not."""
        raise NotImplementedError

    def remove(self) -> None:
        raise NotImplementedError

    def start(self) -> None:
        raise NotImplementedError

    def stop(self) -> None:
        raise NotImplementedError

    def running(self) -> bool:
        raise NotImplementedError

    def installed(self) -> bool:
        raise NotImplementedError

    def after_logout(self) -> bool:
        """Whether it keeps running once this person signs out of the desktop."""
        return False

    def stop_asked(self, since: float) -> bool:
        """Whether a stop was asked of the connection that started at `since` (epoch seconds) and that no signal reaches (Windows)."""
        return False

    def _wait_ended(self) -> bool:
        """True once it no longer runs, waiting up to `leave_seconds`."""
        deadline = time.monotonic() + self.leave_seconds
        while self.running():
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.2)
        return True

    def last_words(self, lines: int = 3) -> str:
        """The end of what it last wrote (its log), to say why it is not running or not connected
        (`lines` of it: 3 said in a terminal, more for an error report)."""
        return self._tail(self.log_path(), lines)

    def own_last_words(self) -> tuple[str, ...]:
        """What galaius itself last wrote in its log (`MachineErrorReports.own_lines`): an error report's lines."""
        return MachineErrorReports.own_lines(self.last_words(MachineErrorReports.LOG_LINES))

    @staticmethod
    def log_path() -> Path:
        """Where the service writes what it does when no service manager keeps its output."""
        return MachineRunner.default_config_path().parent / "machine-service.log"

    @staticmethod
    def _tail(path: Path, lines: int = 3) -> str:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        return "\n".join([line for line in text.splitlines() if line.strip()][-lines:])

    def run(self) -> None:
        """The connection in this process, restarted after a crash, until the server revokes this
        computer (then it returns and stays stopped) or the settings forbid it (PermissionError)."""
        printer = logging.StreamHandler(sys.stderr)
        printer.setFormatter(JsonLines())
        package = logging.getLogger("galaius")
        package.addHandler(printer)
        package.setLevel(logging.INFO)
        runner = MachineRunner()
        try:
            config = runner.load()
        except (OSError, ValueError) as error:
            raise ServiceUnavailable(f"cannot read this computer's machine settings ({error}); run  galaius login") from None
        runner.take_place(config)
        while True:
            try:
                asyncio.run(runner.connect(config))
                return
            except LinkGone as error:
                package.error("%s", error)
                raise SystemExit(1) from None
            except PermissionError as error:
                raise ServiceUnavailable(f"connection stopped: {error}") from None
            except UpgradeReady:
                raise
            except Exception as error:  # noqa: BLE001 - a crash restarts the connection, never the service
                package.exception("machine connection crashed: %s; restarting in %s s", error, self.restart_seconds)
                time.sleep(self.restart_seconds)


class SystemdMachineService(MachineService):
    """Linux: the systemd user unit, restarted by systemd itself (`Restart=on-failure`)."""

    name: ClassVar[str] = "galaius-machine.service"
    #: The link's own memory cap (`unit`).
    memory_max: ClassVar[str] = "4G"

    @property
    def path(self) -> Path:
        return MachineRunner.default_config_path().parent.parent / "systemd" / "user" / self.name

    @property
    def logs(self) -> str:
        return "journalctl --user -u galaius-machine"

    def unit(self) -> str:
        """Nothing the server sent goes in here: a unit line is a command line."""
        program = str(self.executable()).replace("%", "%%").replace("\\", "\\\\").replace('"', '\\"')
        return (
            "[Unit]\n"
            "Description=Galaius: this computer as a machine of your account\n"
            "After=network-online.target\nWants=network-online.target\n\n"
            "[Service]\n"
            f'ExecStart="{program}" machine connect\n'
            # A revoked computer exits 0 and stays stopped; a crash or lost network restarts it.
            f"Restart=on-failure\nRestartSec={self.restart_seconds:g}\n"
            # Beside the person's apps, never in a slice whose limits the agents fill: a slice's memory throttle (MemoryHigh) stalled this
            # process's loop 15-186 s and the server dropped the link 26 times in 2 h (2026-12-07, « it says this pc is offline »). Its own
            # hard cap instead (peak 2.3 GB that day); the default CPU weight of each of his apps.
            f"Slice=app.slice\nMemoryMax={self.memory_max}\n\n"
            "[Install]\nWantedBy=default.target\n"
        )

    def _systemctl(self, *arguments: str) -> subprocess.CompletedProcess:
        if shutil.which("systemctl") is None:
            raise ServiceUnavailable("this computer has no systemd: keep it connected with  galaius machine connect  in a terminal")
        done = subprocess.run(["systemctl", "--user", *arguments], capture_output=True, text=True, timeout=30)
        if done.returncode != 0 and arguments[0] not in {"is-active", "disable"}:
            raise ServiceUnavailable((done.stderr or done.stdout).strip() or f"systemctl --user {' '.join(arguments)} failed")
        return done

    def install(self) -> None:
        unit = self.unit()
        self._systemctl("--version")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(unit, encoding="utf-8")
        self._systemctl("daemon-reload")
        self._systemctl("enable", "--now", self.name)

    def refresh(self) -> bool:
        """An installed unit written by an earlier galaius (or by hand) becomes this one's, with no restart: systemd reads it at the next
        start of the service (an upgrade, a crash, a reboot). True when it was rewritten. A PC set up before 2026-12-08 kept its link under
        the agents' slice, whose limits stalled it, until someone reinstalled the service by hand: every PC now moves itself."""
        if not self.path.exists() or shutil.which("systemctl") is None:
            return False
        unit = self.unit()
        try:
            if self.path.read_text(encoding="utf-8") == unit:
                return False
            self.path.write_text(unit, encoding="utf-8")
        except OSError:
            return False
        self._systemctl("daemon-reload")
        return True

    def remove(self) -> None:
        if shutil.which("systemctl") is not None and self.path.exists():
            self._systemctl("disable", "--now", self.name)
        self.path.unlink(missing_ok=True)
        if shutil.which("systemctl") is not None:
            self._systemctl("daemon-reload")

    def start(self) -> None:
        self._systemctl("start", self.name)

    def stop(self) -> None:
        self._systemctl("stop", self.name)

    def running(self) -> bool:
        return self._systemctl("is-active", "--quiet", self.name).returncode == 0

    def installed(self) -> bool:
        return self.path.exists()

    def last_words(self, lines: int = 3) -> str:
        done = subprocess.run(["journalctl", "--user", "-u", self.name, "-n", str(lines), "-o", "cat", "--no-pager"], capture_output=True, text=True, timeout=15) if shutil.which("journalctl") else None
        return done.stdout.strip() if done is not None and done.returncode == 0 else ""

    def after_logout(self) -> bool:
        """Lingering keeps it running after sign-out; some systems refuse."""
        if shutil.which("loginctl") is None:
            return False
        return subprocess.run(["loginctl", "enable-linger", getpass.getuser()], capture_output=True, text=True, timeout=30).returncode == 0


class WindowsMachineService(MachineService):
    """Windows: a Scheduled Task of this user, at their logon, through the Task Scheduler's own API.
    Its programs (the runner, the scripts and agents it starts) are held in a job barred from the
    desktop's shared state: no clipboard, no other program's windows, no desktop switching, no
    display or system settings (the task runs inside the signed-in session, unlike a Linux unit)."""

    #: What the job's programs may not touch (JOB_OBJECT_UILIMIT_*): other programs' windows
    #: (HANDLES), the clipboard, global atoms, desktops, display / system settings, sign-out.
    ui_limits: ClassVar[tuple[str, ...]] = ("HANDLES", "READCLIPBOARD", "WRITECLIPBOARD", "GLOBALATOMS", "DESKTOP", "DISPLAYSETTINGS", "SYSTEMPARAMETERS", "EXITWINDOWS")
    #: Task Scheduler's TASK_STATE values this reads (running, ready to start, switched off).
    states: ClassVar[dict[int, str]] = {1: "disabled", 3: "ready", 4: "running"}
    #: The task starts again this often while its user is signed in (`IgnoreNew` leaves a running one alone): a link that
    #: ended after logon (a crash its supervisor gave up on, a killed process) comes back with its icon, instead of staying
    #: offline until the next logon (owner 2026-10-23 « should be online because I turned it on, but it's not »).
    again: ClassVar[str] = "PT5M"

    @property
    def task(self) -> str:
        """Task names are shared by every user of the computer: this user's SID keeps theirs apart."""
        return f"Galaius machine {win32security.ConvertSidToStringSid(WindowsPrivateFiles.user())}"

    @staticmethod
    def executable() -> Path:
        """`pythonw.exe` of this install's own environment: the same build as this CLI, no console window."""
        found = Path(sys.executable).with_name("pythonw.exe")
        if not found.is_file():
            raise ServiceUnavailable(f"{found} is missing: reinstall galaius with the line from your Galaius page")
        return found.absolute()

    @staticmethod
    def user() -> str:
        """DOMAIN\\name of this user: the task starts at THEIR logon only (an any-user trigger needs an administrator)."""
        return win32api.GetUserNameEx(win32con.NameSamCompatible)

    def definition(self) -> str:
        """The task, as Task Scheduler's XML: nothing the server sent goes in here."""
        user, program = escape(self.user()), escape(str(self.executable()))
        return (
            '<?xml version="1.0" encoding="UTF-16"?>\n'
            '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\n'
            "  <RegistrationInfo><Description>Galaius: this computer as a machine of your account</Description></RegistrationInfo>\n"
            f"  <Triggers><LogonTrigger><Enabled>true</Enabled><UserId>{user}</UserId></LogonTrigger>"
            f"<TimeTrigger><Repetition><Interval>{self.again}</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition>"
            f"<StartBoundary>{datetime.now().replace(microsecond=0).isoformat()}</StartBoundary><Enabled>true</Enabled></TimeTrigger></Triggers>\n"
            f'  <Principals><Principal id="Author"><UserId>{user}</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>\n'
            "  <Settings>\n"
            "    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>\n"
            "    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>\n"
            "    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>\n"
            "    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>\n"
            "    <StartWhenAvailable>true</StartWhenAvailable>\n"
            "    <RestartOnFailure><Interval>PT1M</Interval><Count>3</Count></RestartOnFailure>\n"
            "    <IdleSettings><StopOnIdleEnd>false</StopOnIdleEnd><RestartOnIdle>false</RestartOnIdle></IdleSettings>\n"
            "  </Settings>\n"
            f'  <Actions Context="Author"><Exec><Command>{program}</Command><Arguments>-m galaius machine service run</Arguments></Exec></Actions>\n'
            "</Task>\n"
        )

    @staticmethod
    def _folder():
        pythoncom.CoInitialize()
        scheduler = win32com.client.Dispatch("Schedule.Service")
        scheduler.Connect()
        return scheduler.GetFolder("\\")

    def _task(self):
        try:
            return self._folder().GetTask(self.task)
        except pywintypes.com_error:
            return None

    def install(self) -> None:
        try:
            # TASK_CREATE_OR_UPDATE = 6, TASK_LOGON_INTERACTIVE_TOKEN = 3: this user's own rights, no password kept.
            self._folder().RegisterTask(self.task, self.definition(), 6, None, None, 3)
        except pywintypes.com_error as error:
            raise ServiceUnavailable(f"Windows refused to register the logon task ({error.excepinfo[2] if error.excepinfo else error})") from None
        self.start()

    def refresh(self) -> bool:
        """A task registered by an earlier galaius (no `again` trigger) becomes this one's; the running link is left running.
        True when it was registered again."""
        task = self._task()
        if task is None or f"<Interval>{self.again}</Interval>" in task.Xml:
            return False
        self._folder().RegisterTask(self.task, self.definition(), 6, None, None, 3)
        return True

    @staticmethod
    def stopped_path() -> Path:
        """Written by a stop asked on purpose (`stop`, the tray's), removed by `start`: the `again` trigger leaves the link
        stopped until then, or until this computer restarts."""
        return MachineService.log_path().with_name("machine-service.stopped")

    def stop_asked(self, since: float) -> bool:
        try:
            return self.stopped_path().stat().st_mtime >= since
        except OSError:
            return False

    def stopped_on_purpose(self) -> bool:
        kernel = ctypes.WinDLL("kernel32")
        kernel.GetTickCount64.restype = ctypes.c_ulonglong
        booted = time.time() - kernel.GetTickCount64() / 1000
        try:
            return self.stopped_path().stat().st_mtime > booted
        except OSError:
            return False

    def remove(self) -> None:
        if self._task() is None:
            return
        self.stop()
        self._folder().DeleteTask(self.task, 0)

    def start(self) -> None:
        task = self._task()
        if task is None:
            raise ServiceUnavailable("this computer is not connected: run  galaius login")
        self.stopped_path().unlink(missing_ok=True)
        if self.running():
            return
        task.Run(None)

    def stop(self) -> None:
        task = self._task()
        path = self.stopped_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("stopped on purpose: galaius machine service start, or a restart of this computer, connects it again\n", encoding="utf-8")
        if task is not None and not self._wait_ended():  # the connection reads that file, says it leaves and ends by itself
            task.Stop(0)

    def running(self) -> bool:
        task = self._task()
        return task is not None and self.states.get(task.State) == "running"

    def installed(self) -> bool:
        return self._task() is not None

    def last_words(self, lines: int = 3) -> str:
        task = self._task()
        result = f"Task Scheduler: last result 0x{task.LastTaskResult & 0xFFFFFFFF:x}" if task is not None else "Task Scheduler: no task"
        return "\n".join(filter(None, (result, super().last_words(lines))))

    def run(self) -> None:
        """What the task starts: its output in `log_path` first (no console window: an early
        failure must still be readable), its programs held in a job that ends them when it exits,
        then the restarting connection."""
        if windowless_process():  # pythonw, or a worker in a hidden console: its output is seen only in the log
            path = self.log_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() and path.stat().st_size > 5 << 20:
                replace_held_open(path, path.with_suffix(".log.1"))
            sys.stdout = sys.stderr = open(path, "a", encoding="utf-8", buffering=1)  # noqa: SIM115 - lives as long as the process
        try:
            TrayLauncher.ensure()  # before the job: a program in it may not reach the taskbar (`ui_limits`: HANDLES)
            if self.stopped_on_purpose():
                return
            self.held_children()
            super().run()
        except UpgradeReady:
            raise  # leaving for the newer runtime: the CLI exits EXIT_UPGRADE, its supervisor starts it
        except BaseException:
            traceback.print_exc()
            raise

    @staticmethod
    def held_children() -> int:
        """A job holding this process: every program it starts ends with it (stopping the task
        stops them). Its handle is detached, so Windows closes it only once this process has exited
        with its own code. Closed earlier, the job kills this process too, with exit code 0: a worker
        leaving for an upgrade (`EXIT_UPGRADE`) or crashing then reads to its supervisor as stopped on
        purpose, and the whole service ends (Windows PCs offline after every release, 2026-11-04 to 11-08)."""
        job = win32job.CreateJobObject(None, "")
        limits = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, limits)
        restrictions = 0
        for limit in WindowsMachineService.ui_limits:
            restrictions |= getattr(win32job, f"JOB_OBJECT_UILIMIT_{limit}")
        win32job.SetInformationJobObject(job, win32job.JobObjectBasicUIRestrictions, {"UIRestrictionsClass": restrictions})
        win32job.AssignProcessToJobObject(job, win32api.GetCurrentProcess())
        return job.Detach()


class LaunchdMachineService(MachineService):
    """macOS: a launchd agent of this user, loaded at their login (`RunAtLoad`), restarted by
    launchd when the connection crashes (`KeepAlive` unless it exits cleanly, as a revoked computer
    does); its output in `log_path`."""

    label: ClassVar[str] = "ai.galaius.machine"

    @property
    def path(self) -> Path:
        return Path.home() / "Library" / "LaunchAgents" / f"{self.label}.plist"

    @property
    def domain(self) -> str:
        return f"gui/{os.getuid()}"

    def definition(self) -> bytes:
        """The agent, as launchd's property list: nothing the server sent goes in here."""
        log = str(self.log_path())
        return plistlib.dumps({
            "Label": self.label, "ProgramArguments": [str(self.executable()), "machine", "connect"],
            "RunAtLoad": True, "KeepAlive": {"SuccessfulExit": False}, "ThrottleInterval": int(self.restart_seconds),
            "ProcessType": "Background", "StandardOutPath": log, "StandardErrorPath": log,
        })

    def _launchctl(self, *arguments: str, tolerated: bool = False) -> subprocess.CompletedProcess:
        done = subprocess.run(["launchctl", *arguments], capture_output=True, text=True, timeout=30)
        if done.returncode != 0 and not tolerated:
            raise ServiceUnavailable((done.stderr or done.stdout).strip() or f"launchctl {' '.join(arguments)} failed")
        return done

    def install(self) -> None:
        definition = self.definition()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.log_path().parent.mkdir(parents=True, exist_ok=True)
        self._launchctl("bootout", f"{self.domain}/{self.label}", tolerated=True)
        self.path.write_bytes(definition)
        self._launchctl("bootstrap", self.domain, str(self.path))

    def remove(self) -> None:
        self._launchctl("bootout", f"{self.domain}/{self.label}", tolerated=True)
        self.path.unlink(missing_ok=True)

    def start(self) -> None:
        if not self.installed():
            raise ServiceUnavailable("this computer is not connected: run  galaius login")
        if self._launchctl("print", f"{self.domain}/{self.label}", tolerated=True).returncode != 0:
            self._launchctl("bootstrap", self.domain, str(self.path))
        self._launchctl("kickstart", f"{self.domain}/{self.label}")

    def stop(self) -> None:
        """Unloaded until the next login or `start` (launchd would restart a killed one)."""
        self._launchctl("bootout", f"{self.domain}/{self.label}", tolerated=True)

    def running(self) -> bool:
        done = self._launchctl("print", f"{self.domain}/{self.label}", tolerated=True)
        return done.returncode == 0 and "state = running" in done.stdout

    def installed(self) -> bool:
        return self.path.exists()


class TerminalMachineService(MachineService):
    """No background service on this system: the connection runs in a terminal."""

    @property
    def logs(self) -> str:
        return "the terminal running  galaius machine connect"

    def install(self) -> None:
        raise ServiceUnavailable(f"{sys.platform} has no Galaius background service: keep it connected with  galaius machine connect  in a terminal")

    def remove(self) -> None:
        return None

    def start(self) -> None:
        self.install()

    def stop(self) -> None:
        self.install()

    def running(self) -> bool:
        return False

    def installed(self) -> bool:
        return False


class DetachedMachineService(MachineService):
    """Linux where systemd does not run: `machine service run` (which restarts the connection after
    a crash) as a process of its own session, its output in `log_path`, its id in `pid_path`. Nothing
    starts it again after the computer restarts: the install line, run again, does."""

    command: ClassVar[tuple[str, ...]] = ("machine", "service", "run")

    @staticmethod
    def systemd_runs() -> bool:
        """Whether systemd manages this computer (`sd_booted`: its runtime folder exists)."""
        return Path("/run/systemd/system").is_dir()

    @classmethod
    def pid_path(cls) -> Path:
        return cls.log_path().with_name("machine-service.pid")

    #: How long `stop` waits for the process group to end before forgetting it.
    stop_seconds: ClassVar[float] = 10

    def _pid(self) -> int | None:
        """The recorded process, while it is still the one started (`process_started`: an id is
        reused) and has not exited (`process_exited`: a zombie no PID 1 collects)."""
        try:
            pid, started = (int(part) for part in self.pid_path().read_text(encoding="utf-8").split())
        except (OSError, ValueError):
            return None
        return pid if process_started(pid) == started and not process_exited(pid) else None

    def install(self) -> None:
        self.start()

    def start(self) -> None:
        if self._pid() is not None:
            return
        log = self.log_path()
        log.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with os.fdopen(os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "ab") as output:
            child = subprocess.Popen([str(self.executable()), *self.command], stdin=subprocess.DEVNULL, stdout=output, stderr=output,
                                     close_fds=True, **process_group_options())
        self.pid_path().write_text(f"{child.pid} {process_started(child.pid)}", encoding="utf-8")

    def stop(self) -> None:
        """Ends it with every program its connection started (its own session's process group), as
        systemd and the Windows job do, then forgets it once gone: a restart never runs two."""
        if (pid := self._pid()) is not None:
            end_process_tree(pid)
            deadline = time.monotonic() + self.stop_seconds
            while self._pid() is not None and time.monotonic() < deadline:
                time.sleep(0.1)
        self.pid_path().unlink(missing_ok=True)

    def remove(self) -> None:
        self.stop()

    def running(self) -> bool:
        return self._pid() is not None

    def installed(self) -> bool:
        return self.pid_path().exists()

    def after_logout(self) -> bool:
        return True  # its own session: signing out leaves it running, a restart stops it


class StoreMachineService(DetachedMachineService, WindowsMachineService):
    """Windows, Galaius from the Microsoft Store: Windows starts no program of the package by its path from outside it (a
    Task Scheduler task got 0x80070005), so the package's own startup task starts the connection at sign-in (its manifest's
    `galaius-service.exe`) and galaius starts it at once from inside the package, a process of its own as
    `DetachedMachineService` keeps one; `run` and the stop on purpose are Windows'."""

    command: ClassVar[tuple[str, ...]] = ("-m", "galaius", "machine", "service", "run")

    def start(self) -> None:
        self.stopped_path().unlink(missing_ok=True)
        DetachedMachineService.start(self)

    def stop(self) -> None:
        """The connection reads the stopped file, says it leaves and ends with code 0 (its supervisor and the startup task's launcher
        then end too); one still running after `leave_seconds` is ended so, then every process it had started (taken before: once it
        ends they have no parent to find them by), whoever started it."""
        pid = self._pid()
        tree = {pid: process_started(pid), **processes_below(pid)} if pid is not None else {}
        path = self.stopped_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("stopped on purpose: galaius machine service start, or a restart of this computer, connects it again\n", encoding="utf-8")
        if tree:
            self._wait_ended()
            end_processes_stopped(tree)
        self.pid_path().unlink(missing_ok=True)

    @classmethod
    def lock_path(cls) -> Path:
        return cls.pid_path().with_name("machine-service.lock")

    def running(self) -> bool:
        """The connection holds `lock_path` whoever started it (the startup task records no pid here), or `start` has just
        started it and it has not taken the lock yet."""
        try:
            descriptor = os.open(self.lock_path(), os.O_RDWR)
        except OSError:
            return self._pid() is not None
        try:
            if not FILE_LOCK.try_acquire(descriptor):
                return True
            FILE_LOCK.release(descriptor)
        finally:
            os.close(descriptor)
        return self._pid() is not None

    def installed(self) -> bool:
        """Set up once this computer is signed in: the startup task comes with the package."""
        return MachineRunner.default_config_path().exists()

    def run(self) -> None:
        """Started by the startup task or by `start`, one at a time: the connection that runs holds `machine-service.lock`
        (whatever process tree started it: a supervisor and its worker are one); a second one says so in the log and ends."""
        lock = self.lock_path()
        lock.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)  # held open, so locked, as long as this process lives
        taken = FILE_LOCK.try_acquire(descriptor)
        if not taken:
            time.sleep(1)  # `running` takes and lets go of it at once
            taken = FILE_LOCK.try_acquire(descriptor)
        if not taken:
            with self.log_path().open("a", encoding="utf-8") as log:
                log.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} another connection of this computer already runs (pid {self._pid()}): this one ends\n")
            return
        if self._pid() is None:
            self.pid_path().write_text(f"{os.getpid()} {process_started(os.getpid())}", encoding="utf-8")
        WindowsMachineService.run(self)

    def refresh(self) -> bool:
        return False

    def last_words(self, lines: int = 3) -> str:
        return MachineService.last_words(self, lines)


MACHINE_SERVICE: MachineService = (
    (StoreMachineService() if from_store() else WindowsMachineService()) if sys.platform == "win32"
    else (SystemdMachineService() if DetachedMachineService.systemd_runs() else DetachedMachineService()) if sys.platform.startswith("linux")
    else LaunchdMachineService() if sys.platform == "darwin" else TerminalMachineService())
