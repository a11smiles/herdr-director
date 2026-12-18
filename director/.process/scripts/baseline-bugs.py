"""File a Bug and a Task child per failing test for each baseline failure that no open Bug tracks. Run through baseline-bugs:
usage: baseline-bugs --detail <baseline-compare --json file> [--json <file>]

This docstring is the script's only definition: its usage, inputs, order of a run, output lines, checks, run folder,
gh call bound and exit codes.

Inputs
- --detail <file>: baseline-compare's --json file (its detail.json): train_head (40 hex digits); main_sha and
  main_evidence (a 40-digit commit and a folder, or both null when main wasn't rerun); rows, each {id, verdict, tests,
  reason, recorded, bugs} with verdict BASELINE, NEW, TRAIN-ONLY, UNSETTLED or EXEMPT, tests a list of names, and bugs a
  {test: number or null} map on a BASELINE row (null or absent on any other). Only the tests a BASELINE row's bugs maps
  to null (baseline-compare's `no open Bug`) are worked. main_sha and main_evidence are needed only when one exists,
  and each such row id must be in the project's matrix.
- --json <file>: where the full detail goes (default: detail.json in the run folder, below).
- The project's values, all from .process/project.json beside this script's folder, never from the script:
  baselineBugs (milestone, status, bugKind, taskKind, bugTemplate, taskTemplate, taskLane, taskBudgetMinutes),
  labels.streamDefault, scripts.newIssue (the project's issue-creation command; its folder holds new_issue.py),
  streamTests.manifest and streamTests.pathBase, tracker.iterationField, baselineCompare (and what baseline-compare
  reads: repository.slug, repository.defaultBranch, baselineCompare.bugLabel, labels.type, the matrix with each row's
  command and failures path), tracker.owner, number, statusField and statuses, labels.area and labels.stream. Field
  and option IDs are looked up by name once per run; none is written here or stored.
- The environment of the caller. TMPDIR must name a folder.

Order of a run
1. Local checks (arguments, project values, the detail, the templates); no gh or git call.
2. Recovery read of the run folder: every earlier journal-<k>.json with its new-issue-<k>.out and .err.
3. Query 1, one batched GraphQL query with aliases (a further query only past 20 aliases or when a search needs
   another page): the project lookup (set_status.PROJECT_SELECTION), the Iteration field
   (new_issue.ITERATION_SELECTION), one search for the newest open Bug of each stream, a Bug-marker and a Task-marker
   search for each (row, test), and each recovered issue's fields (new_issue.ISSUE_SELECTION).
4. Query 2: the fields of each cited Bug and of each Task found by its marker.
5. Placement checks of every cited or found issue; finishing of recovered issues.
6. One `<scripts.newIssue> --many <run folder>/many-<k>.json` run, handed the lookups of query 1, for everything
   still to file.
7. Output, the detail file and state.json.

Identity and no duplicates. A Bug body ends with one line `<!-- baseline-bug row=<id> test=<name> -->` for each test it
covers and a Task body with `<!-- baseline-task row=<id> test=<name> -->`; the name has each control character, each
backslash and every `--` (so `-->` too) written as an escape. A search (`repo:<slug> is:issue is:open label:"<bugLabel>"
"<marker>"` for a Bug, the same without the label for a Task, the text cut as baseline-compare cuts a test name: quotes
and control characters as spaces, the last 200 characters) finds the open issues; one counts only when its body holds the
exact marker line (checked here, never trusted from the search). A test with such a Bug is cited: the Bug its Task is
already under, else the lowest-numbered one that holds fewer than 10 Tasks; a cited Bug's test with no such Task gets a
Task under it. A test whose Bugs all hold 10 Tasks is filed in a new Bug, never as an eleventh Task. Searches are read completely: an alias whose issueCount
exceeds the nodes read is read on, 100 a page, from pageInfo.endCursor; a search whose issueCount is over 1,000, or whose
pages end before the nodes read equal issueCount, can't be read completely, so the run files nothing and exits 3.

Streams and labels. A test's file is the part of its name before the first ` > `; the file and the manifest's
`assignments[].files` are made POSIX paths with `./` parts and doubled slashes removed, a file under
streamTests.pathBase has that folder and its slash removed, and the result is compared exactly to the manifest's files;
the assignment's stream names the label of labels.stream that ends with it. A file outside the base, or one no
assignment lists (every .NET name), takes labels.streamDefault. A row's tests are grouped by stream: one Bug per
(row, stream) group, and one more for each further 10 tests of the group (an agent files no more than 10 Tasks under
one Bug, new_issue.TASK_LIMIT; such a Bug's title ends `, part <k> of <m>`). The area labels come from the newest open Bug of the stream (`... label:"<stream>" sort:created-desc`,
first 1): its labels that are in labels.area. No open Bug in the stream, or a newest open Bug with none of
labels.area, is reported (exit 2), never guessed, and only the stream label is set.

The Bug (one entry of the --many file per group, covering the group's tests that have no open Bug): title `Baseline:
<row id> fails on <defaultBranch> (<n> tests)`, kind baselineBugs.bugKind, the milestone, the stream label and the area
labels (new-issue adds the bug label and computes the iteration, current + 2 of the Iteration field). The body is
bugTemplate's fenced block filled in code: What happened `Row <row id> fails on <defaultBranch> at <main sha>.`; Steps
to reproduce the row's matrix command, shell-quoted, run at the main sha; Expected behavior `Row <row id> passes.`; Actual
behavior the failing test names; Environment; Evidence, an excerpt of at most 60 lines from the row's main report (the
lines naming a failing test, else the last lines, each cut at 300 characters, fenced) and, for each test, `Test added in:
<sha> (the commit that added this test, not the commit that broke it)`; then the marker lines. `Test added in` is the first
line of `git -C <repository root> log -S<test name> --reverse --format=%H <main sha>`, the test name as baseline-compare
names it: -S matches a substring, so the commit is the first one that changes the count of that text, which for a name
contained in another test's name can be the other test's commit; no other name is searched; no commit is `Test added in:
not found`. An unreadable report is `excerpt unavailable: <why>`.

The Tasks (one entry per test with no open Task, after its Bug's, with --parent the cited Bug's number or `@<k>`, the
entry of the Bug filed earlier in the run): title `<test> passes on <defaultBranch>` (at most 256 characters, its last
256 kept), kind baselineBugs.taskKind, the same labels. The body is taskTemplate's fenced block: Outcome `<test> passes
on <defaultBranch>`; three criteria (the test fails at the main sha as recorded: red first; the fix weakens, skips or
deletes no assertion; the row passes) and the template's ticking paragraph word for word; Area; Context with the parent,
`Lane: <baselineBugs.taskLane>`, `Budget: <baselineBugs.taskBudgetMinutes> minutes`, one branch from the default branch and
the source; the marker. These bodies are starting points the business analyst refines.

Placement. Every issue the run names, filed, recovered, cited or found by marker, is expected to have Status
baselineBugs.status and the Iteration current + 2 (a Task's is its Bug's), type, labels (the stream label and the area
labels its (row, test) maps to; a Bug's also baselineCompare's bugLabel), milestone and, for a Task under a cited Bug,
that Bug as parent (another parent is a placement mismatch). A Task found by its marker whose test has no cited Bug
(its parent, closed or none, can't be the Bug the run would file) is refused before the child runs: `#<t> Parent is
<parent>, not the Bug this run files for <test>; nothing filed for that test` (exit 3), and the run files neither a Bug
nor a Task for that test; the rest is still filed. The current iteration is the one whose start
is on or before today and whose start plus duration is after today, in start-date order, completed ones counted
(new_issue.current_iteration); a date in none, or fewer than two iterations after the current one, is exit 1 before any
create. A cited or found issue that differs is reported and gets no Task under it; the run still files the rest and
exits 3. Filed issues are read back by new-issue (exit 3 on a difference) and their printed Status and Iteration lines
are checked here too. Recovered issues are checked after they are finished.

Recovery. The run folder is $TMPDIR/process/baseline-bugs/<main sha>/ (mode 0700), so a rerun on the same main resumes.
Kept for recovery: journal-<k>.json (each entry's title, kind, row, tests, markers, parent, labels, milestone and body
SHA-256, written atomically before the child runs, after its out and err files are opened), new-issue-<k>.out and .err
(the child's stdout and stderr, which hold each `Created #<n>: <url>` line as soon as the issue exists; a journal with no
out file never started its child, so every entry of it is filed again), journal-<k>.end (the child's exit code, written
atomically after it exits), many-<k>.json (the child's input), state.json (a summary, `resumable` after a rate limit),
detail.json and errors.log. Temporary, removed on every exit, 130 included: the body files and each atomic write's
temporary file. new-issue prints and flushes each entry's `Iteration: <title> (rule: <rule>)` line just before its
`gh issue create`, and nothing between that line and the create can make an issue (new_issue.new_issue prints the
blocker-removal lines and computes the expected fields there, all local), so the out file holds each create-attempt
boundary. The j-th Created line is entry j, and so is the j-th Iteration line; an entry with a Created line is created;
an entry with neither line never reached its create and is filed again; with an end record of exit 0, 1 or 2 an entry
without a Created line was not created; any other entry with an Iteration line but no Created line (no end record, or
exit 3, 75 or a signal) is unresolved, since a create may have been sent. A rerun never files an unresolved entry: its marker is searched, found it
is adopted as created, not found it is refused (exit 3). A created issue is confirmed by its body holding its entry's
marker lines, then finished when its assignment is incomplete (set_status.set_status for an unset Status, the Iteration
mutation, GraphQL addSubIssue for a missing parent), read back once more, and checked as above. A wrong type, label set
or milestone is not edited: exit 3 naming the issue and field.

Output (stdout, at most 40 lines: one line per row and a final summary line; nothing prints a log, diff or command
output; the child's output goes only to its files). Every printed line, stderr's too, has each control character
written as an escape and each backslash doubled (baseline-compare's `escaped`), so no name makes a second line.
- `<row id>: #<b> filed|cited[, #<b> filed|cited]...; Tasks #<t>[, #<t>]...|none; baseline (fails on main <sha>): <tests>
  — #<b>[, #<b>]...`: one line per row, then these suffixes where they apply:
- `; no area label (no open Bug in <stream>)`, `; no area label (#<n>, the newest open Bug in <stream>, has none)`,
  `; Test added in not found for <tests>`, `; excerpt unavailable: <why>` and `; placement: #<n> <Field> is <actual>`.
- `baseline-bugs: <n> more lines, see <detail file>`: with more than 39 row lines, the first 38 print.
- `baseline-bugs: <r> rows: <b> Bugs filed, <c> cited, <t> Tasks filed; iteration <title>; run folder <path>; detail <path>`:
  the last line.
- `baseline-bugs: no row has a test with no open Bug`: when there is nothing to work (exit 0, no gh call).
- `baseline-bugs: <key> is missing from project.json; the capability is off`: the first missing key of baselineBugs,
  its eight keys, labels.streamDefault, scripts.newIssue, streamTests.manifest, streamTests.pathBase,
  tracker.iterationField and baselineCompare (exit 0, no gh or git call).

stderr (one line each, at most 40, then `baseline-bugs: <n> more lines, see <errors.log>`; the rest are in errors.log):
- `usage: baseline-bugs --detail <baseline-compare --json file> [--json <file>]` (exit 1).
- Exit 1, bad arguments or config, `baseline-bugs: <what>`: `--detail <file> can't be read: <why>`, `--detail <file> is not
  a JSON object`, `detail <key> <reason>`, `detail row <id>: <reason>`, `project.json's <key> must be <what>`,
  `<template> can't be used: <why>`, `<manifest> can't be read: <why>`, `TMPDIR is unset or not a folder`, `the run
  folder <path> can't be made: <why>`, `<date> is in no iteration of the project's Iteration field`, `the Iteration
  field has fewer than two iterations after the current one (<title>); nothing filed`, and the --json file checks
  (`--json <file> is a folder`, `--json <file>: its folder doesn't exist`, `--json <file>: its folder can't be written`).
- Exit 2, done but something needs an agent: the suffixes above (an area label, a `Test added in` or an excerpt).
- Exit 3, a call failed or its output has the wrong shape: `baseline-bugs: gh <command> failed (exit <n>): <gh's
  stderr>`, `baseline-bugs: unexpected gh output: <what>`, `baseline-bugs: git log failed (exit <n>)`, `baseline-bugs: git can't start: <why>`,
  `baseline-bugs: the search for <marker> has <n> results, more than can be read (1,000); nothing filed`,
  `baseline-bugs: the search for <marker> ended before its <n> results were read; nothing filed`,
  `baseline-bugs: "<title>" may have been created; search the repository for <marker>, then delete <journal file> to file
  it again`, `baseline-bugs: #<n> <Field> is <actual>, expected <expected>`, `baseline-bugs: #<n> doesn't hold the marker
  of "<title>"`, `baseline-bugs: finishing #<n> failed: <why>`, `baseline-bugs: new-issue exited <code> on entry <i>
  ("<title>"): <first stderr line>`, `baseline-bugs: new-issue printed <n> Created lines for <m> entries`,
  `baseline-bugs: <file> can't be written: <why>; created: #<n>[, #<n>]...`, `baseline-bugs: <file> can't be read:
  <why>`, `baseline-bugs: #<t> Parent is <parent>, not the Bug this run files for <test>; nothing filed for that test`
  and, when the child's out or err file can't be opened (no journal is published, nothing is filed) or the --json
  report or detail.json can't be written at the end, `baseline-bugs: <file> can't be written: <why>` (a run already
  exiting 75 prints it and still exits 75).
- Exit 75: `baseline-bugs: rate limited; state saved in <state file>; rerun to resume`.
- Exit 130: `baseline-bugs: interrupted`.

gh: every call, this script's and the child's, goes through set_status.py's gh, graphql or run; none is `gh project
item-list`, `gh project view` or `gh project field-list`. Reads are batched GraphQL with aliases. The most gh calls one
run makes: with M the (row, test) pairs worked, S their distinct streams, R the recovered entries (created, adopted or
unresolved), C the cited Bugs and found Tasks, B the Bug entries and T the Task entries written to the --many file
(attempted, whether or not they succeed), K the repository's open milestones and P the extra search pages (at most 9
per search alias, so P <= 9 * (S + 2M)): ceil((2 + S + 2M + R) / 20) + P for query 1, ceil(C / 20) for query 2, at
most 8 per recovered issue to finish it (the Status 5, the Iteration 2, the parent 1) plus ceil(R / 20) to read the
finished ones back, and the child's 10 per Bug entry and 11 per Task entry (its validate query, create, Question-rule
read, item read, item add, Status edit, Status read-back, item read, Iteration mutation, fields read-back, and for a
Task its parent's fields read) plus (B + T) * (ceil(K / 100) - 1) milestone pages, plus, when B > 0, the child's one
paged read of the project's I items (ceil(I / 100) calls, once, before the first Bug is placed: a Bug goes to the first
iteration with room), plus one Iteration-field read when B + T > 0 to verify the calendar from query 1.
The child reuses query 1's project lookup. A failed or refused entry stops the child after a prefix of its calls
and no later entry makes any, so attempted entries bound every path. A rate limit (gh's exit 75 or its text, in this
script's calls or in the child's exit 75) ends the run at once: the journal, out and end records are on disk,
state.json says `resumable`, and the exit is 75.

Exit codes: 0 done, nothing wrong (every eligible test filed or cited and every check equal, nothing to work, or the
capability is off); 1 bad arguments or config; 2 done, something found that needs an agent (no area label, no `Test added
in`, no excerpt); 3 a gh, git or command call failed or returned output of the wrong shape (any child exit but 0, a
missing or extra Created line, a body without its marker, a record or report that can't be written, an unresolved
entry, a found Task under another parent, a placement or read-back mismatch); 75 rate limited; 130 interrupted by SIGINT, SIGTERM or SIGHUP, with no traceback (a
running child gets the same signal and is waited for, so its out file is complete; the child stops its running gh's
process group before it exits, so no gh call outlives the run).
"""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import posixpath
import re
import shlex
import signal
import subprocess
import sys

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
PROCESS = os.path.dirname(HERE)
ROOT = os.path.dirname(PROCESS)
PROJECT_FILE = os.path.join(PROCESS, "project.json")
sys.path.insert(0, HERE)  # python3 -I leaves this folder off sys.path
from train_project import effective_project, project_file
PROJECT_FILE = project_file(HERE)
ROOT = os.path.dirname(os.path.dirname(PROJECT_FILE))
import set_status  # noqa: E402  (gh, graphql, run, Failure, RateLimited: the one gh call path)

