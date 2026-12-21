"""Promote a green merge train: check it, merge it, confirm the default branch holds every head and set each closing
issue to the merged status. Run through the extensionless wrapper `train-promote`, which is `exec python3 -I -B` on this
file. This docstring is the script's only definition: usage, inputs, every output line, every check, the gh call bound
and the exit codes.

Usage: train-promote <train pr> [--json]
       train-promote <train pr> --reconcile-only [--json]
       train-promote <train pr> --verified-body=<sha256> [--json]

Verified-body promotion preserves the independently reviewed description. Its title must already
match the record. After marking the PR ready, the writer rereads the head, base, title and description
before requesting the merge at the exact commit.

Reconciliation requires an already merged train PR. It verifies the included heads against the default branch,
finishes outstanding status and dependency updates, and emits their receipts in verified_tasks.

The train PR carries the train record (train-record.py: a hidden block in its description; the schema is
train-record.schema.json). The run runs git in the current folder, which must be a clone of the repository whose
`origin` is the repository's remote.

Inputs, all from ../project.json beside this folder (nothing project-specific is written in this script, and no field or
option ID is written anywhere: the project's ID, the Status field's ID and each option's ID are looked up by name in the
run's one batched read): repository.slug and repository.defaultBranch; tracker.owner, tracker.number, tracker.statusField
and tracker.doneStatus; baselineCompare.bugLabel (the label of a Bug); train.branchPrefix; and this task's keys
train.readyStatus (the Status a closing issue holds when the train is ready to merge), train.mergedStatus (the Status
set after the merge; it is never tracker.doneStatus) and train.mergeMethod (merge, squash or rebase: the repository's
merge method, passed to gh pr merge as --merge, --squash or --rebase). The script runs no matrix, so it uses no pool
environment. Opt-in: before it reads its arguments, the first of train, train.branchPrefix, train.readyStatus,
train.mergedStatus and train.mergeMethod that project.json lacks prints `train-promote: project.json has no <key>;
train-promote is off.` and exits 0 (no gh or git call). A key that is present and of the wrong shape, a missing key of the
other values above, or a project.json that can't be read is exit 1.

Steps, in order. Each gh read is one aliased GraphQL query.
1. Read A: the train PR (state, merged, mergeCommit, isDraft, title, body, base branch, head branch and head commit).
   A base branch that isn't repository.defaultBranch is exit 2 at once, before the record is read, so nothing is
   edited, readied or merged, and a train PR merged into another branch is reported, never verified. Its record is
   read with train_record_block's pattern and checked with train-record.py's own checker. No record is exit 2; a block
   that isn't JSON or isn't valid by the schema, or two blocks, is exit 3. A head branch or a record `train` not under
   train.branchPrefix is exit 2.
2. Read B: each included PR's state and closing issues (each issue's item on this project and its Status), each issue a
   BASELINE row's note names (state and labels), and the project's ID and Status field with its options.
3. A train PR that GitHub already shows merged skips the preconditions and the promotion (step 4 and 5) and goes to
   step 6: a rerun after a merge that was followed by a failure does only the verification and the status writes.
4. Preconditions, all read in this run, or nothing is written (exit 2, every failing check printed): the record's head
   is the PR's head commit on GitHub, and the PR's head branch is the record's `train`; the record's matrix is a
   non-empty list whose every row is PASS, holds EXEMPT (the rule baseline-compare uses for an exempt row), or is
   BASELINE with a note that names at least one `#<n>` where every `#<n>` it names is an open issue carrying
   baselineCompare.bugLabel in read B; and `git fetch origin <defaultBranch>` then `git rev-parse origin/<defaultBranch>`
   gives the record's base. When it doesn't, the first line says the branch moved and the lines after it list the new
   commits (`git log --format='%h %s' <base>..origin/<defaultBranch>`): at most 10, then `and <k> more (<file>)`; the
   full list is saved to moved-commits.txt in the run folder. Which rows to rerun is the loop's decision.
5. Promote: the description is the text train-record's render and fit functions build for the record, with the text
   before its `## Included PRs` heading kept as `train-record write` keeps it (saved to description.md in the run
   folder); the title is `[train] <name>: <n> PRs` (<name> the record's `train` without train.branchPrefix, <n> the
   included PRs). `gh pr edit <n> -R <slug> --title <title> --body-file <description.md>` (skipped when the title and
   body already equal them), `gh pr ready <n> -R <slug>` (skipped when the PR isn't a draft), then `gh pr merge <n> -R
   <slug> --<train.mergeMethod> --match-head-commit <record head>`, which GitHub refuses when the head moved. A refused
   call is exit 3.
6. Verify: `git fetch origin <defaultBranch>`, then for each included PR `git merge-base --is-ancestor <its record head>
   origin/<defaultBranch>`, and read C, one query: each included PR's merged flag and the train PR's merge commit. A PR is
   verified only when both hold. One that isn't is `not on <defaultBranch>` (the head isn't in the branch) or `not merged
   on GitHub`, and its issues are never written.
7. Merged: for each closing issue of a verified PR (an issue several PRs close is written only when all of them are
   verified), on this project, whose Status in read B was train.readyStatus, set train.mergedStatus with
   status_write.write_status (the shared write function: one mutation and one read-back, the option looked up by name).
   An issue already at train.mergedStatus is reported as such and not written; any other Status is left as it is. Never
   tracker.doneStatus. A read-back that differs is exit 3 naming the issue and what was read. The first failed write ends
   the writes; the issues after it are left.

Resume is by GitHub's facts: a rerun reads the PR, finds it merged and does step 6 and 7 only. state.json in the run
folder records the steps done and left for a person to read; nothing reads it back.

Output: at most 40 lines of stdout, each starting `train-promote: `, then:
  merged PR #<n> as <merge sha 12>                    the train PR merged by this run
  already merged PR #<n> as <merge sha 12>            the train PR was merged before this run
  #<pr>: on <defaultBranch>; <issue results>          one line per included PR, its issues joined by `, `
  #<pr>: on <defaultBranch>; no closing issue         a verified PR with no closing issue on the project
  #<pr>: not on <defaultBranch>                       a head the branch doesn't hold
  #<pr>: not merged on GitHub                         a head the branch holds that GitHub doesn't show merged
  #<issue> <mergedStatus> set                         an issue written and read back
  #<issue> already <mergedStatus>                     an issue found at the merged status
  #<issue> left at <status>                           an issue at another Status, not written
  #<issue> not set                                    an issue whose write failed or whose PR isn't verified
  run folder: <path>                                  $TMPDIR/process/train-promote/<run id>/ (UTC yyyymmddThhmmssZ-<pid>)
  train <name>: <n> PRs on <defaultBranch>, <k> <mergedStatus> set, <j> already <mergedStatus>, <m> left
  and <k> more PRs (--json)                           the per-PR lines past the 40-line limit
  and <k> more lines (<file>)                         the refusal or failure lines past the limit, all saved to <file>
                                                      (messages.txt in the run folder; the last line, the count, stays)
  left: merge PR #<n>                                 exit 3: each step still to do
  left: verify #<pr> on <defaultBranch>
  left: set <mergedStatus> on #<issue>
  and <k> more steps (--json)                         the left lines past 10
  rerun: train-promote <n>                            exit 3 and 75: the command that finishes the run
Before any step, the capability off prints `project.json has no <key>; train-promote is off.` (exit 0) and a bad argument
prints `usage: train-promote <train pr> [--json]` on stderr (exit 1).
A refusal (exit 2) prints, instead of the lines from `merged` on:
  refused: the train PR's base branch <name> isn't the default branch <defaultBranch>   (the only line, then the run folder)
  refused: record head <sha12> isn't the train branch's head <sha12> on GitHub
  refused: the train PR's head branch <name> isn't the record's train <train>
  refused: the record has no matrix
  refused: matrix row <id>: <result>                  a row that is not PASS, EXEMPT or BASELINE
  refused: matrix row <id>: BASELINE with no open Bug (<why>)   <why>: its note names no issue, or `#<n> isn't open`,
                                                      `#<n> isn't a Bug` or `#<n> not found`
  refused: PR #<n> is out of compliance at <sha12>: <field line>; rebuild the train without it
                                                      an included PR whose `pr-metadata --validate` refuses its block
  refused: PR #<n>'s metadata could not be checked at <sha12> (pr-metadata --validate exit <code>); ...
  <defaultBranch> moved: rebuild the train on <new sha> and rerun the rows the new commits affect
  commit <hash> <subject>                             each new commit of the moved branch (at most 10)
  and <k> more (<file>)                               the commits past 10, saved to <file>
  not promoted: <k> refused; nothing written
A failure prints `failed: <message>` (a gh or git message is its first line cut to 200 characters; the whole text is in
the run folder's gh.log and git.log), then the lines from `run folder` on and, once the merge was begun, the left and
rerun lines. A rate limit prints `rate limited: <message>`, `state: <path>` (state.json) and the rerun line.
--json prints one JSON object with the full detail instead of the lines: pr, train, result, exit, merge, included (each
PR with its head, on-branch and merged flags and its issues with their Status before and their outcome), refused, left,
run_folder and gh_calls. Nothing prints a log, a diff or command output to stdout.

Files in the run folder: gh.log (every gh call and its whole output), git.log, description.md, moved-commits.txt,
messages.txt (every refusal or failure line, written only when some are folded) and state.json.

gh use: every call is status_write.call(set_status.gh, ...), the one call path of set-status.sh and set-verdict, through
the batched reads above; `gh project item-list`, `gh project view` and `gh project field-list` are never called. Most gh
calls one run makes: 6 + 2 * I (read A, read B, edit, ready, merge, read C, and a mutation and a read-back for each of the I
closing issues set); a rerun after the merge makes 3 + 2 * I, a refusal 2 (1 for a base branch refusal).

Exit codes:
  0    done, nothing wrong (also an issue left at another Status, an issue already at the merged status, and the
       capability off)
  1    bad arguments or project.json (usage on stderr)
  2    refused: a precondition failed, no record, or a branch not under the prefix; nothing was written
  3    a gh or git call failed, output of the wrong shape, a refused merge, a read-back that differs, or a step not
       verified: the left lines say what remains
  75   rate limited (RATE_LIMITED, an API or secondary rate limit, abuse detection, retry-after or HTTP 429): state.json is
       written and the rerun line printed
  130  SIGINT or SIGTERM: one line on stderr naming state.json, no traceback, description.md removed
"""
import os
import signal
import sys

