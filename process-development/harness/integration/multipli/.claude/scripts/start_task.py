"""Set a task and each open ancestor to In Progress on org project 2 (DiscipledChurch, "Multipli"), when its Status
is Todo, Planned or none. Run through start-task.sh.

The task's issue is read (set_status.issue); a task that is a Question (set_status.is_question) is refused before any
Status is read, since a Question is never planned or developed (#1693). Then each parent is read in turn (the REST
`parent_issue_url`) until an issue has none; nothing is set until the whole chain, and each open issue's Status, has
been read. A task that is closed or whose Status is Done is refused. Then, when the task's direct parent's issue
type is Requirement or Bug (set_status.type_name, exact case), the parent's sub-issues are read, every page, and the
task is refused while any of them is an open, unanswered Question, each such Question named by number and title
(#1617): a Question is a sub-issue whose issue type is Question or that has the `question` label
(set_status.is_question, exact case), and it is answered when its last comment, every page read from the Question's
own repository, is `Closed YYYY-MM-DD.` with a real calendar date, whitespace around it aside. Questions above the
parent or under the task aren't checked; they hold back a task only when its criteria depend on them (#1615
criterion 7). Then every blocker of the task (the REST blocked_by listing, every page) must be merged into the newest
train branch (#2308): the branch with the project.json train.branchPrefix whose name sorts last (one matching-refs
read, which isn't paged), as named <prefix><YYYY-MM-DD>-<HHMM>. A blocker is merged into it when it is closed, in this
repository, and one of its merged closing PRs (every closing PR read, or exit 3) has a merge commit that GitHub's
compare of the train head against it calls `behind` or `identical`. An open blocker, one in another repository, one closed without a merged PR and one merged
only to main are not. The task is refused, naming the train branch and only the blockers not in it, each with its
reason; a task with blockers and no train branch, or no prefix, is refused naming its blockers; a task with no blockers
reads no train branch. After the blocker and In Progress cap checks below, and before anything is set, the task needs a
Codex-approved plan (#2321): `plan-review gate <n>`, run in the current worktree
(plan_refusal), must exit 0; its refusal line is printed unchanged as "Refused: <line>; nothing was changed." with exit
2 (a missing, changed, unplanned-finding, mismatched or malformed record, or a diff outside the approved plan), and
a gate that fails (a gh or git call) or can't run is exit 3. A closed ancestor is skipped, and so is a Question ancestor (set_status.is_question): a Question is
never planned or developed, so it gets no Status and its project Status isn't read (#1693). Then, in chain order
(task first), each open issue is: set to In Progress only from Todo, Planned or no Status (STARTABLE; an issue off
the project is added); a Done ancestor is skipped and named ("Skipped #N: Done."), because only the user sets Done;
any other Status is kept and named ("Kept #N: <Status>."). These lines are printed before the first set. The issues
to set are set through set-status.sh, task first; then each one's Status is read back ("Read back #N: In Progress").
A task whose issue type is Task and that would be set In Progress (its Status is Todo, Planned or none) is also refused
while 10 other Tasks are In Progress (set_status.cap_refusal, #2307): the count is read live from the project, counts
only issues of type Task, and the refusal names the first 10 by number and title; a count that can't be read exits 3
and sets nothing.
An issue has no parent when its `parent_issue_url` is null or missing (GitHub omits the key on an issue without a
parent).

Then the task's parent and grandparent (no one higher up, #2309) are refused while either has an open blocker in its
GitHub blocked-by list, every page, that isn't in the merge train: a closed blocker doesn't block, and a blocker is in
the train when one of its closing PRs has its head in the history of a branch under train.branchPrefix (a compare that
is behind or identical) or was merged into the default branch. Each blocker is named, parent first, in one line.

Before any ancestor is read, the task is refused while a Not Ready issue exists (#2300): one sharing a stream:* label
with the task (every Not Ready issue when the task has no stream:* label), read through select_next.not_ready and each
named by number and title. A task that is itself Not Ready is not refused, so its fix can start.

The resume check (resume_check.py, #2304) runs before all of that: it lists each In Progress Task that has blockers,
and it refuses the task (exit 2, nothing changed) while an item is resumable, but only new work: a task whose Status is
Todo, Planned or none (STARTABLE). A task with any other Status is existing work and goes on as today. Starting a resumable item is continuing it: once the rest has succeeded, the `Resumed:`
comment is posted on it.

Exit codes: 0 set and read back, or kept or skipped; 1 bad arguments; 2 refused (an In Progress item is resumable,
the task is a Question, closed or Done, a Not Ready issue exists, its parent Requirement or Bug has an open,
unanswered Question, a blocker of the task isn't merged into the train branch, its parent or grandparent has a
blocker that isn't in the train, 10 other Tasks are In Progress, or it has no approved plan; nothing is changed);
3 a gh call failed or returned unexpected output (the resume check's reads, which name the item, and the
sub-issue, comment and In Progress count reads included), an ancestor is outside DiscipledChurch/multipli,
plan-review's gate failed or can't run, set-status.sh failed (no later issue is set), a read-back differs, or the
parent's or grandparent's record, blocked-by list or a blocker's train state can't be read (refused, nothing
changed).
"""
import datetime
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", ".process", "scripts"))
import set_status  # noqa: E402  (gh, project_item, read_back and the repository; python3 -I leaves this folder off sys.path)
import select_next  # noqa: E402  (the Not Ready issues, #2300)
import resume_check  # noqa: E402  (the resume check that runs first, #2304)

