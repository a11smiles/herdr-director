"""Rerun a merge train's failing QA matrix rows on the default branch and compare the failing tests by name.
Run through baseline-compare:
usage: baseline-compare --evidence <qa-matrix evidence folder> [--json <file>]

This docstring is the script's only definition: its usage, inputs, output lines, checks, exit codes and gh call bound.

Inputs
- --evidence <folder>: the folder qa-matrix.sh wrote for the train's head: its evidence.md (the head line `PR <n> at
  head <sha>.` or `Commit <sha>.`, then one `## <row id>` section per row holding `- Result: <result>`), and each row's
  report file below it.
- --json <file>: where the full detail goes (default: detail.json in the run folder, below).
- The project's values, all from .process/project.json beside this script's folder, never from the script:
  repository.slug, repository.defaultBranch, baselineCompare.qaMatrix (the project's qa-matrix command, a path relative
  to the repository root), baselineCompare.bugLabel (the label of the `bug` type; it must be one of labels.type, which
  lists the type labels but not which one is the Bug), sqlPools.variable (the pool environment variable: its value is
  recorded in the summary line and the detail, and the whole environment is passed to qa-matrix unchanged) and each
  matrix entry's failures: {parser, path}. It reads no tracker, status or field value and looks up no field or option
  ID: it sets no field (filing Bugs is another script's job).
- The environment of the caller, passed to qa-matrix unchanged. TMPDIR must name a folder.

What it does
1. Reads evidence.md. A row whose recorded result holds EXEMPT passes through: its line is printed with its marking
   unchanged, and it is never rerun or counted as failing. A PASS row is counted. A FAIL row is a failing row. A row
   BLOCKED or PENDING on the train is UNSETTLED (it isn't a test failure and can't be compared).
2. Reads each failing row's train report: the row's `failures: {parser, path}` in project.json, path relative to the
   evidence folder (never absolute, empty, with a .. part or NUL, and it must resolve inside the folder). A parser
   returns the set of fully qualified failing test names: trx (.NET, UnitTestResult outcome Failed, testName), junit (XML,
   a testcase with a failure or error child, classname.name), unittest (Python's text summary, `FAIL:` and `ERROR:`
   lines, module.Class.test), vitest-json (assertionResults with status failed, `<file> > <fullName>`, the file below
   the qa-matrix clone), playwright-json (a test whose last result failed, `<file> > <titles>`). XML with a DTD or entity
   declaration is refused. A row with no parser, an unreadable or malformed report, or a report that names no failing
   test (the empty set is a subset of anything, so a failure no parser sees, such as a build error, must never pass as
   baseline) is UNSETTLED with the reason and is not rerun. The reasons: `no parser`, `train report unreadable: <why>`,
   `train report names no failing test`, `train row <BLOCKED or PENDING result>`.
3. Fetches origin's default branch now (`git fetch origin` of repository.defaultBranch), records the SHA of
   origin/<defaultBranch> (`git rev-parse`, 40 lowercase hex digits), then runs the project's qa-matrix once with
   `--ref <sha> --rows <the rows to compare, comma-separated>`, its output kept in the run folder (main-qa-matrix.out).
   Its last stdout line is the main evidence.md; qa-matrix's exit 0 or 1 is a finished run, any other exit is exit 3.
4. Reads the main report of each rerun row the same way. A row BLOCKED, PENDING or missing on main, or whose main report
   is unreadable or names no failing test, is UNSETTLED with the reason (`main run <result>`, `main run has no row <id>`,
   `main report unreadable: <why>`, `main report names no failing test`), never BASELINE.
5. Gives each rerun row its verdict: BASELINE (the row fails on main too and the train's failing set is a subset of
   main's), NEW (some test fails only on the train: those tests, a real failure), TRAIN-ONLY (the row passes on main,
   a real failure) or UNSETTLED.
6. Finds an open Bug for each distinct test of the BASELINE rows with one GraphQL query per 20 tests, each test an alias
   (at most 20 aliases a query) `search(type: ISSUE, query: <text>, first: 10)`, <text> being
   `repo:<slug> is:issue is:open label:"<bugLabel>" "<test>"` written as a GraphQL string. A test longer than 200
   characters is searched by its last 200 characters (GitHub refuses a longer search text), and a quote or control
   character in it is searched as a space. The answer is the lowest-numbered issue that names the whole test in its
   title or body (checked here, not trusted from the search).

Output (stdout, at most 40 lines: one line per item and a final summary line; nothing prints a log, diff or command
output; full detail goes to the --json file or detail.json, and logs to files under the run folder). Every printed line,
stderr's too, has each control character (CR, LF, tab, the rest of C0, DEL, C1, and the Unicode line and paragraph
separators) written as an escape (\\n, \\t, \\x1b, \\u2028), and a backslash written \\\\, so no test name, row id,
reason or pool value makes a second line. `<tests>` below lists at most 10 names joined by `, `, then
` and <K> more (--json)` (K the names left out; the full list is in the --json file).
- `<row id>: <recorded result>`: an EXEMPT row, as recorded.
- `baseline (fails on main <sha>): <tests> — #<issue>`: a BASELINE row's tests that one open Bug names; one line per Bug
  (lowest number first), `<tests>` the names joined by `, `.
- `baseline (fails on main <sha>): <tests> — no open Bug`: the BASELINE row's tests no open Bug names (baseline-bugs files them).
- `<row id>: NEW: <tests>`, `<row id>: TRAIN-ONLY (passes on main <sha>)`, `<row id>: UNSETTLED: <reason>`.
- `baseline-compare: resumed from <state file> (main <sha>)`: first line of a rerun that took the main run from the
  state of an earlier one.
- `baseline-compare: <n> failing rows: <b> baseline, <n> new, <t> train-only, <u> unsettled, <e> exempt; <p> passed;
  main <sha> | main not rerun; <pool variable>=<value> when set; run folder <path>; main evidence <path>; detail <path>`:
  the last line. With more than 39 item lines, the first 38 print, then the line
  `baseline-compare: <n> more lines, see <detail file>`, so the output stays within 40 lines.
- When baselineCompare (or one of its keys, repository.slug or repository.defaultBranch) is missing from project.json:
  one line `baseline-compare: <key> is missing from project.json; the capability is off`, and exit 0 (opt-in).

State: the run folder is $TMPDIR/process/baseline-compare/<train head>/ (mode 0700). It holds state.json (the main SHA,
the main evidence folder and each test's Bug found so far, written after the main run and after each query), the
detail file (detail.json) and the logs. A rerun on the same evidence resumes from state.json only when the run that
wrote it ended with exit 75 (state.json says `resumable`): no second fetch or main run, its main SHA reused, only the
tests not yet searched are asked. A run that finished, or ended any other way, is not resumed: the next run fetches
main again, so it never reuses a main SHA that has moved.

stderr (one line each; nothing else is printed there; the exit code follows each):
- `usage: baseline-compare --evidence <qa-matrix evidence folder> [--json <file>]` (exit 1).
- Exit 1, bad arguments or config, `baseline-compare: <what>`: `<folder> is not a folder`, `<folder> has no evidence.md`,
  `<path> has no `PR <n> at head <sha>.` or `Commit <sha>.` line`, `<path> can't be read: <why>`, `<path> is not a JSON
  object`, `set_status.py can't be loaded: <why>`, `qa-matrix.py can't be loaded: <why>`, `project.json's <key> must be an
  object`, `project.json's baselineCompare has an unknown key <key>`, `baselineCompare.qaMatrix must be a relative path with no .. part`,
  `baselineCompare.bugLabel must be one of labels.type`, `repository.slug must be <owner>/<name>`,
  `repository.defaultBranch isn't a branch name`, `sqlPools.variable must be a non-empty string`, `project.json's matrix
  must be a list`, `matrix row <id>: failures must be a parser (<parsers>) and a relative path with no .. part`,
  `TMPDIR is unset or not a folder`, `the run folder <path> can't be made: <why>`, `the run folder <path> can't be
  written`, `--json <file> is a folder`, `--json <file>: its folder doesn't exist`, `--json <file>: its folder can't be
  written`. The run folder and the --json file are checked before any fetch or rerun.
- Exit 3, a call failed or its output has the wrong shape, `baseline-compare: <what>`: `git can't start: <why>`,
  `git <command> failed (exit <n>)`, `git rev-parse gave no 40-digit commit`, `qa-matrix can't start: <why>`,
  `qa-matrix exited <n>`, `qa-matrix's last line isn't an evidence file`, `<path> can't be read`, `gh api graphql returned
  an answer of the wrong shape`, or the first 300 characters of gh's own failure text. An evidence.md read whole or not at
  all: `<path> line <n>: the heading `<text>` isn't a matrix row id`, `... the row <id> isn't in the project's matrix`,
  `... the row <id> is listed twice`, `... the row <id> has no `- Result:` line`, `... `<line>` is a result line outside a
  row section`, `... the row <id> has `<line>`, which isn't its one `- Result: <result>` line` (the headings `## Row
  timing` and `## External waits`, which qa-matrix.py's NON_ROW_HEADINGS names, are the headings that aren't rows; a row
  with no result line is reported at its own heading's line, whether another heading or the end of the file follows).
- Exit 75: `baseline-compare: rate limited; state saved in <state file>; rerun to resume`.
- Exit 130: `baseline-compare: interrupted`.

Checks: the evidence's head line and rows, read whole (a row dropped for its shape would hide a failure); the project's
keys and their types (bugLabel in labels.type); each parser's report (unreadable, malformed, DTD, outside the folder, no
failing test); the subset of the train's set in main's; the rate limit (a gh failure naming it, or rateLimit.remaining 0
in an answer); each answer's shape.

Interrupt: SIGINT, SIGTERM or SIGHUP while qa-matrix runs passes SIGINT to qa-matrix (never SIGKILL first), which stops
its row and removes its clone; baseline-compare waits up to 45 seconds (qa-matrix's own 30 to stop a row, and a margin),
then kills what is left, removes its own temporary files and exits 130.

gh: every call goes through set_status.py's gh (loaded from this folder). Reads are batched GraphQL with aliases. The most
gh calls one run makes is ceil(T / 20), T the distinct failing tests of the BASELINE rows (none when T is 0); a rerun
after a rate limit asks only for the rest. No other gh call is made, so no project, field or option is read.

Exit codes: 0 done, nothing wrong (every failing row BASELINE with an open Bug, no failing row at all, or the capability
is off); 1 bad arguments or config; 2 done, something found that needs an agent: any NEW, TRAIN-ONLY or UNSETTLED row,
or a baseline test with no open Bug (the lines say which); 3 a gh, git or command call failed or returned output of
the wrong shape; 75 rate limited, after writing the state, so a rerun resumes; 130 interrupted, with no traceback and
its temporary files removed.
"""
import importlib.util
import json
import os
import re
import runpy
import signal
import subprocess
import sys
import xml.etree.ElementTree as ElementTree

