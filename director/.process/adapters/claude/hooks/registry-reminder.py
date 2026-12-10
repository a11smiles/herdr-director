"""PostToolUse hook core (Agent|SendMessage): remind the architect to keep the configured state and event log current,
naming the agent and whether it has a Running agents row. Run through registry-reminder.sh.

Inputs: CLAUDE_PROJECT_DIR, else this hook's repository, selects bounded regular
UTF-8 .process/project.json. Optional state.file selects the state file; absence
skips this reminder. Optional scripts.state supplies display-only command advice;
absence omits it. Wrong types yield one named context line and exit 0.
load(), strip_blank() and running_ids() read the
file the way state.py's load(), strip_blank() and table() do, and anything state.py would refuse is the general
reminder.

Stdin fields: tool_name; for Agent, tool_input.subagent_type and
tool_input.description plus tool_response.status and tool_response.agentId;
for SendMessage, tool_input.to. An Agent call that launched a background agent
(tool_response.status "async_launched") is named by its agentId; a
SendMessage call by tool_input.to. Either is matched exactly, untruncated, against the ID column of the Running agents
table only. Every echoed value is cut to LIMIT characters, with CR and LF replaced by spaces, for display only.

It reads project.json, stdin and the configured state file, never blocks and exits 0 on every ordinary error;
KeyboardInterrupt, SystemExit and GeneratorExit propagate, and the launcher still exits 0 with its generic note. Invalid project configuration produces one named context line. Missing state.file skips the reminder; missing scripts.state omits command advice and the logging suffix. Other input/state failures use the configured general reminder; a broken stdout is a silent exit 0.

Tests only: REGISTRY_REMINDER_FAULT names an exception to raise. An ordinary one turns a reminder into the general
one; KeyboardInterrupt ends the core, which the launcher turns into its generic note.
The hook has no write path.
"""
import importlib.util
import json
import os
import sys

# The hook library, loaded by path beside this file's real path; bytecode off first, so no __pycache__ is written. A
# load failure is stored and raised in main(): an ordinary one becomes the general reminder; KeyboardInterrupt,
# SystemExit and GeneratorExit propagate, and the launcher turns the failed core into its generic note.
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

RELATIVE = None
CAP = 64 * 1024
LIMIT = 200
TITLE = "# State"
SECTIONS = ("Session start", "Stack heads", "Running agents", "Retired agents", "Decision queue", "Next step",
            "Pointers")
COLUMNS = ("ID", "Role", "Task", "Since")
HEADER = ["| " + " | ".join(COLUMNS) + " |", "|" + "---|" * len(COLUMNS)]
TZ = ""
STATE_COMMAND = None
FALLBACK = "registry-reminder hook: context unavailable."


def configure():
    """Read only this hook's optional keys; keep the established full/short display forms."""
    global RELATIVE, TZ, STATE_COMMAND, FALLBACK
    project = hookio.read_project(__file__, os)
    RELATIVE = hookio.project_value(project, "state.file", str)
    command = hookio.project_value(project, "scripts.state", str)
    STATE_COMMAND = os.path.basename(command) if command is not None else None
    TZ = ("Log the event with %s log, which stamps the line from the clock." % STATE_COMMAND
          if command is not None else "")
    if RELATIVE is None:
        FALLBACK = ""
        return
    message = ("State: update %s with %s (agent-start, agent-stop, queue-add, queue-remove, set-section)."
               % (RELATIVE, command) if command is not None else "State: update %s." % RELATIVE)
    FALLBACK = message + (" " + TZ if TZ else "")


class Fallback(Exception):
    """The input or the configured state file (state.file) can't name a row: print the general reminder."""


def read_state():
    """The configured state file's text. Only a regular file of at most CAP bytes of strict UTF-8 is read."""
    path = os.path.join(hookio.project_dir(__file__, os, 5), RELATIVE)
    # hookio.open_regular: lstat, then an O_NONBLOCK | O_NOFOLLOW open and an fstat check (None: not regular).
    opened = hookio.open_regular(path, os)
    if opened is None:
        raise Fallback()
    f, status = opened
    with f:
        if status.st_size > CAP:
            raise Fallback()
        data = f.read(CAP + 1)
    if len(data) > CAP:
        raise Fallback()
    return data.decode("utf-8")


