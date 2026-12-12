"""Build the train branch from the Ready PRs, in a clone only. Run through train-assemble.

Usage: train-assemble [--train <name>] [--at <ISO 8601 UTC>] [--operator] [--json]
  --train <name>  the train branch's name instead of the next promotion's; it must be a git branch name under
                  train.branchPrefix.
  --at <time>     the clock, `YYYY-MM-DDTHH:MM:SSZ` (UTC); tests and replays. Default: the system clock.
  --operator      the merge loop's own run: continue although the train's PR is no longer a draft.
  --json          print one compact JSON object and nothing else (below).
No positional arguments; an unknown option, a repeated one or a missing value is exit 1.

What it does, in order. (1) It reads the project and checks the opt-in. (2) It names the train: the first time in
train.promotions, in train.timeZone, strictly after the clock (today's, else tomorrow's), as
<train.branchPrefix><YYYY-MM-DD>-<HHMM> in that zone. (3) One batched GraphQL read (below). (4) A train PR that is no
longer a draft ends the run (exit 2) unless --operator. (5) It picks the PRs. (6) It makes a fresh clone under the run
folder, fetches, loads or rebuilds the train branch and merges. (7) It saves and prints the new record.
The script never pushes, comments, edits a PR or sets a status; the clone is the only place it writes besides the run
folder and the rate-limit state file. It uses no pool environment variable.

Inputs. Project values come only from ../project.json beside this folder:
  repository.slug ("<owner>/<name>") and repository.defaultBranch;
  tracker.owner, tracker.number and tracker.statusField, and tracker.statuses (each with name and setBy);
  codex.reviewer: the Ready status is the first of tracker.statuses whose setBy holds it;
  train.branchPrefix, train.promotions (sorted, distinct "HH:MM" texts), train.timeZone (an IANA zone name),
  train.generatedFiles (a list of {"path", and one of "command" or "keepBothRows"}) and train.exemptionCheck (the
  repository-relative path of the Python module holding the delivery exemption parser).
  A project that grants no delivery exemptions may set train.allowDeliveryExemptions to false
  and omit the parser. Assembly includes ordinary PRs and drops PRs claiming an exemption.
The project node and the Status field are named in the read (`fieldValueByName(name: <statusField>)`); no ID is kept
in the script or the config. productOwnerLogin comes from `git show origin/<defaultBranch>:.process/project.json` in the
clone, through set_status.product_owner_login. A key of this task that is missing turns the capability off (below); a
key of the wrong shape, an unknown zone, an unsorted promotion list, a generatedFiles entry with none or both of
command and keepBothRows, or a missing key the read needs is exit 1.

Opt-in. The keys are checked first, in this order: train.branchPrefix, train.promotions, train.timeZone,
train.generatedFiles, train.exemptionCheck. The first one missing prints
`train-assemble: project.json has no train.{key}; train assembly is off.` and exits 0 before any gh or git call.

The read (the one GraphQL query, an `api graphql` call through set_status.gh, pages of 50): the train's open PR
(`pullRequests(headRefName:)`) and the search `repo:<slug> is:pr is:open draft:false base:<defaultBranch>
sort:created-asc` with, per PR, its number, state, createdAt, draft flag, base, head branch and head commit, its head
commit's committedDate, its comments (the last 100) and its closing issues with their comments (the last 100) and
project items (project number, owner and the Status value's name and updatedAt). Every page is read in this run, from the
first, also on a rerun after a rate limit: no page from an earlier run is ever used as eligibility data, so a PR whose
issue left Ready is dropped and one that became eligible on an earlier page is found, and the train's open PR, its
draft flag and record are current.
A PR's paths are not read here: they come from git in the clone (see Any other conflict). A reply of another shape
is exit 3. Most gh calls one run makes: one per page of 50 open, non-draft PRs into the default branch,
ceil(count / 50), and at least 1; no other gh call, and never a mutation, `gh project item-list`, `gh project view` or
`gh project field-list`. Output of this read goes to read.json in the run folder.

Which PRs. The script checks every condition again itself: the PR is open, not a draft and based on the default
branch, and a closing issue has an item on project tracker.owner/tracker.number whose Status is the Ready status. The
PRs are ordered by createdAt ascending, ties by number.
  Head unchanged since Ready: the newest line of the closing issue's comments that begins
  `<!-- review-verdict head=<40 hex> verdict=<the Ready status> at=` (the Ready status is the one named above, matched
  as plain text whatever characters it holds) names the head (a marker quoted mid-line is ignored); the PR is
  unchanged when it equals the PR's head, else moved. With no such marker the head is unchanged when its committedDate
  is earlier than the Status value's updatedAt, and the lines and JSON carry `ready-head=inferred`; otherwise moved. A
  moved PR is left out of the train and not written to the record's dropped list (the schema has no reason for it).
  Head fetched is the head read: after the fetch each picked PR's head is compared with `refs/remotes/pr/<n>` (what
  refs/pull/<n>/head holds now); a PR that moved after the read, whatever the new head's relation to the read one, is
  moved too, left out before the exemptions are screened, and its fetched head is the one the rebuild decision sees.
  Delivery exemptions: each comment of the PR that parse_exemption (from the train.exemptionCheck module) accepts as an
  exemption comment is checked as the delivery check does: its author is productOwnerLogin of main's project.json
  (the default branch's, so a PR can't name itself the owner), it has no missing part, and each entry fullmatches ENTRY
  and names exactly one of the PR's own commits (`git rev-list <head> ^origin/<defaultBranch>`, first 8 hex digits).
  Any failure drops the PR with reason `exemption`; when every check passes, the newest such comment's URL is the
  included entry's `exemption`, else null. A reused branch's included entries take the exemption of their current
  screened PR, keeping their addition metadata and resolutions.

Load or rebuild. The clone is `git clone --no-tags <origin URL>` of this repository's `origin` (read with
`git remote get-url origin`) into clone/ of the run folder, then `git fetch` of the default branch, of the train
branch (a missing one is no error) and of `refs/pull/<n>/head` of each PR picked. The record is the train PR's
description's one `train-record v1` block, read with train-record's block pattern and its checker (train-record.py
beside this file). The train branch is reused when the record is valid and for this train, its `base` equals
origin/<defaultBranch>, origin/<train> is at its `head`, and every included PR is still picked at the same head: the
branch is checked out at that head and only the PRs not yet included are merged, in createdAt order. Otherwise it is
rebuilt: the branch is created from origin/<defaultBranch>, the record's included PRs that are still picked at the same
head are merged in record order, then the others in createdAt order; when an included PR's head changed, whether or
not it is still picked (a head that moved without a new Ready verdict is a moved PR, left out), every PR picked is
merged again in createdAt order. An included entry re-merged at the same head keeps its added_at and added_by_run. With
no train PR the train is new: no record, nothing carried over. The new record's `runs` carry over from a valid old
record, and its `matrix` only on reuse (null after a rebuild); its `dropped` list holds this run's drops. An included
PR that is no longer picked is left out (the `left` line), and an unusable record is said why in the rebuild line.

Merging. Each PR: `git -c merge.conflictStyle=merge merge --no-edit <head>`. A clean merge is appended to `included`
(pr, head, issue: the Ready closing issue, added_at: the clock, added_by_run: the run id, exemption, resolutions). On a
conflict the conflicted paths are `git diff --name-only --diff-filter=U`.
  Generated-text conflicts. When every conflicted path matches the `path` (an fnmatch pattern on the repository-relative
  path) of a train.generatedFiles entry, the entries with `keepBothRows` run first, then the ones with `command`, then
  each path is added and `git commit --no-edit` made. `keepBothRows` is the heading line of a Markdown section (the
  text up to the next `## ` heading): every conflict hunk must lie inside it, and both of its sides must be only table
  rows (lines that start with `|`, never the table's header row or its `|---|` separator row); the hunk becomes the
  ours side's rows followed by the theirs side's rows not already among them, and nothing else in the file changes.
  `command` is an argv run in the clone's root, its output in resolver-<pr>.log of the run folder, once per entry. Before
  it runs, each conflict hunk of the entry's paths whose two sides are only table lines (lines that start with `|`)
  is replaced by its ours side, since the command regenerates the table from the merged sources; a path with any other
  hunk (prose, say) is a real conflict and the command doesn't run. An exit other than 0 is a real conflict, and a
  command that can't be run is exit 3. A file that still holds a conflict marker line afterwards is a real conflict. Each resolved path is recorded in the entry's resolutions as
  `<path>: keepBothRows` or `<path>: command <argv>` and printed as a `resolved` line.
  Any other conflict. `git merge --abort`; the PR is dropped with reason `conflict`, `files` (the conflicted paths), and
  `against_pr`: the newest PR already in the new record's included list (latest merge first) whose own paths include
  one of them, else null. A PR's own paths are `git diff --name-only -z refs/remotes/origin/<defaultBranch>...<head>`
  in the clone (its changes since the merge base, every path however many), one git call per PR, made when needed.
The new record (train, base, head: the train branch's head, included, dropped, runs, matrix) is checked with
train-record's checker and saved as record.json in the run folder, which train-record render and write accept.

Output. One line per item and a final summary line, stdout at most 40 lines: with more than 39 item lines the first 38
print, then the `more lines` line, then the summary. Every line of the run (all the items) and the whole product
are in detail.json of the run folder. Lines, each beginning `train-assemble: `, with {placeholders} filled in
(a head is its first 12 characters; every text from outside has its whitespace runs made one space and is cut to 200
characters):
  train-assemble: project.json has no train.{key}; train assembly is off.
  train-assemble: train {train} is under test (#{pr} is not a draft); nothing changed
  train-assemble: new train {train} from base {base}
  train-assemble: reuse {train}: base {base}, {count} included
  train-assemble: rebuild {train}: {reason}
  train-assemble: moved #{pr} head {head} (Ready at {ready})
  train-assemble: moved #{pr} head {head} (fetched head differs from read head {read})
  train-assemble: exemption #{pr} {url}
  train-assemble: included #{pr} head {head} issue #{issue}
  train-assemble: included #{pr} head {head} issue #{issue} ready-head=inferred
  train-assemble: kept #{pr} head {head}
  train-assemble: resolved #{pr} {path}: {resolver}
  train-assemble: dropped #{pr} head {head} conflict: {files}; against {against}
  train-assemble: dropped #{pr} head {head} exemption: {failure}
  train-assemble: left #{pr} out: no longer a candidate
  train-assemble: {count} more lines in {path}
  train-assemble: train {train}; base {base}; head {head}; included {new} new, {kept} kept; dropped {dropped} ({reasons}); moved {moved}; resolutions {resolutions}; record {record}; run {folder}
  train-assemble: bad argument: {message}
  train-assemble: usage: train-assemble [--train <name>] [--at <ISO 8601 UTC>] [--operator] [--json]
  train-assemble: bad config: {message}
  train-assemble: failed: {message}; log {path}
  train-assemble: failed: {message}
  train-assemble: rate limited; state saved {path}; rerun resumes
  train-assemble: interrupted
`ready-head=inferred` marks a PR whose head was judged unchanged by the committer date (no marker). {against} is `#<pr>`
or `none`; {reasons} is `<reason> <count>` texts joined by `, `, or `none`. {message} is a failed command's first line
cut to 200 characters; git, resolver and gh output never reaches stdout or stderr. With --json the product is one
compact JSON object, its keys in this order: train, base, head, included (the new record's), dropped (this run's),
moved (pr, head, ready), resolutions (`#<pr> <path>: <resolver>` texts), record (the saved path), folder; the item
and summary lines are not printed (the lines above that end the run early still are).

Files. The run folder is $TMPDIR/process/train-assemble/<run id>/ (run id: <UTC yyyymmddThhmmssZ>-<pid>), made when
the run first writes (a hands-off run and an opt-in refusal make none): clone/, git.log (every git command and its
output), resolver-<pr>.log, read.json (the GraphQL pages), record.json, detail.json and gh-error.txt (a failed gh
call's message). The rate-limit state is $TMPDIR/process/train-assemble/state-<train, with / as ->.json.

Rate limit. A gh failure that is a rate limit (set_status.RateLimited, or a message holding `rate limit`,
`submitted too quickly`, `HTTP 429`, `Too Many Requests` or `RATE_LIMITED`) saves the train's name and the clock to
the state file, prints the rate-limit line and exits 75. A rerun reads every page again from the first; the state file
is deleted when a read is complete.

Exit codes: 0 done, nothing wrong (or the capability off); 1 bad arguments or config; 2 done, something found that
needs an agent: a PR dropped (conflict or exemption) or moved, or the train under test (nothing changed); 3 a gh, git
or command call failed, or the read's output was of the wrong shape; 75 rate limited, state saved; 130 interrupted
(SIGINT; 129 for SIGHUP and 143 for SIGTERM): one line on stderr, no traceback, the run folder removed.
"""
import datetime
import fnmatch
import importlib.util
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import types
import zoneinfo