sys.dont_write_bytecode = True
USAGE = "usage: baseline-compare --evidence <qa-matrix evidence folder> [--json <file>]"
HERE = os.path.dirname(os.path.realpath(__file__))
PROCESS = os.path.dirname(HERE)
ROOT = os.path.dirname(PROCESS)
PROJECT_FILE = os.path.join(PROCESS, "project.json")
LOCAL_KIT = os.path.basename(PROCESS) == ".process" and not os.path.isfile(os.path.join(PROCESS, "release-manifest.json"))
HEAD_LINE = re.compile(r"(?:PR [1-9][0-9]* at head|Commit) ([0-9a-f]{40})\.")
ROW_ID = re.compile(r"[a-z0-9][a-z0-9-]*")
OID = re.compile(r"[0-9a-f]{40}")
SLUG = re.compile(r"[^/\s]+/[^/\s]+")
BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]*")
RATE_LIMIT = re.compile(r"rate limit|abuse detection", re.IGNORECASE)
UNITTEST_LINE = re.compile(r"^(?:FAIL|ERROR): (\S+) \(([A-Za-z0-9_.]+)\)", re.MULTILINE)
CONTROL = re.compile("[\x00-\x1f\x7f-\x9f  ]")  # what could make one printed line several
NAMES_PER_LINE = 10# the most test names one output line lists; the full list is in the --json file
SEARCH_TEXT = 200  # the most characters of a test name searched for (GitHub's limit is 256); the whole name is checked
ALIASES = 20  # the most aliases in one GraphQL query
MAX_LINES = 40  # the most lines on stdout, summary included
MAX_REPORT = 64 * 1024 * 1024  # the largest report read, in bytes
KEYS = ("baselineCompare", "baselineCompare.qaMatrix", "baselineCompare.bugLabel", "repository.slug",
        "repository.defaultBranch")
