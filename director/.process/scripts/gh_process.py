"""Shared GitHub CLI transport retained from the project status writer."""
import json
import os
import re
import signal
import subprocess


class Failure(Exception):
    """A gh call or a consistency check failed; nothing more is written."""


class NotFound(Failure):
    """gh answered that the issue, pull request or comment doesn't exist (HTTP 404, or GraphQL's NOT_FOUND)."""


class RateLimited(Failure):
    """gh was refused by the gate (exit 75) or by GitHub's rate limit; the run should end with exit 75."""


# gh's not-found texts (gh 2.103.3): `gh api repos/<slug>/issues/comments/1` prints "gh: Not Found (HTTP 404)" and a
# GraphQL lookup of a missing number prints "gh: Could not resolve to an issue or pull request with the number of N."
NOT_FOUND_TEXT = re.compile(rb"\(HTTP 404\)|Could not resolve to an issue or pull request")
# The gate's rate-limit texts, as .claude/scripts/gh_gate.py PRIMARY and SECONDARY hold them (that module runs the gate
# when imported, so a test compares these patterns with its source) and the gate's refusal exit status.
RATE_LIMIT_TEXT = re.compile(rb"API rate limit (already )?exceeded|secondary rate limit|submitted too quickly")
GATE_REFUSED = 75


STOP_WAIT = 5  # seconds an interrupted gh call gets to end after SIGTERM before SIGKILL


def signal_group(child, number):
    """Send `number` to gh's process group (run() starts the child in a session of its own, so the group's id is the
    child's pid); False when the group has no process left."""
    try:
        os.killpg(child.pid, number)
    except ProcessLookupError:
        return False
    return True


def stop_gh(child):
    """Stop gh's whole process group, the gate's supervisor and the real gh under it, which run() started in a session
    of its own. It sends the group SIGTERM (the supervisor forwards it to the real gh and waits for it) and waits at
    most STOP_WAIT seconds for the child; then it sends the group SIGKILL and waits for the child. On return the child
    has exited and no process of the group is left running (a process that started its own session isn't in it)."""
    signal_group(child, signal.SIGTERM)
    try:
        child.wait(STOP_WAIT)
    except subprocess.TimeoutExpired:
        # The grace period elapsed. Kill the remaining process group below.
        pass
    signal_group(child, signal.SIGKILL)
    child.wait()
    for stream in (child.stdout, child.stderr):
        stream.close()


def run(args, cwd=None, timeout=None):
    """The completed process of `gh <args>`, run in cwd (default: the current folder): the one place that runs gh. A gh
    that can't be run, or one still running after `timeout` seconds (default None: no limit), is a Failure."""
    try:
        # A session of its own: the supervisor, the real gh and what it starts form one process group, led by the
        # child, which stop_gh signals whole when the caller is interrupted or `timeout` runs out.
        child = subprocess.Popen(["gh", *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd,
                                 start_new_session=True)
    except OSError as error:
        raise Failure("can't run gh: %s" % error)
    try:
        stdout, stderr = child.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:  # still running after `timeout`: it is stopped, then reported
        stop_gh(child)
        raise Failure("gh %s timed out after %s seconds" % (" ".join(args[:2]), timeout))
    except BaseException:  # an interrupt (SystemExit, KeyboardInterrupt) or any other error: no gh keeps running
        stop_gh(child)
        raise
    return subprocess.CompletedProcess(child.args, child.returncode, stdout, stderr)


def rate_limited(done):
    """Whether the completed gh refused the call: the gate's exit status or GitHub's rate-limit text."""
    return done.returncode == GATE_REFUSED or bool(RATE_LIMIT_TEXT.search(done.stderr))


def failure(done, args):
    """The Failure (a RateLimited or NotFound where gh says so) for a gh that exited nonzero; stderr that isn't UTF-8 is
    shown with replacement characters."""
    kind = Failure
    if rate_limited(done):
        kind = RateLimited
    elif NOT_FOUND_TEXT.search(done.stderr):
        kind = NotFound
    return kind("gh %s failed (exit %d): %s" % (" ".join(args[:2]), done.returncode,
                                                done.stderr.decode("utf-8", "replace").strip()))


def gh(*args, cwd=None, parse=True, timeout=None):
    """gh's parsed JSON output, or with parse=False its raw stdout bytes, run in cwd (default: the current folder). A
    gh that can't be run, one that is still running after `timeout` seconds (default None: no limit), a non-zero
    exit, or (when parsing) output that isn't UTF-8 JSON is a Failure; stderr that isn't UTF-8 is shown with
    replacement characters."""
    done = run(args, cwd, timeout)
    if done.returncode != 0:
        raise failure(done, args)
    if not parse:
        return done.stdout
    try:
        return project_answer(json.loads(done.stdout.decode("utf-8")))
    except ValueError:
        raise Failure("gh %s returned output that isn't UTF-8 JSON" % " ".join(args[:2]))


PROJECT_NAMES = {}  # the project file as last read (path, changed, size) -> its status names


def project_names():
    """The status names of the project this command works on, read from its settings once per version of the file;
    none when it has no readable settings, and then an answer is left as GitHub spelled it."""
    try:
        import board
        from train_project import effective_project, project_file
        path = project_file()
        found = os.stat(path)
        key = (path, found.st_mtime_ns, found.st_size)
        if key not in PROJECT_NAMES:
            with open(path, "rb") as source:
                value = json.loads(source.read().decode("utf-8"))
            PROJECT_NAMES.clear()
            PROJECT_NAMES[key] = board.names_of(effective_project(value).get("tracker"))
        return PROJECT_NAMES[key]
    except Exception:
        return []


def project_answer(value):
    """A parsed GitHub answer with every board status in the project's own spelling (board.project_spelling)."""
    names = project_names()
    if not names:
        return value
    import board
    return board.project_spelling(value, names)

OWNER_LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")


def product_owner_login(data):
    """The product owner's GitHub login in `data`, a parsed project.json (delivery-check passes main's head's, so a
    PR can't name its own owner, Question): its productOwnerLogin, or None when the key is absent. Data
    that isn't an object, or a value that isn't a string or isn't a GitHub login, is a Failure."""
    if not isinstance(data, dict):
        raise Failure("project.json isn't a JSON object")
    if "productOwnerLogin" not in data:
        return None
    login = data["productOwnerLogin"]
    if not isinstance(login, str) or not OWNER_LOGIN.fullmatch(login):
        raise Failure("project.json has no valid productOwnerLogin (a GitHub login)")
    return login
