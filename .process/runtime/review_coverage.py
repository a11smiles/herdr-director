"""Whether a PR is covered by the train's principal review: the one answer the validator's `principal_covers` gives.

A covered PR's passed security review stands for its head whatever the default branch is. Any other PR's pass counts only
on the default branch head it was made on. Whatever cannot be read here is not covered: the strict side."""
import json
import os
from pathlib import Path
import subprocess


def from_evidence(evidence):
    """The validator's verdict in a `--evidence` document; anything else is not covered."""
    return ((evidence or {}).get("risk") or {}).get("principalCovered") is True


def covered(binding, pr, head, *, run=subprocess.run):
    """Ask the kit's validator, for this PR at this head. An answer that cannot be had is not covered."""
    tool = Path(__file__).resolve().parents[1] / "scripts/pr-metadata"
    try:
        reply = run([tool, str(pr), "--notes-only", "--expected-head", head, "--evidence"], cwd=binding["root"],
                    env=dict(os.environ, PROCESS_PROJECT_ROOT=binding["root"]), stdin=subprocess.DEVNULL,
                    capture_output=True, text=True, timeout=180)
        found = json.loads(reply.stdout)
        return reply.returncode == 0 and found.get("head") == head and from_evidence(found)
    except (OSError, KeyError, TypeError, ValueError, AttributeError, subprocess.SubprocessError):
        return False
