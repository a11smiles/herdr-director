"""List the items waiting for a review with their pull requests, last reviewed head and review mode, and claim or release
one review. Run through the extensionless wrapper `review-queue`, which is `exec python3 -I -B` on this file. This
docstring is the script's only definition.

Usage:
  review-queue [--first <pr>] [--json]
  review-queue --claim <pr> <head>
  review-queue --release <pr> <head>

<pr> is a positive integer; <head> is 40 lowercase hexadecimal digits; each option is given at most once, and --claim
and --release stand alone. Anything else prints the usage line on stderr and exits 1. Run it in a clone of the
repository: it changes nothing there but the remote-tracking ref of the default branch and the objects one fetch brings.

Inputs, all from ../project.json (read beside this file's real path; no project value is written in this script):
repository.slug, repository.defaultBranch, tracker.owner, tracker.number, tracker.statusField, tracker.statuses,
tracker.completion.status, review.queue.needsReviewStatus and review.queue.notReadyStatus (each of the last two must be
a name in tracker.statuses, else exit 1). tracker.owner is the user or organization that owns the board. With no repository, tracker or review.queue key (or either status key) the
script prints `review-queue: off: project.json has no <key>, so review-queue is off` and exits 0, before it reads its
arguments. A key that is present and of the wrong shape (a `review` that isn't an object, say), or a project.json
that can't be read, is exit 1. No pool
environment is used, and no field or option ID is looked up or kept: the listing filters by status name and reads the
Status by field name.

Listing (the list run). (1) The board is read through `repositoryOwner`, so it may belong to a user or an organization;
an owner gh can't resolve, or one with no project of that number, is exit 3 with the line `review-queue: no project
<number> owned by <owner>`. One GraphQL read of the project's items with the filter `"<tracker.statusField>":"<completion
status>"`, `first:100`; only when `hasNextPage` is true one more read of `first:50` after the cursor, and never a third,
whatever the pages hold. At most 150 items are read; the
summary says `left=<n>` for the rest. Items that aren't issues of repository.slug, and items whose Status is
review.queue.needsReviewStatus, are dropped. (2) One aliased GraphQL read of every listed issue (`i<issue>: issue`):
its last 100 comments and its open pull requests (number, createdAt, headRefOid, baseRefName, isDraft,
closingIssuesReferences, the last 100 comments and the first page of changed paths), each comment list with its
`pageInfo { hasPreviousPage startCursor }`; pull requests whose paths have
more pages are read in further aliased rounds (`p<pr>: pullRequest`), one gh call per round for all of them. The
closing references are read 10 at a time with their page info; an issue with more is read in further aliased rounds
(`r<issue>: issue`), one gh call per round for every issue that needs one, until none has a next page, and those pull
requests are then read like any other. A page without its page info (`hasNextPage` and `endCursor`) is exit 3, naming the
issue. An issue
with no open pull request, or more than one, is listed with its reason and no mode. For every other issue, its
comments and its pull request's comments are each a thread: a thread that has an earlier page and no marker (see (3))
among the comments read so far is read backward, 100 comments a page, in further aliased rounds (`ci<issue>: issue`,
`cp<pr>: pullRequest`, `comments(last: 100, before: <startCursor>)`), one gh call per round for all such threads,
until it shows a marker or has no earlier page. A comment list that comes back without `pageInfo` (a boolean
`hasPreviousPage`, and a `startCursor` when there is an earlier page) is exit 3, one line naming the issue or pull request. (3) The last review: the newest
comment, on the issue or its pull request, with a whole line `<!-- review-verdict head=<40 hex> verdict=<status> at=<ISO
time> -->` (a marker inside a longer line, or with another head length, doesn't count). Its list lines (`- `, `* ` or
`<n>. `) are the findings (only those under its `Findings:` heading, up to the next heading, when it has one), each keeping a `path:line` where one is given. Without a marker, the newest comment that holds
the word review.queue.notReadyStatus is the legacy verdict. (4) The mode, in this order: `first` (no marker; with a
legacy verdict also `legacy=<url>` and `note=read-legacy-verdict`), `unchanged` (the marked head is the head),
`merge-only` (`git rev-list --no-merges <marked>..<head> --not origin/<repository.defaultBranch>` is empty) and
`re-review` (anything else). A marked head or pull request head missing locally is fetched with one `git fetch origin`
for the whole run; still missing, or a fetch that fails, is exit 3. The detail file gives `delta` (`git diff <marked>
<head>`) for merge-only and re-review, and the `merges` to inspect.

Order: createdAt of the pull request, then its number; with --first <pr> that pull request first (if it isn't listed the
summary says `--first #<pr> not in queue`); items with a reason follow, by issue number.

Claims. `--claim <pr> <head>` creates $TMPDIR/<repository hash>/process/review-claims/<pr>-<head> with O_CREAT|O_EXCL, holding
`pid=<pid> at=<UTC time>`, the pid being the caller's (the parent of this process). A claim held by a live process exits
2; a claim whose pid is dead is taken over and reported as `took over claim from dead pid <pid>`; with three other live
claims it exits 2 with `three reviews active`. `--release <pr> <head>` removes the file (`no claim to release` when there
is none, exit 0). Both run under one lock (flock on review-claims/.lock), and a claim file whose pid can't be read
counts as live. A list item shows `claim=free`, `claim=held(<pid>)`, or `claim=held(?)` for a claim file with no
readable pid. Claims make no gh call.

Output. One line per item, at most 39, then one summary line:
  #<issue> PR #<n> <head 12> mode=<first|unchanged|merge-only|re-review> last=<sha 12|-> findings=<k> claim=<free|held(<pid>)> paths=<count>
  (the mode is written mode=first, mode=unchanged, mode=merge-only or mode=re-review)
then, only after paths=, ` legacy=<comment url>` and ` note=read-legacy-verdict`;
  #<issue> reason=no-open-pr    or    #<issue> reason=open-prs=<k>
  queue: <n> items, <k> need review, left=<m>[, folded=<f>][, --first #<pr> not in queue], detail <run folder>/queue.json
Items past the 39th are only in queue.json (`folded=<f>`). --json prints the whole document on one line instead of the
item lines (items with their findings, paths, delta and merges, and the summary). Every run writes queue.json, each gh
answer (gh-<n>.json) and git.log to $TMPDIR/<repository hash>/process/review-queue/<UTC time>-<pid>/; nothing prints a log, a diff or gh's
or git's own output.

gh use: every call is set_status.gh, the one call path of set-status.sh, as `gh api graphql`; the project listing
commands are never called. A list run makes at most 3 + Q + R + K gh calls: 2 listing reads, 1 batch read, Q = ceil(N / 10) - 1
rounds of reference pages, N being the most closing references (as counted with includeClosedPrs: false) of any listed
issue (Q = 0 when N <= 10), and R = ceil(F / 100) - 1 rounds of path pages, F being the most changed paths of any listed
pull request on any reference page (R = 0 when F <= 100), and
K = ceil(C / 100) - 1 rounds of older comments, C being the most comments on any one issue or pull request thread of a
listed issue with one open pull request (K = 0 when C <= 100). --claim and
--release make none. A rate limit (gh's text or the gate's refusal) saves every finished answer to
$TMPDIR/<repository hash>/process/review-queue/resume.json and exits 75; a rerun within 30 minutes reuses the saved answers of identical
calls and removes the file when it succeeds.

Exit codes:
  0    done and nothing needs a review (every item unchanged, or none); a claim made or released; or off
  1    bad arguments or project data
  2    done, and something needs an agent: an item that is first, merge-only, re-review or has a reason; or a claim
       refused (held by a live process, or three reviews active)
  3    a gh, git or command call failed, or returned output of the wrong shape, or the board isn't found; the run
       folder is kept and its path is on the stderr line (only an interrupt removes it)
  75   rate limited; the answers so far are saved, rerun to resume
  130  interrupted by SIGINT, SIGTERM or SIGHUP: one line, no traceback, this run's folder and claim file removed
"""
import os
import shutil
import signal
import sys

