"""Open a task's PR. Run through open-pr.sh.

One PR closes one task, and a task with a sub-issue that isn't a Question gets no PR, by design: rule 7 of
.process/workflows/branching-and-queue.md, "One PR, one task" (set_status.ONE_TASK_RULE ends the refusals that follow
from it: a task with a sub-issue that isn't a Question, and an issue closed twice). A Question is context.

Before any PR call, the body file is read as UTF-8 (CRLF line endings are read as LF), then checked: each
closing keyword (close, closes, closed, fix, fixes, fixed, resolve, resolves, resolved, in any case, with or without
a colon) must be for an issue in this repository, and none may be closed twice; the body must close the task or
refer to it on a `Refs #<task>` line (a body that references no issue at all is refused too). Then the task's REST
issue is read: a task whose issue type isn't Task (a Feature, Requirement, Bug or Question, or none), a closed task, or
a task with a sub-issue that isn't a Question, open or closed, is refused, the type first (PRs are opened only against
Tasks: delivery_check.task_type_refusal names the type and the Task path; a type that can't be read exits 3).
Then each other issue the body closes is read, in body order: it must be an issue of the type Task, checked first as
for the task, open, without the question label and without a sub-issue that isn't a Question. Other issues, a closed
task included, are referenced as `Refs #<n>`, which is never read. A body refusal makes no gh call. Then the current
branch (read in the current folder) must be issue-<task>-<name>; a branch named for another issue or none, or a
detached HEAD, is refused before any other gh call (open_pr.py:359 branch_refusal, the last refusal before
stack_view :362; name match :271).

The script chooses the base itself and has no base option. A branch is in a gh stack when `gh stack view
--json` succeeds (ruling N1). On a stacked branch, a `--base <branch>` or `--base=<branch>` argument is refused before
any other gh call; outside any stack it is an unknown argument, which prints the usage.

A current branch that already has an open or merged PR (on a stacked branch, its pr entry in the stack view; outside
any stack, `gh pr status`'s currentBranch) gets no new PR, no gh stack submit and no gh pr edit: that PR is read back
as below and no Status is set. Otherwise, on a stacked branch, the PR is refused if any other branch
in the stack has no open or merged PR yet (ruling R3); otherwise `gh stack submit --auto --open` runs, then `gh pr
edit <pr> --title <title> --body-file <body-file>` on the current branch's PR, read from a second stack view (ruling
Q8). Outside a stack, repository.defaultBranch supplies the PR base (main by default). The branch may start there
or on another open PR's head. The current branch must merge cleanly with the configured base's head
(`git merge-tree --write-tree`). The opener passes that same base to `gh pr create` and prints the resulting
base and mergeable state.

Then the PR's closingIssuesReferences are read back, and read again for up to half a minute (READBACK_WAITS) while the
body closes an issue and GitHub lists none yet: unless they are exactly the issues the body closes, in any order
and possibly none, the PR is left open, its number is printed and no task is set Complete. A PR
with none is accepted too when, for each issue the body closes, it is open, based on another open PR's head branch,
and its body closes that issue (set_status.queued_prs): GitHub fills closingIssuesReferences only for PRs based on the
default branch. Then each unresolved review thread on the PR (every page of them, read through pageInfo) is
printed with its path, line, author and first comment's body, and nothing is printed for a PR without one (rulings
Q10 and N3). Then open-pr exits 0 and sets no Status (open_pr.py:378-381): each task the body closes or refers
to keeps its Status, In Progress. Complete is set only by set-status.sh after QA; it runs delivery-check.sh at the
pushed head (.process/scripts/set_status.py:660).

A performance review has no issue, so `--review <title> <body-file>` is its route (spec check GS-5). It is refused,
with exit 2 and no gh call, unless the title starts with `[performance review] ` and the body has no closing keyword;
a base option with it is an unknown argument. A branch with an open or merged PR gets no new PR, so a rerun after a
failed gh call is safe; otherwise the PR is opened on the configured default branch and its base and
mergeable state are printed (open_pr.py:403 main_pr; merge_state :406, printed :409). Its branch name isn't checked
(only open_pr calls branch_refusal, :359). It reads no issue, makes no stack call, does no closing read-back and sets
no Status: exit 0 means the review's PR was opened or found, 2 that the branch conflicts with the base head,
and 3 that a gh or git call failed or returned unexpected output.

Exit codes: 0 opened or found and read back, with no Status set; 1 bad arguments (a task number longer
than nine digits or with a non-ASCII digit prints one line), a body file of "-" (the
same path is passed on to gh), a body file that isn't a regular file, or a body file that can't be read or isn't
UTF-8; 2 refused before any PR call (the
body's closing keywords or references, a closed task, a task with a sub-issue that isn't a Question, another
closed issue that isn't an open Task without the question label and such sub-issues, a branch that isn't
issue-<task>-<name> (branch_refusal :359), a base option on a stacked branch, another stack branch without a PR,
or a branch that conflicts with the configured base head); 3 a gh or git call failed
or returned unexpected output (another issue's read and the review threads included: a thread page whose hasNextPage
isn't a boolean, or that has a next page with no cursor or with a cursor already given in this read); 4 the PR was
opened or found, but its closingIssuesReferences aren't exactly the issues the body closes and it isn't a queued PR
whose body closes each of them (the PR is left open). No exit sets a Status: open_pr.py never calls
set_status.set_status. Complete is set only by set-status.sh's main (.process/scripts/set_status.py:660),
after delivery-check.sh passes.
"""
import json
import os
import re
import stat
import sys
import time
from urllib.parse import quote

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import delivery_check  # noqa: E402  (git, TASK_BRANCH, the issue-<n>-<name> branch, and REFS, the Refs #<n> line)
# set_status: gh, issue, sub_issues, closing_refusal, closed_issues and reported, not set_status (python3 -I leaves this
# folder off sys.path, hence the insert above).
import set_status  # noqa: E402
import state  # noqa: E402  (read_source and UsageError)

