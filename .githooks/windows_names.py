"""A name of `os`, `signal` or `socket` that Windows does not have, read where Windows can reach it: an AttributeError there, where the caller
waits for an OSError or for nothing at all. `os.O_CLOEXEC` in one look at /proc turned 94 tests of GitHub's Windows run red, twice, after every
test had passed here (2026-12-31). Read from the source alone, in a second, before any test runs.

    windows_names.py [FILE...]   (default: every module of galaius; exit 1 and one line per name)

A name is guarded by the code around it: under an `if` / `and` / `or` that asks the system (`sys.platform`, `hasattr`, ...), after one that leaves
the function, or in a `try` that takes AttributeError. One Windows never reaches for another reason is in `REACHED`, with that reason."""

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MISSING = {
    "os": """O_CLOEXEC O_NOFOLLOW O_DIRECTORY O_PATH O_NONBLOCK O_NDELAY O_NOCTTY O_SYNC O_DSYNC O_RSYNC O_ASYNC O_NOATIME O_TMPFILE O_DIRECT O_ACCMODE
        getuid geteuid getgid getegid getresuid getresgid getgroups getgrouplist getpgid getpgrp getsid setuid seteuid setgid setegid setgroups setpgid
        setpgrp setsid initgroups killpg fork forkpty openpty login_tty posix_spawn posix_spawnp wait wait3 wait4 waitid WNOHANG WUNTRACED WCONTINUED
        WNOWAIT WIFEXITED WIFSIGNALED WIFSTOPPED WEXITSTATUS WTERMSIG WSTOPSIG P_ALL P_PID P_PIDFD chown fchown lchown chroot fchdir mkfifo mknod pread
        preadv pwrite pwritev readv writev sendfile copy_file_range splice lockf F_LOCK F_ULOCK F_TLOCK fdatasync sync posix_fadvise posix_fallocate
        sched_getaffinity sched_setaffinity sched_setscheduler sched_getscheduler sched_yield nice getpriority setpriority uname getloadavg sysconf confstr
        pathconf fpathconf statvfs fstatvfs ttyname ctermid tcgetpgrp tcsetpgrp eventfd memfd_create pidfd_open getxattr setxattr listxattr removexattr
        getrandom setns unshare""",
    "signal": """SIGKILL SIGHUP SIGSTOP SIGTSTP SIGCONT SIGUSR1 SIGUSR2 SIGQUIT SIGCHLD SIGALRM SIGPIPE SIGWINCH SIGTTIN SIGTTOU SIGTRAP SIGBUS SIGXCPU alarm
        setitimer getitimer pause pthread_sigmask pthread_kill sigwait sigwaitinfo sigtimedwait sigpending siginterrupt SIG_BLOCK SIG_UNBLOCK SIG_SETMASK""",
    "socket": """AF_UNIX AF_NETLINK AF_VSOCK AF_PACKET SO_PEERCRED SO_REUSEPORT SCM_RIGHTS SCM_CREDENTIALS CMSG_LEN CMSG_SPACE MSG_NOSIGNAL MSG_DONTWAIT
        MSG_CMSG_CLOEXEC SOCK_CLOEXEC SOCK_NONBLOCK send_fds recv_fds""",
}
NAMES = {f"{module}.{name}" for module, names in MISSING.items() for name in names.split()}
WORTH_READING = re.compile(r"\b(?:" + "|".join(sorted({name.split(".")[1] for name in NAMES})) + r")\b")
ASKS = ("sys.platform", "os.name", "platform.system", "hasattr", "getattr")
#: (module, names) -> why Windows never reads them there, though the lines around them do not say it.
REACHED = {
    ("agents/limits/ceiling.py", "os.getuid"): "after `import pwd`, which fails there and returns",
    ("browser/handover.py", "os.getuid"): "a browser handed over a socket: `socket` is None there",
    ("browser/manager.py", "os.geteuid"): "`userns_refused`, asked by `sandbox_route` on Linux alone",
    ("cli/preloaded.py", "os.fork os.getuid os.getpriority os.setpriority os.sched_getaffinity os.sched_setaffinity signal.SIGCHLD socket.AF_UNIX "
                         "socket.SCM_RIGHTS socket.CMSG_SPACE"): "the preloaded program: `socket_path` is None off Linux",
    ("host/pinned_directory.py", "os.O_NOFOLLOW"): "the POSIX folder held by its descriptor",
    ("host/private_files.py", "os.getuid"): "`PosixPrivateFiles`; Windows takes `WindowsPrivateFiles`",
    ("host/processes.py", "os.sysconf"): "after /proc/self/statm is read; `keep` returns off Linux",
    ("host/processes.py", "os.fork os.setsid"): "after `possible`, Linux alone",
    ("host/processes.py", "os.killpg"): "`_signal_group`: Windows ends the tree with taskkill",
    ("host/processes.py", "os.getuid"): "systemd's own answers: no `systemctl`, no unit there",
    ("isolation/fence.py", "os.getuid os.getgid os.O_PATH os.O_CLOEXEC socket.AF_UNIX"): "the fence, Linux alone",
    ("machine/peer/broker.py", "os.getuid"): "`available` on Linux and macOS alone",
    ("machine/programs.py", "os.openpty"): "POSIX only: `AgentPrograms.install` refuses a sign-in drawn on a terminal where the system has none (`TERMINALS`)",
    ("machine/service.py", "os.getuid"): "macOS' launchd service",
    ("mcp/found.py", "os.getuid"): "per line of /proc/net/tcp",
    ("mcp/registry.py", "os.sysconf"): "after /proc/<pid>/stat is read",
    ("mcp_relay.py", "os.getuid socket.AF_UNIX"): "the shared relay, turned off there",
    ("server/shared.py", "os.sysconf"): "after /proc/self/statm is read",
}


