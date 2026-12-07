"""Kit module of run-cleanup: `register(kind, name, by)` records a temporary resource the current run made.

The run id is `PROCESS_RUN_ID`, which `run-cleanup start` prints. `register` appends one JSON line
`{"kind", "name", "created_by", "at"}` to `$TMPDIR/process/runs/<run id>/resources.jsonl`, through O_APPEND in one write
call, so concurrent writers never interleave. It returns False and writes nothing when `PROCESS_RUN_ID` is unset or
project.json has no `cleanup` key (a script run outside a loop is unaffected), True after it wrote the line, and raises
ValueError, writing nothing, for a run id that isn't `[0-9A-Za-z-]+`, a kind that isn't `[a-z0-9-]+` and configured in
`cleanup.kinds`, a run folder that doesn't exist, or a name or `by` that is empty, over 512 characters, or holds a
character below U+0020, U+007F, U+2028 or U+2029. The project values come from ../project.json beside this file.
"""
import datetime
import json
import os
import re
import tempfile

HERE = os.path.dirname(os.path.realpath(__file__))
PROJECT_FILE = os.path.join(os.path.dirname(HERE), "project.json")
if os.path.isfile(os.path.join(os.path.dirname(HERE),"release-manifest.json")) or os.path.basename(os.path.dirname(HERE))!=".process":
    import sys
    sys.path.insert(0,HERE)
    from train_project import project_file
    PROJECT_FILE=project_file(HERE)
RUN_ID = re.compile(r"[0-9A-Za-z-]+")
KIND = re.compile(r"[a-z0-9-]+")
TEXT_LIMIT = 512
SEPARATORS = "  \x7f"


def text_problem(value, what):
    """Why `value` can't be a registered name or author (None when it can)."""
    if not isinstance(value, str) or not value:
        return "%s must be a non-empty string" % what
    if len(value) > TEXT_LIMIT:
        return "%s is over %d characters" % (what, TEXT_LIMIT)
    if any(ord(c) < 0x20 or c in SEPARATORS for c in value):
        return "%s holds a control or line-separator character" % what
    return None


def temp_base():
    """$TMPDIR, or the system's temporary folder."""
    return os.environ.get("TMPDIR") or tempfile.gettempdir()


def runs_folder(run_id):
    """$TMPDIR/process/runs/<run id>, the folder `run-cleanup start` makes."""
    return os.path.join(temp_base(), "process", "runs", run_id)


def now():
    """The clock, as UTC RFC 3339 with microseconds."""
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def configured_kinds():
    """The kind names of project.json's cleanup.kinds, or None when project.json has no cleanup key."""
    try:
        with open(PROJECT_FILE, encoding="utf-8") as f:
            project = json.load(f)
    except (OSError, ValueError) as error:
        raise ValueError("%s can't be read as JSON: %s" % (PROJECT_FILE, error))
    if not isinstance(project, dict) or "cleanup" not in project:
        return None
    kinds = project["cleanup"].get("kinds") if isinstance(project["cleanup"], dict) else None
    if not isinstance(kinds, dict):
        raise ValueError("cleanup.kinds must be an object")
    return set(kinds)


def register(kind, name, by):
    """Append the resource to the run's registry; False when there is no run or no cleanup key, else True."""
    run_id = os.environ.get("PROCESS_RUN_ID")
    if not run_id:
        return False
    kinds = configured_kinds()
    if kinds is None:
        return False
    if not RUN_ID.fullmatch(run_id):
        raise ValueError("PROCESS_RUN_ID is not a run id")
    if not isinstance(kind, str) or not KIND.fullmatch(kind) or kind not in kinds:
        raise ValueError("kind is not configured in cleanup.kinds")
    for value, what in ((name, "name"), (by, "by")):
        problem = text_problem(value, what)
        if problem:
            raise ValueError(problem)
    folder = runs_folder(run_id)
    if not os.path.isdir(folder):
        raise ValueError("run folder %s does not exist; run `run-cleanup start`" % folder)
    line = json.dumps({"kind": kind, "name": name, "created_by": by, "at": now()}) + "\n"
    descriptor = os.open(os.path.join(folder, "resources.jsonl"), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(descriptor, line.encode("utf-8"))
    finally:
        os.close(descriptor)
    return True