USAGE = "usage: start-task.sh <task-number>"
STATUS = "In Progress"
STARTABLE = set_status.STARTABLE
SET_STATUS = os.path.join(os.path.dirname(set_status.__file__), "set-status.sh")
PLAN_REVIEW = os.path.join(os.path.dirname(set_status.__file__), "plan-review")
GATED = ("Requirement", "Bug")
ROLES = ("parent", "grandparent")
IN_TRAIN = ("behind", "identical")  # a compare status that shows the head adds nothing to the train branch
BLOCKED_BY = "repos/%s/issues/%d/dependencies/blocked_by"
ANSWERED = re.compile(r"Closed ([0-9]{4}-[0-9]{2}-[0-9]{2})\.")
HEADS = "refs/heads/"
COMPARE_STATUSES = ("ahead", "behind", "identical", "diverged")
# The merged PRs that close a blocker, closed ones too (GitHub leaves them out by default), with their merge commits.
MERGES_QUERY = """query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) { issue(number: $number) {
    closedByPullRequestsReferences(first: 100, includeClosedPrs: true) { totalCount nodes { number state mergeCommit { oid } } }
  } }
}"""
PARENT_URL = re.compile(r"https://api\.github\.com/repos/%s/issues/([1-9][0-9]*)" % re.escape(set_status.REPOSITORY))


def status(number):
    """The issue's project Status, or None when it has none or isn't on the project."""
    return (set_status.project_item(set_status.REPOSITORY, number) or {}).get("status")


def parent_issue_url(record):
    """The record's parent_issue_url, or None when the issue has no parent: GitHub sends null or omits the key."""
    try:
        return record["parent_issue_url"]
    except KeyError:
        return None


class Unreadable(set_status.Failure):
    """The parent's or grandparent's record, or its blocked-by list, can't be read: the start is refused (exit 3)."""

    def __init__(self, task, what, role, ancestor, error):
        super().__init__("Refused: #%d can't start: can't read %s of its %s %s: %s; nothing was changed."
                         % (task, what, role, ancestor, error))


def role(index):
    """The name of the ancestor at that place in the walk, parent first."""
    return ROLES[index]