CREATED = []  # the paths this run made (its folder, a claim file); an interrupt removes them


def interrupt(number, frame):
    """The handler of SIGINT, SIGTERM and SIGHUP: remove what this run made, one line, exit 130 (a SystemExit, so a gh
    that subprocess.run waits for is killed first)."""
    for path in CREATED:
        shutil.rmtree(path, ignore_errors=True)
        try:
            os.remove(path)
        except OSError:
            pass  # best-effort cleanup: the path is a folder, or already gone
    print("review-queue: interrupted by %s" % signal.Signals(number).name, file=sys.stderr)
    raise SystemExit(130)


def install_interrupt():
    """Install interrupt before the imports below, so a signal in their time ends cleanly."""
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, interrupt)


install_interrupt()

import contextlib  # noqa: E402
import fcntl  # noqa: E402
import hashlib  # noqa: E402
import json  # noqa: E402
import re  # noqa: E402
import subprocess  # noqa: E402
import tempfile  # noqa: E402
import time  # noqa: E402

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, HERE)
from train_project import effective_project, project_file
USAGE = "usage: review-queue [--first <pr>] [--json] | --claim <pr> <head> | --release <pr> <head>"
PR_NUMBER = re.compile(r"[1-9][0-9]{0,8}")
FULL_SHA = re.compile(r"[0-9a-f]{40}")
MARKER = re.compile(r"<!-- review-verdict head=([0-9a-f]{40}) verdict=(.+?) at=(\S+) -->")
LIST_LINE = re.compile(r"^\s*(?:[-*]|\d+\.)\s+(.*\S)\s*$")
FINDINGS_HEADING = re.compile(r"(?i)^\s*(?:#{1,6}\s*)?\**findings\**:?\s*$")
ANY_HEADING = re.compile(r"^(?:#{1,6}\s+\S|\**[A-Za-z][A-Za-z ]*\**:)\s*$")
LOCATION = re.compile(r"[\w./()\[\]-]+:\d+")
CLAIM_NAME = re.compile(r"([1-9][0-9]{0,8})-([0-9a-f]{40})")
CLAIM_PID = re.compile(r"pid=(\d+)")
LOCK_NAME = ".lock"
FIRST_PAGE, NEXT_PAGE, CAP = 100, 50, 150
LINE_LIMIT = 40
MAX_CLAIMS = 3
RESUME_SECONDS = 30 * 60
SHORT = 12
MESSAGE_LIMIT = 300
UNRESOLVED = "Could not resolve to a"  # the start of GitHub's text for an owner or a project it can't find
NODES = "pageInfo { hasPreviousPage startCursor } nodes { url createdAt body }"
COMMENTS = "comments(last: 100) { " + NODES + " }"
OLDER = "%s: %s(number: %d) { comments(last: 100, before: %s) { " + NODES + " } }"
LISTING = ("query($owner: String!, $number: Int!, $field: String!, $filter: String!, $first: Int!, $after: String) { "
           "repositoryOwner(login: $owner) { ... on ProjectV2Owner { projectV2(number: $number) { items(first: $first, after: $after, "
           "query: $filter) { totalCount pageInfo { hasNextPage endCursor } nodes { content { __typename "
           "... on Issue { number repository { nameWithOwner } } } status: fieldValueByName(name: $field) { "
           "... on ProjectV2ItemFieldSingleSelectValue { name } } } } } } } }")
