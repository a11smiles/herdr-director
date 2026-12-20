"""A scratch bare repository that borrows from the project checkout instead of downloading what the machine already
holds. Objects are read through the checkout's object directory (alternates), and a fetch asks the remote for no file
contents (`--filter=blob:none`): a reader of commits and notes never needs them. A remote that refuses a filter is
fetched without one."""
import os
import subprocess
from pathlib import Path

FILTER = "--filter=blob:none"


def checkout_objects(root, *, run=subprocess.run, env=None):
    """The object directory the checkout (possibly a linked worktree) shares, or None when it cannot be resolved."""
    done = run(["git", "-C", str(root), "rev-parse", "--git-common-dir"], env=env, capture_output=True, text=True,
               stdin=subprocess.DEVNULL, timeout=60)
    common = done.stdout.strip() if done.returncode == 0 else ""
    if not common:
        return None
    objects = (Path(root) / common / "objects").resolve()
    return str(objects) if objects.is_dir() else None


def borrow(scratch, root, *, run=subprocess.run, env=None):
    """Let the (already initialised) bare repository `scratch` read the objects of the checkout `root`."""
    objects = checkout_objects(root, run=run, env=env)
    if objects:
        info = Path(scratch) / "objects" / "info"
        info.mkdir(parents=True, exist_ok=True)
        (info / "alternates").write_text(objects + "\n")
    return objects


def fetch(git, *args):
    """`git fetch` through `git(*args, check=...)` without file contents; the same fetch unfiltered when the remote or
    the transport refuses a filter."""
    try:
        return git("fetch", FILTER, *args)
    except Exception:
        for key in ("remote.origin.promisor", "remote.origin.partialclonefilter", "extensions.partialclone"):
            git("config", "--unset-all", key, check=False)
        return git("fetch", *args)
