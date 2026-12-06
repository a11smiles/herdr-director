"""Time each row of Codex's full matrix run and print the run's timing table (#2103). Run through row-timing:

row-timing run --record <file> [--output <file>] --row <id> -- <command...>
row-timing table --record <file>

run opens the record first, then reads the clock (current_time, UTC, to the second) before and after the row's
command, runs the command exactly as given from the current folder, its standard input inherited, appends one JSON
line to the record, {"id", "start", "end", "wallSeconds", "exit"}, and exits with the command's own exit code, which
the line's exit holds (#2104). Without --output the command's output and error are inherited; with it, both go through
one pipe, are copied to that file (made mode 0600, truncated, never through a link) and passed on to this process's
standard output, so a caller that wraps run keeps the row's own output and exit apart from its own. A command that
can't start is recorded too, with one line on stderr naming the row, and exits 127. The record is opened append-only,
never through a link, and made mode 0600; each line is one write. Wall seconds are the monotonic clock's difference,
rounded to whole seconds. run times a row; it never chooses, filters or retries one.

table reads the matrix ids from the current folder's .process/project.json (the run's checkout at the train head) and
prints a Markdown table with one line per matrix row: its id, start, end and wall seconds. Timed rows come first,
slowest first, equal wall times by id; a row with no record (BLOCKED before it ran) shows unknown in each cell and
follows them, by id.

Exit codes: run, the command's own (127 when it can't start); table, 0. Both exit 2, with one line on stderr and
nothing recorded or printed, for a bad argument (USAGE), a row id not of a matrix id's form (ROW_ID), no command, a
record that can't be opened, a project.json with no matrix, a record line that isn't one run writes, or an id
recorded twice or not in the matrix.
"""
import datetime
import json
import os
import re
import runpy
import subprocess
import sys
import time

_process_dir = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
if os.path.basename(_process_dir) != ".process" or os.path.isfile(os.path.join(_process_dir, "release-manifest.json")):
    sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
    from train_project import project_file
else:
    def project_file(scripts):
        # A matrix scratch checkout copies this command and its wrapper as a pair.
        return os.path.join(os.path.dirname(scripts), "project.json")

USAGE = ("usage: row-timing run --record <file> [--output <file>] --row <id> -- <command...> | "
         "row-timing table --record <file>")
ROW_ID = re.compile(r"[a-z0-9][a-z0-9-]*")  # qa-matrix.py's ROW_ID
PROJECT = os.path.join(".process", "project.json")
FIELDS = {"id", "start", "end", "wallSeconds", "exit"}
HEADER = ["| Row | Start | End | Wall seconds |", "| --- | --- | --- | --- |"]
UNKNOWN = "unknown"
CANT_START = 127
RECORD_FLAGS = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW
OUTPUT_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW


class Refusal(Exception):
    """A bad argument or record: one line on stderr, exit 2, nothing recorded or printed."""


def current_time():
    """An aware UTC timestamp to the second; patched in-process by the tests, as qa-matrix.py's current_time is."""
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)


def monotonic():
    """The monotonic clock the wall time is measured on; patched in-process by the tests."""
    return time.monotonic()

# G5: L62 -> L63-L65 L192-L200
def split_output(rest):
    """(the --output file or None, the words after it) of the words after run's --record <file>."""
    if rest[:1] == ["--output"] and len(rest) >= 2:
        return rest[1], rest[2:]
    return None, rest

# G5: L69 -> L70-L72 L37-L37
def row_of(rest):
    """The row id of `--row <id> -- ...`, or a Refusal when it isn't of a matrix id's form (ROW_ID)."""
    if not ROW_ID.fullmatch(rest[1]):
        raise Refusal("row-timing: the row id isn't a matrix id: %s" % json.dumps(rest[1]))
    return rest[1]

# G5: L76 -> L77-L79
def command_of(rest):
    """The command after `--row <id> --`, or a Refusal when there is none."""
    if len(rest) == 3:
        raise Refusal("row-timing: no command after --")
    return rest[3:]

# G5: L83 -> L84-L89 L192-L200
def run_arguments(args):
    """("run", record, row, command, output) for run's arguments, or None when they aren't run's form."""
    if len(args) < 4 or args[1] != "--record":
        return None
    output, rest = split_output(args[3:])
    if len(rest) < 3 or rest[0] != "--row" or rest[2] != "--":
        return None
    return "run", args[2], row_of(rest), command_of(rest), output

