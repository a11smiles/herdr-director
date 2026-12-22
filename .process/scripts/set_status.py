"""Set an issue's Status on the project board that ../project.json names. Run through set-status.sh.

The values come from ../project.json, read beside this file's real path: repository.slug; tracker.owner, number,
statusField and statuses (each with its setBy owners and an optional refusal text); tracker.scriptSetBy (the owners
this script acts for), tracker.completion and tracker.questions, which a tracker must hold; and the optional
labels.question. A key that is missing, wrong, or names an owner or status the file doesn't hold, or a finished status
that comes before the completion status, is exit 1 (read_project): the keys that guard the statuses fail closed. A
project with no tracker, no repository or another tracker kind prints `skipped: ...` and exits 0.

Exit codes: 0 set and read back, or skipped; 1 bad arguments (an issue number that isn't 1 to 9 ASCII digits, whatever
the status, before any other check) or project data; 2 refused (Done, Ready, Not Ready and
Answered, which this script never sets whatever the file says (FLOOR), even before the file is read; a status whose
setBy names none of tracker.scriptSetBy, in any case and before any gh call; any Status but the questions' on a Question, and a
question Status on an issue that isn't one, read from the issue's GraphQL record, every label page, before anything else (question_refusal);
the completion Status with a sub-issue whose Status isn't one of completion.finished, a Question sub-issue
aside; or that Status for a task with no sub-issues that no open or merged PR lists in closingIssuesReferences and that no open PR based on another open PR's head branch closes by a closing keyword in its body,
and, with no issue closed twice and none in another repository (closing_refusal); or, on every call (open_pr.py makes none),
the completion Status for any task, with or without sub-issues, when, for an open
PR that lists it or, for a task without sub-issues failing an open or merged one, a queued PR that closes it,
delivery-check.sh finds a problem, the current folder's HEAD isn't the PR's pushed head, or the pushed head moved
while it ran, each gap named (delivery_gaps); or, for the same PRs, the completion Status when one has an
unresolved review thread or the code reviewer review.codeReviewer has no review on its current head, each gap named
(review_gaps), or when project.json has no review.codeReviewer: no bypass, one line naming the key; a PR body
with no Lane line when the task issue has none to copy into it (lane_refusal, which otherwise writes the task's before
delivery-check runs); or pr-metadata --validate failing on a PR's block after --write, its failure lines printed
(metadata_failures)); 3 a gh or git call failed or returned unexpected output,
delivery-check.sh couldn't check the PR (it exited other than 0 or 2, or 2 with no problem line or with error text, or
0 without its pass line), pr-metadata --write failed or --validate couldn't check a PR, the field listing was
incomplete, or the read-back status differs; 129, 130 or 143 a
SIGHUP, SIGINT or SIGTERM ended it on one line (interrupt, installed before the imports, even for a SIGINT that
started ignored; only the one item-edit writes the Status, so a signal before it sets none (a PR body's Lane line
or pr-metadata block may already be written), and one after it leaves the Status set). A Question sub-issue, one of the issue type tracker.questions.type or with the label labels.question, open or closed, never blocks the
completion Status and is never named as a blocker: Questions are answered before any work starts (`questions` step 7),
so an open one no longer holds back Complete (before then, every sub-issue counted). This holds under any parent
type. A parent whose only sub-issues are Questions counts as having no sub-issues: it
gets the closing-PR check above and is never set Complete only because every sub-issue is a Question. Project, field and option IDs are looked up with gh at run time. Issues are looked up one at a
time with a small GraphQL query, never by listing the whole project: a listing costs far more of the GraphQL rate
limit, and its count can lag just after an add.
"""
import signal
import sys


def interrupt(number, frame, name="set-status"):
    """The SIGINT, SIGTERM and SIGHUP handler of a run as set-status.sh (or `name`'s, new-issue.sh's): one line and the
    exit code 128 plus the signal's number (a SystemExit, so run() stops the gh it is waiting for, its whole process
    group, and a delivery-check that subprocess.run is waiting for is killed first). The Status is written only by the
    one `project item-edit`, and a signal after it leaves the Status set."""
    print("%s: interrupted by %s" % (name, signal.Signals(number).name), file=sys.stderr)
    raise SystemExit(128 + number)


def install_interrupt(name="set-status"):
    """Install interrupt (its line naming `name`) for the three signals, SIGINT included: python3 installs no handler of
    its own for a SIGINT that it starts with ignored (a background job of a non-interactive shell), and none for SIGTERM
    or SIGHUP, which would end the process with no unwinding and leave a running gh behind. Run first, before the
    imports and the hook library below, so a signal in their time ends cleanly too."""
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, lambda number, frame: interrupt(number, frame, name))


if __name__ == "__main__":  # an importer (open_pr.py, delivery_check.py ...) keeps its own signals
    install_interrupt()

import importlib.util
import contextlib
import json
import os
import re
import runpy
import subprocess
import tempfile
import time

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, HERE)
from train_project import project_file
import board
PROJECT_FILE = project_file(HERE)
PROCESS = os.path.dirname(PROJECT_FILE)
# criteria.py, beside this file: Complete needs every acceptance criterion ticked by QA.
criteria_spec = importlib.util.spec_from_file_location("criteria", os.path.join(
    os.path.dirname(os.path.realpath(__file__)), "criteria.py"))
criteria = importlib.util.module_from_spec(criteria_spec)
criteria_spec.loader.exec_module(criteria)

SUPPORTED_KIND = "github-project"
# The statuses this script never sets, whatever project.json says (lower-case name: the refusal printed): a file
# anyone can edit can't widen them. Every other refusal comes from project.json.
FLOOR = {"done": "Only the user sets Done.", "ready": "Only Codex sets Ready.",
         "not ready": "Only Codex sets Not Ready.", "answered": "Only the product owner sets Answered."}


class ProjectError(Exception):
    """project.json can't be read, or a key this script reads is wrong; the message names the key."""


def text(value, key, known=None, what=""):
    """The non-empty string at `key`; when `known` is given (even empty), one of its entries (`what` names where they
    come from)."""
    if not isinstance(value, str) or not value:
        raise ProjectError("%s must be a non-empty string" % key)
    if known is not None and value not in known:
        raise ProjectError("%s names %s, which %s doesn't hold" % (key, value, what))
    return value


def texts(value, key, known=None, what=""):
    """The non-empty list of non-empty strings at `key`, each one of `known` when it is given."""
    if not isinstance(value, list) or not value:
        raise ProjectError("%s must be a non-empty list of non-empty strings" % key)
    return [text(entry, key, known, what) for entry in value]


def section(value, key):
    """The object at `key`."""
    if not isinstance(value, dict):
        raise ProjectError("%s must be an object" % key)
    return value


def joined(names, word):
    """'A', 'A or B' or 'A, B or C' (word is 'or' or 'and')."""
    return names[0] if len(names) == 1 else "%s %s %s" % (", ".join(names[:-1]), word, names[-1])


def quoted(name):
    """The name as the usage line writes it: in double quotes when it holds a space."""
    return '"%s"' % name if " " in name else name


def required(tracker, key):
    """tracker[key]; a tracker without it is a ProjectError (the keys that guard its statuses fail closed)."""
    if key not in tracker:
        raise ProjectError("tracker.%s is required" % key)
    return tracker[key]


def read_statuses(tracker, owners):
    """The tracker's statuses as {"name", "setBy", "refusal"} dictionaries; each name is new and each setter an owner."""
    statuses = tracker.get("statuses")
    if not isinstance(statuses, list) or not statuses:
        raise ProjectError("tracker.statuses must be a non-empty list")
    found = []
    for index, entry in enumerate(statuses):
        where = "tracker.statuses[%d]" % index
        entry = section(entry, where)
        name = text(entry.get("name"), where + ".name")
        if name in [status["name"] for status in found]:
            raise ProjectError("%s.name repeats %s" % (where, name))
        found.append({"name": name, "setBy": texts(entry.get("setBy"), where + ".setBy", owners, "owners"),
                      "refusal": text(entry["refusal"], where + ".refusal") if "refusal" in entry else None})
    return found