DEFAULT_BRANCH = set_status.PROJECT_VALUES.get("default_branch", "main")
USAGE = """usage: open-pr.sh <task-number> <title> <body-file>
       open-pr.sh --review <title> <body-file>
Every PR outside a gh stack opens on {base}; a branch that conflicts with {base}, or a task's branch not named
issue-<task-number>-<name>, is refused.""".format(base=DEFAULT_BRANCH)
REVIEW_OPTION = "--review"
REVIEW_TITLE = "[performance review] "
REVIEW_OPENED = "Opened review PR #%d: %s"
REVIEW_FOUND = "Found review PR #%d: %s"
BASE = "the branch is in a gh stack, whose PRs are opened with gh stack submit; there is no base option"
OPENED = "Opened PR #%d for #%d: %s"
FOUND = "Found PR #%d for #%d: %s"
BASE_HEAD = "repos/%s/branches/%s" % (set_status.REPOSITORY, quote(DEFAULT_BRANCH, safe=""))
TREE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")  # a tree object ID, SHA-1 or SHA-256, as git merge-tree prints it
MERGE = "Base: %s; mergeable: %s"
BRANCH_REF = "refs/heads/"  # the prefix of a branch's full ref, as git symbolic-ref HEAD prints it
# A page of 100 of the PR's review threads, resolved or not (reviewThreads has no filter), each with its first comment,
# after the cursor $after (none for the first page).
THREAD_QUERY = """query($owner: String!, $name: String!, $number: Int!, $after: String) {
  repository(owner: $owner, name: $name) { pullRequest(number: $number) {
    reviewThreads(first: 100, after: $after) { pageInfo { hasNextPage endCursor } nodes {
    isResolved path line originalLine
    comments(first: 1) { nodes { author { login } body } }
  } } } }
}"""


def task_refusal(number):
    """Why the task can't have a PR, or None: its issue type isn't Task (delivery_check.task_type_refusal;
    first, so a closed Feature still names its type and the Task path), it is closed, or it has a sub-issue that isn't
    a Question (sub_issue_refusal)."""
    issue = set_status.issue(number)
    reason = delivery_check.task_type_refusal(number, issue)
    if reason:
        return reason
    if issue["state"] != "open":
        return "#%d is closed" % number
    return sub_issue_refusal(number)


def sub_issue_refusal(number):
    """Why a task with a sub-issue that isn't a Question, open or closed, can't be closed by a PR, or None.
    Every sub-issue is read; each Question (set_status.is_question: its type or label, open or closed) is context, not a
    child task, so it is left out of the check and the list. The reason lists the other sub-issues in listing order
    and ends with set_status.ONE_TASK_RULE, which names the rule and its file."""
    subs = [sub for sub in set_status.sub_issues(number) if not set_status.is_question(sub)]
    if subs:
        return "#%d has sub-issues (%s); only a task without sub-issues gets a PR; %s" % (
            number, ", ".join("#%d" % sub["number"] for sub in subs), set_status.ONE_TASK_RULE)
    return None


