"""Fetch the two observed promotion refs without checking out train code."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile

from .delivery import SHA
from .dispatch import Refused
from . import remote_retry


class Unreachable(Refused):
    """The remote gave no answer after every retry. Nothing about the repository was decided."""


# Seconds a Git command may run, by what it asks of the remote. Asking for a ref answers in under a second; one that
# has not answered in a minute never reached the remote, and the step that waited ten minutes for it (two tries of
# five) held its train service for that long.
TIMEOUTS = {"ls-remote": 60, "push": 120}


def command(args):
    """The Git subcommand of `args`, past any -c and -C options."""
    words = iter(args)
    for word in words:
        if word in ("-c", "-C"):
            next(words, None)
        elif not word.startswith("-"):
            return word
    return ""


def git(repository, *args):
    try:
        result = remote_retry.run(["git", "--no-replace-objects", "-c", "core.hooksPath=/dev/null",
                                   "-C", repository, *args], stdin=subprocess.DEVNULL, capture_output=True,
                                  text=True, timeout=TIMEOUTS.get(command(args), 300))
    except subprocess.TimeoutExpired as error:
        raise Unreachable("the project's remote did not answer in time; nothing was decided and the step runs again") from error
    if result.returncode:
        if remote_retry.unreachable(result.stderr):
            raise Unreachable("the project's remote could not be reached; nothing was decided and the step runs again")
        # Git's own last line names what failed (a missing commit, a ref that is not there); a credential a remote
        # address may carry is never repeated.
        lines = [" ".join(line.split()) for line in (result.stderr or "").splitlines() if line.strip()]
        why = re.sub(r"://[^/@\s]+@","://",lines[-1])[:240] if lines else "git said nothing"
        raise Refused(f"unable to verify promotion Git source: git {args[0] if args else ''} failed "
                      f"(exit {result.returncode}): {why}")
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
