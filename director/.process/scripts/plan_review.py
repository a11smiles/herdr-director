"""Check a plan against its issue, obtain a signed stage verdict and retain one native record per issue.
Development requires a passing gate. Run through the
plan-review wrapper; the workflow is ../workflows/plan-approval.md.

  path <n>                 print the record path
  check <n> <plan.md>      refuse a plan that omits any acceptance criterion
  submit <n> <plan.md>     check, ask Codex, record the review; store the plan when approved
  revise <n> <plan.md>     after a rejection: check, add a version, ask Codex, record; store when approved
  store <n>                write the approval from the latest version's approving review
  finding <n> <kind> <id> <finding.md>
                           record a QA, train-QA or daily-merge-QA finding before its fix starts
  conform <n> [--timeout S]
                           ask Codex whether the task's diff is work the approved plan describes; record the answer
  gate <n>                 exit 0 only when the stored approval is valid, the record matches the issue and the checked-out
                           branch, no finding is unplanned and the diff is inside the approved plan

The registered broker launches the configured stage actor in Herdr. Each recorded verdict identifies its
harness, model and action receipt.

After two rejected plan versions since the latest approval, automatic submit and revise stop: they leave one
escalation comment on the issue and set its Status to Needs Review, on that run and on every later attempt, before any
review.

Exit codes: 0 done; 1 bad arguments; 2 refused; 3 a gh or git call failed; 4 not run: Codex unavailable; 5 stopped at
the revision limit and escalated.
"""
import contextlib
import fcntl
import hashlib
import json
import math
import os
import pwd
import re
import runpy
import shlex
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone

USAGE = ("usage: plan-review path|check|submit|revise|store|gate|conform|finding <issue> [<plan.md>] [--timeout S]"
         " (finding: <issue> <kind> <id> <finding.md>)")
PROJECT_FILE = ".process/project.json"
PLANS = ".process-records/plans"
SLUG_LIMIT = 40
SCHEMA = 1
DEFAULT_TIMEOUT = 900
MAX_TIMEOUT = 86400
VERDICTS = {"VERDICT: APPROVED": "approved", "VERDICT: REJECTED": "rejected"}
CONFORMANCE = {"CONFORMANCE: CONFORMS": "conforms", "CONFORMANCE: DEVIATES": "deviates"}
FINDING_KINDS = ("qa", "train-qa", "daily-merge-qa")
FINDING_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,39}")
SHA256 = re.compile(r"[0-9a-f]{64}")
BRANCH_LINE = re.compile(r"`(issue-(\d+)-([a-z0-9][a-z0-9-]*))`")
COMPLETED = ("approved", "rejected")  # the review results that end a review; `unavailable` doesn't
REVISION_LIMIT = 2
ESCALATED = 5  # the exit code of a run stopped at the limit
ESCALATION_MARKER = "<!-- plan-review-escalation: #%d -->"  # the line that identifies an issue's escalation comment
NEEDS_REVIEW = "Needs Review"  # the Status an escalation sets, unless project.json's review.queue.needsReviewStatus names one


class Refused(Exception):
    """A refusal: the message and the exit code."""

    def __init__(self, message, code=2):
        super().__init__(message)
        self.code = code


def run_tool(argv, cwd=None, input=None):
    """The stdout of a gh or git call, given `input` on stdin; a call that can't run or exits nonzero is exit code 3."""
    try:
        done = subprocess.run(argv, cwd=cwd, input=input, capture_output=True, encoding="utf-8", errors="replace")
    except OSError as error:
        raise Refused("plan-review: %s failed: %s" % (argv[0], error), 3)
    if done.returncode != 0:
        raise Refused("plan-review: %s failed: %s" % (" ".join(argv[:3]), done.stderr.strip()), 3)
    return done.stdout


def repository_root():
    """The top of the worktree the script runs in."""
    try:
        done = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, encoding="utf-8",
                              errors="replace")
    except OSError as error:
        raise Refused("plan-review: git failed: %s" % error, 3)
    if done.returncode != 0:
        raise Refused("plan-review: not in a git worktree")
    return os.path.realpath(done.stdout.rstrip("\n"))


def repository_slug(root):
    """The `owner/name` of the repository, from project.json."""
    try:
        with open(os.path.join(root, PROJECT_FILE), encoding="utf-8") as f:
            return json.load(f)["repository"]["slug"]
    except (OSError, ValueError, KeyError, TypeError):
        raise Refused("plan-review: %s has no repository.slug" % PROJECT_FILE)


def default_ref(root):
    """Select an origin tracking ref independently of files in the task checkout."""
    target = subprocess.run(["git","symbolic-ref","--quiet","refs/remotes/origin/HEAD"],cwd=root,
                            capture_output=True,text=True,check=False)
    if target.returncode == 1:
        return "refs/remotes/origin/main"
    ref = target.stdout.rstrip("\n")
    if target.returncode or not ref.startswith("refs/remotes/origin/") or ref == "refs/remotes/origin/HEAD":
        raise Refused("plan-review: cannot identify the default origin tracking ref")
    return ref


def fetch_issue(root, number):
    """The issue's title and body, from gh."""
    out = run_tool(["gh", "issue", "view", str(number), "--repo", repository_slug(root), "--json", "title,body"])
    try:
        issue = json.loads(out)
        title, body = issue["title"], issue["body"]
    except (ValueError, KeyError, TypeError):
        raise Refused("plan-review: gh returned an unexpected answer for issue %d" % number, 3)
    if not (isinstance(title, str) and isinstance(body, str)):
        raise Refused("plan-review: gh returned an unexpected answer for issue %d" % number, 3)
    return title, body


def branch_slug(number, body):
    """The first backticked `issue-<n>-<slug>` on the body's Branch line when its number is the issue's, else None."""
    for line in body.splitlines():
        if "Branch:" in line:
            found = BRANCH_LINE.search(line)
            if found and int(found.group(2)) == number:
                return found.group(1)
            break
    return None


def slug_words(title):
    """The title with its leading `[area] ` removed, lowercased, every run outside a-z0-9 a hyphen."""
    return re.sub(r"[^a-z0-9]+", "-", re.sub(r"^\[[^\]]*\]\s*", "", title).lower())


def cut_slug(words):
    """The words cut to 40 characters and trimmed of hyphens."""
    return words[:SLUG_LIMIT].strip("-")


def title_slug(number, title):
    """`issue-<n>-<slug>` from the title; refused when the title leaves no slug."""
    words = cut_slug(slug_words(title))
    if not words:
        raise Refused("plan-review: issue %d's title gives no slug" % number)
    return "issue-%d-%s" % (number, words)


def issue_slug(number, title, body):
    """`issue-<n>-<slug>`, computed from the issue only: the Branch line's when it has one for this issue, else the
    title's."""
    return branch_slug(number, body) or title_slug(number, title)


def record_path(root, number, title, body):
    return os.path.join(root, PLANS, issue_slug(number, title, body) + ".json")


def issue_number(text):
    if not re.fullmatch(r"[1-9][0-9]{0,8}", text):
        raise Refused("plan-review: %r is not an issue number\n%s" % (text, USAGE), 1)
    return int(text)


def issue_context(arguments, count):
    """The start of a command that takes `count` arguments, the first an issue number: refuse any other count or a bad
    number, then (number, repository root, issue title, issue body)."""
    if len(arguments) != count:
        raise Refused(USAGE, 1)
    number = issue_number(arguments[0])
    root = repository_root()
    title, body = fetch_issue(root, number)
    return number, root, title, body


def command_path(arguments):
    number, root, title, body = issue_context(arguments, 1)
    print(record_path(root, number, title, body))


CRITERIA_HEADING = re.compile(r"###\s+Acceptance criteria\s*$", re.IGNORECASE)
CRITERION_ITEM = re.compile(r"-\s+\[[ xX]\]\s+(\d+)\.\s+(.+?)\s*$")