PR_FIELDS = ("number state createdAt headRefOid baseRefName isDraft closingIssuesReferences(first: 20) { nodes { number } } "
             "files(first: 100) { totalCount pageInfo { hasNextPage endCursor } nodes { path } } " + COMMENTS)
ISSUE = ("%s: issue(number: %d) { " + COMMENTS + " closedByPullRequestsReferences(first: 10, includeClosedPrs: false) "
         "{ pageInfo { hasNextPage endCursor } nodes { " + PR_FIELDS + " } } }")
REFS = ("%s: issue(number: %d) { closedByPullRequestsReferences(first: 10, after: %s, includeClosedPrs: false) "
        "{ pageInfo { hasNextPage endCursor } nodes { " + PR_FIELDS + " } } }")
PAGES = "%s: pullRequest(number: %d) { files(first: 100, after: %s) { pageInfo { hasNextPage endCursor } nodes { path } } }"
REPOSITORY = "query($owner: String!, $name: String!) { repository(owner: $owner, name: $name) { %s } }"


class Stop(Exception):
    """The run ends with `code` and one line `message` on stderr."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


class Limited(Exception):
    """gh said rate limited."""


def short(text):
    """The first line of `text`, cut to MESSAGE_LIMIT characters."""
    return (text.strip().splitlines() or [""])[0][:MESSAGE_LIMIT]


def parse_args(argv):
    """(action, pr, head, as_json): action is list, claim or release; anything that doesn't fit USAGE is Stop(1)."""
    rest, action, pr, head, as_json = list(argv), "list", None, None, False
    seen = set()
    while rest:
        word = rest.pop(0)
        if word in seen:
            raise Stop(1, USAGE)
        seen.add(word)
        if word == "--json":
            as_json = True
        elif word == "--first" and rest and PR_NUMBER.fullmatch(rest[0]):
            pr = int(rest.pop(0))
        elif word in ("--claim", "--release") and len(rest) >= 2 and PR_NUMBER.fullmatch(rest[0]) \
                and FULL_SHA.fullmatch(rest[1]):
            action, pr, head = word[2:], int(rest.pop(0)), rest.pop(0)
        else:
            raise Stop(1, USAGE)
    if action != "list" and len(seen) != 1:
        raise Stop(1, USAGE)
    return action, pr, head, as_json


def named(value, kind, key, what):
    """`value` when it is a non-empty `kind`; else Stop(1) naming `key`."""
    if not isinstance(value, kind) or isinstance(value, bool) or (kind in (str, list) and not value):
        raise Stop(1, "review-queue: %s must be %s" % (key, what))
    return value