# G5: L93 -> L94-L96 L294-L298
def table_arguments(args):
    """("table", record, None, None, None) for table's arguments, or None when they aren't table's form."""
    if len(args) != 3 or args[1] != "--record":
        return None
    return "table", args[2], None, None, None


def arguments(args):
    """(action, record, row, command, output), or Refusal before anything is opened or run."""
    found = run_arguments(args) if args[:1] == ["run"] else table_arguments(args) if args[:1] == ["table"] else None
    if found is None:
        raise Refusal(USAGE)
    return found


def open_output(output):
    """The --output file, opened for writing (mode 0600, truncated, never through a link), or None without one."""
    if output is None:
        return None
    try:
        return os.fdopen(os.open(output, OUTPUT_FLAGS, 0o600), "wb")
    except OSError as error:
        raise Refusal("row-timing: the output file can't be opened: %s" % error.strerror)


def execute(command, copy):
    """Runs the command; with `copy`, its output and error go through one pipe to `copy` and to standard output."""
    keep = slot_descriptors()
    if copy is None:
        return subprocess.call(command, pass_fds=keep)
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, pass_fds=keep)
    passed = getattr(sys.stdout, "buffer", None)
    for chunk in iter(lambda: process.stdout.read(65536), b""):
        copy.write(chunk)
        if passed is not None:
            passed.write(chunk)
        else:
            sys.stdout.write(chunk.decode("utf-8", "replace"))
        sys.stdout.flush()
    process.stdout.close()
    return process.wait()

