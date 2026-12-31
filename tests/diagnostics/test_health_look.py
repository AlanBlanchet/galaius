"""The doctor's areas run side by side: none may be the first to import `galaius_core`, whose parts import each other."""

import subprocess
import sys

PROBE = """
import sys
from galaius.diagnostics import health

def ready(*_):
    core = sys.modules.get("galaius_core")
    whole = core is not None and not getattr(core.__spec__, "_initializing", False)
    return health.Check(area="probe", findings=[] if whole else ["galaius_core not imported before the areas start"])

for name in ("link", "refused", "app", "units", "agents", "limits", "ci", "efficiency"):
    setattr(health, name, ready)
print(sorted({finding.said for finding in health.look().findings}))
"""


def test_the_shared_package_is_whole_before_the_areas_start():
    told = subprocess.run([sys.executable, "-c", PROBE], capture_output=True, text=True, timeout=60)
    assert told.stdout.strip() == "[]", told.stdout + told.stderr
