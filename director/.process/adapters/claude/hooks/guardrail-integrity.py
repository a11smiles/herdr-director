"""PreToolUse, PostToolUse, PostToolUseFailure and SessionStart hook core: stop the session when a guardrail differs
from HEAD. On PreToolUse every stop also carries permissionDecision "deny", because continue: false alone doesn't stop
the tool call that triggered the hook.
Run through guardrail-integrity.sh.

Guardrail files are .claude/hooks/** (the stubs), .process/adapters/claude/hooks/** (the hooks), .claude/settings*.json
and .githooks/** in $CLAUDE_PROJECT_DIR, with names
matched case-insensitively (casefold). A guardrail file differs when its file on disk or its index entry isn't HEAD's
(content, mode or type), or it's on disk without being in HEAD, tracked or not, ignored or not. .claude/settings.local.json
(any case) is the one exception: it's user-owned by design, since Claude Code rewrites it, so it's never compared. The
sandbox's denyWrite and the permission deny rules keep agents from writing it.

The session also stops when .claude, .claude/hooks or .githooks is a symlink, even to an identical copy, or when a
guardrail folder can't be listed.

The check compares HEAD (git ls-tree), the index (git ls-files -s) and the files themselves, hashed here, rather than
trusting `git status`: `git update-index --assume-unchanged` and `--skip-worktree` hide a changed file from status,
and fsmonitor and clean filters run commands named in .git/config. Git runs with core.fsmonitor off and without the
session's GIT_* variables, which could point it at another index or inject config.

core.hooksPath (`git config --get`) must also be .githooks once .githooks/ is in HEAD. Before that, a SessionStart
gets a note instead, and tool calls get nothing.

Claude Code lets the session go on when a hook times out or crashes, so this hook never relies on that. Files are
hashed in CHUNK pieces, and a file over SIZE_CAP stops the session without being read. The whole check has
DEADLINE_SECONDS, checked in every loop and passed to git as a timeout; running out stops the session. Every
exception is caught at the top and stops the session, and guardrail-integrity.sh stops it when Python fails.

Any problem, including a check that can't run, prints {"continue": false, "stopReason", "systemMessage"} and exits 0.

Tests only: GUARDRAIL_INTEGRITY_DEADLINE_SECONDS shortens the deadline (a value that isn't a finite number from 0 to
DEADLINE_SECONDS is ignored), and GUARDRAIL_INTEGRITY_FAULT names an exception to raise. Both can only stop the session.
"""
import hashlib
import json
import math
import os
import re
import signal
import stat
import subprocess
import sys
import time

HOOKS_PATH = ".githooks"
ADAPTER_HOOKS = (".process", "adapters", "claude", "hooks")  # the Claude adapter's hook folder, as path parts
PROTECTED_DIRS = (".claude/hooks", ".githooks", "/".join(ADAPTER_HOOKS))
SETTINGS = re.compile(r"\.claude/settings[^/]*\.json")
USER_OWNED = ".claude/settings.local.json"
LISTED = 10
HASHES = {40: "sha1", 64: "sha256"}
CHUNK = 1024 * 1024
SIZE_CAP = 10 * 1024 * 1024
OVERSIZE = "over size cap"
DEADLINE_SECONDS = 5.0
FAULTS = {"MemoryError": MemoryError, "RecursionError": RecursionError, "KeyError": KeyError,
          "KeyboardInterrupt": KeyboardInterrupt}


class Failure(Exception):
    """The check couldn't run."""


class Timeout(Exception):
    """The check ran out of time."""


def deadline_seconds():
    try:
        seconds = float(os.environ.get("GUARDRAIL_INTEGRITY_DEADLINE_SECONDS", ""))
    except ValueError:
        return DEADLINE_SECONDS
    return seconds if math.isfinite(seconds) and 0 <= seconds <= DEADLINE_SECONDS else DEADLINE_SECONDS


DEADLINE = time.monotonic() + deadline_seconds()


def remaining():
    """Seconds left before the deadline; raises Timeout when none are."""
    left = DEADLINE - time.monotonic()
    if left <= 0:
        raise Timeout()
    return left


def protected(path):
    folded = path.casefold()
    return any(folded.startswith(top + "/") for top in PROTECTED_DIRS) or SETTINGS.fullmatch(folded) is not None


def user_owned(path):
    return path.casefold() == USER_OWNED


def kill_group(process):
    """Kill the process and everything it started (its own session and process group), then reap it."""
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait()
    for pipe in (process.stdout, process.stderr):
        pipe.close()


