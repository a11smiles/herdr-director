"""The cached virtual environment holding requirements-instructions.txt's hash-pinned CommonMark parser (#1770).

run_check_instructions.py calls parser_python when the interpreter running it lacks the parser (run-checks.sh runs
every runner with its own python3), then reruns itself under the returned interpreter. The environment is made with
`<python> -I -m venv`, and pip installs only the pinned file with the agent-instructions workflow's flags
(--no-cache-dir --require-hashes). Its folder is keyed by the requirements' bytes and the interpreter's real path and
version, so a changed pin or interpreter gets a new folder. READY is written only after a successful install, under
a lock, so a failed or interrupted install is rebuilt from an empty folder on the next run, never reused.

Only a private cache is trusted, as run-checks.sh refuses a linked $TMPDIR/run-checks: the cache folder and each
environment folder are made with mode 0o700, then checked with lstat; a link, a folder another user owns, or one
with group or other write permission is refused, ready mark or not. The lock is opened with O_NOFOLLOW, so a linked
lock is refused and its target never written. Any failure is a Failure naming the step.
"""
import fcntl
import hashlib
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys

REQUIREMENTS = Path(__file__).resolve().with_name("requirements-instructions.txt")
FOLDER = "check-instructions-venv"  # under the cache root, one subfolder per key
READY = "ready"  # written last, inside the environment's folder
PIP = ("install", "--no-cache-dir", "--require-hashes")  # .github/workflows/agent-instructions.yml's own flags


class Failure(Exception):
    """The pinned parser environment can't be prepared; the text says which step failed and why."""


def cache_root(environ):
    """$TMPDIR when it is an absolute folder, as run-checks.sh requires; never tempfile's fallback, which can be the
    working directory, a checkout."""
    root = environ.get("TMPDIR", "")
    if not os.path.isabs(root) or not os.path.isdir(root):
        raise Failure("TMPDIR must be an absolute folder for the parser environment, not %r" % root)
    return root


def key(requirements, python):
    """The cache key: the requirements' bytes, the interpreter's real path and its version."""
    digest = hashlib.sha256(requirements.read_bytes())
    digest.update(b"\0" + os.path.realpath(python).encode() + b"\0" + sys.version.encode())
    return digest.hexdigest()[:16]


def private(folder):
    """Refuse `folder` unless lstat shows a real folder this user owns that no group or other user can write."""
    status = os.lstat(folder)
    if stat.S_ISLNK(status.st_mode) or not stat.S_ISDIR(status.st_mode):
        raise Failure("%s is a link or not a folder; refusing it" % folder)
    if status.st_uid != os.getuid():
        raise Failure("%s is owned by another user; refusing it" % folder)
    if status.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise Failure("%s is writable by group or others (mode %o); refusing it" % (folder, stat.S_IMODE(status.st_mode)))


def private_folder(folder):
    """`folder`, made with mode 0o700 when missing, then checked by private."""
    try:
        os.mkdir(folder, 0o700)
    except FileExistsError:
        pass  # safe: whatever already exists is trusted only if private() below accepts it
    private(folder)
    return folder


def step(run, command, what):
    done = run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if done.returncode != 0:
        output = (done.stdout or b"").decode("utf-8", "replace").strip()[-2000:]
        raise Failure("%s failed (exit %d): %s" % (what, done.returncode, output))


def locked(path):
    """An exclusive lock on the ordinary file `path`, opened without following a link."""
    try:
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError as error:
        raise Failure("can't open the lock %s without following a link: %s" % (path, error.strerror))
    status = os.fstat(descriptor)
    if not stat.S_ISREG(status.st_mode) or status.st_uid != os.getuid():
        os.close(descriptor)
        raise Failure("the lock %s isn't an ordinary file this user owns; refusing it" % path)
    lock = os.fdopen(descriptor, "w")
    fcntl.flock(lock, fcntl.LOCK_EX)
    return lock


def parser_python(cache_root, python=sys.executable, run=subprocess.run, requirements=REQUIREMENTS):
    """The path of an interpreter whose environment holds the pinned parser, made under cache_root when needed."""
    try:
        parent = private_folder(Path(cache_root) / FOLDER)
        folder = parent / key(Path(requirements), python)
        interpreter = str(folder / "bin" / "python")
        with locked(parent / (folder.name + ".lock")):
            if os.path.lexists(folder):
                private(folder)
                if (folder / READY).is_file():
                    return interpreter
                shutil.rmtree(folder)
            private_folder(folder)
            step(run, [python, "-I", "-m", "venv", str(folder)], "creating the environment %s" % folder)
            step(run, [interpreter, "-I", "-m", "pip", *PIP, "-r", str(requirements)],
                 "installing the hash-pinned %s" % requirements)
            private(folder)
            (folder / READY).write_text("ok\n")
            return interpreter
    except OSError as error:
        raise Failure("can't prepare the parser environment under %s: %s" % (cache_root, error))
