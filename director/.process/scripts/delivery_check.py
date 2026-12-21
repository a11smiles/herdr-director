"""Check a task PR's delivery text and commit messages before it is set Complete. Run through
delivery-check.sh.

The PR is read with `gh pr view <pr> --repo <registered-repository>` (body, head branch, head commit and
closingIssuesReferences); its head branch must be `issue-<n>-<name>`. Its commits and their messages come from git,
never from gh's commits list, which holds only the oldest 100. The task is the issue the PR closes: its one
closingIssuesReferences entry, or for a queued PR, which has none, the one closing keyword on its body's own
closing line (set_status.closing_lines); any other count is a problem, and the branch's number is never used (a task branch may carry its parent's). The task's REST
issue gives its Lane line and parent. Commits named in the body are looked up with git in the current folder, which must hold the PR's head commit.
Before any other check, each issue the PR names as its own task must be of the issue type Task: its closing
target (above), and each `Refs #<n>` issue that isn't a parent reference (an ancestor, by the parent chain, of a Task
the PR names). One line is printed for each that isn't, `PR #<pr>: #<n> is a <Type>; PRs are opened only against
Tasks: ...` (naming the type and the Task path; an issue with no type says so), and the run exits 2 at once; an
issue type that can't be read exits 3. Then one line is printed for each problem:
- the body has no `Head: <sha>` line, or a Head SHA that isn't the PR's head commit;
- a SHA in the body (7 to 40 lowercase hex digits) isn't a commit here (unless it is all digits, a number), or isn't
  an ancestor of the head, unless it is a merge commit in main's history (main's head from `gh api`);
- the body holds an absolute local path (/Users/, /private/, /tmp/), a file:/// URL's included;
- the body doesn't hold exactly one closing keyword, for the task, on its own closing line (set_status.body_refusal and
  closing_lines); the message names the line it counted and the rule, rule 7 of
  .process/workflows/branching-and-queue.md, "One PR, one task";
- the body has no `Lane:` line matching the task's, or no `Refs #<parent>` line when the task has a parent;
- a commit message of the PR's own has no `Lane:` line matching the task's, no `Refs #<task>` line, or holds a
  closing keyword. Its own commits are those in its head that git can't reach from main's head. Other open PRs,
  including trains containing this task, never exclude its commits. A commit that would be blamed is first
  compared, by `git patch-id --stable`, with commits git reaches from main's head but not from this PR's:
  one whose patch matches is main's, such as the old commit
  of a PR whose history was rebuilt, and needs no Lane or Refs line; its closing keyword is still checked. A merge
  commit matches by its first-parent diff, taken from the matching first parent (carried). A merge of main that adds
  nothing beyond its parents (main_update), as GitHub's "Update branch" makes, needs no Lane or Refs line. Every
  other commit is checked.

The PR's comments are read on every run (`gh api --paginate --slurp`). The product owner may exempt a commit's
missing `Refs #<task>` line, or missing or mismatched `Lane:` line, with an exact entry in a PR comment by the account
in productOwnerLogin of the `.process/project.json` at main's head (`git show`, never the PR's head or the current
folder, so a PR can't name itself the owner; with no productOwnerLogin there, each candidate comment is ignored and no
exemption applies). The format, with a valid and an invalid example, is in .process/project/delivery-exemptions.md. An exempt problem is still printed, as `exempt (approved <comment url>): <problem>`; an accepted entry that
exempted nothing is printed as `unused exemption (<url>): <entry>`, a comment by another account as `ignored
exemption <url> by <login>: ...`, and a comment or entry that is refused as `refused exemption ...`. These lines
come first, each problem in order, then the unused entries.

With `--red <sha> -- <test-command>...`, for a behavior change, the red commit is checked too:
- it must be one of the PR's commits, with a next commit (the first green) that it is an ancestor of;
- each production file it changes (any path but a test file, TEST_PATH) must be a stub: a file the green commit
  changes too;
- in a scratch worktree (in TMPDIR, removed on every exit, an interrupt included), the command, run as given with no
  shell from the worktree's root, must exit non-zero at the red commit with no build error, AttributeError,
  NameError or ImportError (ModuleNotFoundError included) in its output (NOT_RED), and exit 0 at the head. An
  exception name quoted by an assertion is no such error. Headers and chaining words alone do not end the quote.
  A complete separate failure traceback is checked as a test error. A complete chained or caused traceback after
  an assertion is refused as ambiguous red failure evidence: captured text cannot distinguish it from a quote.

Exit codes: 0 no problem found, or every problem exempt (the last line is the pass line); 1 bad arguments; 2 one or
more problems that aren't exempt, or a head branch that isn't `issue-<n>-<name>`, a PR that closes no single task, or a
task with no Lane line; 3 a gh or git call failed or returned unexpected output (the PR's comments included: nothing is
then exempt), main's project.json can't be read or holds no valid productOwnerLogin, the head commit or main's head
isn't in this repository (a stale clone; fetch it), or the test command can't be run; 130 interrupted.
"""
import collections
import json
import hashlib
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import set_status  # noqa: E402  (gh, body_refusal, CLOSING, Failure and reported; python3 -I leaves this folder off sys.path)

USAGE = "usage: delivery-check.sh <pr-number> [--red <red-sha> -- <test-command>...]"
#: PRs are opened only against issues of the type Task. TASK_ONLY_RULE names the one rule's place (the other
# documents point to it), and TASK_PATHS the Task path for each other type (any other type: a Task under it).
TASK_TYPE = "Task"
TASK_ONLY_RULE = '.process/workflows/branching-and-queue.md, rule 7, "One PR, one task"'
TASK_PATHS = {"Feature": "a Task under the Requirement", "Requirement": "a Task under the Requirement",
              "Bug": "a Task under the Bug", "Question": "the Task the Question belongs to"}
CONTROL = re.compile("[\\x00-\\x1f\\x7f-\\x9f\\u2028\\u2029]")  # a control character or line separator


def plain(text):
    """The text with each control character or line separator replaced by a space, so it stays on one line."""
    return CONTROL.sub(" ", text)
