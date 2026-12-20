"""Provision a per-action checkout from a registered commit without exposing the host Git directory."""
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess

from .dispatch import Refused


def checkout(root, repository, project, action, revision, *, writable, verified_history=False, branch=None, main=None):
    if not re.fullmatch(r"[a-f0-9]{64}", action) or not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", revision):
        raise Refused("worker provisioning requires exact action and commit identities")
    root = Path(root)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise Refused("worker checkout root must be owner-private")
    project_id = hashlib.sha256(project.encode()).hexdigest()
    area = root / (project_id + "-" + action)
    area.mkdir(mode=0o700)  # A retry cannot reset a checkout a worker might already be using.
    target = area / "checkout"
    target.mkdir()
    # The caller controls the checkout root and registered repository. Never run host Git inside
    # the resulting worker-writable directory, including when collecting changes.
    git = ["git", "--no-replace-objects", "-c", "core.hooksPath=/dev/null", "-C", str(repository)]
    kind = subprocess.check_output([*git, "cat-file", "-t", revision], text=True, timeout=30)
    if kind.strip() != "commit":
        raise Refused("registered worker revision is not a commit")
    tree = subprocess.check_output([*git, "ls-tree", "-rz", "--full-tree", revision],timeout=60)
    with subprocess.Popen([*git, "cat-file", "--batch"],stdin=subprocess.PIPE,stdout=subprocess.PIPE) as blobs:
        try:
            for entry in tree.split(b"\0"):
                if not entry:
                    continue
                header, raw_name = entry.split(b"\t",1)
                mode, kind, oid = header.split()
                name = Path(os.fsdecode(raw_name))
                if (kind != b"blob" or mode not in {b"100644",b"100755",b"120000"} or name.is_absolute()
                        or any(p.lower() in {".git",".."} for p in name.parts)):
                    raise Refused("unsupported object in worker checkout")
                dest = target / name
                dest.parent.mkdir(parents=True,exist_ok=True)
                if not dest.parent.resolve().is_relative_to(target.resolve()):
                    raise Refused("worker checkout entry escapes source tree")
                blobs.stdin.write(oid+b"\n")
                blobs.stdin.flush()
                found, obj_type, size = blobs.stdout.readline().split()
                if found != oid or obj_type != b"blob":
                    raise Refused("Git object identity changed")
                remaining = int(size)
                if mode == b"120000":
                    if remaining > 4096:
                        raise Refused("invalid source symlink")
                    link = Path(os.fsdecode(blobs.stdout.read(remaining)))
                    if link.is_absolute() or not (dest.parent/link).resolve().is_relative_to(target.resolve()):
                        raise Refused("source symlink escapes worker checkout")
                    dest.symlink_to(link)
                else:
                    with dest.open("xb") as out:
                        while remaining:
                            chunk = blobs.stdout.read(min(remaining,1024*1024))
                            if not chunk:
                                raise Refused("incomplete Git object")
                            out.write(chunk)
                            remaining -= len(chunk)
                    dest.chmod(0o755 if mode == b"100755" else 0o644)
                if blobs.stdout.read(1) != b"\n":
                    raise Refused("incomplete Git object response")
        finally:
            blobs.stdin.close()
            blobs.stdout.close()
        if blobs.wait(timeout=30):
            raise Refused("Git object export failed")
    # Give Git-aware tools a detached, shallow repository containing this commit and its tree.
    # No source remotes, host hooks, local config, alternate object stores or credentials travel.
    env = {k:v for k,v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    private_git = ["git","--no-replace-objects","-c","core.hooksPath=/dev/null",
                   "-c","core.logAllRefUpdates=false","-C",str(target)]
    def run(*args):
        subprocess.run([*private_git,*args],env=env,capture_output=True,check=True,timeout=120)
    run("init","--template=","--quiet","--object-format="+("sha1" if len(revision)==40 else "sha256"))
    run("fetch","--quiet","--no-tags","--no-write-fetch-head","--no-auto-maintenance",
        "--update-shallow" if verified_history else "--depth=1",Path(repository).resolve(strict=True).as_uri(),revision)
    if main:
        # The default branch's commit the process could not merge cleanly: held locally, with its history, for the
        # developer to merge offline (`git merge refs/process/main`).
        if not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", main):
            raise Refused("worker provisioning requires an exact default-branch commit")
        run("fetch","--quiet","--no-tags","--no-write-fetch-head","--no-auto-maintenance","--update-shallow",
            Path(repository).resolve(strict=True).as_uri(),main)
        run("update-ref","refs/process/main",main)
    run("update-ref","--no-deref","HEAD",revision)
    if branch:
        run("check-ref-format","--branch",branch)
        reference="refs/heads/"+branch
        run("update-ref",reference,revision)
        run("symbolic-ref","HEAD",reference)
    run("read-tree",revision)
    if writable:
        # Project hooks execute only in the worker. Broker Git operations always disable hooks.
        if (target/".githooks").is_dir():
            run("config","core.hooksPath",".githooks")
        # Only this subdirectory is mounted. The enclosing owner-only area prevents access
        # by other host users; the disposable worker runs under an unprivileged container UID.
        for directory, _, files in os.walk(target):
            Path(directory).chmod(0o777)
            for name in files:
                path = Path(directory)/name
                if path.is_symlink():
                    continue
                path.chmod(0o777 if path.stat().st_mode & 0o111 else 0o666)
    return target


def mount_checkout(argv, image, target, *, writable,protected=()):
    path = str(target.resolve(strict=True))
    if any(c in path for c in (",", '"', "\n", "\r")):
        raise Refused("worker checkout path cannot be represented as a Docker mount")
    mode = "" if writable else ",readonly"
    pos = argv.index(image)
    mounts=["--mount", f"type=bind,source={path},target=/workspace{mode}"]
    if writable:
        for item in sorted({p for pattern in protected for p in target.glob(pattern)}):
            if item.is_symlink() or not item.resolve().is_relative_to(target.resolve()):
                raise Refused("protected path must be inside the governed checkout")
            if any(c in str(item) for c in (",",'"',"\n","\r")):
                raise Refused("unsupported protected mount path")
            mounts.extend(["--mount",f"type=bind,source={item.resolve()},target=/workspace/{item.relative_to(target)},readonly"])
    return [*argv[:pos], *mounts,
            "--env=GIT_CONFIG_COUNT=1", "--env=GIT_CONFIG_KEY_0=safe.directory",
            "--env=GIT_CONFIG_VALUE_0=/workspace", "--workdir=/workspace", *argv[pos:]]