def git(project, *args, check=True):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_OPTIONAL_LOCKS"] = "0"
    timeout = remaining()
    command = ["git", "-c", "core.fsmonitor=false", "-C", project] + list(args)
    try:
        # Its own session, so a timeout can kill git's children too, not just git.
        process = subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, start_new_session=True)
    except OSError as error:
        raise Failure("can't run git: %s" % error)
    try:
        out, err = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_group(process)
        raise Timeout()
    except BaseException:
        kill_group(process)
        raise
    done = subprocess.CompletedProcess(command, process.returncode, out, err)
    if check and done.returncode != 0:
        raise Failure("git %s failed in %s: %s" % (args[0], project, done.stderr.decode("utf-8", "replace").strip()))
    return done


def entries(output, fields):
    """{path: (mode, object)} from -z output whose records are "<fields...>\\t<path>"."""
    found = {}
    for record in output.split(b"\0"):
        remaining()
        if not record:
            continue
        meta, path = record.split(b"\t", 1)
        parts = meta.decode().split(" ")
        path = path.decode("utf-8", "surrogateescape")
        if protected(path):
            found[path] = fields(parts)
    return found


# Both list the whole tree: git pathspecs are case-sensitive, and ls-tree has no icase magic. protected() filters.
def head_entries(project):
    output = git(project, "ls-tree", "-r", "-z", "--full-tree", "HEAD").stdout
    return entries(output, lambda parts: (parts[0], parts[2]))


def index_entries(project):
    output = git(project, "ls-files", "-s", "-z").stdout
    # A conflicted path has stages 1 to 3; any stage but 0 never equals HEAD's entry.
    return entries(output, lambda parts: (parts[0], parts[1]) if parts[2] == "0" else ("stage", parts[2]))


def blob(data, algorithm):
    return hashlib.new(algorithm, b"blob %d\0" % len(data) + data).hexdigest()


def file_blob(full, size, algorithm):
    """The git object name of a regular file, read in CHUNK pieces; a file that changes size while read fails."""
    digest, read = hashlib.new(algorithm, b"blob %d\0" % size), 0
    with open(full, "rb") as f:
        while True:
            remaining()
            chunk = f.read(CHUNK)
            if not chunk:
                break
            read += len(chunk)
            if read > size:
                break
            digest.update(chunk)
    if read != size:
        raise Failure("%s changed size while it was hashed" % full)
    return digest.hexdigest()


def disk_entry(full, algorithm):
    """(mode, object) as git would record the file, (OVERSIZE, None) for a file over SIZE_CAP, which isn't read, or
    ("other", None) for what git can't hold."""
    status = os.lstat(full)
    if stat.S_ISLNK(status.st_mode):
        return "120000", blob(os.fsencode(os.readlink(full)), algorithm)
    if stat.S_ISREG(status.st_mode):
        if status.st_size > SIZE_CAP:
            return OVERSIZE, None
        return ("100755" if status.st_mode & stat.S_IXUSR else "100644"), file_blob(full, status.st_size, algorithm)
    return "other", None


def matching(folder, name):
    """The names in the folder that equal the name, ignoring case."""
    return [entry for entry in os.listdir(folder) if entry.casefold() == name]


def unlistable(error):
    raise Failure("can't list %s: %s" % (error.filename, error.strerror))


def disk_entries(project, algorithm):
    """({path: (mode, object)} for the guardrail files on disk, [guardrail folders that are symlinks])."""
    found, linked = {}, []

    def add(relative):
        found[relative] = disk_entry(os.path.join(project, relative), algorithm)

    def walk(relative):
        full = os.path.join(project, relative)
        if os.path.islink(full):
            linked.append(relative)
        elif not os.path.isdir(full):
            add(relative)
        else:
            for root, dirs, files in os.walk(full, onerror=unlistable):
                remaining()
                relative_root = os.path.relpath(root, project)
                for name in files + [d for d in dirs if os.path.islink(os.path.join(root, d))]:
                    add(os.path.join(relative_root, name))

    def descend(relative, names):
        """Walk the folder named by the path parts (names matched ignoring case); a symlink on the way is listed."""
        if not names:
            walk(relative)
            return
        full = os.path.join(project, relative)
        if os.path.islink(full):
            linked.append(relative)
        elif os.path.isdir(full):
            for name in matching(full, names[0]):
                descend(relative + "/" + name, names[1:])

    for top in matching(project, ".githooks"):
        walk(top)
    for top in matching(project, ADAPTER_HOOKS[0]):
        descend(top, ADAPTER_HOOKS[1:])
    for claude in matching(project, ".claude"):
        full = os.path.join(project, claude)
        if os.path.islink(full):
            linked.append(claude)
            continue
        if not os.path.isdir(full):
            continue
        for name in os.listdir(full):
            relative = claude + "/" + name
            if name.casefold() == "hooks":
                walk(relative)
            elif protected(relative):
                add(relative)
    return found, linked