# A test file: in a test or tests folder or a *.Tests project, or named *.test.*, *.spec.* or test_*.py; anything else
# the red commit changes is a production file.
TEST_PATH = re.compile(r"(?:^|/)(?:tests?|[^/]*\.Tests)/|\.(?:test|spec)\.[^/]+$|(?:^|/)test_[^/]*\.py$")
# A red run must fail on its assertions, not on a build or import error: a line that starts with the exception's name,
# as a Python traceback ends, or with "Build FAILED"; or a line whose first word is a file (with an optional
# (line,column)) followed by ": error <code>:", a compiler, MSBuild, .NET SDK or NuGet error. The words elsewhere (a
# test's name or arguments, prose) are only mentions. The last group that took part is the error found.
NOT_RED = re.compile(r"(?m)^(AttributeError|NameError|ImportError|ModuleNotFoundError|Build FAILED)"
                     r"|^[ \t]*[^\s'\"(]+(?:\([0-9,]+\))? ?: (error (?:CS|MSB|NETSDK|NU|TS)[0-9]+)(?=:)")
# A boundary needs a subsequent traceback with a frame and an exception, not merely a quoted header or rule.
# A printed AssertionError before any traceback must not hide the command's own subsequent traceback (R1).
ASSERTION = re.compile(r"^AssertionError\b")
BOUNDARY = re.compile(r"^(?:ERROR|FAIL): |^={5,}$|^-{5,}$")
CHAINING = {"During handling of the above exception, another exception occurred:",
            "The above exception was the direct cause of the following exception:"}
TRACEBACK = "Traceback (most recent call last):"
FRAME = re.compile(r'^  File ".+", line [0-9]+(?:, in .+)?$')
AMBIGUOUS = "ambiguous red failure evidence"
FIELDS = "number,body,headRefName,headRefOid,closingIssuesReferences"
def owner_branch_endpoint():
    from urllib.parse import quote
    # set_status reports any invalid or unreadable project before the first remote call.
    if set_status.PROJECT_ERROR:
        return None
    with open(set_status.PROJECT_FILE, encoding="utf-8") as source:
        project = json.load(source)
    if os.path.isfile(os.path.join(os.path.dirname(__file__), "..", "config.json")):
        from train_project import effective_project
        project = effective_project(project)
    branch = project.get("repository", {}).get("defaultBranch", "main")
    return "repos/%s/branches/%s" % (set_status.REPOSITORY, quote(branch, safe=""))


MAIN_HEAD = owner_branch_endpoint()
TASK_BRANCH = re.compile(r"issue-([1-9][0-9]*)-.+")
# A line's start, with an optional list bullet, before a field name.
LINE = r"(?m)^[ \t]*(?:[-*][ \t]+)?"
HEAD = re.compile(LINE + r"Head:[ \t]*`?([0-9a-f]{7,40})(?![0-9A-Za-z_])")
LANE = re.compile(LINE + r"Lane:[ \t]*([A-Za-z]+)")
REFS = re.compile(LINE + r"Refs[ \t]+#([0-9]+)")
INDENTED_CODE = re.compile(r" {4}| *\t")  # a line indented four or more spaces, or by a tab, is code
# A SHA stands alone: no word character or hyphen joined to either end, so a name such as database-72-sql-295922e6
# isn't one; backticks, spaces and parentheses around it are fine. A run of digits only is a SHA only when it names a
# commit (sha_problems).
SHA = re.compile(r"(?<![0-9A-Za-z_-])[0-9a-f]{7,40}(?![0-9A-Za-z_-])")
# An absolute path: not part of a relative path or a URL's host path, but a file:/// URL's path is one.
LOCAL_PATH = re.compile(r"(?<![\w.])(?<![\w.]/)/(?:Users|private|tmp)/\S*")
# The diff options of every patch-id: the same patch whatever the user's or repository's configuration.
PATCH = ("-p", "--no-renames", "--no-color", "--no-textconv")
PASSED = "PR #%d: no delivery problems found (head %s)"
# The product owner's exemption comment (.process/project/delivery-exemptions.md): its heading, the closing line of its
# block of entries, the quote with its received-by time, a link, and an entry, which names one commit and one
# per-commit check (a missing Refs #<task> line, or a missing or mismatched Lane line) and is nothing else.
# The heading's text and the two exemptable entry forms, as a person reads them, are this file's alone: a script
# that writes the comment or names the forms takes them from here.
EXEMPTION_HEADING_TEXT = "Product-owner delivery exemption"
WIKI_ENTRY_LABEL = "**Wiki entry:**"
EXEMPT_LINES_FIELD = "Exempt lines"
EXEMPT_LINES_LABEL = "**" + EXEMPT_LINES_FIELD + ":**"
MISSING_WIKI_LINK = "no " + WIKI_ENTRY_LABEL + " line outside the fenced block"
FENCE = "```"
EXEMPTABLE_FORMS = ("commit <8 hex digits> has no Refs #<task> line", "commit <8 hex digits> has no Lane: <Lane> line")
EXEMPTION_HEADING = re.compile(r"#{1,6}[ \t]+" + re.escape(EXEMPTION_HEADING_TEXT) + r"[ \t]*")
FENCE_CLOSE = re.compile(r"`{3,}[ \t]*")
QUOTE = re.compile(r'"[^"\n]+",? received by (?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9] EST')
LINK = re.compile(r"https://\S+")
# A line that points at the exemption's wiki entry (the wiki link check). Its URL is context, never the
# comment's own link: the wiki grants nothing, so parse_exemption leaves every line that starts with the label out when
# it looks for the link, whatever the value after the label is (group 1; the wiki check judges it).
WIKI_ENTRY = re.compile(re.escape(WIKI_ENTRY_LABEL) + r"(.*)")
ENTRY = re.compile(r"commit ([0-9a-f]{8}) has no (?:Refs #[1-9][0-9]*|Lane: [A-Za-z]+) line")
REPORT_APPLIED = re.compile(r"exempt \(approved (\S+)\): (.*)")
REPORT_UNUSED = re.compile(r"unused exemption \((\S+)\): (.*)")
REPORT_REFUSED_ENTRY = re.compile(r"refused exemption entry \((\S+)\): (.*)")
REPORT_COMMENT = re.compile(r"(ignored|refused) exemption (\S+) by (.*)")
REFUSED_ENTRY_LINE = "refused exemption entry (%s): %s"
DROP_MARKER = re.compile(r"<!-- verify-train head=([0-9a-f]{40}) train=(\S+) problems=([0-9a-f]{8}) -->")
QUESTION_QUERY = """query ExemptionQuestion($owner: String!, $name: String!, $number: Int!, $endCursor: String) {
  repository(owner: $owner, name: $name) { issue(number: $number) {
    body lastEditedAt updatedAt title issueType { name } repository { nameWithOwner }
    comments(first: 100, after: $endCursor) {
      nodes { body author { login } createdAt updatedAt url }
      pageInfo { hasNextPage endCursor }
    }
  } }
}"""
QuestionSnapshot = collections.namedtuple("QuestionSnapshot", "repository title kind body last_edited comments")
NOT_OWN = ("the PR head %s is reachable from main's head, so PR #%d has no commits "
           "of its own to check")