RUN = {"state": None, "description": None}


def interrupt(number, frame):
    """The SIGINT and SIGTERM handler: description.md removed, one stderr line (naming state.json when it exists),
    exit 130. A second signal is ignored so the cleanup can't be cut short; the gh call set_status.gh
    waits for is sent SIGTERM (the gate's supervisor forwards it to the real gh) and waited for, as the SystemExit
    passes through it, so a merge in flight doesn't finish after the exit."""
    for other in (signal.SIGINT, signal.SIGTERM):
        signal.signal(other, signal.SIG_IGN)
    if RUN["description"] and os.path.exists(RUN["description"]):
        os.unlink(RUN["description"])
    state = RUN["state"]
    note = "; state: %s" % state if state and os.path.exists(state) else ""
    print("train-promote: interrupted by %s%s" % (signal.Signals(number).name, note), file=sys.stderr)
    raise SystemExit(130)


def install_interrupt():
    for number in (signal.SIGINT, signal.SIGTERM):
        signal.signal(number, interrupt)


if __name__ == "__main__":  # first, before the imports below
    install_interrupt()

import collections  # noqa: E402
import datetime  # noqa: E402
import hashlib  # noqa: E402
import importlib.util  # noqa: E402
import json  # noqa: E402
import re  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
import types  # noqa: E402

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, HERE)  # python3 -I leaves this folder off
from train_project import effective_project, project_file