def reference_refusal(number, body, closed):
    """Why the body doesn't track the PR to its task, or None: it must close the task (`closed`, the issues
    the body closes) or refer to it on a `Refs #<task>` line (delivery_check.REFS)."""
    refs = delivery_check.REFS.findall(body)
    if not closed and not refs:
        return "the body references no issue; it needs Closes #%d or Refs #%d" % (number, number)
    if number not in closed and str(number) not in refs:
        return "the body doesn't reference #%d; it needs Closes #%d or Refs #%d" % (number, number, number)
    return None


def extra_refusal(number):
    """Why the body can't close another issue, or None: it must be of the issue type Task (first, so a closed
    Bug still names its type and the Task path; a null type isn't one, and a type that can't be read is a
    Failure), open, without the question label and without a sub-issue that isn't a Question (sub_issue_refusal).
    Labels that aren't a list, or a label without a string name, is unexpected output."""
    issue = set_status.issue(number)
    reason = delivery_check.task_type_refusal(number, issue)
    if reason:
        return reason
    if issue["state"] != "open":
        return "#%d is closed; refer to it as Refs #%d; %s" % (number, number, set_status.ONE_TASK_RULE)
    if "question" in set_status.label_names(issue, number):
        return "#%d is a question; %s" % (number, set_status.ONE_TASK_RULE)
    return sub_issue_refusal(number)


def extras_refusal(number, closed):
    """Why the body can't close the other issues in `closed`, or None: the first refusal of extra_refusal, read in
    body order."""
    for issue in closed:
        if issue != number:
            reason = extra_refusal(issue)
            if reason:
                return reason
    return None


def stack_view():
    """`gh stack view --json`'s stdout bytes when the current branch is in a gh stack (the view succeeds, ruling N1),
    or None. A failed stack view is a checkout outside any stack, as in state.py's stack-refresh (stack_rows and
    git_head)."""
    try:
        return set_status.gh("stack", "view", "--json", parse=False)
    except set_status.Failure:
        return None


def stack_branches(out):
    """The branches of `gh stack view --json` output, as state.stack_rows reads them; output that isn't UTF-8 JSON is
    a Failure."""
    try:
        return json.loads(out.decode("utf-8"))["branches"]
    except ValueError:
        raise set_status.Failure("gh stack view returned output that isn't UTF-8 JSON")


def has_pr(branch):
    """Whether a gh stack branch has a PR: only an open or merged one counts (ruling R3, as Q11)."""
    return (branch.get("pr") or {}).get("state") in ("OPEN", "MERGED")


def unsubmitted_refusal(branches):
    """Why the stack can't be submitted, or None: another branch in it has no PR yet."""
    missing = [b["name"] for b in branches if not b["isCurrent"] and not has_pr(b)]
    if missing:
        return "the stack's %s has no open or merged PR yet; open it first, in stack order" % ", ".join(missing)
    return None


def existing_pr(out):
    """The URL of the current branch's open or merged PR (has_pr), or None. Outside any stack (`out` is
    None) it is gh pr status's currentBranch, which gh leaves out for a branch without a PR; on a stacked branch it is
    the current branch's pr entry in the stack view output `out`."""
    if out is None:
        current = [{"pr": status_pr(set_status.gh("pr", "status", "--json", "number,url,state"))}]
    else:
        current = [b for b in stack_branches(out) if b["isCurrent"]]
    if current and has_pr(current[0]):
        return current[0]["pr"]["url"]
    return None


def status_pr(status):
    """gh pr status's currentBranch, or None when gh leaves the key out, as it does for a branch without a PR. A
    present currentBranch that isn't an object with a string state, null included, is unexpected output (architect
    ruling, 09:47:17 EST, 2026-11-03); output that isn't an object is too."""
    if "currentBranch" not in status.keys():
        return None
    pr = status["currentBranch"]
    if not isinstance(pr, dict) or not isinstance(pr.get("state"), str):
        raise TypeError("gh pr status currentBranch isn't a PR: %r" % (pr,))
    return pr


def new_pr(out, title, body_file):
    """The URL of a new PR for the current branch, or a refusal reason: gh pr create on the default branch outside any stack (`out`
    is None; main_pr), otherwise gh stack submit, refused while another stack branch has no PR
    (unsubmitted_refusal)."""
    if out is None:
        return main_pr(title, body_file)
    reason = unsubmitted_refusal(stack_branches(out))
    if reason:
        return None, reason
    return submit_pr(title, body_file), None