NO_TASK = ("PR #%d closes no single " + (set_status.REPOSITORY or "repository") + " task: closingIssuesReferences lists %d and the body has %d "
           "closing keywords; it needs exactly one, such as Closes #<task>; " + set_status.ONE_TASK_RULE)


def git(*args):
    """The finished `git <args>` run in the current folder, output as text with replacement characters."""
    return subprocess.run(["git", *args], capture_output=True, text=True, errors="replace")


def is_commit(sha):
    """Whether git in the current folder has a commit named `sha`."""
    return git("rev-parse", "--verify", "--quiet", sha + "^{commit}").returncode == 0


def is_ancestor(commit, head):
    """Whether `commit` is an ancestor of `head` (or is `head`); any git failure other than "no" is a Failure, with
    git's stderr on one line."""
    done = git("merge-base", "--is-ancestor", commit, head)
    if done.returncode not in (0, 1):
        raise set_status.Failure("git merge-base failed (exit %d): %s" % (done.returncode, " ".join(done.stderr.split())))
    return done.returncode == 0


def head_tree(sha, head):
    """Whether `sha` names the tree of the head or of a commit before it. A record may cite the tree two heads
    share to show that nothing changed between them; that names what was delivered and is no stray commit."""
    done = git("rev-parse", "--verify", "--quiet", sha + "^{tree}")
    return done.returncode == 0 and done.stdout.strip() in git("log", "--format=%T", "-n", "1000", head).stdout.split()


def main_merge(sha, main_head):
    """Whether `sha` is a merge commit (two or more parents) in main's history."""
    parents = git("rev-list", "--parents", "-n", "1", sha).stdout.split()
    return len(parents) > 2 and is_ancestor(sha, main_head)


# A missing Lane, Refs or Head line is a gap in the record, not in the delivered work.
RECORD_GAP = re.compile(r"commit [0-9a-f]{8} has no (?:Refs #[1-9][0-9]*|Lane: [A-Za-z]+) line"
                        r"|the body has no (?:Head: <sha>|Lane: [A-Za-z]+|Refs #[1-9][0-9]*) line")
TOLERATED = "tolerated record gap: %s"


def head_problems(body, head):
    """The body's Head line problems: none, or a SHA that isn't the head commit."""
    found = HEAD.findall(body)
    if not found:
        return ["the body has no Head: <sha> line"]
    return ["the body's Head: %s isn't the PR head %s" % (sha, head) for sha in found if not head.startswith(sha)]


def recorded_id(token):
    """A token that is, or starts, a Governor ruling id the process recorded for this Task (PROCESS_RECORDED_IDS)."""
    return len(token) >= 7 and any(known.startswith(token) for known in os.environ.get("PROCESS_RECORDED_IDS", "").split(","))


def sha_problems(body, head, main_head):
    """A problem for each SHA in the body that isn't a commit here, or isn't an ancestor of the head and isn't a merge
    commit in the history of main's head `main_head`."""
    problems = []
    for sha in dict.fromkeys(SHA.findall(body)):
        if not is_commit(sha):
            # a number such as 1234567 is only a SHA when it names a commit
            if not sha.isdigit() and not recorded_id(sha) and not head_tree(sha, head):
                problems.append("the body names %s, which isn't a commit in this repository" % sha)
            continue
        if is_ancestor(sha, head):
            continue
        if not main_merge(sha, main_head):
            problems.append("the body names %s, which isn't an ancestor of the head %s" % (sha, head))
    return problems


def text_problems(task, lane, parent, body):
    """The body's local paths, closing keywords, Lane line and parent's Refs line problems."""
    problems = ["the body holds a local path: %s" % path for path in LOCAL_PATH.findall(body)]
    refusal = set_status.body_refusal(task, body)
    if refusal:
        problems.append(refusal)
    if lane not in LANE.findall(body):
        problems.append("the body has no Lane: %s line" % lane)
    if parent is not None and str(parent) not in REFS.findall(body):
        problems.append("the body has no Refs #%d line" % parent)
    return problems


def own_commits(head, main_head):
    """The PR's own commits, oldest first, each {"oid", "message"} (its full message): those in its head that git
    can't reach from validated main's head `main_head`. They come from git, never from gh's commits list, which
    holds only the oldest 100. Open PR ancestry never removes task commits or exempts foreign metadata.
    Missing required main/head history or any other git failure raises Failure."""
    fields = git_ok("log", "--reverse", "--format=%H%x00%B%x00", head, "--not", main_head).split("\0")
    return [{"oid": oid.strip(), "message": message} for oid, message in zip(fields[0::2], fields[1::2])]


def commit_problems(task, lane, commit, fields=True):
    """The commit message's Lane, Refs (only when `fields`) and closing-keyword problems, each starting with the
    commit's short SHA."""
    message = commit["message"]
    name = "commit %s" % commit["oid"][:8]
    problems = []
    if fields and lane not in LANE.findall(message):
        problems.append("%s has no Lane: %s line" % (name, lane))
    if fields and str(task) not in REFS.findall(message):
        problems.append("%s has no Refs #%d line" % (name, task))
    if set_status.CLOSING.search(message):
        problems.append("%s holds a closing keyword; use Refs #%d" % (name, task))
    return problems