def read_project():
    """The project values as a dict, or the name of the missing key (a string) when the capability is off."""
    try:
        config = project_file(HERE)
    except ValueError as error:
        raise Stop(1, str(error))
    try:
        with open(config, encoding="utf-8") as f:
            project = json.load(f)
    except (OSError, ValueError) as error:
        raise Stop(1, "review-queue: %s can't be read as JSON: %s" % (config, error))
    named(project, dict, config, "a JSON object")
    project = effective_project(project)
    for key in ("repository", "tracker"):
        if key not in project:
            return key
    if "review" not in project:
        return "review.queue"
    review = named(project["review"], dict, "review", "an object")
    if "queue" not in review:
        return "review.queue"
    queue = named(review["queue"], dict, "review.queue", "an object")
    for key in ("needsReviewStatus", "notReadyStatus"):
        if key not in queue:
            return "review.queue." + key
    repository = named(project["repository"], dict, "repository", "an object")
    tracker = named(project["tracker"], dict, "tracker", "an object")
    slug = named(repository.get("slug"), str, "repository.slug", "a non-empty string")
    owner, _, name = slug.partition("/")
    if not owner or not name:
        raise Stop(1, "review-queue: repository.slug must be owner/name")
    names = [named(status, dict, "tracker.statuses[]", "an object").get("name") for status in
             named(tracker.get("statuses"), list, "tracker.statuses", "a non-empty list")]
    values = {"owner": owner, "name": name, "slug": slug,
              "default": named(repository.get("defaultBranch"), str, "repository.defaultBranch", "a non-empty string"),
              "tracker": named(tracker.get("owner"), str, "tracker.owner", "a non-empty string"),
              "number": named(tracker.get("number"), int, "tracker.number", "a number"),
              "field": named(tracker.get("statusField"), str, "tracker.statusField", "a non-empty string"),
              "complete": named(named(tracker.get("completion"), dict, "tracker.completion", "an object").get("status"),
                                str, "tracker.completion.status", "a non-empty string")}
    for key in ("needsReviewStatus", "notReadyStatus"):
        values[key] = named(queue[key], str, "review.queue." + key, "a non-empty string")
        if values[key] not in names:
            raise Stop(1, "review-queue: review.queue.%s names no status of tracker.statuses" % key)
    return values


def base_folder(project):
    key = hashlib.sha256(project["slug"].casefold().encode("utf-8")).hexdigest()
    return os.path.join(os.environ.get("TMPDIR") or tempfile.gettempdir(), key, "process")


def now_utc():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def alive(pid):
    """Whether a process with this pid exists (a permission error means it does)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def claim_pid(path):
    """The pid a claim file holds, or None when it can't be read."""
    try:
        with open(path, encoding="utf-8") as f:
            found = CLAIM_PID.search(f.read())
    except OSError:
        return None
    return int(found.group(1)) if found else None


def live_claims(folder, skip=None):
    """The (name, pid) of every claim in `folder` held by a live process, but `skip`; a claim with no readable pid
    counts as live (pid None)."""
    if not os.path.isdir(folder):
        return []
    held = []
    for name in sorted(os.listdir(folder)):
        if CLAIM_NAME.fullmatch(name) and name != skip:
            pid = claim_pid(os.path.join(folder, name))
            if pid is None or alive(pid):
                held.append((name, pid))
    return held


@contextlib.contextmanager
def claims_lock(folder):
    """Hold the claims folder's lock (an flock on <folder>/.lock, released when the file closes or the run ends)."""
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, LOCK_NAME), "a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def create_claim(path):
    """Create the claim file exclusively, holding this caller's pid and the time; FileExistsError when it exists."""
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    CREATED.append(path)
    with os.fdopen(descriptor, "w", encoding="utf-8") as f:
        f.write("pid=%d at=%s\n" % (os.getppid(), now_utc()))
    CREATED.remove(path)


def claim(project, pr, head):
    """--claim: the exit code. Everything from the look at the file to the pid written runs under the folder's lock."""
    folder = os.path.join(base_folder(project), "review-claims")
    name = "%d-%s" % (pr, head)
    path = os.path.join(folder, name)
    with claims_lock(folder):
        if os.path.exists(path):
            pid = claim_pid(path)
            if pid is None or alive(pid):  # a file with no readable pid counts as live
                print("review-queue: claim for PR #%d %s is held%s" % (
                    pr, head[:SHORT], "" if pid is None else " by pid %d" % pid))
                return 2
            print("took over claim from dead pid %d" % pid)
            os.remove(path)
        if len(live_claims(folder, name)) >= MAX_CLAIMS:
            print("review-queue: three reviews active")
            return 2
        create_claim(path)
    print("review-queue: claimed PR #%d %s" % (pr, head[:SHORT]))
    return 0


def release(project, pr, head):
    """--release: the exit code, under the same lock as --claim."""
    folder = os.path.join(base_folder(project), "review-claims")
    with claims_lock(folder):
        try:
            os.remove(os.path.join(folder, "%d-%s" % (pr, head)))
        except FileNotFoundError:
            print("review-queue: no claim to release for PR #%d %s" % (pr, head[:SHORT]))
            return 0
    print("review-queue: released PR #%d %s" % (pr, head[:SHORT]))
    return 0