MAX_LINES = 40  # stdout lines
LEFT_LINES = 10  # left: lines before the fold
SHOWN = 200  # characters of a gh or git message in a line
SLUG = re.compile(r"[^/\s]+/[^/\s]+")
HEX40 = re.compile(r"[0-9a-f]{40}")
NUMBER = re.compile(r"[1-9][0-9]{0,8}")
ISSUE_REF = re.compile(r"#([1-9][0-9]*)")
OFF = "project.json has no %s; train-promote is off."
USAGE = "usage: train-promote <train pr> [--json]"
METHODS = ("merge", "squash", "rebase")
TRAIN_KEYS = ("branchPrefix", "readyStatus", "mergedStatus", "mergeMethod")
Config = collections.namedtuple("Config", "slug branch owner number field done bug prefix ready merged method")
READ_A = ("query($owner: String!, $name: String!) { repository(owner: $owner, name: $name) { "
          "pr: pullRequest(number: %d) { state merged mergeCommit { oid } isDraft title body baseRefName "
          "headRefName headRefOid } } }")
READ_B = """query($owner: String!, $name: String!, $projectOwner: String!, $projectNumber: Int!, $field: String!) {
  repository(owner: $owner, name: $name) {
%s
  }
  board: repositoryOwner(login: $projectOwner) { ... on ProjectV2Owner { projectV2(number: $projectNumber) {
    id
    field(name: $field) { ... on ProjectV2SingleSelectField { id name options { id name } } }
  } } }
}"""
PR_FIELDS = """    p%d: pullRequest(number: %d) { state merged
      closingIssuesReferences(first: 10) { totalCount nodes { number id issueType {name}
        projectItems(first: 20) { nodes { id
          project { number owner { ... on Organization { login } ... on User { login } } }
          fieldValueByName(name: $field) { ... on ProjectV2ItemFieldSingleSelectValue { name } }
        } }
      } }
    }"""
BUG_FIELDS = "    b%d: issue(number: %d) { state labels(first: 100) { nodes { name } } }"
READ_C = ("query($owner: String!, $name: String!) { repository(owner: $owner, name: $name) {\n%s\n  } }")


class Stop(Exception):
    """The run ends with this exit code after printing these lines (each is given without the `train-promote: `)."""

    def __init__(self, code, lines):
        Exception.__init__(self, lines)
        self.code, self.lines = code, lines


class GitFailure(Exception):
    """A git call failed."""


def load(path, name):
    """The module at path, loaded by name (a script run as `python3 -I` has no import path of its own)."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def shown(message):
    """The first line of a message, cut to SHOWN characters."""
    lines = str(message).strip().splitlines()
    return (lines[0] if lines else "")[:SHOWN]


def now():
    return datetime.datetime.now(datetime.timezone.utc)


# ---- project.json ----

def section(value, key):
    if not isinstance(value, dict):
        raise Stop(1, ["%s in project.json isn't an object" % key])
    return value


def text_at(parent, key, where):
    value = parent.get(key)
    if not isinstance(value, str) or not value.strip():
        raise Stop(1, ["%s in project.json isn't a non-empty text" % where])
    return value


def read_project():
    """project.json's object; exit 1 when it can't be read."""
    try:
        with open(project_file(), encoding="utf-8") as f:
            value = json.load(f)
    except (OSError, ValueError) as error:
        raise Stop(1, ["can't read project.json: %s" % shown(error)])
    return effective_project(section(value, "project.json"))


def missing_key(project):
    """The first of this task's keys project.json lacks, or None."""
    if "train" not in project:
        return "train"
    train = section(project["train"], "train")
    for key in TRAIN_KEYS:
        if key not in train:
            return "train." + key
    return None


def read_config(project):
    """The Config; exit 1 for a value that is missing or of the wrong shape."""
    repository, tracker = section(project.get("repository"), "repository"), section(project.get("tracker"), "tracker")
    train, baseline = section(project["train"], "train"), section(project.get("baselineCompare"), "baselineCompare")
    number = tracker.get("number")
    if not isinstance(number, int) or isinstance(number, bool) or number < 1:
        raise Stop(1, ["tracker.number in project.json isn't a positive whole number"])
    slug = text_at(repository, "slug", "repository.slug")
    if not SLUG.fullmatch(slug):
        raise Stop(1, ["repository.slug in project.json isn't <owner>/<name>"])
    config = Config(slug, text_at(repository, "defaultBranch", "repository.defaultBranch"),
                    text_at(tracker, "owner", "tracker.owner"), number, text_at(tracker, "statusField", "tracker.statusField"),
                    text_at(tracker, "doneStatus", "tracker.doneStatus"),
                    text_at(baseline, "bugLabel", "baselineCompare.bugLabel"),
                    text_at(train, "branchPrefix", "train.branchPrefix"), text_at(train, "readyStatus", "train.readyStatus"),
                    text_at(train, "mergedStatus", "train.mergedStatus"), text_at(train, "mergeMethod", "train.mergeMethod"))
    if config.method not in METHODS:
        raise Stop(1, ["train.mergeMethod in project.json isn't one of %s" % ", ".join(METHODS)])
    if config.merged == config.done:
        raise Stop(1, ["train.mergedStatus in project.json is tracker.doneStatus; the script never sets that"])
    return config


def parse_arguments(argv):
    """Read one train identity and an optional exact description precondition."""
    verified = [word.split("=",1)[1] for word in argv if word.startswith("--verified-body=")]
    if verified and (len(verified)!=1 or not re.fullmatch("[a-f0-9]{64}",verified[0]) or "--reconcile-only" in argv):
        raise Stop(1,[USAGE])
    argv = [word for word in argv if not word.startswith("--verified-body=")]
    flags = [word for word in argv if word.startswith("--")]
    positional = [word for word in argv if not word.startswith("--")]
    if (len(set(flags)) != len(flags) or set(flags)-{"--json","--reconcile-only"}
            or len(positional) != 1 or not NUMBER.fullmatch(positional[0])):
        raise Stop(1, [USAGE])
    return int(positional[0]), "--json" in flags, "--reconcile-only" in flags, next(iter(verified),None)