def differences(project):
    """Sorted "path (kind)" strings, kind being modified, deleted, new, staged or symlinked folder."""
    head, index = head_entries(project), index_entries(project)
    lengths = {len(obj) for _, obj in head.values()} or {40}
    if len(lengths) != 1 or lengths.copy().pop() not in HASHES:
        raise Failure("unexpected object names in git ls-tree")
    disk, linked = disk_entries(project, HASHES[lengths.pop()])
    found = [(folder, "symlinked folder") for folder in linked]
    for path in set(head) | set(index) | set(disk):
        remaining()
        if user_owned(path):
            continue
        if disk.get(path, (None,))[0] == OVERSIZE:
            kind = OVERSIZE
        elif disk.get(path) != head.get(path):
            kind = "deleted" if path not in disk else "new" if path not in head else "modified"
        elif index.get(path) != head.get(path):
            kind = "staged"
        else:
            continue
        found.append((path, kind))
    return ["%s (%s)" % item for item in sorted(found)]


def enabled(project):
    """Whether .githooks/ is in HEAD, which is when core.hooksPath is enforced."""
    return bool(git(project, "ls-tree", "-z", "HEAD", "--", HOOKS_PATH + "/").stdout)


def read_hooks_path(project):
    done = git(project, "config", "--get", "core.hooksPath", check=False)
    if done.returncode == 1:
        return None
    if done.returncode != 0:
        raise Failure("git config --get core.hooksPath failed: %s" % done.stderr.decode("utf-8", "replace").strip())
    return done.stdout.decode("utf-8", "replace").rstrip("\n")


def hooks_path_problem(value):
    """The complaint about core.hooksPath, or None when it's .githooks."""
    if value == HOOKS_PATH:
        return None
    shown = "unset" if value is None else "'%s'" % value
    return "core.hooksPath is %s; it must be %s (git config core.hooksPath %s)" % (shown, HOOKS_PATH, HOOKS_PATH)


def hooks_path_note(problem):
    return ("Guardrail integrity note: %s. It isn't enforced because %s/ isn't in HEAD yet; once it is, the session "
            "stops until it's set." % (problem, HOOKS_PATH))


def file_problem(found):
    listed = ", ".join(found[:LISTED]) + (", and %d more" % (len(found) - LISTED) if len(found) > LISTED else "")
    return "%d guardrail file%s differ%s from HEAD: %s" % (len(found), "" if len(found) == 1 else "s",
                                                           "s" if len(found) == 1 else "", listed)


def stop(problems, event=None):
    """The stop output. On PreToolUse it also denies the tool call: continue: false alone doesn't stop that call."""
    output = {"continue": False,
              "stopReason": "Guardrail integrity check: %s. Settings stay the user's; agents install guardrail builds "
                            "only from a QA-passed scratch worktree, never the live paths." % "; ".join(problems),
              "systemMessage": "The guardrail integrity check stopped the session. To keep a change, commit it; to "
                               "drop it, restore it from HEAD (git restore --source=HEAD --staged --worktree -- <path>) "
                               "and delete new files. Set core.hooksPath with git config if it's named."}
    if event == "PreToolUse":
        output["hookSpecificOutput"] = {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                        "permissionDecisionReason": output["stopReason"]}
    return output


def event_name():
    try:
        return json.loads(sys.stdin.read() or "{}").get("hook_event_name")
    except (ValueError, AttributeError):
        return None


def check(project, event):
    """The JSON to print, or None."""
    found = differences(project)
    hooks_problem = hooks_path_problem(read_hooks_path(project))
    problems = ([file_problem(found)] if found else []) + ([hooks_problem] if hooks_problem and enabled(project) else [])
    if problems:
        return stop(problems, event)
    if hooks_problem and event == "SessionStart":
        note = hooks_path_note(hooks_problem)
        return {"systemMessage": note, "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": note}}
    return None


FALLBACKS = {event: json.dumps(stop(["the check couldn't run (an internal error)"], event))
             for event in (None, "PreToolUse")}


def run(event):
    fault = os.environ.get("GUARDRAIL_INTEGRITY_FAULT")
    if fault in FAULTS:
        raise FAULTS[fault]("simulated by GUARDRAIL_INTEGRITY_FAULT")
    project = os.environ.get("CLAUDE_PROJECT_DIR")
    if not project:
        raise Failure("CLAUDE_PROJECT_DIR isn't set")
    return check(project, event)


def main():
    # Every exception, BaseException included, stops the session (and denies a PreToolUse call): the check fails
    # closed and never silently.
    event = None
    try:
        event = event_name()
        try:
            output = run(event)
        except Timeout:
            output = stop(["integrity check couldn't finish in time (%g s)" % deadline_seconds()], event)
        except BaseException as error:
            output = stop(["the check couldn't run (%s: %s)" % (error.__class__.__name__, error)], event)
        text = json.dumps(output) if output is not None else None
    except BaseException:
        text = FALLBACKS["PreToolUse" if event == "PreToolUse" else None]
    if text is not None:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