def read_tracker(tracker, owners):
    """The tracker section's values; see the module docstring."""
    tracker = section(tracker, "tracker")
    if not isinstance(owners, dict):
        raise ProjectError("owners must be an object")
    kind, owner = text(tracker.get("kind"), "tracker.kind"), text(tracker.get("owner"), "tracker.owner")
    number = tracker.get("number")
    if not isinstance(number, int) or isinstance(number, bool) or number < 1:
        raise ProjectError("tracker.number must be a positive integer")
    owner_type = text(tracker.get("ownerType", "Organization"), "tracker.ownerType",
                      ("User", "Organization"), "GitHub board owner types")
    values = {"kind": kind, "owner": owner, "owner_type": owner_type, "number": number,
              "field": text(tracker.get("statusField"), "tracker.statusField"),
              "statuses": read_statuses(tracker, owners),
              "iteration_field": text(tracker["iterationField"], "tracker.iterationField")
              if "iterationField" in tracker else "Iteration"}
    if "requirementCoverage" in tracker:
        if type(tracker["requirementCoverage"]) is not bool:
            raise ProjectError("tracker.requirementCoverage must be a boolean")
        values["requirementCoverage"]=tracker["requirementCoverage"]
    names = [status["name"] for status in values["statuses"]]
    values["acting"] = texts(required(tracker, "scriptSetBy"), "tracker.scriptSetBy", owners, "owners")
    completion = section(required(tracker, "completion"), "tracker.completion")
    values["complete"] = text(completion.get("status"), "tracker.completion.status", names, "tracker.statuses")
    values["finished"] = tuple(texts(completion.get("finished"), "tracker.completion.finished", names,
                                     "tracker.statuses"))
    for name in values["finished"]:
        if names.index(name) < names.index(values["complete"]):
            raise ProjectError("tracker.completion.finished names %s, which comes before %s in tracker.statuses"
                               % (name, values["complete"]))
    questions = section(required(tracker, "questions"), "tracker.questions")
    values["question_type"] = text(questions.get("type"), "tracker.questions.type")
    values["question_statuses"] = tuple(texts(questions.get("statuses"), "tracker.questions.statuses", names,
                                              "tracker.statuses"))
    return values


def read_project(path):
    """The values this script reads from the project.json at `path`, as a dictionary with every key present: the
    repository slug ("" when absent), the tracker's values (None when absent; read_tracker) and the question label
    (None when absent). A file that can't be read, or a key that is wrong, is a ProjectError."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as error:
        raise ProjectError("can't read %s: %s" % (os.path.basename(path), error))
    data = section(data, "project.json")
    if os.path.isfile(os.path.join(HERE, "..", "config.json")):
        data = runpy.run_path(os.path.join(HERE, "train_project.py"))["effective_project"](data)
    values = {"repository": "", "tracker": None, "label": None, "reviewer": None}
    if "repository" in data:
        repository = section(data["repository"], "repository")
        slug = text(repository.get("slug"), "repository.slug")
        if not re.fullmatch(r"[^/\s]+/[^/\s]+", slug):
            raise ProjectError("repository.slug must be owner/name")
        values["repository"] = slug
        values["default_branch"] = text(repository.get("defaultBranch", "main"), "repository.defaultBranch")
    if "labels" in data and "question" in section(data["labels"], "labels"):
        values["label"] = text(data["labels"]["question"], "labels.question")
    if isinstance(data.get("review"), dict) and "codeReviewer" in data["review"]:
        values["reviewer"] = text(data["review"]["codeReviewer"], "review.codeReviewer")
    if "tracker" in data:
        values["tracker"] = read_tracker(data["tracker"], data.get("owners"))
    return values


def skipped_reason(values):
    """Why the script has nothing to do for these project values, or None."""
    if values["tracker"] is None:
        return 'no tracker (project.json has no "tracker" key)'
    if not values["repository"]:
        return 'no repository (project.json has no "repository" key)'
    if values["tracker"]["kind"] != SUPPORTED_KIND:
        return "tracker kind %s isn't supported (only %s)" % (values["tracker"]["kind"], SUPPORTED_KIND)
    return None


def refusals(tracker):
    """{lower-case status: why the script refuses it}: each status none of tracker.scriptSetBy's owners sets, and
    always the FLOOR's, whose messages the file can't change."""
    refused = {} if tracker is None else {
        status["name"].casefold(): status["refusal"] or "Refused: %s is set only by %s." % (
            status["name"], ", ".join(status["setBy"])) for status in tracker["statuses"]
        if not set(status["setBy"]) & set(tracker["acting"])}
    return {**refused, **FLOOR}


try:
    PROJECT_VALUES, PROJECT_ERROR = read_project(PROJECT_FILE), None
except ProjectError as error:
    PROJECT_VALUES, PROJECT_ERROR = {"repository": "", "tracker": None, "label": None, "reviewer": None}, str(error)
TRACKER = PROJECT_VALUES["tracker"]
SKIPPED = skipped_reason(PROJECT_VALUES)
REPOSITORY = PROJECT_VALUES["repository"]
# The suffix of a refusal that stems from the one-PR-one-task rule: it names the rule and the file that states it.
ONE_TASK_RULE = 'by design: one PR, one task (.process/workflows/branching-and-queue.md, "One PR, one task")'
OWNER = "" if TRACKER is None else TRACKER["owner"]
OWNER_FIELD = "user" if TRACKER and TRACKER["owner_type"] == "User" else "organization"
PROJECT = "" if TRACKER is None else str(TRACKER["number"])
STATUS_FIELD = None if TRACKER is None else TRACKER["field"]
ITERATION_FIELD = "Iteration" if TRACKER is None else TRACKER["iteration_field"]
COMPLETE = None if TRACKER is None else TRACKER["complete"]
FINISHED = () if TRACKER is None else TRACKER["finished"]
QUESTION_TYPE = None if TRACKER is None else TRACKER["question_type"]
QUESTION_STATUSES = () if TRACKER is None else TRACKER["question_statuses"]
QUESTION_LABEL = PROJECT_VALUES["label"]
CODE_REVIEWER = PROJECT_VALUES["reviewer"]
REFUSALS = refusals(TRACKER)
SETTABLE = () if TRACKER is None else tuple(status["name"] for status in TRACKER["statuses"]
                                           if status["name"].casefold() not in REFUSALS)
USAGE = "usage: set-status.sh <issue-number> <%s>" % ("|".join(quoted(name) for name in SETTABLE) or "status")
PER_PAGE = 100
# Closed PRs are asked for too (GitHub leaves them out by default) so that the Q11 rule is decided here, from states.
CLOSING_QUERY = """query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) { issue(number: $number) {
    closedByPullRequestsReferences(first: 100, includeClosedPrs: true) { totalCount nodes { number state baseRefName headRefOid } }
  } }
}"""
# The project items whose Status is In Progress, 100 a page; the filter only saves points, in_progress_tasks
# checks each node's Status and issue type itself.
IN_PROGRESS = next((s["name"] for s in (TRACKER or {}).get("statuses", ())
                    if s["name"].casefold() == "in progress"), "In Progress")
UNREAD = object()
TASK_TYPE = "Task"
TASK_CAP = 10
# The Statuses from which an issue is set In Progress (start-task): the only moves the cap gates.
STARTABLE = ("Todo", "Planned", None)
IN_PROGRESS_QUERY = """query($owner: String!, $number: Int!, $filter: String!, $field: String!, $cursor: String) {
  %s(login: $owner) { projectV2(number: $number) {
    items(first: 100, after: $cursor, query: $filter) { pageInfo { hasNextPage endCursor } nodes {
      fieldValueByName(name: $field) { ... on ProjectV2ItemFieldSingleSelectValue { name } }
      content { __typename ... on Issue { number title issueType { name } repository { nameWithOwner } } }
    } }
  } }
}""" % OWNER_FIELD
PR_STATES = ("OPEN", "MERGED", "CLOSED")
COUNTED_PR_STATES = ("OPEN", "MERGED")
# The open PRs, with the branches and body queued_prs reads and the head commit delivery_check.own_commits
# reads.
OPEN_PR_QUERY = """query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) { pullRequests(states: OPEN, first: 100) { totalCount nodes {
    number headRefName headRefOid baseRefName body
  } } }
}"""
# GitHub's closing keywords (close, closes, closed, fix, fixes, fixed, resolve, resolves, resolved), in any case, with
# an optional colon, before an issue reference: #N, owner/repo#N or a github.com issue URL. The same forms as the
# commit-msg hook's `closing` pattern (.githooks/commit-msg), including a keyword and reference split across lines.
# The keyword matches ASCII letters only ("cloſes" isn't one); whitespace is any Unicode space, as the hook's
# [[:space:]], so a no-break space doesn't hide a keyword.
CLOSING = re.compile(r"(?<![A-Za-z0-9_])(?a:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s*"
                     r"(?:(?:(?P<repository>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)?#(?P<number>[0-9]+))"
                     r"|https?://(?:www\.)?github\.com/(?P<url_repository>[^/\s]+/[^/\s]+)"
                     r"/issues/(?P<url_number>[0-9]+))", re.IGNORECASE)
# The completion gate uses the delivery checker shipped alongside this status command.
def argv_for(*parts):
    """[interpreter..., path, *args] for a kit script (see launch_argv.py): a `#!` file is never exec'd, so the process
    started is not one with a shebang history (a macOS kernel leak)."""
    return runpy.run_path(os.path.join(HERE, "launch_argv.py"))["argv_for"](*parts)


DELIVERY_CHECK = os.path.join(HERE, "delivery-check.sh")
# A pushed head as gh gives it: a full commit SHA, 40 lowercase hex digits (pushed_head).
COMMIT_SHA = re.compile(r"[0-9a-f]{40}")
# The one line delivery-check.sh prints, alone, when it finds no problem (delivery_check.PASSED, which imports this
# module and so can't be imported here): delivery_gaps requires it for the PR and its pushed head.
PASSED = "PR #%d: no delivery problems found (head %s)"
# The report lines delivery-check prints about the product owner's exemptions (delivery-exemptions.md), each
# anchored in full: an exempt, unused, ignored or refused line. They are no gap and no forged pass line.
_URL, _LOGIN = r"https://[^\s()]+", r"[A-Za-z0-9-]+"
_ENTRY = r"commit [0-9a-f]{8} has no (?:Refs #[1-9][0-9]*|Lane: [A-Za-z]+) line"
EXEMPTION_REPORTS = [re.compile(pattern) for pattern in (
    r"exempt \(approved %s\): %s" % (_URL, _ENTRY), r"unused exemption \(%s\): %s" % (_URL, _ENTRY),
    r"ignored exemption %s by %s: not posted by %s" % (_URL, _LOGIN, _LOGIN),
    r"ignored exemption %s by %s: main's project\.json names no productOwnerLogin" % (_URL, _LOGIN),    r"refused exemption %s by %s: no (?:exempt lines|quote|link)" % (_URL, _LOGIN),
    r"refused exemption entry \(%s\): \S.*" % _URL,
    r"tolerated record gap: \S.*")]


def exemption_report(line):
    """Whether `line` is one of delivery-check's exemption report lines (EXEMPTION_REPORTS)."""
    return any(form.fullmatch(line) for form in EXEMPTION_REPORTS)