def submit_pr(title, body_file):
    """The URL of the current branch's PR, opened by `gh stack submit --auto --open` and then given the title and body
    file by `gh pr edit`. The PR is read from a second `gh stack view --json`; a missing or closed one is
    no PR (has_pr)."""
    set_status.gh("stack", "submit", "--auto", "--open", parse=False)
    current = [b for b in stack_branches(set_status.gh("stack", "view", "--json", parse=False)) if b["isCurrent"]]
    if not current or not has_pr(current[0]):
        raise set_status.Failure("gh stack submit left no PR for the current branch")
    url = current[0]["pr"]["url"]
    try:
        set_status.gh("pr", "edit", url, "--title", title, "--body-file", body_file, parse=False)
    except set_status.Failure as error:
        raise set_status.Failure("%s; %s was left open" % (error, url))
    return url


def conflict_refusal(head):
    """Why the current branch can't open a PR on the configured base, or None: its history (HEAD, read in the current
    folder, as gh reads the branch) must merge with `head`, the base commit, without conflict (`git merge-tree --write-tree`
    prints the merged tree's object ID first, and exits 1 on a conflict). Any other git result, such as a commit git
    doesn't have (also exit 1, but with no tree printed), is a Failure, with git's stderr on one line (a sandboxed
    xcrun shim adds a line of its own)."""
    done = delivery_check.git("merge-tree", "--write-tree", "--no-messages", head, "HEAD")
    if done.returncode not in (0, 1) or not TREE.fullmatch(done.stdout.split("\n", 1)[0]):
        raise set_status.Failure("git merge-tree failed (exit %d): %s" % (done.returncode,
                                                                         " ".join(done.stderr.split())))
    if done.returncode == 1:
        return "the branch conflicts with %s's head %s; merge %s into it" % (DEFAULT_BRANCH, head, DEFAULT_BRANCH)
    return None


def main_pr(title, body_file):
    """Open the unstacked branch's PR on the configured default branch if their histories merge cleanly."""
    reason = conflict_refusal(set_status.gh("api", BASE_HEAD)["commit"]["sha"])
    if reason:
        return None, reason
    return create_pr(title, body_file, DEFAULT_BRANCH), None


def branch_refusal(number):
    """Why the current branch (read in the current folder, as gh reads it) can't carry task #`number`'s PR, or None:
    it must be issue-<number>-<name> (delivery_check.TASK_BRANCH;). HEAD's full ref is read and must start
    refs/heads/, which is stripped (a short name would gain a heads/ prefix beside a tag of the same name). A detached
    HEAD (exit 1) has no branch; any other git failure is a Failure, with git's stderr on one line."""
    done = delivery_check.git("symbolic-ref", "--quiet", "HEAD")
    if done.returncode not in (0, 1):
        raise set_status.Failure("git symbolic-ref failed (exit %d): %s" % (done.returncode,
                                                                          " ".join(done.stderr.split())))
    current = done.stdout.strip()
    if current.startswith(BRANCH_REF):
        current = current[len(BRANCH_REF):]
    match = delivery_check.TASK_BRANCH.fullmatch(current)
    if match and match.group(1) == str(number):
        return None
    return "the branch %s isn't issue-%d-<name>, the branch of task #%d" % (current or "(detached HEAD)", number,
                                                                           number)


def create_pr(title, body_file, base):
    """The URL of a new PR from the current branch on `base`, which `gh pr create` prints. Output that isn't UTF-8 is
    read with replacement characters, as set_status.gh reads stderr."""
    out = set_status.gh("pr", "create", "--base", base, "--title", title, "--body-file", body_file, parse=False)
    return out.decode("utf-8", "replace").strip()


def created_pr(url, fields="number,closingIssuesReferences"):
    """The created PR's `fields` (default: its number and closingIssuesReferences); a failed read names the PR, which
    is left open."""
    try:
        return set_status.gh("pr", "view", url, "--json", fields)
    except set_status.Failure as error:
        raise set_status.Failure("%s; %s was left open" % (error, url))


def merge_state(url):
    """The line printed for a PR opened outside any stack: its base and mergeable state, read back from GitHub."""
    pr = created_pr(url, "baseRefName,mergeable")
    return MERGE % (pr["baseRefName"], pr["mergeable"])