USAGE = "usage: baseline-bugs --detail <baseline-compare --json file> [--json <file>]"
PREFIX = "baseline-bugs: "
VERDICTS = ("BASELINE", "NEW", "TRAIN-ONLY", "UNSETTLED", "EXEMPT")
OWN_KEYS = ("baselineBugs", "baselineBugs.milestone", "baselineBugs.status", "baselineBugs.bugKind",
            "baselineBugs.taskKind", "baselineBugs.bugTemplate", "baselineBugs.taskTemplate", "baselineBugs.taskLane",
            "baselineBugs.taskBudgetMinutes", "labels.streamDefault", "scripts.newIssue", "streamTests.manifest",
            "streamTests.pathBase", "tracker.iterationField", "baselineCompare")
TEXT_KEYS = ("baselineBugs.milestone", "baselineBugs.status", "baselineBugs.bugKind", "baselineBugs.taskKind",
             "baselineBugs.bugTemplate", "baselineBugs.taskTemplate", "baselineBugs.taskLane", "labels.streamDefault",
             "scripts.newIssue", "streamTests.manifest", "streamTests.pathBase", "tracker.iterationField")
EXCERPT_LINES, EXCERPT_WIDTH, TITLE_WIDTH = 60, 300, 256
ALIASES, SEARCH_PAGE, SEARCH_LIMIT = 20, 100, 1000
MAX_LINES = 40
TEMPS = []  # temporary files being written, removed on any way out
BUG_MARK, TASK_MARK = "<!-- baseline-bug row=%s test=%s -->", "<!-- baseline-task row=%s test=%s -->"
CREATED = re.compile(r"Created #([1-9][0-9]*): (\S+)")
# The line new-issue prints and flushes for each entry just before its `gh issue create` (new_issue.new_issue).
ATTEMPT = re.compile(r"Iteration: .* \(rule: .*\)")
ADD_SUB_ISSUE = """mutation($issue: ID!, $sub: ID!) {
  addSubIssue(input: {issueId: $issue, subIssueId: $sub}) { issue { id } }
}"""
SEARCH_NODES = "issueCount pageInfo { hasNextPage endCursor } nodes { ... on Issue { %s } }"
MARKER_FIELDS, FULL_FIELDS = "number state body", None  # FULL_FIELDS is set once new_issue is loaded
SUB_ISSUES = "\n    subIssues(first: 100) { nodes { issueType { name } } }"  # read to count the Tasks a Bug holds