DELIVERY_REFUSAL = "Refused: #%d can't be %s until delivery-check passes on its PR at the pushed head:"
REVIEW_REFUSAL = ("Refused: #%d can't be %s while a PR has unresolved review threads or no Copilot review on its "
                  "current head.")
REVIEWER_MISSING = "Refused: #%d can't be %s: project.json has no review.codeReviewer (the code reviewer's login)."
# The review state of PRs (review_gaps): per PR, its head, its review threads (100 a page) and, on the first read,
# the code reviewer's latest review. `reviews` is read with the first page only.
REVIEW_FIELDS = ("headRefOid reviewThreads(first: 100) { pageInfo { hasNextPage endCursor } nodes { isResolved path "
                 "line originalLine } } reviews(last: 1, author: $reviewer) { nodes { commit { oid } submittedAt } }")
REVIEW_PAGE_FIELDS = ("reviewThreads(first: 100, after: $after) { pageInfo { hasNextPage endCursor } nodes { isResolved "
                      "path line originalLine } }")

# pr-metadata, beside this script: fills a PR's pr-metadata block from the agent notes, git blame and the ledger.
PR_METADATA = os.path.join(HERE, "pr-metadata")

def metadata_written(pr):
    """Whether `.process/scripts/pr-metadata <pr> --write` exited 0, so the PR's body now holds its pr-metadata block
    for the pushed head."""
    try:
        done = subprocess.run(argv_for(PR_METADATA, str(pr), "--write"), capture_output=True, text=True, errors="replace")
    except OSError:
        return False
    return done.returncode == 0


def metadata_failures(pr):
    """`.process/scripts/pr-metadata <pr> --validate`'s failure lines (its `- ` lines): [] when it exits 0 (the lane,
    risk and security rules all hold), or None when it couldn't check the PR (it can't run, exits other than 0 or 1,
    or exits 1 with no failure line), with its exit code: (lines or None, code)."""
    try:
        done = subprocess.run(argv_for(PR_METADATA, str(pr), "--validate"), capture_output=True, text=True, errors="replace")
    except OSError:
        return None, None
    lines = [line for line in done.stdout.splitlines() if line.startswith("- ")]
    if done.returncode == 0:
        return [], 0
    if done.returncode == 1 and lines:
        return lines, 1
    return None, done.returncode


# A Lane line, delivery-check's LANE form (delivery_check.py): an optional list bullet, `Lane:`, spaces or tabs, the
# lane word.
LANE = re.compile(r"(?m)^[ \t]*(?:[-*][ \t]+)?Lane:[ \t]*([A-Za-z]+)")

# The most digits an issue number may have: Python 3.11's default int() string limit, applied on every version so a
# longer number is another issue whichever python3 runs (issue_number).
MAX_DIGITS = 4300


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


def project_answer(value):
    """A parsed GitHub answer with every board status in the project's own spelling, so a status the owner respelled
    on the board (In Progress for In progress) is still the status the settings name."""
    return board.project_spelling(value, board.names_of(TRACKER))


def partial_data(done, missing):
    """The `data` of a failed GraphQL answer whose errors are all NOT_FOUND on an alias in `missing`, or None for any
    other answer (stdout that isn't UTF-8 JSON with a data object and a non-empty errors list of such errors)."""
    try:
        answer = json.loads(done.stdout.decode("utf-8"))
    except ValueError:
        return None
    if not isinstance(answer, dict) or not isinstance(answer.get("data"), dict):
        return None
    errors = answer.get("errors")
    if not isinstance(errors, list) or not errors:
        return None
    for error in errors:
        path = error.get("path") if isinstance(error, dict) else None
        if (not isinstance(error, dict) or error.get("type") != "NOT_FOUND" or not isinstance(path, list)
                or not path or path[-1] not in missing):
            return None
    return project_answer(answer)["data"]


def graphql(query, variables, missing=()):
    """The `data` of the GraphQL read `query` with `variables` (a dictionary: a number is sent with -F, a string with
    -f), through run(). A nonzero exit is a failure(done, args), the rate limit and gate refusal first whatever stdout
    holds, except that data whose errors are all NOT_FOUND on an alias in `missing` is returned, those aliases null.
    Output that isn't UTF-8 JSON is a Failure; JSON with no data is a KeyError (unexpected output)."""
    args = ["api", "graphql", "-f", "query=" + query]
    for name, value in variables.items():
        args += ["-F", "%s=%d" % (name, value)] if isinstance(value, int) else ["-f", "%s=%s" % (name, value)]
    done = run(args)
    if done.returncode != 0:
        found = None if rate_limited(done) else partial_data(done, missing)
        if found is None:
            raise failure(done, args)
        return found
    try:
        return project_answer(json.loads(done.stdout.decode("utf-8")))["data"]
    except ValueError:
        raise Failure("gh api graphql returned output that isn't UTF-8 JSON")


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


def project_item(repository, number, timeout=None):
    """{"id", "status"} of the issue's item on the project (status None when unset), or None when the issue isn't on
    the project. One GraphQL query about the one issue (lib/board.py); items on other projects are skipped. A gh
    still running after `timeout` seconds (default None: no limit) is a Failure."""
    return board.project_item(lambda *args: gh(*args, timeout=timeout), OWNER, PROJECT, repository, number,
                              STATUS_FIELD)


def api_listing(path):
    """Every entry of the paged `gh api` listing at path, page by page until a short page (as listing, every entry or
    a failure). A page that isn't a list is unexpected output (TypeError)."""
    found, page = [], 1
    while True:
        batch = gh("api", "%s?per_page=%d&page=%d" % (path, PER_PAGE, page))
        if not isinstance(batch, list):
            raise TypeError("gh api %s page %d isn't a list: %r" % (path, page, batch))
        found.extend(batch)
        if len(batch) < PER_PAGE:
            return found
        page += 1


def sub_issues(number):
    """Every sub-issue of the issue, all pages, whatever its labels or state."""
    return api_listing("repos/%s/issues/%d/sub_issues" % (REPOSITORY, number))


def issue_repository(issue):
    """The owner/name of the repository a REST issue record's repository_url names. A repository_url that isn't
    https://api.github.com/repos/<owner>/<name>, with nothing after the name, is a Failure."""
    url = issue["repository_url"]
    prefix, _, repository = url.partition("/repos/") if isinstance(url, str) else ("", "", "")
    if prefix != "https://api.github.com" or len(repository.split("/")) != 2 or "" in repository.split("/"):
        raise Failure("#%d's repository_url %s isn't a repository" % (issue["number"], url))
    return repository


def type_name(issue, number):
    """The name of issue #number's GitHub issue type, or None when it has none (a missing or null type). A type that
    isn't null or an object with a string name is unexpected output (TypeError)."""
    kind = issue.get("type")
    if kind is not None and not (isinstance(kind, dict) and isinstance(kind.get("name"), str)):
        raise TypeError("#%d's type isn't an issue type: %r" % (number, kind))
    return None if kind is None else kind["name"]


def label_names(issue, number):
    """The names of issue #number's labels. Labels that aren't a list, or a label without a string name, is
    unexpected output (TypeError)."""
    if not isinstance(issue["labels"], list):
        raise TypeError("#%d's labels aren't a list: %r" % (number, issue["labels"]))
    labels = [label["name"] for label in issue["labels"]]
    if not all(isinstance(label, str) for label in labels):
        raise TypeError("#%d's labels aren't named: %r" % (number, issue["labels"]))
    return labels


