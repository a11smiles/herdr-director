"""Fill a pull request's pr-metadata block, or a train PR's train-metadata block. Run through pr-metadata.

Usage: pr-metadata <pr> [--notes-only] [--write] [--json] | pr-metadata <pr> --notes-only --check |
pr-metadata <pr> [--notes-only] --evidence | pr-metadata <pr> [--notes-only] --validate |
pr-metadata --train <pr> [--notes-only] [--write] [--json] [--security-findings <file>] |
pr-metadata <pr> [--notes-only] [--write] [--json] --assess <file>

The repository (`repository.slug`) and default branch (`repository.defaultBranch`, default "main") come from
../project.json beside this folder, and so does `prMetadata` (every key optional): enforceAttribution (false),
agentAuthors, excludePaths, squash {minShare 0.8, minLines 200}, requiredChecks, riskRules, streamDomains and security
{intermediateMinLevel R2, principalMinLevel R2, blockAtLevel R3, recordAtLevel R2, intermediateModel (none)}, and
`train.branchPrefix` (none: no train record is read). The rubric the values follow is
../pr-metadata-rubric.md. PRs are read through gh in one GraphQL call per run (with their last 100 comments and
reviews and their labels); git runs in the current folder, a clone of that repository with the remote "origin".
Globs are fnmatch patterns on repository-relative paths, where `**/` also matches no folder.

pr-metadata <pr>:
- The PR's commits are those reachable from its head and not from origin/<defaultBranch> or origin/<base branch>;
  for a merged PR, not from its merge commit's first parent. A head missing locally is fetched from
  refs/pull/<pr>/head. The remote's refs/notes/agent is fetched into refs/notes/agent-remote when it can be; notes
  on either ref count, and a note's newest JSON line (by recordedAt) wins.
- Attribution: the lines `git diff -U0 <merge base> <head>` adds, in files no excludePaths glob matches, are blamed
  at the head (`git blame --line-porcelain -L`); a line whose commit is one of the PR's is retained. An agent commit
  has a note or an author ("Name <email>") an agentAuthors pattern matches, case-insensitively. Another commit counts
  as human when the PR has an agent commit, else as unattributed (human when enforceAttribution). The band is the
  agent share of agent plus human lines: 0% (exactly none), 1-24%, 25-49%, 50-74%, 75-99% or 100% (exactly all),
  floored into its band; unknown with no agent commit (unless enforced) or no retained line. The scope names the
  matched exclude globs; the limitations name each excluded file and, when one commit holds at least
  squash.minShare of the retained lines and at least squash.minLines of them, "History appears squashed or rebased".
- Agents: one entry per role, harness and model, with its sessions, commits and note lines, and the wall time,
  active time and tokens of those sessions' ledger rows (agent-ledger's day files under $PROCESS_STATE_DIR or
  ~/.process/state, the days from the first session start to the last commit); with no ledger row, the wall time
  and tokens are null and the active time is the notes' activeSecondsAtCommit. An agentAuthors commit without a note
  adds one entry per author name, id `unknown-<name>-unknown`, with its commits and `git show --numstat` lines.
- A check-run entry with a workflow path uses the latest attempt for the PR's current head and base.
  The workflow files on both parents and GitHub's test merge must match the trusted default-branch definition.
  A passed job must have a readable checkout log for that merge. Missing evidence leaves the job unverified.
  A single job may supply both static and full-suite evidence when it performs both checks.
- Confidence evidence for entries without a workflow path (each check run or QA row counts for the first entry whose name
  matches): `check-run`, the newest run of each matching name on the head from the Checks API (success passed;
  failure, cancelled, timed_out or action_required failed; anything else not run), read only when `gh auth token`
  prints a token (else the ceiling is unknown); `qa-row`, the newest row of each matching id in a QA table of the
  description, then the comments and reviews in time order (createdAt, submittedAt), so the newest table wins (a
  header with Row, Head and Result cells, each once, in any order beside any
  others, as `| Row | Command | Head | Exit | Summary | Result |`; a row with as many cells as its header) whose Head
  is the head (a Result starting PASS passed, FAIL failed, else not run), and the train record's matrix rows by id
  (source `train-record`): the train PR is the newest open or merged PR whose head branch starts with
  train.branchPrefix (searched in the same GraphQL call) and whose `<!-- train-record v1` record, the block
  train-record reads, has an `included` entry with this PR at its head; its matrix rows count when the record's last
  matrix run is at the record's head and `git merge-base --is-ancestor <PR head> <run head>` succeeds, and no other
  train result counts; `command`, run in the clone root with <pr> and
  <issue> (the PR's one closing issue; none is not run) replaced (exit 0 passed, exit 2 failed or for an
  `acceptance` entry not run, any other exit not run). For a merged PR a command isn't run (delivery-check finds a
  merged head in main's history and fails it): its result is the one the PR's own block recorded at the head (its
  attribution.basis names the head; "<label> passed" in confidence.basis passed, "<label> failed" in its
  limitations failed, else not run), which set-status writes at the last head before the merge. A passed
  targeted-test entry counts as full-suite when the
  PR changes no path of a `tests` risk rule. The ceiling is C0 with any failed entry, else the highest of C1
  {static}, C2 {static, full-suite}, C3 {static, targeted-test}, C4 {static, targeted-test, full-suite, e2e,
  acceptance} whose kinds all passed, else C0. confidence.basis holds "<label> passed"; confidence.limitations
  "<label> failed" and "<label> not run".
- Risk floor: every changed path (deleted files and rename sources included) against riskRules: the highest
  minLevel matched (R0 with none). The domains are computed, never chosen: the union of the matched rules' domains
  and streamDomains[<label>] for each stream:* label on the PR's closing issues.
- Lane: the PR body's first `Lane:` line (delivery-check's LANE form), else its one closing issue's (the task's
  Context), else the lowest of its own commits' Lane lines; unknown with none. RISK_LANES maps each risk level to the
  lowest lane it allows (R0 Trivial, R1 Standard, R2 and R3 High; the rubric's "Lanes").
- When the floor is at or above security.intermediateMinLevel or the lane is High, the PR's newest review on the
  head with a
  `<!-- security-review: {"level": "intermediate", "assessor": "codex:<security.intermediateModel>", ...} -->`
  marker is the security entry "Intermediate security review" (verdict pass passed, fail failed, none not run); a
  configured assessor's marker must match the broker's signed review ID, head, assessor and verdict. The pass
  stands for the head it reviewed, whatever the default branch is now, when the PR gets its own principal review on a
  train (floor at or above security.principalMinLevel: risk.principalCovered); any other PR's pass counts only on the
  default branch head it was made on. A new head needs a new review.
  securityReview is
  completed when a security entry passed or an authorized human approved the current head while the PR carries
  the `security-reviewed` label. Set prMetadata.securityApprovers to the permitted GitHub logins. It defaults
  to productOwnerLogin. Accounts matching agentAuthors cannot grant human approval.
- The block (`<!-- pr-metadata:`, newline, JSON, newline, `-->`) is updated in place; without one, the owner's
  placeholder is filled and appended. The script sets agents (merged), attribution, confidence.basis and
  risk.domains and risk.securityReview; confidence.limitations becomes its entries plus the block's other entries.
  Text outside the block, earlier agents whose id isn't
  computed, confidence.level, both assessors, risk.rationale and every field this script doesn't
  compute are kept as found. risk.level is kept when it is a level at or above the floor; any other value (unknown
  included) becomes the floor, so the risk matrix always gives the level. A confidence.level above a known ceiling
  becomes the ceiling.
- --assess <file> writes the recorded verdicts into the block: JSON {"risk": {"level", "rationale", "assessor"},
  "confidence": {"level", "assessor"}}, either key optional, each assessor {"id", "role", "harness", "model"};
  confidence may also carry "limitations", sentences added to confidence.limitations.
  risk.level becomes the higher of the given level and the floor, with the rationale and the assessor's id;
  confidence.level the lower of the given level and a known ceiling, with the assessor's id. An assessor whose id
  isn't in agents gets an entry there with no commits or lines. When the lane is unknown or below RISK_LANES of
  the written risk, the body's first Lane: line is raised to it, or `Lane: <lane>` is added above the block when
  the body has none: the lane is raised, the risk never lowered.

--evidence prints {"head", "lane": {"value", "source": "pr-body"|"task-issue"|"commits"|null}, "confidence":
{"ceiling", "checks", "failed"}, "risk": {"floor", "principalCovered", "domains", "domainSources", "matchedRules", "securityReview",
"intermediate": {"verdict", "assessor"}, "ignoredReviews"}, "attribution": {"files", "excluded", "squashed",
"largestCommitShare"}} and writes nothing. --validate checks the block against the rubric and a fresh evidence run,
prints one `- <failure>` line each and `warning:` lines, and exits 1 on any failure; else it prints that the block is
valid. With the effective risk the higher of the block's risk.level and the floor, its failures include: a PR body
with more than one Lane: line (each named; keep one); a lane that is unknown, or below RISK_LANES[effective risk] (the refusal names the only fix: raise the lane, never lower the
risk); and a securityReview that isn't completed when the lane is High or the effective risk is at or above
security.recordAtLevel (or blockAtLevel, when lower). Neither combines with the other, --write, --json, --check,
--assess or --train.

pr-metadata --train <pr> lists the train's PRs from its `<!-- train-record v1` block's `included`, else from its
description lines `- #<n> — <sha>`, computes each as above at that head, and fills `<!-- train-metadata:` with
their sums. With --security-findings <file> (JSON {"<pr>": {"assessor", "verdict": "pass"|"fail", "findings":
[{"level": "R0".."R3", "summary"}]}}, the principal security review), each PR entry gets `security`: {"verdict":
"not required"} when its floor is below security.principalMinLevel, {"verdict": "not run"} when the file has no
entry for it, else its assessor, verdict, the findings at or above recordAtLevel and `dropped`, true when a finding
is at or above blockAtLevel; each dropped PR is printed to stderr as `pr-metadata: drop #<n>: <summaries>`.

--notes-only reads only origin's refs/notes/agent (fetched into refs/notes/agent-remote; the machine's own notes ref
is never read), git and gh, and never the session ledger, $PROCESS_STATE_DIR or ~/.process. Agents get their role,
harness, model, sessions, commits, lines and the notes' active time; the wall time, active time and tokens already
recorded in the block are kept as found, never set to null, and an agent the notes no longer give commits keeps its
record with 0 commits, 0 lines and no sessions. With --train, the train-metadata block sums each included PR's own
pr-metadata block (a missing one is exit 1) and each PR's retained lines are checked against the notes at the train
head (a difference is exit 1, nothing written).
--check (with --notes-only, one PR, no --write or --json) writes nothing: it prints that the block is current, or
reports that it is missing or stale (attribution, missing or obsolete agents, or a role, harness, model, sessions,
commits or lines that differ from the notes at the head) and exits 1. Recorded wall and active time, tokens,
assessments and agents without commits or lines aren't compared.

--expected-head <sha> binds the operation to a full PR head. A changed head is exit 3.
Prints the new description, or with --json only the block's JSON. --write replaces the description with
`gh pr edit --body-file` and prints one line; it refuses when the description changed since it was read (sha256).
Exit codes: 0 done; 1 with --notes-only, a block that is missing or stale, or with --validate, an invalid block;
2 bad arguments, project.json, findings file, or a description with a malformed or repeated block or no train PRs;
3 a gh or git call failed, or the description changed since it was read; 5 the signed journal could not be read (run the check again); 4 with --security-findings, a PR to drop
(after the block is printed or written).
"""
import fnmatch
from datetime import datetime
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import types
import zipfile

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import agent_logs  # noqa: E402
import narrow_check  # noqa: E402
from train_project import effective_project, project_file, shared_argument  # noqa: E402

USAGE = ("usage: pr-metadata <pr> [--notes-only] [--write] [--json] | pr-metadata <pr> --notes-only --check | "
         "pr-metadata <pr> [--notes-only] --evidence | pr-metadata <pr> [--notes-only] --validate | "
         "pr-metadata --train <pr> [--notes-only] [--write] [--json] [--security-findings <file>] | "
         "pr-metadata <pr> [--notes-only] [--write] [--json] --assess <file>")
def project_config_path():
    try:
        return project_file(os.path.dirname(os.path.realpath(__file__)))
    except ValueError as error:
        raise ValueError("PROCESS_PROJECT_ROOT must identify an absolute project checkout") from error
SLUG = re.compile(r"[^/\s]+/[^/\s]+")
NUMBER = re.compile(r"[1-9][0-9]{0,9}")
SHA = re.compile(r"[0-9a-f]{40}")
BLAME_HEADER = re.compile(r"([0-9a-f]{40}) [0-9]+ [0-9]+(?: [0-9]+)?")
HUNK = re.compile(r"@@ -[0-9]+(?:,([0-9]+))? \+([0-9]+)(?:,([0-9]+))? @@")
TRAIN_LINE = re.compile(r"[ \t]*[-*][ \t]+#([1-9][0-9]*)[ \t]+—[ \t]+`?([0-9a-f]{7,40})`?")
REVIEW_MARKER = re.compile(r"<!-- security-review: (\{.*?\}) -->")
# What the kit reads in this file to know a hosted copy counts a recorded pass for a head whatever the default branch is
# when the PR is covered by the train's principal review (principal_covers).
SECURITY_STANDS_FOR_HEAD = True
HUMAN = re.compile(r"human:@[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?")
NOTES = ("refs/notes/agent", "refs/notes/agent-remote")
REMOTE_NOTES = ("refs/notes/agent-remote",)
RECORDED = ("wallSeconds", "activeSeconds", "tokens")
# The bounds of what a member's block may record: a time is finite and at most a year (366 days) of seconds, a token
# count at most 10**13. Nothing a session measures is larger; a value beyond them is a forgery or an error, never data.
MAX_SECONDS = 366 * 24 * 3600
MAX_TOKENS = 10 ** 13
# The notes give each session's start and every commit's time. An agent's recorded wall or active time is at most the
# span from each of its sessions' start to that session's last note, plus this tolerance for each session (the ledger
# keeps day rows, so a session's last day may run on after its last commit). What a note cannot show stays unverifiable:
# the lower bound of any time, and any token count (only MAX_TOKENS bounds it).
SPAN_TOLERANCE = 24 * 3600
DERIVED = ("role", "harness", "model", "sessions", "commits", "lines")
ATTRIBUTION_KEYS = ("contributionBand", "contributionScope", "basis", "limitations", "retained")
HARNESS_NAMES = {"claude-code": "Claude Code", "codex": "Codex", "copilot-cli": "GitHub Copilot CLI"}
SCOPE = "All retained changes in this PR"
DRAFTS = "Excludes deleted lines and discarded drafts"
SQUASHED = "History appears squashed or rebased"
NO_TOKEN = "No GitHub token: the Checks API wasn't read"
INTERMEDIATE = "Intermediate security review"
SECURITY_LABEL = "security-reviewed"
# The cells a QA table's header needs, in any order beside any others: `| Row | Command | Head | Exit | Summary |
# Result |` is QA's own form.
QA_COLUMNS = ("Row", "Head", "Result")
LEVELS = ("R0", "R1", "R2", "R3")
CEILINGS = ("C0", "C1", "C2", "C3", "C4")
CEILING_KINDS = (("C4", {"static", "targeted-test", "full-suite", "e2e", "acceptance"}),
                 ("C3", {"static", "targeted-test"}), ("C2", {"static", "full-suite"}), ("C1", {"static"}))
BANDS = ("0%", "1-24%", "25-49%", "50-74%", "75-99%", "100%", "unknown")
DOMAINS = ("user-interface", "business-logic", "api-contract", "authentication", "authorization", "personal-data",
           "regulated-data", "persistence", "infrastructure", "ci-cd", "dependencies", "cryptography", "secrets",
           "observability", "documentation", "tests")
SECURITY_REVIEWS = ("completed", "not-performed", "unknown")
KINDS = ("static", "targeted-test", "full-suite", "e2e", "security", "process", "acceptance")
SOURCES = ("check-run", "qa-row", "command")
PASSED = {"success"}
FAILED = {"failure", "cancelled", "timed_out", "action_required"}
SECURITY_DEFAULTS = {"intermediateMinLevel": "R2", "principalMinLevel": "R2", "blockAtLevel": "R3",
                     "recordAtLevel": "R2"}
LANES = ("Trivial", "Standard", "High")
# The lowest lane each risk level allows: the one definition in code of ../pr-metadata-rubric.md, "Lanes".
RISK_LANES = {"R0": "Trivial", "R1": "Standard", "R2": "High", "R3": "High"}
# A Lane line, in delivery-check's LANE form: an optional list bullet, `Lane:`, spaces or tabs, the lane word.
LANE = re.compile(r"(?m)^[ \t]*(?:[-*][ \t]+)?Lane:[ \t]*([A-Za-z]+)")
BASIS = "Agent notes and git blame at %s"
LOWER_LANE = ("Refused: PR #%d's lane %s is below %s, which risk %s requires. Raise the lane: change the task issue's "
              "Context `Lane:` line and the PR body to %s, give every new commit `Lane: %s`, and for each earlier own "
              "commit get a product-owner delivery exemption `commit <sha8> has no Lane: %s line`. "
              "See the project delivery-exemption procedure. Never lower the risk below what the diff supports.")