class Stop(Exception):
    """The run ends with exit code `code`, printing `message` (when any) on stderr."""

    def __init__(self, code, message=None):
        super().__init__(message)
        self.code, self.message = code, message


class Off(Exception):
    """The capability is off: the message is the one line to print."""


class Interrupted(BaseException):
    """SIGINT, SIGTERM or SIGHUP arrived."""

    def __init__(self, number):
        super().__init__(number)
        self.number = number


def load(path, name):
    """The module at `path` (loaded by path, so a copy of the kit is a kit of its own); a Stop (exit 1) when it can't be."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except (OSError, ImportError, SyntaxError) as error:
        raise Stop(1, PREFIX + "%s can't be loaded: %s" % (os.path.basename(path), error))
    return module


compare = load(os.path.join(HERE, "baseline-compare.py"), "baseline_compare")
escaped = compare.escaped


def converted(stop):
    """A baseline-compare Stop as one of this script's: its `baseline-compare: ` prefix is this script's."""
    message = stop.message or ""
    return Stop(stop.code, PREFIX + message[len("baseline-compare: "):] if message.startswith("baseline-compare: ")
                else message)


def write_atomic(path, text):
    """Write `text` to `path` mode 0600 through a temporary file (fsynced, then renamed); a Stop (exit 3) on failure."""
    temp = path + ".tmp"
    TEMPS.append(temp)
    try:
        descriptor = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
    except OSError as error:
        raise Stop(3, PREFIX + "%s can't be written: %s" % (path, error.strerror or error))
    finally:
        discard(temp)
        TEMPS.remove(temp)


def discard(path):
    """Remove the file `path` if it is there; something else at that path (a folder) isn't this script's to remove."""
    try:
        os.remove(path)
    except OSError:
        # Cleanup is best effort: a file that is already gone, or a folder at the path, is left as it is, and the
        # run's own outcome (its exit code and lines) is what reports any write that failed.
        return


def dotted(project, key):
    """(whether the dotted `key` is in project, its value)."""
    value = project
    for part in key.split("."):
        if not isinstance(value, dict) or part not in value:
            return False, None
        value = value[part]
    return True, value


def relative(value):
    return compare.relative_path(value)


def configure(project):
    """The settings of a run from the project.json dictionary; an Off naming the first missing key, a Stop (exit 1) for
    a wrong value."""
    for key in OWN_KEYS:
        if not dotted(project, key)[0]:
            raise Off(PREFIX + "%s is missing from project.json; the capability is off" % key)
    values = {key: dotted(project, key)[1] for key in OWN_KEYS}
    wrong = None
    for key in TEXT_KEYS:
        if not isinstance(values[key], str) or not values[key]:
            wrong = (key, "a non-empty string")
    budget = values["baselineBugs.taskBudgetMinutes"]
    if not isinstance(budget, int) or isinstance(budget, bool) or budget < 1:
        wrong = ("baselineBugs.taskBudgetMinutes", "a positive whole number")
    for key in ("baselineBugs", "baselineCompare"):
        if not isinstance(values[key], dict):
            wrong = (key, "an object")
    if wrong is None:
        for key in ("scripts.newIssue", "streamTests.manifest", "baselineBugs.bugTemplate",
                    "baselineBugs.taskTemplate"):
            if not relative(values[key]):
                wrong = (key, "a relative path with no .. part")
        names = [status.get("name") for status in dotted(project, "tracker.statuses")[1] or []
                 if isinstance(status, dict)]
        if values["baselineBugs.status"] not in names:
            wrong = ("baselineBugs.status", "one of tracker.statuses")
        if values["labels.streamDefault"] not in (dotted(project, "labels.stream")[1] or []):
            wrong = ("labels.streamDefault", "one of labels.stream")
    if wrong:
        raise Stop(1, PREFIX + "project.json's %s must be %s" % wrong)
    try:
        base = compare.configure(project)
    except compare.Off as off:
        found = re.match(r"baseline-compare: (\S+) is missing", str(off))
        raise Off(PREFIX + "%s is missing from project.json; the capability is off" % found.group(1))
    except compare.Stop as stop:
        raise converted(stop)
    for key, installed in (("scripts.newIssue", os.path.join(HERE, "new-issue.sh")),
                           ("baselineBugs.bugTemplate", os.path.join(PROCESS, "templates", "bug-issue.md")),
                           ("baselineBugs.taskTemplate", os.path.join(PROCESS, "templates", "task-issue.md"))):
        if values[key] == "@process":
            values[key] = installed
    return dict(base, **{key.split(".", 1)[-1]: value for key, value in values.items() if "." in key},
                streams=list(dotted(project, "labels.stream")[1]), areas=list(dotted(project, "labels.area")[1] or []),
                statuses=names, matrix={entry["id"]: entry for entry in project.get("matrix", [])
                                        if isinstance(entry, dict) and "id" in entry})


def read_project():
    try:
        with open(PROJECT_FILE, encoding="utf-8") as f:
            found = json.load(f)
    except (OSError, ValueError) as error:
        raise Stop(1, PREFIX + "%s can't be read: %s" % (PROJECT_FILE, getattr(error, "strerror", None) or error))
    if not isinstance(found, dict):
        raise Stop(1, PREFIX + "%s is not a JSON object" % PROJECT_FILE)
    return effective_project(found)


def parse_arguments(args):
    """(the detail file, the --json file or None); a Stop with the usage otherwise."""
    found, index = {}, 0
    while index < len(args):
        if args[index] not in ("--detail", "--json") or args[index] in found or index + 1 >= len(args) \
                or not args[index + 1]:
            raise Stop(1, USAGE)
        found[args[index]] = args[index + 1]
        index += 2
    if "--detail" not in found:
        raise Stop(1, USAGE)
    return found["--detail"], found.get("--json")


def read_detail(path, config):
    """(the detail dictionary, the work: [(row id, [tests with no open Bug])]) of baseline-compare's --json file; a Stop
    (exit 1) naming the key and row of a wrong shape."""
    try:
        with open(path, encoding="utf-8") as f:
            detail = json.load(f)
    except (OSError, ValueError) as error:
        raise Stop(1, PREFIX + "--detail %s can't be read: %s" % (path, getattr(error, "strerror", None) or error))
    if not isinstance(detail, dict):
        raise Stop(1, PREFIX + "--detail %s is not a JSON object" % path)

    def bad(what):
        return Stop(1, PREFIX + "detail " + what)

    if not (isinstance(detail.get("train_head"), str) and compare.OID.fullmatch(detail["train_head"])):
        raise bad("train_head must be a 40-digit commit")
    if not isinstance(detail.get("rows"), list):
        raise bad("rows must be a list")
    work = []
    for row in detail["rows"]:
        where = "row %s: " % escaped(str(row.get("id")) if isinstance(row, dict) else "?")
        if not (isinstance(row, dict) and isinstance(row.get("id"), str) and compare.ROW_ID.fullmatch(row["id"])):
            raise bad("row %s must be an object with a row id" % escaped(repr(row)))
        if row.get("verdict") not in VERDICTS:
            raise bad(where + "verdict must be one of %s" % ", ".join(VERDICTS))
        tests, bugs = row.get("tests"), row.get("bugs")
        if not (isinstance(tests, list) and all(isinstance(test, str) and test for test in tests)):
            raise bad(where + "tests must be a list of names")
        if row["verdict"] != "BASELINE":
            if bugs is not None:
                raise bad(where + "bugs must be null on a %s row" % row["verdict"])
            continue
        if not (isinstance(bugs, dict) and set(bugs) == set(tests) and all(
                value is None or (isinstance(value, int) and not isinstance(value, bool) and value > 0)
                for value in bugs.values())):
            raise bad(where + "bugs must map each test to a number or null")
        eligible = [test for test in tests if bugs[test] is None]
        if eligible:
            if row["id"] not in config["matrix"]:
                raise bad(where + "the row isn't in the project's matrix")
            work.append((row["id"], eligible))
    if work:
        for key, check in (("main_sha", compare.OID.fullmatch), ("main_evidence", os.path.isdir)):
            if not (isinstance(detail.get(key), str) and check(detail[key])):
                raise bad("%s must be a %s: a row has a test with no open Bug" % (
                    key, "40-digit commit" if key == "main_sha" else "folder"))
    return detail, work


def template_sections(path):
    """The section headings of a template's fenced markdown block, in order; a Stop (exit 1) when it has none."""
    try:
        with open(os.path.join(ROOT, path), encoding="utf-8") as f:
            text = f.read()
        fenced = text.split("```markdown\n", 1)[1].split("\n```", 1)[0]
    except (OSError, IndexError, ValueError) as error:
        raise Stop(1, PREFIX + "%s can't be used: %s" % (path, "it has no fenced markdown block"
                                                         if isinstance(error, IndexError) else error))
    return [line[4:].strip() for line in fenced.splitlines() if line.startswith("### ")]