def is_question(sub):
    """Whether the sub-issue is a Question: its issue type is tracker.questions.type or it has the label
    labels.question; a name the project doesn't give matches nothing. Its type and labels are
    both checked for shape."""
    kind, labels = type_name(sub, sub["number"]), label_names(sub, sub["number"])
    return kind == QUESTION_TYPE or QUESTION_LABEL in labels


ISSUES = {}  # the REST records read in this run, so a run reads each issue once (cleared by set_status)


def issue(number, timeout=None):
    """The issue's REST record (number, state, type, labels, body and parent_issue_url), read once per run; a gh
    still running after `timeout` seconds (default None: no limit) is a Failure."""
    if number not in ISSUES:
        ISSUES[number] = gh("api", "repos/%s/issues/%d" % (REPOSITORY, number), timeout=timeout)
    return ISSUES[number]


QUESTION_QUERY = """query($owner: String!, $name: String!, $number: Int!, $after: String) {
  repository(owner: $owner, name: $name) { issue(number: $number) {
    number issueType { name }
    labels(first: 100, after: $after) { nodes { name } pageInfo { hasNextPage endCursor } }
  } }
}"""


def question_record(number):
    """The {number, type, labels} record is_question reads for issue #number, from GraphQL: its number, issue type and
    every label, page by page until the pages are exhausted (a page with a next page and no cursor is a Failure)."""
    owner, _, name = REPOSITORY.partition("/")
    labels, after = [], None
    while True:
        variables = {"owner": owner, "name": name, "number": number}
        found = graphql(QUESTION_QUERY, variables if after is None else dict(variables, after=after)
                        )["repository"]["issue"]
        page = found["labels"]
        if not isinstance(page["nodes"], list):
            raise TypeError("#%d's labels aren't a list: %r" % (number, page["nodes"]))
        labels += page["nodes"]
        if not page["pageInfo"]["hasNextPage"]:
            return {"number": found["number"], "type": found["issueType"], "labels": labels}
        after = page["pageInfo"]["endCursor"]
        if not after:
            raise Failure("#%d's labels have another page but no cursor to read it with" % number)


def question_refusal(number, status):
    """Why the status can't be set on the issue, or None: a Question (is_question, open or closed) takes only
    tracker.questions.statuses, and only a Question takes them; with no tracker.questions, no rule and no read. A
    record for another number is unexpected output (TypeError)."""
    record = question_record(number)
    if record["number"] != number:
        raise TypeError("the record for #%d is for %r" % (number, record["number"]))
    question = is_question(record)
    if question and status not in QUESTION_STATUSES:
        return "Refused: #%d is a %s; set %s." % (number, QUESTION_TYPE, joined(QUESTION_STATUSES, "or"))
    if not question and status in QUESTION_STATUSES:
        return "Refused: #%d isn't a %s; %s %s for %ss." % (
            number, QUESTION_TYPE, joined(QUESTION_STATUSES, "and"), "is" if len(QUESTION_STATUSES) == 1 else "are",
            QUESTION_TYPE)
    return None


def blocker(sub):
    """'#N (status)' when the sub-issue's project Status isn't one of FINISHED, otherwise None. A Question
    sub-issue (is_question) never blocks, and its Status isn't read: Questions are answered before work starts, so
    an open one doesn't hold back Complete (`questions` step 7)."""
    repository = issue_repository(sub)
    if is_question(sub):
        return None
    item = project_item(repository, sub["number"])
    status = item.get("status") if item else None
    if status in FINISHED:
        return None
    return "#%d (%s)" % (sub["number"], status if status else ("not on project" if item is None else "no status"))


def closing_prs(number):
    """Every PR, open, merged or closed, that lists the issue in closingIssuesReferences, as {"number", "state", "baseRefName", "headRefOid"} nodes;
    nodes that aren't a list, a state other than OPEN, MERGED or CLOSED, or fewer or more nodes than totalCount (as
    listing) is a Failure."""
    owner, _, name = REPOSITORY.partition("/")
    value = gh("api", "graphql", "-f", "query=" + CLOSING_QUERY, "-f", "owner=" + owner, "-f", "name=" + name,
               "-F", "number=%d" % number)["data"]["repository"]["issue"]["closedByPullRequestsReferences"]
    nodes = value["nodes"]
    if not isinstance(nodes, list) or any(node["state"] not in PR_STATES for node in nodes):
        raise Failure("gh api graphql returned closing PRs for #%d that aren't a list of OPEN, MERGED or CLOSED PRs"
                      % number)
    if len(nodes) != value["totalCount"]:
        raise Failure("gh api graphql returned %d of %d closing PRs for #%d"
                      % (len(nodes), value["totalCount"], number))
    return nodes


# A fence opens (or closes) on zero to three spaces and then three or more backticks or tildes (closing_lines).
FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
INDENT = re.compile(r" {0,3}")


def unfenced_lines(body):
    """(line number from 1, text) for each line of the body outside every fenced code block, the fence lines
    themselves left out. The body is split on "\\n" only (never splitlines(), which also splits on U+2028, \\x0b,
    \\x0c and \\x85) and one trailing "\\r" is removed from each line. A fence opens on zero to three spaces and three
    or more backticks or tildes (a backtick fence whose info string holds a backtick isn't one) and closes on zero to
    three spaces, at least as many of the same character and nothing but trailing spaces; an unclosed fence runs to
    the end of the body."""
    if not isinstance(body, str):
        raise TypeError("a body is text, not %s" % type(body).__name__)
    result, fence = [], None
    for number, line in enumerate(body.split("\n"), 1):
        if line.endswith("\r"):
            line = line[:-1]
        if fence is not None:
            closer = FENCE.fullmatch(line.rstrip(" ")) if line.strip(" ") else None
            if closer and not closer.group(2) and closer.group(1)[0] == fence[0] and len(closer.group(1)) >= fence[1]:
                fence = None
            continue
        opener = FENCE.fullmatch(line)
        if opener and not (opener.group(1)[0] == "`" and "`" in opener.group(2)):
            fence = (opener.group(1)[0], len(opener.group(1)))
            continue
        result.append((number, line))
    return result


def closing_lines(body):
    """The one definition of the PR's own closing line, as (line number from 1, CLOSING matches) for each.
    A line inside a fenced code block (unfenced_lines) is never a closing line. A closing line, outside every fence,
    starts with a CLOSING match after zero to three literal spaces (no tab or other space, so quotes, table rows,
    comments, inline code, list items and deep indents aren't closing lines); every CLOSING match in that line's own
    text is returned, never one across into the next line."""
    return [(number, list(CLOSING.finditer(line))) for number, line in unfenced_lines(body)
            if CLOSING.match(line, INDENT.match(line).end())]


def counted_lines(lines):
    """closing_lines' result as a message part: `line 5: Closes #3; line 9: Fixes #3`."""
    return "; ".join("line %d: %s" % (number, ", ".join(" ".join(match.group(0).split()) for match in matches))
                     for number, matches in lines)


def body_refusal(number, body):
    """Why the body can't open the task's PR, or None: it must hold exactly one closing keyword, for the task, and
    none for any other issue, counting only the keywords on the PR's own closing lines (closing_lines,
). A refusal names the line numbers and matched keywords it counted, and ends with ONE_TASK_RULE, which names
    the rule and its file. Only delivery_check.py still reads this rule; open_pr.py and queued_prs follow
    (closing_refusal), and the delivery check is aligned with it."""
    lines = closing_lines(body)
    found = [(" ".join(match.group(0).split()), closes_task(number, match)) for _, matches in lines
             for match in matches]
    others = [text for text, for_task in found if not for_task]
    if others:
        elsewhere = [(line, [match for match in matches if not closes_task(number, match)]) for line, matches in lines]
        return "the body closes another issue (%s); refer to other issues as Refs #<n> (counted %s); %s" % (
            ", ".join(others), counted_lines([(line, matches) for line, matches in elsewhere if matches]),
            ONE_TASK_RULE)
    if len(found) != 1:
        return "the body has %d closing keywords for #%d; it needs exactly one, such as Closes #%d (%s); %s" % (
            len(found), number, number,
            "counted " + counted_lines(lines) if lines else "no closing line: a line starting with Closes #%d" % number,
            ONE_TASK_RULE)
    return None


def closing_refusal(body):
    """Why the body's closing keywords can't open a PR, or None: each must be for an issue in this repository,
    its number written without a leading zero (issue_number), and no issue may be closed twice."""
    found = [(" ".join(match.group(0).split()), issue_number(match)) for match in CLOSING.finditer(body)]
    others = [text for text, number in found if number is None]
    if others:
        return "the body closes another issue (%s); refer to other issues as Refs #<n>; %s" % (
            ", ".join(others), ONE_TASK_RULE)
    numbers = [number for _, number in found]
    for number in numbers:
        if numbers.count(number) > 1:
            return "the body has %d closing keywords for #%d; it needs exactly one, such as Closes #%d; %s" % (
                numbers.count(number), number, number, ONE_TASK_RULE)
    return None