SCRIPTS = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, SCRIPTS)  # python3 -I leaves this folder off
from train_project import effective_project, project_file, shared_argument

READ_LIMIT = 1 << 20
MAX_LINES = 40
SHOWN = 200
PAGE = 50
MAX_PAGES = 25
KEYS = ("branchPrefix", "promotions", "timeZone", "generatedFiles", "exemptionCheck")
TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
CLOCK = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
SLUG = re.compile(r"[^/\s]+/[^/\s]+")
HEX40 = re.compile(r"[0-9a-f]{40}")
MARKER_START = r"(?m)^<!-- review-verdict head=([0-9a-f]{40}) verdict="
MARKER_END = r" at="
SEPARATOR = re.compile(r"\|[ :|-]*")
RUN_DIR = None

OFF = "train-assemble: project.json has no train.{key}; train assembly is off."
UNDER_TEST = "train-assemble: train {train} is under test (#{pr} is not a draft); nothing changed"
NEW = "train-assemble: new train {train} from base {base}"
REUSE = "train-assemble: reuse {train}: base {base}, {count} included"
REBUILD = "train-assemble: rebuild {train}: {reason}"
MOVED = "train-assemble: moved #{pr} head {head} (Ready at {ready})"
MOVED_FETCHED = "train-assemble: moved #{pr} head {head} (fetched head differs from read head {read})"
EXEMPTION = "train-assemble: exemption #{pr} {url}"
INCLUDED = "train-assemble: included #{pr} head {head} issue #{issue}"
INCLUDED_INFERRED = "train-assemble: included #{pr} head {head} issue #{issue} ready-head=inferred"
KEPT = "train-assemble: kept #{pr} head {head}"
RESOLVED = "train-assemble: resolved #{pr} {path}: {resolver}"
DROP_CONFLICT = "train-assemble: dropped #{pr} head {head} conflict: {files}; against {against}"
DROP_EXEMPTION = "train-assemble: dropped #{pr} head {head} exemption: {failure}"
LEFT = "train-assemble: left #{pr} out: no longer a candidate"
MORE = "train-assemble: {count} more lines in {path}"
SUMMARY = ("train-assemble: train {train}; base {base}; head {head}; included {new} new, {kept} kept; "
           "dropped {dropped} ({reasons}); moved {moved}; resolutions {resolutions}; record {record}; run {folder}")