UNKNOWN_LANE = ("the lane is unknown: no Lane: line in the PR body, the task issue or the PR's commits; add "
                "`- Lane: <lane>` to the task issue's Context")
PLACEHOLDER = {
    "schemaVersion": 1,
    "agents": [],
    "attribution": {"contributionBand": "unknown", "contributionScope": SCOPE, "basis": "unknown",
                    "limitations": "unknown"},
    "assessments": {
        "confidence": {"level": "unknown", "assessor": "unknown", "basis": [], "limitations": []},
        "risk": {"level": "unknown", "assessor": "unknown", "domains": [], "rationale": "unknown",
                 "securityReview": "unknown"},
    },
}
FIELDS = ("number body headRefOid headRefName baseRefName baseRef { target { oid } } headRepository { nameWithOwner } state mergeCommit { oid } "
          "closingIssuesReferences(first: 10) { nodes { number body labels(first: 50) { nodes { name } } } } "
          "comments(last: 100) { nodes { body createdAt } } "
          "reviews(last: 100) { nodes { databaseId body state submittedAt author { login __typename } commit { oid } } } "
          "labels(first: 100) { nodes { name } }")
FLAGS = ("--write", "--json", "--notes-only", "--check", "--evidence", "--validate")


class BadInput(Exception):
    pass


class Failure(Exception):
    pass


# The signed journal GitHub did not serve: its own exit code, which the hosted workflow reads from here to measure again.
EXIT_JOURNAL_UNREADABLE = 5


class JournalUnreadable(Failure):
    """The signed journal could not be read, so a record in it can neither be proved nor refuted."""


class Stale(Exception):
    """A pr-metadata block that is missing or doesn't match the notes."""


def block_pattern(name):
    return re.compile(r"<!-- %s[ \t]*\r?\n(.*?)\r?\n[ \t]*-->" % re.escape(name), re.DOTALL)


PR_BLOCK = block_pattern("pr-metadata:")
TRAIN_BLOCK = block_pattern("train-metadata:")
RECORD_BLOCK = block_pattern("train-record v1")


def arguments(argv):
    """{number, train, flags, findings}; a bad combination is a BadInput."""
    rest, flags, findings = list(argv), set(), None
    expected = assess = None
    train = False
    if rest[:1] == ["--train"]:
        train, rest = True, rest[1:]
    if not rest or not NUMBER.fullmatch(rest[0]):
        raise BadInput(USAGE)
    items, index = rest[1:], 0
    while index < len(items):
        item = items[index]
        if item == "--expected-head" and expected is None and index + 1 < len(items):
            expected = items[index + 1]
            if not SHA.fullmatch(expected):
                raise BadInput("--expected-head requires a full PR head")
            index += 2
            continue
        if item == "--security-findings" and findings is None and index + 1 < len(items):
            findings, index = items[index + 1], index + 2
            continue
        if item == "--assess" and assess is None and index + 1 < len(items):
            assess, index = items[index + 1], index + 2
            continue
        if item not in FLAGS or item in flags:
            raise BadInput(USAGE)
        flags.add(item)
        index += 1
    if "--check" in flags and (train or "--notes-only" not in flags or flags & {"--write", "--json"}):
        raise BadInput(USAGE)
    reports = flags & {"--evidence", "--validate"}
    if reports and (train or len(reports) > 1 or flags & {"--write", "--json", "--check"}):
        raise BadInput(USAGE)
    if findings is not None and not train:
        raise BadInput(USAGE)
    if assess is not None and (train or reports or "--check" in flags):
        raise BadInput(USAGE)
    return {"number": int(rest[0]), "train": train, "flags": flags, "findings": findings, "expected": expected,
            "assess": assess}


def level(value):
    """The index of an R-level, or -1."""
    return LEVELS.index(value) if value in LEVELS else -1


def strings(value, name):
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise ValueError("prMetadata.%s must be a list of strings" % name)
    return value


def path_patterns(entries, prefix=""):
    """Expand explicit directory groups without changing the configured glob patterns."""
    if not isinstance(entries, list):
        raise ValueError("riskPaths entries must be lists")
    for entry in entries:
        if isinstance(entry, str) and entry:
            yield prefix + entry
        elif isinstance(entry, dict) and entry:
            for directory, children in entry.items():
                if not isinstance(directory, str) or not directory or directory.endswith("/"):
                    raise ValueError("riskPaths requires a directory without a trailing slash")
                yield from path_patterns(children, prefix + directory + "/")
        else:
            raise ValueError("riskPaths requires a glob or a directory group")


def expand_metadata(raw):
    checks = raw.get("requiredChecks", [])
    if not isinstance(checks, list):
        raise ValueError("prMetadata.requiredChecks must be a list")
    compact = "riskPaths" in raw or raw.get("agentAuthors") == "@process" or any(isinstance(c, str) for c in checks)
    if compact:
        from train_project import metadata_policy
        policy = metadata_policy()
    result = dict(raw)
    if raw.get("agentAuthors") == "@process":
        result["agentAuthors"] = policy["agentAuthors"]
    if "riskPaths" in raw:
        if "riskRules" in raw:
            raise ValueError("choose either prMetadata.riskRules or riskPaths")
        rules = []
        for table in (policy["riskPaths"], raw["riskPaths"]):
            if not isinstance(table, dict):
                raise ValueError("riskPaths must map levels to domain groups")
            for risk, groups in table.items():
                if not isinstance(groups, dict):
                    raise ValueError("riskPaths must map each domain group to paths")
                for domains, paths in groups.items():
                    rules.append({"minLevel": risk, "domains": domains.split(","), "paths": list(path_patterns(paths))})
        result["riskRules"] = rules
        result["defaultSecurityTarget"] = policy["securityTarget"]
    expanded = []
    for check in checks:
        if isinstance(check, str):
            if check not in policy["checks"]:
                raise ValueError("unknown shared PR check: " + check)
            expanded.append({"name": check, **policy["checks"][check]})
        elif isinstance(check, dict) and "results" in check:
            if set(check) != {"name", "workflow", "results"} or not isinstance(check["results"], dict) or not check["results"]:
                raise ValueError("workflow results require name, workflow and a kind-to-label mapping")
            expanded.extend({"name": check["name"], "workflow": check["workflow"], "source": "check-run",
                             "kind": kind, "label": label} for kind, label in check["results"].items())
        else:
            expanded.append(check)
    result["requiredChecks"] = expanded
    return result


def settings_of(data):
    """prMetadata with its defaults; a value of the wrong shape is a ValueError."""
    raw = data.get("prMetadata", {})
    if not isinstance(raw, dict):
        raise ValueError("prMetadata must be an object")
    raw = expand_metadata(raw)
    squash = dict({"minShare": 0.8, "minLines": 200}, **raw.get("squash", {}))
    security = dict(SECURITY_DEFAULTS, **raw.get("security", {}))
    assignment = data.get("stageTargets", {}).get("security", {})
    default_target = raw["defaultSecurityTarget"] if "riskPaths" in raw else {}
    harness = assignment.get("harness", default_target.get("harness"))
    fixed_model = assignment.get("model", security.get("intermediateModel"))
    if default_target and harness == default_target["harness"]:
        security.setdefault("intermediateModel", default_target["model"])
    if "model" in assignment:
        security["intermediateModel"] = assignment["model"]
    found = {"enforceAttribution": raw.get("enforceAttribution", False),
             "securityApprovers": strings(raw.get("securityApprovers", [data["productOwnerLogin"]]
                            if data.get("productOwnerLogin") else []), "securityApprovers"),
             "agentAuthors": strings(raw.get("agentAuthors", []), "agentAuthors"),
             "excludePaths": strings(raw.get("excludePaths", []), "excludePaths"),
             "squash": squash, "requiredChecks": raw.get("requiredChecks", []), "riskRules": raw.get("riskRules", []),
             "security": security,
             "repository": data.get("repository", {})}
    if default_target:
        # The broker can select a machine-profile override. Only project-pinned fields restrict its signed receipt.
        found["securityAssessorConstraints"] = (assignment.get("harness"), fixed_model)
    if harness is not None:
        if harness not in ("claude","codex","copilot"):
            raise ValueError("unknown project security harness")
        found["securityHarness"] = harness
    if not isinstance(found["enforceAttribution"], bool):
        raise ValueError("prMetadata.enforceAttribution must be true or false")
    if not all(isinstance(squash[k], (int, float)) and not isinstance(squash[k], bool) for k in ("minShare", "minLines")):
        raise ValueError("prMetadata.squash needs numbers minShare and minLines")
    if any(level(security.get(k)) < 0 for k in SECURITY_DEFAULTS) or \
            set(security) - set(SECURITY_DEFAULTS) - {"intermediateModel"}:
        raise ValueError("prMetadata.security's levels must be R0 to R3")
    model = security.get("intermediateModel")
    if model is not None and not (isinstance(model, str) and model):
        raise ValueError("prMetadata.security.intermediateModel must be a non-empty string")
    for entry in found["requiredChecks"] if isinstance(found["requiredChecks"], list) else [None]:
        if not (isinstance(entry, dict) and isinstance(entry.get("name"), str) and isinstance(entry.get("label"), str)
                and entry.get("kind") in KINDS and entry.get("source") in SOURCES
                and (entry["source"] != "command" or strings(entry.get("command"), "requiredChecks[].command"))):
            raise ValueError("prMetadata.requiredChecks entries need a name, label, kind and source (and a command)")
        if "workflow" in entry and (entry["source"] != "check-run" or not isinstance(entry["workflow"], str)
                or not re.fullmatch(r"\.github/workflows/[\w.-]+\.ya?ml", entry["workflow"])):
            raise ValueError("a workflow-bound check requires a .github/workflows YAML path")
    for rule in found["riskRules"] if isinstance(found["riskRules"], list) else [None]:
        if not (isinstance(rule, dict) and strings(rule.get("paths"), "riskRules[].paths")
                and all(d in DOMAINS for d in strings(rule.get("domains"), "riskRules[].domains"))
                and level(rule.get("minLevel")) >= 0):
            raise ValueError("prMetadata.riskRules entries need paths, domains from the vocabulary and a minLevel")
    streams = raw.get("streamDomains", {})
    if not isinstance(streams, dict) or not all(
            isinstance(label, str) and label.startswith("stream:")
            and all(d in DOMAINS for d in strings(value, "streamDomains[]")) for label, value in streams.items()):
        raise ValueError("prMetadata.streamDomains maps stream:* labels to domains from the vocabulary")
    found["streamDomains"] = streams
    train = data.get("train", {})
    prefix = train.get("branchPrefix") if isinstance(train, dict) else None
    if prefix is not None and not (isinstance(prefix, str) and prefix.strip()):
        raise ValueError("train.branchPrefix must be a non-empty string")
    found["trainPrefix"] = prefix
    return found


def project():
    try:
        with open(project_config_path(), encoding="utf-8") as f:
            data = effective_project(json.load(f))
        slug = data["repository"]["slug"]
        branch = data["repository"].get("defaultBranch", "main")
        if not isinstance(slug, str) or not SLUG.fullmatch(slug) or not isinstance(branch, str) or not branch:
            raise ValueError("repository.slug must be <owner>/<name>")
        settings = settings_of(data)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise BadInput("can't read project.json: %s" % error)
    return slug, branch, settings


def matches(path, pattern):
    """Whether fnmatch matches `path` with `pattern`, where each `**/` may also match no folder."""
    if fnmatch.fnmatchcase(path, pattern):
        return True
    index = pattern.find("**/")
    while index != -1:
        if matches(path, pattern[:index] + pattern[index + 3:]):
            return True
        index = pattern.find("**/", index + 1)
    return False


def any_match(path, patterns):
    return any(matches(path, pattern) for pattern in patterns)


def agent_author(author, patterns):
    return any(fnmatch.fnmatchcase(author.lower(), pattern.lower()) for pattern in patterns)


# Reads whose answer can never change, so one build may ask GitHub once and let every validator reuse it: only data
# addressed by a full commit sha (the commit, its tree or blob, a contents read pinned with `ref=<40 hex>`, a compare of
# two shas). A branch ref, a ruleset, the effective rules, or a contents read by branch name is live data: it is asked
# of GitHub on every call, because a verification that retries must see the state as it is now. A build opts in with
# PROCESS_GH_READ_CACHE (a folder of its own) AND PROCESS_BROKER_BUILD (set only by the local broker's build), and never
# inside GitHub Actions. Nothing about one pull request (its body, checks, runs, comments) is ever shared, and no
# credential is ever written: `gh auth token` is not routed through here.
_SHA = r"[0-9a-f]{40}"
_REPO = r"repos/[^/?#]+/[^/?#]+"
IMMUTABLE_READS = re.compile(r"^%s/(?:git/commits/%s|git/trees/%s|git/blobs/%s|compare/%s\.\.\.%s|contents/[^?#]*\?ref=%s)$"
                             % (_REPO, _SHA, _SHA, _SHA, _SHA, _SHA, _SHA))


def build_reads_enabled():
    """The folder this build shares immutable reads in, or None: never inside GitHub Actions, never without the marker
    only the local broker's build sets."""
    folder = os.environ.get("PROCESS_GH_READ_CACHE")
    if not folder or os.environ.get("GITHUB_ACTIONS") or os.environ.get("PROCESS_BROKER_BUILD") != "1":
        return None
    return folder


def shared_read(args):
    """The key under which this call's answer is shared within one build, or None when it must be asked every time."""
    if not build_reads_enabled():
        return None
    rest = list(args[1:])
    if args[:1] != ("api",):
        return None
    while rest and rest[0] in ("--paginate", "--slurp"):
        rest.pop(0)
    if len(rest) != 1 or not IMMUTABLE_READS.match(rest[0]):
        return None
    return hashlib.sha256(json.dumps(list(args)).encode()).hexdigest()


def shared_folder():
    folder = Path(build_reads_enabled())
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    return folder