# ---- one run ----

class Run:
    """One run's folder, logs, state.json, gh call count and the lines it will print."""

    def __init__(self, config, number):
        self.config, self.number = config, number
        base = os.path.join(os.environ.get("TMPDIR") or tempfile.gettempdir(), "process", "train-promote")
        self.folder = os.path.join(base, "%s-%d" % (now().strftime("%Y%m%dT%H%M%SZ"), os.getpid()))
        os.makedirs(self.folder)
        self.gh_log, self.git_log = os.path.join(self.folder, "gh.log"), os.path.join(self.folder, "git.log")
        self.description = os.path.join(self.folder, "description.md")
        self.state_path = os.path.join(self.folder, "state.json")
        self.rerun = "train-promote %d" % number
        self.steps, self.pending, self.calls = [], [], 0
        self.reasons, self.outcomes = None, {}
        self.verified_tasks = {}
        self.verified_merge = None
        self.tools = types.SimpleNamespace(set_status=None, status_write=None, train_record=None, block=None)

    def write_state(self, **more):
        data = {"pr": self.number, "steps": self.steps, "left": self.pending, "rerun": self.rerun}
        data.update(more)
        with open(self.state_path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
        RUN["state"] = self.state_path

    def step(self, name):
        self.steps.append(name)
        self.write_state()

    def finished(self, step):
        """A step done: it leaves the pending list."""
        if step in self.pending:
            self.pending.remove(step)
        self.write_state()

    def record(self, path, text):
        with open(path, "ab") as f:
            f.write(text if isinstance(text, bytes) else text.encode("utf-8", "replace"))

    def gh(self, *args, parse=True):
        """set_status.gh, logged: every call and its whole output go to gh.log. Parsing is this method's, so the raw
        output can be logged first."""
        set_status = self.tools.set_status
        self.calls += 1
        self.record(self.gh_log, "$ gh %s\n" % " ".join(args))
        try:
            raw = set_status.gh(*args, parse=False)
        except set_status.Failure as error:
            self.record(self.gh_log, "! %s\n" % error)
            raise
        self.record(self.gh_log, raw + b"\n")
        if not parse:
            return raw
        try:
            return getattr(set_status, "project_answer", lambda value: value)(json.loads(raw.decode("utf-8")))
        except ValueError:
            raise set_status.Failure("gh %s returned output that isn't UTF-8 JSON" % " ".join(args[:2]))

    def call(self, *args, parse=True):
        return self.tools.status_write.call(self.gh, *args, parse=parse)

    def graphql(self, query, *variables):
        """One GraphQL read: the data object. `variables` are gh -f or -F argument pairs."""
        owner, _, name = self.config.slug.partition("/")
        args = ["api", "graphql", "-f", "query=" + query, "-f", "owner=" + owner, "-f", "name=" + name]
        return self.call(*args, *variables)["data"]

    def git(self, *args):
        """The stdout of one git call in the current folder; its whole output goes to git.log."""
        self.record(self.git_log, "$ git %s\n" % " ".join(args))
        try:
            done = subprocess.run(["git", *args], capture_output=True)
        except OSError as error:
            raise GitFailure("can't run git: %s" % error)
        self.record(self.git_log, done.stdout + done.stderr)
        if done.returncode != 0:
            raise GitFailure("git %s failed (exit %d): %s" % (" ".join(args[:2]), done.returncode,
                                                               shown(done.stderr.decode("utf-8", "replace"))))
        return done.stdout.decode("utf-8", "replace")


def load_tools(run):
    """Load the shared modules by path, once the project's keys have been checked (set_status reads the hook library)."""
    tools = run.tools
    tools.status_write = load(os.path.join(HERE, "status_write.py"), "status_write")
    tools.set_status = tools.status_write.set_status
    tools.train_record = load(os.path.join(HERE, "train-record.py"), "train_record")
    tools.block = tools.train_record.RECORD_BLOCK


# ---- reads ----

def train_pr(run, number):
    """Read A: the train PR as a dict."""
    data = run.graphql(READ_A % number)
    found = data["repository"]["pr"]
    if found is None:
        raise Stop(3, ["failed: no pull request #%d in %s" % (number, run.config.slug)])
    for key, kind in (("state", str), ("merged", bool), ("isDraft", bool), ("title", str), ("baseRefName", str), ("headRefName", str),
                      ("headRefOid", str)):
        if not isinstance(found[key], kind):
            raise TypeError("pull request field %s isn't a %s" % (key, kind.__name__))
    if found["body"] is not None and not isinstance(found["body"], str):
        raise TypeError("pull request field body isn't text")
    found["body"] = found["body"] or ""
    found["merge"] = found["mergeCommit"]["oid"] if found["mergeCommit"] else None
    return found


def train_record(run, pr, number):
    """The record in the train PR's description, checked; exit 2 when there is none or the branch isn't a train's, 3
    when the block isn't valid."""
    tr, prefix = run.tools.train_record, run.config.prefix
    if not pr["headRefName"].startswith(prefix):
        raise Stop(2, ["#%d's head branch %s isn't under train.branchPrefix %s" % (number, shown(pr["headRefName"]),
                                                                                    prefix)])
    blocks = list(run.tools.block.finditer(pr["body"]))
    if not blocks:
        raise Stop(2, ["no record in #%d; rebuild it" % number])
    if len(blocks) > 1:
        raise Stop(3, ["failed: #%d holds %d train-record blocks" % (number, len(blocks))])
    try:
        record = tr.parse(blocks[0].group(1))
    except ValueError:
        raise Stop(3, ["failed: #%d's train-record block isn't JSON" % number])
    found = tr.problems(record)
    if found:
        raise Stop(3, ["failed: #%d's block: %s" % (number, shown(found[0])), "failed: and %d problems in all" % len(found)])
    if not record["train"].startswith(prefix):
        raise Stop(2, ["the record's train %s isn't under train.branchPrefix %s" % (shown(record["train"]), prefix)])
    return record


def baseline_issues(record):
    """The issue numbers the matrix's BASELINE rows' notes name, sorted."""
    names = set()
    for row in record["matrix"] or []:
        if row["result"] == "BASELINE":
            names.update(int(n) for n in ISSUE_REF.findall(row["note"] or ""))
    return sorted(names)


def project_item(node, config):
    """The issue's item on this project: (item id, Status name or None), or (None, None) when it isn't on it."""
    for item in node["projectItems"]["nodes"]:
        project = item["project"]
        if project["number"] == config.number and project["owner"] == {"login": config.owner}:
            value = item["fieldValueByName"]
            return item["id"], value["name"] if value else None
    return None, None


def read_facts(run, record):
    """Read B: {"project", "field", "prs": {pr: {"issues": [...]}}, "bugs": {issue: dict or None}}."""
    config = run.config
    prs = [item["pr"] for item in record["included"]]
    bugs = baseline_issues(record)
    body = "\n".join([PR_FIELDS % (index, number) for index, number in enumerate(prs)] +
                     [BUG_FIELDS % (index, number) for index, number in enumerate(bugs)])
    data = run.graphql(READ_B % body, "-f", "projectOwner=" + config.owner, "-F", "projectNumber=%d" % config.number,
                       "-f", "field=" + config.field)
    repository, board = data["repository"], data["board"]["projectV2"]
    if not isinstance(board, dict) or not isinstance(board["field"], dict):
        raise run.tools.set_status.Failure("project %d of %s or its %s field wasn't found" % (
            config.number, config.owner, config.field))
    facts = {"project": board["id"], "field": board["field"], "prs": {}, "bugs": {}}
    for index, number in enumerate(prs):
        found = repository["p%d" % index]
        if found is None:
            raise run.tools.set_status.Failure("no pull request #%d in %s" % (number, config.slug))
        closing = found["closingIssuesReferences"]
        if len(closing["nodes"]) != closing["totalCount"]:
            raise run.tools.set_status.Failure("gh returned %d of %d closing issues of #%d" % (
                len(closing["nodes"]), closing["totalCount"], number))
        issues = []
        for node in closing["nodes"]:
            item, status = project_item(node, config)
            issues.append({"issue": node["number"], "item": item, "status": status, "node":node["id"],
                           "kind":(node["issueType"] or {}).get("name")})
        facts["prs"][number] = issues
    for index, number in enumerate(bugs):
        found = repository["b%d" % index]
        facts["bugs"][number] = None if found is None else {
            "state": found["state"], "labels": [label["name"] for label in found["labels"]["nodes"]]}
    return facts


# ---- preconditions ----

def bug_problem(number, facts, label):
    """Why issue #number isn't an open Bug, or None."""
    bug = facts["bugs"].get(number)
    if bug is None:
        return "#%d not found" % number
    if bug["state"] != "OPEN":
        return "#%d isn't open" % number
    if label not in bug["labels"]:
        return "#%d isn't a Bug" % number
    return None


def row_problem(row, facts, label):
    """The refusal line for a matrix row, or None when it passes."""
    result = row["result"]
    if result == "PASS" or "EXEMPT" in result:
        return None
    if result != "BASELINE":
        return "refused: matrix row %s: %s" % (row["id"], result)
    names = sorted({int(n) for n in ISSUE_REF.findall(row["note"] or "")})
    if not names:
        return "refused: matrix row %s: BASELINE with no open Bug (%s)" % (row["id"], "its note names no issue")
    why = [bug_problem(number, facts, label) for number in names]
    why = [item for item in why if item]
    if why:
        return "refused: matrix row %s: BASELINE with no open Bug (%s)" % (row["id"], ", ".join(why))
    return None


def moved_lines(run, record, tip):
    """The lines of a moved default branch: the statement, then the new commits (10 at most, the rest in a file)."""
    config = run.config
    lines = ["%s moved: rebuild the train on %s and rerun the rows the new commits affect" % (config.branch, tip)]
    try:
        commits = run.git("log", "--format=%h %s", "%s..origin/%s" % (record["base"], config.branch)).splitlines()
    except GitFailure:
        commits = []
    path = os.path.join(run.folder, "moved-commits.txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write("".join(line + "\n" for line in commits))
    lines += ["commit %s" % line for line in commits[:10]]
    if len(commits) > 10:
        lines.append("and %d more (%s)" % (len(commits) - 10, path))
    return lines


def fetch_tip(run):
    """Fetch the default branch and give origin/<defaultBranch>'s commit."""
    branch = run.config.branch
    run.git("fetch", "origin", branch)
    tip = run.git("rev-parse", "origin/" + branch).strip()
    if not HEX40.fullmatch(tip):
        raise GitFailure("git rev-parse origin/%s gave %s" % (branch, shown(tip)))
    return tip


def argv_for(*parts):
    """[interpreter..., path, *args] for a kit script (see launch_argv.py): a `#!` file is never exec'd, so the process
    started is not one with a shebang history (a macOS kernel leak)."""
    import runpy
    return runpy.run_path(os.path.join(os.path.dirname(os.path.realpath(__file__)), "launch_argv.py"))["argv_for"](*parts)


def member_metadata(number, head):
    """`pr-metadata <pr> --notes-only --expected-head <head> --validate`: its exit code and output. The validator is
    the one definition of a compliant pull request; exit 1 lists each refused field on a `- ` line."""
    try:
        done = subprocess.run(argv_for(os.path.join(HERE, "pr-metadata"), str(number), "--notes-only", "--expected-head", head,
                               "--validate"), capture_output=True, text=True, errors="replace", timeout=300)
    except (OSError, subprocess.SubprocessError) as error:
        return 3, str(error)
    return done.returncode, (done.stdout or "") + (done.stderr or "")


def member_problems(record):
    """One refusal line per included pull request whose metadata is out of compliance, naming the first field."""
    found = []
    for row in record.get("included") or []:
        code, text = member_metadata(row["pr"], row["head"])
        if code == 0:
            continue
        fields = [line[2:] for line in text.splitlines() if line.startswith("- ")]
        if code == 1 and fields:
            found.append("refused: PR #%d is out of compliance at %s: %s%s; rebuild the train without it" % (
                row["pr"], row["head"][:12], shown(fields[0]), " (and %d more)" % (len(fields) - 1) if len(fields) > 1 else ""))
        else:
            found.append("refused: PR #%d's metadata could not be checked at %s (pr-metadata --validate exit %d); a train "
                         "merges nothing whose compliance is unknown" % (row["pr"], row["head"][:12], code))
    return found


def preconditions(run, pr, record, facts):
    """Every refusal line (empty when the train may be promoted)."""
    found = []
    if record["head"] != pr["headRefOid"]:
        found.append("refused: record head %s isn't the train branch's head %s on GitHub" % (
            record["head"][:12], pr["headRefOid"][:12]))
    if pr["headRefName"] != record["train"]:
        found.append("refused: the train PR's head branch %s isn't the record's train %s" % (
            shown(pr["headRefName"]), shown(record["train"])))
    if not record["matrix"]:
        found.append("refused: the record has no matrix")
    found += [line for line in (row_problem(row, facts, run.config.bug) for row in record["matrix"] or []) if line]
    found += member_problems(record)
    count = len(found)
    tip = fetch_tip(run)
    if tip != record["base"]:
        found += moved_lines(run, record, tip)
        count += 1
    return found, count


# ---- promote, verify, merged ----

def name_of(config, record):
    return record["train"][len(config.prefix):]


def build_description(run, pr, record):
    """(the title, the description) for the record, the text before its first heading kept as train-record write keeps it."""
    tr = run.tools.train_record
    kept = tr.kept_text(pr["body"])
    try:
        tr.refuse_kept_block(kept, run.number)
        _, description = tr.fit(record, tr.preamble_of(kept))
    except tr.Exit as stop:
        raise Stop(stop.code, [line.replace("train-record: ", "", 1) for line in stop.lines])
    return "[train] %s: %d PRs" % (name_of(run.config, record), len(record["included"])), description


def promote(run, pr, record, verified_body=None):
    """Edit, ready, merge: the train PR's description and title, its draft state, then the merge."""
    config, number = run.config, str(run.number)
    title, description = build_description(run, pr, record)
    def verify(current):
        if (hashlib.sha256(current["body"].encode()).hexdigest()!=verified_body or current["title"]!=title
                or current["baseRefName"]!=config.branch or current["headRefOid"]!=record["head"]
                or current["headRefName"]!=record["train"] or current["state"]!="OPEN"):
            raise Stop(2,["refused: the train differs from its independently verified description, title or refs"])
    if verified_body:
        verify(pr)
        description = pr["body"]
    with open(run.description, "w", encoding="utf-8", newline="") as f:
        f.write(description)
    RUN["description"] = run.description
    if pr["title"] != title or pr["body"] != description:
        run.call("pr", "edit", number, "-R", config.slug, "--title", title, "--body-file", run.description, parse=False)
        run.step("edited")
    if pr["isDraft"]:
        run.call("pr", "ready", number, "-R", config.slug, parse=False)
        run.step("marked ready")
    if verified_body:
        current = train_pr(run,run.number)
        verify(current)
        if current["isDraft"]:
            raise Stop(2,["refused: the verified train is still a draft"])
    run.call("pr", "merge", number, "-R", config.slug, "--" + config.method, "--match-head-commit", record["head"],
             parse=False)
    run.step("merged")
    run.finished("merge PR #%d" % run.number)


def is_ancestor(run, head):
    """Whether the commit is in origin/<defaultBranch>: git's exit 0; exit 1, or a commit the clone doesn't have, is no."""
    branch = run.config.branch
    try:
        run.git("cat-file", "-e", head + "^{commit}")
    except GitFailure:
        return False
    try:
        run.git("merge-base", "--is-ancestor", head, "origin/" + branch)
    except GitFailure as error:
        if "(exit 1)" in str(error):
            return False
        raise
    return True


def verify(run, record):
    """({pr: reason or None}, the train PR's merge commit): fetch, the ancestor check of each head and read C."""
    config = run.config
    fetch_tip(run)
    ancestors = {item["pr"]: is_ancestor(run, item["head"]) for item in record["included"]}
    fields = "\n".join(["    t: pullRequest(number: %d) { merged mergeCommit { oid } }" % run.number] +
                       ["    p%d: pullRequest(number: %d) { merged headRefOid }" % (index, item["pr"])
                        for index, item in enumerate(record["included"])])
    repository = run.graphql(READ_C % fields)["repository"]
    train = repository["t"]
    if not train["merged"] or not train["mergeCommit"]:
        raise run.tools.set_status.Failure("PR #%d isn't merged on GitHub" % run.number)
    reasons = {}
    for index, item in enumerate(record["included"]):
        if not ancestors[item["pr"]]:
            reasons[item["pr"]] = "branch"
        elif not repository["p%d" % index]["merged"] and repository["p%d" % index]["headRefOid"] != item["head"]:
            # Its head is on the default branch (ancestor above) but its pull request moved on after the train was built:
            # the Task owns the new head and rides a later train. Nothing is written for it, and this is not a failure
            # of the merge that no rerun could clear.
            reasons[item["pr"]] = "moved"
        elif not repository["p%d" % index]["merged"] or repository["p%d" % index]["headRefOid"] != item["head"]:
            reasons[item["pr"]] = "github"
        else:
            reasons[item["pr"]] = None
    run.step("verified")
    run.verified_merge = train["mergeCommit"]["oid"]
    for pr, reason in reasons.items():
        if reason in (None, "moved"):
            run.finished("verify #%d on %s" % (pr, config.branch))
    return reasons, train["mergeCommit"]["oid"]


def distinct_issues(facts):
    """The closing issues in first-seen order, each once, with the included PRs that close it."""
    found = collections.OrderedDict()
    for pr, issues in facts["prs"].items():
        for issue in issues:
            found.setdefault(issue["issue"], dict(issue, prs=[]))["prs"].append(pr)
    return list(found.values())


def left_at(issue):
    if issue["item"] is None:
        return "left at not on the project"
    return "left at %s" % (issue["status"] or "no Status")


def settle_typed_task(run, facts, issue):
    """Release native dependency edges only after this task's included PRs passed verification."""
    if os.path.dirname(HERE) not in sys.path:
        sys.path.insert(0,os.path.dirname(HERE))
    from runtime.backlog import reconcile_verified_merge
    from runtime.dispatch import Refused
    from runtime.train_tracker import TrainTracker
    tracker = TrainTracker(run,facts["project"],facts["field"])
    number = issue["issue"]
    step = "reconcile merged task #%d" % number
    if step not in run.pending:
        run.pending.append(step)
        run.write_state()
    try:
        reconcile_verified_merge(tracker,issue["node"],verified=True)
        kind,status = tracker.read(issue["node"])
        if kind != "Task" or status not in {tracker.statuses[run.config.merged],tracker.statuses[run.config.done]}:
            raise Refused("task merge status not confirmed")
    except run.tools.status_write.RateLimited:
        raise
    except (Refused, KeyError, TypeError, run.tools.status_write.Failure) as error:
        raise Stop(3,["failed: #%d merge reconciliation: %s" % (number,shown(error))]) from error
    run.finished(step)
    run.finished("set %s on #%d" % (run.config.merged,number))
    if status == tracker.statuses[run.config.done]:
        return "left at "+run.config.done
    return "already" if issue["status"] == run.config.merged else "set"


def settle_issues(run, facts, issues, reasons):
    """Each distinct closing issue's outcome (set, already, left at <status> or not set) into run.outcomes. An issue at
    the ready status is written when every PR that closes it is verified; the first failed write is raised after the
    outcomes are kept, a rate limit at once."""
    config, status_write = run.config, run.tools.status_write
    failure = None
    run.outcomes.update({issue["issue"]: "not set" for issue in issues})  # a write that raises leaves it so
    for issue in issues:
        number, status = issue["issue"], issue["status"]
        if (issue["kind"] == "Task" and issue["item"] and status in {config.ready,config.merged,config.done}
                and failure is None and not any(reasons[pr] for pr in issue["prs"])):
            run.outcomes[number] = settle_typed_task(run,facts,issue)
            run.verified_tasks[number] = issue["node"]
            continue
        if status == config.merged:
            run.outcomes[number] = "already"
        elif status != config.ready:
            run.outcomes[number] = left_at(issue)
        elif any(reasons[pr] == "moved" for pr in issue["prs"]) and not any(
                reasons[pr] not in (None, "moved") for pr in issue["prs"]):
            run.outcomes[number] = "left: its pull request moved after the train was built"
            run.finished("set %s on #%d" % (config.merged, number))
        elif failure is not None or any(reasons[pr] for pr in issue["prs"]):
            run.outcomes[number] = "not set"
        else:
            try:
                status_write.write_status(run.gh, facts["project"], issue["item"], facts["field"], config.merged)
            except status_write.RateLimited:
                raise
            except status_write.Mismatch as error:
                failure = Stop(3, ["failed: #%d read back %s after writing %s" % (number, error.read, config.merged)])
                run.outcomes[number] = "not set"
            except status_write.Failure as error:
                failure = Stop(3, ["failed: #%d: %s" % (number, shown(error))])
                run.outcomes[number] = "not set"
            else:
                run.outcomes[number] = "set"
                run.step("set #%d" % number)
                run.finished("set %s on #%d" % (config.merged, number))
    if failure is not None:
        raise failure


# ---- the run and its output ----

def pending_steps(run, pr, record, issues):
    """The steps this run has still to do, in order."""
    config = run.config
    steps = [] if pr["merged"] else ["merge PR #%d" % run.number]
    steps += ["verify #%d on %s" % (item["pr"], config.branch) for item in record["included"]]
    return steps + ["set %s on #%d" % (config.merged, issue["issue"]) for issue in issues if issue["status"] == config.ready]


def issue_text(config, number, outcome):
    if outcome == "set":
        return "#%d %s set" % (number, config.merged)
    if outcome == "already":
        return "#%d already %s" % (number, config.merged)
    if outcome == "not set":
        return "#%d not set" % number
    return "#%d %s" % (number, outcome)


def pr_line(run, item, issues):
    """The line of one included PR."""
    config, pr = run.config, item["pr"]
    reason = run.reasons.get(pr)
    if reason == "branch":
        return "#%d: not on %s" % (pr, config.branch)
    if reason == "moved":
        return "#%d: on %s at the head the train carried; its pull request has a newer head and rides a later train" % (
            pr, config.branch)
    if reason == "github":
        return "#%d: not merged on GitHub" % pr
    mine = [issue_text(config, issue["issue"], run.outcomes[issue["issue"]]) for issue in issues if pr in issue["prs"]]
    return "#%d: on %s; %s" % (pr, config.branch, ", ".join(mine) if mine else "no closing issue")


def summary_line(run, record, issues):
    config, counts = run.config, collections.Counter()
    for issue in issues:
        counts[run.outcomes[issue["issue"]] if run.outcomes[issue["issue"]] in ("set", "already") else "left"] += 1
    return "train %s: %d PRs on %s, %d %s set, %d already %s, %d left" % (
        name_of(config, record), len([r for r in run.reasons.values() if r is None]), config.branch, counts["set"],
        config.merged, counts["already"], config.merged, counts["left"])


class Report:
    """What a run knows when it ends: the lines it prints (without their prefix) and the detail --json prints."""

    def __init__(self):
        self.merge_line, self.record, self.issues = None, None, []


def execute(run, report, reconcile_only=False, verified_body=None):
    """The run after the arguments: reads, checks, promotion, verification and status writes; the exit code."""
    pr = train_pr(run, run.number)
    if reconcile_only and not pr["merged"]:
        raise Stop(2,["refused: reconciliation requires an already merged train PR"])
    if pr["baseRefName"] != run.config.branch:
        raise Stop(2, ["refused: the train PR's base branch %s isn't the default branch %s" % (
            shown(pr["baseRefName"]), run.config.branch)])
    record = report.record =train_record(run, pr, run.number)
    facts = read_facts(run, record)
    issues = report.issues = distinct_issues(facts)
    run.pending = pending_steps(run, pr, record, issues)
    run.write_state()
    if pr["merged"]:
        report.merge_line = "already merged PR #%d as %s" % (run.number, (pr["merge"] or "")[:12])
    else:
        found, count = preconditions(run, pr, record, facts)
        if found:
            raise Stop(2, found + ["not promoted: %d refused; nothing written" % count])
        promote(run, pr, record, verified_body)
    run.reasons, merge = verify(run, record)
    if not pr["merged"]:
        report.merge_line = "merged PR #%d as %s" % (run.number, merge[:12])
    settle_issues(run, facts, issues, run.reasons)
    return 3 if any(reason not in (None, "moved") for reason in run.reasons.values()) else 0


def detail(run, report, code, messages):
    """The --json object."""
    record, reasons = report.record, run.reasons or {}  # no verification result before a refusal or an early failure
    included = []
    for item in (record["included"] if record else []):
        mine = [{"issue": issue["issue"], "status_before": issue["status"], "outcome": run.outcomes.get(issue["issue"])}
                for issue in report.issues if item["pr"] in issue["prs"]]
        included.append({"pr": item["pr"], "head": item["head"], "problem": reasons.get(item["pr"]), "issues": mine})
    verified = [{"issue":number, "node":node, "changes":[{"pr":row["pr"],"head":row["head"]} for row in included
                 if any(issue["issue"] == number for issue in row["issues"])]}
                for number,node in sorted(run.verified_tasks.items())]
    return {"pr": run.number, "train": record["train"] if record else None, "exit": code, "messages": messages,
            "verified_tasks":verified,"verified_merge":run.verified_merge,
            "merge": report.merge_line, "included": included, "left": run.pending, "run_folder": run.folder,
            "gh_calls": run.calls}


def lines_of(run, report, code, messages):
    """The lines to print, at most MAX_LINES: the merge line, the messages, one line per included PR (folded to fit),
    the run folder, the summary, the left steps and the rerun line."""
    config, record = run.config, report.record
    head = [report.merge_line] if report.merge_line else []
    left = ["left: " + step for step in run.pending] if code in (3, 75) else []
    if len(left) > LEFT_LINES:
        left = left[:LEFT_LINES - 1] + ["and %d more steps (--json)" % (len(left) - LEFT_LINES + 1)]
    tail = ["run folder: %s" % run.folder]
    settled = code in (0, 3) and run.reasons is not None and record is not None
    if settled:
        tail.append(summary_line(run, record, report.issues))
    tail += left
    if code == 75:
        tail.append("state: %s" % run.state_path)
    if code in (3, 75):
        tail.append("rerun: %s" % run.rerun)
    shown_messages = MAX_LINES - len(head) - len(tail)
    if len(messages) > shown_messages:
        path = os.path.join(run.folder, "messages.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write("".join(line + "\n" for line in messages))
        kept = max(shown_messages - 2, 0)  # the last message (the count of refusals) stays
        messages = messages[:kept] + ["and %d more lines (%s)" % (len(messages) - kept - 1, path)] + messages[-1:]
    head += messages
    lines = [pr_line(run, item, report.issues) for item in record["included"]] if settled else []
    room = MAX_LINES - len(head) - len(tail)
    if len(lines) > room:
        lines = lines[:max(room - 1, 0)] + ["and %d more PRs (--json)" % (len(lines) - max(room - 1, 0))]
    return head + lines + tail


def finish(run, report, code, messages, as_json):
    """Print the run's result; the exit code."""
    if as_json:
        print(json.dumps(detail(run, report, code, messages), indent=1))
    else:
        print("\n".join("train-promote: " + line for line in lines_of(run, report, code, messages)))
    return code


def run_train(config, number, as_json, reconcile_only=False, verified_body=None):
    """execute, with each way a run ends but an interrupt turned into its exit code and output."""
    run, report = Run(config, number), Report()
    load_tools(run)
    run.write_state()
    try:
        code, messages = execute(run, report, reconcile_only,verified_body), []
    except Stop as stop:
        code, messages = stop.code, stop.lines
    except run.tools.status_write.RateLimited as error:
        code, messages = 75, ["rate limited: %s" % shown(error)]
        run.write_state(error=str(error)[:500])
    except (run.tools.set_status.Failure, GitFailure) as error:
        code, messages = 3, ["failed: %s" % shown(error)]
        run.write_state(error=str(error)[:500])
    except (KeyError, TypeError, IndexError, AttributeError, ValueError) as error:
        code, messages = 3, ["failed: output of the wrong shape: %s" % shown(repr(error))]
        run.write_state(error=repr(error)[:500])
    return finish(run, report, code, messages, as_json)


def main(argv):
    try:
        project = read_project()
        key = missing_key(project)
        if key:
            print("train-promote: " + OFF % key)
            return 0
        config = read_config(project)
        number, as_json, reconcile_only, verified_body = parse_arguments(argv)
    except Stop as stop:
        print("\n".join("train-promote: " + line for line in stop.lines), file=sys.stderr)
        return stop.code
    return run_train(config, number, as_json, reconcile_only, verified_body)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