BAD_ARGUMENT = "train-assemble: bad argument: {message}"
USAGE = "train-assemble: usage: train-assemble [--train <name>] [--at <ISO 8601 UTC>] [--operator] [--json]"
BAD_CONFIG = "train-assemble: bad config: {message}"
FAILED_LOG = "train-assemble: failed: {message}; log {path}"
FAILED = "train-assemble: failed: {message}"
RATE = "train-assemble: rate limited; state saved {path}; rerun resumes"
INTERRUPTED = "train-assemble: interrupted"

QUERY = (
    "query($owner: String!, $name: String!, $search: String!, $cursor: String, $field: String!, $train: String!) { "
    "train: repository(owner: $owner, name: $name) { pullRequests(headRefName: $train, states: OPEN, first: 1) { "
    "nodes { number isDraft body headRefOid } } } "
    "prs: search(type: ISSUE, query: $search, first: 50, after: $cursor) { pageInfo { hasNextPage endCursor } "
    "nodes { ... on PullRequest { number state createdAt isDraft baseRefName headRefName headRefOid "
    "commits(last: 1) { nodes { commit { committedDate } } } "
    "comments(last: 100) { nodes { url body author { login } } } "
    "closingIssuesReferences(first: 10) { nodes { number comments(last: 100) { nodes { body } } "
    "projectItems(first: 20) { nodes { project { number owner { ... on Organization { login } ... on User { login } } } "
    "fieldValueByName(name: $field) { ... on ProjectV2ItemFieldSingleSelectValue { name updatedAt } } } } } } } } } }")


class Exit(Exception):
    """The run ends with this exit code after printing these lines."""

    def __init__(self, code, lines):
        Exception.__init__(self, lines)
        self.code, self.lines = code, lines


# ---- text, output and the run folder ----

def shown(value):
    """One text from outside in a line: whitespace runs made one space, cut to SHOWN characters."""
    return re.sub(r"\s+", " ", str(value)).strip()[:SHOWN]


def first_line(text):
    return shown(next((line for line in str(text).splitlines() if line.strip()), "failed"))


def say(lines, err=False):
    stream = sys.stderr if err else sys.stdout
    stream.write("".join(line + "\n" for line in lines))
    stream.flush()


def save(path, content):
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(content)
    return path


def run_folder(run_id):
    global RUN_DIR
    if RUN_DIR is None:
        RUN_DIR = os.path.join(tempfile.gettempdir(), "process", "train-assemble", run_id)
        os.makedirs(RUN_DIR, exist_ok=True)
    return RUN_DIR


def interrupt(signal_number, frame):
    """The SIGINT, SIGTERM and SIGHUP handler: the run folder removed, one line, 128 plus the signal's number."""
    if RUN_DIR:
        shutil.rmtree(RUN_DIR, ignore_errors=True)
    say([INTERRUPTED], err=True)
    raise SystemExit(128 + signal_number)


def install_interrupt():
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, interrupt)