QA_MATRIX_STOP = 45  # seconds an interrupted qa-matrix has to stop its row and remove its clone (its own STOP is 30)
TEMPS = []  # temporary files being written, removed on any way out


class Stop(Exception):
    """The run ends with exit code `code`, printing `message` (when any) on stderr."""

    def __init__(self, code, message=None):
        super().__init__(message)
        self.code, self.message = code, message


class ReportError(Exception):
    """A report that can't be used; the message says why."""


class Off(Exception):
    """The capability is off: the message is the one line to print."""


def xml_root(text):
    """The root element of the XML `text`; a ReportError for a DTD or entity declaration or text that isn't XML."""
    if re.search(r"<!(?:DOCTYPE|ENTITY)", text, re.IGNORECASE):
        raise ReportError("a DTD or entity declaration is refused")
    try:
        return ElementTree.fromstring(text.encode("utf-8"))
    except (ElementTree.ParseError, ValueError):
        raise ReportError("not well-formed XML")


def local(tag):
    """An element's tag without its namespace."""
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def parse_trx(text):
    """The testName of each UnitTestResult whose outcome is Failed."""
    root = xml_root(text)
    if local(root.tag) != "TestRun":
        raise ReportError("not a trx report")
    return {element.get("testName") for element in root.iter()
            if local(element.tag) == "UnitTestResult" and element.get("outcome") == "Failed" and element.get("testName")}


def parse_junit(text):
    """`classname.name` of each testcase with a failure or error child."""
    root = xml_root(text)
    if local(root.tag) not in ("testsuites", "testsuite"):
        raise ReportError("not a JUnit report")
    found = set()
    for case in root.iter():
        if local(case.tag) == "testcase" and case.get("name") and any(
                local(child.tag) in ("failure", "error") for child in case):
            found.add("%s.%s" % (case.get("classname"), case.get("name")) if case.get("classname") else case.get("name"))
    return found


def parse_unittest(text):
    """module.Class.test of each `FAIL:` or `ERROR:` line of Python's unittest summary."""
    found = set()
    for test, where in UNITTEST_LINE.findall(text):
        found.add(where if where.endswith("." + test) else "%s.%s" % (where, test))
    return found


def json_report(text, what):
    """The JSON object `text`; a ReportError when it isn't a JSON object."""
    try:
        found = json.loads(text)
    except ValueError:
        raise ReportError("not JSON")
    if not isinstance(found, dict):
        raise ReportError("not a %s report" % what)
    return found


def below_clone(path):
    """`path` with the qa-matrix clone's folder and what is above it removed, so a train and a main run name a file the
    same way."""
    path = path.replace("\\", "/")
    index = path.rfind("/clone/")
    return path[index + len("/clone/"):] if index >= 0 else path


def parse_vitest(text):
    """`<file> > <fullName>` of each assertion whose status is failed."""
    report = json_report(text, "vitest")
    files = report.get("testResults")
    if not isinstance(files, list):
        raise ReportError("not a vitest report")
    found = set()
    for result in files:
        if not (isinstance(result, dict) and isinstance(result.get("name"), str)
                and isinstance(result.get("assertionResults"), list)):
            raise ReportError("not a vitest report")
        for assertion in result["assertionResults"]:
            if not isinstance(assertion, dict):
                raise ReportError("not a vitest report")
            if assertion.get("status") == "failed" and isinstance(assertion.get("fullName"), str):
                found.add("%s > %s" % (below_clone(result["name"]), assertion["fullName"]))
    return found


def playwright_suite(suite, titles, found):
    """Adds to `found` the failing tests of the Playwright `suite` and the suites below it."""
    if not isinstance(suite, dict):
        raise ReportError("not a Playwright report")
    title = suite.get("title") if isinstance(suite.get("title"), str) else ""
    here = titles if not title or title == suite.get("file") else titles + [title]
    specs, children = suite.get("specs", []), suite.get("suites", [])
    if not (isinstance(specs, list) and isinstance(children, list)):
        raise ReportError("not a Playwright report")
    for spec in specs:
        if not (isinstance(spec, dict) and isinstance(spec.get("tests", []), list)):
            raise ReportError("not a Playwright report")
        for test in spec.get("tests", []):
            results = test.get("results") if isinstance(test, dict) else None
            if not isinstance(results, list):
                raise ReportError("not a Playwright report")
            if results and isinstance(results[-1], dict) and results[-1].get("status") in (
                    "failed", "timedOut", "interrupted"):
                name = spec.get("file") or suite.get("file") or ""
                found.add("%s > %s" % (name, " > ".join(here + [str(spec.get("title"))])))
    for child in children:
        playwright_suite(child, here, found)