def closed_issues(body):
    """The numbers of the issues in this repository that the body's closing keywords close (issue_number), in body
    order."""
    return [number for number in map(issue_number, CLOSING.finditer(body)) if number is not None]


def issue_number(match):
    """The number of the issue a CLOSING match closes when it is in this repository (named in any case, or implied)
    and its number is written without a leading zero and with at most MAX_DIGITS digits; otherwise None."""
    repository = match.group("repository") or match.group("url_repository") or REPOSITORY
    issue = match.group("number") or match.group("url_number")
    if repository.casefold() != REPOSITORY.casefold() or len(issue) > MAX_DIGITS or issue != str(int(issue)):
        return None
    return int(issue)


def closes_task(number, match):
    """Whether a CLOSING match refers to the task: its number as written, without a leading zero, in this repository
    (named in any case, or implied; issue_number)."""
    return issue_number(match) == number


def open_prs():
    """The open PRs' OPEN_PR_QUERY nodes. More open PRs than the query returned is a Failure, as listing."""
    owner, _, name = REPOSITORY.partition("/")
    value = gh("api", "graphql", "-f", "query=" + OPEN_PR_QUERY, "-f", "owner=" + owner, "-f", "name=" + name
               )["data"]["repository"]["pullRequests"]
    if len(value["nodes"]) != value["totalCount"]:
        raise Failure("gh api graphql returned %d of %d open PRs" % (len(value["nodes"]), value["totalCount"]))
    return value["nodes"]


def queued_prs(number):
    """The numbers of the open PRs queued on another open PR (based on its head branch) whose body closes the issue,
    closes no issue twice and none in another repository (closing_refusal). GitHub fills
    closingIssuesReferences only for PRs based on the default branch, so these list nothing."""
    nodes = open_prs()
    heads = {pr["headRefName"] for pr in nodes}
    return [pr["number"] for pr in nodes if pr["baseRefName"] in heads and closing_refusal(pr["body"]) is None
            and number in closed_issues(pr["body"])]


def pushed_head(pr):
    """PR #pr's pushed head commit, read with gh; a headRefOid that isn't a full commit SHA (COMMIT_SHA) is
    unexpected output (TypeError)."""
    head = gh("pr", "view", str(pr), "--repo", REPOSITORY, "--json", "headRefOid")["headRefOid"]
    if not isinstance(head, str) or not COMMIT_SHA.fullmatch(head):
        raise TypeError("PR #%d's headRefOid isn't a commit SHA: %r" % (pr, head))
    return head


def local_head():
    """The commit HEAD names in the current folder. A git that can't be run, or no HEAD commit here (no work tree,
    or an unborn branch), is a Failure."""
    try:
        done = subprocess.run(["git", "rev-parse", "--verify", "--quiet", "HEAD^{commit}"], capture_output=True,
                              text=True, errors="replace")
    except OSError as error:
        raise Failure("can't run git: %s" % error)
    if done.returncode != 0:
        raise Failure("the current folder has no HEAD commit (git rev-parse exit %d); run set-status.sh from the "
                      "task's work tree" % done.returncode)
    return done.stdout.strip()


def checked_pr(pr):
    """`pr` when it is a positive whole number, else a Failure."""
    if type(pr) is not int or pr < 1:
        raise Failure("PR number %r isn't a positive whole number" % (pr,))
    return pr


def pr_body(pr):
    """PR #pr's description, read with gh ("" for none)."""
    return gh("pr", "view", str(pr), "--repo", REPOSITORY, "--json", "body")["body"] or ""


def lane_refusal(number, pr):
    """None when open PR #pr's body has a Lane line (LANE), or after writing task #number's into it: the first Lane
    line of the task issue's body (its Context, the line delivery-check reads), appended as `Lane: <lane>` with
    `gh pr edit --body-file`, before delivery-check reads the body. A task issue with no Lane line is the refusal
    text, naming the issue and the fix. A body that changed between the first read and the one just before the write
    is a Failure (exit 3), and nothing is written. delivery-check still compares the body's and the commits' lanes
    with the task's."""
    body = pr_body(checked_pr(pr))
    if LANE.search(body):
        return None
    lane = LANE.search(issue(number).get("body") or "")
    if not lane:
        return ("Refused: #%d can't be %s: PR #%d's body has no Lane: line and #%d has none to copy; add "
                "`- Lane: <lane>` to #%d's Context." % (number, COMPLETE, pr, number, number))
    # The body is read again just before the write, as pr-metadata's write does: an edit in between isn't overwritten.
    if pr_body(pr) != body:
        raise Failure("PR #%d's description changed while set-status ran; run it again" % pr)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".md", delete=False) as f:
        f.write(body.rstrip("\n") + "\n\nLane: %s\n" % lane.group(1))
        path = f.name
    try:
        gh("pr", "edit", str(pr), "--repo", REPOSITORY, "--body-file", path, parse=False)
    finally:
        os.unlink(path)
    return None


def delivery_gaps(pr):
    """Each gap that holds back Complete on the open PR #pr, as a "- PR #<pr>: <gap>" line: the current
    folder's HEAD (local_head) when it isn't the PR's pushed head (pushed_head), then each problem line
    delivery-check.sh prints on stdout when it exits 2, its exemption report lines (EXEMPTION_REPORTS) left out (an exit
    2 with no problem line left, or with stderr text, never checked the PR: a Failure), run on the PR from the current folder, then, when the PR's pushed head
    read again after delivery-check.sh ran is neither the local head nor the head first read, that moved head (a push
    while it ran). A PR number that isn't a positive whole number, a delivery-check.sh that can't be run or exits
    other than 0 or 2, or one that exits 0 without its exact pass line last on stdout, only exemption report lines before it, and nothing on
    stderr, is a
    Failure. The checked head must equal a pushed-head read unless a move past both local and initial heads already
    requires refusal; then a canonical intermediate checked head still names that move, never permits a write."""
    pushed, local = pushed_head(checked_pr(pr)), local_head()
    gaps = [] if local == pushed else ["the local head %s isn't the pushed head %s" % (local, pushed)]
    try:
        done = subprocess.run(argv_for(DELIVERY_CHECK, str(pr)), capture_output=True, text=True, errors="replace")
    except OSError as error:
        raise Failure("can't run delivery-check: %s" % error)
    if done.returncode not in (0, 2):
        raise Failure("delivery-check on PR #%d failed (exit %d): %s" % (pr, done.returncode,
                                                                         " ".join(done.stderr.split())))
    if done.returncode == 2:
        # delivery-check prints its problem lines on stdout and nothing on stderr; an exit 2 with none, or with error
        # text, is a python3 that couldn't open delivery_check.py or the like, never a report (Codex round 1).
        # The exemption report lines (EXEMPTION_REPORTS) are no gap; at least one problem line must remain.
        problems = [line for line in done.stdout.splitlines() if not exemption_report(line)]
        if not any(line.strip() for line in problems) or done.stderr.strip():
            raise Failure("delivery-check on PR #%d didn't check the PR (exit 2): %s" % (
                pr, " ".join(done.stderr.split()) or ("no problem line" if done.stdout.strip() else "no error text")))
        gaps += problems
    moved = pushed_head(pr)
    # On an exit 0, stdout is report lines (EXEMPTION_REPORTS), then the pass line, last.
    lines = done.stdout.split("\n")
    reports, last = (lines[:-2], lines[-2] + "\n") if len(lines) > 1 and lines[-1] == "" else ([], done.stdout)
    passed = (PASSED % (pr, pushed) + "\n", PASSED % (pr, moved) + "\n")
    changed = moved not in (local, pushed)
    intermediate = changed and re.fullmatch(
        r"PR #%d: no delivery problems found \(head [0-9a-f]{40}\)\n" % pr, last)
    if done.returncode == 0 and ((last not in passed and not intermediate) or done.stderr
                                 or not all(exemption_report(line) for line in reports)):
        raise Failure("delivery-check on PR #%d didn't check the PR (exit 0): %s" % (
            pr, " ".join((done.stdout + " " + done.stderr).split()) or "no output"))
    if changed:
        gaps.append("the pushed head moved to %s while delivery-check ran; the local head is %s" % (moved, local))
    return ["- PR #%d: %s" % (pr, gap) for gap in gaps]


def review_query(numbers, fields, variables):
    """One aliased query `pr<k>: pullRequest(number: <k>) { fields }` for each of `numbers`, with `variables` declared
    (a text such as `$reviewer: String!`)."""
    return "query ReviewGate($owner: String!, $name: String!, %s) { repository(owner: $owner, name: $name) { %s } }" % (
        variables, " ".join("pr%d: pullRequest(number: %d) { %s }" % (number, number, fields) for number in numbers))


