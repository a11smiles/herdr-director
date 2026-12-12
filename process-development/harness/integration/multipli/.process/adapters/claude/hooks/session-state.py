"""SessionStart hook core: print the configured state file as context, with its last-write time and age, then the
architect's coaching, .coaching/application-architect.md, then the DIRECTIVE to dispatch the session's own work. Run
through session-state.sh.

Inputs: no stdin fields. CLAUDE_PROJECT_DIR, or the repository holding this hook,
selects .process/project.json (bounded regular UTF-8 JSON). Optional state.file
selects the state path; absence skips state context. Optional scripts.state is
display-only missing-file advice; absence omits it. Wrong types produce one
context line and exit 0. State/coaching file contents and metadata, wall and
monotonic clocks, and the fault/deadline variables below retain their contracts.

It only reads, never blocks and always exits 0, because its job is context. A missing or unreadable file, or one over
CAP, is a one-line note. Files are read in CHUNK pieces within DEADLINE_SECONDS; when time runs out, the context
loaded so far is printed with a note. Any exception becomes a one-line note. The DIRECTIVE comes last except when invalid project configuration produces only its one-line diagnostic.

Tests only: SESSION_STATE_DEADLINE_SECONDS shortens the deadline (a value that isn't a finite number from 0 to
DEADLINE_SECONDS is ignored), and SESSION_STATE_FAULT names an exception to raise. Both can only reduce what's
loaded. The hook has no write path.
"""
import importlib.util
import json
import os
import sys
import time

# The hook library, loaded by path beside this file's real path; bytecode off first, so no __pycache__ is written. A
# load failure is stored and raised in main(), which turns it into the note: this hook never blocks.
try:
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location(
        "library", os.path.join(os.path.dirname(os.path.realpath(__file__)), "lib", "library.py"))
    library = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(library)
    hookio = library.load("hookio")
    LOAD_ERROR = None
except BaseException as error:
    LOAD_ERROR = error

COACHING = ".coaching/application-architect.md"
DIRECTIVE = ("Resume your existing assignment from its receipt. Route implementation decisions to the owning "
             "Director, who consults the Governor. Record application questions through the project backlog.")
CAP = 64 * 1024
CHUNK = 16 * 1024
DEADLINE_SECONDS = 2.0


class Note(Exception):
    """A missing (message None), unreadable or oversize file."""


class Timeout(Exception):
    """The hook ran out of time."""


DEADLINE = time.monotonic() + (DEADLINE_SECONDS if LOAD_ERROR is not None else
                               hookio.deadline_seconds("SESSION_STATE_DEADLINE_SECONDS", DEADLINE_SECONDS, os))


def check_time():
    if time.monotonic() >= DEADLINE:
        raise Timeout()


def age(seconds):
    """How long ago, in the largest two whole units: "under a minute", "5 min", "2 h 5 min", "1 d 1 h"."""
    minutes = int(seconds // 60)
    if minutes < 1:
        return "under a minute"
    if minutes < 60:
        return "%d min" % minutes
    if minutes < 24 * 60:
        return "%d h %d min" % divmod(minutes, 60)
    return "%d d %d h" % (minutes // (24 * 60), minutes % (24 * 60) // 60)


def not_regular(relative):
    return Note("%s isn't a regular file, so it wasn't loaded." % relative)


def over_cap(relative, size):
    return Note("%s is over the %d KiB cap (%d bytes), so it wasn't loaded." % (relative, CAP // 1024, size))


def read(relative):
    """(text, last-write time) of a project file, read in chunks; a missing, unreadable or oversize file raises a
    one-line note."""
    check_time()
    path = os.path.join(hookio.project_dir(__file__, os, 5), relative)
    try:
        # hookio.open_regular: lstat, then an O_NONBLOCK | O_NOFOLLOW open and an fstat check (None: not regular).
        opened = hookio.open_regular(path, os)
        if opened is None:
            raise not_regular(relative)
        f, status = opened
        with f:
            if status.st_size > CAP:
                raise over_cap(relative, status.st_size)
            data = b""
            while len(data) <= CAP:
                check_time()
                chunk = f.read(CHUNK)
                if not chunk:
                    break
                data += chunk
            if len(data) > CAP:
                raise over_cap(relative, len(data))
            return data.decode("utf-8", "replace"), status.st_mtime
    except FileNotFoundError:
        raise Note(None)
    except OSError as error:
        raise Note("Couldn't read %s: %s" % (relative, error.strerror or error.__class__.__name__))


def state():
    project = hookio.read_project(__file__, os)
    relative = hookio.project_value(project, "state.file", str)
    command = hookio.project_value(project, "scripts.state", str)
    if relative is None:
        return ""
    try:
        text, written = read(relative)
    except Note as note:
        return note.args[0] or ("No %s yet" % relative +
                               ("; write it with %s." % command if command is not None else "."))
    return "%s, last written %s (%s ago):\n\n%s" % (relative, time.strftime("%H:%M:%S", time.localtime(written)),
                                                    age(time.time() - written), text)


def coaching():
    try:
        text, _ = read(COACHING)
    except Note as note:
        return note.args[0] or "No %s." % COACHING
    return "Coaching, %s:\n\n%s" % (COACHING, text)


def join(parts):
    """The parts with one blank line between them."""
    text = ""
    for part in parts:
        text += ("" if not text else "\n" if text.endswith("\n") else "\n\n") + part
    return text


def context():
    """The configured state file, then the architect's coaching; on a timeout, what was loaded and a note. The
    DIRECTIVE comes last."""
    if os.path.isfile("/run/process-guidance/instructions.json"):
        return "Run process-director resume. Read the pending action and its recorded stage budget."
    if os.path.isfile("/run/process-grant/guidance/worker.md"):
        return "Resume the existing receipt. Read /run/process-grant/guidance/worker.md. " + DIRECTIVE
    hookio.raise_fault("SESSION_STATE_FAULT", os)
    parts = []
    try:
        for part in (state, coaching):
            parts.append(part())
    except Timeout:
        parts.append("session-state hook ran out of time (%g s), so the rest of the context wasn't loaded."
                     % hookio.deadline_seconds("SESSION_STATE_DEADLINE_SECONDS", DEADLINE_SECONDS, os))
    parts.append(DIRECTIVE)
    return join(parts)


def main():
    # Every exception, BaseException included, becomes a one-line note: this hook never blocks.
    try:
        if LOAD_ERROR is not None:
            raise LOAD_ERROR
        text = context()
    except BaseException as error:
        note = "session-state hook couldn't load the context (%s: %s)." % (
            error.__class__.__name__, " ".join(str(error).split()))
        text = note if LOAD_ERROR is None and isinstance(error, hookio.ProjectError) else join([note, DIRECTIVE])
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