class Gh:
    """The run's gh calls: set_status.gh, a saved answer for an identical call, the run folder's copy of each answer."""

    def __init__(self, folder):
        self.folder, self.count, self.saved = folder, 0, {}
        self.resume = os.path.join(os.path.dirname(folder), "resume.json")
        try:
            import gh_process as set_status
        except Exception as error:  # the hook library or project.json it loads is missing or broken
            raise Stop(3, "review-queue: can't load set_status.py: %s" % short(str(error)))
        self.set_status = set_status
        try:
            with open(self.resume, encoding="utf-8") as f:
                saved = json.load(f)["saved"]
            self.saved = {key: entry for key, entry in saved.items() if time.time() - entry["at"] < RESUME_SECONDS}
        except (OSError, ValueError, KeyError, TypeError):
            self.saved = {}

    def call(self, query, missing=None, **values):
        """The `data` of one GraphQL call; a rate limit is Limited, any other failure or wrong shape Stop(3). A failure
        whose text holds GitHub's `Could not resolve to a` is Stop(3, `missing`) when the caller gives one."""
        key = hashlib.sha256(json.dumps([query, values], sort_keys=True).encode("utf-8")).hexdigest()
        if key in self.saved:
            return self.saved[key]["response"]
        flags = ["-f", "query=" + query]
        for name, value in values.items():
            flags += ["-F" if isinstance(value, int) else "-f", "%s=%s" % (name, value)]
        try:
            answer = self.set_status.gh("api", "graphql", *flags)
        except self.set_status.RateLimited:
            raise Limited()
        except self.set_status.Failure as error:
            if missing and UNRESOLVED in str(error):
                raise Stop(3, missing)
            raise Stop(3, "review-queue: %s" % short(str(error)))
        errors = answer.get("errors") if isinstance(answer, dict) else None
        if errors and any(isinstance(e, dict) and e.get("type") == "RATE_LIMITED" for e in errors):
            raise Limited()
        if not isinstance(answer, dict) or errors or not isinstance(answer.get("data"), dict):
            raise Stop(3, "review-queue: gh returned an unexpected shape")
        self.saved[key] = {"at": time.time(), "response": answer["data"]}
        self.count += 1
        with open(os.path.join(self.folder, "gh-%d.json" % self.count), "w", encoding="utf-8") as f:
            json.dump(answer["data"], f)
        return answer["data"]

    def keep(self):
        """Write the answers so far, for the rerun; the path."""
        os.makedirs(os.path.dirname(self.resume), exist_ok=True)
        with open(self.resume, "w", encoding="utf-8") as f:
            json.dump({"saved": self.saved}, f)
        return self.resume

    def forget(self):
        try:
            os.remove(self.resume)
        except FileNotFoundError:
            pass  # nothing was saved, so there is nothing to forget


def shape(action):
    """Run `action`, turning a wrong shape (a missing key or a wrong type in gh's answer) into Stop(3)."""
    try:
        return action()
    except (KeyError, TypeError, AttributeError, ValueError) as error:
        raise Stop(3, "review-queue: gh returned an unexpected shape (%s)" % error.__class__.__name__)


def list_items(gh, project):
    """(issues, total, read): the issue numbers of the completion status in listing order, the project's count for the
    filter and the number of items read."""
    qualifier = "-".join(project["field"].lower().split())
    filter_text = qualifier + ":" + json.dumps(project["complete"],ensure_ascii=False)
    issues, read, total, after = [], 0, 0, None
    absent = "review-queue: no project %d owned by %s" % (project["number"], project["tracker"])
    for first in (FIRST_PAGE, NEXT_PAGE):  # never more than these two reads, whatever the pages hold
        values = dict(owner=project["tracker"], number=project["number"], field=project["field"], filter=filter_text,
                      first=first)
        if after is not None:
            values["after"] = after
        data = gh.call(LISTING, missing=absent, **values)

        def parse():
            owner = data["repositoryOwner"]
            board = None if owner is None else owner["projectV2"]
            if board is None:  # gh can't resolve the owner, or the owner has no project of this number
                raise Stop(3, absent)
            items = board["items"]
            found = []
            for node in items["nodes"]:
                content, status = node["content"], node.get("status") or {}
                if content["__typename"] == "Issue" and content["repository"]["nameWithOwner"] == project["slug"] \
                        and status.get("name") != project["needsReviewStatus"]:
                    found.append(int(content["number"]))
            page = items["pageInfo"]
            return found, int(items["totalCount"]), len(items["nodes"]), bool(page["hasNextPage"]), page["endCursor"]
        found, total, count, more, after = shape(parse)
        issues += found
        read += count
        if not more:
            break
    return issues, total, read


