"""Claim, release and list the project's hot files across every session and worktree of one repository. Run through
the hot-files wrapper; the workflow is ../workflows/hot-files.md.

  claim <file> --task <number> --session <name>   claim a hot file for a task, from the task's own worktree
  release <file> --task <number>                  free the task's claim on a hot file
  list                                            print every claim, one per line, sorted by file

The hot files are the repository-relative paths in .process/project.json's optional hotFiles key, read from the
current worktree. Without that key the project has no hot files: every command exits 0 with no output and writes
nothing. A <file> is taken relative to the current folder.

The claims live in one file, hot-files.json, in the main repository's .git folder (git rev-parse --git-common-dir),
so every worktree reads and writes the same list. Each claim records the file, the task, the claiming worktree's
branch and the session. Each command holds an exclusive lock (flock on hot-files.lock beside it) while it reads and
writes, and replaces the claim file whole, so two sessions never interleave.

A claim on a file another task holds is refused, naming the holder. A claim whose branch no longer exists in the
repository, or is merged by a merge commit into origin's default branch (refs/remotes/origin/HEAD, as last fetched),
is stale: its task is done, and the next claim takes it over and names the old holder. The holding task may claim its
file again (its branch and session are updated). Only the holding task may release a claim, even after the file
leaves hotFiles. A task number has one to nine digits; a session name has no spaces or control characters, and the
branch name a claim records has no control characters. Names and paths are read from git whole, minus only the
newline it ends a line with, so a branch, default branch or folder name ending in a Unicode space stays itself. Output escapes a character UTF-8 can't encode (a byte of an argument that isn't
UTF-8) as a backslash sequence.

Exit codes: 0 done (or no hotFiles key); 1 refused, naming the holder; 2 bad arguments, a claim on a file outside
hotFiles, not in a git worktree, a claim from a detached HEAD or from a branch whose name holds a control character, a
project.json or claim file that can't be read, isn't a regular file or has the wrong shape, a lock file that can't be
opened or isn't a regular file (including a link, and a read-only .git folder, for list too), or a claim file that
can't be written; 129, 130 or 143 interrupted by SIGHUP, SIGINT or SIGTERM (128 plus the signal's number), with the one
line "hot-files: interrupted by <name>", no temporary file left and the lock released.
"""
import fcntl
import json
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile

USAGE = "usage: hot-files claim <file> --task <number> --session <name> | release <file> --task <number> | list"
STORE = "hot-files.json"
LOCK = "hot-files.lock"
TASK = re.compile(r"[1-9][0-9]{0,8}\Z")  # one to nine digits, well inside int()'s digit limit
# no space or control character, and no lone surrogate (how Python holds an argument byte that isn't UTF-8)
SESSION = re.compile(r"[^\s\x00-\x1f\x7f-\x9f\ud800-\udfff]+\Z")
# a branch name: no control character and no lone surrogate; a Unicode space is part of the name, kept whole
BRANCH = re.compile(r"[^\x00-\x1f\x7f-\x9f\ud800-\udfff]+\Z")
FIELDS = {"file": str, "task": int, "branch": str, "session": str}  # a claim's fields and their JSON types


SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)  # a closed terminal sends SIGHUP


class Interrupted(BaseException):
    """A signal in SIGNALS ended the command. BaseException, so no `except OSError` or `except Exception` swallows it,
    and every `finally` and `with` on the way out runs."""

    def __init__(self, number):
        super().__init__(number)
        self.number = number


accepted = []  # the first signal accepted, as a one-item list; empty until then


def interrupt(number, frame):
    """The first signal decides the exit code and the line: it is recorded, and from then on this handler returns at
    once for every signal, so a second one (pending beside it, or arriving while it is handled) can't cut the cleanup
    short. (Not SIG_IGN: Python reports a signal already pending when it is set to ignored as an error on stderr.)"""
    if accepted:
        return
    accepted.append(number)
    raise Interrupted(number)


class Refused(Exception):
    """A refusal: the message and the exit code."""

    def __init__(self, message, code):
        super().__init__(message)
        self.code = code


def usage():
    return Refused(USAGE, 2)


def parse(argv):
    """(command, file, task, session) from the arguments, or raise the usage refusal."""
    if argv == ["list"]:
        return "list", None, None, None
    if len(argv) < 2 or argv[0] not in ("claim", "release"):
        raise usage()
    command, path, options = argv[0], argv[1], argv[2:]
    names = ["--task", "--session"] if command == "claim" else ["--task"]
    if len(options) != 2 * len(names) or options[0::2] != names:
        raise usage()
    task, session = options[1], options[3] if command == "claim" else None
    if not TASK.match(task) or (session is not None and not SESSION.match(session)):
        raise usage()
    return command, path, int(task), session