def ancestors(record):
    """(number, REST record) of each ancestor of the issue, parent first. A failure to read the record of the parent or
    grandparent is an Unreadable one; further up, the walk's own Failure, KeyError or TypeError."""
    task, found = record["number"], []
    while True:
        try:
            url = parent_issue_url(record)
        except (set_status.Failure, KeyError, TypeError) as error:
            if not found or len(found) > len(ROLES):
                raise
            raise Unreadable(task, "the record", role(len(found) - 1), "#%d" % found[-1][0], error)
        if url is None:
            return found
        number = PARENT_URL.fullmatch(url) if isinstance(url, str) else None
        try:
            if not number:
                raise set_status.Failure("#%d's parent %s is outside %s" % (record["number"], url, set_status.REPOSITORY))
            record = set_status.issue(int(number.group(1)))
        except (set_status.Failure, KeyError, TypeError) as error:
            if len(found) >= len(ROLES):
                raise
            raise Unreadable(task, "the record", role(len(found)), "#%s" % number.group(1) if number else url, error)
        found.append((int(number.group(1)), record))


def answered(sub):
    """Whether the Question's last comment, every page read from its own repository (set_status.issue_repository), is
    `Closed YYYY-MM-DD.` with a real calendar date, whitespace around it aside. A last comment whose body isn't a
    string is unexpected output (TypeError)."""
    found = set_status.api_listing("repos/%s/issues/%d/comments" % (set_status.issue_repository(sub), sub["number"]))
    if not found:
        return False
    body = found[-1]["body"]
    if not isinstance(body, str):
        raise TypeError("#%d's last comment body isn't a string: %r" % (sub["number"], body))
    match = ANSWERED.fullmatch(body.strip())
    if match is None:
        return False
    try:
        datetime.date.fromisoformat(match.group(1))
    except ValueError:
        return False
    return True


def unanswered(parent):
    """The open, unanswered Question sub-issues of the (number, REST record) parent, in sub-issue order, when its
    issue type is Requirement or Bug; otherwise none."""
    number, record = parent
    if set_status.type_name(record, number) not in GATED:
        return []
    return [sub for sub in set_status.sub_issues(number)
            if sub["state"] == "open" and set_status.is_question(sub) and not answered(sub)]


def plan_refusal(number):
    """None when `plan-review gate <number>`, run in the current worktree, exits 0; its refusal line (stderr, trimmed)
    when it exits 2; a Failure when it can't run or exits any other way (a gh or git call failed)."""
    sys.stdout.flush()
    try:
        done = subprocess.run([PLAN_REVIEW, "gate", str(number)], stdin=subprocess.DEVNULL, capture_output=True,
                              encoding="utf-8", errors="replace")
    except OSError as error:
        raise set_status.Failure("plan-review can't run: %s" % error)
    line = done.stderr.strip() or "plan-review gate exited %d" % done.returncode
    if done.returncode == 0:
        return None
    if done.returncode == 2:
        return line
    raise set_status.Failure("plan-review gate for #%d failed (exit %d): %s" % (number, done.returncode, line))


def train_prefix():
    """The prefix of the train branches (train.branchPrefix of project.json), or None when the project names none."""
    try:
        with open(set_status.PROJECT_FILE, encoding="utf-8") as project:
            prefix = json.load(project).get("train", {}).get("branchPrefix")
    except (OSError, ValueError, AttributeError) as error:
        raise set_status.Failure("can't read the train branch prefix from project.json: %s" % error)
    if prefix is not None and not isinstance(prefix, str):
        raise TypeError("train.branchPrefix isn't a string: %r" % (prefix,))
    return prefix


def newest_train(prefix):
    """(branch name, head SHA) of the newest branch whose name starts with the prefix, or None when there is none. The
    matching-refs endpoint isn't paged, so one read returns every branch. Train branches are named
    <prefix><YYYY-MM-DD>-<HHMM>, so the newest sorts last. Refs that aren't a list, or a ref without a refs/heads/<prefix>
    name or a full commit SHA, are unexpected output (TypeError)."""
    refs = set_status.gh("api", "repos/%s/git/matching-refs/heads/%s" % (set_status.REPOSITORY, prefix))
    if not isinstance(refs, list):
        raise TypeError("gh api matching-refs for %s isn't a list: %r" % (prefix, refs))
    heads = []
    for ref in refs:
        name, sha = ref["ref"], ref["object"]["sha"]
        if not isinstance(name, str) or not name.startswith(HEADS + prefix):
            raise TypeError("a ref that isn't a branch starting %s: %r" % (prefix, name))
        if not isinstance(sha, str) or not set_status.COMMIT_SHA.fullmatch(sha):
            raise TypeError("%s's head isn't a commit SHA: %r" % (name, sha))
        heads.append((name[len(HEADS):], sha))
    return max(heads) if heads else None


