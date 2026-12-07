"""Read an explicitly selected repository configuration from any linked worktree."""

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess

from .dispatch import Refused
from .settings import project_settings


def board_action_enabled(project, role):
    """The shared board writer requires configured statuses. Explicit project writers retain their own contract."""
    program = project.get("scripts", {}).get(role)
    return bool(program and (program != "@process" or project.get("tracker", {}).get("statuses")))


def registered_program(binding, role):
    """Resolve a fixed installed role or a project-owned program in the trusted checkout."""
    value = binding["project"].get("scripts", {}).get(role)
    if not isinstance(value, str) or not value or Path(value).is_absolute() or ".." in Path(value).parts:
        raise Refused("invalid registered project program: " + role)
    if value == "@process":
        installed = {"planRecord": "plan_review.py", "startTask": "set-status.sh", "setStatus": "set-status.sh",
                     "openPr": "open-pr.sh", "state": "state.sh", "newIssue": "new-issue.sh", "editIssue": "edit-issue.sh"}
        return Path(__file__).resolve().parents[1] / "scripts" / installed[role]
    root = Path(binding["root"]).resolve(strict=True)
    relative = Path(value)
    program = (root / relative).resolve(strict=True)
    if relative.is_absolute() or not program.is_relative_to(root):
        raise Refused("registered project program escaped the verified checkout")
    return program


def broker_config(slug):
    project_id = hashlib.sha256(slug.encode()).hexdigest()
    return Path.home() / ".process" / "brokers" / (project_id + ".json")


def private_configuration(path):
    if path.is_symlink():
        raise Refused("broker configuration cannot be a symlink")
    observed = path.stat()
    if not stat.S_ISREG(observed.st_mode) or observed.st_uid!=os.getuid() or observed.st_mode&0o077:
        raise Refused("broker configuration must be an owner-private regular file")
    return json.loads(path.read_text())


def project_binding(cwd):
    p = subprocess.run(
        ["git", "-C", str(cwd), "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
    )
    if p.returncode:
        raise Refused("choose a registered project checkout")
    root = Path(p.stdout.strip()).resolve(strict=True)
    file = root / ".process/project.json"
    try:
        resolved = file.resolve(strict=True)
        if not resolved.is_relative_to(root):
            raise Refused("project config escaped worktree")
        data = json.loads(resolved.read_text())
        slug = data["repository"]["slug"]
        branch = data["repository"]["defaultBranch"]
    except (OSError, KeyError, ValueError, TypeError) as error:
        raise Refused("invalid project configuration") from error
    if not isinstance(slug, str) or not re.fullmatch(
        r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", slug
    ):
        raise Refused("invalid repository slug")
    if not isinstance(branch, str) or not branch or branch.startswith("-"):
        raise Refused("invalid default branch")
    from .contracts import project_values,project_targets
    project_values(data)
    project_targets(data)
    data = project_settings(data)
    return {"slug": slug, "root": str(root), "branch": branch, "project": data}