def parse_criteria(number, body):
    """The issue's acceptance criteria as [(k, text)]: the numbered `- [ ] k. text` items of its
    `### Acceptance criteria` section."""
    found, inside = [], False
    for line in body.splitlines():
        if CRITERIA_HEADING.match(line):
            inside = True
        elif inside and line.startswith("### "):
            break
        elif inside:
            item = CRITERION_ITEM.match(line.strip())
            if item:
                found.append((int(item.group(1)), item.group(2)))
    if not found:
        raise Refused("plan-review: issue %d has no acceptance criteria" % number)
    return found


def squash(text):
    """Whitespace collapsed to single spaces."""
    return " ".join(text.split())


def section_lines(plan_text, heading):
    """The lines under the first plan line the compiled `heading` matches, up to the next heading of level 1 or 2;
    None when no line matches. Block-quote markers are dropped, so a quote may wrap."""
    lines, inside = [], False
    for line in plan_text.splitlines():
        if inside and re.match(r"#{1,2}\s", line):
            break
        if inside:
            lines.append(re.sub(r"^\s*>+", "", line))
        elif heading.match(line):
            inside = True
    return lines if inside else None


def criterion_section(plan_text, k):
    """The lines under the plan's `## Criterion k` heading, up to the next heading of level 1 or 2; no lines when the
    plan has no such heading."""
    return section_lines(plan_text, re.compile(r"##\s+Criterion\s+%d(?!\d)" % k)) or []


def finding_section(plan_text, ident):
    """The lines under the plan's `## Finding <id>` heading, as criterion_section's."""
    return section_lines(plan_text, re.compile(r"##\s+Finding\s+%s(?![A-Za-z0-9-])" % re.escape(ident))) or []


def without_quote(lines, text):
    """The section's `lines`, whitespace collapsed, with every copy of `text` removed, so a repeated quote is not text
    of the plan's own; None when the section doesn't quote it verbatim (whitespace and wrapping aside)."""
    flat = squash("\n".join(lines))
    quote = squash(text)
    return flat.replace(quote, "") if quote in flat else None


def has_own_text(rest):
    """Whether what is left of a section once its quote is removed holds text; quote marks, emphasis and hyphens
    around the quote don't count."""
    return bool(rest.strip(" \t\"'`*_-\u201c\u201d"))


def covers(plan_text, k, text):
    """Whether the plan's section for criterion k quotes the criterion and has text of its own beyond the quote,
    on the quote's line or another."""
    rest = without_quote(criterion_section(plan_text, k), text)
    return rest is not None and has_own_text(rest)


def covers_finding(plan_text, ident, text):
    """Whether the plan's `## Finding <id>` section quotes the finding and has text of its own beyond the quote, as
    covers does for a criterion."""
    rest = without_quote(finding_section(plan_text, ident), text)
    return rest is not None and has_own_text(rest)


SCOPE_HEADING = re.compile(r"##\s+Scope\s*$")
SCOPE_LINE = re.compile(r"- `([^`]+)`")
# The section's only line when the plan changes no repository file (runtime/plans.py NO_CHANGE).
NO_CHANGE_LINE = re.compile(r"No repository change: \S.*")


def scope_path_problem(path):
    """Why `path` is not a repository-relative file path of the scope, or None."""
    # The same rule as the process applies when it receives the plan (runtime/plans.py extract_scope) and the worker
    # tool applies to a draft: a path it would refuse is refused here, before the plan is approved.
    if path != path.strip() or any(part in ("", ".", "..") or part.casefold() == ".git" for part in path.split("/")):
        return "not a repository-relative file path"
    return None


def scope_paths(plan_text):
    """The paths of the plan's `## Scope` section: every line that isn't blank is exactly `- `<path>``, one
    repository-relative path. Refused when there is no such section, a line is anything else (prose included), or no
    path is listed. A section whose only line is `No repository change: <reason>` has no path: the plan changes no
    file."""
    lines = section_lines(plan_text, SCOPE_HEADING)
    if lines is None:
        raise Refused("plan-review: the plan has no ## Scope section")
    paths = []
    written = [line.rstrip() for line in lines if line.strip()]
    if len(written) == 1 and NO_CHANGE_LINE.fullmatch(written[0]):
        return paths
    for line in lines:
        if not line.strip():
            continue
        found = SCOPE_LINE.fullmatch(line.rstrip())
        if not found or scope_path_problem(found.group(1)):
            raise Refused("plan-review: malformed scope line: %s" % line.strip())
        paths.append(found.group(1))
    if not paths:
        raise Refused("plan-review: the ## Scope section lists no path")
    return paths


def read_text(path, what):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except (OSError, UnicodeDecodeError) as error:
        raise Refused("plan-review: can't read the %s %s: %s" % (what, path, error))


def read_plan(path):
    return read_text(path, "plan")


def findings_of(record):
    """The findings of a validated record (an absent key reads as none)."""
    return (record or {}).get("findings") or []


def planning_findings(record):
    """Only observations made before the original approval belong to plan drafting."""
    first_approval=next((v["version"] for v in (record or {}).get("versions",[])
                         if any(r["result"]=="approved" for r in v["reviews"])),None)
    return [f for f in findings_of(record) if first_approval is None or f["afterVersion"]<first_approval]


def check_plan(number, plan_text, body, record=None):
    """Refuse a plan that omits an acceptance criterion, naming the missing numbers, then one that omits a section for
    a finding recorded in `record`, then one with no usable `## Scope` section."""
    missing = [k for k, text in sorted(parse_criteria(number, body)) if not covers(plan_text, k, text)]
    if missing:
        raise Refused("Missing criteria: %s" % ", ".join(str(k) for k in missing))
    unplanned = [f["id"] for f in planning_findings(record) if not covers_finding(plan_text, f["id"], f["text"])]
    if unplanned:
        raise Refused("Missing findings: %s" % ", ".join(unplanned))
    scope_paths(plan_text)




def command_check(arguments):
    number, root, title, body = issue_context(arguments, 2)
    plan_text = read_plan(arguments[1])
    record = load_valid_record(record_path(root, number, title, body), number, issue_slug(number, title, body))
    check_plan(number, plan_text, body, record)
    print("plan covers every acceptance criterion of issue %d" % number)


PROMPT = """You review a software engineer's plan before any code is written. Below are the acceptance criteria of
issue #%(number)d, verbatim, and then the plan. Does this plan satisfy exactly the written requirements?
Approve when every criterion has concrete, testable steps and each step is necessary to deliver a criterion or
pass a mandatory delivery gate. For a missing outcome, quote the written criterion and identify the expected
result the proposed steps cannot deliver. For an independent deliverable already in the plan, quote the exact
step to remove. Apply these same rules on every revision, including after a fresh session starts.

Incidental suggestions absent from the plan have no effect on the verdict. The architect owns separate backlog
filing. Approval never depends on creating an issue, scheduling debt or implementing an incidental suggestion.
When a genuine gap accompanies a suggestion, request only the correction required by the written criterion.
%(contents)s
Answer with a first line of exactly `VERDICT: APPROVED` or `VERDICT: REJECTED`, then your reasons.

## Acceptance criteria

%(criteria)s

## Plan

%(plan)s
"""


def utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_record(path):
    """The stored record, or None when there is no file; a file that doesn't hold a JSON object is refused."""
    if not os.path.lexists(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            record = json.load(f)
    except (OSError, ValueError, RecursionError) as error:
        raise Refused("plan-review: can't read the record %s: %s" % (path, error))
    if not isinstance(record, dict):
        raise Refused("plan-review: the record %s is malformed: not the expected shape" % path)
    return record


def write_record(path, record):
    """The one place the record is written: whole, through a temporary file in the same folder and os.replace."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".plan-", suffix=".tmp")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as f:
            json.dump(record, f, indent=2, ensure_ascii=False)
            f.write("\n")
        os.replace(temporary, path)
    except BaseException:
        if os.path.exists(temporary):
            os.unlink(temporary)
        raise




class CodexUnavailable(Exception):
    """Codex gave no usable verdict; the message is the reason."""


def parse_verdict(text):
    """`approved` or `rejected` from the first non-blank line, which must be exactly `VERDICT: APPROVED` or
    `VERDICT: REJECTED` (blank lines skipped, trailing whitespace trimmed, case-sensitive); CodexUnavailable for
    anything else. Later lines are the reasons only. An initial Unicode BOM is accepted."""
    first = next((line.rstrip() for line in text.removeprefix("\ufeff").splitlines() if line.strip()), None)
    if first not in VERDICTS:
        raise CodexUnavailable("no valid verdict line: the first line isn't `VERDICT: APPROVED` or "
                               "`VERDICT: REJECTED`")
    return VERDICTS[first]


def parse_conformance(text):
    """`conforms` or `deviates` from the first non-blank line, which must be exactly `CONFORMANCE: CONFORMS` or
    `CONFORMANCE: DEVIATES`, as parse_verdict reads its line; CodexUnavailable for anything else."""
    first = next((line.rstrip() for line in text.removeprefix("\ufeff").splitlines() if line.strip()), None)
    if first not in CONFORMANCE:
        raise CodexUnavailable("no valid conformance line: the first line isn't `CONFORMANCE: CONFORMS` or "
                               "`CONFORMANCE: DEVIATES`")
    return CONFORMANCE[first]




def build_prompt(number, criteria, plan_text, contents=""):
    """The text Codex is asked to review: the issue's criteria, verbatim and numbered, then the plan. `contents` is the
    Plan contents check the process adds for a plan whose draft turn was told its headings (runtime/review_contents.py)."""
    return PROMPT % {"number": number, "plan": plan_text, "contents": contents,
                     "criteria": "\n".join("%d. %s" % (k, text) for k, text in criteria)}




class Malformed(Exception):
    """A record that fails validation; the message is the problem."""


def validate_record(record, number, branch, path):
    """Refuse a record that fails validation: its issue and branch are the issue's, its versions are numbered 1..k in
    order, each version's sha256 matches its text, `approved` (when set) names a version whose last review is
    `approved` with the same at, reviewer and sha256, and its findings and conformance entries are well formed. This
    catches edited text, an approval without its approving review, and a branch or numbering mismatch. Each refusal
    names the record's `path`. It does not prove the script wrote the record: a record forged to be fully
    self-consistent passes, so that only the script writes the record is a workflow rule the agent follows."""
    try:
        check_identity(record, number, branch)
        check_versions(record)
        check_approval(record)
        check_findings(record)
        check_conformance(record)
    except Malformed as problem:
        raise Refused("plan-review: the record %s is malformed: %s" % (path, problem))
    except (KeyError, TypeError, AttributeError, IndexError, ValueError):
        raise Refused("plan-review: the record %s is malformed: not the expected shape" % path)


def check_identity(record, number, branch):
    """The record's issue and branch are the issue's."""
    if record["issue"] != number:
        raise Refused("plan-review: the record does not match: it is for issue %r, not issue %d"
                      % (record["issue"], number))
    if record["branch"] != branch:
        raise Refused("plan-review: the record does not match: its branch %r is not the issue's %r"
                      % (record["branch"], branch))


def check_versions(record):
    """The versions are numbered 1..k in order, each sha256 matches its text, each review has a known result."""
    for index, version in enumerate(record["versions"], 1):
        if version["version"] != index:
            raise Malformed("the versions are not numbered 1 to k in order (found %r at position %d)"
                            % (version["version"], index))
        if version["sha256"] != hashlib.sha256(version["text"].encode("utf-8")).hexdigest():
            raise Malformed("version %d's sha256 does not match its text" % index)
        for review in version["reviews"]:
            if review["result"] not in ("approved", "rejected", "unavailable"):
                raise Malformed("version %d has a review with result %r" % (index, review["result"]))


def check_approval(record):
    """`approved`, when set, names a version whose last review is `approved` with the same at, reviewer and sha256."""
    approved = record["approved"]
    if approved is None:
        return
    if not 1 <= approved["version"] <= len(record["versions"]):
        raise Malformed("approved names version %r, which is not in the record" % approved["version"])
    version = record["versions"][approved["version"] - 1]
    review = version["reviews"][-1]
    if review["result"] != "approved":
        raise Malformed("approved names version %r, whose last review is not an approved review"
                        % approved["version"])
    for key, expected in (("sha256", version["sha256"]), ("at", review["at"]), ("reviewer", review["reviewer"])):
        if approved[key] != expected:
            raise Malformed("approved.%s differs from the approving review's" % key)


def is_text(value):
    return isinstance(value, str) and value != ""


def is_count(value, most):
    return type(value) is int and 0 <= value <= most


def entries_of(record, key, label, rules):
    """The record's list `key` (absent reads as empty), each entry an object that passes every predicate of `rules`
    ({name: predicate}); a Malformed naming the first entry and field that fails."""
    entries = record.get(key, [])
    if not isinstance(entries, list):
        raise Malformed("%s is not a list" % key)
    for index, entry in enumerate(entries, 1):
        if not isinstance(entry, dict):
            raise Malformed("%s entry %d is not an object" % (label, index))
        for name, valid in rules.items():
            if not valid(entry.get(name)):
                raise Malformed("%s entry %d has no valid %s" % (label, index, name))
    return entries


def check_findings(record):
    """Each finding has a well-formed, unique id, a known kind, its text, a time and the number of a version the record
    holds."""
    rules = {"id": lambda v: isinstance(v, str) and FINDING_ID.fullmatch(v) is not None,
             "kind": lambda v: isinstance(v, str) and v in FINDING_KINDS, "text": is_text, "at": is_text,
             "afterVersion": lambda v: is_count(v, len(record["versions"]))}
    seen = set()
    for entry in entries_of(record, "findings", "findings", rules):
        if entry["id"] in seen:
            raise Malformed("findings id %s is repeated" % entry["id"])
        seen.add(entry["id"])


def check_conformance(record):
    """Each conformance entry names a diff hash, an approved version the record holds, a result, a reviewer and its
    version, a time, and the answer's text or, for `unavailable`, a reason."""
    versions = len(record["versions"])
    rules = {"diffSha256": lambda v: isinstance(v, str) and SHA256.fullmatch(v) is not None,
             "approvedVersion": lambda v: is_count(v, versions) and v >= 1,
             "result": lambda v: isinstance(v, str) and v in ("conforms", "deviates", "unavailable"),
             "reviewer": is_text, "reviewerVersion": is_text, "at": is_text}
    for index, entry in enumerate(entries_of(record, "conformance", "conformance", rules), 1):
        field = "reason" if entry["result"] == "unavailable" else "text"
        if not is_text(entry.get(field)):
            raise Malformed("conformance entry %d has no valid %s" % (index, field))


def latest_review(record):
    """(the latest version, its last review, that review's result) of a record, each None when absent; a record of
    None has none."""
    latest = record["versions"][-1] if record and record["versions"] else None
    review = latest["reviews"][-1] if latest and latest["reviews"] else None
    return latest, review, review["result"] if review else None


def load_valid_record(path, number, branch):
    """The record at `path`, validated against the issue; None when there is no file."""
    record = load_record(path)
    if record is not None:
        validate_record(record, number, branch, path)
    return record


def require_record(root, number, title, body):
    """(path, record) of the issue's validated record; refused when there is none."""
    path = record_path(root, number, title, body)
    record = load_valid_record(path, number, issue_slug(number, title, body))
    if record is None:
        raise Refused("plan-review: no record at %s" % path)
    return path, record


def store_approval(record):
    """Write `approved` from the latest version's approving review; refused unless that review is `approved`."""
    latest, review, last = latest_review(record)
    if last != "approved":
        raise Refused("plan-review: the latest version has no approved review to store")
    record["approved"] = {"version": latest["version"], "sha256": latest["sha256"], "at": review["at"],
                          "reviewer": review["reviewer"], "reviewerVersion": review["reviewerVersion"]}


def new_record(number, branch, criteria):
    return {"schema": SCHEMA, "issue": number, "branch": branch,
            "criteria": [{"number": k, "text": text} for k, text in criteria], "versions": [], "approved": None}


def new_version(record, plan_text):
    version = {"version": len(record["versions"]) + 1, "submittedAt": utc_now(),
               "sha256": hashlib.sha256(plan_text.encode("utf-8")).hexdigest(), "text": plan_text, "reviews": []}
    record["versions"].append(version)
    return version


def split_timeout(arguments, count):
    """Split `<count arguments> [--timeout S]` into (the `count` arguments, seconds)."""
    rest = list(arguments)
    seconds = DEFAULT_TIMEOUT
    if "--timeout" in rest:
        at = rest.index("--timeout")
        try:
            seconds = float(rest[at + 1])
            if not (math.isfinite(seconds) and 0 < seconds <= MAX_TIMEOUT):
                raise ValueError(rest[at + 1])
        except (IndexError, ValueError):
            raise Refused("plan-review: --timeout needs a positive number of seconds, at most %d\n%s"
                          % (MAX_TIMEOUT, USAGE), 1)
        del rest[at:at + 2]
    if len(rest) != count:
        raise Refused(USAGE, 1)
    return rest, seconds


def parse_timeout(arguments):
    """Split `<n> <plan.md> [--timeout S]` into (number, plan path, seconds)."""
    rest, seconds = split_timeout(arguments, 2)
    return issue_number(rest[0]), rest[1], seconds


def refuse_unless_rejected(last):
    """revise needs the latest version's last review to be `rejected`."""
    if last != "rejected":
        raise Refused("plan-review: revise needs the latest version to be rejected, and it is %s" % (last or "absent"))


def refuse_unchanged(latest, plan_text):
    """A revised plan must differ from the version it revises."""
    if plan_text == latest["text"]:
        raise Refused("plan-review: the revised plan must differ from the rejected version")


def refuse_decided(latest, last, plan_text):
    """submit is refused once the latest version was rejected (use revise), and when the latest version is approved
    and the plan is the same text; a changed plan after an approval is the next version."""
    if last == "rejected":
        raise Refused("plan-review: the latest version was rejected; use revise")
    if last == "approved" and plan_text == latest["text"]:
        raise Refused("plan-review: the latest version is approved; nothing to submit")


def pick_version(record, latest, last, plan_text):
    """The version a new review goes to: the latest again when Codex was unavailable for this same text, else a new
    version of the plan."""
    if last == "unavailable" and plan_text == latest["text"]:
        return latest
    return new_version(record, plan_text)


def record_review(path, record, version, review):
    """Add the review to its version, store the approval when it approved, and write the record."""
    version["reviews"].append(review)
    if review["result"] == "approved":
        store_approval(record)
    write_record(path, record)


def report_review(number, version, review, path):
    """Print the review's outcome as one JSON object; Codex unavailable is then exit 4."""
    print(json.dumps({"issue": number, "version": version["version"], "result": review["result"], "record": path}))
    if review["result"] == "unavailable":
        raise Refused("plan-review: Codex unavailable: %s" % review["reason"], 4)


def completed_revisions(record):
    """Count rejected versions in the current recovery sequence, including the initial rejection."""
    count = 0
    for version in reversed((record or {}).get("versions", [])):
        results = [review["result"] for review in version["reviews"] if review["result"] in COMPLETED]
        if not results:
            continue
        if results[-1] == "approved":
            break
        count += 1
    return count


def latest_completed(record):
    """(version, review) of the most recent `approved` or `rejected` review across the versions; (None, None) when
    there is none. A later version with only `unavailable` reviews doesn't change it."""
    for version in reversed((record or {}).get("versions", [])):
        for review in reversed(version["reviews"]):
            if review["result"] in COMPLETED:
                return version, review
    return None, None


def exhausted(record):
    """Whether the issue has REVISION_LIMIT revisions after rejection and its latest completed review is a rejection
    """
    _, review = latest_completed(record)
    return review is not None and review["result"] == "rejected" and completed_revisions(record) >= REVISION_LIMIT


def needs_review_status(root):
    """Resolve the board override against the installed review defaults."""
    try:
        with open(os.path.join(root, PROJECT_FILE), encoding="utf-8") as f:
            project = json.load(f)
        scripts = os.path.dirname(os.path.realpath(__file__))
        if os.path.isfile(os.path.join(scripts, "..", "config.json")):
            project = runpy.run_path(os.path.join(scripts, "train_project.py"))["effective_project"](project)
        status = project.get("review", {}).get("queue", {}).get("needsReviewStatus")
    except (OSError, ValueError, AttributeError):
        status = None
    return status if isinstance(status, str) and status else NEEDS_REVIEW


def status_command():
    """The command that sets an issue's Status: PLAN_REVIEW_SET_STATUS, else set-status.sh beside this file."""
    return os.environ.get("PLAN_REVIEW_SET_STATUS") or os.path.join(os.path.dirname(os.path.realpath(__file__)),
                                                                     "set-status.sh")


@contextlib.contextmanager
def issue_lock(root, number):
    """Hold an exclusive lock that every worktree of this clone shares, so its submit and revise attempts for the
    issue are admitted, reviewed, recorded and escalated one at a time."""
    common = run_tool(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=root).strip()
    with open(os.path.join(common, "plan-review-escalation-%d.lock" % number), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def authenticated_login():
    """The login gh is authenticated as."""
    login = run_tool(["gh", "api", "user", "--jq", ".login"]).strip()
    if not login:
        raise Refused("plan-review: gh returned no authenticated login", 3)
    return login


def marked_comments(slug, number, authors):
    """The issue's escalation comments by `login`, as {"id", "body", "user"}, every page read: those whose first line is
    exactly the marker, as escalation_text writes it. Another account's comment, or a reply quoting the marker, never
    counts, so it can't stand in for the escalation or be deleted."""
    out = run_tool(["gh", "api", "--paginate", "repos/%s/issues/%d/comments" % (slug, number), "--jq", ".[] | @json"])
    try:
        comments = [json.loads(line) for line in out.splitlines() if line.strip()]
        marker = ESCALATION_MARKER % number
        return [c for c in comments if isinstance(c["id"], int) and isinstance(c["body"], str)
                and c["body"].split("\n", 1)[0].rstrip("\r") == marker
                and str((c.get("user") or {}).get("login","")).casefold() in authors]
    except (ValueError, KeyError, TypeError, AttributeError):
        raise Refused("plan-review: gh returned an unexpected answer for issue %d's comments" % number, 3)


def delete_comment(slug, ident):
    """Delete comment `ident`; one already gone (HTTP 404) counts as deleted."""
    argv = ["gh", "api", "-X", "DELETE", "repos/%s/issues/comments/%d" % (slug, ident)]
    try:
        done = subprocess.run(argv, capture_output=True, encoding="utf-8", errors="replace")
    except OSError as error:
        raise Refused("plan-review: gh failed: %s" % error, 3)
    if done.returncode != 0 and "HTTP 404" not in done.stderr:
        raise Refused("plan-review: gh api -X DELETE failed: %s" % done.stderr.strip(), 3)


def escalation_text(number, count, version, review):
    """The escalation comment: the marker, the count and the latest unresolved feedback, quoted."""
    feedback = "\n".join("> " + line if line else ">" for line in review.get("text", "").strip().splitlines())
    return ("%s\nplan-review stopped automatic review of #%d: %d rejected plans since the last approval "
            "(limit %d). The Director adjudicates the written criterion before authorizing an exact correction.\n\nLatest unresolved feedback, "
            "on version %d:\n\n%s\n" % (ESCALATION_MARKER % number, number, count, REVISION_LIMIT, version["version"],
                                        feedback))


def escalation_order(comment):
    """Rank by reviewed version first; replace the retired five-revision notice on a tie."""
    match = re.search(r"^Latest unresolved feedback, on version ([0-9]+):$", comment["body"], re.MULTILINE)
    header = comment["body"].partition("\n\n")[0]
    return (int(match[1]) if match else 0, "rejection without an approval (limit 5)." not in header)


def escalate(root, number, record):
    """Leave exactly one escalation comment on the issue and set its Status for human review, then refuse with
    ESCALATED. The caller holds issue_lock. Only marked comments by the authenticated login
    count: every attempt keeps the newest version (lowest id on ties), so concurrent workers in any clone and a
    worker that stopped midway leave one; every attempt also sets the Status, completing one that failed before."""
    count = completed_revisions(record)
    version, review = latest_completed(record)
    slug = repository_slug(root)
    status = needs_review_status(root)
    login = authenticated_login()
    # Match the same registered main ref used by the project's gate. An edited worktree
    # configuration cannot grant an additional account permission to replace a comment.
    project=json.loads(run_tool(["git","--no-replace-objects","show",default_ref(root)+":"+PROJECT_FILE],cwd=root))
    names=project.get("review",{}).get("queue",{}).get("escalationAuthors",[login])
    if not isinstance(names,list) or not all(isinstance(name,str) and name.strip() for name in names):
        raise Refused("plan-review: invalid registered escalation authors")
    authors={name.casefold() for name in names}
    if login.casefold() not in authors:
        raise Refused("plan-review: authenticated account is not a registered escalation author")
    marked = marked_comments(slug, number, authors)
    if max(map(escalation_order, marked), default=(0, False)) < (version["version"], True):
        run_tool(["gh", "api", "-X", "POST", "repos/%s/issues/%d/comments" % (slug, number), "--input", "-"],
                 input=json.dumps({"body": escalation_text(number, count, version, review)}))
        marked = marked_comments(slug, number, authors)
    winner = max(marked, key=lambda c: (escalation_order(c), -c["id"]), default=None)
    for comment in marked:
        if comment == winner:
            continue
        delete_comment(slug, comment["id"])
    run_tool([status_command(), str(number), status], cwd=root)
    raise Refused("plan-review: #%d has %d rejected plans; escalated to the Director (Status %s)"
                  % (number, count, status), ESCALATED)


APPROVED_MOVES_FILE = ".process/project/approved-path-moves.json"  # unless project.json's review.approvedMovesFile names one
DISPOSITIONS_FILE = ".process/project/review-dispositions.json"  # unless project.json's review.dispositionsFile names one


def review_path(root, ref, key, default):
    """A repository path the project names in review.<key> of project.json at `ref`, else `default`. A value that is not a
    plain relative path inside the repository is refused."""
    if not git_output(root, "--no-replace-objects", "ls-tree", ref, "--", PROJECT_FILE):
        return default
    try:
        project = json.loads(git_output(root, "--no-replace-objects", "show", ref + ":" + PROJECT_FILE))
    except (ValueError, UnicodeError):
        return default
    review = project.get("review") if isinstance(project, dict) else None
    path = review.get(key, default) if isinstance(review, dict) else default
    parts = path.split("/") if isinstance(path, str) else []
    if not parts or path.startswith("/") or "\\" in path or any(part in ("", ".", "..", ".git") for part in parts):
        raise Refused("plan-review: review.%s must be a relative path inside the repository" % key)
    return path


def dispositions_file(root, ref):
    """The project's ruling file, a path inside the repository: review.dispositionsFile of project.json at `ref`, else
    DISPOSITIONS_FILE."""
    return review_path(root, ref, "dispositionsFile", DISPOSITIONS_FILE)


def review_dispositions(root):
    """Read the project ruling at the default-branch ref before contacting a reviewer."""
    ref = git_output(root, "--no-replace-objects", "rev-parse", "--verify",
                     default_ref(root)+"^{tree}").decode("ascii").strip()
    path = dispositions_file(root, ref)
    entry = git_output(root, "--no-replace-objects", "ls-tree", ref, "--", path)
    if not entry:
        return {}
    if not entry.startswith(b"100644 blob "):
        raise Refused("plan-review: recorded disposition must be a regular project file")
    try:
        rows = json.loads(git_output(root, "--no-replace-objects", "show", ref + ":" + path))
        if not isinstance(rows, dict) or any(not key.isdecimal() or type(v) is not int or v < 1
                                             for key, v in rows.items()):
            raise ValueError("invalid issue or version")
    except (ValueError, UnicodeError) as error:
        raise Refused("plan-review: cannot verify recorded disposition") from error
    return rows


def check_recorded_disposition(root, number):
    return review_dispositions(root).get(str(number))


def review_subject(root,number,operation,version,digest):
    return dict(issue=number,operation=operation,version=version,candidate=digest,
                head=git_output(root,"--no-replace-objects","rev-parse","HEAD^{commit}").decode().strip())


TOOL_FOLDERS=("/usr/local/bin","/opt/homebrew/bin","/home/linuxbrew/.linuxbrew/bin")  # package-manager folders, each used only when present


def protected_path():
    """The protected process's PATH: the system default, then each TOOL_FOLDERS entry that exists on this machine. Never the caller's PATH."""
    return os.pathsep.join([os.defpath,*(folder for folder in TOOL_FOLDERS if os.path.isdir(folder))])


def protected_process(arguments,**kwargs):
    home=pwd.getpwuid(os.getuid()).pw_dir
    program=os.path.join(home,".process/bin/process")
    env={"HOME":home,"PATH":protected_path()}
    if "SSH_AUTH_SOCK" in os.environ:
        env["SSH_AUTH_SOCK"]=os.environ["SSH_AUTH_SOCK"]
    return subprocess.run([sys.executable,"-IB",program,*arguments],env=env,capture_output=True,
                          timeout=kwargs.pop("timeout",60),**kwargs)


def isolated_review(root,subject,plan,timeout,parser):
    """A retry reads the same signed worker receipt until the caller's deadline."""
    end=time.monotonic()+timeout
    packet={"subject":subject,"plan":plan}
    while True:
        try:
            reply=protected_process(["native-review","--project",str(root)],input=json.dumps(packet),
                                    text=True,timeout=max(.1,end-time.monotonic()))
            if reply.returncode:
                raise Refused("plan-review: "+(reply.stderr.strip() or "broker refused the review"),5)
            result=json.loads(reply.stdout)
            if (result["subject"]!=subject or not SHA256.fullmatch(result["receipt"]) or
                    result["actor"]["harness"] not in ("claude","codex","copilot")):
                raise ValueError("invalid reviewer receipt")
            if result["state"]=="settled":
                if not result.get("text"):
                    raise Refused("plan-review: worker settled without a verdict",4)
                text=result["text"]
                return dict(result=parser(text),reviewer=result["actor"]["harness"],
                            reviewerVersion=result["actor"]["model"] or "unrecorded",
                            receipt=result["receipt"],at=utc_now(),text=text)
            packet={"subject":subject,"receipt":result["receipt"]}
            remaining=end-time.monotonic()
            if remaining<=0:
                raise Refused("plan-review: awaiting signed verdict on "+result["receipt"],4)
            time.sleep(min(2,remaining))
        except (OSError,subprocess.SubprocessError,KeyError,ValueError,CodexUnavailable) as error:
            raise Refused("plan-review: managed review unavailable: "+str(error),4)


def protected_review(root,subject,phase,used):
    if used>=5:
        return False
    try:
        reply=protected_process(["consume-review-permit","--project",str(root)],
                                input=json.dumps(dict(subject=subject,phase=phase,used=used)),text=True)
        if reply.returncode==0 and json.loads(reply.stdout).get("status")=={"inspect":"eligible","hook":"checked","launch":"spent","ordinary":"charged"}[phase]:
            return True
    except (OSError,subprocess.SubprocessError,ValueError,AttributeError):
        # Record the refused permit below when the protected service cannot confirm it.
        pass
    print(json.dumps(dict(subject=subject,observedNativeTurns=used)),file=sys.stderr)
    return False


def review_count(record,operation):
    if operation=="conform":
        return len((record or {}).get("conformance",[]))
    return sum(len(version["reviews"]) for version in (record or {}).get("versions",[]))


def hook_admission(event):
    """Check one Claude Bash event using the same version and bytes as the native reviewer."""
    command=event.get("tool_input",{}).get("command","")
    match=re.search(r"(?<![\w-])plan[-_]review(?:\.py)?[\"']?\s+[\"']?(submit|revise|conform)\b",command)
    asking="director-ask" in command
    if not match and not asking:
        return
    os.chdir(event.get("cwd","."))
    root=repository_root()
    rulings=review_dispositions(root)
    if asking and any(re.search(r"(?<!\d)"+n+r"(?!\d)",command) or os.path.basename(root).startswith(n+"-") for n in rulings):
        raise Refused("Apply the recorded project disposition.")
    if not match:
        return
    operation=match[1]
    shell=shlex.shlex(command,posix=True,punctuation_chars=True)
    shell.whitespace_split=True
    tokens=list(shell)
    entry=next((i for i,t in enumerate(tokens[:-1]) if os.path.basename(t) in
                {"plan-review","plan_review","plan_review.py","plan-review.py"} and tokens[i+1]==operation),None)
    if entry is None:
        return
    end=next((i for i in range(entry+2,len(tokens)) if tokens[i] in (";","&&","||","|","&")),len(tokens))
    args,_=split_timeout(tokens[entry+2:end],1 if operation=="conform" else 2)
    number=issue_number(args[0])
    title,body=fetch_issue(root,number)
    path=record_path(root,number,title,body)
    record=load_valid_record(path,number,issue_slug(number,title,body))
    disposition=rulings.get(str(number))
    used=review_count(record,operation)
    if used>=5:
        raise Refused("native review stage limit reached")
    if operation=="conform":
        version=((record or {}).get("approved") or {}).get("version")
        if not disposition and not conformance_stopped(record or {},version):
            return
        if not version or (disposition and version!=disposition):
            raise Refused("review exception needs the current approved version")
        digest=task_diff(root,record_relative(root,path)).digest
    else:
        if not disposition and not exhausted(record):
            return
        version=len((record or {}).get("versions",[]))
        digest=hashlib.sha256(read_plan(args[1]).encode()).hexdigest()
    subject=review_subject(root,number,operation,version,digest)
    if end<len(tokens) or any(t in (";","&&","||","|","&") for t in tokens[:entry]):
        raise Refused("a native review exception requires one standalone command")
    if not protected_review(root,subject,"hook",used):
        raise Refused("a protected Director decision is required for the exact native review")


def review_plan(arguments, revising):
    """submit (revising False) and revise (True): check the plan, add its version, ask Codex and record the review."""
    number, plan_path, timeout = parse_timeout(arguments)
    root = repository_root()
    title, body = fetch_issue(root, number)
    plan_text = read_plan(plan_path)
    criteria = parse_criteria(number, body)
    path = record_path(root, number, title, body)
    branch = issue_slug(number, title, body)
    with issue_lock(root, number):  # admission, the review and the record write, one attempt at a time
        disposition=check_recorded_disposition(root, number)
        admit_and_review(root, number, revising, plan_text, body, criteria, path, branch, timeout,disposition)


def admit_and_review(root, number, revising, plan_text, body, criteria, path, branch, timeout,disposition=None):
    """Under issue_lock, admit one eligible review and persist its verdict before releasing the lock."""
    record = load_valid_record(path, number, branch)
    operation="revise" if revising else "submit"
    used=review_count(record,operation)
    if record and record.get("approved"):
        approval=record["approved"]
        if approval["version"]!=len(record["versions"]):
            raise Refused("plan-review: a successor already follows the prior approval. "
                          "Delivery requires a recorded Director recovery decision.",5)
        raise Refused("plan-review: correct the observed failure within the approved scope. "
                      "A change to accepted scope needs a recorded Director decision before a successor.",5)
    if disposition or exhausted(record):
        version=len((record or {}).get("versions",[]))
        subject=review_subject(root,number,operation,version,hashlib.sha256(plan_text.encode()).hexdigest())
        if not protected_review(root,subject,"inspect",used):
            if disposition:
                raise Refused(f"plan-review: #{number} has a recorded disposition at version {disposition}.",5)
            escalate(root,number,record)
    if used>=5:
        raise Refused("plan-review: stage limit reached",5)
    check_plan(number, plan_text, body, record)
    latest, _, last = latest_review(record)
    if revising:
        refuse_unless_rejected(last)
        refuse_unchanged(latest, plan_text)
    else:
        refuse_decided(latest, last, plan_text)
    if record is None:
        record = new_record(number, branch, criteria)
    subject=review_subject(root,number,operation,len(record["versions"]),hashlib.sha256(plan_text.encode()).hexdigest())
    version = pick_version(record, latest, last, plan_text)
    review=isolated_review(root,subject,plan_text,timeout,parse_verdict)
    record_review(path, record, version, review)
    report_review(number, version, review, path)
    if exhausted(record):
        escalate(root, number, record)


def command_submit(arguments):
    review_plan(arguments, False)


def command_revise(arguments):
    review_plan(arguments, True)


def command_store(arguments):
    number, root, title, body = issue_context(arguments, 1)
    with issue_lock(root, number):
        path, record = require_record(root, number, title, body)
        store_approval(record)
        write_record(path, record)
    print(json.dumps({"issue": number, "version": record["approved"]["version"], "record": path}))


def missing_step(number, step):
    return Refused("plan-review: no approved plan for issue %d: missing step: %s" % (number, step))


def git_output(root, *args):
    """The stdout bytes of `git <args>` in `root`; a git that can't run or exits nonzero is exit code 3."""
    try:
        done = subprocess.run(["git", *args], cwd=root, capture_output=True)
    except OSError as error:
        raise Refused("plan-review: git failed: %s" % error, 3)
    if done.returncode != 0:
        raise Refused("plan-review: git %s failed: %s" % (" ".join(args[:2]), done.stderr.decode("utf-8", "replace")
                                                          .strip()), 3)
    return done.stdout


def require_branch(root, record):
    """The checked-out branch is the record's; another branch, a base branch or a detached head is not."""
    current = git_output(root, "branch", "--show-current").decode("utf-8", "replace").strip()
    if current != record["branch"]:
        raise Refused("plan-review: the record does not match: its branch %s is not the current branch %s"
                      % (record["branch"], current or "a detached HEAD"))


def require_approved(number, record):
    """The latest version is the approved one: refused naming the missing step (submit, or Codex approval) otherwise."""
    latest, _, last = latest_review(record)
    if latest is None:
        raise missing_step(number, "submit (the record has no version)")
    approved = record["approved"]
    k = latest["version"]
    if approved is None:
        if last == "rejected":
            raise missing_step(number, "Codex approval (version %d was rejected; revise the plan)" % k)
        if last == "approved":
            raise missing_step(number, "Codex approval (run plan-review store)")
        raise missing_step(number, "submit (Codex has not reviewed version %d)" % k)
    if approved["version"] != k:
        raise missing_step(number, "recorded Director recovery decision (version %d changed the plan after version %d was approved)"
                           % (k, approved["version"]))


def require_findings(number, record):
    """The approved version is newer than each finding and holds a `## Finding <id>` section for it."""
    version = record["approved"]["version"]
    text = record["versions"][version - 1]["text"]
    for finding in planning_findings(record):
        head = "plan the %s finding %s and get Codex approval" % (finding["kind"], finding["id"])
        if version <= finding["afterVersion"]:
            raise missing_step(number, "%s (approved version %d predates it)" % (head, version))
        if not covers_finding(text, finding["id"], finding["text"]):
            raise missing_step(number, "%s (approved version %d has no ## Finding %s section)"
                               % (head, version, finding["id"]))


def require_current_approval(root,number,record,body,*,recovery=None):
    approved=record.get("approved")
    if not approved or approved["version"]==len(record["versions"]):
        require_approved(number,record)
        return
    scope={key:record[key] for key in ("issue","branch","criteria","versions","approved")}
    digest=hashlib.sha256(json.dumps(scope,sort_keys=True,separators=(",",":"),ensure_ascii=False,
                                     allow_nan=False).encode()).hexdigest()
    try:
        if recovery is None:
            result=protected_process(["plan-recovery","--project",str(root),"--issue",str(number),"--history",digest],
                                     stdin=subprocess.DEVNULL,check=True)
            row=json.loads(result.stdout)
        else:
            row=recovery.get(digest,{})
        if (row.get("history")==digest and row.get("issue")==number and row.get("retain")==approved["sha256"]
                and row.get("criteria")==[text for _,text in parse_criteria(number,body)]):
            return
    except (OSError,subprocess.SubprocessError,ValueError,AttributeError):
        # An unavailable recovery record leaves the original approval requirement in force.
        pass
    require_approved(number,record)


class Diff:
    """The task's diff: everything that differs from the merge base of HEAD and origin/main, the plan record
    excepted: the patch (committed and uncommitted tracked changes; only a byte-identical move of a plan record into
    the plan-record folder is shown as a rename, every other change with its full content), the untracked files with
    their bytes, every changed path (both sides of each change), and the sha256 of all of it."""

    def __init__(self, patch, untracked, paths):
        self.patch, self.untracked, self.paths = patch, untracked, paths
        # One representation: the text Codex is shown is the text the hash covers. A byte that isn't UTF-8 shows as a
        # backslash escape, so it still changes the text and so the hash.
        parts = [patch.decode("utf-8", "backslashreplace")]
        for name, data in untracked:
            parts.append("--- untracked file %s\n%s" % (name, data.decode("utf-8", "backslashreplace")))
        self.shown = "\n".join(parts)
        self.digest = hashlib.sha256(self.shown.encode("utf-8")).hexdigest()

    def empty(self):
        return not self.patch and not self.untracked

    def text(self):
        """The diff as the prompt shows it, and as diffSha256 covers it: the patch, then each untracked file."""
        return self.shown


def untracked_bytes(root, name):
    """The bytes of an untracked file (a link's target, for a link)."""
    path = os.path.join(root, name)
    try:
        if os.path.islink(path):
            return os.fsencode(os.readlink(path))
        with open(path, "rb") as f:
            return f.read()
    except OSError as error:
        raise Refused("plan-review: can't read the untracked file %s: %s" % (name, error), 3)


def plan_record_moves(root, base, spec):
    """The (old, new) paths of each verified plan-record move in the diff from `base`: a byte-identical regular file
    (mode 100644) renamed from .process/plans/<name>.json to PLANS/<name>.json with the same <name>."""
    fields = git_output(root, "diff", "--raw", "-z", "--find-renames=100%", base, *spec).split(b"\0")
    moves, k = [], 0
    while k < len(fields) and fields[k]:
        meta = fields[k].decode("utf-8", "replace").split()
        if meta[4] == "R100":
            old, new = os.fsdecode(fields[k + 1]), os.fsdecode(fields[k + 2])
            name = new[len(PLANS) + 1:]
            if (meta[0], meta[1]) == (":100644", "100644") and new == PLANS + "/" + name and "/" not in name \
                    and name.endswith(".json") and old == ".process/plans/" + name:
                moves.append((old, new))
            k += 3
        else:
            k += 2
    return moves


def task_diff(root, record_file):
    """The Diff of the work in `root`, leaving out the plan record `record_file` (relative to `root`)."""
    base = git_output(root, "merge-base", "HEAD", default_ref(root)).decode("utf-8", "replace").strip()
    record_dir, record_name = os.path.split(record_file)
    excluded = {record_file}
    if record_dir in (PLANS, ".process/plans") and record_name.endswith(".json"):
        excluded.update(folder + "/" + record_name for folder in (PLANS, ".process/plans"))
    spec = ("--", ".", *(":(exclude,literal)" + path for path in sorted(excluded)))
    moved = [path for pair in plan_record_moves(root, base, spec) for path in pair]
    patch = git_output(root, "diff", "--binary", "--find-renames=100%", base, "--",
                       *(":(literal)%s" % path for path in moved)) if moved else b""
    patch += git_output(root, "diff", "--binary", "--no-renames", base, *spec,
                        *(":(exclude,literal)%s" % path for path in moved))
    changed = git_output(root, "diff", "--name-only", "--no-renames", "-z", base, *spec)
    others = git_output(root, "ls-files", "--others", "--exclude-standard", "-z")
    names = sorted(os.fsdecode(name) for name in others.split(b"\0") if name)
    untracked = [(name, untracked_bytes(root, name)) for name in names if name not in excluded]
    paths = {os.fsdecode(name) for name in changed.split(b"\0") if name} | {name for name, _ in untracked}
    return Diff(patch, untracked, paths)


def record_relative(root, path):
    return os.path.relpath(path, root).replace(os.sep, "/")


def relocated_scope(root, allowed):
    """Use the reviewed base tree to project exact approved files through completed moves."""
    project_paths={path for path in allowed if path.startswith(".process/")}
    if not project_paths:
        return allowed
    base=git_output(root,"merge-base","HEAD",default_ref(root)).decode().strip()
    manifests={review_path(root,base,"approvedMovesFile",APPROVED_MOVES_FILE)}
    def tracked(paths):
        rows=git_output(root,"--no-replace-objects","ls-tree","-z",base,"--",
                        *[":(literal)"+path for path in sorted(paths)])
        return {os.fsdecode(path):meta.split()[0] for row in rows.split(b"\0") if row
                for meta,path in [row.split(b"\t",1)]}
    present=tracked(project_paths|manifests)
    missing=project_paths-present.keys()
    candidates=manifests & present.keys()
    if not missing or not candidates:
        return allowed
    if len(candidates)!=1:
        raise Refused("plan-review: ambiguous approved path move inventory")
    manifest=candidates.pop()
    if present[manifest]!=b"100644":
        raise Refused("plan-review: invalid approved path move inventory")
    try:
        table=json.loads(git_output(root,"--no-replace-objects","show",base+":"+manifest))["moves"]
        proposed={old:table[old] for old in missing if old in table}
        if any(not isinstance(path,str) or scope_path_problem(path) for path in proposed.values()):
            raise ValueError("malformed destination")
        if any(list(table.values()).count(destination)!=1 for destination in proposed.values()):
            raise Refused("plan-review: ambiguous approved path destination")
    except (ValueError,KeyError,TypeError) as error:
        raise Refused("plan-review: invalid approved path move inventory") from error
    if not proposed:
        return allowed
    located=tracked(set(proposed.values()))
    moved={old:new for old,new in proposed.items() if located.get(new) in {b"100644",b"100755"}}
    return (allowed-moved.keys())|set(moved.values())


def scope_outside(record, diff, root=None, carried=False):
    """(version, the changed paths outside the approved version's scope). `carried` is given only by the start gate,
    whose record the process has just written."""
    version = record["approved"]["version"]
    allowed = set(scope_paths(record["versions"][version - 1]["text"]))
    # Files that approved turns of this Task changed beyond an earlier plan are on the branch, and they are no new work
    # of this version. The process writes that list from its journal each time it prepares a start and removes any
    # other, so a list a worker put in the record on its branch is never read: no other gate looks at it.
    listed = (record.get("carriedScope") or {}).get("files") if carried else None
    if isinstance(listed, list):
        allowed |= {name for name in listed if isinstance(name, str)}
    if root is not None:
        allowed=relocated_scope(root,allowed)
    return version, sorted(diff.paths - allowed)


def require_scope(record, diff, root=None, carried=False):
    """Every changed path is a scope path of the approved version, compared as a whole string. At a start the process
    marks (`resumedStart`) work that already existed under the plan this one succeeded: what lies outside the new
    scope is the correction its developer owes, returned for the dispatch to name and judged on the head handed back."""
    version, outside = scope_outside(record, diff, root, carried)
    if carried and record.get("resumedStart"):
        return outside
    if outside:
        raise Refused("plan-review: the diff adds work outside the approved plan (version %d): %s (not in scope)"
                      % (version, ", ".join(outside)))
    return []


def deviations(text):
    """The non-blank lines after the conformance line of Codex's answer, stripped; one line saying so when it gave
    none."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[1:] or ["no reason given"]


def require_conformance(number, record, diff):
    """The last conformance entry for exactly this diff and the approved version is `conforms`."""
    version = record["approved"]["version"]
    entries = [entry for entry in record.get("conformance", [])
               if entry["diffSha256"] == diff.digest and entry["approvedVersion"] == version]
    if not entries:
        raise Refused("plan-review: missing step: Codex conformance review of the diff (run plan-review conform %d)"
                      % number)
    last = entries[-1]
    if last["result"] == "deviates":
        raise Refused("plan-review: the diff deviates from the approved plan (version %d): %s"
                      % (version, deviations(last["text"])[0]))
    if last["result"] == "unavailable":
        raise Refused("plan-review: missing step: Codex conformance review (Codex was unavailable)")


def approved_record(root, number, title, body):
    """(path, record) of the issue's validated record once it is approved for the checked-out branch: its latest version
    approved and no finding unplanned; refused naming the missing step otherwise."""
    path = record_path(root, number, title, body)
    record = load_valid_record(path, number, issue_slug(number, title, body))
    if record is None:
        raise missing_step(number, "craft a plan and submit it (no record at %s)" % path)
    require_branch(root, record)
    require_current_approval(root,number,record,body)
    require_findings(number, record)
    return path, record


def command_gate(arguments):
    for_start = arguments[-1:] == ["--for-start"]
    if for_start:
        arguments = arguments[:-1]
    number, root, title, body = issue_context(arguments, 1)
    path, record = approved_record(root, number, title, body)
    diff = task_diff(root, record_relative(root, path))
    owed = []
    if not diff.empty():
        owed = require_scope(record, diff, root, carried=for_start)
        if not for_start:
            # Work that is already on the branch when a later plan starts was judged under the plan it was written
            # to. Its conformance to this plan is the review of the head this start leads to, not a condition of it.
            require_conformance(number, record, diff)
    receipt = {"issue": number, "version": record["approved"]["version"], "result": "approved"}
    if for_start:
        receipt["criteria"] = record["criteria"]
        if owed:
            receipt["remove"] = owed
    print(json.dumps(receipt))


CONFORM_PROMPT = """Decide whether the submitted work satisfies exactly the written task criteria within the approved
scope. For a deviation, cite the written criterion, its expected result, and the conflicting observation or missing
evidence. For extra work already in the diff, name the independent change to remove. Necessary implementation details
are in scope. Incidental suggestions never affect the verdict. Do not request another plan.

Answer with a first line of exactly `CONFORMANCE: CONFORMS` or `CONFORMANCE: DEVIATES`, then, for a deviation, each
deviating change on a line of its own.

## Written task criteria

%(criteria)s

## Approved plan (version %(version)d)

%(plan)s

## Diff

%(diff)s
"""


def command_conform(arguments):
    rest, timeout = split_timeout(arguments, 1)
    number = issue_number(rest[0])
    root = repository_root()
    title, body = fetch_issue(root, number)
    with issue_lock(root, number):
        disposition=check_recorded_disposition(root, number)
        review_current_diff(root, number, title, body, timeout,disposition)


def conformance_stopped(record,version):
    deviations=0
    for prior in reversed(record.get("conformance", [])):
        if prior["approvedVersion"] != version:
            continue
        if prior["result"] == "conforms":
            break
        if prior["result"] == "deviates":
            deviations+=1
    return deviations>=2


def review_current_diff(root, number, title, body, timeout, disposition=None):
    path, record = approved_record(root, number, title, body)
    diff = task_diff(root, record_relative(root, path))
    version = record["approved"]["version"]
    used=review_count(record,"conform")
    subject=review_subject(root,number,"conform",version,diff.digest)
    if disposition and (disposition!=version or not protected_review(root,subject,"inspect",used)):
        raise Refused(f"plan-review: #{number} has a recorded disposition at version {disposition}.",5)
    if diff.empty():
        print(json.dumps({"issue": number, "approvedVersion": version, "result": "none", "record": path}))
        return
    require_scope(record, diff, root)
    entry = next((item for item in reversed(record.get("conformance", []))
                  if item["approvedVersion"] == version and item["diffSha256"] == diff.digest), None)
    if entry is None or entry["result"] == "unavailable":
        if used>=5:
            raise Refused("plan-review: conformance stage limit reached",5)
        plan=record["versions"][version-1]["text"]
        review=isolated_review(root,subject,plan,timeout,parse_conformance)
        entry={"diffSha256":diff.digest,"approvedVersion":version,**review}
        record.setdefault("conformance", []).append(entry)
        write_record(path, record)
    result = entry["result"]
    print(json.dumps({"issue": number, "approvedVersion": version, "result": result, "record": path}))
    if result == "unavailable":
        raise Refused("plan-review: Codex unavailable: %s" % entry["reason"], 4)
    if result == "deviates":
        raise Refused("plan-review: the diff deviates from the approved plan (version %d):\n%s"
                      % (version, "\n".join(deviations(entry["text"]))))


def command_finding(arguments):
    if len(arguments) != 4:
        raise Refused(USAGE, 1)
    kind, ident = arguments[1], arguments[2]
    if kind not in FINDING_KINDS:
        raise Refused("plan-review: %r is not a finding kind (%s)" % (kind, ", ".join(FINDING_KINDS)))
    if not FINDING_ID.fullmatch(ident):
        raise Refused("plan-review: %r is not a finding id (a letter or digit, then up to 39 more of letters, digits "
                      "and hyphens)" % ident)
    number, root, title, body = issue_context(arguments[:1], 1)
    text = read_text(arguments[3], "finding")
    if not text.strip():
        raise Refused("plan-review: the finding %s is empty" % arguments[3])
    with issue_lock(root, number):
        path, record = require_record(root, number, title, body)
        if any(finding["id"] == ident for finding in findings_of(record)):
            raise Refused("plan-review: finding %s is already recorded" % ident)
        record.setdefault("findings", []).append({"id": ident, "kind": kind, "text": text, "at": utc_now(),
                                                  "afterVersion": len(record["versions"])})
        write_record(path, record)
    print(json.dumps({"issue": number, "finding": ident, "kind": kind, "afterVersion": len(record["versions"]),
                      "record": path}))


COMMANDS = {"path": command_path, "check": command_check, "submit": command_submit, "revise": command_revise,
            "store": command_store, "gate": command_gate, "conform": command_conform, "finding": command_finding}


def main(argv):
    if not argv or argv[0] not in COMMANDS:
        sys.stderr.write(USAGE + "\n")
        return 1
    try:
        COMMANDS[argv[0]](argv[1:])
    except Refused as refusal:
        sys.stderr.write(str(refusal) + "\n")
        return refusal.code
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