def stamp(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_time(text):
    """A UTC datetime from `YYYY-MM-DDTHH:MM:SSZ` text, or None."""
    if not (isinstance(text, str) and TIME.fullmatch(text)):
        return None
    try:
        return datetime.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
    except ValueError:
        return None


# ---- arguments, project and config ----

def arguments(argv):
    options, rest = {}, list(argv)
    while rest:
        item = rest.pop(0)
        takes = {"--train": True, "--at": True, "--operator": False, "--json": False}.get(item)
        if takes is None or item in options or (takes and not rest):
            raise Exit(1, [BAD_ARGUMENT.format(message=shown(item)), USAGE])
        options[item] = rest.pop(0) if takes else True
    at = None
    if "--at" in options:
        at = parse_time(options["--at"])
        if at is None:
            raise Exit(1, [BAD_ARGUMENT.format(message="--at isn't YYYY-MM-DDTHH:MM:SSZ"), USAGE])
    return types.SimpleNamespace(train=options.get("--train"), at=at, operator="--operator" in options,
                                 as_json="--json" in options)


def bad_config(message):
    return Exit(1, [BAD_CONFIG.format(message=message)])


def read_project():
    try:
        with open(project_file(), "rb") as f:
            data = f.read(READ_LIMIT + 1)
        if len(data) > READ_LIMIT:
            raise ValueError("it is over 1 MiB")
        value = json.loads(data.decode("utf-8"))
    except (OSError, ValueError, RecursionError) as error:
        raise bad_config("can't read project.json: %s" % shown(error))
    if not isinstance(value, dict):
        raise bad_config("project.json isn't a JSON object")
    return effective_project(value)


def section(parent, key, where):
    value = parent.get(key) if isinstance(parent, dict) else None
    if not isinstance(value, dict):
        raise bad_config("%s isn't an object" % where)
    return value


def text_of(parent, key, where):
    value = parent.get(key)
    if not (isinstance(value, str) and value.strip()):
        raise bad_config("%s isn't a non-empty text" % where)
    return value


def promotions_of(value):
    if not (isinstance(value, list) and value and all(isinstance(item, str) and CLOCK.fullmatch(item)
                                                      for item in value)):
        raise bad_config("train.promotions isn't a list of HH:MM texts")
    if value != sorted(set(value)):
        raise bad_config("train.promotions isn't sorted and distinct")
    return value


def zone_of(value):
    try:
        if not (isinstance(value, str) and value):
            raise ValueError(value)
        return zoneinfo.ZoneInfo(value)
    except (ValueError, OSError, zoneinfo.ZoneInfoNotFoundError):
        raise bad_config("train.timeZone isn't a known time zone")


def generated_of(value):
    where = "train.generatedFiles"
    if not isinstance(value, list):
        raise bad_config("%s isn't a list" % where)
    for entry in value:
        resolvers = [key for key in ("command", "keepBothRows") if isinstance(entry, dict) and key in entry]
        if not (isinstance(entry, dict) and isinstance(entry.get("path"), str) and entry["path"] and
                len(resolvers) == 1 and set(entry) == {"path", resolvers[0]}):
            raise bad_config("%s holds an entry that isn't a path with one of command or keepBothRows" % where)
        resolver = entry[resolvers[0]]
        listing = isinstance(resolver, list) and resolver and all(isinstance(part, str) and part for part in resolver)
        if not (listing if resolvers[0] == "command" else isinstance(resolver, str) and resolver):
            raise bad_config("%s's %s of %s is the wrong shape" % (where, resolvers[0], shown(entry["path"])))
    return value


def ready_status(tracker, reviewer):
    for status in tracker.get("statuses") if isinstance(tracker.get("statuses"), list) else []:
        if isinstance(status, dict) and isinstance(status.get("setBy"), list) and reviewer in status["setBy"] and \
                isinstance(status.get("name"), str):
            return status["name"]
    raise bad_config("no tracker status is set by codex.reviewer")


def read_config(project):
    """The values the run needs, or Exit(0) when a key of this task is missing, or exit 1."""
    train = project.get("train", {})
    if not isinstance(train, dict):
        raise bad_config("train isn't an object")
    deny_exemptions = train.get("allowDeliveryExemptions") is False
    if deny_exemptions and ("exemptionCheck" in train or "exemptionVerifier" in train):
        raise bad_config("a project denying delivery exemptions cannot configure an exemption verifier")
    for key in KEYS:
        if key == "exemptionCheck" and deny_exemptions:
            continue
        if key not in train:
            raise Exit(0, [OFF.format(key=key)])
    repository = section(project, "repository", "repository")
    tracker = section(project, "tracker", "tracker")
    codex = section(project, "codex", "codex")
    slug = text_of(repository, "slug", "repository.slug")
    number = tracker.get("number")
    if not SLUG.fullmatch(slug) or isinstance(number, bool) or not isinstance(number, int):
        raise bad_config("repository.slug or tracker.number is the wrong shape")
    ready = ready_status(tracker, text_of(codex, "reviewer", "codex.reviewer"))
    return types.SimpleNamespace(
        slug=slug, default=text_of(repository, "defaultBranch", "repository.defaultBranch"),
        owner=text_of(tracker, "owner", "tracker.owner"), number=number,
        field=text_of(tracker, "statusField", "tracker.statusField"),
        ready=ready, marker=re.compile(MARKER_START + re.escape(ready) + MARKER_END),
        prefix=text_of(train, "branchPrefix", "train.branchPrefix"), promotions=promotions_of(train["promotions"]),
        zone=zone_of(train["timeZone"]), generated=generated_of(train["generatedFiles"]),
        exemption_path=None if deny_exemptions else text_of(train, "exemptionCheck", "train.exemptionCheck"))


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def exemption_module(config):
    if config.exemption_path is None:
        return None
    try:
        selected = shared_argument(config.exemption_path)
    except ValueError as error:
        raise bad_config(str(error)) from error
    path = os.path.join(os.path.dirname(os.path.dirname(project_file())), selected)
    if not os.path.isfile(path):
        raise bad_config("train.exemptionCheck %s isn't a file" % shown(config.exemption_path))
    try:
        module = load_module("train_assemble_exemptions", path)
    except Exception as error:  # the module's own import or syntax failure: no traceback
        raise Exit(3, [FAILED.format(message="can't load train.exemptionCheck: " + first_line(error))])
    if not (callable(getattr(module, "parse_exemption", None)) and hasattr(module, "ENTRY")):
        raise bad_config("train.exemptionCheck %s has no parse_exemption and ENTRY" % shown(config.exemption_path))
    return module


# ---- the train's name ----

def train_name(now, config):
    """<prefix><YYYY-MM-DD>-<HHMM> of the first promotion strictly after `now` (UTC), in the configured zone."""
    local = now.astimezone(config.zone)
    for day in (0, 1):
        date = local.date() + datetime.timedelta(days=day)
        for clock in config.promotions:
            moment = datetime.datetime.combine(date, datetime.time(int(clock[:2]), int(clock[3:])),
                                               tzinfo=config.zone)
            if moment.astimezone(datetime.timezone.utc) > now:
                return "%s%s-%s%s" % (config.prefix, date.isoformat(), clock[:2], clock[3:])
    raise bad_config("train.promotions names no time")


def chosen_name(args, config, now, record_module):
    if args.train is None:
        return train_name(now, config)
    if not (args.train.startswith(config.prefix) and record_module.BRANCH_NAME.fullmatch(args.train)):
        raise Exit(1, [BAD_ARGUMENT.format(message="--train isn't a branch name under %s" % shown(config.prefix)),
                       USAGE])
    return args.train


# ---- the read ----

def state_path(train):
    return os.path.join(tempfile.gettempdir(), "process", "train-assemble", "state-%s.json" % train.replace("/", "-"))


def save_state(train, now):
    """The rate-limit state: the train's name and the clock. A rerun reads every page again, so it holds no pages."""
    path = state_path(train)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    save(path, json.dumps({"train": train, "at": stamp(now)}))
    return path


def graphql(support, config, train, cursor):
    arguments_ = ["api", "graphql", "-f", "query=" + QUERY, "-f", "owner=" + config.slug.split("/")[0],
                  "-f", "name=" + config.slug.split("/")[1],
                  "-f", "search=repo:%s is:pr is:open draft:false base:%s sort:created-asc" % (config.slug,
                                                                                               config.default),
                  "-f", "field=" + config.field, "-f", "train=" + train]
    if cursor:
        arguments_ += ["-f", "cursor=" + cursor]
    return support.gh(*arguments_)


def gh_failure(failure, folder_path):
    message = str(failure)
    save(os.path.join(folder_path, "gh-error.txt"), message)
    return Exit(3, [FAILED_LOG.format(message=first_line(message), path=os.path.join(folder_path, "gh-error.txt"))])


def read_pages(support, config, train, now, run_id):
    """The pages' replies, in order: one gh call per page, from the first."""
    pages, cursor = [], None
    while len(pages) < MAX_PAGES:
        try:
            reply = graphql(support.set_status, config, train, cursor)
        except support.set_status.Failure as failure:
            if isinstance(failure, support.set_status.RateLimited) or support.record.RATE_LIMIT.search(str(failure)):
                raise Exit(75, [RATE.format(path=save_state(train, now))])
            raise gh_failure(failure, run_folder(run_id))
        pages.append(reply)
        cursor = next_cursor(reply)
        if cursor is None:
            if os.path.exists(state_path(train)):
                os.remove(state_path(train))
            return pages
    raise Exit(3, [FAILED.format(message="the read has more than %d pages" % MAX_PAGES)])


def wrong_shape():
    return Exit(3, [FAILED.format(message="gh api graphql returned output of the wrong shape")])


def next_cursor(reply):
    try:
        info = reply["data"]["prs"]["pageInfo"]
        if not isinstance(info["hasNextPage"], bool):
            raise TypeError("hasNextPage")
        if not info["hasNextPage"]:
            return None
        if not (isinstance(info["endCursor"], str) and info["endCursor"]):
            raise TypeError("endCursor")
        return info["endCursor"]
    except (KeyError, TypeError):
        raise wrong_shape()


def nodes(value):
    if not (isinstance(value, dict) and isinstance(value.get("nodes"), list)):
        raise TypeError("nodes")
    return value["nodes"]


def issue_of(raw):
    items = []
    for item in nodes(raw["projectItems"]):
        if not isinstance(item.get("project"), dict):
            continue
        owner = item["project"].get("owner") or {}
        value = item.get("fieldValueByName") or {}
        items.append({"project": item["project"]["number"], "owner": owner.get("login"), "status": value.get("name"),
                      "updated": value.get("updatedAt")})
    return {"number": raw["number"], "comments": [comment["body"] or "" for comment in nodes(raw["comments"])],
            "items": items}


def pr_of(raw):
    commits = nodes(raw["commits"])
    if not (isinstance(raw["number"], int) and isinstance(raw["isDraft"], bool) and HEX40.fullmatch(raw["headRefOid"])
            and all(isinstance(raw[key], str) for key in ("state", "createdAt", "baseRefName", "headRefName"))):
        raise TypeError("pull request")
    return {"number": raw["number"], "state": raw["state"], "created": raw["createdAt"], "draft": raw["isDraft"],
            "base": raw["baseRefName"], "branch": raw["headRefName"], "head": raw["headRefOid"],
            "committed": commits[-1]["commit"]["committedDate"] if commits else None,
            "comments": [{"url": comment["url"], "body": comment["body"] or "",
                          "login": (comment["author"] or {}).get("login") or "ghost"}
                         for comment in nodes(raw["comments"])],
            "issues": [issue_of(issue) for issue in nodes(raw["closingIssuesReferences"])]}


def read_all(pages):
    """(the normalized PRs of every page, the train's open PR or None)."""
    try:
        prs = [pr_of(raw) for reply in pages for raw in nodes(reply["data"]["prs"])]
        found = nodes(pages[-1]["data"]["train"]["pullRequests"])  # the last page was fetched in this run
        train = found[0] if found else None
        if train is not None:
            train = {"number": train["number"], "draft": train["isDraft"], "body": train["body"] or "",
                     "head": train["headRefOid"]}
            if not (isinstance(train["number"], int) and isinstance(train["draft"], bool) and
                    isinstance(train["body"], str)):
                raise TypeError("train")
    except (KeyError, TypeError, IndexError, AttributeError):
        raise wrong_shape()
    return prs, train


# ---- which PRs ----

def ready_issue(pr, config):
    """(the closing issue, its project item) whose Status is the Ready status on the configured project, or None."""
    for issue in pr["issues"]:
        for item in issue["items"]:
            if item["project"] == config.number and item["owner"] == config.owner and item["status"] == config.ready:
                return issue, item
    return None


def head_status(pr, issue, item, pattern):
    """(unchanged since Ready, the Ready head's first 12 characters or `inferred`, inferred); `pattern` finds the
    review-verdict marker of the configured Ready status."""
    marker = None
    for body in issue["comments"]:
        for found in pattern.finditer(body):
            marker = found.group(1)
    if marker:
        return marker == pr["head"], marker[:12], False
    committed, updated = parse_time(pr["committed"]), parse_time(item["updated"])
    return bool(committed and updated and committed < updated), "inferred", True


def select(prs, config):
    """(the candidates, the moved ones), each in createdAt order."""
    candidates, moved = [], []
    for pr in sorted(prs, key=lambda item: (item["created"], item["number"])):
        found = ready_issue(pr, config)
        if pr["state"] != "OPEN" or pr["draft"] or pr["base"] != config.default or found is None:
            continue
        unchanged, ready, inferred = head_status(pr, found[0], found[1], config.marker)
        pr = dict(pr, issue=found[0]["number"], inferred=inferred, ready=ready)
        (candidates if unchanged else moved).append(pr)
    return candidates, moved


# ---- the clone ----

class Clone:
    """A fresh clone under the run folder and every git command in it, logged to git.log."""

    def __init__(self, folder):
        self.folder, self.path, self.log = folder, os.path.join(folder, "clone"), os.path.join(folder, "git.log")
        self.env = dict(os.environ, GIT_TERMINAL_PROMPT="0", LC_ALL="C")

    def run(self, *args, check=True, cwd=None):
        done = subprocess.run(["git", *args], cwd=cwd or self.path, env=self.env, capture_output=True, text=True,
                              errors="replace")
        with open(self.log, "a", encoding="utf-8") as f:
            f.write("$ git %s\n%s%s[exit %d]\n" % (" ".join(args), done.stdout, done.stderr, done.returncode))
        if check and done.returncode != 0:
            raise Exit(3, [FAILED_LOG.format(message=first_line(done.stderr or done.stdout or "git failed"),
                                             path=self.log)])
        return done

    def out(self, *args):
        return self.run(*args).stdout.strip()

    def raw(self, *args):
        """The stdout unchanged: a NUL-delimited (-z) listing holds file names, whose spaces count."""
        return self.run(*args).stdout

    def create(self, default):
        root = os.path.dirname(os.path.dirname(project_file()))
        done = subprocess.run(["git", "-C", root, "remote", "get-url", "origin"], capture_output=True, text=True,
                              env=self.env)
        if done.returncode != 0 or not done.stdout.strip():
            raise Exit(3, [FAILED.format(message="the repository has no origin remote")])
        self.run("clone", "--quiet", "--no-tags", "--single-branch", "--branch", default, done.stdout.strip(),
                 self.path, cwd=self.folder)
        if self.run("config", "user.email", check=False).returncode != 0:
            self.run("config", "user.email", "train-assemble@localhost")
            self.run("config", "user.name", "train-assemble")

    def fetch(self, default, train, numbers):
        refs = ["+refs/heads/%s:refs/remotes/origin/%s" % (default, default)]
        refs += ["+refs/pull/%d/head:refs/remotes/pr/%d" % (number, number) for number in numbers]
        self.run("fetch", "--quiet", "--no-tags", "origin", *refs)
        done = self.run("fetch", "--quiet", "--no-tags", "origin", "+refs/heads/%s:refs/remotes/origin/%s" % (
            train, train), check=False)
        if done.returncode != 0 and "couldn't find remote ref" not in done.stderr:
            raise Exit(3, [FAILED_LOG.format(message=first_line(done.stderr), path=self.log)])
        return done.returncode == 0

    def has(self, revision):
        return self.run("cat-file", "-e", revision + "^{commit}", check=False).returncode == 0

    def conflicted(self):
        return sorted(path for path in self.raw("diff", "--name-only", "--diff-filter=U", "-z").split("\0") if path)


# ---- exemptions ----

def own_commits(clone, pr, default):
    return clone.out("rev-list", pr["head"], "^origin/" + default).split()


def exemption_failure(comment, parsed, owner, entry_pattern, own):
    """The text of how an exemption comment fails the delivery check's rules, or None."""
    entries, missing = parsed
    if owner is None:
        return "%s names no productOwnerLogin on the default branch" % comment["url"]
    if comment["login"] != owner:
        return "%s is not posted by %s" % (comment["url"], owner)
    if missing:
        return "%s has no %s" % (comment["url"], missing[0])
    for entry in entries:
        found = entry_pattern.fullmatch(entry)
        if not found:
            return "%s has a malformed entry" % comment["url"]
        commits = [oid for oid in own if oid[:8] == found.group(1)]
        if len(commits) != 1:
            return "%s entry names %s commit of the PR" % (comment["url"], "no" if not commits else "an ambiguous")
    return None


def exemption_of(pr, exemptions, owner, own):
    """(the newest accepted comment's URL or None, the first failure's text or None)."""
    url = None
    for comment in pr["comments"]:
        parsed = exemptions.parse_exemption(comment["body"])
        if parsed is None:
            continue
        failure = exemption_failure(comment, parsed, owner, exemptions.ENTRY, own)
        if failure:
            return None, failure
        url = comment["url"]
    return url, None


# ---- resolvers ----

def has_marker(text):
    return any(line.startswith(("<<<<<<< ", ">>>>>>> ")) for line in text.splitlines())


def is_row(line, header):
    stripped = line.rstrip("\r\n")
    return stripped.startswith("|") and stripped != header and not SEPARATOR.fullmatch(stripped.strip())


def hunk_end(lines, start, ending):
    """The index of the first line from `start` that is `ending`, or None when a marker of another hunk comes first."""
    for index in range(start, len(lines)):
        line = lines[index].rstrip("\r\n")
        if ending(line):
            return index
        if line.startswith(("<<<<<<< ", ">>>>>>> ", "||||||| ")) or line == "=======":
            return None
    return None


def resolve_hunks(text, choose):
    """(`text` with each conflict hunk replaced by `choose(first, close, ours, theirs)`, the number of hunks), or None
    when a hunk is malformed or `choose` refuses it with None. `first` and `close` are the line numbers of the hunk's
    first and last marker lines, `ours` and `theirs` its two sides' lines."""
    lines = text.splitlines(keepends=True)
    result, index, hunks = [], 0, 0
    while index < len(lines):
        if not lines[index].startswith("<<<<<<< "):
            result.append(lines[index])
            index += 1
            continue
        middle = hunk_end(lines, index + 1, lambda line: line == "=======")
        close = None if middle is None else hunk_end(lines, middle + 1, lambda line: line.startswith(">>>>>>> "))
        chosen = None if close is None else choose(index, close, lines[index + 1:middle], lines[middle + 1:close])
        if chosen is None:
            return None
        result += chosen
        index, hunks = close + 1, hunks + 1
    return "".join(result), hunks


def keep_both_rows(text, heading):
    """`text` with each conflict hunk replaced by ours' rows then theirs' new rows, or None when a hunk lies outside
    the section `heading` starts, holds a line that isn't a table row, or there is no hunk."""
    lines = text.splitlines(keepends=True)
    start = next((index for index, line in enumerate(lines) if line.rstrip("\r\n") == heading), None)
    if start is None:
        return None
    end = next((index for index in range(start + 1, len(lines)) if lines[index].startswith("## ")), len(lines))
    header = next((line.rstrip("\r\n") for line in lines[start + 1:end] if line.startswith("|")), None)

    def both(first, close, ours, theirs):
        if not (start < first and close < end and all(is_row(line, header) for line in ours + theirs)):
            return None
        present = {line.rstrip("\r\n") for line in ours}
        return ours + [line for line in theirs if line.rstrip("\r\n") not in present]
    done = resolve_hunks(text, both)
    return done[0] if done and done[1] else None


def ours_table_lines(text):
    """`text` with each conflict hunk whose two sides are only table lines (starting with `|`) replaced by its ours
    side, or None when a hunk holds any other line. A text with no hunk is returned as it is."""
    def ours_side(first, close, ours, theirs):
        return ours if all(line.startswith("|") for line in ours + theirs) else None
    done = resolve_hunks(text, ours_side)
    return done[0] if done else None


# ---- the assembly ----

class Assembly:
    """One run: the clone, the lines it prints and the record it builds."""

    def __init__(self, config, support, exemptions, now, run_id, train):
        self.config, self.support, self.exemptions = config, support, exemptions
        self.now, self.run_id, self.train = now, run_id, train
        self.lines, self.dropped, self.included, self.resolutions = [], [], [], []
        self.touches, self.new, self.clone, self.heads = {}, 0, None, {}

    def say(self, template, **values):
        self.lines.append(template.format(**values))

    def drop(self, pr, reason, files=(), against=None):
        self.dropped.append({"pr": pr["number"], "head": pr["head"], "reason": reason, "files": list(files),
                             "against_pr": against, "run": self.run_id, "at": stamp(self.now)})

    def screen(self, candidates):
        """The candidates whose exemption comments pass the delivery rules; the rest are dropped."""
        if self.exemptions is None:
            passed = []
            for pr in candidates:
                claimed = any(re.fullmatch(r"#{1,6}[ \t]+Product-owner delivery exemption[ \t]*",
                                           next((line for line in comment["body"].splitlines() if line.strip()), ""))
                              for comment in pr["comments"])
                if claimed:
                    self.drop(pr, "exemption")
                    self.say(DROP_EXEMPTION, pr=pr["number"], head=pr["head"][:12],
                             failure="project does not grant delivery exemptions")
                else:
                    passed.append(dict(pr, exemption=None))
            return passed
        owner = None
        if any(self.exemptions.parse_exemption(comment["body"]) is not None for pr in candidates
               for comment in pr["comments"]):
            owner = self.owner_login()
        passed = []
        for pr in candidates:
            url, failure = None, None
            if any(self.exemptions.parse_exemption(comment["body"]) is not None for comment in pr["comments"]):
                url, failure = exemption_of(pr, self.exemptions, owner,
                                            own_commits(self.clone, pr, self.config.default))
            if failure:
                self.drop(pr, "exemption")
                self.say(DROP_EXEMPTION, pr=pr["number"], head=pr["head"][:12], failure=shown(failure))
                continue
            if url:
                self.say(EXEMPTION, pr=pr["number"], url=url)
            passed.append(dict(pr, exemption=url))
        return passed

    def owner_login(self):
        text = self.clone.out("show", "origin/%s:.process/project.json" % self.config.default)
        try:
            return self.support.set_status.product_owner_login(json.loads(text))
        except (ValueError, self.support.set_status.Failure) as error:
            raise Exit(3, [FAILED.format(message="the default branch's project.json: " + first_line(error))])

    def touched(self, entry):
        """The paths an included PR's head changes since its merge base with the default branch, from git, so every
        path counts however many the PR changes."""
        if entry["pr"] not in self.touches:
            listing = self.clone.raw("diff", "--name-only", "-z",
                                     "refs/remotes/origin/%s...%s" % (self.config.default, entry["head"]))
            self.touches[entry["pr"]] = {path for path in listing.split("\0") if path}
        return self.touches[entry["pr"]]

    def against(self, files):
        for entry in reversed(self.included):
            if self.touched(entry) & set(files):
                return entry["pr"]
        return None

    def merge(self, pr, previous):
        """Merge the PR's head; record it, or drop it for a real conflict."""
        clone = self.clone
        done = clone.run("-c", "merge.conflictStyle=merge", "merge", "--no-edit", pr["head"], check=False)
        resolutions = []
        if done.returncode != 0:
            files = clone.conflicted()
            if not files:
                raise Exit(3, [FAILED_LOG.format(message=first_line(done.stderr or done.stdout), path=clone.log)])
            resolutions = self.resolve(pr, files)
            if resolutions is None:
                clone.run("merge", "--abort")
                self.drop(pr, "conflict", files, self.against(files))
                self.say(DROP_CONFLICT, pr=pr["number"], head=pr["head"][:12], files=shown(", ".join(files)),
                         against="none" if self.dropped[-1]["against_pr"] is None else "#%d" %
                         self.dropped[-1]["against_pr"])
                return
        entry = {"pr": pr["number"], "head": pr["head"], "issue": pr["issue"], "added_at": stamp(self.now),
                 "added_by_run": self.run_id, "exemption": pr["exemption"], "resolutions": resolutions}
        if previous is not None and previous["head"] == pr["head"]:
            entry.update(added_at=previous["added_at"], added_by_run=previous["added_by_run"])
            self.say(KEPT, pr=pr["number"], head=pr["head"][:12])
        else:
            self.new += 1
            self.say(INCLUDED_INFERRED if pr["inferred"] else INCLUDED, pr=pr["number"], head=pr["head"][:12],
                     issue=pr["issue"])
        for text in resolutions:
            path, resolver = text.split(": ", 1)
            self.say(RESOLVED, pr=pr["number"], path=shown(path), resolver=shown(resolver))
            self.resolutions.append("#%d %s" % (pr["number"], text))
        self.included.append(entry)

    def resolve(self, pr, files):
        """The resolution texts when every conflicted path is generated text and each resolver succeeds, else None."""
        matched = {path: [entry for entry in self.config.generated if fnmatch.fnmatchcase(path, entry["path"])]
                   for path in files}
        if not all(matched.values()):
            return None
        texts = []
        for path in files:
            for entry in matched[path]:
                if "keepBothRows" in entry:
                    if not self.keep_rows(path, entry["keepBothRows"]):
                        return None
                    texts.append("%s: keepBothRows" % path)
        for path in files:
            if any("command" in entry for entry in matched[path]) and not self.keep_ours_table_lines(path):
                return None
        for entry in self.config.generated:
            paths = [path for path in files if entry in matched[path]]
            if "command" in entry and paths:
                if not self.command(pr, entry["command"]):
                    return None
                texts += ["%s: command %s" % (path, shlex.join(entry["command"])) for path in paths]
        if any(has_marker(self.read(path)) for path in files):
            return None
        self.clone.run("add", "-A", "--", *files)
        self.clone.run("commit", "--quiet", "--no-edit")
        return texts

    def read(self, path):
        with open(os.path.join(self.clone.path, path), encoding="utf-8", errors="replace", newline="") as f:
            return f.read()

    def keep_ours_table_lines(self, path):
        """Replace each table-lines-only conflict hunk of `path` by its ours side before a command regenerates it;
        False when the file holds any other hunk, which is a real conflict."""
        try:
            text = ours_table_lines(self.read(path))
        except OSError:
            return True  # nothing to read (a deleted file): the command decides
        if text is None:
            return False
        save(os.path.join(self.clone.path, path), text)
        return True

    def keep_rows(self, path, heading):
        try:
            merged = keep_both_rows(self.read(path), heading)
        except OSError:
            return False
        if merged is None:
            return False
        save(os.path.join(self.clone.path, path), merged)
        return True

    def command(self, pr, argv):
        log = os.path.join(self.clone.folder, "resolver-%d.log" % pr["number"])
        try:
            with open(log, "ab") as f:
                done = subprocess.run(argv, cwd=self.clone.path, stdin=subprocess.DEVNULL, stdout=f,
                                      stderr=subprocess.STDOUT, timeout=600)
        except subprocess.TimeoutExpired:
            return False
        except OSError as error:
            raise Exit(3, [FAILED_LOG.format(message="can't run %s: %s" % (shown(argv[0]), first_line(error)),
                                             path=log)])
        return done.returncode == 0


# ---- the plan: load or rebuild ----

def record_of(record_module, train_pr, train):
    """(the valid record for this train or None, why it isn't usable or None)."""
    if train_pr is None:
        return None, "no train PR"
    found = list(record_module.RECORD_BLOCK.finditer(train_pr["body"]))
    if len(found) != 1:
        return None, "no record in #%d" % train_pr["number"] if not found else \
            "#%d holds %d records" % (train_pr["number"], len(found))
    try:
        record = record_module.parse(found[0].group(1))
    except ValueError:
        return None, "the record in #%d isn't JSON" % train_pr["number"]
    problems = record_module.problems(record)
    if problems:
        return None, "the record in #%d fails the checker: %s" % (train_pr["number"], shown(problems[0]))
    if record["train"] != train:
        return None, "the record in #%d is for another train" % train_pr["number"]
    return record, None


def rebuild_reason(record, candidates, base, branch_head, heads):
    """(the reason the branch can't be reused or None, whether an included PR's head changed). `heads` maps every PR
    the read returned, picked or not, to its head: a head that moved without a new Ready verdict is a changed head
    although the PR is no longer picked."""
    by_number = {pr["number"]: pr for pr in candidates}
    changed = [item for item in record["included"] if heads.get(item["pr"], item["head"]) != item["head"]]
    gone = [item for item in record["included"] if item["pr"] not in by_number]
    if changed:
        return "head of #%d changed" % changed[0]["pr"], True
    if record["base"] != base:
        return "base moved from %s to %s" % (record["base"][:12], base[:12]), False
    if branch_head is None:
        return "train branch is missing", False
    if branch_head != record["head"]:
        return "train branch isn't at the record's head", False
    if gone:
        return "#%d is no longer a candidate" % gone[0]["pr"], False
    return None, False


def merge_order(record, candidates, changed):
    """The candidates in merge order for a rebuild."""
    if changed or record is None:
        return list(candidates)
    by_number = {pr["number"]: pr for pr in candidates}
    first = [by_number[item["pr"]] for item in record["included"]
             if item["pr"] in by_number and by_number[item["pr"]]["head"] == item["head"]]
    return first + [pr for pr in candidates if pr not in first]


def assemble(assembly, candidates, train_pr):
    """Load or rebuild the train branch and merge; the old record's included entries by PR, the old record, reuse."""
    clone, config, record_module = assembly.clone, assembly.config, assembly.support.record
    train = assembly.train
    base = clone.out("rev-parse", "refs/remotes/origin/" + config.default)
    branch_head = clone.out("rev-parse", "refs/remotes/origin/" + train) if clone.has("refs/remotes/origin/" + train) \
        else None
    record, why = record_of(record_module, train_pr, train)
    previous = {item["pr"]: item for item in record["included"]} if record else {}
    reuse = False
    if record is None:
        order = list(candidates)
        assembly.say(NEW if train_pr is None else REBUILD, train=train, base=base[:12], reason=why)
    else:
        reason, changed = rebuild_reason(record, candidates, base, branch_head, assembly.heads)
        reuse = reason is None
        order = [pr for pr in candidates if pr["number"] not in previous] if reuse else \
            merge_order(record, candidates, changed)
        if reuse:
            assembly.say(REUSE, train=train, base=base[:12], count=len(record["included"]))
        else:
            assembly.say(REBUILD, train=train, reason=reason)
    start = record["head"] if reuse else "refs/remotes/origin/" + config.default
    clone.run("checkout", "--quiet", "-B", train, start)
    still = {pr["number"] for pr in candidates}
    if reuse:
        current = {pr["number"]: pr for pr in candidates}
        assembly.included = [dict(item, exemption=current[item["pr"]]["exemption"]) for item in record["included"]]
    elif record:
        for item in record["included"]:
            if item["pr"] not in still:
                assembly.say(LEFT, pr=item["pr"])
    for pr in order:
        assembly.merge(pr, None if reuse else previous.get(pr["number"]))
    return base, record, reuse


def final_record(assembly, base, record, reuse):
    return {"train": assembly.train, "base": base, "head": assembly.clone.out("rev-parse", "HEAD"),
            "included": assembly.included, "dropped": assembly.dropped,
            "runs": record["runs"] if record else [], "matrix": record["matrix"] if reuse else None}


# ---- the product ----

def reasons_text(dropped):
    counts = {}
    for item in dropped:
        counts[item["reason"]] = counts.get(item["reason"], 0) + 1
    return ", ".join("%s %d" % pair for pair in sorted(counts.items())) or "none"


def product(assembly, record, moved, record_path, folder, as_json):
    """The lines to print and the JSON detail; the detail is saved to detail.json either way."""
    detail = {"train": record["train"], "base": record["base"], "head": record["head"],
              "included": record["included"], "dropped": record["dropped"], "moved": moved,
              "resolutions": assembly.resolutions, "record": record_path, "folder": folder}
    items = list(assembly.lines)
    save(os.path.join(folder, "detail.json"), json.dumps(dict(detail, lines=items), indent=2) + "\n")
    summary = SUMMARY.format(train=record["train"], base=record["base"][:12], head=record["head"][:12],
                             new=assembly.new, kept=len(record["included"]) - assembly.new, dropped=len(record["dropped"]),
                             reasons=reasons_text(record["dropped"]), moved=len(moved),
                             resolutions=len(assembly.resolutions), record=shlex.quote(record_path),
                             folder=shlex.quote(folder))
    if len(items) > MAX_LINES - 1:
        items = items[:MAX_LINES - 2] + [MORE.format(count=len(items) - (MAX_LINES - 2),
                                                     path=shlex.quote(os.path.join(folder, "detail.json")))]
    if as_json:
        return [json.dumps(detail, separators=(",", ":"))]
    return items + [summary]


def moved_lines(moved):
    return [MOVED_FETCHED.format(pr=pr["number"], head=pr["head"][:12], read=pr["read"][:12]) if "read" in pr else
            MOVED.format(pr=pr["number"], head=pr["head"][:12], ready=pr["ready"]) for pr in moved]


def fetched_heads(assembly, candidates):
    """(the candidates whose head is what refs/pull/<n>/head holds after the fetch, the others as moved PRs with the
    fetched head as `head` and the head read as `read`); each fetched head becomes the PR's head snapshot."""
    kept, moved = [], []
    for pr in candidates:
        fetched = assembly.clone.out("rev-parse", "refs/remotes/pr/%d" % pr["number"])
        if fetched == pr["head"]:
            kept.append(pr)
            continue
        assembly.heads[pr["number"]] = fetched
        moved.append(dict(pr, head=fetched, read=pr["head"]))
    return kept, moved


class Support:
    """The modules loaded after the opt-in check: set_status and train-record."""

    def __init__(self):
        import gh_process
        self.set_status = gh_process
        self.record = load_module("train_assemble_record", os.path.join(SCRIPTS, "train-record.py"))


def run(args, config, *, captured_pages=None):
    now = args.at or datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
    support = Support()
    train = chosen_name(args, config, now, support.record)
    run_id = "%s-%d" % (datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ"), os.getpid())
    pages = read_pages(support, config, train, now, run_id) if captured_pages is None else captured_pages
    prs, train_pr = read_all(pages)
    if train_pr is not None and not train_pr["draft"] and not args.operator:
        raise Exit(2, [UNDER_TEST.format(train=train, pr=train_pr["number"])])
    folder = run_folder(run_id)
    save(os.path.join(folder, "read.json"), json.dumps(pages, indent=2) + "\n")
    candidates, moved = select(prs, config)
    exemptions = exemption_module(config)
    assembly = Assembly(config, support, exemptions, now, run_id, train)
    assembly.heads = {pr["number"]: pr["head"] for pr in prs}
    assembly.clone = Clone(folder)
    assembly.clone.create(config.default)
    assembly.clone.fetch(config.default, train, [pr["number"] for pr in candidates])
    candidates, fetched = fetched_heads(assembly, candidates)
    moved += fetched
    assembly.lines += moved_lines(moved)
    candidates = assembly.screen(candidates)
    base, record, reuse = assemble(assembly, candidates, train_pr)
    final = final_record(assembly, base, record, reuse)
    found = support.record.problems(final)
    if found:
        raise Exit(3, [FAILED.format(message="the new record fails the checker: " + shown(found[0]))])
    record_path = save(os.path.join(folder, "record.json"), support.record.dump(support.record.arrange(final)) + "\n")
    moved_detail = [{"pr": pr["number"], "head": pr["head"], "ready": pr["ready"]} for pr in moved]
    say(product(assembly, final, moved_detail, record_path, folder, args.as_json))
    return 2 if final["dropped"] or moved else 0


def main(argv):
    install_interrupt()
    try:
        args = arguments(argv)
        config = read_config(read_project())
        return run(args, config)
    except Exit as stop:
        say(stop.lines)
        return stop.code
    except OSError as error:
        say([FAILED.format(message=first_line(error))])
        return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