def references_refusal(closed, pr):
    """Why the PR's closing references aren't exactly the issues the body closes (`closed`, which may be none), in
    any order, or None. A PR with none that set_status.queued_prs lists for each closed issue (an
    open PR queued on another open PR, whose body closes it) is accepted too: GitHub fills closingIssuesReferences
    only for PRs based on the default branch."""
    found = ["%s/%s#%d" % (ref["repository"]["owner"]["login"], ref["repository"]["name"], ref["number"])
             for ref in pr["closingIssuesReferences"]]
    if sorted(found) == sorted("%s#%d" % (set_status.REPOSITORY, number) for number in closed):
        return None
    if not found and all(pr["number"] in set_status.queued_prs(number) for number in closed):
        return None
    return "PR #%d closes [%s], not exactly [%s]" % (pr["number"], ", ".join(found),
                                                     ", ".join("#%d" % number for number in closed))


def review_threads(pr_number):
    """The PR's unresolved review threads, as reviewThreads nodes, read page by page through pageInfo until GitHub
    says there is no next page (the REST review comments have no resolved flag). A page whose hasNextPage isn't a
    boolean, or that has a next page with no cursor or with a cursor this read was already given, is a Failure: every
    cursor is kept, so A → A and A → B → A both stop before A is requested a second time."""
    owner, _, name = set_status.REPOSITORY.partition("/")
    nodes, after, seen = [], [], set()
    while True:
        value = set_status.gh("api", "graphql", "-f", "query=" + THREAD_QUERY, "-f", "owner=" + owner,
                              "-f", "name=" + name, "-F", "number=%d" % pr_number, *after)[
            "data"]["repository"]["pullRequest"]["reviewThreads"]
        if not isinstance(value["nodes"], list):
            raise TypeError("review threads of PR #%d" % pr_number)
        nodes += value["nodes"]
        more, cursor = value["pageInfo"]["hasNextPage"], value["pageInfo"]["endCursor"]
        if not isinstance(more, bool):
            raise set_status.Failure("gh api graphql gave a review-thread hasNextPage that isn't a boolean on PR #%d"
                                     % pr_number)
        if not more:
            return [node for node in nodes if not node["isResolved"]]
        if not (isinstance(cursor, str) and cursor):
            raise set_status.Failure("the review-thread read of PR #%d has another page but no cursor to read it with"
                                     % pr_number)
        if cursor in seen:
            raise set_status.Failure("gh api graphql gave review-thread cursor %s twice on PR #%d"
                                     % (cursor, pr_number))
        seen.add(cursor)
        after = ["-f", "after=" + cursor]


def thread_heading(thread):
    """A thread's path, line and first comment's author (ruling N3). An outdated thread, whose line is null, shows its
    original line; a file thread has neither; a deleted author, which GitHub gives no author, is ghost."""
    comment = thread["comments"]["nodes"][0]
    author = "ghost" if comment["author"] is None else comment["author"]["login"]
    if thread["line"] is not None:
        return "- %s:%d by %s:" % (thread["path"], thread["line"], author)
    if thread["originalLine"] is not None:
        return "- %s:%d (outdated) by %s:" % (thread["path"], thread["originalLine"], author)
    return "- %s by %s:" % (thread["path"], author)


def thread_lines(pr_number, threads):
    """The lines printed for the PR's unresolved threads: none without any, otherwise a count, then each thread's
    heading and its first comment's body, indented (ruling N3)."""
    if not threads:
        return []
    lines = ["PR #%d has %d unresolved review thread%s:" % (pr_number, len(threads), "" if len(threads) == 1 else "s")]
    for thread in threads:
        lines.append(thread_heading(thread))
        lines += ["    " + line for line in thread["comments"]["nodes"][0]["body"].splitlines()]
    return lines


def refused(reason):
    print("Refused: %s; no PR was created." % reason, file=sys.stderr)
    return 2


# GitHub fills closingIssuesReferences a moment after a PR is opened. The readback waits this long, in turn, for them.
READBACK_WAITS = (2, 4, 8, 16)


def settled_pr(url, closed, read=None, refusal=None, sleep=time.sleep):
    """The created PR, read again while its body closes an issue and GitHub lists no closing reference yet."""
    read, refusal = read or created_pr, refusal or references_refusal
    pr = read(url)
    for wait in READBACK_WAITS:
        if not closed or pr["closingIssuesReferences"] or refusal(closed, pr) is None:
            break
        sleep(wait)
        pr = read(url)
    return pr