def comment_page(connection, what):
    """(comments, cursor) of one comment connection: the comments read, oldest first, and the cursor of the page before
    them (None when there is none). A connection without the page info is Stop(3) naming `what`."""
    info = connection.get("pageInfo") if isinstance(connection, dict) else None
    nodes = connection.get("nodes") if isinstance(connection, dict) else None
    more = info.get("hasPreviousPage") if isinstance(info, dict) else None
    cursor = info.get("startCursor") if isinstance(info, dict) else None
    if not isinstance(more, bool) or not isinstance(nodes, list) or (more and not (isinstance(cursor, str) and cursor)):
        raise Stop(3, "review-queue: gh returned comments without page info for %s" % what)
    return nodes, (cursor if more else None)


def marker_lines(body):
    """The marker matches among the lines of a comment body: only a whole line counts."""
    return [m for m in (MARKER.fullmatch(line.rstrip("\r")) for line in (body or "").split("\n")) if m]


def has_marker(body):
    return bool(marker_lines(body))


def thread(alias, field, number, connection):
    """One comment thread: its alias in the older-comment rounds, the GraphQL field (issue or pullRequest) and number
    it is read through, the comments read so far (oldest first) and the cursor of the older page, None when none."""
    what = "issue" if field == "issue" else "pull request"
    comments, cursor = comment_page(connection, "%s #%d" % (what, number))
    return {"alias": alias, "field": field, "number": number, "comments": list(comments), "cursor": cursor}


def pending(threads):
    """The threads that have an older page and no marker among the comments read so far, by alias."""
    return sorted((t for t in threads.values() if t["cursor"] is not None
                   and not any(has_marker(c["body"]) for c in t["comments"])), key=lambda t: t["alias"])


def read_older_comments(gh, project, threads):
    """Read each pending thread backward, 100 comments a page, one gh call per round for all of them, until each shows
    a marker or has no older page. The older comments are put before the thread's others."""
    wanted = pending(threads)
    while wanted:
        older = " ".join(OLDER % (t["alias"], t["field"], t["number"], json.dumps(t["cursor"])) for t in wanted)
        data = gh.call(REPOSITORY % older, owner=project["owner"], name=project["name"])

        def advance():
            for t in wanted:
                found = thread(t["alias"], t["field"], t["number"], data["repository"][t["alias"]]["comments"])
                t["comments"][:0] = found["comments"]
                t["cursor"] = found["cursor"]
        shape(advance)
        wanted = pending(threads)


def read_pulls(gh, project, issues):
    """{issue: {"comments": [...], "prs": [open pull request dicts with "paths"]}} from the batch, the path pages and
    the reference pages and the older-comment rounds."""
    batch = REPOSITORY % " ".join(ISSUE % ("i%d" % n, n) for n in issues)
    data = gh.call(batch, owner=project["owner"], name=project["name"])

    found, paging, refs, own_threads, pulls = {}, {}, {}, {}, {}

    def take(number, references):
        """Add the open pull requests of one page of `number`'s closing references; the cursor of the next page or None."""
        page = references["pageInfo"] if isinstance(references.get("pageInfo"), dict) else {}
        more, cursor = page.get("hasNextPage"), page.get("endCursor", False)
        if not isinstance(more, bool) or not (isinstance(cursor, str) or (cursor is None and not more)):
            raise Stop(3, "review-queue: #%d closing references have no page info" % number)
        for pr in references["nodes"]:
            if pr["state"] != "OPEN":
                continue
            if not FULL_SHA.fullmatch(pr["headRefOid"]):
                raise ValueError("head")
            files = pr["files"]
            at = int(pr["number"])
            talk = pulls.setdefault(at, thread("cp%d" % at, "pullRequest", at, pr["comments"]))
            entry = {"number": at, "createdAt": pr["createdAt"], "head": pr["headRefOid"],
                     "base": pr["baseRefName"], "draft": bool(pr["isDraft"]), "comments": talk["comments"],
                     "closes": [n["number"] for n in pr["closingIssuesReferences"]["nodes"]],
                     "paths": [n["path"] for n in files["nodes"]]}
            if files["pageInfo"]["hasNextPage"]:  # one PR can close several listed issues: all get its pages
                paging.setdefault(entry["number"], ([], files["pageInfo"]["endCursor"]))[0].append(entry)
            found[number]["prs"].append(entry)
        return cursor if more else None

    def parse():
        for number in issues:
            node = data["repository"]["i%d" % number]
            own = thread("ci%d" % number, "issue", number, node["comments"])
            own_threads[number] = own
            found[number] = {"comments": own["comments"], "prs": []}
            cursor = take(number, node["closedByPullRequestsReferences"])
            if cursor is not None:
                refs[number] = cursor
    shape(parse)
    while refs:
        query = REPOSITORY % " ".join(REFS % ("r%d" % n, n, json.dumps(cursor)) for n, cursor in refs.items())
        data = gh.call(query, owner=project["owner"], name=project["name"])

        def read_round():
            for number in list(refs):
                cursor = take(number, data["repository"]["r%d" % number]["closedByPullRequestsReferences"])
                if cursor is None:
                    del refs[number]
                else:
                    refs[number] = cursor
        shape(read_round)
    threads = {}
    for number, issue in found.items():
        if len(issue["prs"]) == 1:  # decide only after every reference page has been read
            own = own_threads[number]
            talk = pulls[issue["prs"][0]["number"]]
            threads[own["alias"]] = own
            threads[talk["alias"]] = talk
    while paging:
        query = REPOSITORY % " ".join(PAGES % ("p%d" % pr, pr, json.dumps(cursor)) for pr, (_, cursor) in paging.items())
        data = gh.call(query, owner=project["owner"], name=project["name"])

        def advance():
            for pr in list(paging):
                entries, _ = paging[pr]
                files = data["repository"]["p%d" % pr]["files"]
                for entry in entries:
                    entry["paths"] += [n["path"] for n in files["nodes"]]
                if files["pageInfo"]["hasNextPage"]:
                    paging[pr] = (entries, files["pageInfo"]["endCursor"])
                else:
                    del paging[pr]
        shape(advance)
    read_older_comments(gh, project, threads)
    return found


