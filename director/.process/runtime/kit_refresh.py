"""Replace a seated lead whose kit is older than the installed release.

A worker reads the kit copy it was launched with: the copy is bound into its container, and a container does not
reliably see files changed under a bound folder afterwards. A lead that outlives an install would therefore be
told to run commands its kit does not have. At its next idle point, with no turn of its own out, such a lead is
settled as interrupted, its terminal is closed, and the team service seats a replacement on the current kit. The
Task and its owed step are untouched. A worker with a turn out is never replaced: it ends with its turn.
"""
import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path

# What a lead reads or runs from its kit. A release that changes none of these replaces nobody.
SURFACE = ("bin/process-director", "roles/", "guide/", "workflows/", "skills/", "templates/", "definitions/")
SETTLE = 60


def manifest(root):
    """The release manifest of a kit folder as (digest, files), or None when it has none (a development checkout)."""
    try:
        raw = (Path(root) / "release-manifest.json").read_bytes()
        return hashlib.sha256(raw).hexdigest(), json.loads(raw)["files"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def changed_surface(old, new):
    """The files a lead uses that differ between two release manifests, sorted."""
    names = {name for name in set(old) | set(new) if name.startswith(SURFACE)}
    return sorted(name for name in names if (old.get(name) or {}).get("sha256") != (new.get(name) or {}).get("sha256"))


def stale(area, release=None):
    """(kit digest, release digest, changed files) when this worker's kit copy lacks something the installed
    release gives a lead, else None."""
    held = manifest(Path(area) / "worker-kit")
    current = manifest(release or Path(__file__).resolve().parents[1])
    if not held or not current or held[0] == current[0]:
        return None
    changed = changed_surface(held[1], current[1])
    return (held[0], current[0], changed) if changed else None


def turn_out(state, lead):
    """Whether anything of this lead's Task is still out: a worker's turn, or a stage the lead performs itself.

    A turn whose handoff the process keeps refusing is not out: it waits on the lead's own decision, and a lead
    that cannot run the command for that decision is exactly the one to replace."""
    return any(row.get("issue") == lead["issue"] and row.get("epoch") == state.get("epoch") and row.get("id") != lead["id"]
               and row.get("status") in ("reserved", "launched", "acknowledged") and row.get("stage") != "backlog-filing"
               and not row.get("receiptRefusal")
               for row in state.get("actions", {}).values())


def replace_stale_lead(channel, area, state, lead, *, clock=time.time, observe=None, waiting=None, close=None, release=None,
                       out=None):
    """Settle an idle lead on an old kit as interrupted, so the team service seats its replacement. True when done."""
    from .idle_worker import idle_since
    from .journal import Conflict
    if not channel.enabled() or lead.get("status") != "acknowledged" or turn_out(state, lead):
        return False
    found = stale(area, release)
    if not found:
        return False
    if waiting is None:
        from .issue_team import unanswered_request as waiting
    if waiting(area):
        return False
    if observe is None:
        from .herdr import launch_info as observe
    from .herdr import worker_launch_parent
    since = idle_since(lead, observe(lead["id"], worker_launch_parent(state, lead["id"]), channel.cfg["worktree"]))
    now = int(clock())
    if since is None or now - since < SETTLE:
        return False
    tip, live = channel.store.read()
    current = live["actions"].get(lead["id"], {})
    if (live["epoch"] != state["epoch"] or live.get("owner") != state.get("owner") or current.get("status") != "acknowledged"
            or live.get("issueTeams", {}).get(str(lead["issue"])) != lead["id"] or turn_out(live, lead)):
        return False
    held, installed, changed = found
    current.update(status="settled", disposition="interrupted", settledAt=now,
                   kitReplaced=dict(kit=held, release=installed, changed=changed[:20], at=now))
    try:
        channel.store.append(tip, live)
    except Conflict:
        return False
    (out or (lambda text: print(text, file=sys.stderr, flush=True)))(
        f"Lead {lead['id'][:12]} of #{lead['issue']} replaced at its idle point: its kit {held[:12]} is older than release "
        f"{installed[:12]} ({len(changed)} lead files changed, {', '.join(changed[:3])}); a new lead is seated on the current kit")
    try:
        if close is None:
            from .owner_stop import close_lead as close
        close(channel.cfg, live, current)
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError):
        pass
    return True