def git_ok(*args, stdin=None):
    """`git <args>`'s stdout, run in the current folder with `stdin` as its input; a failure is a Failure, with git's
    stderr on one line."""
    done = subprocess.run(["git", *args], input=stdin, capture_output=True, text=True, errors="replace")
    if done.returncode != 0:
        raise set_status.Failure("git %s failed (exit %d): %s" % (args[0], done.returncode,
                                                                    " ".join(done.stderr.split())))
    return done.stdout


def main_update(oid, main_head):
    """Whether the commit `oid` is a merge of main into the branch, as GitHub's "Update branch" makes: two parents,
    the second reachable from main's head `main_head`, and nothing added beyond its parents (an empty
    remerge-diff)."""
    parents = git_ok("rev-list", "--parents", "-n", "1", oid).split()
    if len(parents) != 3 or not is_ancestor(parents[2], main_head):
        return False
    return not git_ok("show", "--remerge-diff", "--format=", "--no-color", "--no-ext-diff", oid).strip()


def patch_ids(*revisions):
    """{commit: patch-id} (`git patch-id --stable`) for the commits git log lists for `revisions`, a merge commit's
    taken from its first-parent diff; a commit with an empty diff has none. No renames, colors or text conversions,
    whatever the configuration."""
    log = git_ok("log", "--format=%H", "--diff-merges=first-parent", *PATCH, *revisions)
    return {oid: patch for patch, oid in (line.split() for line in
                                          git_ok("patch-id", "--stable", stdin=log).splitlines())}


def diff_patch_id(old, new):
    """The patch-id of the diff from commit `old` to commit `new`, or None when they have the same content."""
    found = git_ok("patch-id", "--stable", stdin=git_ok("diff-tree", *PATCH, old, new)).split()
    return found[0] if found else None


def elsewhere(head, main_head):
    """The commits git reaches from main's head `main_head`, but not from the PR head `head`:
    (their patch-ids, as patch_ids gives them, the set of those patch-ids, and
    {commit: its first parent}; every such commit has a parent, as a PR shares main's history)."""
    revisions = (main_head, "--not", head)
    ids = patch_ids(*revisions)
    firsts = dict(line.split()[:2] for line in git_ok("rev-list", "--min-parents=1", "--parents",
                                                      *revisions).splitlines())
    return ids, set(ids.values()), firsts


def carried(oid, found):
    """Whether the commit `oid` is equivalent to main's work, as `found` (elsewhere) holds main's commits: its
    patch-id is one of theirs; or, for a merge commit, one of their commits (a merge, or a squash of one) has a first
    parent with the patch-id of `oid`'s first parent, and the diff from that first parent to `oid` has the commit's own
    patch-id (its first-parent diff). A rebuilt PR's old merge is so matched with its new one, although their first
    parents differ."""
    ids, values, firsts = found
    parents = git_ok("rev-list", "--parents", "-n", "1", oid).split()
    if len(parents) < 3:
        own = patch_ids("-n", "1", oid).get(oid)
        return own is not None and own in values

    def patch_id(commit):
        return ids[commit] if commit in ids else patch_ids("-n", "1", commit).get(commit)

    first = patch_id(parents[1])
    if first is None:
        return False
    return any(other in ids and patch_id(other_first) == first and diff_patch_id(other_first, oid) == ids[other]
               for other, other_first in firsts.items())


def parent_number(record):
    """The task's parent issue number, or None when it has none."""
    url = record.get("parent_issue_url")
    if url is None:
        return None
    match = re.fullmatch(r"https://api\.github\.com/repos/%s/issues/([1-9][0-9]*)"
                         % re.escape(set_status.REPOSITORY), url)
    if not match:
        raise set_status.Failure("#%d's parent %s is outside %s" % (record["number"], url, set_status.REPOSITORY))
    return int(match.group(1))


def changed_files(commit):
    """The paths `commit` changes, against its first parent."""
    done = git("diff-tree", "--no-commit-id", "--name-only", "-r", "--root", commit)
    if done.returncode != 0:
        raise set_status.Failure("git diff-tree failed (exit %d): %s" % (done.returncode, " ".join(done.stderr.split())))
    return done.stdout.splitlines()


def order_problems(red, commits):
    """The red commit's place problems: it must be one of the PR's own commits (`commits`, oldest first, as
    own_commits gives them), with a next commit (the first green) that
    it is an ancestor of, and each production file it changes must be a stub the green commit changes too. Returns
    (problems, the green commit or None)."""
    oids = [commit["oid"] for commit in commits]
    index = next((index for index, oid in enumerate(oids) if oid.startswith(red)), None)
    if index is None:
        return ["the red commit %s isn't one of the PR's commits" % red], None
    if index + 1 == len(oids):
        return ["the red commit %s has no green commit after it" % red], None
    green = oids[index + 1]
    if not is_ancestor(oids[index], green):
        return ["the red commit %s isn't an ancestor of the first green commit %s" % (red, green)], green
    stubs = set(changed_files(green))
    return ["the red commit %s changes %s, a production file the green commit %s doesn't change (not a stub)"
            % (red, path, green) for path in changed_files(oids[index]) if not TEST_PATH.search(path)
            and path not in stubs], green


def run_at(tree, commit, command):
    """(exit code, output) of `command` run in the scratch worktree `tree`, checked out at `commit`."""
    done = subprocess.run(["git", "-C", tree, "checkout", "-q", "--detach", commit], capture_output=True, text=True,
                          errors="replace")
    if done.returncode != 0:
        raise set_status.Failure("git checkout failed (exit %d): %s" % (done.returncode, " ".join(done.stderr.split())))
    try:
        done = subprocess.run(command, cwd=tree, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, errors="replace")
    except OSError as error:
        raise set_status.Failure("can't run the test command: %s" % error)
    return done.returncode, done.stdout