def merge_commits(number):
    """The merge commit of each merged PR that lists the issue in closingIssuesReferences, open and closed PRs read
    too. Nodes that aren't a list, a state other than OPEN, MERGED or CLOSED, fewer or more nodes than totalCount (as
    set_status.closing_prs), or a merged PR with no merge commit is unexpected output (TypeError)."""
    owner, _, name = set_status.REPOSITORY.partition("/")
    value = set_status.gh("api", "graphql", "-f", "query=" + MERGES_QUERY, "-f", "owner=" + owner, "-f", "name=" + name,
                          "-F", "number=%d" % number)["data"]["repository"]["issue"]["closedByPullRequestsReferences"]
    nodes = value["nodes"]
    if not isinstance(nodes, list) or any(node["state"] not in set_status.PR_STATES for node in nodes):
        raise TypeError("#%d's closing PRs aren't a list of OPEN, MERGED or CLOSED PRs: %r" % (number, nodes))
    if len(nodes) != value["totalCount"]:
        raise TypeError("gh api graphql returned %d of %s closing PRs for #%d" % (len(nodes), value["totalCount"], number))
    return [node["mergeCommit"]["oid"] for node in nodes if node["state"] == "MERGED"]


def in_train(head, commit):
    """Whether the commit is reachable from the train head: GitHub's compare of the head against the commit says the
    commit is behind it or identical. Any other status than ahead, behind, identical or diverged is unexpected output
    (TypeError)."""
    found = set_status.gh("api", "repos/%s/compare/%s...%s" % (set_status.REPOSITORY, head, commit))["status"]
    if found not in COMPARE_STATUSES:
        raise TypeError("compare of %s and %s has the status %r" % (head, commit, found))
    return found in IN_TRAIN


def unmerged_reason(blocker, train, head):
    """Why the blocker (a REST record) isn't merged into the train branch, or None when it is. A state other than
    open or closed is unexpected output (TypeError)."""
    if blocker["state"] == "open":
        return "is open"
    if blocker["state"] != "closed":
        raise TypeError("#%d's state is %r" % (blocker["number"], blocker["state"]))
    repository = set_status.issue_repository(blocker)
    if repository != set_status.REPOSITORY:
        return "is in %s, not this repository" % repository
    commits = merge_commits(blocker["number"])
    if not commits:
        return "was closed without a merged PR"
    if any(in_train(head, commit) for commit in commits):
        return None
    return "is merged but not into %s" % train


def blocker_refusal(number):
    """The refusal when a blocker of the task isn't merged into the newest train branch (#2308), or None. A task
    without blockers needs no train branch and none is read. Without a train branch to check against, every blocker
    is named; otherwise only the blockers not in it, in blocked-by order, each with its reason."""
    blockers = set_status.api_listing(BLOCKED_BY % (set_status.REPOSITORY, number))
    if not blockers:
        return None
    prefix = train_prefix()
    newest = newest_train(prefix) if prefix else None
    if newest is None:
        return ("Refused: #%d can't start: no train branch (%s) to check its blockers %s against; nothing was changed."
                % (number, "no branch starting %s on %s" % (prefix, set_status.REPOSITORY) if prefix
                   else "project.json has no train.branchPrefix", ", ".join("#%d" % b["number"] for b in blockers)))
    train, head = newest
    waiting = [(b, reason) for b in blockers if (reason := unmerged_reason(b, train, head))]
    if not waiting:
        return None
    return ("Refused: #%d can't start until every blocker is merged into %s: %s; nothing was changed."
            % (number, train, "; ".join('#%d "%s" %s' % (b["number"], b["title"], reason) for b, reason in waiting)))