def run_git(*args):
    """git's completed process, its output decoded so a byte that isn't UTF-8 becomes a lone surrogate (which SESSION
    refuses) instead of raising."""
    completed = subprocess.run(["git", *args], capture_output=True)
    completed.stdout = completed.stdout.decode("utf-8", errors="surrogateescape")
    completed.stderr = completed.stderr.decode("utf-8", errors="surrogateescape")
    return completed


def chomp(text):
    """`text` without the one newline git ends a line with, and nothing else: a name or path may end in a space or a
    control character, and trimming it would change which ref or folder it is."""
    return text[:-1] if text.endswith("\n") else text


def git(*args):
    completed = run_git(*args)
    if completed.returncode:
        diagnostic = " ".join(completed.stderr.strip().splitlines())
        raise Refused("not in a git worktree: git %s failed: %s" % (" ".join(args), diagnostic), 2)
    return chomp(completed.stdout)


def hot_files(top):
    """project.json's hotFiles list, or None when the key is left out; project.schema.json gives its shape."""
    path = os.path.join(top, ".process", "project.json")
    try:
        with os.fdopen(open_plain_file(path, os.O_RDONLY), encoding="utf-8") as f:
            project = json.load(f)
    except (OSError, ValueError) as error:
        raise Refused("can't read %s: %s" % (path, error), 2)
    if not isinstance(project, dict):
        raise Refused("can't read %s: it isn't a JSON object" % path, 2)
    hot = project.get("hotFiles")
    if "hotFiles" in project and not (isinstance(hot, list) and all(isinstance(h, str) for h in hot)):
        raise Refused("can't read %s: hotFiles isn't a list of paths" % path, 2)
    return hot


def open_plain_file(path, flags):
    """A descriptor for `path` opened with `flags` and O_NONBLOCK, so a named pipe can't block the open or a read; raise
    OSError when it can't be opened or isn't a regular file."""
    descriptor = os.open(path, flags | os.O_NONBLOCK, 0o644)
    if not stat.S_ISREG(os.fstat(descriptor).st_mode):
        os.close(descriptor)
        raise OSError("not a regular file")
    return descriptor