def not_red(output):
    """Ordered unique error/ambiguity diagnoses, in one forward pass without rescanning output suffixes.

    Assertion messages may quote headers, rules and ordinary tracebacks. Complete chains after a framed assertion
    are indistinguishable from quoted chains and get the approved ambiguity diagnosis, never a proven-error label.
    """
    found = []
    assertion = framed_assertion = has_frame = False
    boundary = traceback_mode = None
    for line in output.splitlines():
        if ASSERTION.match(line):
            assertion = True
            framed_assertion = framed_assertion or (traceback_mode is not None and has_frame)
            boundary = traceback_mode = None
            continue
        if BOUNDARY.match(line):
            boundary, traceback_mode = "separate", None
            continue
        if line in CHAINING:
            boundary, traceback_mode = "chain", None
            continue
        if line == TRACEBACK:
            if not assertion or not framed_assertion or boundary == "separate":
                traceback_mode = "error"
            else:
                traceback_mode = "ambiguous" if boundary == "chain" else "quoted"
            has_frame, boundary = False, None
            continue
        if line.strip():
            boundary = None
        if traceback_mode is not None and FRAME.match(line):
            has_frame = True
            continue
        match = NOT_RED.match(line)
        if match:
            error = match.group(match.lastindex)
            if match.group(1) in (None, "Build FAILED"):
                found.append(error)
            elif traceback_mode is not None and has_frame:
                if traceback_mode == "ambiguous":
                    found.append(AMBIGUOUS)
                elif traceback_mode == "error":
                    found.append(error)
                    assertion = framed_assertion = False
            elif not assertion:
                found.append(error)
            traceback_mode, has_frame = None, False
        elif line and not line.startswith((" ", "\t")):
            traceback_mode, has_frame = None, False
    return list(dict.fromkeys(found))


def run_problems(red, head, command):
    """The red must fail without build/import errors or ambiguous assertion evidence; the head must pass.
    The scratch worktree is removed on every exit, an interrupt included."""
    scratch = tempfile.mkdtemp(prefix="delivery-check-")
    # The worktree is named after its unique scratch folder, so a git that an interrupted run left behind (a child of
    # `git worktree add`) never removes a later run's index lock.
    tree = os.path.join(scratch, os.path.basename(scratch))
    try:
        done = git("worktree", "add", "-q", "--detach", tree, head)
        if done.returncode != 0:
            raise set_status.Failure("git worktree add failed (exit %d): %s" % (
                done.returncode, " ".join(done.stderr.split())))
        problems = []
        code, output = run_at(tree, red, command)
        if code == 0:
            problems.append("the test command passed at the red commit %s; it must fail there" % red)
        problems += ["the test command's output at the red commit %s holds %s; the red must fail on its assertions"
                     % (red, error) for error in not_red(output)]
        code, _ = run_at(tree, head, command)
        if code != 0:
            problems.append("the test command failed at the head %s (exit %d)" % (head, code))
        return problems
    finally:
        git("worktree", "remove", "--force", "--force", tree)
        shutil.rmtree(scratch, ignore_errors=True)


def closing_keywords(body):
    """The CLOSING matches on the body's own closing lines (set_status.closing_lines), in order."""
    return [match for _, matches in set_status.closing_lines(body) for match in matches]


def closed_task(pr):
    """The issue the PR closes: its one closingIssuesReferences entry, or, when it has none (a queued PR), the
    one closing keyword on its body's own closing line (set_status.closing_lines, not queued_prs' whole-body
    rule); None for any other count, or for an
    issue outside set_status.REPOSITORY. Never the head branch's number: a task branch may carry its parent's
    (issue-173-membership-endpoint is)."""
    references, keywords = pr["closingIssuesReferences"], closing_keywords(pr["body"])
    if len(references) == 1:
        reference = references[0]
        repository = "%s/%s" % (reference["repository"]["owner"]["login"], reference["repository"]["name"])
        return reference["number"] if repository.casefold() == set_status.REPOSITORY.casefold() else None
    if not references and len(keywords) == 1:
        task = int(keywords[0].group("number") or keywords[0].group("url_number"))
        return task if set_status.closes_task(task, keywords[0]) else None
    return None


def read_comments(number):
    """Every comment of PR #number, oldest first, as `gh api --paginate --slurp` gives them (a list of pages, each a
    list of comment objects). Output of another shape, or a comment without a string html_url, a string or null body
    and an object or null user, is a Failure; so is any gh failure, on any page (nothing is then exempt)."""
    pages = set_status.gh("api", "repos/%s/issues/%d/comments" % (set_status.REPOSITORY, number), "--paginate",
                          "--slurp")
    if not isinstance(pages, list) or not all(isinstance(page, list) for page in pages):
        raise set_status.Failure("gh api returned PR #%d's comments in an unexpected shape" % number)
    comments = [comment for page in pages for comment in page]
    for comment in comments:
        if not (isinstance(comment, dict) and isinstance(comment.get("html_url"), str) and "body" in comment
                and isinstance(comment["body"], (str, type(None))) and "user" in comment
                and isinstance(comment["user"], (dict, type(None)))):
            raise set_status.Failure("gh api returned a comment of PR #%d in an unexpected shape" % number)
    return comments


def comment_digest(comment):
    """The fingerprint of the whole comment body and its last update."""
    body = comment["body"] or ""
    return hashlib.sha256(body.encode("utf-8")).hexdigest(), comment.get("updated_at") or ""


class QuestionChanged(Exception):
    def __init__(self):
        super().__init__("the Question changed during the read")


