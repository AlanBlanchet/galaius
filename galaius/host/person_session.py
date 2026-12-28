"""What the person's session announces to the programs it starts (Linux: the session manager's environment). A background
service started at sign-in is there before the session is: a value it took at its own start (the desktop's address, the
key agent's) may be missing, or name what the session has since replaced. Asked again where the value is used, never kept."""

import subprocess
import sys
from collections.abc import Mapping

#: The variable naming the agent that holds the person's SSH keys.
KEY_AGENT = "SSH_AUTH_SOCK"
#: How long the session manager is given to answer.
ASK_SECONDS = 10.0


def announced() -> dict[str, str]:
    """Each variable the session announces now; none where no session manager answers (a server, Windows, macOS)."""
    if not sys.platform.startswith("linux"):
        return {}
    try:
        said = subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True, text=True, timeout=ASK_SECONDS).stdout
    except (OSError, subprocess.SubprocessError):
        return {}  # no session manager here
    return dict(line.split("=", 1) for line in said.splitlines() if "=" in line)


def key_agent(environment: Mapping[str, str]) -> dict[str, str]:
    """`environment` naming the key agent the session announces now, when it names one at all: an environment without
    a key agent is given none, and one whose session announces none keeps its own."""
    if not environment.get(KEY_AGENT) or not (now := announced().get(KEY_AGENT)):
        return dict(environment)
    return {**environment, KEY_AGENT: now}