def review_threads(value, pr):
    """The (nodes, next cursor or None) of one page of PR #pr's reviewThreads connection `value`."""
    nodes, info = value["nodes"], value["pageInfo"]
    if not isinstance(nodes, list) or not isinstance(info["hasNextPage"], bool):
        raise TypeError("review threads of PR #%d" % pr)
    if info["hasNextPage"] and not (isinstance(info["endCursor"], str) and info["endCursor"]):
        raise TypeError("endCursor of PR #%d" % pr)
    return nodes, info["endCursor"] if info["hasNextPage"] else None


def review_gaps(prs):
    """Each "- PR #<pr>: <gap>" line for the PRs `prs` (positive whole numbers): an unresolved review thread, at its
    path and line (an outdated thread's original line; a file thread's path alone), and, when the latest review by
    review.codeReviewer isn't on the PR's current head, no review of the reviewer on that head. Every PR's first page
    of threads and its review are read in one aliased query; each PR with more threads is read again, one query per
    further page, so every thread is seen. A reply of another shape is unexpected output (TypeError, KeyError)."""
    if not prs:
        return []
    if CODE_REVIEWER is None:
        raise Failure("project.json has no review.codeReviewer")
    owner, _, name = REPOSITORY.partition("/")
    def read(query, *extra):
        return gh("api", "graphql", "-f", "query=" + query, "-f", "owner=" + owner, "-f", "name=" + name, *extra)[
            "data"]["repository"]
    first = read(review_query(prs, REVIEW_FIELDS, "$reviewer: String!"), "-f", "reviewer=" + CODE_REVIEWER)
    gaps = []
    for pr in prs:
        found = first["pr%d" % pr]
        head = found["headRefOid"]
        nodes, cursor = review_threads(found["reviewThreads"], pr)
        nodes = list(nodes)
        seen = set()
        while cursor is not None:
            if cursor in seen:
                raise Failure("gh api graphql gave review-thread cursor %s twice for PR #%d" % (cursor, pr))
            seen.add(cursor)
            page = read(review_query([pr], REVIEW_PAGE_FIELDS, "$after: String!"), "-f", "after=" + cursor)["pr%d" % pr]
            more, cursor = review_threads(page["reviewThreads"], pr)
            nodes += more
        for node in nodes:
            if not isinstance(node["isResolved"], bool):
                raise TypeError("isResolved of a review thread of PR #%d" % pr)
            if not node["isResolved"]:
                place = node["path"] if node["line"] is None and node["originalLine"] is None else "%s:%s" % (
                    node["path"], node["line"] if node["line"] is not None else node["originalLine"])
                gaps.append("- PR #%d: unresolved review thread at %s" % (pr, place))
        reviews = found["reviews"]["nodes"]
        reviewed = reviews[-1]["commit"]["oid"] if reviews and reviews[-1]["commit"] else None
        if reviewed != head:
            gaps.append("- PR #%d: no %s review on head %s" % (pr, CODE_REVIEWER, head))
    return gaps


# What the project query selects of projectV2: baseline-bugs.py embeds it under an alias in its own batched query, so the
# answer it hands to new-issue has the shape set_status reads.
PROJECT_SELECTION = """id
    field(name: $statusField) { ... on ProjectV2SingleSelectField { id options { id name } } }"""
PROJECT_QUERY = """query($owner: String!, $number: Int!, $statusField: String!) {
  %s(login: $owner) { projectV2(number: $number) {
    %s
  } }
}""" % (OWNER_FIELD, PROJECT_SELECTION)
PROJECT_IDS = []  # the project query's answer, read once per run (the options of the Status field come with it)


def project_ids():
    """The project's `projectV2` answer (its id and the Status field with every option), looked up once per run."""
    if not PROJECT_IDS:
        PROJECT_IDS.append(graphql(PROJECT_QUERY, {"owner": OWNER, "number": int(PROJECT), "statusField": STATUS_FIELD}
                                   )[OWNER_FIELD]["projectV2"])
    return PROJECT_IDS[0]


def status_ids(status):
    """(project ID, Status field ID, option ID) for the status, from the one project lookup of the run."""
    project = project_ids()
    project_id = project["id"]
    field = project["field"] or {}
    try:
        option = board.option(dict(field, name=STATUS_FIELD), status)
    except ValueError as error:
        raise Failure(str(error))
    return project_id, field["id"], option["id"]


def project_item_id(number):
    """The issue's project item ID, adding the issue to the project first if it isn't on it."""
    item = project_item(REPOSITORY, number)
    if item is not None:
        return item["id"]
    url = "https://github.com/%s/issues/%d" % (REPOSITORY, number)
    return gh("project", "item-add", PROJECT, "--owner", OWNER, "--url", url, "--format", "json")["id"]


def read_back(number, status):
    """Read the issue's Status back; a different value is a failure."""
    actual = (project_item(REPOSITORY, number) or {}).get("status")
    if actual != status:
        raise Failure("read back %r for #%d, expected %r" % (actual, number, status))
    return actual


def in_progress_page(cursor, timeout=None):
    """(nodes, next cursor or None) of one page of the project's In Progress items, read fresh from GitHub. GraphQL
    errors, a shape that isn't a page, a next page with no new cursor, or a gh still running after `timeout` seconds
    is a Failure."""
    args = ["api", "graphql", "-f", "query=" + IN_PROGRESS_QUERY, "-f", "owner=" + OWNER, "-F", "number=" + PROJECT,
            "-f", 'filter="%s":"%s"' % (STATUS_FIELD, IN_PROGRESS), "-f", "field=" + STATUS_FIELD]
    if cursor is not None:
        args += ["-f", "cursor=" + cursor]
    value = gh(*args, timeout=timeout)
    try:
        if value.get("errors"):
            raise Failure("gh api graphql returned errors reading the In Progress items: %s" % value["errors"])
        items = value["data"][OWNER_FIELD]["projectV2"]["items"]
        nodes, info = items["nodes"], items["pageInfo"]
        if not isinstance(nodes, list) or not isinstance(info["hasNextPage"], bool):
            raise TypeError("nodes %r, hasNextPage %r" % (nodes, info["hasNextPage"]))
        if not info["hasNextPage"]:
            return nodes, None
        if not isinstance(info["endCursor"], str) or not info["endCursor"] or info["endCursor"] == cursor:
            raise Failure("gh api graphql page of In Progress items has a next page and no cursor to read it")
        return nodes, info["endCursor"]
    except (KeyError, TypeError, AttributeError) as error:
        raise Failure("gh api graphql returned unexpected output reading the In Progress items: %r" % error)


def in_progress_tasks(timeout=None):
    """[(repository, number, title), ...], by number then repository, of the project's items that are issues of issue
    type Task (exact case) whose Status is exactly In Progress; Features, Bugs, Requirements, Questions,
    issues with no type, draft issues and pull requests aren't counted. Every page is read, every time. An unreadable
    page, or a gh still running after `timeout` seconds (default None: no limit), is a Failure."""
    found, cursor = {}, None
    while True:
        nodes, cursor = in_progress_page(cursor, timeout)
        for node in nodes:
            try:
                content, field = node["content"], node["fieldValueByName"]
                if content["__typename"] != "Issue" or (field or {}).get("name") != IN_PROGRESS:
                    continue
                kind = content["issueType"]
                if kind is not None and kind["name"] == TASK_TYPE:
                    repository = content["repository"]["nameWithOwner"]
                    found[(repository, content["number"])] = (repository, content["number"], content["title"])
            except (KeyError, TypeError, AttributeError) as error:
                raise Failure("gh api graphql returned unexpected output reading the In Progress items: %r" % error)
        if cursor is None:
            return sorted(found.values(), key=lambda record: (record[1], record[0]))


def parked_tasks(environ=None):
    """This repository's Tasks the broker names as In Progress with nobody at work (task_start.parked_env): parked
    for their owner, held on a Question or on another Task, or held by the process."""
    text = (os.environ if environ is None else environ).get("PROCESS_PARKED_TASKS", "")
    return {int(part) for part in text.split(",") if part.strip().isdigit()}


def cap_refusal(number, timeout=None):
    """None when Task #number may start, otherwise the refusal text: TASK_CAP other Tasks, not counting
    this repository's #number, are already In Progress. It names that count and the TASK_CAP lowest-numbered of them.
    The count is read live; a Failure from reading it is the caller's to fail closed on."""
    rows = [row for row in in_progress_tasks(timeout) if (row[0], row[1]) != (REPOSITORY, number)]
    # A Task the process reports as parked for its owner or held holds no team seat: In Progress means agents are
    # working on it now, and the cap bounds that work. It is counted again when it resumes; the cap is unchanged.
    parked = parked_tasks()
    working = [(task, title) for repository, task, title in rows if not (repository == REPOSITORY and task in parked)]
    waiting = [(task, title) for repository, task, title in rows if repository == REPOSITORY and task in parked]
    if len(working) < TASK_CAP:
        return None
    listed = ", ".join('#%d "%s"' % task for task in working[:TASK_CAP])
    left = ("; %d more %s In Progress, parked for the owner or held by the process, and not counted: %s"
            % (len(waiting), "is" if len(waiting) == 1 else "are", ", ".join("#%d" % task for task, _ in waiting))) if waiting else ""
    return ("Refused: #%d can't start: %d Tasks are In Progress (cap %d); the first %d by number: %s%s; "
            "nothing was changed." % (number, len(working), TASK_CAP, TASK_CAP, listed, left))