class Train:
    """Whether a blocker's closing PR is in the merge train. The default branch and the train branches are read once
    per run, when the first open blocker needs them."""

    def __init__(self):
        self.default = None
        self.heads = None

    def load(self):
        if self.heads is None:
            repository = set_status.REPOSITORY
            default = set_status.gh("api", "repos/%s" % repository)["default_branch"]
            prefix = train_prefix()
            # The matching-refs endpoint isn't paged: one read returns every branch under the prefix.
            refs = set_status.gh("api", "repos/%s/git/matching-refs/heads/%s" % (repository, prefix)) if prefix else []
            if not isinstance(refs, list):
                raise TypeError("the train branch listing isn't a list: %r" % (refs,))
            self.heads = [ref["object"]["sha"] for ref in refs]
            self.default = default

    def contains(self, pr):
        """Whether the PR's head is in the history of a train branch (the compare of the head with the branch is
        behind or identical), or it was merged into the default branch, which is how a task PR lands."""
        head, base = pr["headRefOid"], pr["baseRefName"]
        if not isinstance(head, str) or not set_status.COMMIT_SHA.fullmatch(head):
            raise TypeError("closing PR #%s has no head commit: %r" % (pr["number"], head))
        if pr["state"] == "MERGED" and base == self.default:
            return True
        return any(set_status.gh("api", "repos/%s/compare/%s...%s" % (set_status.REPOSITORY, sha, head))["status"]
                   in IN_TRAIN for sha in self.heads)

    def releases(self, entry):
        """Whether the blocker (a REST issue record) is in the train: any of its closing PRs is. A blocker outside
        the repository can't be read, so it is a Failure."""
        if set_status.issue_repository(entry) != set_status.REPOSITORY:
            raise set_status.Failure("blocker #%d is in %s, not %s" % (
                entry["number"], set_status.issue_repository(entry), set_status.REPOSITORY))
        self.load()
        return any([self.contains(pr) for pr in set_status.closing_prs(entry["number"])])


def blockers(number, found):
    """The refusal clauses `its <role> #<n> is blocked by #<b> "<title>"` of the parent and grandparent in `found`,
    each open blocker of its blocked-by list (every page) that isn't in the train, in list order. A list, an entry
    or a train read that can't be made is Unreadable."""
    clauses, train = [], Train()
    for index, (ancestor, _) in enumerate(found[:len(ROLES)]):
        try:
            listed = set_status.api_listing(BLOCKED_BY % (set_status.REPOSITORY, ancestor))
            for entry in listed:
                if entry["state"] not in ("open", "closed"):
                    raise TypeError("blocker #%s has state %r, not open or closed" % (entry["number"], entry["state"]))
            open_ones = [(entry, entry["number"], entry["title"]) for entry in listed if entry["state"] == "open"]
        except (set_status.Failure, KeyError, TypeError) as error:
            raise Unreadable(number, "the blocked-by list", role(index), "#%d" % ancestor, error)
        for entry, blocker, title in open_ones:
            try:
                if train.releases(entry):
                    continue
            except (set_status.Failure, KeyError, TypeError) as error:
                raise Unreadable(number, "whether blocker #%d is in the train" % blocker, role(index),
                                 "#%d" % ancestor, error)
            clauses.append('its %s #%d is blocked by #%d "%s"' % (role(index), ancestor, blocker, title))
    return clauses


def not_ready_before(number, record):
    """The Not Ready issues that hold the start of task #number back: those sharing a stream:* label with the task (all
    of them when the task has none), none when the task is itself one of them (a Not Ready fix is not a new issue)."""
    streams = [name for name in set_status.label_names(record, number) if name.startswith("stream:")]
    waiting = select_next.not_ready(streams)
    return [] if any(found["number"] == number for found in waiting) else waiting