def finding_lines(body):
    """The lines of a verdict comment that can be findings: those under its Findings heading, up to the next heading (the
    checks are listed under theirs); every line of a comment with no such heading."""
    lines = body.split("\n")
    start = next((n for n, line in enumerate(lines) if FINDINGS_HEADING.match(line.rstrip("\r"))), None)
    if start is None:
        return lines
    out = []
    for line in lines[start + 1:]:
        if ANY_HEADING.match(line.rstrip("\r")):
            break
        out.append(line)
    return out


def last_review(comments, not_ready):
    """(marker, legacy): the newest marker comment as {head, verdict, findings} and the url of the newest legacy one."""
    best, legacy = None, None
    for order, entry in enumerate(sorted(comments, key=lambda c: c["createdAt"])):
        body = entry["body"] or ""
        marks = marker_lines(body)
        if marks:
            findings = []
            for line in finding_lines(body):
                listed = LIST_LINE.match(line.rstrip("\r"))
                if listed:
                    place = LOCATION.search(listed.group(1))
                    findings.append({"text": listed.group(1), "location": place.group(0) if place else None})
            best = {"head": marks[-1].group(1), "verdict": marks[-1].group(2), "findings": findings}
        elif re.search(r"\b%s\b" % re.escape(not_ready), body):
            legacy = entry["url"]
    return best, (legacy if best is None else None)


class Git:
    """git in the current folder, its output kept in the run folder's git.log."""

    def __init__(self, folder):
        self.log = os.path.join(folder, "git.log")

    def run(self, *args):
        try:
            done = subprocess.run(["git", *args], capture_output=True)
        except OSError as error:
            raise Stop(3, "review-queue: can't run git: %s" % error)
        with open(self.log, "ab") as f:
            f.write(("$ git %s (exit %d)\n" % (" ".join(args), done.returncode)).encode("utf-8"))
            f.write(done.stdout + done.stderr)
        return done

    def out(self, *args):
        done = self.run(*args)
        if done.returncode != 0:
            raise Stop(3, "review-queue: git %s failed (exit %d): %s" % (
                args[0], done.returncode, short(done.stderr.decode("utf-8", "replace"))))
        return done.stdout.decode("utf-8", "replace")

    def has(self, sha):
        return self.run("rev-parse", "--verify", "--quiet", sha + "^{commit}").returncode == 0


def settle_modes(git, project, rows):
    """Set each row's mode, delta and merges; rows are dicts with head and marked (or None)."""
    pairs = [row for row in rows if row["marked"] is not None and row["marked"] != row["head"]]
    if pairs:
        wanted = sorted({sha for row in pairs for sha in (row["marked"], row["head"])})
        missing = [sha for sha in wanted if not git.has(sha)]
        default = project["default"]
        git.out("fetch", "--quiet", "origin", "+refs/heads/%s:refs/remotes/origin/%s" % (default, default), *missing)
        for sha in missing:
            if not git.has(sha):
                raise Stop(3, "review-queue: commit %s is not in this repository, even after the fetch" % sha[:SHORT])
    for row in rows:
        if row["marked"] is None:
            row["mode"] = "first"
        elif row["marked"] == row["head"]:
            row["mode"] = "unchanged"
        else:
            span = "%s..%s" % (row["marked"], row["head"])
            own = git.out("rev-list", "--no-merges", span, "--not", "origin/" + project["default"]).split()
            row["mode"] = "re-review" if own else "merge-only"
            row["merges"] = git.out("rev-list", "--merges", span).split()
            row["delta"] = "git diff %s %s" % (row["marked"], row["head"])


def claim_state(project, pr, head):
    """`free`, `held(<pid>)`, or `held(?)` for a claim file with no readable pid, read under the claims lock."""
    folder = os.path.join(base_folder(project), "review-claims")
    with claims_lock(folder):
        path = os.path.join(folder, "%d-%s" % (pr, head))
        if not os.path.exists(path):
            return "free"
        pid = claim_pid(path)
    if pid is None:
        return "held(?)"
    return "held(%d)" % pid if alive(pid) else "free"


