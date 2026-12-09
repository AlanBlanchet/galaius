"""The MCP server every agent's CLI waits on before its first turn must not pay for litellm at boot."""

import os
import subprocess
import sys

#: The probe records the import chain that first loads litellm, so a failure names the module that pulled it in.
PROBE = """
import sys, traceback
class Watch:
    said = ""
    def find_spec(self, name, path=None, target=None):
        if name == "litellm.main" and not Watch.said:
            Watch.said = "".join(line for line in traceback.format_stack() if "<frozen" not in line)
        return None
sys.meta_path.insert(0, Watch())
import galaius.cli.commands.mcp, galaius.server
print('litellm.main' in sys.modules, 'openai.types' in sys.modules)
print(Watch.said, file=sys.stderr)
"""


def test_mcp_server_import_leaves_litellm_unloaded() -> None:
    """Offline (every fetch refused at a dead proxy): a live source that fails at boot falls back to litellm's map."""
    dead = "http://127.0.0.1:9"
    offline = os.environ | {"HTTPS_PROXY": dead, "HTTP_PROXY": dead, "ALL_PROXY": dead, "NO_PROXY": ""}
    done = subprocess.run([sys.executable, "-c", PROBE], capture_output=True, text=True, timeout=120, check=True, env=offline)
    assert done.stdout.split() == ["False", "False"], f"litellm loaded at boot, first by:\n{done.stderr[-6000:]}"