def start_task(number):
    # The resume check runs first (#2304), before any other read or refusal: it lists the In Progress items with
    # blockers and refuses (exit 2) while another one is resumable. Only new work is refused: a task start_task
    # would set In Progress (STARTABLE). Any other Status is existing work, which goes on as today.
    outcome = resume_check.check()
    if outcome.code != 0 and status(number) in STARTABLE:
        print(resume_check.refusal(outcome), file=sys.stderr)
        return outcome.code
    task = set_status.issue(number)
    # A Question is never planned or developed (#1693): refused before any Status is read.
    if set_status.is_question(task):
        print("Refused: #%d is a Question; nothing was changed." % number, file=sys.stderr)
        return 2
    if task["state"] != "open" or (current := status(number)) == "Done":
        print("Refused: #%d is closed or Done; nothing was changed." % number, file=sys.stderr)
        return 2
    # Not Ready issues are fixed before any new issue is started (#2300), within the task's own streams.
    if (waiting := not_ready_before(number, task)):
        print("Refused: #%d can't start while Not Ready issues exist: %s; nothing was changed."
              % (number, ", ".join('#%d "%s"' % (found["number"], found["title"]) for found in waiting)),
              file=sys.stderr)
        return 2
    try:
        found = ancestors(task)
    except Unreadable as error:
        print(error, file=sys.stderr)
        return 3
    if found and (waiting := unanswered(found[0])):
        print("Refused: #%d can't start while its parent #%d has unanswered Questions: %s; nothing was changed."
              % (number, found[0][0], ", ".join('#%d "%s"' % (sub["number"], sub["title"]) for sub in waiting)),
              file=sys.stderr)
        return 2
    if refusal := blocker_refusal(number):
        print(refusal, file=sys.stderr)
        return 2
    try:
        held = blockers(number, found)
    except Unreadable as error:
        print(error, file=sys.stderr)
        return 3
    if held:
        print("Refused: #%d can't start while %s; nothing was changed." % (number, "; ".join(held)), file=sys.stderr)
        return 2
    # A Task isn't started while TASK_CAP other Tasks are In Progress (#2307); a count that can't be read is a Failure.
    if capped := set_status.start_refusal(number, record=task, current=current):
        print(capped, file=sys.stderr)
        return 2
    # No work starts without a Codex-approved plan for this task, this branch and this diff (#2321): the one check is
    # plan-review's gate, and its line is printed unchanged. Nothing is set before it passes.
    if (refusal := plan_refusal(number)) is not None:
        print("Refused: %s; nothing was changed." % refusal, file=sys.stderr)
        return 2
    chain = [(number, current)]
    for ancestor, record in found:
        # A Question is never planned or developed (#1693): it gets no Status, and the walk goes on past it.
        if record["state"] == "open" and not set_status.is_question(record):
            chain.append((ancestor, status(ancestor)))
    targets = []
    for target, current in chain:
        if current == "Done":
            print("Skipped #%d: Done." % target)
        elif current in STARTABLE:
            targets.append(target)
        else:
            print("Kept #%d: %s." % (target, current))
    set_all(targets, STATUS)
    # Only now, with the rest done, is a resumable item continued: a refusal or a failure above posts no comment.
    resume_check.resumed(number, outcome)
    return 0


def set_all(targets, status):
    """Set each target to the status through set-status.sh, in order, then read each one back. A set-status.sh
    failure (no later target is set) or a read-back that differs is a Failure."""
    for target in targets:
        sys.stdout.flush()
        code = subprocess.run([SET_STATUS, str(target), status]).returncode
        if code != 0:
            raise set_status.Failure("set-status.sh failed for #%d (exit %d)" % (target, code))
    for target in targets:
        print("Read back #%d: %s" % (target, set_status.read_back(target, status)))


def main(args):
    if len(args) != 1 or not re.fullmatch(r"[1-9][0-9]*", args[0]):
        print(USAGE, file=sys.stderr)
        return 1
    return set_status.reported("start-task", lambda: start_task(int(args[0])))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