def parse_playwright(text):
    """`<file> > <titles>` of each test whose last result failed, timed out or was interrupted."""
    suites = json_report(text, "Playwright").get("suites")
    if not isinstance(suites, list):
        raise ReportError("not a Playwright report")
    found = set()
    for suite in suites:
        playwright_suite(suite, [], found)
    return found


PARSERS = {"trx": parse_trx, "junit": parse_junit, "unittest": parse_unittest, "vitest-json": parse_vitest,
           "playwright-json": parse_playwright}


def set_status_module():
    """set_status.py beside this script: its gh is the call path every gh call here uses."""
    module_file = "set_status.py" if LOCAL_KIT else "gh_process.py"
    spec = importlib.util.spec_from_file_location("set_status", os.path.join(HERE, module_file))
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except (OSError, ImportError, SyntaxError) as error:
        raise Stop(1, "baseline-compare: %s can't be loaded: %s" % (module_file, error))
    return module


def non_row_headings():
    """The `## ` headings of an evidence.md that aren't rows, from qa-matrix.py beside this script (the one definition,
    the names timing_table writes)."""
    spec = importlib.util.spec_from_file_location("qa_matrix", os.path.join(HERE, "qa-matrix.py"))
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
        return module.NON_ROW_HEADINGS
    except (OSError, ImportError, SyntaxError, AttributeError) as error:
        raise Stop(1, "baseline-compare: qa-matrix.py can't be loaded: %s" % error)


def write_json(path, data):
    """Writes `data` to `path` as JSON, mode 0600, through a temporary file replaced into place; the temporary file is
    removed on every way out."""
    temp = path + ".tmp"
    TEMPS.append(temp)
    try:
        descriptor = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
            f.write("\n")
        os.replace(temp, path)
    finally:
        if os.path.lexists(temp):
            os.remove(temp)
        TEMPS.remove(temp)


def parse_arguments(args):
    """(evidence folder, json file or None) from `args`; a Stop with the usage line otherwise."""
    found, index = {}, 0
    while index < len(args):
        if args[index] not in ("--evidence", "--json") or args[index] in found or index + 1 >= len(args) \
                or not args[index + 1]:
            raise Stop(1, USAGE)
        found[args[index]] = args[index + 1]
        index += 2
    if "--evidence" not in found:
        raise Stop(1, USAGE)
    return found["--evidence"], found.get("--json")


def relative_path(value):
    """Whether `value` is a non-empty relative path with no .. part and no NUL."""
    return (isinstance(value, str) and value != "" and "\0" not in value and not os.path.isabs(value)
            and ".." not in value.replace("\\", "/").split("/"))


def read_project():
    """project.json as a dict; a Stop when it can't be read."""
    try:
        with open(PROJECT_FILE, encoding="utf-8") as f:
            found = json.load(f)
    except (OSError, ValueError) as error:
        raise Stop(1, "baseline-compare: %s can't be read: %s" % (PROJECT_FILE, getattr(error, "strerror", None) or error))
    if not isinstance(found, dict):
        raise Stop(1, "baseline-compare: %s is not a JSON object" % PROJECT_FILE)
    return found


def section(project, key):
    """project[key] as a dict, or None when it is missing; a Stop when it isn't an object."""
    if key not in project:
        return None
    if not isinstance(project[key], dict):
        raise Stop(1, "baseline-compare: project.json's %s must be an object" % key)
    return project[key]


def configure(project):
    """The settings from project.json as a dict; an Off naming the first missing key; a Stop for a wrong value."""
    if os.path.isfile(os.path.join(PROCESS, "config.json")):
        project = runpy.run_path(os.path.join(HERE, "train_project.py"))["effective_project"](project)
    compare, repository = section(project, "baselineCompare"), section(project, "repository")
    labels, pools = section(project, "labels"), section(project, "sqlPools")
    for key in KEYS:
        head, _, tail = key.partition(".")
        holder = {"baselineCompare": compare, "repository": repository}[head]
        if holder is None or (tail and tail not in holder):
            raise Off("baseline-compare: %s is missing from project.json; the capability is off" % key)
    unknown = [key for key in compare if key not in ("qaMatrix", "bugLabel")]
    if unknown:
        raise Stop(1, "baseline-compare: project.json's baselineCompare has an unknown key %s" % unknown[0])
    if not relative_path(compare["qaMatrix"]):
        raise Stop(1, "baseline-compare: baselineCompare.qaMatrix must be a relative path with no .. part")
    types = (labels or {}).get("type")
    if not (isinstance(compare["bugLabel"], str) and isinstance(types, list) and compare["bugLabel"] in types):
        raise Stop(1, "baseline-compare: baselineCompare.bugLabel must be one of labels.type")
    if not (isinstance(repository["slug"], str) and SLUG.fullmatch(repository["slug"])):
        raise Stop(1, "baseline-compare: repository.slug must be <owner>/<name>")
    branch = repository["defaultBranch"]
    if not (isinstance(branch, str) and BRANCH.fullmatch(branch) and ".." not in branch):
        raise Stop(1, "baseline-compare: repository.defaultBranch isn't a branch name")
    variable = None
    if pools is not None and "variable" in pools:
        variable = pools["variable"]
        if not (isinstance(variable, str) and variable):
            raise Stop(1, "baseline-compare: sqlPools.variable must be a non-empty string")
    return {"qa_matrix": compare["qaMatrix"], "bug_label": compare["bugLabel"], "slug": repository["slug"],
            "branch": branch, "pool": variable, "parsers": parser_map(project), "ids": matrix_ids(project)}