def start_refusal(number, timeout=None, record=None, current=UNREAD):
    """None when issue #number may be set In Progress as far as the Task cap goes, otherwise cap_refusal's text
. The one rule start-task and the launch check share: the cap gates only a new transition of an issue of
    issue type Task into In Progress, so an issue that isn't a Task, or whose Status isn't one of STARTABLE, is never
    refused. The issue's REST record and project Status are read here unless the caller already has them (`record`,
    `current`: the Status, None for none); a gh still running after `timeout` seconds is a Failure."""
    if record is None:
        record = issue(number, timeout)
    if type_name(record, number) != TASK_TYPE:
        return None
    if current is UNREAD:
        current = (project_item(REPOSITORY, number, timeout) or {}).get("status")
    return cap_refusal(number, timeout) if current in STARTABLE else None


def coverage_refusal(number,status):
    if status not in {"Planned",IN_PROGRESS} or not TRACKER.get("requirementCoverage"):
        return None
    kind=type_name(issue(number),number)
    if not kind:
        return f"issue #{number} needs a verified type before it can enter {status}"
    if kind==TASK_TYPE:
        command=["task-ready","--issue",str(number)]
        if status==IN_PROGRESS:
            command.append("--for-start")
        key="issue"
    elif kind=="Requirement" and status=="Planned":
        command=["assess-requirement","--requirement",str(number),"--check"]
        key="requirement"
    else:
        return None
    root=os.path.dirname(os.path.dirname(PROJECT_FILE))
    try:
        checked=subprocess.run(argv_for(os.path.expanduser("~/.process/bin/process"),*command,"--project",root),
                               capture_output=True,text=True,stdin=subprocess.DEVNULL,timeout=600)
        if checked.returncode:
            return f"{kind} #{number} readiness: "+(checked.stdout.strip() or checked.stderr.strip())
        receipt=json.loads(checked.stdout)
    except (OSError,ValueError,subprocess.TimeoutExpired) as error:
        return f"{kind} #{number} readiness broker unavailable ({type(error).__name__})"
    if not isinstance(receipt,dict) or receipt.get(key)!=number or receipt.get("ready") is not True:
        return f"{kind} #{number} has no matching readiness receipt"
    return None


def set_status(number, status,*,plan_if_todo=False):
    """Set the issue's Status after the refusals in the module docstring. The completion status always needs
    delivery_gaps to find no gap on each open closing PR, with or without sub-issues, and, for a task without
    sub-issues, each queued PR, whoever calls this: no flag skips it. open_pr.py doesn't call this.
    For a task with no sub-issues it also needs every acceptance criterion ticked by QA (criteria.problems).
    Before delivery-check, an open PR whose body has no Lane line gets the task issue's (lane_refusal); after
    pr-metadata --write, each PR's block must pass pr-metadata --validate (metadata_failures), whose lane, risk and
    security-review rules are the one definition of lane and risk agreeing."""
    ISSUES.clear()
    if status.casefold() in FLOOR:
        print(FLOOR[status.casefold()], file=sys.stderr)
        return 2
    refusal = question_refusal(number, status)
    if refusal:
        print(refusal, file=sys.stderr)
        return 2
    refusal=coverage_refusal(number,status)
    if refusal:
        print("Refused: "+refusal,file=sys.stderr)
        return 2
    if status == COMPLETE:
        if CODE_REVIEWER is None:
            print(REVIEWER_MISSING % (number, COMPLETE), file=sys.stderr)
            return 2
        subs = sub_issues(number)
        blocking = [b for b in (blocker(sub) for sub in subs) if b]
        if blocking:
            print("Refused: #%d can't be %s while a sub-issue isn't %s. Blocking: %s."
                  % (number, COMPLETE, joined(FINISHED, "or"), ", ".join(blocking)), file=sys.stderr)
            return 2
        # A parent whose only sub-issues are Questions counts as having none.
        counted = [sub for sub in subs if not is_question(sub)]
        # The closing PRs are read for every task, whoever calls this: its own open closing PRs pass
        # delivery-check even when its sub-issues are finished (architect ruling, 14:01 EST 2026-11-13, on
        #).
        nodes = closing_prs(number)
        queued = []
        if not counted:
            listed = any(node["state"] in COUNTED_PR_STATES for node in nodes)
            queued = [] if listed else queued_prs(number)
            if not listed and not queued:
                print("Refused: #%d has no sub-issues, and no open or merged PR lists it in closingIssuesReferences."
                      % number, file=sys.stderr)
                return 2
        # Every open PR, closing or queued, passes delivery-check at its pushed head first; a merged one isn't
        # checked.
        prs = [node["number"] for node in nodes if node["state"] == "OPEN"] + queued
        # Each open PR's body carries a Lane line before delivery-check reads it: a missing one is the task's.
        for pr in prs:
            refusal = lane_refusal(number, pr)
            if refusal:
                print(refusal, file=sys.stderr)
                return 2
        gaps = [gap for pr in prs for gap in delivery_gaps(pr)]
        if gaps:
            print("\n".join([DELIVERY_REFUSAL % (number, COMPLETE)] + gaps), file=sys.stderr)
            return 2
        # Every unresolved review thread and the code reviewer's review on the current head, for the same PRs.
        reviews = review_gaps(prs)
        if reviews:
            print("\n".join([REVIEW_REFUSAL % (number, COMPLETE)] + reviews), file=sys.stderr)
            return 2
        # A task's acceptance criteria must all be ticked by QA; a parent with sub-issues has none of its own.
        unticked = [] if counted else criteria.problems(issue(number).get("body"))
        if unticked:
            print("\n".join(["Refused: #%d can't be %s while its acceptance criteria aren't all ticked by QA."
                             % (number, COMPLETE)] + ["- " + line for line in unticked]), file=sys.stderr)
            return 2
        # Every open PR's pr-metadata block is rewritten at its pushed head each time the task is set Complete, so a PR
        # the train or the daily merge sent back, then fixed, carries its final head's metadata.
        unwritten = [pr for pr in prs if not metadata_written(pr)]
        if unwritten:
            print("Refused: #%d can't be %s until pr-metadata --write succeeds on PR %s."
                  % (number, COMPLETE, ", ".join("#%d" % pr for pr in unwritten)), file=sys.stderr)
            return 3
        # The written block must then pass --validate: the lane at least the one its risk requires, the risk at
        # least the floor, and a completed security review for a High lane or a risk at the record level.
        for pr in prs:
            failures, code = metadata_failures(pr)
            if failures is None:
                print("Refused: #%d can't be %s until pr-metadata --validate can check PR #%d (exit %s)."
                      % (number, COMPLETE, pr, code), file=sys.stderr)
                return 3
            if failures and os.environ.get("PROCESS_DELIVERY_RECORDS") == "tolerate":
                # The broker verified this delivery itself. Gaps in the written record are reported to the program
                # manager on the Task and never hold the status back.
                note = "\n".join(["Set %s with gaps in the delivery record of PR #%d. Program manager: correct them."
                                  % (COMPLETE, pr)] + failures)
                print("\n".join("tolerated record gap: " + line for line in failures))
                try:
                    gh("issue", "comment", str(number), "--repo", REPOSITORY, "--body", note)
                except Failure:
                    pass
            elif failures:
                print("\n".join(["Refused: #%d can't be %s until pr-metadata --validate passes on PR #%d:"
                                 % (number, COMPLETE, pr)] + failures), file=sys.stderr)
                return 2
    project_id, field_id, option_id = status_ids(status)
    if plan_if_todo:
        if status!="Planned":
            raise Failure("conditional planning can only set Planned")
        current=project_item(REPOSITORY,number)
        if not current or not current.get("status"):
            raise Failure(f"issue #{number} has no current project status")
        if current["status"]!="Todo" or issue(number).get("state","").casefold()=="closed":
            print("#%d Status: %s" % (number,current["status"]))
            return 0
        item_id=current["id"]
    else:
        item_id=project_item_id(number)
    gh("project", "item-edit", "--id", item_id, "--project-id", project_id,
       "--field-id", field_id, "--single-select-option-id", option_id, "--format", "json")
    print("#%d Status: %s" % (number, read_back(number, status)))
    return 0