def read_question(number):
    """Read the Question and its answers together. Every page must have the first page's issue timestamps."""
    owner, name = set_status.REPOSITORY.split("/", 1)
    args = ["api", "graphql", "-f", "query=" + QUESTION_QUERY,
            "-f", "owner=" + owner, "-f", "name=" + name, "-F", "number=%d" % number]
    first, cursor, comments, seen = None, None, [], set()
    while True:
        try:
            payload = set_status.gh(*args, *([] if cursor is None else ["-f", "endCursor=" + cursor]))
        except set_status.NotFound:
            if first is None:
                return None
            raise QuestionChanged() from None
        if payload.get("errors"):
            raise set_status.Failure("gh api graphql returned Question errors: " + json.dumps(payload["errors"])[:500])
        issue = payload["data"]["repository"]["issue"]
        if issue is None:
            if first is None:
                return None
            raise QuestionChanged()
        if first is None:
            first = issue
        elif (issue["lastEditedAt"], issue["updatedAt"]) != (first["lastEditedAt"], first["updatedAt"]):
            raise QuestionChanged()
        connection = issue["comments"]
        comments.extend(connection["nodes"])
        page = connection["pageInfo"]
        if not page["hasNextPage"]:
            break
        cursor = page["endCursor"]
        if not isinstance(cursor, str) or not cursor or cursor in seen:
            raise set_status.Failure("gh api graphql returned an invalid Question comment cursor")
        seen.add(cursor)
    return QuestionSnapshot(first["repository"]["nameWithOwner"], first["title"],
                            (first["issueType"] or {}).get("name"), first["body"], first["lastEditedAt"],
                            tuple(comments))


def opens_fence(line):
    return line.startswith(FENCE)


def closes_fence(line):
    return FENCE_CLOSE.fullmatch(line) is not None


def approval_quotes(text):
    return [match.group(0) for match in QUOTE.finditer(text)]


def is_source_link(text):
    return LINK.fullmatch(text) is not None


def has_source_link(text):
    return LINK.search(text) is not None


def split_exemption(body):
    """None when `body` is no exemption comment (its first non-blank line isn't the exemption heading); else
    (the entries, the outside lines): the non-blank lines of the first fenced block (none when it never closes), and
    every line outside it, carriage returns removed (delivery-exemptions.md)."""
    lines = body.replace("\r", "").split("\n")
    first = next((line for line in lines if line.strip()), "")
    if not EXEMPTION_HEADING.fullmatch(first):
        return None
    return split_block(lines)


def split_block(lines):
    """The nonblank lines inside the first complete fenced block and the lines outside it."""
    block, outside, state = [], [], "before"
    for line in lines:
        if state == "before" and opens_fence(line):
            state = "inside"
        elif state == "inside":
            if closes_fence(line):
                state = "after"
            else:
                block.append(line)
        else:
            outside.append(line)
    return [line for line in block if line.strip()] if state == "after" else [], outside


def question_entries(body):
    """The exact nonblank entries asked for in the Question's first fenced block."""
    return split_block((body or "").replace("\r", "").split("\n"))[0]


def parse_answer(body):
    """The exact approval quote and its explicitly selected entries, or None for an invalid answer."""
    lines = [line for line in (body or "").replace("\r", "").split("\n") if line.strip()]
    if lines == ["approved"]:
        return lines[0], None
    if len(lines) > 1 and lines[0] == "approved:":
        return lines[0], lines[1:]
    return None


def problem_key(problems):
    """The eight-digit fingerprint of the sorted problem or entry lines."""
    return hashlib.sha256("\n".join(sorted(problems)).encode("utf-8")).hexdigest()[:8]


def drop_marker(head, train, problems):
    """The task comment marker for one train, head and problem set."""
    return "<!-- verify-train head=%s train=%s problems=%s -->" % (head, train, problem_key(problems))


def read_drop_markers(body):
    """(head, train, problems key) tuples for the marker lines in a task comment."""
    return [match.groups() for line in (body or "").splitlines() if (match := DROP_MARKER.fullmatch(line))]


def parse_exemption(body):
    """None when `body` is no exemption comment; else (the entries, the missing parts): the non-blank lines of the
    first fenced block, and which of "exempt lines", "quote" and "link" the comment lacks (delivery-exemptions.md). A
    URL on a `**Wiki entry:**` line is never the link."""
    split = split_exemption(body)
    if split is None:
        return None
    entries, outside = split
    text = "\n".join(line for line in outside if not WIKI_ENTRY.fullmatch(line))
    missing = [part for part, found in (("exempt lines", entries), ("quote", approval_quotes(text)),
                                         ("link", has_source_link(text))) if not found]
    return entries, missing


def wiki_links(body, *, exact=False):
    """The wiki links outside the fenced block. For recording, accept only lines written in the canonical form."""
    split = split_exemption(body)
    if split is None:
        return []
    values = [match.group(1) for match in map(WIKI_ENTRY.fullmatch, split[1]) if match]
    return [raw.strip() for raw in values if not exact or raw == " " + raw.strip()]


class AmbiguousRefusal(str):
    """An ambiguous commit diagnostic with the entry retained separately from its explanation."""

    def __new__(cls, url, entry):
        result = super().__new__(cls, (REFUSED_ENTRY_LINE % (url, entry)) + ": ambiguous commit")
        result.url, result.entry = url, entry
        return result


class RefusedComment(str):
    """A whole-comment diagnostic with the entries that comment listed."""

    def __new__(cls, url, login, part, entries):
        result = super().__new__(cls, "refused exemption %s by %s: no %s" % (url, login, part))
        result.url, result.entries = url, tuple(entries)
        return result


def parse_report_line(line):
    """(kind, source comment URL, text) from an exemption report line, or None."""
    if isinstance(line, AmbiguousRefusal):
        return "refused", line.url, line.entry
    for kind, pattern in (("exempt", REPORT_APPLIED), ("unused", REPORT_UNUSED), ("refused", REPORT_REFUSED_ENTRY)):
        match = pattern.fullmatch(line)
        if match:
            return kind, match[1], match[2]
    match = REPORT_COMMENT.fullmatch(line)
    if match:
        return match[1], match[2], match[3]
    return None


def refusal_details(line):
    """Return the source URL, optional entry and reason of an ignored or refused line."""
    result = parse_report_line(line)
    if result is None:
        return None
    kind, url, text = result
    if kind not in {"ignored", "refused"}:
        return None
    if REPORT_COMMENT.fullmatch(line):
        return url, None, text.partition(": ")[2]
    reason = "refused entry: ambiguous commit" if isinstance(line, AmbiguousRefusal) else "refused entry"
    return url, text, reason


def whole_comment_notes(output, problems, refused):
    """Delivery-check's whole-comment refusals that concern no remaining problem and have no verify refusal."""
    current = set(problems)
    return [line for line in output if isinstance(line, RefusedComment) and line.url not in refused
            and current.isdisjoint(line.entries)]


