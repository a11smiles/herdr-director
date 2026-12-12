"""PreToolUse hook core (Agent): refuse a developer dispatch unless the brief's one `Task: #NNN` line names a task whose
configured Status is open (#501, N5 b, N6 B). Run through launch.sh dispatch-status block.

A call acts only when tool_name is exactly Agent and subagent_type is a string ending in -developer; any other input,
unreadable input included, exits 0 silently, so a fault here blocks developers only (N5 b). The Status comes from
lib/board.py through gh, with one attempt under a 5-second deadline. A refusal exits 2 with one line on stderr.

The project's tracker owner and number, its Status field's name and its repository slug are .process/project.json's
tracker.owner, tracker.number, tracker.statusField and repository.slug, read from $CLAUDE_PROJECT_DIR. With no project.json, or no tracker or no
repository key, the call passes silently (the project has no board to check); a project.json that is there but unusable
refuses the call.
Optional tracker.openStatuses is a list of exact status strings; an empty list
allows no status and absence skips task parsing and gh. Wrong types name the key
and block. Input fields are tool_name, tool_input.subagent_type and prompt.
CLAUDE_PROJECT_DIR falls back to the repository holding this hook. Project JSON
is bounded regular strict UTF-8. gh stdout JSON, stderr, exit and timeout are inputs.

Tests only: DISPATCH_STATUS_DEADLINE_SECONDS shortens the deadline (a value that isn't a finite number from 0 to
DEADLINE_SECONDS is ignored). It can only reduce what's allowed.

It reads stdin and gh (one query about the one issue); it writes only stderr.
"""
import importlib.util
import json
import os
import subprocess
import sys

# The hook library, loaded by path beside this file's real path; bytecode off first, so no __pycache__ is written.
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location(
    "library", os.path.join(os.path.dirname(os.path.realpath(__file__)), "lib", "library.py"))
library = importlib.util.module_from_spec(spec)
spec.loader.exec_module(library)
hookio = library.load("hookio")
board = library.load("board")

NO_PROJECT = "dispatch-status hook: can't read .process/project.json; blocking"
DEADLINE_SECONDS = 5.0
CLOSED = ("Complete", "Ready", "Needs Review", "Done")
NO_TASK = ("dispatch-status hook: a developer brief needs exactly one line that is only \"Task: #NNN\", the task's "
           "issue number; blocking")
NO_READ = "dispatch-status hook: can't read task #%d's Status; blocking"
START = "Run .claude/scripts/start-task.sh %d first."


def read_input():
    """The prompt of a developer Agent call ("" when it isn't a string), or None for any other input."""
    root = hookio.read_payload(sys)
    tool_input = root.get("tool_input") if root is not None else None
    if not isinstance(tool_input, dict) or root.get("tool_name") != "Agent":
        return None
    kind = tool_input.get("subagent_type")
    if not isinstance(kind, str) or not kind.endswith("-developer"):
        return None
    prompt = tool_input.get("prompt")
    return prompt if isinstance(prompt, str) else ""


def gh(*args):
    """gh's parsed JSON output; a gh that can't be run, a non-zero exit, the deadline or bad output raises."""
    done = subprocess.run(["gh", *args], capture_output=True, check=True,
                          timeout=hookio.deadline_seconds("DISPATCH_STATUS_DEADLINE_SECONDS", DEADLINE_SECONDS, os))
    return json.loads(done.stdout.decode("utf-8"))


class Unreadable(Exception):
    """.process/project.json is there but can't be used: the call is refused."""


def project_values():
    """(tracker owner, number as text, repository slug, open statuses), or None
    when an optional capability is absent. Shared bounded project-file errors and
    unusable required board fields raise Unreadable; invalid optional values name
    their key through ProjectError.
    """
    try:
        root = hookio.read_project(__file__, os)
    except hookio.ProjectError:
        raise Unreadable()
    tracker, repository = root.get("tracker"), root.get("repository")
    # With a tracker key, validate the repository before consuming optional tracker keys; without one, the check is
    # skipped silently whatever the repository holds (as on main).
    if "tracker" in root and repository is not None and (not isinstance(repository, dict)
                                                         or not isinstance(repository.get("slug"), str)
                                                         or "/" not in repository.get("slug", "")):
        raise Unreadable()
    statuses = hookio.project_value(root, "tracker.openStatuses", list)
    if "tracker" not in root or repository is None:
        return None
    if not isinstance(tracker, dict) or not isinstance(repository, dict):
        raise Unreadable()
    owner, number, slug = tracker.get("owner"), tracker.get("number"), repository.get("slug")
    field = tracker.get("statusField")
    if not (isinstance(owner, str) and owner and isinstance(number, int) and not isinstance(number, bool)
            and number > 0 and isinstance(slug, str) and "/" in slug and isinstance(field, str) and field):
        raise Unreadable()
    return (owner, str(number), slug, statuses, field) if statuses is not None else None


def refusal(number, project):
    """The refusal line for the task, or None when its Status allows the dispatch. project is what project_values() returned."""
    owner, board_number, repository = project[:3]
    try:
        status = (board.project_item(gh, owner, board_number, repository, number, project[4]) or {}).get("status")
    except Exception:  # gh missing, failed or past the deadline, or output of the wrong shape
        return NO_READ % number
    if status in project[3]:
        return None
    if status in CLOSED:
        return "Task #%d is %s, not open for development." % (number, status)
    if status is None:
        return "Task #%d has no Status. " % number + START % number
    return "Task #%d is %s. " % (number, status) + START % number


def main():
    prompt = read_input()
    if prompt is None:
        return
    try:
        project = project_values()
    except hookio.ProjectError as error:
        print("dispatch-status hook: %s; blocking" % error, file=sys.stderr)
        sys.exit(2)
    except Unreadable:
        print(NO_PROJECT, file=sys.stderr)
        sys.exit(2)
    if project is None:
        return
    number = hookio.task_number(prompt)
    line = NO_TASK if number is None else refusal(number, project)
    if line is not None:
        print(line, file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
