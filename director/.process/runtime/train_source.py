"""Fetch the two observed promotion refs without checking out train code."""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import time
import tempfile

from .delivery import SHA
from .dispatch import Refused


def git(repository, *args, pause=time.sleep):
    from .journal import REMOTE_TRIES, UNREACHED
    for attempt in range(REMOTE_TRIES):
        result = subprocess.run(["git", "--no-replace-objects", "-c", "core.hooksPath=/dev/null",
                                 "-C", repository, *args], stdin=subprocess.DEVNULL, capture_output=True,
                                text=True, timeout=300)
        words = result.stderr if isinstance(result.stderr, str) else ""
        # A connection to the remote that was never made did nothing there: the command is simply run again.
        if not result.returncode or not UNREACHED.search(words) or attempt == REMOTE_TRIES - 1:
            break
        pause(min(0.25 * 2 ** attempt, 2))
    if result.returncode:
        raise Refused("unable to verify promotion Git source")
    return result.stdout.strip()


def confirm_train_refs(binding,train):
    """Reread the remote refs after offline measurements, including on cache hits."""
    base_ref = "refs/heads/"+binding["branch"]
    head_ref = f'refs/pull/{train["pr"]}/head'
    expected = {base_ref:train["base"],head_ref:train["head"]}
    result = git(binding["root"],"ls-remote","--refs","--exit-code","origin",base_ref,head_ref)
    if sorted(result.splitlines()) != sorted(sha+"\t"+ref for ref,sha in expected.items()):
        raise Refused("promotion refs changed during measurement")


def train_source(cache, binding, train):
    base, head, pr = train["base"], train["head"], train["pr"]
    if type(pr) is not int or pr < 1 or not all(SHA.fullmatch(s) for s in (base, head)):
        raise Refused("promotion requires exact PR and commit identities")
    root = binding["root"]
    branch = binding["branch"]
    git(root, "check-ref-format", "refs/heads/" + branch)
    cache = Path(cache)
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = cache.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise Refused("promotion sources require private storage")
    key = hashlib.sha256(json.dumps([binding["slug"], branch, pr, base, head]).encode()).hexdigest()
    destination = cache / key
    base_ref = "refs/remotes/origin/" + branch
    head_ref = f"refs/pull/{pr}/head"

    def verify(path):
        if (path.is_symlink() or git(path, "rev-parse", "--is-bare-repository") != "true"
                or git(path, "rev-parse", base_ref + "^{commit}") != base
                or git(path, "rev-parse", head_ref + "^{commit}") != head):
            raise Refused("promotion refs differ from the observed train")
        git(path, "merge-base", "--is-ancestor", base, head)

    if destination.exists():
        verify(destination)
        return destination
    origin = git(root, "remote", "get-url", "origin")
    with tempfile.TemporaryDirectory(dir=cache) as scratch:
        source = Path(scratch) / "source"
        git(scratch, "init", "--bare", "--template=", "--quiet", source)
        git(source, "fetch", "--atomic", "--no-tags", "--no-write-fetch-head", "--no-auto-maintenance",
            "--", origin, f"refs/heads/{branch}:{base_ref}", f"{head_ref}:{head_ref}")
        verify(source)
        source.rename(destination)
    return destination