def report_head(line):
    """The evaluated PR head when a status or problem line explicitly names it."""
    match = re.fullmatch(
        r"(?:PR #[0-9]+: no delivery problems found \(head ([0-9a-f]{40})\)|"
        r"the body's Head: [0-9a-f]+ isn't the PR head ([0-9a-f]{40})|"
        r"the body names [0-9a-f]+, which isn't an ancestor of the head ([0-9a-f]{40})|"
        r"the PR head ([0-9a-f]{40}) is reachable from main's head, so PR #[0-9]+ has no commits of its own to check)",
        line)
    return next((group for group in match.groups() if group), None) if match else None


def main_owner_login(main_head):
    """The product owner's login as `.process/project.json` at main's head names it, or None when it names none. The
    PR can't change main's head, so it can't name itself the owner; neither its head's nor the current folder's
    project.json is read. A git failure, or data that isn't a JSON object or holds a malformed login, is a Failure."""
    text = git_ok("show", main_head + ":.process/project.json")
    try:
        data = json.loads(text)
    except ValueError as error:
        raise set_status.Failure("main's project.json isn't JSON: %s" % error)
    return set_status.product_owner_login(data)


def exemption_report(problems, own_oids, comments, owner):
    """(lines, failing): how to print `problems` once the product owner's exemptions in `comments` are applied, and
    whether a problem remains. `problems` is a list of (text, oid): oid is the commit whose Lane or Refs line
    commit_problems blamed, or None for any other problem, which can never be exempt; `own_oids` are the PR's own
    commits at its head. An entry exempts a problem only when the text equals it exactly and the problem is of an
    own commit whose first eight hex digits it names. The lines are the ignored and refused ones, each problem (an
    exempt one as `exempt (approved <url>): <text>`), then the unused entries."""
    report, entries = [], []
    for comment in comments:
        parsed = parse_exemption(comment["body"] or "")
        if parsed is None:
            continue
        url, login = comment["html_url"], (comment["user"] or {}).get("login") or "ghost"
        if owner is None:
            report.append("ignored exemption %s by %s: main's project.json names no productOwnerLogin" % (url, login))
            continue
        if login != owner:
            report.append("ignored exemption %s by %s: not posted by %s" % (url, login, owner))
            continue
        found, missing = parsed
        report += [RefusedComment(url, login, part, found) for part in missing]
        if not missing:
            entries += [(url, entry) for entry in found]
    approved, unused = {}, []
    for url, entry in entries:
        match = ENTRY.fullmatch(entry)
        if not match:
            report.append(REFUSED_ENTRY_LINE % (url, entry))
            continue
        commits = [oid for oid in own_oids if oid[:8] == match.group(1)]
        if len(commits) > 1:
            report.append(AmbiguousRefusal(url, entry))
            continue
        hit = next((index for index, (text, oid) in enumerate(problems) if index not in approved and text == entry
                    and oid in commits), None)
        if hit is None:
            unused.append("unused exemption (%s): %s" % (url, entry))
        else:
            approved[hit] = url
    shown = ["exempt (approved %s): %s" % (approved[index], text) if index in approved else text
             for index, (text, _) in enumerate(problems)]
    return report + shown + unused, len(approved) < len(problems)


def read_issue(number, cwd=None):
    """Issue #number's REST record (set_status.ISSUES caches it for the run), read in `cwd` (default: the current
    folder)."""
    if number not in set_status.ISSUES:
        set_status.ISSUES[number] = set_status.gh("api", "repos/%s/issues/%d" % (set_status.REPOSITORY, number),
                                                  cwd=cwd)
    return set_status.ISSUES[number]


def type_of(number, issue):
    """The name of issue #number's GitHub issue type, or None when the record confirms it has none (`"type": null`).
    A record without a `type` key, or a type that isn't null or an object with a string name, can't be read: a
    Failure naming the issue (exit 3), never taken for a missing type."""
    if not isinstance(issue, dict) or "type" not in issue:
        raise set_status.Failure("#%d's issue type can't be read: the response has no type" % number)
    kind = issue["type"]
    if kind is None:
        return None
    if not isinstance(kind, dict) or not isinstance(kind.get("name"), str):
        raise set_status.Failure("#%d's issue type can't be read: %r isn't an issue type" % (number, kind))
    return kind["name"]


def task_type_refusal(number, issue):
    """Why a PR can't be opened against issue #number (its REST record `issue`), or None when its issue type is Task:
    PRs are opened only against Tasks, naming the type (or that it has none), the Task path and the rule's place
    (TASK_ONLY_RULE). A type that can't be read is a Failure (type_of)."""
    kind = type_of(number, issue)
    if kind == TASK_TYPE:
        return None
    if kind is not None:
        kind = plain(kind)  # an issue type's name is printed like a title: on one line
    if kind is None:
        return "#%d has no issue type; PRs are opened only against Tasks: open the PR against a Task (%s)" % (
            number, TASK_ONLY_RULE)
    return "#%d is a %s; PRs are opened only against Tasks: open the PR against %s (%s)" % (
        number, kind, TASK_PATHS.get(kind, "a Task under the %s" % kind), TASK_ONLY_RULE)


def closing_targets(pr):
    """The issues in this repository that the PR closes, in order and without repeats: each closingIssuesReferences
    entry (a queued PR has none), then each issue the body's own closing lines close (closing_keywords)."""
    numbers = [reference["number"] for reference in pr["closingIssuesReferences"]
               if ("%s/%s" % (reference["repository"]["owner"]["login"], reference["repository"]["name"])).casefold()
               == set_status.REPOSITORY.casefold()]
    numbers += [set_status.issue_number(match) for match in closing_keywords(pr["body"])]
    return list(dict.fromkeys(number for number in numbers if number is not None))


def refs_numbers(body):
    """The issue numbers of the body's `Refs #<n>` lines, in order: never a line inside a fenced code block
    (set_status.unfenced_lines) or one indented four or more spaces (indented code)."""
    matches = [REFS.match(line) for _, line in set_status.unfenced_lines(body) if not INDENTED_CODE.match(line)]
    return [int(match.group(1)) for match in matches if match]