def load(text):
    """{section title: [body lines]}, as state.py's load() reads the file."""
    lines = text.splitlines()
    titles = [line[3:] for line in lines if line.startswith("## ")]
    if titles != list(SECTIONS) or not lines or lines[0] != TITLE:
        raise Fallback()
    starts = [i for i, line in enumerate(lines) if line.startswith("## ")]
    if any(line.strip() for line in lines[1:starts[0]]):
        raise Fallback()
    ends = starts[1:] + [len(lines)]
    return {title: strip_blank(lines[start + 1:end]) for title, start, end in zip(SECTIONS, starts, ends)}


def strip_blank(lines):
    while lines and not lines[0].strip():
        lines = lines[1:]
    while lines and not lines[-1].strip():
        lines = lines[:-1]
    return lines


def running_ids(sections):
    """The ID cells of the Running agents table, as state.py's table() reads it; an empty section has none."""
    body = sections["Running agents"]
    if not body:
        return set()
    if body[:2] != HEADER:
        raise Fallback()
    ids = set()
    for line in body[2:]:
        cells = line[2:-2].split(" | ") if line.startswith("| ") and line.endswith(" |") else []
        if len(cells) != len(COLUMNS):
            raise Fallback()
        ids.add(cells[0])
    return ids


def show(value):
    """A value for display: CR and LF become spaces, then it's cut to LIMIT characters."""
    return value.replace("\r", " ").replace("\n", " ")[:LIMIT]


def text(value):
    return isinstance(value, str) and value != ""


def agent_context(payload):
    response = payload.get("tool_response")
    if not isinstance(response, dict) or response.get("status") != "async_launched":
        return FALLBACK
    agent = response.get("agentId")
    tool_input = payload.get("tool_input")
    if not text(agent) or not isinstance(tool_input, dict):
        return FALLBACK
    kind, description = tool_input.get("subagent_type"), tool_input.get("description")
    if not text(kind) or not text(description):
        return FALLBACK
    if agent in running_ids(load(read_state())):
        return "State: %s has a Running agents row (%s, %s). %s" % (show(agent), show(kind), show(description), TZ)
    advice = ("run %s agent-start %s <role> <task> <since>. %s" % (STATE_COMMAND, show(agent), TZ)
              if STATE_COMMAND is not None else "add its row.")
    return "State: %s (%s, %s) has no Running agents row: %s" % (show(agent), show(kind), show(description), advice)


def send_context(payload):
    tool_input = payload.get("tool_input")
    to = tool_input.get("to") if isinstance(tool_input, dict) else None
    if not text(to):
        return FALLBACK
    if to in running_ids(load(read_state())):
        return "State: %s has a Running agents row. %s" % (show(to), TZ)
    advice = ("run %s agent-start <id> <role> <task> <since>. %s" % (STATE_COMMAND, TZ)
              if STATE_COMMAND is not None else "add its row.")
    return ("State: %s has no Running agents row (SendMessage `to` may be a name; rows are keyed by agent ID): if it "
            "is running, %s" % (show(to), advice))


def read_input():
    """The hook input from stdin: a JSON object in strict UTF-8."""
    payload = hookio.read_payload(sys)
    if payload is None:
        raise Fallback()
    return payload


def context():
    configure()
    if RELATIVE is None:
        return ""
    hookio.raise_fault("REGISTRY_REMINDER_FAULT", os)
    payload = read_input()
    tool = payload.get("tool_name")
    if tool == "Agent":
        return agent_context(payload)
    if tool == "SendMessage":
        return send_context(payload)
    return FALLBACK


def main():
    # Intentional nonblocking boundary for ordinary errors (Exception): return 0, project errors produce one
    # named context line, other errors use the current fallback (possibly empty). KeyboardInterrupt, SystemExit and
    # GeneratorExit propagate; the launcher still turns a failed core into its generic note and exit 0. Broken stdout
    # below is silent.
    try:
        if LOAD_ERROR is not None:
            raise LOAD_ERROR
        reminder = context()
    except Exception as error:
        reminder = ("registry-reminder hook: " + " ".join(str(error).split())
                    if LOAD_ERROR is None and isinstance(error, hookio.ProjectError) else FALLBACK)
    if not reminder:
        return 0
    try:
        sys.stdout.write(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse",
                                                            "additionalContext": reminder}}) + "\n")
        sys.stdout.flush()
    except BaseException:
        # A closed or broken stdout: point it at /dev/null so the flush at exit is silent too.
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), 1)
        except BaseException:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