def safe(name):
    """A test name as a marker holds it: control characters and backslashes escaped, and every `--` (so `-->`) too."""
    text = escaped(name)
    while "--" in text:
        text = text.replace("--", "-\\x2d")
    return text


def marker(kind, row, test):
    return (BUG_MARK if kind == "Bug" else TASK_MARK) % (row, safe(test))


def search_text(config, kind, mark):
    """The GitHub search text for a marker line, cut as baseline-compare cuts a test name."""
    phrase = compare.CONTROL.sub(" ", mark.replace('"', " "))[-compare.SEARCH_TEXT:]
    label = ' label:"%s"' % config["bug_label"] if kind == "Bug" else ""
    return 'repo:%s is:issue is:open%s "%s"' % (config["slug"], label, phrase)


def holds(body, mark):
    return isinstance(body, str) and any(line.strip() == mark for line in body.splitlines())


def stream_mapping(config):
    """{normalized manifest file: its stream's label} of streamTests.manifest."""
    path = os.path.join(ROOT, config["manifest"])
    try:
        with open(path, encoding="utf-8") as f:
            assignments = json.load(f)["assignments"]
        found = {}
        for assignment in assignments:
            label = next((name for name in config["streams"] if name.rpartition(":")[2] == assignment["stream"]
                          or name == assignment["stream"]), None)
            for file in assignment["files"]:
                if label is not None:
                    found.setdefault(posixpath.normpath(file), label)
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise Stop(1, PREFIX + "%s can't be read: %s" % (config["manifest"], getattr(error, "strerror", None) or
                                                         repr(error)))
    return found


def stream_of(config, mapping, test):
    """The stream label of a test: its file (before the first ` > `), relative to streamTests.pathBase, in the
    manifest; else labels.streamDefault."""
    file = posixpath.normpath(test.split(" > ", 1)[0].replace("\\", "/"))
    base = posixpath.normpath(config["pathBase"])
    if not file.startswith(base + "/"):
        return config["streamDefault"]
    return mapping.get(file[len(base) + 1:], config["streamDefault"])


class Batch:
    """One batched GraphQL query with aliases: the fields, the variables, and the declarations of those used."""

    def __init__(self, config):
        self.fields, self.variables = [], {"org": set_status.OWNER, "project": int(set_status.PROJECT),
                                           "statusField": set_status.STATUS_FIELD,
                                           "iterationField": set_status.ITERATION_FIELD,
                                           "owner": config["slug"].partition("/")[0],
                                           "name": config["slug"].partition("/")[2]}

    def add(self, text, **variables):
        self.fields.append(text)
        self.variables.update(variables)

    def run(self):
        body = "\n  ".join(self.fields)
        used = {name: value for name, value in self.variables.items() if re.search(r"\$%s\b" % name, body)}
        declared = ", ".join("$%s: %s" % (name, "Int!" if isinstance(value, int) else "String!")
                             for name, value in used.items())
        return set_status.graphql("query(%s) {\n  %s\n}" % (declared, body), used)