def ancestors(number, cwd=None):
    """The issues above #number, nearest first, by its parent chain (one REST read per level)."""
    found = []
    parent = parent_number(read_issue(number, cwd))
    while parent is not None and parent not in found:
        found.append(parent)
        parent = parent_number(read_issue(parent, cwd))
    return found


def non_task_references(pr, cwd=None):
    """[(issue number, its type name or None), ...] for each issue the PR names as its own task that isn't a Task
: its closing targets (closing_targets), and each `Refs #<n>` issue that isn't a Task and isn't an ancestor
    of a Task the PR names, by Closes or by Refs, which is a parent reference, allowed whatever its type. The
    types come from one REST read per issue, and the ancestors from each anchor Task's parent chain; an unreadable
    type or read is a Failure. Never the branch's number."""
    closing = closing_targets(pr)
    refs = [number for number in dict.fromkeys(refs_numbers(pr["body"])) if number not in closing]
    kinds = {number: type_of(number, read_issue(number, cwd)) for number in closing + refs}
    anchors = [number for number, kind in kinds.items() if kind == TASK_TYPE]
    permitted = {above for anchor in anchors for above in ancestors(anchor, cwd)}
    return [(number, kinds[number]) for number in closing + refs
            if kinds[number] != TASK_TYPE and (number in closing or number not in permitted)]


def own_task_problems(pr, cwd=None):
    """One line for each issue the PR names as its own task that isn't a Task (non_task_references): the PR, the
    issue, its type and the Task path (task_type_refusal), or none."""
    return ["PR #%d: %s" % (pr["number"], task_type_refusal(number, read_issue(number, cwd)))
            for number, _ in non_task_references(pr, cwd)]


def check(number, red=None, command=None, expected_head=None, *, emit=print, capture_comments=None):
    pr = set_status.gh("pr", "view", str(number), "--repo", set_status.REPOSITORY, "--json", FIELDS)
    if expected_head is not None and pr["headRefOid"] != expected_head:
        emit("head moved from %s to %s" % (expected_head, pr["headRefOid"]))
        return 3
    typed = own_task_problems(pr)
    if typed:
        for line in typed:
            emit(line)
        return 2
    branch = TASK_BRANCH.fullmatch(pr["headRefName"])
    if not branch:
        emit("PR #%d's head branch %s names no task (issue-<task>-<name>)" % (number, pr["headRefName"]))
        return 2
    head, body = pr["headRefOid"], pr["body"]
    task = closed_task(pr)
    if task is None:
        emit(NO_TASK % (number, len(pr["closingIssuesReferences"]), len(closing_keywords(body))))
        return 2
    record = set_status.issue(task)
    lane = LANE.search(record["body"] or "")
    if not lane:
        emit("#%d has no Lane: line to check against" % task)
        return 2
    if not is_commit(head):
        raise set_status.Failure("the PR head %s isn't in this repository; fetch it" % head)
    main_head = set_status.gh("api", MAIN_HEAD)["commit"]["sha"]
    if not is_commit(main_head):
        # Without it, git would count main's whole history as the PR's own commits.
        raise set_status.Failure("main's head %s isn't in this repository; fetch it" % main_head)
    owner = main_owner_login(main_head)
    comments = read_comments(number)
    if capture_comments is not None:
        capture_comments([comment for comment in comments if owner is not None
                          and (comment["user"] or {}).get("login") == owner
                          and split_exemption(comment["body"] or "") is not None])
    problems = [(text, None) for text in head_problems(body, head) + sha_problems(body, head, main_head)]
    problems += [(text, None) for text in text_problems(task, lane.group(1), parent_number(record), body)]
    own = own_commits(head, main_head)
    if not any(commit["oid"] == head for commit in own):
        problems.append((NOT_OWN % (head[:8], number), None))
    found = None
    for commit in own:
        blame = commit_problems(task, lane.group(1), commit)
        if blame and main_update(commit["oid"], main_head):
            # A merge of main that adds nothing needs no Refs or Lane line.
            blame = commit_problems(task, lane.group(1), commit, fields=False)
        if blame:
            # Only a commit that would be blamed is compared with main's commits.
            found = found or elsewhere(head, main_head)
            if carried(commit["oid"], found):
                # Only its Lane and Refs lines are theirs; its closing keyword is still this PR's.
                blame = commit_problems(task, lane.group(1), commit, fields=False)
        problems += [(text, commit["oid"]) for text in blame]
    if red is not None:
        order, green = order_problems(red, own)
        problems += [(text, None) for text in order]
        if green is not None:
            problems += [(text, None) for text in run_problems(red, head, command)]
    tolerated = []
    if os.environ.get("PROCESS_DELIVERY_RECORDS") == "tolerate":
        # The broker finishes a delivery whose record keeping is incomplete and reports each gap for follow-up.
        tolerated = [text for text, _ in problems if RECORD_GAP.fullmatch(text)]
        problems = [(text, oid) for text, oid in problems if not RECORD_GAP.fullmatch(text)]
    lines, failing = exemption_report(problems, [commit["oid"] for commit in own], comments, owner)
    for line in [TOLERATED % text for text in tolerated] + lines:
        emit(line)
    if failing:
        return 2
    emit(PASSED % (number, head))
    return 0


def main(args):
    if not args or not re.fullmatch(r"[1-9][0-9]{0,8}", args[0]) or (len(args) > 1 and (
            len(args) < 5 or args[1] != "--red" or not re.fullmatch(r"[0-9a-f]{7,40}", args[2]) or args[3] != "--")):
        print(USAGE, file=sys.stderr)
        return 1
    red, command = (args[2], args[4:]) if len(args) > 1 else (None, None)
    # An interrupt always raises KeyboardInterrupt, so the scratch worktree is removed, even when the caller started
    # this script with SIGINT ignored (as a shell does for a background job).
    signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        return set_status.reported("delivery-check", lambda: check(int(args[0]), red, command),
                                   (KeyError, IndexError, TypeError, AttributeError))
    except KeyboardInterrupt:
        print("delivery-check: interrupted; the scratch worktree was removed", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