def open_pr(number, title, body, body_file):
    closed = set_status.closed_issues(body)
    reason = (set_status.closing_refusal(body) or reference_refusal(number, body, closed) or task_refusal(number)
              or extras_refusal(number, closed) or branch_refusal(number))
    if reason:
        return refused(reason)
    out = stack_view()
    url, message, merge = existing_pr(out), FOUND, None
    if url is None:
        (url, reason), message = new_pr(out, title, body_file), OPENED
        if reason:
            return refused(reason)
        if out is None:
            merge = merge_state(url)
    pr = settled_pr(url, closed)
    print(message % (pr["number"], number, url))
    if merge:
        print(merge)
    reason = references_refusal(closed, pr)
    if reason:
        print("open-pr: %s; PR #%d was left open." % (reason, pr["number"]), file=sys.stderr)
        return 4
    lines = thread_lines(pr["number"], review_threads(pr["number"]))
    if lines:
        print("\n".join(lines))
    return 0


def review_refusal(title, body):
    """Why a performance review can't open this PR, or None: its title starts with REVIEW_TITLE and its body has no
    closing keyword (team-performance-review step 8)."""
    if not title.startswith(REVIEW_TITLE):
        return "a review PR's title starts with %r" % REVIEW_TITLE
    found = [" ".join(match.group(0).split()) for match in set_status.CLOSING.finditer(body)]
    if found:
        return "a review PR's body has no closing keyword (%s)" % ", ".join(found)
    return None


def open_review_pr(title, body, body_file):
    """Open the PR of a performance review, which has no issue: no stack, no closing read-back, no Status. A branch
    that already has an open or merged PR gets no new one, so a rerun after a failed gh call is safe."""
    reason = review_refusal(title, body)
    if reason:
        return refused(reason)
    url, message, merge = existing_pr(None), REVIEW_FOUND, None
    if url is None:
        (url, reason), message = main_pr(title, body_file), REVIEW_OPENED
        if reason:
            return refused(reason)
        merge = merge_state(url)
    print(message % (created_pr(url)["number"], url))
    if merge:
        print(merge)
    return 0


def base_option(args):
    """(args without one `--base <branch>` or `--base=<branch>` option, whether one was given). Only an argument list
    longer than the three positionals has one, so a title spelled like the option stays a title."""
    for i, arg in enumerate(args if len(args) > 3 else ()):
        if arg == "--base":
            return args[:i] + args[i + 2:], True
        if arg.startswith("--base="):
            return args[:i] + args[i + 1:], True
    return args, False


def base_refusal():
    """A base option is refused on a stacked branch, with exit 2; outside any stack it is an unknown
    argument, which prints the usage and exits 1, as before the stack path."""
    if stack_view() is None:
        print(USAGE, file=sys.stderr)
        return 1
    return refused(BASE)


def main(args):
    args, base = base_option(args)
    if len(args) == 3 and args[0] != REVIEW_OPTION and (
            re.fullmatch(r"[0-9]{10,}", args[0]) or any(c.isdigit() and not c.isascii() for c in args[0])):
        print("open-pr: the task number must be at most nine ASCII digits", file=sys.stderr)
        return 1
    review = args[:1] == [REVIEW_OPTION] and not base
    if len(args) != 3 or not (review or re.fullmatch(r"[1-9][0-9]*", args[0])) or args[2] == "-":
        print(USAGE, file=sys.stderr)
        return 1
    if set_status.PROJECT_ERROR:
        return refused(set_status.PROJECT_ERROR)
    try:
        mode = os.stat(args[2]).st_mode
    except OSError:
        mode = None  # missing or unreachable: read_source refuses it in one line
    if mode is not None and not stat.S_ISREG(mode):
        print("open-pr: can't read %r: not a regular file" % args[2], file=sys.stderr)
        return 1
    try:
        body = state.read_source(args[2])
    except state.UsageError as error:
        print("open-pr: %s" % error, file=sys.stderr)
        return 1
    if review:
        return set_status.reported("open-pr", lambda: open_review_pr(args[1], body, args[2]),
                                   (KeyError, TypeError, AttributeError, IndexError))
    if base:
        return set_status.reported("open-pr", base_refusal)
    return set_status.reported("open-pr", lambda: open_pr(int(args[0]), args[1], body, args[2]),
                               (KeyError, TypeError, AttributeError, IndexError))


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        print("open-pr: interrupted", file=sys.stderr)
        sys.exit(130)