def requirement_done(number):
    """Mark a REQUIREMENT Done and close it, for the business analyst's turn after its acceptance review ticked every
    criterion (the owner's rule, definitions/definition-of-done.md condition 2). Narrow by construction: the issue must be
    an open Requirement of this repository whose every criterion is ticked by the acceptance review
    (criteria.requirement_problems); no other status, issue type or caller changes: the FLOOR still refuses Done through
    every other path."""
    ISSUES.clear()
    record = issue(number)
    if record["number"] != number or issue_repository(record) != REPOSITORY or type_name(record, number) != "Requirement":
        raise Failure("#%d is not a Requirement of the registered project" % number)
    if record["state"] != "open":
        raise Failure("Requirement #%d is already closed" % number)
    found = criteria.requirement_problems(record.get("body"))
    if found:
        raise Failure("Requirement #%d can't be Done: %s" % (number, "; ".join(found)))
    project_id, field_id, option_id = status_ids("Done")
    gh("project", "item-edit", "--id", project_item_id(number), "--project-id", project_id,
       "--field-id", field_id, "--single-select-option-id", option_id, "--format", "json")
    read_back(number, "Done")
    gh("issue", "close", str(number), "--repo", REPOSITORY, "--reason", "completed", parse=False)
    print("#%d Status: Done (Requirement accepted, closed)" % number)
    return 0


def reported(name, call, unexpected=(KeyError, TypeError)):
    """call()'s exit code; a Failure, or one of the `unexpected` errors from gh output of the wrong shape, is printed
    as one line starting with `name` and exits 3."""
    try:
        return call()
    except Failure as error:
        print("%s: %s" % (name, error), file=sys.stderr)
    except unexpected as error:
        print("%s: unexpected gh output: %r" % (name, error), file=sys.stderr)
    return 3


@contextlib.contextmanager
def timed(step):
    """Add the seconds this step of the start took to the file the process names (PROCESS_START_TIMINGS), so that a
    start that is slow or times out says which step it was. Nothing is written when the process names no file."""
    began = time.monotonic()
    try:
        yield
    finally:
        path = os.environ.get("PROCESS_START_TIMINGS")
        if path:
            try:
                with open(path, "a") as stream:
                    stream.write("%s\t%.1f\n" % (step, time.monotonic()-began))
            except OSError:
                pass


RETURNED_ASKED = {}


def returned_from(number, current):
    """("Ready",) for a Task the readiness broker's own receipt says the journal returned to development, else ():
    Done and Merged are never in it. Nothing in the caller's environment is read: the broker is asked."""
    if current != "Ready":
        return ()
    if number not in RETURNED_ASKED:
        RETURNED_ASKED[number] = broker_returned(number)
    return RETURNED_ASKED[number]


def broker_returned(number):
    root = os.path.dirname(os.path.dirname(PROJECT_FILE))
    try:
        checked = subprocess.run(argv_for(os.path.expanduser("~/.process/bin/process"), "task-ready", "--issue", str(number),
                                          "--for-start", "--project", root),
                                 capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=600)
        receipt = json.loads(checked.stdout) if not checked.returncode else {}
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return ()
    return ("Ready",) if isinstance(receipt, dict) and receipt.get("issue") == number and receipt.get("returned") is True else ()


def start_from(number, current):
    """The board Statuses a start of Task #number, whose Status is `current`, may leave."""
    return ("Todo", "Planned", "Not Ready", IN_PROGRESS, *returned_from(number, current))


def start_registered_task(number):
    """Advance a planned Task and eligible ancestors after its native plan gate passes."""
    targets = []
    parents = {}
    target = number
    while target:
        if target in parents:
            raise Failure("cycle in task ancestry at #%d" % target)
        record = issue(target)
        if record["number"] != target or issue_repository(record) != REPOSITORY:
            raise Failure("unexpected task ancestry for #%d" % target)
        item = project_item(REPOSITORY, target)
        current = (item or {}).get("status")
        kind = type_name(record, target)
        if target == number:
            if kind != TASK_TYPE or record["state"] != "open" or current not in start_from(number, current):
                raise Failure("#%d has no startable Task status" % number)
            if current != IN_PROGRESS:
                with timed("cap read"):
                    refusal = cap_refusal(number)
                if refusal:
                    raise Failure(refusal)
        if target == number or (record["state"] == "open" and item and kind != "Question" and current in STARTABLE):
            targets.append(target)
        parent = record.get("parent_issue_url")
        parents[target] = parent
        if parent is None:
            break
        match = re.fullmatch(re.escape(record["repository_url"]) + r"/issues/([1-9][0-9]*)", parent)
        if not match:
            raise Failure("invalid parent of #%d for the registered project" % target)
        target = int(match[1])
    with timed("task-ready --for-start"):
        refusal = coverage_refusal(number, IN_PROGRESS)
    if refusal:
        raise Failure(refusal)
    with timed("plan-review gate"):
        checked = subprocess.run(argv_for(os.path.join(HERE, "plan-review"), "gate", str(number), "--for-start"),
                                 capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=240)
    if checked.returncode:
        raise Failure("plan-review gate refused Task #%d: %s" % (number, checked.stderr.strip()))
    receipt = json.loads(checked.stdout)
    if receipt.get("issue") != number or receipt.get("result") != "approved":
        raise Failure("plan-review returned no matching approval for Task #%d" % number)
    ISSUES.clear()
    if any(issue(n).get("parent_issue_url") != parent for n,parent in parents.items()):
        raise Failure("Task #%d changed ancestry before starting" % number)
    task = issue(number)
    if task["state"] != "open" or type_name(task, number) != TASK_TYPE:
        raise Failure("Task #%d closed or changed type before starting" % number)
    body = task.get("body") or ""
    plan_reader = runpy.run_path(os.path.join(HERE, "plan_review.py"))
    try:
        current_criteria = [dict(number=k, text=text) for k, text in plan_reader["parse_criteria"](number, body)]
    except plan_reader["Refused"] as error:
        raise Failure(str(error)) from error
    if current_criteria != receipt.get("criteria"):
        raise Failure("Task #%d acceptance criteria differ from its approved plan" % number)
    for target in targets:
        record = issue(target)
        item = project_item(REPOSITORY, target)
        if not item:
            raise Failure("#%d left the registered board before starting" % target)
        current = item.get("status")
        if target == number:
            if current not in start_from(number, current):
                raise Failure("Task #%d changed status before starting" % number)
            if current != IN_PROGRESS:
                with timed("cap read (second)"):
                    refusal = cap_refusal(number)
                if refusal:
                    raise Failure(refusal)
        if record["state"] == "open" and (current in STARTABLE or (target == number and current in ("Not Ready", *returned_from(number, current)))):
            with timed("status write"):
                code = set_status(target, IN_PROGRESS)
            if code:
                return code
    with timed("status readback"):
        read_back(number, IN_PROGRESS)
    return 0


def main(args):
    if (len(args) == 2 and args[0] == "--start-task" and re.fullmatch(r"[1-9][0-9]{0,8}", args[1])
            and not PROJECT_ERROR and not SKIPPED and IN_PROGRESS in SETTABLE):
        return reported("start-task", lambda: start_registered_task(int(args[1])),
                        (KeyError, TypeError, ValueError, subprocess.TimeoutExpired))
    if (len(args) == 4 and args[0] == "--requirement-done" and re.fullmatch(r"[1-9][0-9]{0,8}", args[1])
            and args[2:] == ["--by", "business-analyst"] and not PROJECT_ERROR and not SKIPPED):
        return reported("requirement-done", lambda: requirement_done(int(args[1])), (KeyError, TypeError, ValueError))
    plan_if_todo=len(args)==2 and args[0]=="--plan-if-todo"
    if plan_if_todo:
        args=[args[1],"Planned"]
    if len(args) == 2 and not re.fullmatch(r"[1-9][0-9]{0,8}", args[0]):
        print(USAGE, file=sys.stderr)
        return 1
    if len(args) == 2 and args[1].casefold() in FLOOR:
        print(FLOOR[args[1].casefold()], file=sys.stderr)
        return 2
    if PROJECT_ERROR is not None:
        print("set-status: project.json: %s" % PROJECT_ERROR, file=sys.stderr)
        return 1
    if len(args) == 2 and args[1].casefold() in REFUSALS:
        print(REFUSALS[args[1].casefold()], file=sys.stderr)
        return 2
    if len(args) != 2:
        print(USAGE, file=sys.stderr)
        return 1
    if SKIPPED is not None:
        print("set-status: skipped: %s" % SKIPPED, file=sys.stderr)
        return 0
    if args[1] not in SETTABLE:
        print(USAGE, file=sys.stderr)
        return 1
    action=(lambda:set_status(int(args[0]),"Planned",plan_if_todo=True)) if plan_if_todo else (lambda:set_status(int(args[0]),args[1]))
    return reported("set-status", action,
                    (KeyError, IndexError, TypeError, StopIteration))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