def gh(*args, parse=True):
    """gh's parsed JSON output, or with parse=False its stdout; a failure is a Failure."""
    key = shared_read(args)
    path = None
    data = None
    if key:
        try:
            path = shared_folder() / key
            data = path.read_bytes()
        except OSError:
            data = None
    if data is None:
        try:
            done = subprocess.run(["gh", *args], capture_output=True)
        except OSError as error:
            raise Failure("can't run gh: %s" % error)
        if done.returncode != 0:
            raise Failure("gh %s failed (exit %d): %s" % (" ".join(args[:2]), done.returncode,
                                                          done.stderr.decode("utf-8", "replace").strip()))
        data = done.stdout
        if path:  # only an answer gh gave with exit 0 is kept
            try:
                scratch = path.with_name("%s.%d" % (key, os.getpid()))
                fd = os.open(scratch, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                os.replace(scratch, path)
            except OSError:
                pass
    done = types.SimpleNamespace(stdout=data)
    if not parse:
        return done.stdout
    try:
        return json.loads(done.stdout.decode("utf-8"))
    except ValueError:
        raise Failure("gh %s returned output that isn't UTF-8 JSON" % " ".join(args[:2]))


def pulls(slug, numbers, prefix=None):
    """{number: PR record} for the numbers, in one GraphQL call. With a train branch `prefix`, the same call searches
    the PRs whose head branch is under it, and each record gets them as "trains" (train_rows)."""
    owner, name = slug.split("/", 1)
    fields = " ".join("p%d: pullRequest(number: %d) { %s }" % (n, n, FIELDS) for n in sorted(set(numbers)))
    variables, search, extra = "", "", []
    if prefix is not None:
        variables = ", $search: String!"
        search = (" trains: search(query: $search, type: ISSUE, first: 50) { nodes { ... on PullRequest { "
                  "number state headRefName body } } }")
        extra = ["-f", "search=repo:%s is:pr head:%s" % (slug, prefix)]
    query = "query($owner: String!, $name: String!%s) { repository(owner: $owner, name: $name) { %s }%s }" % (
        variables, fields, search)
    value = gh("api", "graphql", "-f", "query=" + query, "-f", "owner=" + owner, "-f", "name=" + name, *extra)
    try:
        repository = value["data"]["repository"]
        found = {n: repository["p%d" % n] for n in set(numbers)}
        trains = nodes(value["data"], "trains") if prefix is not None else []
    except (KeyError, TypeError):
        raise Failure("gh api graphql returned no repository data")
    missing = sorted(n for n, pr in found.items() if not pr)
    if missing:
        raise Failure("no pull request %s in %s" % (", ".join("#%d" % n for n in missing), slug))
    for pr in found.values():
        pr["trains"] = trains
    return found


def nodes(pr, key):
    value = (pr.get(key) or {}).get("nodes") if isinstance(pr.get(key), dict) else None
    return [node for node in value or [] if isinstance(node, dict)]


# What Git says when a connection to the host was not made or was dropped before it answered.
UNREACHED = (b"Failed to connect", b"Couldn't connect", b"Could not resolve host", b"Connection refused", b"Connection reset",
             b"Connection timed out", b"Operation timed out", b"Empty reply from server",
             b"The requested URL returned error: 5", b"unexpected disconnect", b"early EOF")


def git(*args, check=True, text=True, input=None, wait=time.sleep):
    """Run git. A fetch, ls-remote or push whose connection to the host was refused or dropped is run again after a
    short wait, four times at most: one refused connection is not a host that is unavailable."""
    # Where the GitHub gateway stands in front of git it runs the command again itself, for every caller.
    for pause in ((0.2, 0.5, 1.0, 2.0, None) if args and args[0] in ("fetch", "ls-remote", "push")
                  and not os.environ.get("PROCESS_GITHUB_GATEWAY") else (None,)):
        try:
            done = subprocess.run(["git", *args], capture_output=True, text=text, input=input)
        except OSError as error:
            raise Failure("can't run git: %s" % error)
        said = done.stderr.encode("utf-8", "replace") if isinstance(done.stderr, str) else done.stderr or b""
        if not done.returncode or pause is None or not any(mark in said for mark in UNREACHED):
            break
        wait(pause)
    if check and done.returncode != 0:
        message = done.stderr if text else done.stderr.decode("utf-8", "replace")
        raise Failure("git %s failed: %s" % (args[0], message.strip()))
    return done


def has_commit(ref):
    return git("rev-parse", "--verify", "--quiet", ref + "^{commit}", check=False).returncode == 0


def fetch_notes(strict=False):
    """Fetch origin's notes into refs/notes/agent-remote. Strict: a failure is a Failure, and with no notes on origin
    a stale local copy is deleted."""
    if (os.environ.get("PROCESS_NOTES_PREFETCHED") == "1" and os.environ.get("PROCESS_BROKER_BUILD") == "1"
            and not os.environ.get("GITHUB_ACTIONS")):
        return  # the caller fetched them into this checkout once, for every pull request it validates
    if not strict:
        git("fetch", "--no-tags", "--quiet", "origin", "+refs/notes/agent:refs/notes/agent-remote", check=False)
    elif git("ls-remote", "origin", "refs/notes/agent").stdout.strip():
        git("fetch", "--no-tags", "--quiet", "origin", "+refs/notes/agent:refs/notes/agent-remote")
    else:
        git("update-ref", "-d", "refs/notes/agent-remote")


def notes(refs=NOTES):
    """{commit: newest note JSON} from the notes refs."""
    pairs = []
    for ref in refs:
        if git("rev-parse", "--verify", "--quiet", ref, check=False).returncode != 0:
            continue
        for line in git("notes", "--ref=" + ref, "list").stdout.splitlines():
            parts = line.split()
            if len(parts) == 2:
                pairs.append((parts[1], parts[0]))
    if not pairs:
        return {}
    batch = git("cat-file", "--batch", input="".join(blob + "\n" for _, blob in pairs).encode(), text=False).stdout
    found, offset = {}, 0
    for commit, _ in pairs:
        header_end = batch.index(b"\n", offset)
        size = int(batch[offset:header_end].split()[2])
        text = batch[header_end + 1:header_end + 1 + size].decode("utf-8", "replace")
        offset = header_end + 1 + size + 1
        for line in text.splitlines():
            entry = agent_logs.loads(line)
            if entry is None or not isinstance(entry.get("agent"), dict):
                continue
            best = found.get(commit)
            if best is None or str(entry.get("recordedAt") or "") > str(best.get("recordedAt") or ""):
                found[commit] = entry
    return found


def boundary(pr, default_branch):
    """The refs whose history isn't the PR's."""
    merge = (pr.get("mergeCommit") or {}).get("oid")
    if pr.get("state") == "MERGED" and merge and has_commit(merge + "^1"):
        return [merge + "^1"]
    refs = []
    for branch in (default_branch, pr.get("baseRefName")):
        ref = "refs/remotes/origin/%s" % branch
        if branch and ref not in refs and has_commit(ref):
            refs.append(ref)
    if not refs:
        raise Failure("no origin/%s to compare #%d with" % (default_branch, pr["number"]))
    return refs


def ensure_head(pr, head):
    if not has_commit(head):
        git("fetch", "--no-tags", "--quiet", "origin", "refs/pull/%d/head" % pr["number"], check=False)
    if not has_commit(head):
        raise Failure("#%d's head %s isn't in this clone" % (pr["number"], head))


def unquote(text):
    """A path as git prints it in a diff header, C-style quoted or not."""
    if not (len(text) >= 2 and text.startswith('"') and text.endswith('"')):
        return text
    body, out, index = text[1:-1], bytearray(), 0
    escapes = {"n": 10, "t": 9, '"': 34, "\\": 92, "a": 7, "b": 8, "f": 12, "r": 13, "v": 11}
    while index < len(body):
        char = body[index]
        if char == "\\" and index + 1 < len(body):
            following = body[index + 1]
            if following in "01234567":
                out.append(int(body[index + 1:index + 4], 8) & 0xFF)
                index += 4
                continue
            out.append(escapes.get(following, ord(following) & 0xFF))
            index += 2
            continue
        out += char.encode("utf-8")
        index += 1
    return out.decode("utf-8", "replace")


def added_ranges(base, head):
    """{path at head: [(first line, count)]} of the lines the diff from `base` to `head` adds."""
    out = git("-c", "core.quotePath=false", "diff", "-U0", "-M", "--no-color", "--no-ext-diff", "--src-prefix=a/",
              "--dst-prefix=b/", base, head).stdout
    ranges, path, pending = {}, None, 0
    for line in out.split("\n"):
        if pending > 0 and line[:1] in ("+", "-"):
            pending -= 1
            continue
        if line.startswith("\\"):
            continue
        pending = 0
        if line.startswith("+++ "):
            target = unquote(line[4:])
            path = target[2:] if target.startswith("b/") else None
        elif line.startswith("diff --git "):
            path = None
        elif line.startswith("@@ "):
            match = HUNK.match(line)
            if not match:
                continue
            old, start, new = int(match.group(1) or 1), int(match.group(2)), int(match.group(3) or 1)
            pending = old + new
            if path is not None and new > 0:
                ranges.setdefault(path, []).append((start, new))
    return ranges


def changed_paths(base, head):
    """Every path the diff touches: added, changed, deleted, and both sides of a rename or copy."""
    out = git("diff", "--name-status", "-z", "-M", base, head).stdout.split("\0")
    paths, index = set(), 0
    while index < len(out):
        status = out[index]
        index += 1
        if not status:
            continue
        count = 2 if status[:1] in ("R", "C") else 1
        paths.update(out[index:index + count])
        index += count
    return sorted(paths)


def blame_counts(head, ranges, commits):
    """{path: {commit: retained lines}} of the added ranges at `head`, for the given commits."""
    counts = {}
    for path in sorted(ranges):
        spans = []
        for start, size in ranges[path]:
            spans += ["-L", "%d,+%d" % (start, size)]
        by_commit = counts.setdefault(path, {})
        for line in git("blame", "--line-porcelain", *spans, head, "--", path).stdout.split("\n"):
            match = BLAME_HEADER.fullmatch(line)
            if match and match.group(1) in commits:
                by_commit[match.group(1)] = by_commit.get(match.group(1), 0) + 1
    return counts


def split_excluded(ranges, settings):
    """(kept ranges, excluded paths, the exclude globs that matched)."""
    globs = settings["excludePaths"]
    excluded = sorted(path for path in ranges if any_match(path, globs))
    used = [glob for glob in globs if any(matches(path, glob) for path in excluded)]
    return {p: r for p, r in ranges.items() if p not in excluded}, excluded, used


def slug_id(raw):
    return re.sub(r"[^a-z0-9.]+", "-", raw.lower()).strip("-")


def agent_id(entry):
    agent = entry["agent"]
    return slug_id("%s-%s-%s" % (agent.get("role") or "unknown", agent.get("harness") or "unknown",
                                 agent.get("model") or "unknown"))


def band(agent_lines, human_lines, noted):
    total = agent_lines + human_lines
    if not noted or total == 0:
        return "unknown"
    if agent_lines == 0:
        return "0%"
    if human_lines == 0:
        return "100%"
    share = agent_lines / total
    for limit, name in ((0.25, "1-24%"), (0.5, "25-49%"), (0.75, "50-74%")):
        if share < limit:
            return name
    return "75-99%"


def ledger_rows(sessions, first_day, last_day):
    """The ledger rows of (harness, session) pairs on the days from first_day to last_day."""
    folder = os.path.join(agent_logs.state_dir(), "ledger")
    found = []
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return found
    for name in names:
        day = name[:-len(".jsonl")]
        if not name.endswith(".jsonl") or not agent_logs.DAY.fullmatch(day) or not first_day <= day <= last_day:
            continue
        with open(os.path.join(folder, name), encoding="utf-8") as f:
            for line in f:
                row = agent_logs.loads(line)
                if row is not None and (row.get("harness"), row.get("session")) in sessions:
                    found.append(row)
    return found


def add_tokens(into, more):
    if more is None:
        return into
    into = dict(into or agent_logs.zero_tokens())
    for key in agent_logs.TOKEN_KEYS:
        into[key] = (into.get(key) or 0) + (more.get(key) or 0)
    return into


def add(a, b):
    """The sum of two recorded numbers (None is no measure). A sum that would not be finite is not taken: the train
    carries what it had, so no arithmetic of a train can raise or write Infinity."""
    if a is None or b is None:
        return b if a is None else a
    try:
        total = a + b
    except OverflowError:
        return a
    return total if math.isfinite(total) else a


def agents_of(commits, found, ledger=True):
    """The computed agents of the PR's noted commits, by id; without `ledger` no ledger file is read."""
    groups = {}
    for commit in commits:
        entry = found.get(commit)
        if entry is None:
            continue
        groups.setdefault(agent_id(entry), []).append(entry)
    agents = {}
    for ident, entries in sorted(groups.items()):
        agent = entries[0]["agent"]
        harness = agent.get("harness") or "unknown"
        sessions = sorted({(e.get("session") or {}).get("id") for e in entries} - {None})
        starts = [(e.get("session") or {}).get("started") or e.get("recordedAt") or "" for e in entries]
        ends = [e.get("recordedAt") or "" for e in entries]
        rows = ledger_rows({(harness, s) for s in sessions}, min(starts)[:10], max(ends)[:10]) if ledger else []
        lines = {"added": sum(int((e.get("lines") or {}).get("added") or 0) for e in entries),
                 "removed": sum(int((e.get("lines") or {}).get("removed") or 0) for e in entries)}
        if rows:
            wall = sum(r.get("wallSeconds") or 0 for r in rows)
            active = sum(r.get("activeSeconds") or 0 for r in rows)
            tokens = None
            for row in rows:
                tokens = add_tokens(tokens, row.get("tokens"))
        else:
            wall, tokens = None, None
            latest = {}
            for e in entries:
                session = e.get("session") or {}
                value = session.get("activeSecondsAtCommit")
                if isinstance(value, (int, float)):
                    latest[session.get("id")] = max(latest.get(session.get("id"), 0), value)
            active = sum(latest.values()) if latest else None
        agents[ident] = {"id": ident, "role": agent.get("role") or "unknown",
                         "harness": HARNESS_NAMES.get(harness, harness), "model": agent.get("model") or "unknown",
                         "sessions": sessions, "commits": len(entries), "wallSeconds": wall, "activeSeconds": active,
                         "tokens": tokens, "lines": lines}
    return agents


def moment(text):
    """Seconds since the epoch of an ISO time in a note, or None."""
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def ceilings_of(commits, found, ledger=False):
    """{agent id: the most seconds of wall or active time its notes allow, or None when a session's start or a note's time
    is not readable}: for each session the span from its start to its last note, plus SPAN_TOLERANCE. With `ledger` it is never
    below the time the ledger gives the agent (agents_of): the writer's own value is always within its bound."""
    groups = {}
    for commit in commits:
        entry = found.get(commit)
        if entry is not None:
            groups.setdefault(agent_id(entry), []).append(entry)
    ceilings = {}
    for ident, entries in groups.items():
        spans, readable = {}, True
        for entry in entries:
            session = entry.get("session") or {}
            start, end = moment(session.get("started")), moment(entry.get("recordedAt"))
            if session.get("id") is None or start is None or end is None:
                readable = False
                break
            low, high = spans.get(session["id"], (start, end))
            spans[session["id"]] = (min(low, start), max(high, end))
        ceilings[ident] = sum(max(0, high - low) + SPAN_TOLERANCE for low, high in spans.values()) if readable else None
    if ledger:
        for ident, agent in agents_of(commits, found, True).items():
            if ceilings.get(ident) is not None:
                ceilings[ident] = max(ceilings[ident], *(seconds(agent.get(key)) or 0 for key in ("wallSeconds", "activeSeconds")))
    return ceilings


def beyond_notes(entry, ceiling):
    """The time fields of an agent entry that exceed what its notes allow (ceilings_of)."""
    if ceiling is None or not isinstance(entry, dict):
        return []
    return [key for key in ("wallSeconds", "activeSeconds") if (seconds(entry.get(key)) or 0) > ceiling]


def numstat(commit):
    """{"added", "removed"} text lines of one commit."""
    lines = {"added": 0, "removed": 0}
    for row in git("show", "--numstat", "--format=", commit).stdout.splitlines():
        parts = row.split("\t")
        if len(parts) >= 3 and parts[0].isdigit() and parts[1].isdigit():
            lines["added"] += int(parts[0])
            lines["removed"] += int(parts[1])
    return lines


def author_agents(commits, found, settings):
    """The agents of the PR's agentAuthors commits that have no note, by id: one per author name."""
    groups = {}
    for commit, author in sorted(commits.items()):
        if commit not in found and agent_author(author, settings["agentAuthors"]):
            groups.setdefault(author.rsplit(" <", 1)[0], []).append(commit)
    agents = {}
    for name, shas in sorted(groups.items()):
        lines = {"added": 0, "removed": 0}
        for sha in shas:
            for key, value in numstat(sha).items():
                lines[key] += value
        ident = slug_id("unknown-%s-unknown" % name)
        agents[ident] = {"id": ident, "role": "unknown", "harness": name, "model": "unknown", "sessions": [],
                         "commits": len(shas), "wallSeconds": None, "activeSeconds": None, "tokens": None,
                         "lines": lines}
    return agents


def agent_commits(commits, found, settings):
    """The commits that are an agent's: noted, or by an agentAuthors author."""
    return {c for c, author in commits.items() if c in found or agent_author(author, settings["agentAuthors"])}


def pr_commits(pr, head, default_branch):
    """({the PR's commit: "Name <email>"}, the merge base of `head` and its boundary)."""
    ensure_head(pr, head)
    refs = boundary(pr, default_branch)
    commits = {}
    for line in git("log", "--format=%H%x00%an <%ae>", head, "--not", *refs).stdout.splitlines():
        sha, _, author = line.partition("\0")
        if SHA.fullmatch(sha):
            commits[sha] = author
    return commits, git("merge-base", head, refs[0]).stdout.strip()


def retained_from(counts, commits, agentic, enforce):
    """(retained counts, {path: counts}, {commit: lines}, whether the band is computed) for the commits, from blame
    counts that may cover more commits than `commits`."""
    signal = any(c in agentic for c in commits)
    retained = {"agentLines": 0, "humanLines": 0, "unattributedLines": 0, "totalLines": 0}
    files, by_commit = {}, {}
    for path, per_commit in sorted(counts.items()):
        totals = {"agentLines": 0, "humanLines": 0, "unattributedLines": 0}
        for commit, lines in per_commit.items():
            if commit not in commits:
                continue
            key = "agentLines" if commit in agentic else "humanLines" if signal or enforce else "unattributedLines"
            totals[key] += lines
            retained[key] += lines
            retained["totalLines"] += lines
            by_commit[commit] = by_commit.get(commit, 0) + lines
        if any(totals.values()):
            files[path] = totals
    return retained, files, by_commit, signal or enforce


def contribution(pr, head, default_branch, found, settings, ledger=True, bound=None):
    """The agents, attribution and attribution evidence of a PR at `head`."""
    commits, base = pr_commits(pr, head, default_branch)
    ranges, excluded, globs = split_excluded(added_ranges(base, head), settings)
    agentic = agent_commits(commits, found, settings)
    retained, files, by_commit, counted = retained_from(blame_counts(head, ranges, commits), commits, agentic,
                                                        settings["enforceAttribution"])
    share = max(by_commit.values()) / retained["totalLines"] if retained["totalLines"] else 0.0
    squash = settings["squash"]
    squashed = bool(by_commit) and share >= squash["minShare"] and max(by_commit.values()) >= squash["minLines"]
    agents = agents_of(commits, found, ledger)
    for ident, agent in author_agents(commits, found, settings).items():
        agents.setdefault(ident, agent)
    limitations = [DRAFTS] + ["Excludes " + path for path in excluded] + ([SQUASHED] if squashed else [])
    attribution = {"contributionBand": band(retained["agentLines"], retained["humanLines"], counted),
                   "contributionScope": SCOPE + (" except " + ", ".join(globs) if globs else ""),
                   "basis": BASIS % head[:12], "limitations": "; ".join(limitations),
                   "retained": retained}
    return {"commits": commits, "base": base, "agents": agents, "ceilings": ceilings_of(commits, found, ledger if bound is None else bound), "attribution": attribution, "files": files,
            "excluded": excluded, "squashed": squashed, "share": round(share, 4)}


def risk_floor(paths, settings):
    """(floor level, domains, matched rules) of the changed paths."""
    floor, domains, matched = 0, set(), []
    for rule in settings["riskRules"]:
        hits = [path for path in paths if any_match(path, rule["paths"])]
        if hits:
            floor = max(floor, level(rule["minLevel"]))
            domains.update(rule["domains"])
            matched.append({"paths": rule["paths"], "domains": rule["domains"], "minLevel": rule["minLevel"],
                            "files": hits})
    return LEVELS[floor], sorted(domains), matched


def stream_domains(pr, settings):
    """{stream label: domains} of the closing tasks' stream:* labels that prMetadata.streamDomains maps."""
    found = {}
    for issue in nodes(pr, "closingIssuesReferences"):
        for node in nodes(issue, "labels"):
            name = node.get("name")
            if name in settings["streamDomains"]:
                found[name] = settings["streamDomains"][name]
    return found


def domain_sources(matched, streams):
    """{domain: [the rule globs and stream labels that give it]}."""
    sources = {}
    for rule in matched:
        for domain in rule["domains"]:
            sources.setdefault(domain, []).extend(g for g in rule["paths"] if g not in sources.get(domain, []))
    for label, domains in sorted(streams.items()):
        for domain in domains:
            sources.setdefault(domain, []).append(label)
    return {domain: sources[domain] for domain in sorted(sources)}


def token_available():
    try:
        return bool(gh("auth", "token", parse=False).strip())
    except Failure:
        return False


def trusted_security_check(slug, head, run, workflows):
    """Authenticate hosted CodeQL evidence independently of the check's display name."""
    if run.get("head_sha") != head:
        return False
    app = (run.get("app") or {}).get("id")
    if run.get("name") == "CodeQL":
        return app == 57789  # GitHub Advanced Security
    if app != 15368 or not fnmatch.fnmatchcase(run.get("name", ""), "Analyze (*)"):
        return False
    prefix = "https://github.com/" + slug + "/actions/runs/"
    match = re.fullmatch(re.escape(prefix) + r"([1-9][0-9]*)/job/([1-9][0-9]*)", run.get("details_url") or "")
    if not match or str(run.get("id")) != match[2]:
        return False
    if match[1] not in workflows:
        workflows[match[1]] = gh("api", "repos/%s/actions/runs/%s" % (slug, match[1]))
    workflow = workflows[match[1]]
    return (workflow.get("event") == "dynamic" and workflow.get("head_sha") == head
            and (workflow.get("repository") or {}).get("full_name") == slug
            and workflow.get("path") in ("dynamic/github-code-scanning/codeql", "dynamic/github-code-quality/codeql")
            and bool(workflow.get("check_suite_id"))
            and workflow["check_suite_id"] == (run.get("check_suite") or {}).get("id"))


def check_runs(slug, head, security_names):
    """{name: the newest run's result} of the head's check runs, one Checks API call per page of 100."""
    runs, page = [], 1
    while True:
        value = gh("api", "repos/%s/commits/%s/check-runs?per_page=100&page=%d" % (slug, head, page))
        batch = value.get("check_runs") if isinstance(value, dict) else None
        batch = [run for run in batch or [] if isinstance(run, dict) and isinstance(run.get("name"), str)]
        runs += batch
        if len(batch) < 100:
            break
        page += 1
    newest, workflows = {}, {}
    for run in runs:
        if any(fnmatch.fnmatchcase(run["name"], name) for name in security_names) and not trusted_security_check(slug, head, run, workflows):
            continue
        best = newest.get(run["name"])
        if best is None or str(run.get("started_at") or "") >= str(best.get("started_at") or ""):
            newest[run["name"]] = run
    results = {}
    for name, run in newest.items():
        conclusion = run.get("conclusion") if run.get("status") == "completed" else None
        results[name] = "passed" if conclusion in PASSED else "failed" if conclusion in FAILED else "not run"
    return results


def workflow_jobs(slug, default_branch, head, number, path):
    """Read this PR's job results from the configured workflow at its trusted definition."""
    from urllib.parse import quote
    prefix = f"repos/{slug}"
    definition = f"{prefix}/contents/{path}?ref="
    trusted = gh("api", definition + quote(default_branch, safe="")).get("sha")
    if not trusted or gh("api", definition + head).get("sha") != trusted:
        return {}
    pr = gh("api", f"{prefix}/pulls/{number}")
    base = pr.get("base") or {}
    if (pr.get("head") or {}).get("sha") != head or not base.get("ref"):
        return {}
    endpoint = f"{prefix}/actions/workflows/{path.split('/')[-1]}/runs?event=pull_request&head_sha={head}&per_page=100"
    candidates = []
    for run in gh("api", endpoint)["workflow_runs"]:
        if (run.get("head_sha") != head or run.get("event") != "pull_request" or run.get("path") != path
                or (run.get("head_repository") or {}).get("full_name") != slug):
            continue
        if pr.get("merged") and run.get("pull_requests") == []:
            candidates.append((run, None))
        for item in run.get("pull_requests", []):
            run_base = item.get("base") or {}
            sha = run_base.get("sha") or ""
            if (item.get("number") == number and (item.get("head") or {}).get("sha") == head
                    and run_base.get("ref") == base["ref"] and re.fullmatch(r"[0-9a-f]{40}", sha)
                    and (pr.get("merged") or sha == base.get("sha"))):
                candidates.append((run, sha))
    if not candidates:
        return {}
    latest, tested_base = max(candidates, key=lambda item: (item[0]["run_number"], item[0]["run_attempt"]))
    if tested_base and gh("api", definition + tested_base).get("sha") != trusted:
        return {}
    def verified_merge(sha):
        parents = gh("api", f"{prefix}/git/commits/{sha}").get("parents", [])
        if len(parents) != 2 or parents[1].get("sha") != head:
            return False
        origin = parents[0].get("sha", "")
        if tested_base is None:
            # GitHub can clear run.pull_requests after merge. Anchor the source
            # base to the target branch's parent immediately before integration.
            integrated = pr.get("merge_commit_sha") or ""
            if not all(re.fullmatch(r"[0-9a-f]{40}", ref) for ref in (origin, integrated)):
                return False
            target = gh("api", f"{prefix}/git/commits/{integrated}").get("parents", [])
            if not target or gh("api", definition + origin).get("sha") != trusted:
                return False
            status = gh("api", f"{prefix}/compare/{origin}...{target[0]['sha']}").get("status")
            if status not in ("ahead", "identical"):
                return False
        elif origin != tested_base:
            return False
        return gh("api", definition + sha).get("sha") == trusted
    merge = None if pr.get("merged") else pr.get("merge_commit_sha") or ""
    if merge is not None and (not re.fullmatch(r"[0-9a-f]{40}", merge) or not verified_merge(merge)):
        return {}
    run_id, attempt = latest["id"], latest["run_attempt"]
    endpoint = f"{prefix}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100"
    results = {}
    page = 1
    while True:
        batch = gh("api", endpoint + f"&page={page}")["jobs"]
        for job in batch:
            name = job["name"]
            if (job.get("run_id"), job.get("run_attempt"), job.get("head_sha")) != (run_id, attempt, head):
                raise BadInput("Actions returned a job outside its requested workflow attempt")
            if name in results:
                raise BadInput("workflow job names must identify one job per attempt")
            conclusion = job.get("conclusion") if job.get("status") == "completed" else None
            if conclusion in PASSED or tested_base is None:
                checked_out = checkout_commits(slug, run_id, attempt, job, number if tested_base is None else None)
                matched = merge in checked_out if merge is not None else any(verified_merge(sha) for sha in checked_out)
                if not matched:
                    conclusion = None
            results[name] = "passed" if conclusion in PASSED else "failed" if conclusion in FAILED else "not run"
        if len(batch) < 100:
            return results
        page += 1


def checkout_commits(slug, run_id, attempt, job, number=None):
    """Read the runner's checkout-step archive member for this exact job attempt."""
    steps = [s for s in job.get("steps", []) if s.get("conclusion") == "success"
             and re.fullmatch(r"Run actions/checkout@[A-Za-z0-9._-]+", s.get("name", ""))]
    if len(steps) != 1 or type(steps[0].get("number")) is not int or "/" in job["name"]:
        return set()
    step = steps[0]
    member = f"{job['name']}/{step['number']}_{step['name'].replace('/', '_')}.txt"
    try:
        data = gh("api", f"repos/{slug}/actions/runs/{run_id}/attempts/{attempt}/logs", parse=False)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            occurrences = archive.namelist().count(member)
            if occurrences > 1:
                return set()
            log = archive.read(member) if occurrences else combined_checkout_step(archive, job, step)
    except (Failure, zipfile.BadZipFile):
        return set()
    lines = log.decode("utf-8", "replace").splitlines()
    commits = set()
    fetched = set()
    for command, output in zip(lines, lines[1:]):
        if number is not None and "[command]" in command:
            ref = re.search(r"/git .*\bfetch\b.* \+([0-9a-f]{40}):refs/remotes/pull/" + str(number) + r"/merge$", command)
            if ref:
                fetched.add(ref[1])
        sha = re.search(r"Z ([0-9a-f]{40})$", output)
        if command.endswith("/git log -1 --format=%H") and sha:
            commits.add(sha[1])
    return commits if number is None else commits & fetched


def combined_checkout_step(archive, job, checkout):
    """Older archives can retain only the combined runner log. Isolate the first action
    between two runner headers whose timestamps agree with the Jobs API."""
    steps = job["steps"]
    index = steps.index(checkout)
    if (index + 1 >= len(steps) or [s["name"] for s in steps[:index]] not in
            (["Set up job"], ["Set up job", "Initialize containers"])):
        return b""
    following = steps[index + 1]
    if not re.fullmatch(r"Run [\w.-]+/[\w./-]+@[\w.-]+", following["name"]):
        return b""
    members = [name for name in archive.namelist() if re.fullmatch(r"\d+_" + re.escape(job["name"]) + r"\.txt", name)]
    if len(members) != 1:
        return b""
    lines = archive.read(members[0]).decode("utf-8-sig", "replace").splitlines()
    bounds = []
    for step in (checkout, following):
        stamp = step.get("started_at") or ""
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", stamp):
            return b""
        pattern = re.compile(re.escape(stamp[:-1]) + r"(?:\.\d+)?Z ##\[group\]" + re.escape(step["name"]))
        matches = [i for i, line in enumerate(lines) if pattern.fullmatch(line)]
        if len(matches) != 1:
            return b""
        bounds.append(matches[0])
    return "\n".join(lines[bounds[0]+1:bounds[1]]).encode()


def cells(line):
    text = line.strip()
    if len(text) < 2 or not text.startswith("|") or not text.endswith("|"):
        return None
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", text[1:-1])]


def outcome(result):
    """A QA or matrix Result: passed when it starts PASS, failed when it starts FAIL, else not run."""
    return "passed" if result.startswith("PASS") else "failed" if result.startswith("FAIL") else "not run"


def qa_columns(header):
    """(Row, Head, Result) column indexes of a QA table's header row (QA_COLUMNS' cells, each once, in any order, with
    any others), or None."""
    if header is None or any(header.count(name) != 1 for name in QA_COLUMNS):
        return None
    return tuple(header.index(name) for name in QA_COLUMNS)


def signed_narrow(slug, default_branch, number, head, base, digest=None, *, read=None):
    """Whether the project's signed journal (signed_project_state: the process-state branch, its signature checked against
    the allowed-signers file on the default branch) holds the narrow-correction record of PR #`number`: this head, from
    `base`, with `digest` as the seal of its last entry, and the record still stands by the runtime's own validation
    (narrow_check.valid: sealed chain, caps, and conformance and QA still approving `base`); a record the runtime would
    drop proves nothing here. The block in a description is only a claim; this is the proof, and the same mechanism the
    principal review's evidence uses. A journal that reads and does not hold the record, or does not verify, proves
    nothing (False); one GitHub failed to serve three times is a Failure, so the check is run again, not failed."""
    try:
        _, state = (read or signed_project_state)(slug, default_branch)
        for key, task in (state.get("tasks") or {}).items():
            record, published = task.get("narrow"), task.get("publication") or {}
            entries = record.get("entries") if isinstance(record, dict) else None
            if (isinstance(entries, list) and entries and record.get("head") == head and record.get("base") == base
                    and published.get("pr") == number
                    and (digest is None or (isinstance(entries[-1], dict) and entries[-1].get("digest") == digest))
                    and narrow_check.valid(state, key, task, head)):
                return True
    except BadInput as error:
        if isinstance(error.__cause__, Failure):
            raise JournalUnreadable("the signed journal could not be read to prove the narrow correction: %s" % error) from error
        return False
    except (AttributeError, TypeError, KeyError):
        return False
    return False


def narrow_base(pr, head, slug=None, default_branch="main"):
    """[the head whose QA rows stand for `head`] when `head` is recorded as a narrow correction of an ancestor. The
    process's own --assess record (pr["narrowCorrection"], set from its sealed record) counts at once. A record read from
    the description's block is a claim anyone who can edit the description can write, so it counts only when the signed
    journal holds the same record (signed_narrow); a hand-written block gains nothing."""
    record, proven = pr.get("narrowCorrection"), True
    if record is None:
        proven = False
        try:
            _, meta = blocks(pr.get("body") or "", PR_BLOCK, "pr-metadata")
        except BadInput:
            return []
        record = (meta or {}).get("narrowCorrection")
    if (not isinstance(record, dict) or record.get("head") != head or not isinstance(record.get("base"), str)
            or not SHA.fullmatch(record["base"]) or record["base"] == head
            or not is_ancestor(record["base"], head, pr.get("number") or 0)):
        return []
    if not proven and not (slug and signed_narrow(slug, default_branch, pr.get("number"), head, record["base"],
                                                    record.get("digest"))):
        return []
    return [record["base"]]


def qa_rows(pr, head, slug=None, default_branch="main"):
    """{row id: result} of the QA tables' rows at `head`, in the description, then the comments and reviews in time
    order (a comment's createdAt, a review's submittedAt); the newest wins. A row counts only with as many cells as
    its table's header."""
    rows = {}
    heads = {head, *narrow_base(pr, head, slug, default_branch)}
    posted = [(str(node.get("createdAt") or ""), node) for node in nodes(pr, "comments")] + \
        [(str(node.get("submittedAt") or ""), node) for node in nodes(pr, "reviews")]
    texts = [pr.get("body") or ""] + [node.get("body") or "" for _, node in sorted(posted, key=lambda pair: pair[0])]
    for text in texts:
        lines = text.splitlines()
        index = 0
        while index < len(lines):
            header = cells(lines[index])
            columns = qa_columns(header)
            index += 1
            if columns is None:
                continue
            while index < len(lines) and cells(lines[index]) is not None:
                row = cells(lines[index])
                index += 1
                if len(row) == len(header) and row[columns[1]].strip("`") in heads:
                    rows[row[columns[0]]] = outcome(row[columns[2]])
    return rows


def is_ancestor(commit, descendant, pr_number):
    """Whether `commit` is an ancestor of `descendant`; a `descendant` missing here is fetched from PR
    #`pr_number`'s head first, and one still missing is no."""
    if not has_commit(descendant):
        git("fetch", "--no-tags", "--quiet", "origin", "refs/pull/%d/head" % pr_number, check=False)
    return has_commit(descendant) and git("merge-base", "--is-ancestor", commit, descendant,
                                          check=False).returncode == 0


def train_rows(pr, head, settings):
    """{matrix row id: result} of the PR's train record. The train PR is the newest open or merged PR (the search
    pulls() made) whose head branch starts with train.branchPrefix and whose record has an `included` entry for this
    PR at `head`. Its matrix rows count when the record's last matrix run is at the record's head and `head` is an
    ancestor of that run's head; any other train result doesn't."""
    prefix = settings.get("trainPrefix")
    candidates = [train for train in pr.get("trains") or [] if isinstance(train, dict)
                  and train.get("state") in ("OPEN", "MERGED") and isinstance(train.get("number"), int)
                  and prefix and str(train.get("headRefName") or "").startswith(prefix)]
    for train in sorted(candidates, key=lambda t: t["number"], reverse=True):
        try:
            _, record = blocks(train.get("body") or "", RECORD_BLOCK, "train-record")
        except BadInput:
            continue
        if not record or not any(isinstance(item, dict) and item.get("pr") == pr["number"] and item.get("head") == head
                                 for item in record.get("included") or []):
            continue
        runs = [run for run in record.get("runs") or [] if isinstance(run, dict) and run.get("kind") == "matrix"]
        run_head = runs[-1].get("head") if runs else None
        if not (isinstance(run_head, str) and SHA.fullmatch(run_head) and run_head == record.get("head")
                and is_ancestor(head, run_head, train["number"])):
            return {}
        return {row["id"]: outcome(str(row.get("result") or "")) for row in record.get("matrix") or []
                if isinstance(row, dict) and isinstance(row.get("id"), str)}
    return {}


def closing_issue(pr):
    issues = [node.get("number") for node in nodes(pr, "closingIssuesReferences")]
    return issues[0] if len(issues) == 1 and isinstance(issues[0], int) else None


def run_command(entry, pr, root):
    """(result, exit code or None) of a command entry."""
    issue, argv = closing_issue(pr), []
    for arg in entry["command"]:
        if "<issue>" in arg and issue is None:
            return "not run", None
        argv.append(arg.replace("<pr>", str(pr["number"])).replace("<issue>", str(issue)))
    try:
        argv = [shared_argument(word) for word in argv]
        done = subprocess.run(argv, cwd=root, capture_output=True, timeout=1800)
    except (OSError, ValueError, subprocess.SubprocessError):
        return "not run", None
    if done.returncode == 0:
        return "passed", 0
    if done.returncode == 2:
        return ("not run" if entry["kind"] == "acceptance" else "failed"), 2
    return "not run", done.returncode


def recorded_result(entry, pr, head):
    """(result, None) of a command entry on a merged PR: the one its own block recorded at `head`, which set-status
    writes at the last head before the merge ("<label> passed" in confidence.basis, "<label> failed" in its
    limitations), else not run. A command checks the PR as it is now, and delivery-check on a merged PR finds its head
    in main's history and fails it, so it isn't run."""
    try:
        _, value = blocks(pr.get("body") or "", PR_BLOCK, "pr-metadata")
    except BadInput:
        value = None
    if value is None or field(value, "attribution.basis") != BASIS % head[:12]:
        return "not run", None
    basis, limitations = field(value, "assessments.confidence.basis"), field(value, "assessments.confidence.limitations")
    if isinstance(basis, list) and "%s passed" % entry["label"] in basis:
        return "passed", None
    if isinstance(limitations, list) and "%s failed" % entry["label"] in limitations:
        return "failed", None
    return "not run", None


def referenced_task_scope(slug, issue, body, task):
    description = re.sub(r"<!--\s*pr-metadata:.*?(?:-->|\Z)", " ", body or "", flags=re.DOTALL)
    if (task.get("number") != issue or task.get("pull_request") or (task.get("type") or {}).get("name") != "Task"
            or task.get("state") != "open" or not task.get("body") or not task.get("title")
            or not re.search(rf"(?<![\w/#-])(?:{re.escape(slug)})?#{issue}(?!\d)", description, re.I)):
        return None
    return {"number":issue, "title":task["title"], "body":task["body"]}


def scope_digest(scope):
    return hashlib.sha256(json.dumps(scope,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def principal_covers(floor, security):
    """Whether a PR whose risk floor is `floor` gets its own principal review on a train: its floor is a level at or above
    security.principalMinLevel. The one definition the kit and this copy share. A floor or a level that is not a known
    one is not covered: whatever cannot be decided here is decided on the strict side."""
    merged = dict(SECURITY_DEFAULTS, **(security if isinstance(security, dict) else {}))
    return level(floor) >= 0 and level(merged.get("principalMinLevel")) >= 0 and level(floor) >= level(merged["principalMinLevel"])


def recorded_security_review(state, pr, head, review, marker, read_task=None, covered=False):
    # An existing PR the process adopted keeps its receipt on its inventory entry, not on a registered Task.
    for work in (*state.get("tasks", {}).values(), *state.get("jobs", {}).values(),
                 *state.get("migrationInventory", {}).values()):
        receipt = work.get("securityReview") or {}
        if (type(review.get("databaseId")) is not int or receipt.get("review") != review["databaseId"]
                or receipt.get("head") != head or receipt.get("verdict") != marker["verdict"]
                or receipt.get("assessor") != marker.get("assessor")):
            continue
        action = state["actions"].get(receipt.get("action")) or {}
        # A pass stands for the head it reviewed whatever the default branch is now when the PR is covered by the
        # train's principal review: the base it was made on is recorded by the receipt and its action alike, and is
        # not compared with the live one. A PR the principal review does not cover counts the pass only on the default
        # branch head it was made on. A new head carries no receipt, so it is reviewed again.
        made = action.get("reviewBase")
        live_base = ((pr.get("baseRef") or {}).get("target") or {}).get("oid")
        if (not isinstance(made, str) or not re.fullmatch("[0-9a-f]{40}", made) or receipt.get("base") != made
                or action.get("issue") != receipt.get("issue")
                or (not covered and made != live_base)):
            continue
        if action.get("slot","").startswith("task-pr-security/") or "reviewScope" in action:
            issue = action.get("issue")
            if type(issue) is not int or not read_task:
                continue
            scope = referenced_task_scope(state["project"],issue,pr.get("body"),read_task(issue))
            if scope is None or scope_digest(scope) != action.get("reviewScope"):
                continue
        if (action.get("stage") == "security" and action.get("status") == "settled"
                and action.get("pr") == pr["number"] and action.get("head") == head
                and (action.get("disposition") == "approved") == (marker["verdict"] == "pass")):
            return True
    return False


def intermediate_review(pr, head, settings, covered=False):
    """Return the newest authenticated intermediate verdict on the head and any ignored markers."""
    model = settings["security"].get("intermediateModel")
    expected = "%s:%s" % (settings.get("securityHarness","codex"),model) if model else None
    found, ignored = {"verdict": "not run", "assessor": None}, []
    signed = None
    for review in sorted(nodes(pr, "reviews"), key=lambda r: (r.get("submittedAt") or "", r.get("databaseId") or 0)):
        if (review.get("commit") or {}).get("oid") != head or review.get("state") != "COMMENTED":
            continue
        for match in REVIEW_MARKER.finditer(review.get("body") or ""):
            try:
                marker = json.loads(match.group(1))
            except ValueError:
                continue
            if not (isinstance(marker, dict) and marker.get("level") == "intermediate" and
                    marker.get("verdict") in ("pass", "fail")):
                continue
            assessor = marker.get("assessor")
            trusted = False
            eligible = isinstance(assessor, str) and bool(assessor) and (not expected or assessor == expected)
            if "securityAssessorConstraints" in settings and isinstance(assessor, str):
                pinned_harness, pinned_model = settings["securityAssessorConstraints"]
                source, _, identifier = assessor.partition(":")
                eligible = (source in ("claude", "codex", "copilot") and bool(identifier)
                            and (not pinned_harness or source == pinned_harness)
                            and (not pinned_model or identifier == pinned_model))
            if type(review.get("databaseId")) is int and eligible:
                repo = settings["repository"]
                if signed is None:
                    try:
                        _, signed = signed_project_state(repo["slug"], repo.get("defaultBranch", "main"))
                    except BadInput:
                        if not human_approval(pr, settings):
                            raise
                        signed = {}
                trusted = recorded_security_review(signed, pr, head, review, marker,
                    lambda issue: gh("api",f"repos/{repo['slug']}/issues/{issue}"), covered)
            if not trusted:
                ignored.append({"assessor": marker.get("assessor"), "verdict": marker["verdict"], "head": head})
                continue
            found = {"verdict": "passed" if marker["verdict"] == "pass" else "failed", "assessor": assessor}
    return found, ignored


def human_approval(pr, settings):
    """Whether a human approved the labeled PR at its current head."""
    if SECURITY_LABEL not in [node.get("name") for node in nodes(pr, "labels")]:
        return False
    allowed = {name.casefold() for name in settings["securityApprovers"]}
    latest = {}
    for review in nodes(pr, "reviews"):
        author = review.get("author") or {}
        login = (author.get("login") or "").casefold()
        state = review.get("state")
        if (login not in allowed or author.get("__typename") != "User" or agent_author(login, settings["agentAuthors"])
                or state not in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED")):
            continue
        order = (review.get("submittedAt") or "", review.get("databaseId") or 0)
        if login not in latest or order >= latest[login][0]:
            latest[login] = (order, state, (review.get("commit") or {}).get("oid"))
    return any(state == "APPROVED" and sha == pr["headRefOid"] for _, state, sha in latest.values())


def security_review_complete(required, intermediate, scanned, approved):
    return approved or (intermediate == "passed" if required else scanned)


def confidence_of(slug, pr, head, settings, paths, needs_review, covered=False):
    """The confidence evidence, basis, limitations and securityReview of the PR at `head`; the intermediate security
    review is looked up and graded only when `needs_review`."""
    entries = settings["requiredChecks"]
    tests_changed = any(any_match(path, rule["paths"]) for rule in settings["riskRules"] if "tests" in rule["domains"]
                        for path in paths)
    runs = None
    qualified_runs = {}
    if any(entry["source"] == "check-run" for entry in entries) and token_available():
        unbound = [e for e in entries if e["source"] == "check-run" and "workflow" not in e]
        runs = check_runs(slug, head, [e["name"] for e in unbound if e["kind"] == "security"]) if unbound else {}
        for workflow in {e["workflow"] for e in entries if "workflow" in e}:
            qualified_runs[workflow] = workflow_jobs(slug, settings["repository"].get("defaultBranch", "main"),
                                                     head, pr["number"], workflow)
    no_token = runs is None and any(entry["source"] == "check-run" for entry in entries)
    found = {}  # entry index: [(name, result, exit code, the source it came from)]
    for source, origin, results in (("check-run", "check-run", runs or {}), ("qa-row", "qa-row", qa_rows(pr, head, slug, settings["repository"].get("defaultBranch", "main"))),
                                    ("qa-row", "train-record", train_rows(pr, head, settings))):
        for name, result in sorted(results.items()):
            first = next((i for i, e in enumerate(entries) if e["source"] == source and "workflow" not in e
                          and fnmatch.fnmatchcase(name, e["name"])), None)
            if first is not None:
                found.setdefault(first, []).append((name, result, None, origin))
    root = git("rev-parse", "--show-toplevel").stdout.strip()
    for index, entry in enumerate(entries):
        if "workflow" in entry:
            found[index] = [(name, result, None, "check-run")
                            for name, result in qualified_runs.get(entry["workflow"], {}).items()
                            if fnmatch.fnmatchcase(name, entry["name"])]
        if entry["source"] == "command":
            result, code = recorded_result(entry, pr, head) if pr.get("state") == "MERGED" else \
                run_command(entry, pr, root)
            found[index] = [(entry["name"], result, code, "command")]
    graded = []  # (label, kind, state)
    checks = []
    for index, entry in enumerate(entries):
        if entry["source"] == "check-run" and no_token:
            continue
        results = found.get(index) or [(entry["name"], "not run", None, entry["source"])]
        state = "failed" if any(r == "failed" for _, r, _, _ in results) else \
            "passed" if any(r == "passed" for _, r, _, _ in results) else "not run"
        kind = entry["kind"]
        if kind == "targeted-test" and state == "passed" and not tests_changed:
            kind = "full-suite"
        for name, result, code, origin in results:
            check = {"name": name, "label": entry["label"], "kind": kind, "source": origin, "result": result}
            if code is not None:
                check["exit"] = code
            checks.append(check)
        graded.append((entry["label"], kind, state))
    intermediate, ignored = {"verdict": "not required", "assessor": None}, []
    if needs_review:
        intermediate, ignored = intermediate_review(pr, head, settings, covered)
        graded.append((INTERMEDIATE, "security", intermediate["verdict"]))
        checks.append({"name": "security-review", "label": INTERMEDIATE, "kind": "security", "source": "review",
                       "result": intermediate["verdict"]})
    basis, limitations, failed = [], [], []
    for label, _, state in graded:
        phrase = "%s %s" % (label, state)
        target = basis if state == "passed" else limitations
        if phrase not in target:
            target.append(phrase)
        if state == "failed" and label not in failed:
            failed.append(label)
    if no_token:
        limitations.append(NO_TOKEN)
    passed = {kind for _, kind, state in graded if state == "passed"}
    if no_token:
        ceiling = "unknown"
    elif failed:
        ceiling = "C0"
    else:
        ceiling = next((name for name, kinds in CEILING_KINDS if kinds <= passed), "C0")
    secure = security_review_complete(needs_review, intermediate["verdict"], "security" in passed, human_approval(pr, settings))
    phrases = {NO_TOKEN} | {"%s %s" % (label, state) for label in [e["label"] for e in entries] + [INTERMEDIATE]
                            for state in ("passed", "failed", "not run")}
    return {"ceiling": ceiling, "checks": checks, "failed": failed, "basis": basis, "limitations": limitations,
            "phrases": phrases, "securityReview": "completed" if secure else "not-performed",
            "intermediate": intermediate, "ignoredReviews": ignored}


def lane_rank(lane):
    """The index of a lane in LANES, or -1 for a word that isn't one."""
    return LANES.index(lane) if lane in LANES else -1


def lane_of(pr, head, default_branch):
    """(lane, source) of the PR: the PR body's first Lane line ("pr-body"), else its one closing issue's ("task-issue",
    the task's Context), else the lowest of its own commits' Lane lines ("commits"); (None, None) with none."""
    found = LANE.search(pr.get("body") or "")
    if found:
        return found.group(1), "pr-body"
    issues = nodes(pr, "closingIssuesReferences")
    found = LANE.search(issues[0].get("body") or "") if len(issues) == 1 else None
    if found:
        return found.group(1), "task-issue"
    messages = git("log", "--format=%B%x00", head, "--not", *boundary(pr, default_branch)).stdout.split("\0")
    lanes = [match.group(1) for message in messages for match in [LANE.search(message)] if match]
    if lanes:
        return min(lanes, key=lane_rank), "commits"
    return None, None


def evaluate(slug, pr, default_branch, found, settings, notes_only=False, lane=None):
    """Everything the script computes for a PR at its head: the contribution, the lane, the risk floor and the
    confidence. The intermediate security review is looked up when the floor reaches security.intermediateMinLevel
    or the lane is High. `lane` is the lane the body is about to carry (a raised one), taken in place of the body's."""
    head = pr["headRefOid"]
    computed = contribution(pr, head, default_branch, found, settings, ledger=not notes_only)
    paths = changed_paths(computed["base"], head)
    floor, _, matched = risk_floor(paths, settings)
    sources = domain_sources(matched, stream_domains(pr, settings))
    lane, lane_source = (lane, "pr-body") if lane else lane_of(pr, head, default_branch)
    needs_review = level(floor) >= level(settings["security"]["intermediateMinLevel"]) or lane == "High"
    covered = principal_covers(floor, settings["security"])
    confidence = confidence_of(slug, pr, head, settings, paths, needs_review, covered)
    computed.update(number=pr["number"], floor=floor, principalCovered=covered, domains=sorted(sources), sources=sources, matched=matched,
                    confidence=confidence, lane=lane, laneSource=lane_source,
                    bodyLanes=[" ".join(match.group(0).split()).lstrip("-* ")
                               for match in LANE.finditer(pr.get("body") or "")])
    return computed


def evidence_of(computed, head):
    confidence = computed["confidence"]
    return {"head": head, "lane": {"value": computed["lane"], "source": computed["laneSource"]},
            "confidence": {"ceiling": confidence["ceiling"], "checks": confidence["checks"],
                           "failed": confidence["failed"]},
            "risk": {"floor": computed["floor"], "principalCovered": computed["principalCovered"], "domains": computed["domains"], "domainSources": computed["sources"],
                     "matchedRules": computed["matched"],
                     "securityReview": confidence["securityReview"], "intermediate": confidence["intermediate"],
                     "ignoredReviews": confidence["ignoredReviews"]},
            "attribution": {"files": computed["files"], "excluded": computed["excluded"],
                            "squashed": computed["squashed"], "largestCommitShare": computed["share"]}}


def blocks(body, pattern, name):
    found = list(pattern.finditer(body))
    if len(found) > 1:
        raise BadInput("the description has %d %s blocks; it must have one" % (len(found), name))
    if not found:
        return None, None
    try:
        value = json.loads(found[0].group(1))
    except ValueError:
        raise BadInput("the %s block isn't JSON" % name)
    if not isinstance(value, dict):
        raise BadInput("the %s block isn't a JSON object" % name)
    return found[0], value


def render(name, value):
    return "<!-- %s\n%s\n-->" % (name, json.dumps(value, indent=2, ensure_ascii=False))


def replace_block(body, match, text):
    if match is not None:
        return body[:match.start()] + text + body[match.end():]
    if not body:
        return text + "\n"
    return body.rstrip("\n") + "\n\n" + text + "\n"


def count(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def whole(value):
    """A recorded count as a whole number: a missing or null one is zero (the writer's own entries carry zeros)."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def unwhole(entry):
    """Whether an agent entry has a count that is negative, fractional or not a number (a null one is zero)."""
    lines = entry.get("lines") if isinstance(entry.get("lines"), dict) else {}
    return any(n is not None and (isinstance(n, bool) or not isinstance(n, int) or n < 0)
               for n in (entry.get("commits"), lines.get("added"), lines.get("removed")))


def agent_list(meta):
    """The agents a block lists: its list, or none when it is anything else (the member's own --validate refuses that)."""
    value = meta.get("agents") if isinstance(meta, dict) else None
    return value if isinstance(value, list) else []


def attributed(entry):
    """Whether an agent entry records commits or lines (a count that is not a whole number is no count)."""
    lines = entry.get("lines") if isinstance(entry.get("lines"), dict) else {}
    return whole(entry.get("commits")) > 0 or whole(lines.get("added")) > 0 or whole(lines.get("removed")) > 0


def seconds(value):
    """A recorded time as a number: None when it is missing, negative, not finite, beyond MAX_SECONDS or not a number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return value if 0 <= value <= MAX_SECONDS and (isinstance(value, int) or math.isfinite(value)) else None
    except OverflowError:
        return None


def token_counts(value):
    """A recorded token record as the writer makes it (whole, nonnegative counts under its own keys), or None."""
    if not isinstance(value, dict) or not value or set(value) - set(agent_logs.TOKEN_KEYS):
        return None
    counts = {key: whole(value.get(key)) for key in agent_logs.TOKEN_KEYS}
    return counts if all(count <= MAX_TOKENS for count in counts.values()) and all(value.get(key) is None or value.get(key) == counts[key] for key in agent_logs.TOKEN_KEYS) else None


def odd_fields(entry):
    """The fields of an agent entry that are not what the writer makes: a time, tokens or sessions of the wrong type,
    shape or sign (a null time or tokens is no measure), and, for an entry no commit or line is credited to, any."""
    odd = [key for key in ("wallSeconds", "activeSeconds") if entry.get(key) is not None and seconds(entry.get(key)) is None]
    if entry.get("tokens") is not None and token_counts(entry.get("tokens")) is None:
        odd.append("tokens")
    if entry.get("sessions") is not None and not (isinstance(entry.get("sessions"), list)
                                                  and all(isinstance(item, str) for item in entry["sessions"])):
        odd.append("sessions")
    if entry.get("lines") is not None and not (isinstance(entry.get("lines"), dict) and set(entry["lines"]) <= {"added", "removed"}):
        odd.append("lines")
    return odd


def unearned(entry):
    """The fields of an agent entry that credits no commit or line and still carries time, tokens or sessions."""
    if attributed(entry):
        return []
    held = [key for key in ("wallSeconds", "activeSeconds") if seconds(entry.get(key)) not in (None, 0)]
    tokens = token_counts(entry.get("tokens"))
    if entry.get("tokens") is not None and (tokens is None or any(tokens.values())):
        held.append("tokens")
    if entry.get("sessions"):
        held.append("sessions")
    return held


def sound(entry):
    """A copy of an agent entry from a member's description that holds only what it can be credited with: counts that are
    whole, times and tokens that are valid, sessions that are text, and nothing of time, tokens or sessions when no commit
    or line is credited to it. Whatever its values, no train arithmetic can fail on it."""
    agent = dict(entry)
    lines = agent.get("lines") if isinstance(agent.get("lines"), dict) else {}
    agent["commits"] = whole(agent.get("commits"))
    agent["lines"] = {key: whole(lines.get(key)) for key in ("added", "removed")}
    credited = attributed(agent)
    for key in ("wallSeconds", "activeSeconds"):
        value = seconds(agent.get(key))
        agent[key] = value if credited or value == 0 else None
    tokens = token_counts(agent.get("tokens"))
    agent["tokens"] = tokens if credited or (tokens and not any(tokens.values())) else None
    sessions = agent.get("sessions")
    agent["sessions"] = sorted({item for item in sessions if isinstance(item, str)}) if credited and isinstance(sessions, list) else []
    return agent


def uncredited(entry):
    """An agent entry the notes credit no commit to, as the writer keeps it: no commits, lines, sessions, time or tokens,
    whether or not it still counts commits (the old writer kept the time of an entry it zeroed; a squash or a late note
    leaves one attributed). One line names the agent and what was cleared: an entry that records real time loses it when
    its commits are squashed away, and that is never silent."""
    cleared = [key for key in RECORDED if entry.get(key) not in (None, 0)]
    cleared += ["sessions"] * bool(entry.get("sessions")) + ["commits or lines"] * attributed(entry)
    if not cleared:
        return entry
    out = dict(entry, sessions=[], commits=0, lines={"added": 0, "removed": 0}, **{key: None for key in RECORDED if key in entry})
    if cleared:
        print("pr-metadata: agent %s is credited no commit by the notes; cleared its %s" % (json.dumps(entry.get("id")), ", ".join(cleared)),
              file=sys.stderr)
    return out


def merge_agents(existing, computed, keep_recorded=False, ceilings=None):
    """The block's agents with the computed ones merged in. With `keep_recorded` (notes-only) recorded wall time,
    active time and tokens that aren't null are kept, and an attributed agent the notes no longer give has its
    notes-derived fields zeroed."""
    kept, seen = [], set()
    for entry in existing if isinstance(existing, list) else []:
        ident = entry.get("id") if isinstance(entry, dict) else None
        if ident in computed:
            merged = dict(entry)
            merged.update(computed[ident])
            beyond = beyond_notes(entry, (ceilings or {}).get(ident)) if keep_recorded else []
            if beyond:
                print("pr-metadata: agent %s records %s beyond the span its notes give its sessions; the recorded value is replaced by the notes'"
                      % (json.dumps(ident), ", ".join(beyond)), file=sys.stderr)
            for key in RECORDED if keep_recorded else ():
                if entry.get(key) is not None and key not in beyond:
                    merged[key] = entry[key]
            kept.append(merged)
            seen.add(ident)
        elif isinstance(entry, dict):
            kept.append(uncredited(entry))
        else:
            kept.append(entry)
    kept += [computed[ident] for ident in sorted(computed) if ident not in seen]
    return kept


def section(parent, key):
    value = parent.get(key)
    if not isinstance(value, dict):
        value = {}
        parent[key] = value
    return value


def merge_assessments(meta, computed):
    """The script's assessment fields set in `meta`; the assessor's are kept."""
    confidence = computed["confidence"]
    assessments = section(meta, "assessments")
    held = section(assessments, "confidence")
    held["basis"] = list(confidence["basis"])
    old = held.get("limitations") if isinstance(held.get("limitations"), list) else []
    held["limitations"] = confidence["limitations"] + [item for item in old if item not in confidence["phrases"]
                                                       and item not in confidence["limitations"]]
    risk = section(assessments, "risk")
    risk["domains"] = list(computed["domains"])
    risk["securityReview"] = confidence["securityReview"]


ASSESSOR_KEYS = ("id", "role", "harness", "model")


def read_assessment(path):
    """The --assess file: the recorded verdicts the block's assessed fields are written from."""
    try:
        with open(path, encoding="utf-8") as source:
            value = json.load(source)
    except (OSError, ValueError) as error:
        raise BadInput("the --assess file can't be read as JSON: %s" % error)
    shapes = (("risk", LEVELS, ("level", "rationale", "assessor")), ("confidence", CEILINGS, ("level", "assessor")))
    if not isinstance(value, dict) or set(value) - {"risk", "confidence", "narrowCorrection"}:
        raise BadInput("the --assess file holds only risk, confidence and narrowCorrection")
    narrow = value.get("narrowCorrection")
    if narrow is not None and (not isinstance(narrow, dict) or set(narrow) != {"base", "head", "digest"}
                               or not all(isinstance(narrow[key], str) and SHA.fullmatch(narrow[key]) for key in ("base", "head"))
                               or not isinstance(narrow["digest"], str) or not re.fullmatch("[0-9a-f]{64}", narrow["digest"])):
        raise BadInput("the --assess file's narrowCorrection needs a base head, a head and a digest")
    for name, levels, keys in shapes:
        entry = value.get(name)
        if entry is None:
            continue
        assessor = entry.get("assessor") if isinstance(entry, dict) else None
        stated = entry.get("limitations", []) if isinstance(entry, dict) and name == "confidence" else []
        if (not isinstance(stated, list) or any(not isinstance(item, str) or not item.strip() for item in stated)):
            raise BadInput("the --assess file's confidence limitations are a list of sentences")
        if (not isinstance(entry, dict) or set(entry) - ({"limitations"} if name == "confidence" else set()) != set(keys) or entry["level"] not in levels
                or not isinstance(assessor, dict) or set(assessor) != set(ASSESSOR_KEYS)
                or any(not isinstance(assessor[key], str) or not assessor[key].strip() for key in ASSESSOR_KEYS)
                or assessor["id"] == "unknown"
                or (name == "risk" and (not isinstance(entry["rationale"], str) or not entry["rationale"].strip()))):
            raise BadInput("the --assess file's %s needs %s, a level of %s and an assessor with %s"
                           % (name, ", ".join(keys), ", ".join(levels), ", ".join(ASSESSOR_KEYS)))
    return value


def assessor_id(meta, assessor):
    """The assessor's agents[].id. An entry is reused only when it is the one entry with that id and has the assessor's
    role, harness and model; with none, the entry (no commits or lines) is added. A conflicting or duplicated identity
    is a BadInput, so a description is never written that credits a verdict to someone else's entry."""
    agents = meta.get("agents") if isinstance(meta.get("agents"), list) else []
    same = [entry for entry in agents if isinstance(entry, dict) and entry.get("id") == assessor["id"]]
    if len(same) > 1:
        raise BadInput("the agents list has %d entries with the id %s; an id names one agent" % (len(same), assessor["id"]))
    if same and any(same[0].get(key) != assessor[key] for key in ASSESSOR_KEYS):
        raise BadInput("the agents entry %s is %s, not the assessor %s; an id names one role, harness and model"
                       % (assessor["id"], ", ".join("%s %s" % (key, json.dumps(same[0].get(key)))
                                                    for key in ASSESSOR_KEYS[1:]),
                          ", ".join("%s %s" % (key, json.dumps(assessor[key])) for key in ASSESSOR_KEYS[1:])))
    if not same:
        agents.append(dict({key: assessor[key] for key in ASSESSOR_KEYS}, sessions=[], commits=0, wallSeconds=None,
                           activeSeconds=None, tokens=None, lines={"added": 0, "removed": 0}))
    meta["agents"] = agents
    return assessor["id"]


def settle_levels(meta, computed, assess=None):
    """The block's levels brought inside the evidence: risk.level is never unknown and never below the floor, and
    confidence.level never above a known ceiling. `assess` adds the recorded verdicts and their assessors."""
    assessments = section(meta, "assessments")
    risk, confidence = section(assessments, "risk"), section(assessments, "confidence")
    given = (assess or {}).get("risk")
    if given:
        risk.update(level=given["level"], rationale=given["rationale"], assessor=assessor_id(meta, given["assessor"]))
    if risk.get("level") not in LEVELS or level(risk["level"]) < level(computed["floor"]):
        risk["level"] = computed["floor"]
    given = (assess or {}).get("confidence")
    if given:
        confidence.update(level=given["level"], assessor=assessor_id(meta, given["assessor"]))
        held = confidence.get("limitations") if isinstance(confidence.get("limitations"), list) else []
        # What a recorded verdict rests on besides the checks, such as a Governor ruling that settled QA.
        confidence["limitations"] = held + [item for item in given.get("limitations", []) if item not in held]
    ceiling = computed["confidence"]["ceiling"]
    if (confidence.get("level") in CEILINGS and ceiling in CEILINGS
            and CEILINGS.index(confidence["level"]) > CEILINGS.index(ceiling)):
        confidence["level"] = ceiling


def raise_lane(body, risk, computed):
    """The body with its lane raised to the lowest one `risk` allows, when the lane is unknown or below it."""
    required = RISK_LANES[risk]
    if computed["lane"] is not None and lane_rank(computed["lane"]) >= lane_rank(required):
        return body
    found = LANE.search(body)
    if found:
        return body[:found.start(1)] + required + body[found.end(1):]
    block = PR_BLOCK.search(body)
    if block is None:
        return body.rstrip("\n") + "\n\nLane: %s\n" % required
    return body[:block.start()] + "Lane: %s\n\n" % required + body[block.start():]


def pr_description(slug, pr, default_branch, found, settings, notes_only=False, assess=None):
    match, value = blocks(pr["body"] or "", PR_BLOCK, "pr-metadata")
    meta = json.loads(json.dumps(PLACEHOLDER)) if value is None else value
    if (assess or {}).get("narrowCorrection"):
        # The process's record that conformance and QA approved the base head and this head is its narrow correction.
        meta["narrowCorrection"] = assess["narrowCorrection"]
        pr = dict(pr, narrowCorrection=assess["narrowCorrection"])
    computed = evaluate(slug, pr, default_branch, found, settings, notes_only)
    meta["agents"] = merge_agents(meta.get("agents"), computed["agents"], keep_recorded=notes_only, ceilings=computed.get("ceilings"))
    attribution = meta.get("attribution") if isinstance(meta.get("attribution"), dict) else {}
    attribution.update(computed["attribution"])
    meta["attribution"] = attribution
    merge_assessments(meta, computed)
    settle_levels(meta, computed, assess)
    if assess is not None:
        required = RISK_LANES[meta["assessments"]["risk"]["level"]]
        if computed["lane"] is None or lane_rank(computed["lane"]) < lane_rank(required):
            # The lane is about to be raised: the confidence and the security review are those of the final lane, so a
            # PR raised to High is not recorded as reviewed on the strength of a lane that no longer holds.
            final = evaluate(slug, pr, default_branch, found, settings, notes_only, lane=required)
            merge_assessments(meta, final)
            settle_levels(meta, final, assess)
    body = replace_block(pr["body"] or "", match, render("pr-metadata:", meta))
    if assess is not None:
        body = raise_lane(body, meta["assessments"]["risk"]["level"], computed)
    return meta, body


def agent_differences(meta, agents, ceilings=None):
    """What in a block's agents differs from the notes: a repeated id, a missing or obsolete attributed agent, and an
    attributed agent's notes-derived fields."""
    listed = [e["id"] for e in agent_list(meta) if isinstance(e, dict) and isinstance(e.get("id"), str)]
    found = ["duplicate agent " + ident for ident in sorted({i for i in listed if listed.count(i) > 1})]
    entries = {e["id"]: e for e in agent_list(meta) if isinstance(e, dict) and isinstance(e.get("id"), str)}
    held = {ident for ident, entry in entries.items() if attributed(entry)}
    found += ["missing agent " + ident for ident in sorted(set(agents) - held)]
    found += ["obsolete agent " + ident for ident in sorted(held - set(agents))]
    for ident in sorted(held & set(agents)):
        found += ["agent %s %s" % (ident, key) for key in DERIVED if entries[ident].get(key) != agents[ident][key]]
        found += ["agent %s %s" % (ident, key) for key in beyond_notes(entries[ident], (ceilings or {}).get(ident))]
    return found


def differences(meta, agents, attribution, ceilings=None):
    """What in a block differs from the notes: attribution keys and agents' notes-derived fields."""
    old = meta.get("attribution") if isinstance(meta.get("attribution"), dict) else {}
    return ["attribution " + key for key in ATTRIBUTION_KEYS if old.get(key) != attribution[key]] \
        + agent_differences(meta, agents, ceilings)


def check_description(pr, default_branch, found, settings):
    """The 'current' message of a PR's block; a block that is missing or stale is a Stale."""
    _, value = blocks(pr["body"] or "", PR_BLOCK, "pr-metadata")
    if value is None:
        raise Stale("#%d has no pr-metadata block" % pr["number"])
    head = pr["headRefOid"]
    computed = contribution(pr, head, default_branch, found, settings, ledger=False, bound=True)
    stale = differences(value, computed["agents"], computed["attribution"], computed["ceilings"])
    if stale:
        raise Stale("#%d's pr-metadata block is stale at %s: %s" % (pr["number"], head, ", ".join(stale)))
    return "pr-metadata: #%d's pr-metadata block is current at %s" % (pr["number"], head)


MISSING = object()


def field(value, dotted):
    for key in dotted.split("."):
        if not isinstance(value, dict) or key not in value:
            return MISSING
        value = value[key]
    return value


def required_keys(prefix, shape):
    for key, inner in shape.items():
        name = prefix + key
        yield name
        if isinstance(inner, dict):
            yield from required_keys(name + ".", inner)


def lane_failures(risk, computed):
    """The lane's failures: unknown, or below RISK_LANES of the higher of the block's risk.level and the floor."""
    lane = computed["lane"]
    if len(computed["bodyLanes"]) > 1:
        # risk-lanes.md: a PR body carries exactly one Lane: line; delivery-check and this script could read two apart.
        return ["the PR body has %d Lane: lines (%s); keep one" % (len(computed["bodyLanes"]),
                                                                  "; ".join(computed["bodyLanes"]))]
    if lane is None:
        return [UNKNOWN_LANE]
    effective = LEVELS[max(level(risk), level(computed["floor"]))]
    required = RISK_LANES[effective]
    if lane_rank(lane) < lane_rank(required):
        return [LOWER_LANE % (computed["number"], lane, required, effective, required, required, required)]
    return []


def compliance_failures(get, computed, settings, train=False):
    """The fields that say unknown where a train needs the data: an unassessed confidence, unattributed lines."""
    # Each value is one the rubric allows, and a train merges nothing out of compliance. An unknown risk level, an
    # unnamed assessor, a missing or unreadable block and a security review that is owed are refused by the checks
    # beside this one. A pull request that retains no line has nothing to attribute and stays valid.
    lines = []
    # A train member never reaches the key and enum checks of block_failures, so with `train` a level that is missing,
    # null or not C0..C4 counts as unassessed here.
    stated = get("assessments.confidence.level")
    if stated == "unknown" or (train and stated not in CEILINGS):
        lines.append("assessments.confidence.level is unknown: nobody assessed the confidence of this head")
    attribution = computed.get("attribution") or {}
    now, total = attribution.get("contributionBand"), (attribution.get("retained") or {}).get("totalLines") or 0
    if now == "unknown" and total:
        lines.append("attribution.contributionBand is unknown: none of the %d retained lines is attributed to an agent "
                     "or a person (no agent note names their commits)" % total)
    elif get("attribution.contributionBand") == "unknown" and now not in (None, "unknown"):
        lines.append("attribution.contributionBand is unknown: the notes at this head give %s" % now)
    # Enforced attribution: a train member's recorded band is one the rubric names, never missing, null or another type.
    recorded = get("attribution.contributionBand")
    if train and settings["enforceAttribution"] and not (isinstance(recorded, str) and recorded in BANDS):
        lines.append("attribution.contributionBand is %s, not one of %s"
                     % ("missing" if recorded is MISSING else json.dumps(recorded), ", ".join(BANDS)))
    elif train and settings["enforceAttribution"] and recorded not in ("unknown", now):
        lines.append("attribution.contributionBand %s differs from the computed %s" % (json.dumps(recorded), now))
    return lines


def block_failures(value, computed, settings):
    """(failures, warnings) of a parsed block against the rubric and the computed evidence."""
    failures, warnings = [], []
    if value.get("schemaVersion") != 1:
        failures.append("schemaVersion is %s, not 1" % json.dumps(value.get("schemaVersion")))
    failures += ["the key %s is missing" % name for name in required_keys("", PLACEHOLDER) if field(value, name) is MISSING]
    get = lambda name: field(value, name)  # noqa: E731
    enums = (("attribution.contributionBand", BANDS), ("assessments.confidence.level", CEILINGS + ("unknown",)),
             ("assessments.risk.level", LEVELS), ("assessments.risk.securityReview", SECURITY_REVIEWS))
    for name, allowed in enums:
        if get(name) is not MISSING and get(name) not in allowed:
            failures.append("%s is %s, not one of %s" % (name, json.dumps(get(name)), ", ".join(allowed)))
    domains = get("assessments.risk.domains")
    domains = domains if isinstance(domains, list) else []
    failures += ["assessments.risk.domains has %s, which isn't in the domain vocabulary" % json.dumps(d)
                 for d in domains if d not in DOMAINS]
    failures += ["assessments.risk.domains lacks the computed domain %s" % d for d in computed["domains"]
                 if d not in domains]
    failures += ["assessments.risk.domains has the extra domain %s, which no path rule or stream label gives"
                 % json.dumps(d) for d in domains if d in DOMAINS and d not in computed["domains"]]
    risk = get("assessments.risk.level")
    if risk in LEVELS and level(risk) < level(computed["floor"]):
        failures.append("assessments.risk.level %s is below the floor %s" % (risk, computed["floor"]))
    ceiling, confidence = computed["confidence"]["ceiling"], get("assessments.confidence.level")
    if ceiling == "unknown":
        warnings.append("warning: the confidence ceiling is unknown, so confidence.level wasn't compared with it")
    elif confidence in CEILINGS and CEILINGS.index(confidence) > CEILINGS.index(ceiling):
        failures.append("assessments.confidence.level %s is above the ceiling %s" % (confidence, ceiling))
    band_now = computed["attribution"]["contributionBand"]
    if settings["enforceAttribution"] and get("attribution.contributionBand") not in (MISSING, band_now):
        failures.append("attribution.contributionBand %s differs from the computed %s"
                        % (json.dumps(get("attribution.contributionBand")), band_now))
    failures += compliance_failures(get, computed, settings)
    failures += lane_failures(risk, computed)
    review = get("assessments.risk.securityReview")
    review = computed["confidence"]["securityReview"] if review == "completed" else review
    security = settings["security"]
    effective = LEVELS[max(level(risk), level(computed["floor"]))]
    if review != "completed":
        # A High lane, or a risk at or above the record level (or the block level, when it is lower), needs it.
        if level(effective) >= min(level(security["recordAtLevel"]), level(security["blockAtLevel"])):
            failures.append("assessments.risk.level %s needs a completed security review; securityReview is %s"
                            % (effective, review))
        elif computed["lane"] == "High":
            failures.append("the High lane needs a completed security review; securityReview is %s" % review)
    listed = [a.get("id") for a in agent_list(value) if isinstance(a, dict) and isinstance(a.get("id"), str)]
    failures += ["agent %s has a role, model or harness that is not text (%s)" % (json.dumps(a["id"]), ", ".join(odd))
                 for a in agent_list(value) if isinstance(a, dict) and isinstance(a.get("id"), str)
                 for odd in [[k for k in ("role", "model", "harness") if a.get(k) is not None and not isinstance(a.get(k), str)]] if odd]
    failures += ["agents has an entry whose id is not text: %s" % json.dumps(a.get("id"))[:80]
                 for a in agent_list(value) if isinstance(a, dict) and not isinstance(a.get("id"), str)]
    failures += ["agents has %d entries with the id %s; an id names one agent" % (listed.count(i), json.dumps(i))
                 for i in sorted({i for i in listed if listed.count(i) > 1}, key=str)]
    failures += ["agent %s has a count that is negative or not a whole number (commits, lines.added, lines.removed)"
                 % json.dumps(a["id"]) for a in agent_list(value)
                 if isinstance(a, dict) and isinstance(a.get("id"), str) and unwhole(a)]
    failures += ["agent %s has a count that is negative or not a whole number (%s)" % (json.dumps(a["id"]), ", ".join(odd))
                 for a in agent_list(value) if isinstance(a, dict) and isinstance(a.get("id"), str)
                 for odd in [odd_fields(a)] if odd]
    failures += ["agent %s carries time, tokens or sessions but no commits or lines (%s)" % (json.dumps(a["id"]), ", ".join(held))
                 for a in agent_list(value) if isinstance(a, dict) and isinstance(a.get("id"), str)
                 for held in [unearned(a)] if held]
    if value.get("agents") is not None and not isinstance(value.get("agents"), list):
        failures.append("agents is not a list of agent entries")
    credited = (computed.get("agents") or {}) if isinstance(computed, dict) else {}
    failures += ["agent %s carries commits or lines the notes do not credit to it" % json.dumps(a["id"])
                 for a in agent_list(value) if isinstance(a, dict) and isinstance(a.get("id"), str)
                 and attributed(a) and a["id"] not in credited]
    ceilings = (computed.get("ceilings") or {}) if isinstance(computed, dict) else {}
    failures += ["agent %s records %s beyond the span the notes give its sessions (%d seconds)"
                 % (json.dumps(a["id"]), key, ceilings[a["id"]]) for a in agent_list(value)
                 if isinstance(a, dict) and isinstance(a.get("id"), str) and attributed(a) and ceilings.get(a["id"]) is not None
                 for key in beyond_notes(a, ceilings[a["id"]])]
    ids = set(listed)
    for name in ("assessments.confidence.assessor", "assessments.risk.assessor"):
        assessor = get(name)
        if assessor is not MISSING and not (assessor in ids or (isinstance(assessor, str) and HUMAN.fullmatch(assessor))):
            failures.append("%s %s is neither an agents[].id nor human:@<handle>" % (name, json.dumps(assessor)))
    return failures, warnings


def verify_hosted_principal(slug, pr, default_branch, record, metadata, principal_required=True, aggregate_required=False):
    # The broker publishes the description just before it records the matching receipt.
    for delay in (0, 2, 4, 8, 16):
        if delay:
            time.sleep(delay)
        try:
            if hosted_principal_matches(slug, pr, default_branch, record, metadata, principal_required, aggregate_required):
                return
            problem = BadInput("authenticated principal evidence does not match this train and its members")
        except BadInput as error:
            # The journal is written every few seconds; a read that lands between two revisions is read again.
            problem = error
    raise problem


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def verify_journal_protection(slug, proof, read, *, require_writer=True):
    if not isinstance(proof, dict) or type(proof.get("ruleset")) is not int or not proof.get("updatedAt"):
        raise ValueError("the signed journal has no verified GitHub protection revision")
    rule_id = proof["ruleset"]
    rule = read(f"repos/{slug}/rulesets/{rule_id}")
    def instant(value):
        if not isinstance(value, str):
            raise ValueError("missing ruleset timestamp")
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            raise ValueError("ruleset timestamp lacks a time zone")
        return stamp
    # A workflow token cannot see bypass actors. The commissioner's signature binds
    # its privileged check of the empty bypass list to this exact ruleset revision.
    if (rule.get("id") != rule_id or rule.get("source", "").casefold() != slug.casefold()
            or rule.get("enforcement") != "active" or instant(rule.get("updated_at")) != instant(proof["updatedAt"])
            or rule.get("bypass_actors", []) != []):
        raise ValueError("the signed journal protection differs from the active GitHub policy")
    rows = read(f"repos/{slug}/rules/branches/process-state")
    effective = {row["type"] for row in rows if row.get("ruleset_id") == rule_id}
    if not {"non_fast_forward", "deletion"} <= effective:
        raise ValueError("the signed GitHub policy does not protect the project journal")
    if require_writer and "writer" not in proof:
        raise ValueError("the migrated project journal requires a verified writer policy")
    if "writer" in proof:
        writer = proof["writer"]
        if not isinstance(writer, dict) or type(writer.get("ruleset")) != int:
            raise ValueError("invalid journal writer policy binding")
        writer_id = writer["ruleset"]
        policy = read(f"repos/{slug}/rulesets/{writer_id}")
        allowed = [{"actor_type": "DeployKey", "actor_id": None, "bypass_mode": "always"}]
        if (writer_id == rule_id or policy.get("id") != writer_id or policy.get("source","").casefold() != slug.casefold()
                or policy.get("enforcement") != "active" or instant(policy.get("updated_at")) != instant(writer.get("updatedAt"))
                or policy.get("bypass_actors", allowed) != allowed
                or not any(r.get("ruleset_id") == writer_id and r.get("type") == "update" for r in rows)):
            raise ValueError("the project journal writer policy is missing or has changed")


def journal_policy_read(path):
    if path.endswith("/rules/branches/process-state"):
        return [row for page in gh("api", "--paginate", "--slurp", path) for row in page]
    return gh("api", path)


def signed_project_state(slug, default_branch, *, wait=time.sleep):
    """Read the journal at an exact commit and verify it against the default branch trust anchor.

    The journal takes a new commit every few seconds, so the read names the commit it found at its start and reads
    everything else of the journal by that commit's id: one commit's snapshot is whole however far the head has moved
    since. GitHub can fail one request; that is not missing evidence either, so the read is made again, three times,
    before the evidence is called unavailable. The refusal names which it was, or the fault in the evidence itself,
    so a reader knows whether to read again or to repair something."""
    failed = 0
    def cause(error):
        return " ".join(f"{type(error).__name__}: {error}".split())[:240]
    while True:
        try:
            return read_signed_state(slug, default_branch)
        except Failure as error:
            failed += 1
            if failed >= 3:
                raise BadInput("authenticated principal evidence unavailable or invalid: GitHub failed three reads of "
                               f"the project journal ({cause(error)}); the evidence itself was not found wrong, and the "
                               "same check reads it again") from error
        except (KeyError, TypeError, AttributeError, ValueError, OSError, subprocess.SubprocessError) as error:
            raise BadInput("authenticated principal evidence unavailable or invalid: the signed project journal "
                           f"does not verify ({cause(error)})") from error
        wait(min(4.0, 0.5 * 2 ** (failed - 1)))


def read_signed_state(slug, default_branch):
    """One read of the signed journal: (default branch head, journal state), all of the one journal commit that was
    the head when the read began."""
    from urllib.parse import quote

    def ref(branch):
        result = gh("api", f"repos/{slug}/git/ref/heads/{quote(branch, safe='/')}")
        oid = result["object"]["sha"]
        if result["object"]["type"] != "commit" or not SHA.fullmatch(oid):
            raise ValueError("invalid branch head")
        return oid

    def contents(path, oid):
        return gh("api", "-H", "Accept: application/vnd.github.raw+json",
                  f"repos/{slug}/contents/{path}?ref={oid}", parse=False)

    trusted_base = ref(default_branch)
    journal = ref("process-state")
    envelope = json.loads(contents("state.json", journal))
    parents = gh("api", f"repos/{slug}/git/commits/{journal}")["parents"]
    event = envelope["event"]
    state = event["state"]
    if (event["purpose"] != "project-state" or event["version"] != 1 or event["project"] != slug
            or state["project"] != slug or len(parents) > 1
            or event["parent"] != (parents[0]["sha"] if parents else None)):
        raise ValueError("invalid journal provenance")
    with tempfile.NamedTemporaryFile() as anchor, tempfile.NamedTemporaryFile() as proof:
        directory = gh("api", f"repos/{slug}/contents/.process?ref={trusted_base}")
        if not isinstance(directory, list):
            raise ValueError("invalid process directory")
        anchor_path = ".process/journal.allowed-signers"
        if not any(entry["path"] == anchor_path for entry in directory):
            anchor_path = ".process/project/journal.allowed-signers"
        anchor.write(contents(anchor_path, trusted_base))
        anchor.flush()
        proof.write(envelope["signature"].encode("ascii"))
        proof.flush()
        subprocess.run(["ssh-keygen", "-Y", "verify", "-I", "process-journal", "-n", "herdr-process-event-v1",
                        "-f", anchor.name, "-s", proof.name], input=canonical(event),
                       capture_output=True, timeout=15, check=True)
    verify_journal_protection(slug, state.get("journalProtection"), journal_policy_read,
                              require_writer=anchor_path == ".process/journal.allowed-signers")
    return trusted_base, state


def hosted_principal_matches(slug, pr, default_branch, record, metadata, principal_required, aggregate_required=False):
    try:
        trusted_base, state = signed_project_state(slug, default_branch)
        digest = hashlib.sha256(canonical(metadata)).hexdigest()
        build_metadata = dict(metadata, prs=[{key: value for key, value in row.items() if key != "security"}
                                              for row in metadata["prs"]])
        build_digest = hashlib.sha256(canonical(build_metadata)).hexdigest()
        included = [{"pr": row["pr"], "head": row["head"]} for row in record["included"]]
        if record.get("base") != trusted_base:
            return False
        # The build certifies the initial metadata. Promotion can publish a later
        # record with the measured matrix while retaining the same train head.
        publications = [job for job in state["jobs"].values()
                        if job.get("job") in ("train-build", "train-promotion")
                        and (job.get("publication") or {}).get("pr") == pr["number"]
                        and job["publication"].get("branch") == pr["headRefName"]
                        and job["publication"].get("head") == pr["headRefOid"]]
        record_digest = hashlib.sha256(canonical(record)).hexdigest()
        if (not any(job.get("metadata") == build_digest for job in publications)
                or not any(job["publication"].get("record") == record_digest for job in publications)):
            return False
        if not principal_required:
            return True
        for job in state["jobs"].values():
            if job.get("job") != "train-promotion":
                continue
            promotion = job.get("promotion") or {}
            train = promotion.get("train") or {}
            prepared = job.get("preparation") or {}
            report = prepared.get("principalReport") or {}
            action = state["actions"].get(prepared.get("principalAction")) or {}
            if (promotion.get("branch") == pr["headRefName"] and train.get("pr") == pr["number"]
                    and train.get("head") == pr["headRefOid"] and train.get("base") == trusted_base
                    and prepared.get("included") == included and report.get("metadata") == digest
                    and (not aggregate_required or report.get("aggregate")==dict(base=trusted_base,head=train["head"],passed=True))
                    and report.get("drops") == [] and action.get("stage") == "principal-review"
                    and action.get("status") == "settled" and action.get("disposition") == "approved"
                    and action.get("pr") == pr["number"] and action.get("head") == pr["headRefOid"]
                    and action.get("assessment") and action["assessment"] == report.get("assessment")):
                return True
    except (Failure, KeyError, TypeError, AttributeError, ValueError, OSError, subprocess.SubprocessError) as error:
        raise BadInput("authenticated principal evidence unavailable or invalid") from error
    return False


def validate_train(slug, pr, default_branch, found, settings):
    """Check the train record and its measured member attribution at this PR head."""
    try:
        branch, head = pr["headRefName"], pr["headRefOid"]
        if (pr["baseRefName"] != default_branch or
                (pr.get("headRepository") or {}).get("nameWithOwner", "").casefold() != slug.casefold()):
            raise BadInput("the train must belong to the configured repository and target its default branch")
        _, record = blocks(pr["body"], RECORD_BLOCK, "train-record")
        _, metadata = blocks(pr["body"], TRAIN_BLOCK, "train-metadata")
        if not record or not metadata or (record.get("train"), record.get("head")) != (branch, head):
            raise BadInput("the train record or metadata is missing or belongs to a different train head")
        if not isinstance(record.get("base"), str) or not SHA.fullmatch(record["base"]):
            raise BadInput("the train record requires an exact base commit")
        included = record.get("included")
        if not isinstance(included, list) or not included:
            raise BadInput("the train record must include a pull request")
        numbers = set()
        for row in included:
            if (not isinstance(row, dict) or type(row.get("pr")) is not int or row["pr"] <= 0 or
                    row["pr"] in numbers or row["pr"] == pr["number"] or not isinstance(row.get("head"),str)
                    or not SHA.fullmatch(row["head"])):
                raise BadInput("the train record contains an invalid or repeated PR or head")
            numbers.add(row["pr"])
        members = metadata.get("prs")
        if not isinstance(members, list) or not all(isinstance(row, dict) for row in members):
            raise BadInput("train metadata lacks its member records")
        findings = {}
        for row in members:
            security = row.get("security")
            if security is None or security == {"verdict": "not required"}:
                continue
            if (not isinstance(security, dict) or security.get("verdict") != "pass" or
                    not isinstance(security.get("assessor"), str) or not security["assessor"].strip() or
                    not isinstance(security.get("findings"), list) or
                    not all(isinstance(item, dict) and item.get("level") in LEVELS and
                            isinstance(item.get("summary"), str) and item["summary"].strip() for item in security["findings"])):
                raise BadInput("train metadata contains an incomplete or failing principal review")
            findings[str(row.get("pr"))] = security
        expected, _, drops = train_description(slug, pr, default_branch, found, settings, True, findings)
        # Low-risk trains can be published without a principal assignment.
        for actual, measured in zip(members, expected["prs"]):
            if "security" not in actual and measured.get("security") == {"verdict": "not required"}:
                del measured["security"]
        if drops or expected != metadata or any(r.get("security") == {"verdict": "not run"} for r in expected["prs"]):
            raise BadInput("train metadata differs from the measured members, attribution or principal review")
        risk = risk_floor(changed_paths(record["base"], head), settings)[0]
        principal_required = level(risk) >= level(settings["security"]["principalMinLevel"])
        verify_hosted_principal(slug, pr, default_branch, record, metadata, bool(findings) or principal_required, principal_required)
    except (BadInput, Stale) as error:
        return 1, ["pr-metadata: invalid train metadata: "+str(error)]
    return 0, ["pr-metadata: #%d's train-metadata block is valid at %s" % (pr["number"], head)]


def validate(slug, pr, default_branch, found, settings, notes_only=False):
    """(exit code, report lines) of --validate."""
    head = pr["headRefOid"]
    prefix = settings.get("trainPrefix")
    if prefix and pr.get("headRefName", "").startswith(prefix):
        return validate_train(slug, pr, default_branch, found, settings)
    try:
        _, value = blocks(pr["body"] or "", PR_BLOCK, "pr-metadata")
        failures = [] if value is not None else ["the description has no pr-metadata block"]
    except BadInput as error:
        failures, value = [str(error)], None
    warnings = []
    if value is not None:
        failures, warnings = block_failures(value, evaluate(slug, pr, default_branch, found, settings, notes_only),
                                            settings)
    if failures:
        return 1, ["pr-metadata: #%d's pr-metadata block is invalid at %s:" % (pr["number"], head)] + \
            ["- " + failure for failure in failures] + warnings
    return 0, warnings + ["pr-metadata: #%d's pr-metadata block is valid at %s" % (pr["number"], head)]


def train_prs(body):
    """[(pr, head or None, issue or None)] of a train description."""
    match, value = blocks(body, RECORD_BLOCK, "train-record")
    if value is not None and isinstance(value.get("included"), list):
        return [(int(item["pr"]), item.get("head"), item.get("issue")) for item in value["included"]
                if isinstance(item, dict) and isinstance(item.get("pr"), int)]
    return [(int(m.group(1)), m.group(2), None) for m in map(TRAIN_LINE.match, body.splitlines()) if m]


def recorded_contribution(pr, commits, found, settings, train_head, train_counts):
    """(agents by id, retained counts) of a train PR's own pr-metadata block, after checking its retained lines
    (from `train_counts`, the blame counts at the train head) against the notes; a block that is missing or
    differs is a Stale."""
    number = pr["number"]
    try:
        _, value = blocks(pr["body"] or "", PR_BLOCK, "pr-metadata")
    except BadInput as error:
        raise Stale("#%d: %s" % (number, error))
    if value is None:
        raise Stale("#%d has no pr-metadata block" % number)
    actual, _, _, counted = retained_from(train_counts, commits, agent_commits(commits, found, settings),
                                          settings["enforceAttribution"])
    attribution = value.get("attribution") if isinstance(value.get("attribution"), dict) else {}
    recorded = attribution.get("retained") if isinstance(attribution.get("retained"), dict) else {}
    if {key: recorded.get(key) for key in actual} != actual:
        raise Stale("#%d's retained lines at the train head %s are %s, but its block records %s"
                    % (number, train_head, json.dumps(actual), json.dumps(recorded)))
    # A train merges nothing out of compliance: the member is held to the checks its own --validate applies to the data.
    measured = {"attribution": {"retained": actual, "contributionBand": band(actual["agentLines"], actual["humanLines"], counted)}}
    unmet = compliance_failures(lambda name: field(value, name), measured, settings, train=True)
    if unmet:
        raise Stale("#%d's block is out of compliance: %s" % (number, "; ".join(unmet)))
    # The agents a member's description names are its own to edit: an attributed one is credited only as the notes at
    # this head say, and no id is named twice, before the train carries them as its own.
    measured = agents_of(commits, found, ledger=False)
    for ident, agent in author_agents(commits, found, settings).items():
        measured.setdefault(ident, agent)
    # An entry the notes do not credit is the member's own refusal (--validate); the train takes no credit from it.
    ceilings = ceilings_of(commits, found, True)
    value = train_entries(number, value, measured, ceilings)
    wrong = [row for row in agent_differences(value, measured, ceilings) if not row.startswith("obsolete agent ")]
    if wrong:
        raise Stale("#%d's agents differ from the notes at the train head: %s" % (number, ", ".join(wrong)))
    agents = {}
    for entry in agent_list(value):
        if isinstance(entry, dict) and isinstance(entry.get("id"), str):
            # An entry the notes don't measure carries no credit: a count that is not a whole number is no count (the
            # member's own --validate refuses it, and a train never stops for it).
            agent = json.loads(json.dumps(entry))
            if attributed(agent) and agent["id"] not in measured:
                agent.update(commits=0, lines={"added": 0, "removed": 0})
            beyond = [key for key in odd_fields(agent) if key in RECORDED]
            if beyond:
                print("pr-metadata: #%d's agent %s records %s beyond its bound; the train counts it as zero"
                      % (number, json.dumps(agent["id"]), ", ".join(beyond)), file=sys.stderr)
            agent = sound(agent)
            for key, default in (("sessions", []), ("commits", 0), ("wallSeconds", None), ("activeSeconds", None),
                                 ("tokens", None), ("lines", {"added": 0, "removed": 0})):
                agent.setdefault(key, default)
            agents[agent["id"]] = agent
    return agents, actual


def finite(value, where="metadata"):
    """The value with every number that is not finite (NaN, Infinity) blanked to null, each named on stderr: the JSON the
    process publishes never carries one, whatever a member's block held."""
    if isinstance(value, float) and not math.isfinite(value):
        print("pr-metadata: %s holds %r; it is published as null" % (where, value), file=sys.stderr)
        return None
    if isinstance(value, dict):
        return {key: finite(item, "%s.%s" % (where, key)) for key, item in value.items()}
    if isinstance(value, list):
        return [finite(item, "%s[%d]" % (where, index)) for index, item in enumerate(value)]
    return value


def train_entries(number, value, measured, ceilings):
    """The member's block as a train reads it: an entry's role, model or harness that is not text, and a time beyond what
    its notes allow, are each replaced by what the notes say (the writer's value, as --validate's refusal asks the
    author for), and the member is named. A member validated before those refusals existed still rides the train."""
    if not isinstance(value.get("agents"), list):
        return value
    entries = []
    for entry in value["agents"]:
        if isinstance(entry, dict) and isinstance(entry.get("id"), str):
            noted = measured.get(entry["id"]) or {}
            wrong = [key for key in ("role", "model", "harness") if entry.get(key) is not None and not isinstance(entry.get(key), str)]
            wrong += beyond_notes(entry, (ceilings or {}).get(entry["id"]))
            if wrong:
                entry = dict(entry, **{key: noted.get(key) if key in noted else ("unknown" if key in ("role", "model", "harness") else None)
                                       for key in wrong})
                print("pr-metadata: #%d's agent %s records %s the notes do not allow; the train takes the notes' value"
                      % (number, json.dumps(entry["id"]), ", ".join(wrong)), file=sys.stderr)
        entries.append(entry)
    return dict(value, agents=entries)


def read_findings(path):
    """The principal security review's findings file, by PR number; a file of another shape is a BadInput."""
    try:
        with open(path, encoding="utf-8") as f:
            value = json.load(f)
    except (OSError, ValueError) as error:
        raise BadInput("can't read the security findings %s: %s" % (path, error))
    good = isinstance(value, dict) and all(
        NUMBER.fullmatch(key) and isinstance(item, dict) and isinstance(item.get("assessor"), str) and item["assessor"]
        and item.get("verdict") in ("pass", "fail") and isinstance(item.get("findings"), list)
        and all(isinstance(f, dict) and f.get("level") in LEVELS and isinstance(f.get("summary"), str) and f["summary"]
                for f in item["findings"])
        for key, item in value.items())
    if not good:
        raise BadInput("the security findings %s aren't {\"<pr>\": {\"assessor\", \"verdict\": \"pass\"|\"fail\", "
                       "\"findings\": [{\"level\": \"R0\"..\"R3\", \"summary\"}]}}" % path)
    return value


def principal_security(number, floor, findings, settings):
    """(the PR's train-metadata security entry, the blocking findings' summaries)."""
    security = settings["security"]
    if level(floor) < level(security["principalMinLevel"]):
        return {"verdict": "not required"}, []
    item = findings.get(str(number))
    if item is None:
        return {"verdict": "not run"}, []
    blocking = [f["summary"] for f in item["findings"] if level(f["level"]) >= level(security["blockAtLevel"])]
    kept = [f for f in item["findings"] if level(f["level"]) >= level(security["recordAtLevel"])]
    return {"assessor": item["assessor"], "verdict": item["verdict"], "findings": kept, "dropped": bool(blocking)}, \
        blocking


def train_description(slug, train, default_branch, found, settings, notes_only=False, findings=None):
    """(train-metadata, the new description, [(pr, summaries)] to drop)."""
    listed = train_prs(train["body"] or "")
    if not listed:
        raise BadInput("#%d's description lists no train PRs" % train["number"])
    records = pulls(slug, [n for n, _, _ in listed])
    total = {"agentLines": 0, "humanLines": 0, "unattributedLines": 0, "totalLines": 0}
    agents, prs, drops = {}, [], []
    train_head = train_counts = None
    heads, commit_sets = {}, {}
    for number, head, _ in listed:
        head = head or records[number]["headRefOid"]
        if not SHA.fullmatch(head):
            head = git("rev-parse", "--verify", head + "^{commit}").stdout.strip()
        heads[number] = head
        if notes_only or findings is not None:
            commit_sets[number] = pr_commits(records[number], head, default_branch)
    if notes_only:
        train_head = train["headRefOid"]
        ensure_head(train, train_head)
        train_base = git("merge-base", train_head, boundary(train, default_branch)[0]).stdout.strip()
        ranges = split_excluded(added_ranges(train_base, train_head), settings)[0]
        train_counts = blame_counts(train_head, ranges, set().union(*(c for c, _ in commit_sets.values())))
    for number, _, issue in listed:
        pr, head = records[number], heads[number]
        if notes_only:
            computed, retained = recorded_contribution(pr, commit_sets[number][0], found, settings, train_head,
                                                       train_counts)
        else:
            result = contribution(pr, head, default_branch, found, settings)
            computed, retained = result["agents"], result["attribution"]["retained"]
        for key in total:
            total[key] += retained[key]
        for ident, agent in computed.items():
            agent = sound(agent)
            if ident not in agents:
                agents[ident] = json.loads(json.dumps(agent))
                continue
            into = agents[ident]
            if any(into.get(key) != agent.get(key) for key in ("role", "harness", "model")) and attributed(agent) \
                    and not attributed(into):
                # An id with no credit so far is the identity of whoever is credited with it; neither stops the train.
                into.update({key: agent[key] for key in ("role", "harness", "model")})
            into["sessions"] = sorted(set(into["sessions"]) | set(agent["sessions"]))
            into["commits"] += agent["commits"]
            for key in ("wallSeconds", "activeSeconds"):
                into[key] = add(into[key], agent[key])
            into["tokens"] = add_tokens(into["tokens"], agent["tokens"]) if agent["tokens"] else into["tokens"]
            for key in ("added", "removed"):
                into["lines"][key] += agent["lines"][key]
        issues = nodes(pr, "closingIssuesReferences")
        entry = {"pr": number, "issue": issue if issue is not None else (issues[0]["number"] if issues else None),
                 "head": head}
        if findings is not None:
            floor = risk_floor(changed_paths(commit_sets[number][1], head), settings)[0]
            entry["security"], blocking = principal_security(number, floor, findings, settings)
            if blocking:
                drops.append((number, blocking))
        prs.append(entry)
    listed_agents = [agents[k] for k in sorted(agents)]
    totals = {"wallSeconds": None, "activeSeconds": None, "tokens": None, "lines": {"added": 0, "removed": 0}}
    for agent in listed_agents:
        for key in ("wallSeconds", "activeSeconds"):
            totals[key] = add(totals[key], agent[key])
        totals["tokens"] = add_tokens(totals["tokens"], agent["tokens"]) if agent["tokens"] else totals["tokens"]
        for key in ("added", "removed"):
            totals["lines"][key] += agent["lines"][key]
    match, _ = blocks(train["body"] or "", TRAIN_BLOCK, "train-metadata")
    meta = {"schemaVersion": 1, "train": train["headRefName"], "prs": prs, "agents": listed_agents,
            "retained": total, "totals": totals}
    return meta, replace_block(train["body"] or "", match, render("train-metadata:", meta)), drops


def digest(text):
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def write(slug, number, read_body, body, expected):
    fresh = pulls(slug, [number])[number]
    if fresh["headRefOid"] != expected:
        raise Failure("#%d head changed before the metadata write" % number)
    current = fresh["body"] or ""
    if digest(current) != digest(read_body):
        raise Failure("#%d's description changed since it was read; nothing written" % number)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".md", delete=False) as f:
        f.write(body)
        path = f.name
    try:
        gh("pr", "edit", str(number), "-R", slug, "--body-file", path, parse=False)
    finally:
        os.unlink(path)


def main(argv):
    try:
        options = arguments(argv)
        number, flags = options["number"], options["flags"]
        notes_only = "--notes-only" in flags
        slug, default_branch, settings = project()
        findings = read_findings(options["findings"]) if options["findings"] is not None else None
        assess = read_assessment(options["assess"]) if options["assess"] is not None else None
        pr = pulls(slug, [number], None if options["train"] else settings["trainPrefix"])[number]
        if options["expected"] is not None and options["expected"] != pr["headRefOid"]:
            raise Failure("#%d head differs from --expected-head" % number)
        if notes_only:
            fetch_notes(strict=True)
            found = notes(REMOTE_NOTES)
        else:
            fetch_notes()
            found = notes()
        if "--check" in flags:
            print(check_description(pr, default_branch, found, settings))
            return 0
        if "--evidence" in flags:
            computed = evaluate(slug, pr, default_branch, found, settings, notes_only)
            print(json.dumps(evidence_of(computed, pr["headRefOid"]), indent=2, ensure_ascii=False))
            return 0
        if "--validate" in flags:
            code, report = validate(slug, pr, default_branch, found, settings, notes_only)
            print("\n".join(report))
            return code
        drops = []
        if options["train"]:
            meta, body, drops = train_description(slug, pr, default_branch, found, settings, notes_only, findings)
        else:
            meta, body = pr_description(slug, pr, default_branch, found, settings, notes_only, assess)
        if "--write" in flags:
            write(slug, number, pr["body"] or "", body, pr["headRefOid"])
            print("pr-metadata: wrote #%d's %s block" % (number, "train-metadata" if options["train"] else "pr-metadata"))
        elif "--json" in flags:
            print(json.dumps(finite(meta), indent=2, ensure_ascii=False, allow_nan=False))
        else:
            sys.stdout.write(body)
        for dropped, summaries in drops:
            print("pr-metadata: drop #%d: %s" % (dropped, "; ".join(summaries)), file=sys.stderr)
        return 4 if drops else 0
    except Stale as error:
        print("pr-metadata: %s" % error, file=sys.stderr)
        return 1
    except BadInput as error:
        print("pr-metadata: %s" % error, file=sys.stderr)
        return 2
    except JournalUnreadable as error:
        print("pr-metadata: %s; this is not a fault of the description, and the check passes when it is run again" % error, file=sys.stderr)
        return EXIT_JOURNAL_UNREADABLE
    except Failure as error:
        print("pr-metadata: %s" % error, file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