class Run:
    """One run of baseline-bugs: its settings, the detail's work, and what the reads and the child gave."""

    def __init__(self, environ):
        self.environ, self.errors, self.flags = environ, [], {}
        self.bodies, self.journal_files = [], []
        self.issues, self.how, self.bug_num, self.task_num = {}, {}, {}, {}
        self.filed_numbers, self.entries, self.records, self.pending = [], [], [], []
        self.created_all, self.iteration_title, self.k, self.blocked = [], "unknown", None, set()
        self.unfound = {}  # {row id: [tests with no `Test added in` commit]}
        self.refused = False
        self.orphaned = set()  # the (row, test) pairs whose found Task has another parent: nothing is filed for them

    # ---- local

    def setup(self, args):
        """Everything a run checks before any gh or git call; (the --json file, whether there is work to do)."""
        detail_file, json_file = parse_arguments(args)
        self.project = read_project()
        self.config = configure(self.project)
        self.detail, self.work = read_detail(detail_file, self.config)
        if not self.work:
            return json_file, False
        self.sections = {kind: template_sections(self.config[key])
                         for kind, key in (("Bug", "bugTemplate"), ("Task", "taskTemplate"))}
        if json_file:
            try:
                compare.check_json_target(json_file)
            except compare.Stop as stop:
                raise converted(stop)
        self.main_sha = self.detail["main_sha"]
        self.folder = self.run_folder()
        self.json_file = json_file or os.path.join(self.folder, "detail.json")
        return json_file, True

    def run_folder(self):
        tmpdir = self.environ.get("TMPDIR")
        if not tmpdir or not os.path.isdir(tmpdir):
            raise Stop(1, PREFIX + "TMPDIR is unset or not a folder")
        folder = os.path.join(os.path.abspath(tmpdir), "process", "baseline-bugs", self.main_sha)
        try:
            os.makedirs(folder, exist_ok=True)
            os.chmod(folder, 0o700)
        except OSError as error:
            raise Stop(1, PREFIX + "the run folder %s can't be made: %s" % (folder, error.strerror))
        return folder

    def path(self, name):
        return os.path.join(self.folder, name)

    # ---- recovery

    def recover(self):
        """The records of every earlier journal: one per entry, with its state (created, absent or unresolved)."""
        found = sorted(int(m.group(1)) for name in os.listdir(self.folder)
                       if (m := re.fullmatch(r"journal-([0-9]+)\.json", name)))
        self.k = (found[-1] if found else 0) + 1
        for k in found:
            journal = self.path("journal-%d.json" % k)
            try:
                with open(journal, encoding="utf-8") as f:
                    entries = json.load(f)["entries"]
                # No out file: the child never started (run_child opens it before it publishes the journal), so no
                # entry reached its create and every one is filed again.
                out = self.read_text("new-issue-%d.out" % k) if os.path.exists(self.path("new-issue-%d.out" % k)) else ""
                end = json.loads(self.read_text("journal-%d.end" % k)) if os.path.exists(
                    self.path("journal-%d.end" % k)) else None
            except (OSError, ValueError, KeyError, TypeError) as error:
                raise Stop(3, PREFIX + "%s can't be read: %s" % (journal, getattr(error, "strerror", None) or repr(error)))
            made = [int(m.group(1)) for m in map(CREATED.fullmatch, out.splitlines()) if m]
            attempted = sum(1 for line in out.splitlines() if ATTEMPT.fullmatch(line))
            self.created_all += made
            for index, entry in enumerate(entries):
                state = ("created" if index < len(made) else "absent"
                         if index >= attempted or isinstance(end, dict) and end.get("exit") in (0, 1, 2)
                         else "unresolved")
                self.records.append(dict(entry, journal=journal, k=k, index=index, state=state,
                                         number=made[index] if index < len(made) else None))
        for record in self.records:
            if record["parent"] and "entry" in record["parent"]:
                parent = next((r for r in self.records if r["k"] == record["k"]
                               and r["index"] == record["parent"]["entry"]), None)
                record["parent_number"] = parent and parent["number"]
            else:
                record["parent_number"] = record["parent"] and record["parent"]["number"]

    def read_text(self, name):
        with open(self.path(name), encoding="utf-8", errors="replace") as f:
            return f.read()

    # ---- reads

    def tests(self):
        return [(row, test) for row, tests in self.work for test in tests]

    def query_one(self):
        """Read the project, the Iteration field, the area searches, the marker searches and the recovered issues; fill
        self.project_answer, self.iteration_field, self.areas, self.marks, self.nodes."""
        aliases, self.searches = [], {}  # a search: alias -> (text variable, text, kind of node fields)
        count = 0

        def search(alias, text, fields, first=SEARCH_PAGE, complete=True):
            nonlocal count
            variable = "s%d" % count
            count += 1
            body = ("search(type: ISSUE, query: $%s, first: %d) { " % (variable, first)
                    + (SEARCH_NODES % fields if complete else "nodes { ... on Issue { %s } }" % fields) + " }")
            aliases.append(("%s: %s" % (alias, body), {variable: text}))
            if complete:
                self.searches[alias] = (variable, text, fields)

        self.streams = list(dict.fromkeys(self.stream_of[(row, test)] for row, test in self.tests()))
        for index, stream in enumerate(self.streams):
            search("bb_area%d" % index, 'repo:%s is:issue is:open label:"%s" label:"%s" sort:created-desc' % (
                self.config["slug"], self.config["bug_label"], stream), "number labels(first: 100) { nodes { name } }",
                   first=1, complete=False)
        self.pair_alias = {}
        for index, (row, test) in enumerate(self.tests()):
            for kind in ("Bug", "Task"):
                mark = marker(kind, row, test)
                self.pair_alias[(kind, row, test)] = "bb_%s%d" % (kind.lower(), index)
                search(self.pair_alias[(kind, row, test)], search_text(self.config, kind, mark), MARKER_FIELDS)
        self.recovered = [r for r in self.records if r["state"] in ("created", "unresolved")]
        for index, record in enumerate(self.recovered):
            record["alias"] = "bb_rec%d" % index
            if record["state"] == "created":
                aliases.append(("%s: repository(owner: $owner, name: $name) { issue(number: $rn%d) { id state %s } }"
                                % (record["alias"], index, FULL_FIELDS), {"rn%d" % index: record["number"]}))
            else:
                search(record["alias"], search_text(self.config, record["kind"], record["markers"][0]),
                       "id number state " + FULL_FIELDS)
        head = [("bb_project: %s(login: $org) { projectV2(number: $project) { %s } }"
                 % (set_status.OWNER_FIELD, set_status.PROJECT_SELECTION), {}),
                ("bb_iteration: %s(login: $org) { projectV2(number: $project) { %s } }"
                 % (set_status.OWNER_FIELD, self.new_issue.ITERATION_SELECTION), {})]
        data = {}
        everything = head + aliases
        for start in range(0, len(everything), ALIASES):
            batch = Batch(self.config)
            for text, variables in everything[start:start + ALIASES]:
                batch.add(text, **variables)
            data.update(batch.run())
        return data

    def read_searches(self, data):
        """{alias: [nodes]} of every complete search, the further pages read until the nodes read equal issueCount."""
        found = {}
        for alias, (variable, text, fields) in self.searches.items():
            page = data[alias]
            nodes, count = list(page["nodes"]), page["issueCount"]
            while len(nodes) < count or count > SEARCH_LIMIT:
                label = text.rpartition(' "')[2].rstrip('"') if '"' in text else text
                if count > SEARCH_LIMIT:
                    raise Stop(3, PREFIX + "the search for %s has %d results, more than can be read (1,000); nothing "
                                           "filed" % (label, count))
                if not page["pageInfo"]["hasNextPage"] or not page["pageInfo"]["endCursor"]:
                    raise Stop(3, PREFIX + "the search for %s ended before its %d results were read; nothing filed"
                               % (label, count))
                batch = Batch(self.config)
                batch.add("bb_more: search(type: ISSUE, query: $%s, first: %d, after: $after) { %s }" % (
                    variable, SEARCH_PAGE, SEARCH_NODES % fields), **{variable: text, "after": page["pageInfo"]["endCursor"]})
                page = batch.run()["bb_more"]
                nodes += page["nodes"]
            found[alias] = nodes
        return found

    def issue_reads(self, numbers):
        """{number: node} of the fields of each issue, one batched query per 20 (never an issue read twice)."""
        nodes = {}
        for start in range(0, len(numbers), ALIASES):
            batch = Batch(self.config)
            chunk = numbers[start:start + ALIASES]
            for index, number in enumerate(chunk):
                batch.add("bb_iss%d: repository(owner: $owner, name: $name) { issue(number: $rn%d) { id state %s } }"
                          % (index, index, FULL_FIELDS), **{"rn%d" % index: number})
            data = batch.run()
            for index, number in enumerate(chunk):
                nodes[number] = data["bb_iss%d" % index]["issue"]
        return nodes

    # ---- the plan

    def plan(self):
        """Read everything that decides what to file: self.bug_num, self.task_num, the area labels and the placement of
        what exists."""
        self.new_issue = load(os.path.join(ROOT, os.path.dirname(self.config["newIssue"]), "new_issue.py"),
                              "new_issue")
        global FULL_FIELDS
        FULL_FIELDS = self.new_issue.ISSUE_SELECTION + SUB_ISSUES
        mapping = stream_mapping(self.config)
        self.stream_of = {(row, test): stream_of(self.config, mapping, test) for row, test in self.tests()}
        self.recover()
        data = self.query_one()
        self.project_lookup = data["bb_project"]["projectV2"]
        self.iteration_lookup = data["bb_iteration"]["projectV2"]["field"]
        set_status.PROJECT_IDS[:] = [self.project_lookup]
        self.new_issue.ITERATION_FIELDS[:] = [self.iteration_lookup]
        self.areas, self.area_source = {}, {}  # stream -> its area labels (None: no open Bug); the Bug they came from
        for index, stream in enumerate(self.streams):
            nodes = data["bb_area%d" % index]["nodes"]
            labels = [label["name"] for label in nodes[0]["labels"]["nodes"]] if nodes else []
            self.areas[stream] = [label for label in labels if label in self.config["areas"]] if nodes else None
            self.area_source[stream] = nodes[0]["number"] if nodes else None
        found = self.read_searches(data)
        candidates = {}  # (row, test) -> the open Bugs whose body holds the test's marker
        for (kind, row, test), alias in self.pair_alias.items():
            mark = marker(kind, row, test)
            numbers = [node["number"] for node in found[alias] if node["state"] == "OPEN" and holds(node["body"], mark)]
            if numbers and kind == "Bug":
                candidates[(row, test)] = set(numbers)
            elif numbers:
                self.task_num.setdefault((row, test), min(numbers))
        self.recovered_nodes = {}
        for record in self.recovered:
            if record["state"] == "created":
                node = data[record["alias"]]["issue"]
            else:
                hits = [n for n in found[record["alias"]] if n["state"] == "OPEN"
                        and all(holds(n["body"], mark) for mark in record["markers"])]
                if not hits:
                    self.errors.append(PREFIX + '"%s" may have been created; search the repository for %s, then '
                                       'delete %s to file it again' % (record["title"], record["markers"][0],
                                                                       record["journal"]))
                    continue
                node = min(hits, key=lambda n: n["number"])
                record["number"] = node["number"]
            self.recovered_nodes[record["number"]] = node
        self.refused = bool(self.errors)  # an unresolved entry with no marker found: nothing more is filed
        self.iteration_title = self.expected_iteration()
        for record in self.recovered:
            if record["number"] is not None:
                self.how[record["number"]] = "filed"
                for test in record["tests"]:
                    key = (record["row"], test)
                    if record["kind"] == "Bug":
                        candidates.setdefault(key, set()).add(record["number"])
                    else:
                        self.task_num[key] = min(record["number"], self.task_num.get(key, record["number"]))
        wanted = sorted({n for numbers in candidates.values() for n in numbers} | set(self.task_num.values()))
        self.nodes = dict(self.recovered_nodes)
        self.nodes.update(self.issue_reads([n for n in wanted if n not in self.recovered_nodes]))
        self.choose_bugs(candidates)
        cited = sorted({n for n in list(self.bug_num.values()) + list(self.task_num.values())
                        if n not in self.recovered_nodes})
        for number in cited:
            self.how[number] = "cited"
        return cited

    def task_limit(self):
        """The most Tasks an agent files under one Bug (new_issue.TASK_LIMIT)."""
        return getattr(self.new_issue, "TASK_LIMIT", 10)

    def choose_bugs(self, candidates):
        """Fill self.bug_num, the Bug each test is cited under, from the open Bugs holding its marker: the Bug its Task
        is already under; else the lowest-numbered one with room for another Task (fewer than the limit, counting the
        Tasks this run adds under it). A test whose Bugs are all full is left without one, so a new Bug is filed for
        it rather than one more Task under a full Bug."""
        room = {}

        def left(number):
            if number not in room:
                held = (self.nodes[number].get("subIssues") or {}).get("nodes") or []
                room[number] = self.task_limit() - sum(
                    1 for node in held if (node.get("issueType") or {}).get("name") == self.config["taskKind"])
            return room[number]

        for key in self.tests():
            numbers = sorted(candidates.get(key, ()))
            task = self.task_num.get(key)
            if task is not None and numbers:
                parent = (self.nodes[task].get("parent") or {}).get("number")
                self.bug_num.setdefault(key, parent if parent in numbers else numbers[0])
            elif task is None:
                for number in numbers:
                    if left(number) > 0:
                        room[number] -= 1
                        self.bug_num.setdefault(key, number)
                        break

    def expected_iteration(self):
        """The title of the Iteration current + 2; a Stop (exit 1) when there is no current iteration or none two after."""
        ordered = self.new_issue.iterations(self.iteration_lookup)
        today = self.new_issue.today()
        try:
            current = self.new_issue.current_iteration(ordered, today)
        except self.new_issue.Refusal:
            raise Stop(1, PREFIX + "%s is in no iteration of the project's Iteration field" % today.isoformat())
        if current + 2 >= len(ordered):
            raise Stop(1, PREFIX + "the Iteration field has fewer than two iterations after the current one (%s); "
                       "nothing filed" % ordered[current]["title"])
        return ordered[current + 2]["title"]

    # ---- placement

    def expected(self, kind, labels, parent):
        want = {"Type": self.config["bugKind" if kind == "Bug" else "taskKind"], "Status": self.config["status"],
                "Iteration": self.iteration_title, "Milestone": self.config["milestone"]}
        return want, set(labels) | ({self.config["bug_label"]} if kind == "Bug" else set()), parent

    def mismatches(self, number, kind, labels, parent):
        """[(Field, actual, expected)] of issue #number's read against the placement it should have."""
        node = self.nodes[number]
        fields = self.new_issue.fields_of(node)
        want, wanted_labels, wanted_parent = self.expected(kind, labels, parent)
        found = [(field, fields[field], value) for field, value in want.items() if fields[field] != value]
        if not wanted_labels <= set(fields["Labels"]):
            found.append(("Labels", fields["Labels"], sorted(wanted_labels)))
        if wanted_parent is not None and fields["Parent"] != wanted_parent:
            found.append(("Parent", fields["Parent"], wanted_parent))
        if node["state"] != "OPEN":
            found.append(("State", node["state"], "OPEN"))
        return found

    def report_mismatches(self, number, found):
        show = self.new_issue.show
        for field, actual, expected in found:
            line = PREFIX + "#%d %s is %s, expected %s" % (number, field, show(field, actual), show(field, expected))
            self.errors.append(line)
            self.flags.setdefault(number, []).append("placement: #%d %s is %s" % (number, field, show(field, actual)))

    def check_cited(self, cited):
        """Report each cited or found issue that isn't placed as it should be (its labels those its (row, test) maps
        to); the Bugs among them get no Task. A found Task whose test has no cited Bug is refused, and nothing is filed
        for that test (self.orphaned)."""
        self.blocked, self.orphaned = set(), set()
        expected = {}  # (number, kind) -> (the labels its tests map to, the parent it should have)
        for kind, table in (("Bug", self.bug_num), ("Task", self.task_num)):
            for (row, test), number in table.items():
                if number in cited:
                    parent = self.bug_num.get((row, test)) if kind == "Task" else None
                    if kind == "Task" and parent is None:
                        self.orphan(number, row, test)
                    labels, _ = expected.setdefault((number, kind), (set(), parent))
                    labels.update(self.labels_of(row, test))
        for (number, kind), (labels, parent) in sorted(expected.items()):
            found = self.mismatches(number, kind, sorted(labels), parent)
            self.report_mismatches(number, found)
            if found and kind == "Bug":
                self.blocked.add(number)

    def orphan(self, number, row, test):
        """Refuse the found Task #number of (row, test), whose test has no cited Bug: its parent can't be the Bug this
        run would file, so nothing is filed for that test."""
        parent = self.new_issue.fields_of(self.nodes[number])["Parent"]
        self.errors.append(PREFIX + "#%d Parent is %s, not the Bug this run files for %s; nothing filed for that test"
                           % (number, self.new_issue.show("Parent", parent), test))
        self.orphaned.add((row, test))

    # ---- recovered issues

    def finish(self):
        """Confirm each recovered issue, finish its assignment, read it back and check it."""
        finished = []
        for record in self.recovered:
            number = record["number"]
            if number is None:
                continue
            node = self.nodes[number]
            if not all(holds(node["body"], mark) for mark in record["markers"]):
                raise Stop(3, PREFIX + '#%d doesn\'t hold the marker of "%s"' % (number, record["title"]))
            fields = self.new_issue.fields_of(node)
            wrong = [(field, fields[field], value) for field, value in (
                ("Type", record["kind_name"]), ("Milestone", record["milestone"])) if fields[field] != value]
            if not set(record["labels"]) <= set(fields["Labels"]):
                wrong.append(("Labels", fields["Labels"], sorted(record["labels"])))
            if wrong:
                self.report_mismatches(number, wrong)
                raise Stop(3)
            todo = []
            if fields["Status"] is None:
                todo.append("status")
            if fields["Iteration"] is None:
                todo.append("iteration")
            if record["kind"] == "Task" and fields["Parent"] is None and record["parent_number"] is not None:
                todo.append("parent")
            for step in todo:
                self.finish_step(number, step, node, record)
            if todo:
                finished.append(number)
        if finished:
            self.nodes.update(self.issue_reads(finished))
        for record in self.recovered:
            number = record["number"]
            if number is not None:
                self.report_mismatches(number, self.mismatches(
                    number, record["kind"], record["labels"], record["parent_number"] if record["kind"] == "Task"
                    else None))

    def finish_step(self, number, step, node, record):
        try:
            if step == "status":
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
                    code = set_status.set_status(number, self.config["status"])
                if code:
                    raise set_status.Failure("set-status refused: %s" % err.getvalue().strip()[:200])
            elif step == "iteration":
                target = self.new_issue.iteration_ids(self.iteration_lookup, self.iteration_title)
                self.new_issue.set_iteration(self.project_lookup["id"], number, target)
            else:
                parent = self.nodes.get(record["parent_number"])
                if parent is None or not parent.get("id"):
                    raise set_status.Failure("its parent #%s has no known id" % record["parent_number"])
                set_status.graphql(ADD_SUB_ISSUE, {"issue": parent["id"], "sub": node["id"]})
        except set_status.RateLimited:
            raise
        except set_status.Failure as error:
            raise Stop(3, PREFIX + "finishing #%d failed: %s" % (number, " ".join(str(error).split())[:300]))

    # ---- what to file

    def added_in(self, test):
        """The first commit `git log -S` finds for the test name, or None."""
        try:
            done = subprocess.run(["git", "-C", ROOT, "log", "-S" + test, "--reverse", "--format=%H", self.main_sha],
                                  capture_output=True, text=True, errors="replace")
        except OSError as error:
            raise Stop(3, PREFIX + "git can't start: %s" % error.strerror)
        if done.returncode != 0:
            raise Stop(3, PREFIX + "git log failed (exit %d)" % done.returncode)
        lines = done.stdout.split()
        return lines[0] if lines else None

    def excerpt(self, row, tests):
        """(the fenced excerpt text, None) or (None, why it is unavailable)."""
        parser = self.config["parsers"].get(row)
        if parser is None:
            return None, "the row has no failures report"
        try:
            text = compare.read_report(self.detail["main_evidence"], parser[1])
        except compare.ReportError as error:
            return None, str(error)
        lines = text.splitlines()
        named = [line for line in lines if any(test.rpartition(" > ")[2] in line or test in line for test in tests)]
        chosen = [line[:EXCERPT_WIDTH] for line in (named or lines)[-EXCERPT_LINES:]] if (named or lines) else []
        fence = "`" * max(3, max([len(run) for line in chosen for run in re.findall(r"`+", line)] + [2]) + 1)
        return "%s\n%s\n%s" % (fence, "\n".join(chosen), fence), None

    def labels_of(self, row, test):
        """The labels the (row, test) maps to: its stream label and that stream's area labels."""
        stream = self.stream_of[(row, test)]
        return [stream] + (self.areas[stream] or [])

    def area_text(self, stream):
        return ", ".join(self.areas[stream]) if self.areas[stream] else stream

    def fill(self, kind, values):
        """The body of a template: each heading of its fenced block with the text `values` holds; a heading it has no
        text for is left out."""
        return "\n\n".join("### %s\n\n%s" % (heading, values[heading]) for heading in self.sections[kind]
                           if heading in values) + "\n"

    def bug_body(self, row, stream, tests, marks):
        main, branch = self.main_sha, self.config["branch"]
        command = " ".join(shlex.quote(part) for part in self.config["matrix"][row].get("command", []))
        excerpt, why = self.excerpt(row, tests)
        lines = []
        for test in tests:
            commit = self.added_in(test)
            if commit is None:
                self.unfound.setdefault(row, []).append(test)
            lines.append("- %s: Test added in: %s (the commit that added this test, not the commit that broke it)" % (
                escaped(test), commit or "not found"))
        if why:
            self.flags.setdefault(row, []).append("excerpt unavailable: %s" % why)
        evidence = ("excerpt unavailable: %s" % why if why else excerpt) + "\n\n" + "\n".join(lines)
        values = {"What happened": "Row %s fails on %s at %s." % (row, branch, main),
                  "Steps to reproduce": "1. At %s, run: `%s`" % (main, command),
                  "Expected behavior": "Row %s passes." % row,
                  "Actual behavior": "\n".join("- " + escaped(test) for test in tests),
                  "Environment": "%s %s" % (branch, main), "Evidence": evidence}
        return self.fill("Bug", values) + "\n" + "\n".join(marks) + "\n"

    def task_body(self, row, stream, test, parent_text, mark):
        main, branch, label = self.main_sha, self.config["branch"], escaped(test)
        values = {"Outcome": "%s passes on %s" % (label, branch),
                  "Acceptance criteria": "\n".join([
                      "- [ ] 1. Given %s at %s, when %s runs before the fix, then it fails as recorded (red first)."
                      % (branch, main, label),
                      ("- [ ] 2. Given the fix, when its diff is read, then no assertion is weakened, skipped or "
                       "deleted."),
                      "- [ ] 3. Given the fix on its branch, when row %s runs, then the row passes." % row, "",
                      self.new_issue.ticking_paragraph()]),
                  "Area": self.area_text(stream),
                  "Context": "\n".join(["- Parent: %s" % parent_text, "- Lane: %s" % self.config["taskLane"],
                                        "- Budget: %d minutes" % self.config["taskBudgetMinutes"],
                                        "- Branch: one branch from %s" % branch,
                                        "- Source: baseline-bugs, %s %s" % (branch, main)])}
        return self.fill("Task", values) + "\n" + mark + "\n"

    def build_entries(self):
        """The --many entries (and their journal records) for every test still to file, Bug first, its Tasks after."""
        config, branch = self.config, self.config["branch"]
        groups = {}
        for row, tests in self.work:
            for test in tests:
                groups.setdefault((row, self.stream_of[(row, test)]), []).append(test)
        for (row, stream), tests in groups.items():
            labels = self.labels_of(row, tests[0])
            if self.areas[stream] is None:
                self.flags.setdefault(row, []).append("no area label (no open Bug in %s)" % stream)
            elif not self.areas[stream]:
                self.flags.setdefault(row, []).append("no area label (#%d, the newest open Bug in %s, has none)" % (
                    self.area_source[stream], stream))
            tests = [test for test in tests if (row, test) not in self.orphaned]  # nothing is filed for those
            fresh = [test for test in tests if (row, test) not in self.bug_num]
            # A Bug holds at most the limit of Tasks, so the tests with no Bug are filed in Bugs of that many, in order.
            limit, position = self.task_limit(), {}
            chunks = [fresh[start:start + limit] for start in range(0, len(fresh), limit)]
            for index, chunk in enumerate(chunks):
                marks = [marker("Bug", row, test) for test in chunk]
                title = "Baseline: %s fails on %s (%d tests)" % (row, branch, len(chunk))
                if len(chunks) > 1:
                    title += ", part %d of %d" % (index + 1, len(chunks))
                self.add_entry(title, self.bug_body(row, stream, chunk, marks), "Bug", row, chunk, marks, labels, None)
                position.update((test, len(self.entries)) for test in chunk)
            for test in tests:
                if (row, test) in self.task_num:
                    continue
                parent = self.bug_num.get((row, test))
                if parent in self.blocked:
                    continue
                reference = "@%d" % position[test] if parent is None else str(parent)
                mark = marker("Task", row, test)
                title = ("%s passes on %s" % (escaped(test), branch))[-TITLE_WIDTH:]
                body = self.task_body(row, stream, test, "#%s" % reference if parent else "the Bug filed in this run",
                                      mark)
                self.add_entry(title, body, "Task", row, [test], [mark], labels,
                               {"entry": position[test] - 1} if parent is None else {"number": parent}, reference)

    def add_entry(self, title, body, kind, row, tests, marks, labels, parent, reference=None):
        index = len(self.entries) + 1
        path = self.path("body-%d-%d.md" % (self.k, index))
        with open(path, "w", encoding="utf-8") as f:
            f.write(body)
        self.bodies.append(path)
        kind_name = self.config["bugKind" if kind == "Bug" else "taskKind"]
        arguments = [title, path, self.config["status"], "--kind", kind_name, "--milestone", self.config["milestone"]]
        for label in labels:
            arguments += ["--label", label]
        if reference is not None:
            arguments += ["--parent", reference]
        self.entries.append({"args": arguments, "kind": kind, "row": row, "tests": tests, "title": title,
                             "markers": marks, "parent": parent, "kind_name": kind_name,
                             "labels": labels + ([self.config["bug_label"]] if kind == "Bug" else []),
                             "milestone": self.config["milestone"],
                             "sha256": hashlib.sha256(body.encode("utf-8")).hexdigest()})

    # ---- the child

    def run_child(self):
        k = self.k
        many = self.path("many-%d.json" % k)
        lookups = {"project": self.project_lookup, "iterationField": self.iteration_lookup}
        write_atomic(many, json.dumps({"lookups": lookups, "entries": [e["args"] for e in self.entries]}))
        keys = ("title", "kind", "row", "tests", "markers", "parent", "kind_name", "labels", "milestone", "sha256")
        command = [os.path.join(ROOT, self.config["newIssue"]), "--many", many]
        out_path, err_path = self.path("new-issue-%d.out" % k), self.path("new-issue-%d.err" % k)
        with contextlib.ExitStack() as files:
            # The out and err files are opened before the journal is published, both before the child starts: an
            # interrupt between the steps leaves no journal, or a journal with an empty out file (no entry attempted).
            try:
                out = files.enter_context(open(out_path, "wb"))
                err = files.enter_context(open(err_path, "wb"))
            except OSError as error:
                raise Stop(3, PREFIX + "%s can't be written: %s" % (error.filename, error.strerror))
            write_atomic(self.path("journal-%d.json" % k), json.dumps({"entries": [
                {key: entry[key] for key in keys} for entry in self.entries]}))
            try:
                process = subprocess.Popen(command, cwd=ROOT, env=dict(self.environ), stdin=subprocess.DEVNULL,
                                           stdout=out, stderr=err, start_new_session=True)
            except OSError as error:
                raise Stop(3, PREFIX + "new-issue can't start: %s" % error.strerror)
            try:
                code = process.wait()
            except Interrupted as stop:
                process.send_signal(stop.number)
                code = process.wait()
                self.end_record(code, out_path)
                raise
        self.end_record(code, out_path)
        return code, out_path, err_path

    def end_record(self, code, out_path):
        with open(out_path, encoding="utf-8", errors="replace") as f:
            made = sum(1 for line in f if CREATED.fullmatch(line.rstrip("\n")))
        write_atomic(self.path("journal-%d.end" % self.k), json.dumps({"exit": code, "created": made}))

    def read_child(self, code, out_path, err_path):
        """Match the child's Created lines to the entries; the exit code of what went wrong (0 when nothing)."""
        with open(out_path, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
        with open(err_path, encoding="utf-8", errors="replace") as f:
            first = next((line.strip() for line in f if line.strip()), "")
        made = [(int(m.group(1)), m.group(2)) for m in map(CREATED.fullmatch, lines) if m]
        done = [number for number, _ in made if any(line.startswith("#%d Body:" % number) for line in lines)]
        printed = {}
        for line in lines:
            found = re.fullmatch(r"#([1-9][0-9]*) (Status|Iteration): (.*)", line)
            if found:
                printed[(int(found.group(1)), found.group(2))] = found.group(3)
        for index, (number, _) in enumerate(made[:len(self.entries)]):
            entry = self.entries[index]
            entry["number"] = number
            self.created_all.append(number)
            self.how[number] = "filed"
            self.filed_numbers.append(number)
            table = self.bug_num if entry["kind"] == "Bug" else self.task_num
            for test in entry["tests"]:
                table[(entry["row"], test)] = number
            for field, expected in (("Status", self.config["status"]), ("Iteration", self.iteration_title)):
                actual = printed.get((number, field))
                if actual is not None and actual != expected:
                    self.report_mismatches(number, [(field, actual, expected)])
        if code == 75:
            raise set_status.RateLimited("the child was rate limited")
        if code != 0:
            at = min(len(done), len(self.entries) - 1)
            raise Stop(3, PREFIX + 'new-issue exited %d on entry %d ("%s"): %s' % (
                code, at + 1, self.entries[at]["title"], first))
        if len(made) != len(self.entries):
            raise Stop(3, PREFIX + "new-issue printed %d Created lines for %d entries" % (len(made), len(self.entries)))

    # ---- output

    def row_lines(self):
        lines = []
        for row, tests in self.work:
            bugs = list(dict.fromkeys(self.bug_num[(row, t)] for t in tests if (row, t) in self.bug_num))
            tasks = [self.task_num[(row, t)] for t in tests if (row, t) in self.task_num]
            line = "%s: %s; Tasks %s; baseline (fails on main %s): %s — %s" % (
                row, ", ".join("#%d %s" % (n, self.how.get(n, "cited")) for n in bugs) or "no Bug",
                ", ".join("#%d" % n for n in tasks) or "none", self.main_sha, compare.listed(tests),
                ", ".join("#%d" % n for n in bugs) or "no open Bug")
            for number in bugs + tasks:
                line += "".join("; " + flag for flag in self.flags.get(number, []))
            line += "".join("; " + flag for flag in dict.fromkeys(self.flags.get(row, [])))
            if self.unfound.get(row):
                line += "; Test added in not found for %s" % compare.listed(self.unfound[row])
            lines.append(escaped(line))
        return lines

    def code(self):
        if self.errors:
            return 3
        return 2 if self.unfound or any(isinstance(key, str) and flags for key, flags in self.flags.items()) else 0

    def state(self, resumable):
        return {"version": 1, "main_sha": self.main_sha, "resumable": resumable, "created": sorted(set(self.created_all)),
                "journal": self.k if self.entries else None}

    def write_state(self, resumable):
        try:
            write_atomic(self.path("state.json"), json.dumps(self.state(resumable)))
        except Stop as stop:
            created = sorted(set(self.created_all))
            raise Stop(3, "%s; created: %s" % (stop.message, ", ".join("#%d" % n for n in created) or "none"))

    def detail_document(self, code):
        return {"main_sha": self.main_sha, "iteration": self.iteration_title, "exit": code, "run_folder": self.folder,
                "bugs": {"%s %s" % key: n for key, n in self.bug_num.items()},
                "tasks": {"%s %s" % key: n for key, n in self.task_num.items()}, "how": {str(n): h for n, h in
                                                                                           self.how.items()},
                "errors": self.errors, "journal": self.k if self.entries else None}


def lines_out(lines, limit, overflow):
    """`lines`, cut to `limit` with one line saying how many more there are when they don't fit."""
    if len(lines) <= limit:
        return lines
    return lines[:limit - 1] + [overflow % (len(lines) - (limit - 1))]


def execute(args, environ, run):
    """The exit code of a run; stdout and stderr are written here."""
    try:
        json_file, ready = run.setup(args)
    except Off as off:
        print(off)
        return 0
    if not ready:
        print(PREFIX + "no row has a test with no open Bug")
        return 0
    code = 0
    try:
        try:
            cited = run.plan()
            run.check_cited(cited)
            run.finish()
            if not run.refused:
                run.build_entries()
            if run.entries:
                code_child, out_path, err_path = run.run_child()
                run.read_child(code_child, out_path, err_path)
        except set_status.RateLimited:
            run.write_state(True)
            raise Stop(75, PREFIX + "rate limited; state saved in %s; rerun to resume" % run.path("state.json"))
        except (KeyError, IndexError, TypeError, StopIteration, AttributeError, ValueError) as error:
            raise Stop(3, PREFIX + "unexpected gh output: %r" % (error,))
        except set_status.Failure as error:
            raise Stop(3, PREFIX + " ".join(str(error).split())[:300])
        run.write_state(False)
        code = run.code()
    except Stop as stop:
        code = stop.code
        if stop.message:
            run.errors.append(stop.message)
        if code != 75:
            with contextlib.suppress(Stop):
                run.write_state(False)
    finally:
        for path in run.bodies:
            discard(path)
    summary_lines = run.row_lines()
    bugs = set(run.bug_num.values())
    summary = PREFIX + "%d rows: %d Bugs filed, %d cited, %d Tasks filed; iteration %s; run folder %s; detail %s" % (
        len(run.work), sum(1 for n in bugs if run.how.get(n) == "filed"), sum(1 for n in bugs if run.how.get(n) == "cited"),
        sum(1 for n in run.task_num.values() if run.how.get(n) == "filed"),
        run.iteration_title, run.folder, run.json_file)
    document = run.detail_document(code)
    try:
        write_atomic(run.json_file, json.dumps(document, indent=1))
    except Stop as stop:  # the report is part of the run's result: a write that failed is exit 3, a rate limit stays 75
        run.errors.append(stop.message)
        code = code if code == 75 else 3
    print("\n".join(lines_out(summary_lines, MAX_LINES - 1, PREFIX + "%d more lines, see " + run.json_file)
                    + [summary]))
    errors = [escaped(line) for line in run.errors]
    if len(errors) > MAX_LINES:
        with contextlib.suppress(OSError):
            with open(run.path("errors.log"), "w", encoding="utf-8") as f:
                f.write("\n".join(errors) + "\n")
        errors = lines_out(errors, MAX_LINES, PREFIX + "%d more lines, see " + run.path("errors.log"))
    if errors:
        print("\n".join(errors), file=sys.stderr)
    return code


def terminated(number, frame):
    raise Interrupted(number)


def main(args, environ):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, terminated)
    run = Run(environ)
    try:
        return execute(args, environ, run)
    except Stop as stop:
        if stop.message:
            print(escaped(stop.message), file=sys.stderr)
        return stop.code
    except Interrupted:
        print(PREFIX + "interrupted", file=sys.stderr)
        return 130
    finally:
        for path in list(TEMPS) + run.bodies:
            discard(path)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ))
