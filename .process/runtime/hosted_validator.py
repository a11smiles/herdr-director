"""Whether the project's default branch carries the hosted validator this kit release ships.

The hosted train validation runs the copies under .github on the project's default branch. They are written by
`process-broker init-project` and reach the default branch as a pull request; nothing else updates them. A copy older
than the kit validates trains by older rules, so it is said once per kit release and shown in the place audit until
the default branch carries the kit's files."""
import json
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

from .dispatch import Refused

KEY = "hosted-validator"


def export(binding, root, *, run=subprocess.run):
    """The .github folder of the checkout's copy of the default branch, written under `root`. False when it has none."""
    ref = "refs/remotes/origin/" + binding["branch"]
    with tempfile.TemporaryFile() as archive:
        done = run(["git", "-C", str(binding["root"]), "archive", "--format=tar", ref, ".github"], stdout=archive,
                   stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, timeout=120)
        if done.returncode:
            return False
        archive.seek(0)
        with tarfile.open(fileobj=archive) as tar:
            tar.extractall(root, filter="data")
    return True


def older(binding, *, read=export, files=None):
    """The hosted validator files on the default branch that differ from this kit's, by name. None when the default
    branch could not be read."""
    if files is None:
        from .registration import project_validator_files as files
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        if not read(binding, root):
            return None
        try:
            assets = files(root)
        except Refused as error:
            return [" ".join(str(error).split())[:200]]
        return sorted(path.relative_to(root).as_posix() for path, content in assets.items()
                      if not path.is_file() or path.read_bytes() != content)


def text(slug, branch, names):
    return (f"Hosted validator on {slug} {branch} is older than the kit: {', '.join(names)}; trains may need re-runs "
            "until it is updated (process-broker init-project in a checkout, delivered as a pull request)")


def default_head(binding, *, run=subprocess.run):
    return run(["git", "-C", str(binding["root"]), "rev-parse", "--verify", "-q", "refs/remotes/origin/" + binding["branch"]],
               capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30).stdout.strip()


def check(cfg, binding, seen, *, release=None, find=older, tip=default_head, clock=time.time, out=None):
    """Compare once per kit release and default-branch head, record what differs for the place audit and say it once
    per kit release. `seen` is the caller's memory between passes. Returns the files that differ, or None when
    nothing was compared."""
    from .defects import folder
    from .kit_refresh import manifest
    if release is None:
        found = manifest(Path(__file__).resolve().parents[1])
        release = found[0] if found else None
    head = tip(binding)
    mark = (release, head)
    if seen.get("mark") == mark:
        return None
    names = find(binding)
    if names is None:
        return None
    seen["mark"] = mark
    record = folder(cfg) / (KEY + ".json")
    if not names:
        record.unlink(missing_ok=True)
        return names
    words = text(binding["slug"], binding["branch"], names)
    try:
        before = json.loads(record.read_text())
    except (OSError, ValueError):
        before = {}
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps(dict(key=KEY, step="hosted validator", text=words, release=release,
                                      since=before.get("since") or int(clock()))))
    if before.get("release") != release or before.get("text") != words:
        (out or (lambda line: print(line, file=sys.stderr, flush=True)))(words)
    return names