def load(path):
    try:
        descriptor = open_plain_file(path, os.O_RDONLY)
    except FileNotFoundError:
        return []
    except OSError as error:
        raise Refused("can't read %s: %s" % (path, error), 2)
    try:
        with os.fdopen(descriptor, encoding="utf-8") as f:
            claims = json.load(f)["claims"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise Refused("can't read %s: %s" % (path, error), 2)
    if not isinstance(claims, list):
        raise Refused("can't read %s: its claims aren't a list" % path, 2)
    if not all(isinstance(c, dict) and all(type(c.get(name)) is kind for name, kind in FIELDS.items())
               for c in claims):
        raise Refused("can't read %s: a claim isn't a file, task, branch and session" % path, 2)
    return claims


def save(path, claims):
    """Replace the claim file whole: write a temporary file beside it, then rename it over the old one. Signals are
    blocked from before the temporary file is made until the try that removes it is entered (a signal then waits and
    lands inside the try), and again while it is removed, so no signal can leave it behind."""
    signal.pthread_sigmask(signal.SIG_BLOCK, SIGNALS)
    try:
        descriptor, temporary = tempfile.mkstemp(prefix=STORE + ".", dir=os.path.dirname(path))
        try:
            signal.pthread_sigmask(signal.SIG_UNBLOCK, SIGNALS)
            with os.fdopen(descriptor, "w", encoding="utf-8") as f:
                json.dump({"claims": claims}, f, indent=2)
                f.write("\n")
            os.replace(temporary, path)
        finally:
            signal.pthread_sigmask(signal.SIG_BLOCK, SIGNALS)
            if os.path.exists(temporary):
                os.unlink(temporary)
    finally:
        signal.pthread_sigmask(signal.SIG_UNBLOCK, SIGNALS)


def describe(claim):
    return "task #%d (branch %s, session %s)" % (claim["task"], claim["branch"], claim["session"])


def branch_exists(branch):
    return subprocess.run(["git", "show-ref", "--verify", "--quiet", "refs/heads/" + branch]).returncode == 0


def merged_into(branch):
    """origin's default branch (refs/remotes/origin/HEAD, as last fetched) when `branch` is merged into it by a merge
    commit, else None; None too when the repository has no origin/HEAD. A branch whose head is on the default branch's
    own first-parent line (a new branch with no commits of its own) isn't merged: its task hasn't started."""
    default = run_git("symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")
    if default.returncode:
        return None
    target = chomp(default.stdout)
    ref = "refs/heads/" + branch
    if subprocess.run(["git", "merge-base", "--is-ancestor", ref, target]).returncode:
        return None
    head = git("rev-parse", "--verify", ref)
    if head in git("rev-list", "--first-parent", target).split():
        return None
    return target


def stale(holder):
    """Why the holder's claim is stale (its branch is gone, or merged into origin's default branch), else None. A
    claim whose branch name can't be given to git (a lone surrogate no byte maps to) stays live, so it is refused."""
    try:
        os.fsencode(holder["branch"])
    except UnicodeEncodeError:
        return None
    if not branch_exists(holder["branch"]):
        return "is gone"
    target = merged_into(holder["branch"])
    return None if target is None else "is merged into " + target


def claim_file(claims, path, task, session):
    """The claims after `task` claims `path`, and the lines to print; refuse when another task's live claim holds it."""
    branch = run_git("symbolic-ref", "--quiet", "HEAD")
    if branch.returncode:
        raise Refused("claim %s from the task's branch: HEAD is detached" % path, 2)
    name = chomp(branch.stdout)[len("refs/heads/"):]
    if not BRANCH.match(name):  # the name is stored and printed to every later caller's terminal
        raise Refused("claim %s from a branch whose name holds a control character" % path, 2)
    lines = []
    held = [c for c in claims if c["file"] == path]
    for holder in held:
        if holder["task"] != task:
            why = stale(holder)
            if why is None:
                raise Refused("refused: %s is held by %s" % (path, describe(holder)), 1)
            lines.append("took over the stale claim of task #%d (branch %s %s)" % (holder["task"], holder["branch"],
                                                                                   why))
    mine = {"file": path, "task": task, "branch": name, "session": session}
    lines.append("claimed %s for %s" % (path, describe(mine)))
    return [c for c in claims if c["file"] != path] + [mine], lines


def release_file(claims, path, task):
    """The claims after `task` releases `path`, and the lines to print; refuse when another task holds it."""
    held = [c for c in claims if c["file"] == path]
    if not held:
        return None, ["%s was not claimed" % path]
    for holder in held:
        if holder["task"] != task:
            raise Refused("refused: %s is held by %s" % (path, describe(holder)), 1)
    return [c for c in claims if c["file"] != path], ["released %s (task #%d)" % (path, task)]


def run(argv):
    command, path, task, session = parse(argv)
    top = git("rev-parse", "--show-toplevel")
    hot = hot_files(top)
    if hot is None:
        return []
    if path is not None:
        path = os.path.relpath(os.path.realpath(path), top)  # git prints the top folder's real path
        if command == "claim" and path not in hot:  # a holder may release a file the list has since dropped
            raise Refused("%s is not in project.json's hotFiles" % path, 2)
    common = os.path.realpath(git("rev-parse", "--git-common-dir"))
    store, lock_path = os.path.join(common, STORE), os.path.join(common, LOCK)
    try:  # O_NOFOLLOW: a link must not make the lock a file outside .git
        descriptor = open_plain_file(lock_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW)
    except OSError as error:
        raise Refused("can't lock %s: %s" % (lock_path, error), 2)
    with os.fdopen(descriptor, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        claims = load(store)
        if command == "list":
            return ["%s\ttask #%d\tbranch %s\tsession %s" % (c["file"], c["task"], c["branch"], c["session"])
                    for c in sorted(claims, key=lambda c: c["file"])]
        if command == "claim":
            changed, lines = claim_file(claims, path, task, session)
        else:
            changed, lines = release_file(claims, path, task)
        if changed is not None:
            try:
                save(store, changed)
            except OSError as error:
                raise Refused("can't write %s: %s" % (store, error), 2)
        return lines


def main(argv):
    sys.stdout.reconfigure(errors="backslashreplace")  # a stored claim or an argument may hold a lone surrogate
    for number in SIGNALS:
        signal.signal(number, interrupt)
    try:
        try:
            lines = run(argv)
            try:
                for line in lines:
                    sys.stdout.write(line + "\n")
                sys.stdout.flush()
            except BrokenPipeError:  # the reader has gone (`hot-files list | head -1`): end quietly, exit flush too
                with open(os.devnull, "wb") as devnull:
                    os.dup2(devnull.fileno(), sys.stdout.fileno())
        except Refused as refusal:
            sys.stderr.write("hot-files: %s\n" % refusal)
            return refusal.code
    except Interrupted as stopped:  # outside the Refused handler too: a signal while its line is written
        signal.pthread_sigmask(signal.SIG_BLOCK, SIGNALS)
        sys.stderr.write("hot-files: interrupted by %s\n" % signal.Signals(stopped.number).name)
        return 128 + stopped.number
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
