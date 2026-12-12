"""Thin wrapper at the old path (#1832): runs the script moved to .process/scripts/heavy_lane.py in this file's namespace,
with this project's logic (FORCED_SCRIPT, loaded by the script only after the settings are checked) and this folder
among the ones that must be write-protected (EXTRA_PROTECTED), so what loads this file (the check runner, the tests)
and what runs it (heavy-lane.sh) keep working until the integration PR (#1774) points them at the new path. The script
serves what the project logic defines (DOTNET, pinned, environment, check_dotnet) and LOCK_DIR from its __getattr__.
See the moved script's docstring for everything else."""
import os

KIT = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))), ".process")
FORCED_SCRIPT = "project/heavy_lane.py"
EXTRA_PROTECTED = ["./.claude/scripts"]
with open(os.path.join(KIT, "scripts", "heavy_lane.py"), "rb") as _file:
    exec(compile(_file.read(), os.path.join(KIT, "scripts", "heavy_lane.py"), "exec"), globals())
NO_BYTECODE = "pycache_prefix=/nonexistent/multipli-no-bytecode"  # the string run-checks.sh and heavy-lane.sh carry