def unguarded(source: str) -> list[tuple[int, str]]:
    """(line, name) of each name of `NAMES` that `source` reads with nothing around it asking the system."""
    tree, found = ast.parse(source), []
    modules = {alias.asname or alias.name: alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names if alias.name in MISSING}

    def asks(test: ast.AST) -> bool:
        said = ast.unparse(test)
        return any(word in said for word in ASKS)

    def block(body: list[ast.stmt], guarded: bool) -> None:
        for statement in body:
            walk(statement, guarded)
            leaves = isinstance(statement, ast.If) and isinstance(statement.body[-1], ast.Return | ast.Raise | ast.Continue | ast.Break)
            guarded = guarded or (leaves or isinstance(statement, ast.Assert)) and asks(statement.test)

    def walk(node: ast.AST, guarded: bool) -> None:
        if isinstance(node, ast.ImportFrom):
            found.extend((node.lineno, f"{node.module}.{alias.name}") for alias in node.names if not guarded and f"{node.module}.{alias.name}" in NAMES)
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and not guarded and (name := f"{modules.get(node.value.id)}.{node.attr}") in NAMES:
            found.append((node.lineno, name))
        if isinstance(node, ast.BoolOp):
            for value in node.values:
                walk(value, guarded)
                guarded = guarded or asks(value)
            return
        caught = isinstance(node, ast.Try) and any(handler.type is None or "AttributeError" in ast.unparse(handler.type) for handler in node.handlers)
        inside = guarded or isinstance(node, ast.If | ast.IfExp | ast.While) and asks(node.test)
        for field, value in ast.iter_fields(node):
            within = guarded or caught if field == "body" else inside
            if isinstance(value, list) and value and isinstance(value[0], ast.stmt):
                block(value, within or inside)
            else:
                for child in value if isinstance(value, list) else [value]:
                    if isinstance(child, ast.AST):
                        walk(child, within or inside)

    block(tree.body, False)
    return sorted(set(found))


def offenders(files: list[Path]) -> tuple[list[str], set[tuple[str, str]]]:
    """One line per name Windows would fail on, and the entries of `REACHED` that held one back."""
    said, used = [], set()
    for path in files:
        source = path.read_text(encoding="utf-8")
        if not WORTH_READING.search(source):
            continue
        module = path.resolve().relative_to(ROOT / "galaius").as_posix()
        for line, name in unguarded(source):
            entry = next((entry for entry in REACHED if entry[0] == module and name in entry[1].split()), None)
            if entry is not None:
                used.add(entry)
            else:
                said.append(f"galaius/{module}:{line}: {name} is not on Windows: ask `sys.platform` or `hasattr` first, or do without it")
    return said, used


if __name__ == "__main__":
    given = [Path(name) for name in sys.argv[1:]]
    lines, _ = offenders([path for path in given if path.is_file()] if given else sorted((ROOT / "galaius").rglob("*.py")))
    print("\n".join(lines), end="\n" if lines else "")
    sys.exit(bool(lines))