def matrix_ids(project):
    """The set of the project's matrix ids."""
    entries = project.get("matrix", [])
    return {entry["id"] for entry in entries if isinstance(entry, dict) and isinstance(entry.get("id"), str)}


def parser_map(project):
    """{matrix id: (parser name, report path)} for each matrix entry that declares failures; a Stop for a bad one."""
    entries = project.get("matrix", [])
    if not isinstance(entries, list):
        raise Stop(1, "baseline-compare: project.json's matrix must be a list")
    found = {}
    for entry in entries:
        if not (isinstance(entry, dict) and "failures" in entry):
            continue
        row, failures = entry.get("id"), entry["failures"]
        if not (isinstance(failures, dict) and set(failures) == {"parser", "path"}
                and failures["parser"] in PARSERS and relative_path(failures["path"])):
            raise Stop(1, "baseline-compare: matrix row %s: failures must be a parser (%s) and a relative path with "
                          "no .. part" % (row, ", ".join(PARSERS)))
        found[row] = (failures["parser"], failures["path"])
    return found


def parse_evidence(text, ids, path):
    """(head sha or None, {row id: result}) from the text of the evidence file `path`, rows in file order. `ids` are the
    project's matrix ids. A shape it can't read whole is a Stop (exit 3) naming it, never a row dropped: a `- Result:`
    line outside a row section or not written `- Result: <result>`, a `## ` heading that isn't a matrix row id exactly
    (the headings qa-matrix.py's NON_ROW_HEADINGS names excepted), an id the matrix doesn't hold, an id twice, a row
    with no result line or two."""
    head, rows, current, seen, others = None, {}, None, set(), non_row_headings()
    where = lambda number: "baseline-compare: %s line %d" % (path, number)
    heading = 0  # the line number of the current row's heading
    for number, line in enumerate(text.splitlines(), 1):
        if line.startswith("## "):
            if current is not None and current not in rows:
                raise Stop(3, "%s: the row %s has no `- Result:` line" % (where(heading), current))
            title = line[3:]
            current = None
            if title in others:
                continue
            if not ROW_ID.fullmatch(title):
                raise Stop(3, "%s: the heading `%s` isn't a matrix row id" % (where(number), title))
            if title not in ids:
                raise Stop(3, "%s: the row %s isn't in the project's matrix" % (where(number), title))
            if title in seen:
                raise Stop(3, "%s: the row %s is listed twice" % (where(number), title))
            current, heading = title, number
            seen.add(title)
        elif line.startswith("- Result:"):
            if current is None:
                raise Stop(3, "%s: `%s` is a result line outside a row section" % (where(number), line))
            if not line.startswith("- Result: ") or current in rows:
                raise Stop(3, "%s: the row %s has `%s`, which isn't its one `- Result: <result>` line" % (
                    where(number), current, line))
            rows[current] = line[len("- Result: "):]
        elif current is None and head is None and HEAD_LINE.fullmatch(line):
            head = HEAD_LINE.fullmatch(line).group(1)
    if current is not None and current not in rows:
        raise Stop(3, "%s: the row %s has no `- Result:` line" % (where(heading), current))
    return head, rows


def read_evidence(folder, ids):
    """(head sha, {row id: result}) of the evidence folder `folder`; a Stop (exit 1) when it isn't evidence, exit 3 when
    its rows can't be read whole."""
    if not os.path.isdir(folder):
        raise Stop(1, "baseline-compare: %s is not a folder" % folder)
    path = os.path.join(folder, "evidence.md")
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            head, rows = parse_evidence(f.read(), ids, path)
    except OSError:
        raise Stop(1, "baseline-compare: %s has no evidence.md" % folder)
    if head is None:
        raise Stop(1, "baseline-compare: %s has no `PR <n> at head <sha>.` or `Commit <sha>.` line" % path)
    return head, rows