def build_rows(project, issues, pulls, git):
    """One row per listed issue: its pull request's facts, last review, mode and claim, or its reason."""
    rows = []
    for number in issues:
        found = pulls[number]
        if len(found["prs"]) != 1:
            reason = "no-open-pr" if not found["prs"] else "open-prs=%d" % len(found["prs"])
            rows.append({"issue": number, "pr": None, "reason": reason, "mode": None})
            continue
        pr = found["prs"][0]
        marker, legacy = last_review(found["comments"] + pr["comments"], project["notReadyStatus"])
        rows.append({"issue": number, "pr": pr["number"], "head": pr["head"], "createdAt": pr["createdAt"],
                     "base": pr["base"], "draft": pr["draft"], "closes": pr["closes"], "pathList": pr["paths"],
                     "paths": len(pr["paths"]), "marked": marker["head"] if marker else None,
                     "last": marker["head"] if marker else None, "lastVerdict": marker["verdict"] if marker else None,
                     "findings": marker["findings"] if marker else [], "legacy": legacy,
                     "note": "read-legacy-verdict" if legacy else None, "merges": [], "delta": None,
                     "claim": claim_state(project, pr["number"], pr["head"])})
        rows[-1]["findingsCount"] = len(rows[-1]["findings"])
    settle_modes(git, project, [row for row in rows if row["pr"] is not None])
    return rows


def order_rows(rows, first):
    """(rows, note): oldest pull request first, --first's pull request in front, rows with a reason last."""
    with_pr = sorted((row for row in rows if row["pr"] is not None), key=lambda r: (r["createdAt"], r["pr"]))
    without = sorted((row for row in rows if row["pr"] is None), key=lambda r: r["issue"])
    note = None
    if first is not None:
        chosen = [row for row in with_pr if row["pr"] == first]
        if chosen:
            with_pr = chosen + [row for row in with_pr if row["pr"] != first]
        else:
            note = "--first #%d not in queue" % first
    return with_pr + without, note


def item_line(row):
    if row["pr"] is None:
        return "#%d reason=%s" % (row["issue"], row["reason"])
    line = "#%d PR #%d %s mode=%s last=%s findings=%d claim=%s paths=%d" % (
        row["issue"], row["pr"], row["head"][:SHORT], row["mode"], row["last"][:SHORT] if row["last"] else "-",
        row["findingsCount"], row["claim"], row["paths"])
    if row["legacy"]:
        line += " legacy=%s note=%s" % (row["legacy"], row["note"])
    return line


def run_list(project, first, as_json, folder):
    """The list run after the folder is open: the exit code."""
    gh = Gh(folder)
    try:
        issues, total, read = list_items(gh, project)
        pulls = read_pulls(gh, project, issues) if issues else {}
    except Limited:
        print("review-queue: rate limited; answers so far are in %s; rerun to resume" % gh.keep())
        return 75
    rows, note = order_rows(build_rows(project, issues, pulls, Git(folder)), first)
    needing = [row for row in rows if row["mode"] != "unchanged"]
    shown = rows[:LINE_LIMIT - 1]
    detail = os.path.join(folder, "queue.json")
    summary = {"items": len(rows), "needReview": len(needing), "left": max(total - read, 0),
               "folded": len(rows) - len(shown), "note": note}
    text = "queue: %d items, %d need review, left=%d" % (len(rows), len(needing), summary["left"])
    text += (", folded=%d" % summary["folded"] if summary["folded"] else "") + (", " + note if note else "")
    text += ", detail " + detail
    with open(detail, "w", encoding="utf-8") as f:
        json.dump({"items": rows, "summary": summary}, f, indent=1)
    gh.forget()
    if as_json:
        print(json.dumps({"items": rows, "summary": summary, "detail": detail}, separators=(",", ":")))
    else:
        print("\n".join([item_line(row) for row in shown] + [text]))
    return 2 if needing else 0


def main(argv):
    """The exit code of one run."""
    folder = None
    try:
        project = read_project()
        if isinstance(project, str):
            print("review-queue: off: project.json has no %s, so review-queue is off" % project)
            return 0
        action, pr, head, as_json = parse_args(argv)
        if action == "claim":
            return claim(project, pr, head)
        if action == "release":
            return release(project, pr, head)
        folder = os.path.join(base_folder(project), "review-queue", "%s-%d" % (time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()),
                                                                        os.getpid()))
        os.makedirs(folder)
        CREATED.append(folder)
        return run_list(project, pr, as_json, folder)
    except Stop as stop:
        if folder and stop.code == 3:  # keep the run folder's answers and logs for the person who reads the failure
            stop.message += " (run folder %s)" % folder
        print(stop.message, file=sys.stderr)
        return stop.code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