# G5: L136 -> L137-L143
def admission_module(scripts, name):
    """The configured admission module inside the protected kit scripts directory."""
    if name is None:
        return None
    if isinstance(name, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*\.py", name):
        module = os.path.join(scripts, name)
        if os.path.realpath(module) == module and os.path.isfile(module):
            return module
    raise Refusal("row-timing: heavyRuns.admissionModule must name a regular Python file in the kit scripts directory")

# G5: L147 -> L148-L160; L160 -> L119-L122,L155-L160
def slot_descriptors():
    """Descriptors the native wrapper has authenticated for this row."""
    if not os.environ.get("HEAVY_LOCK_HOLDER"):
        return ()
    scripts = os.path.dirname(os.path.realpath(__file__))
    try:
        root = os.path.dirname(os.path.dirname(project_file(scripts)))
    except ValueError as error:
        raise Refusal(str(error)) from error
    project = read_project(root)
    wrapper = admission_module(scripts, (project.get("heavyRuns") or {}).get("admissionModule"))
    if wrapper is None:
        return ()
    lane = runpy.run_path(wrapper)
    try:
        with lane["inherited_slots"]() as slots:
            return tuple(slot.fileno() for slot in slots)
    except lane["Failure"]:
        return ()  # Pass no inherited descriptors when authentication fails.

# G5: L164 -> L165-L169 L43,L165-L169,L199
def open_record(record):
    """Open the record for append, refusing a symlink at its final filename and creating it with mode 0600 (row-timing.py:43,165–169)."""
    try:
        descriptor = os.open(record, RECORD_FLAGS, 0o600)
    except OSError as error:
        raise Refusal("row-timing: the record can't be opened: %s" % error.strerror)
    return os.fdopen(descriptor, "a", encoding="utf-8")

# G5: L173 -> L174-L178 L42-L42
def attempt(row, command, copy):
    """The command's exit code, or CANT_START, with one line on stderr naming the row, when it can't start."""
    try:
        return execute(command, copy)
    except OSError as error:
        print("row-timing: row %s can't start: %s" % (row, error.strerror), file=sys.stderr)
        return CANT_START

# G5: L182 -> L183-L187
def timed_entry(row, command, copy):
    """(the record's line for one attempt of the command, timed on current_time and monotonic, its exit code)."""
    start, began = current_time(), monotonic()
    code = attempt(row, command, copy)
    end, wall = current_time(), round(monotonic() - began)
    return json.dumps({"id": row, "start": start.isoformat(), "end": end.isoformat(), "wallSeconds": wall,
                       "exit": code}) + "\n", code

# G5: L191 -> L192-L200 L42-L42
def run(record, row, command, output=None):
    """Times the row's command into the record; returns its exit code (CANT_START when it can't start)."""
    with open_record(record) as out:
        copy = open_output(output)
        try:
            text, code = timed_entry(row, command, copy)
        finally:
            if copy is not None:
                copy.close()
        out.write(text)
    return code

# G5: L204 -> L205-L209
def read_project(root="."):
    """The checkout's project.json; a Refusal when it can't be read as JSON."""
    try:
        with open(os.path.join(root, PROJECT), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        raise Refusal("row-timing: %s has no matrix" % PROJECT)

# G5: L213 -> L214-L217
def matrix_ids():
    """The ids of the project's matrix; a Refusal when it has no matrix of objects with ids."""
    try:
        return [entry["id"] for entry in read_project()["matrix"]]
    except (KeyError, TypeError):
        raise Refusal("row-timing: %s has no matrix" % PROJECT)

# G5: L221 -> L222-L225
def iso_time(text):
    """The ISO 8601 time `text` names, or None when it isn't text in that form."""
    try:
        return datetime.datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None

# G5: L229 -> L230-L231
def utc(text):
    """True for an ISO 8601 time with a zero UTC offset, as run writes it."""
    value = iso_time(text)
    return value is not None and value.utcoffset() == datetime.timedelta(0)

# G5: L235 -> L236-L240
def record_lines(record):
    """The record's lines, or a Refusal when it can't be read."""
    try:
        with open(record, encoding="utf-8") as f:
            return f.read().splitlines()
    except (OSError, UnicodeDecodeError):
        raise Refusal("row-timing: the record can't be read")

# G5: L244 -> L245-L248
def json_line(text):
    """The line's JSON value, or None when it isn't JSON."""
    try:
        return json.loads(text)
    except ValueError:
        return None

# G5: L252 -> L253-L253 L39-L39 L192-L200
def has_fields(entry):
    """Whether `entry` is an object with exactly run's keys, FIELDS."""
    return isinstance(entry, dict) and set(entry) == FIELDS

# G5: L257 -> L258-L258
def whole_seconds(value):
    """Whether `value` is a whole number of seconds, an int at least 0 (never a bool or a float)."""
    return type(value) is int and value >= 0

# G5: L262 -> L263-L264
def written_by_run(entry):
    """Whether `entry` is a line run writes: its keys, UTC start and end, whole wall seconds and an int exit."""
    return (has_fields(entry) and utc(entry["start"]) and utc(entry["end"]) and whole_seconds(entry["wallSeconds"])
            and type(entry["exit"]) is int)

# G5: L268 -> L269-L279
def timed_rows(record, ids):
    """The record's lines by id, each checked against what run writes, the matrix and the other lines."""
    rows = {}
    for number, text in enumerate(record_lines(record), 1):
        entry = json_line(text)
        if not written_by_run(entry):
            raise Refusal("row-timing: record line %d isn't one row-timing run writes" % number)
        if entry["id"] not in ids:
            raise Refusal("row-timing: record line %d names a row the matrix doesn't hold" % number)
        if entry["id"] in rows:
            raise Refusal("row-timing: record line %d times row %s again" % (number, entry["id"]))
        rows[entry["id"]] = entry
    return rows

# G5: L283 -> L284-L284
def slowest_first(rows):
    """The timed rows' entries, slowest first, equal wall times by id."""
    return sorted(rows.values(), key=lambda entry: (-entry["wallSeconds"], entry["id"]))

# G5: L288 -> L289-L289
def untimed(ids, rows):
    """The matrix ids with no record line, by id."""
    return sorted(row for row in ids if row not in rows)


def table(record):
    """The table's lines: the header, the timed rows slowest first (equal walls by id), then the rest by id."""
    ids = matrix_ids()
    rows = timed_rows(record, ids)
    return HEADER + ["| %s | %s | %s | %d |" % (entry["id"], entry["start"], entry["end"], entry["wallSeconds"])
                     for entry in slowest_first(rows)] + ["| %s | %s | %s | %s |" % (row, UNKNOWN, UNKNOWN, UNKNOWN)
                                                          for row in untimed(ids, rows)]


def main(args):
    try:
        action, record, row, command, output = arguments(args)
        if action == "run":
            return run(record, row, command, output)
        print("\n".join(table(record)))
        return 0
    except Refusal as refusal:
        print(refusal, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