def read_report(folder, relative):
    """The text of the report `relative` below the evidence folder `folder`; a ReportError when it can't be read."""
    base = os.path.realpath(folder)
    target = os.path.realpath(os.path.join(folder, relative))
    if os.path.commonpath([base, target]) != base:
        raise ReportError("it is outside the evidence folder")
    try:
        if not os.path.isfile(target) or os.path.getsize(target) > MAX_REPORT:
            raise ReportError("it is missing, not a file or too large")
        with open(target, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError as error:
        raise ReportError("can't be read: %s" % error.strerror)


def failing_tests(config, folder, row_id, side):
    """(set of failing tests, None) of row `row_id`'s report in `folder`, or (None, reason) naming `side` (train or
    main) when it has no parser, can't be read or names no failing test."""
    if row_id not in config["parsers"]:
        return None, "no parser"
    parser, path = config["parsers"][row_id]
    try:
        found = PARSERS[parser](read_report(folder, path))
    except ReportError as error:
        return None, "%s report unreadable: %s" % (side, error)
    return (found, None) if found else (None, "%s report names no failing test" % side)


def stdout_line(path):
    """The last non-empty line of the file `path`."""
    with open(path, encoding="utf-8", errors="replace") as f:
        lines = [line.strip() for line in f.read().splitlines() if line.strip()]
    return lines[-1] if lines else ""


def git(arguments, log):
    """The stdout of `git -C <root> <arguments>`, its output kept in `log`; a Stop (exit 3) when it fails."""
    try:
        done = subprocess.run(["git", "-C", ROOT] + arguments, capture_output=True, text=True, errors="replace")
    except OSError as error:
        raise Stop(3, "baseline-compare: git can't start: %s" % error.strerror)
    with open(log, "a", encoding="utf-8") as f:
        f.write("git %s: exit %d\n%s%s" % (" ".join(arguments), done.returncode, done.stdout, done.stderr))
    if done.returncode != 0:
        raise Stop(3, "baseline-compare: git %s failed (exit %d)" % (arguments[0], done.returncode))
    return done.stdout


def fetch_main(config, folder):
    """The SHA of origin/<defaultBranch>, fetched now."""
    branch = config["branch"]
    log = os.path.join(folder, "git.log")
    git(["fetch", "--quiet", "origin", "+refs/heads/%s:refs/remotes/origin/%s" % (branch, branch)], log)
    sha = git(["rev-parse", "refs/remotes/origin/%s" % branch], log).strip()
    if not OID.fullmatch(sha):
        raise Stop(3, "baseline-compare: git rev-parse gave no 40-digit commit")
    return sha


def stop_qa_matrix(process):
    """Passes SIGINT to qa-matrix, which stops its row and removes its clone, waits up to QA_MATRIX_STOP seconds for it to
    end, then kills what is left of its session and reaps it. A second signal while waiting kills at once."""
    try:
        os.kill(process.pid, signal.SIGINT)
        process.wait(QA_MATRIX_STOP)
    except (subprocess.TimeoutExpired, ProcessLookupError, KeyboardInterrupt):
        pass  # still running, gone, or told again: killed below
    finally:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass  # nothing of its session is left
        process.wait()


def rerun_main(config, sha, rows, folder, environ):
    """The evidence folder of the project's qa-matrix run of `rows` at `sha`; a Stop (exit 3) when it can't run or
    doesn't end with an evidence.md path."""
    matrix = os.path.join(ROOT, config["qa_matrix"])
    if config["qa_matrix"] == "@process" or (not LOCAL_KIT and config["qa_matrix"] == ".process/scripts/qa-matrix.sh"):
        matrix = os.path.join(HERE,"qa-matrix.sh")
    command = [matrix, "--ref", sha, "--rows", ",".join(rows)]
    output = os.path.join(folder, "main-qa-matrix.out")
    with open(output, "wb") as out, open(os.path.join(folder, "main-qa-matrix.err"), "wb") as err:
        try:
            # Its own session, so a terminal's SIGINT reaches it only once, through stop_qa_matrix.
            process = subprocess.Popen(command, cwd=ROOT, env=dict(environ), stdin=subprocess.DEVNULL, stdout=out,
                                       stderr=err, start_new_session=True)
        except OSError as error:
            raise Stop(3, "baseline-compare: qa-matrix can't start: %s" % error.strerror)
        try:
            code = process.wait()
        except BaseException:  # SIGINT, SIGTERM or SIGHUP through terminated()
            stop_qa_matrix(process)
            raise
    if code not in (0, 1):
        raise Stop(3, "baseline-compare: qa-matrix exited %d" % code)
    last = stdout_line(output)
    if os.path.basename(last) != "evidence.md" or not os.path.isfile(last):
        raise Stop(3, "baseline-compare: qa-matrix's last line isn't an evidence file")
    return os.path.dirname(last)


def load_state(path, evidence, rows):
    """The saved state of an earlier run on this evidence that covers `rows`, or None."""
    try:
        with open(path, encoding="utf-8") as f:
            state = json.load(f)
        if (state["version"] == 1 and state["resumable"] is True and state["evidence"] == evidence
                and OID.fullmatch(state["main_sha"])
                and set(rows) <= set(state["rows"]) and isinstance(state["bugs"], dict)
                and os.path.isfile(os.path.join(state["main_evidence"], "evidence.md"))):
            return state
    except (OSError, ValueError, KeyError, TypeError):
        return None  # an unreadable, partial or foreign state file is no state to resume: the run starts fresh
    return None


def rate_limited(state, state_path):
    """Marks `state` resumable, saves it and returns the Stop for a rate limit, naming it: only a run that ended with exit
    75 is resumed."""
    state["resumable"] = True
    write_json(state_path, state)
    return Stop(75, "baseline-compare: rate limited; state saved in %s; rerun to resume" % state_path)


def search_query(config, tests):
    """One GraphQL query holding an aliased search of open Bugs for each of `tests` (at most ALIASES)."""
    parts = []
    for index, test in enumerate(tests):
        phrase = CONTROL.sub(" ", test.replace('"', " "))[-SEARCH_TEXT:]  # GitHub refuses a longer search text
        search = 'repo:%s is:issue is:open label:"%s" "%s"' % (config["slug"], config["bug_label"], phrase)
        parts.append("t%d: search(type: ISSUE, query: %s, first: 10) { nodes { ... on Issue { number title body } } }"
                     % (index, json.dumps(search)))
    return "query { rateLimit { remaining resetAt } %s }" % " ".join(parts)


def read_answer(answer, count):
    """(remaining calls, [issue lists]) from a query's answer; a Stop (exit 3) for the wrong shape."""
    wrong = Stop(3, "baseline-compare: gh api graphql returned an answer of the wrong shape")
    data = answer.get("data") if isinstance(answer, dict) else None
    limit = data.get("rateLimit") if isinstance(data, dict) else None
    remaining = limit.get("remaining") if isinstance(limit, dict) else None
    if not isinstance(remaining, int) or isinstance(remaining, bool):
        raise wrong
    found = []
    for index in range(count):
        alias = data.get("t%d" % index)
        nodes = alias.get("nodes") if isinstance(alias, dict) else None
        if not (isinstance(nodes, list) and all(isinstance(node, dict) and isinstance(node.get("number"), int)
                                                 for node in nodes)):
            raise wrong
        found.append(nodes)
    return remaining, found


def lowest_bug(test, issues):
    """The lowest issue number among `issues` whose title or body names `test`, or None."""
    numbers = [issue["number"] for issue in issues
               if test in "%s\n%s" % (issue.get("title") or "", issue.get("body") or "")]
    return min(numbers) if numbers else None


def find_bugs(config, tests, state, state_path):
    """Looks up the open Bug of each of `tests` not already in state["bugs"], one query per ALIASES tests, saving the
    state after each; a Stop for a rate limit (75) or a failed or misshapen call (3)."""
    todo = [test for test in tests if test not in state["bugs"]]
    gh = set_status_module()
    for start in range(0, len(todo), ALIASES):
        chunk = todo[start:start + ALIASES]
        try:
            answer = gh.gh("api", "graphql", "-f", "query=" + search_query(config, chunk))
        except gh.Failure as failure:
            if RATE_LIMIT.search(str(failure)):
                raise rate_limited(state, state_path)
            raise Stop(3, "baseline-compare: " + " ".join(str(failure).split())[:300])
        remaining, found = read_answer(answer, len(chunk))
        for test, issues in zip(chunk, found):
            state["bugs"][test] = lowest_bug(test, issues)
        write_json(state_path, state)
        if remaining == 0:
            raise rate_limited(state, state_path)


def compare_rows(config, train, main_folder):
    """{row id: (verdict, tests or None, reason or None)} for `train`, {row id: its failing tests}, against the main
    evidence folder `main_folder`."""
    verdicts = {}
    path = os.path.join(main_folder, "evidence.md")
    main = parse_evidence(read_text(path), config["ids"], path)[1]
    for row_id, tests in train.items():
        result = main.get(row_id)
        if result is None:
            verdicts[row_id] = ("UNSETTLED", None, "main run has no row %s" % row_id)
        elif result == "PASS":
            verdicts[row_id] = ("TRAIN-ONLY", sorted(tests), None)
        elif result != "FAIL":
            verdicts[row_id] = ("UNSETTLED", None, "main run %s" % result)
        else:
            found, reason = failing_tests(config, main_folder, row_id, "main")
            if reason:
                verdicts[row_id] = ("UNSETTLED", None, reason)
            else:
                new = sorted(tests - found)
                verdicts[row_id] = ("NEW", new, None) if new else ("BASELINE", sorted(tests), None)
    return verdicts


def read_text(path):
    """The text of the main evidence file; a Stop (exit 3) when it can't be read."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        raise Stop(3, "baseline-compare: %s can't be read" % path)


def classify(config, folder, results):
    """(rows, passed): `rows` the list of dicts {id, result, verdict, tests, reason} in evidence order, with a verdict
    only where the train alone settles it (EXEMPT, UNSETTLED) and "COMPARE" for a failing row with train tests; `passed`
    the count of PASS rows."""
    rows, passed = [], 0
    for row_id, result in results.items():
        row = {"id": row_id, "result": result, "verdict": None, "tests": None, "reason": None}
        if "EXEMPT" in result:
            row["verdict"] = "EXEMPT"
        elif result == "PASS":
            passed += 1
            continue
        elif result == "FAIL":
            tests, reason = failing_tests(config, folder, row_id, "train")
            if tests:
                row.update(verdict="COMPARE", tests=tests)
            else:
                row.update(verdict="UNSETTLED", reason=reason)
        else:
            row.update(verdict="UNSETTLED", reason="train row %s" % result)
        rows.append(row)
    return rows, passed


def escaped(text):
    """`text` with each control character (C0, DEL, C1, and the Unicode line and paragraph separators) written as an
    escape (\\n, \\t, \\x1b, \\u2028) and each backslash doubled first, so a printed line can't be more than one line
    and a name holding a backslash and an n differs from one holding a newline."""
    text = text.replace("\\", "\\\\")
    return CONTROL.sub(lambda found: found.group().encode("unicode_escape").decode("ascii"), text)


def listed(tests):
    """At most NAMES_PER_LINE of the test names joined by `, `, then ` and <K> more (--json)` for the rest."""
    text = ", ".join(tests[:NAMES_PER_LINE])
    more = len(tests) - NAMES_PER_LINE
    return text + " and %d more (--json)" % more if more > 0 else text


def item_lines(row, sha):
    """The output lines of one verdict row."""
    verdict, tests = row["verdict"], row["tests"]
    if verdict == "EXEMPT":
        return ["%s: %s" % (row["id"], row["result"])]
    if verdict == "UNSETTLED":
        return ["%s: UNSETTLED: %s" % (row["id"], row["reason"])]
    if verdict == "NEW":
        return ["%s: NEW: %s" % (row["id"], listed(tests))]
    if verdict == "TRAIN-ONLY":
        return ["%s: TRAIN-ONLY (passes on main %s)" % (row["id"], sha)]
    lines = []
    bugs = row["bugs"]
    for number in sorted({found for found in bugs.values() if found is not None}):
        named = [test for test in tests if bugs[test] == number]
        lines.append("baseline (fails on main %s): %s — #%d" % (sha, listed(named), number))
    missing = [test for test in tests if bugs[test] is None]
    if missing:
        lines.append("baseline (fails on main %s): %s — no open Bug" % (sha, listed(missing)))
    return lines


def run_folder(environ, head):
    """$TMPDIR/process/baseline-compare/<head>/, made mode 0700; a Stop (exit 1) when TMPDIR is unusable."""
    tmpdir = environ.get("TMPDIR")
    if not tmpdir or not os.path.isdir(tmpdir):
        raise Stop(1, "baseline-compare: TMPDIR is unset or not a folder")
    folder = os.path.join(os.path.abspath(tmpdir), "process", "baseline-compare", head)
    try:
        os.makedirs(folder, exist_ok=True)
        os.chmod(folder, 0o700)
    except OSError as error:
        raise Stop(1, "baseline-compare: the run folder %s can't be made: %s" % (folder, error.strerror))
    if not os.access(folder, os.W_OK | os.X_OK):
        raise Stop(1, "baseline-compare: the run folder %s can't be written" % folder)
    return folder


def check_json_target(path):
    """Checks that the --json file `path` can be written: not a folder, in a folder that exists and can be written; a Stop
    (exit 1) otherwise."""
    if os.path.isdir(path):
        raise Stop(1, "baseline-compare: --json %s is a folder" % path)
    parent = os.path.dirname(os.path.abspath(path))
    if not os.path.isdir(parent):
        raise Stop(1, "baseline-compare: --json %s: its folder doesn't exist" % path)
    if not os.access(parent, os.W_OK | os.X_OK):
        raise Stop(1, "baseline-compare: --json %s: its folder can't be written" % path)


def run(args, environ):
    """The exit code of a run on `args` in `environ`."""
    evidence, json_file = parse_arguments(args)
    project = read_project()
    try:
        config = configure(project)
    except Off as off:
        print(off)
        return 0
    evidence = os.path.abspath(evidence)
    head, results = read_evidence(evidence, config["ids"])
    if json_file:
        check_json_target(json_file)
    folder = run_folder(environ, head)
    rows, passed = classify(config, evidence, results)
    lines, main_sha, main_folder = [], None, None
    compare = {row["id"]: row for row in rows if row["verdict"] == "COMPARE"}
    state_path = os.path.join(folder, "state.json")
    state = None
    if compare:
        state = load_state(state_path, evidence, list(compare))
        if state:
            main_sha, main_folder = state["main_sha"], state["main_evidence"]
            lines.append("baseline-compare: resumed from %s (main %s)" % (state_path, main_sha))
        else:
            main_sha = fetch_main(config, folder)
            main_folder = rerun_main(config, main_sha, list(compare), folder, environ)
            state = {"version": 1, "resumable": False, "evidence": evidence, "main_sha": main_sha,
                     "main_evidence": main_folder, "rows": list(compare), "bugs": {}}
            write_json(state_path, state)
        verdicts = compare_rows(config, {key: row["tests"] for key, row in compare.items()}, main_folder)
        for row_id, (verdict, tests, reason) in verdicts.items():
            compare[row_id].update(verdict=verdict, reason=reason, **({"tests": tests} if tests is not None else {}))
        baseline = sorted({test for row in rows if row["verdict"] == "BASELINE" for test in row["tests"]})
        find_bugs(config, baseline, state, state_path)
        if state["resumable"]:  # a resumed run that finished: the next run fetches main again
            state["resumable"] = False
            write_json(state_path, state)
        for row in rows:
            if row["verdict"] == "BASELINE":
                row["bugs"] = {test: state["bugs"][test] for test in row["tests"]}
    for row in rows:
        lines += item_lines(row, main_sha)
    counts = {name: sum(1 for row in rows if row["verdict"] == name)
              for name in ("BASELINE", "NEW", "TRAIN-ONLY", "UNSETTLED", "EXEMPT")}
    unbugged = any(None in row["bugs"].values() for row in rows if row["verdict"] == "BASELINE")
    code = 2 if counts["NEW"] or counts["TRAIN-ONLY"] or counts["UNSETTLED"] or unbugged else 0
    pool = {"variable": config["pool"], "value": environ[config["pool"]]} if config["pool"] and environ.get(
        config["pool"]) else None
    detail_file = json_file or os.path.join(folder, "detail.json")
    failing = len(rows) - counts["EXEMPT"]
    summary = "baseline-compare: %d failing rows: %d baseline, %d new, %d train-only, %d unsettled, %d exempt; " \
              "%d passed; %s%s; run folder %s%s; detail %s" % (
                  failing, counts["BASELINE"], counts["NEW"], counts["TRAIN-ONLY"], counts["UNSETTLED"],
                  counts["EXEMPT"], passed, "main %s" % main_sha if main_sha else "main not rerun",
                  "; %s=%s" % (pool["variable"], pool["value"]) if pool else "", folder,
                  "; main evidence %s" % main_folder if main_folder else "", detail_file)
    write_json(detail_file, {
        "train_head": head, "evidence": evidence, "main_sha": main_sha, "main_evidence": main_folder, "pool": pool,
        "run_folder": folder, "passed": passed, "exit": code,
        "rows": [{"id": row["id"], "verdict": row["verdict"], "tests": sorted(row["tests"]) if row["tests"] else [],
                  "reason": row["reason"], "recorded": row["result"], "bugs": row.get("bugs")} for row in rows]})
    if len(lines) > MAX_LINES - 1:
        lines = lines[:MAX_LINES - 2] + ["baseline-compare: %d more lines, see %s" % (
            len(lines) - (MAX_LINES - 2), detail_file)]
    print("\n".join(escaped(line) for line in lines + [summary]))
    return code


def terminated(number, frame):
    """The SIGINT, SIGTERM and SIGHUP handler: unwinds as a KeyboardInterrupt, so temporary files are removed."""
    raise KeyboardInterrupt


def main(args, environ):
    """The exit code of a run on `args` in `environ`."""
    global PROJECT_FILE, ROOT
    if not LOCAL_KIT:
        sys.path.insert(0,HERE)
        from train_project import project_file
        try:
            PROJECT_FILE = project_file(HERE)
        except ValueError as error:
            print("baseline-compare: %s" % error,file=sys.stderr)
            return 1
        ROOT = os.path.dirname(os.path.dirname(PROJECT_FILE))
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, terminated)
    try:
        return run(args, environ)
    except Stop as stop:
        if stop.message:
            print(escaped(stop.message), file=sys.stderr)
        return stop.code
    except KeyboardInterrupt:
        for temp in list(TEMPS):
            if os.path.lexists(temp):
                os.remove(temp)
        print("baseline-compare: interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ))
