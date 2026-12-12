"""commit-check: before a push, check each commit the branch has since the default branch, and the branch's pull
request body, for the delivery lines the process needs. It changes nothing.

Usage:
  commit-check [--base <ref>] [--branch <name>] [--body-file <file>] [<head>]
  commit-check --pre-push <remote> <url>        (git's pre-push hook arguments; the pushed refs arrive on stdin)

The first form checks <head> (default HEAD) as branch <name> (default: the checked-out branch). The commits are the
branch's own: those in <head> that the base doesn't reach, nor the head of any open PR created before this branch's PR
(every other open PR, with no PR yet), as the delivery check reads them. An open PR's head is used as the full SHA
the code host gives when that is a commit here, else as origin's branch of its name when that is a commit here; a PR
with neither is left out. The base is <ref>, or else origin/<defaultBranch>, or else origin's HEAD, or else
origin/main, origin/master, main or master.
The second form checks each pushed branch from the pushed commit, and judges only the commits the push adds: those
the base, the open PRs and the remote branch's old tip (git's remote SHA) don't reach, so a new branch is checked from
the base and a commit already on the remote is never checked again; a remote tip this clone doesn't have is refused
(exit 2) until it is fetched. SHA-1 and SHA-256 repositories both work. It skips a deleted ref, a tag and the default
branch (the base's own name). Both forms read .process/project.json at the repository root.

Each commit must hold exactly one `Lane:` line (the form in definitions/risk-lanes.md: an optional list bullet,
`Lane:`, optional spaces or tabs, then Trivial, Standard or High) naming the task issue's lane when it is known, and a
Refs line for the task. The PR body, read with `gh pr view <branch>` or from --body-file, must hold no local path
(/Users/, /home/, /private/, /tmp/), exactly one closing keyword, for the task, exactly one `Lane:` line, the task
issue's, a Refs line for the task's parent, and no SHA (7 to 40 lowercase hex digits standing alone) that isn't a
commit here (unless all digits), an ancestor of the pushed commit or a merge commit in the base's history. The
delivery check's `Head:` rule requires a matching prefix of the resolved checked commit in every parsed Head line
whenever a body is available. A branch whose name doesn't match `branch` is
no task branch (a review branch, say) and gets no number check; a matching one must have the number of the task the
body closes.

What counts as the task, the closing keyword, a Refs line and a task branch comes from the optional `commitCheck` key
of project.json, whose members are each optional regular expressions (Python syntax, one capture group for the issue
number):
  branch   a task branch's name, matched in full, such as ^issue-([1-9][0-9]*)-.+$
  closing  a closing keyword and its issue, searched line by line (put (?i) first to ignore case)
  refs     a Refs line and its issue, searched line by line
A member left out skips the checks that need it: without `branch`, no branch check and the commits' task is the
body's; without `closing`, no closing, task or lane lookup; without `refs`, no Refs checks. The optional `repository`
key (host github, slug) turns on the code host: `gh pr view` for the body and `gh api repos/<slug>/issues/<task>` for
the task issue's Lane: line and parent. Without it, only --body-file supplies a body, and the task issue is not read.
A branch with no pull request yet has its commits checked against the branch's number, with a note on stderr that its
body is not checked. No other key is read.

Output: one line on stderr per problem, `commit-check: <branch>: <problem>`; on a pass, one line on stdout.
Exit codes: 0 no problem found; 1 one or more problems; 2 bad arguments, an unusable project.json, a base that isn't
here, or a git or gh failure, with one line on stderr.
"""
import json
import os
import re
import subprocess
import sys

LANES = ("Trivial", "Standard", "High")
LINE = r"^[ \t]*(?:[-*][ \t]+)?"
HEAD = re.compile(LINE + r"Head:[ \t]*`?([0-9a-f]{7,40})(?![0-9A-Za-z_])", re.MULTILINE)
LANE_LINE = re.compile(LINE + r"Lane:(?P<rest>[^\n]*)", re.MULTILINE)
LANE_WORD = re.compile(r"[ \t]*([A-Za-z]+)")
# An absolute path: not part of a relative path or a URL's host path, but a file:/// URL's path is one.
LOCAL_PATH = re.compile(r"(?<![\w.])(?<![\w.]/)/(?:Users|home|private|tmp)/\S*")
PARENT_URL = re.compile(r".*/issues/([1-9][0-9]*)")
# A SHA stands alone: no word character or hyphen joined to either end, so a name such as sql-295922e6 isn't one.
SHA = re.compile(r"(?<![0-9A-Za-z_-])[0-9a-f]{7,40}(?![0-9A-Za-z_-])")
SHA40 = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
OPEN_PR_FIELDS = "number,headRefName,headRefOid"
USAGE = ("usage: commit-check [--base <ref>] [--branch <name>] [--body-file <file>] [<head>]\n"
         "       commit-check --pre-push <remote> <url>")
NO_PR = "no pull requests found"


class Failure(Exception):
    """A failure that exits 2 with its message."""


def run(argv, cwd=None, codes=(0,)):
    try:
        result = subprocess.run(argv, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    except OSError as error:
        raise Failure("can't run %s: %s" % (argv[0], error))
    if result.returncode not in codes:
        message = (result.stderr.strip().splitlines() or ["exit %d" % result.returncode])[-1]
        words = argv[:1] + argv[3:] if argv[1:2] == ["-C"] else argv
        raise Failure("%s failed: %s" % (" ".join(words[:2]), message))
    return result


def git(root, *args, **kwargs):
    return run(["git", "-C", root] + list(args), **kwargs)


def load_project(root):
    """(repository object, {rule name: compiled regular expression}) from project.json; either may be empty."""
    path = os.path.join(root, ".process", "project.json")
    if not os.path.isfile(path):
        raise Failure("no .process/project.json in %s" % root)
    try:
        with open(path) as f:
            project = json.load(f)
    except (OSError, ValueError) as error:
        raise Failure("cannot read .process/project.json: %s" % error)
    if not isinstance(project, dict):
        raise Failure(".process/project.json is not a JSON object")
    scripts = os.path.dirname(os.path.realpath(__file__))
    if os.path.isfile(os.path.join(scripts, "..", "config.json")):
        sys.path.insert(0, scripts)
        from train_project import effective_project
        project = effective_project(project)
    repository = project.get("repository", {})
    if not isinstance(repository, dict):
        raise Failure("project.json: repository is not an object")
    for key in ("host", "slug", "defaultBranch"):
        if key in repository and not (isinstance(repository[key], str) and repository[key]):
            raise Failure("project.json: repository.%s is not a non-empty string" % key)
    settings = project.get("commitCheck", {})
    if not isinstance(settings, dict):
        raise Failure("project.json: commitCheck is not an object")
    rules = {}
    for name in ("branch", "closing", "refs"):
        if name not in settings:
            continue
        if not (isinstance(settings[name], str) and settings[name]):
            raise Failure("project.json: commitCheck.%s is not a non-empty string" % name)
        try:
            rules[name] = re.compile(settings[name], 0 if name == "branch" else re.MULTILINE)
        except re.error as error:
            raise Failure("project.json: commitCheck.%s is not a regular expression: %s" % (name, error))
        if rules[name].groups != 1:
            raise Failure("project.json: commitCheck.%s needs exactly one capture group, the task number" % name)
    return repository, rules


def base_ref(root, repository, given):
    """(the ref the branch's own commits start after, the default branch's name or None): `given`, else origin/<the
    configured default branch>, else origin's HEAD, else main or master."""
    name = repository.get("defaultBranch")
    if given:
        return given, name
    names = (name,)
    if name is None:
        done = git(root, "symbolic-ref", "--short", "refs/remotes/origin/HEAD", codes=(0, 128))
        if done.returncode == 0:
            ref = done.stdout.strip()
            return ref, ref.split("/", 1)[-1]
        names = ("main", "master")
    for each in names:
        for ref in ("refs/remotes/origin/" + each, "refs/heads/" + each):
            if git(root, "rev-parse", "--verify", "--quiet", ref + "^{commit}", codes=(0, 1)).returncode == 0:
                return ref, each
    if name is None:
        raise Failure("no default branch found (origin/HEAD, main or master): set repository.defaultBranch in "
                      "project.json or pass --base")
    raise Failure("the default branch %s isn't here as origin/%s or %s; fetch it" % (name, name, name))


def own_commits(root, base, head, earlier):
    """(full SHA, message) of each commit in `head` that `base` and the refs `earlier` (the open PR heads, and for a
    push the remote branch's old tip) don't reach, oldest first. A queued PR's branch carries the commits of the open
    PRs ahead of it; those are checked on their own PRs. A git failure is a Failure."""
    done = git(root, "log", "--reverse", "--format=%H%x00%B%x00", head, "--not", base, *earlier)
    fields = done.stdout.split("\0")
    return [(oid.strip(), text) for oid, text in zip(fields[0::2], fields[1::2])]


def numbers(rule, text):
    return rule.findall(text)


def lane_problems(name, text, task, task_lane):
    """`name`'s Lane: line problems: not exactly one, a word that isn't a lane, or not the task issue's lane."""
    lines = LANE_LINE.findall(text)
    if not lines:
        return ["%s has no Lane: line" % name]
    if len(lines) > 1:
        return ["%s has %d Lane: lines; it needs exactly one" % (name, len(lines))]
    word = LANE_WORD.match(lines[0])
    word = word.group(1) if word else ""
    if word not in LANES:
        return ["%s's Lane: line names %s, not Trivial, Standard or High" % (name, word or "no lane")]
    if task_lane is not None and word != task_lane:
        return ["%s's Lane: line names %s, but #%s's is %s" % (name, word, task, task_lane)]
    return []


def gh(root, *args):
    return run(["gh"] + list(args), cwd=root, codes=(0, 1))


def pr_view(root, repository, branch):
    """(the branch's pull request body, its number), or None when it has no pull request."""
    done = gh(root, "pr", "view", branch, "--repo", repository["slug"], "--json", "body,number")
    if done.returncode != 0:
        if NO_PR in done.stderr:
            return None
        message = (done.stderr.strip().splitlines() or ["exit %d" % done.returncode])[-1]
        raise Failure("gh pr view failed: %s" % message)
    try:
        record = json.loads(done.stdout)
        return record["body"] or "", int(record["number"])
    except (ValueError, KeyError, TypeError):
        raise Failure("gh pr view output has no body and number")


def earlier_heads(root, repository, number):
    """The head of each open PR created before the PR numbered `number` (every open PR when there is none yet), as a
    full SHA that is a commit here, else as origin's branch of that name when that is a commit here; a PR with neither
    is left out. Never anything that git could read as an option."""
    done = gh(root, "pr", "list", "--repo", repository["slug"], "--state", "open", "--limit", "1000", "--json",
              OPEN_PR_FIELDS)
    if done.returncode != 0:
        message = (done.stderr.strip().splitlines() or ["exit %d" % done.returncode])[-1]
        raise Failure("gh pr list failed: %s" % message)
    try:
        heads = []
        for pr in json.loads(done.stdout):
            if number is not None and not pr["number"] < number:
                continue
            oid = pr["headRefOid"]
            if SHA40.fullmatch(oid) and is_commit(root, oid):
                heads.append(oid)
            elif is_commit(root, "refs/remotes/origin/" + pr["headRefName"]):
                heads.append("refs/remotes/origin/" + pr["headRefName"])
        return heads
    except (ValueError, KeyError, TypeError):
        raise Failure("gh pr list output is not a list of PRs with a number, headRefName and headRefOid")


def is_commit(root, sha):
    return git(root, "rev-parse", "--verify", "--quiet", sha + "^{commit}", codes=(0, 1)).returncode == 0


def is_ancestor(root, commit, head):
    return git(root, "merge-base", "--is-ancestor", commit, head, codes=(0, 1)).returncode == 0


def sha_problems(root, body, head, base):
    """A problem for each SHA in the body that isn't a commit here (a number such as 1234567 only counts when it
    names a commit), or isn't an ancestor of `head` and isn't a merge commit in the history of `base`."""
    problems = []
    for sha in dict.fromkeys(SHA.findall(body)):
        if not is_commit(root, sha):
            if not sha.isdigit():
                problems.append("the PR body names %s, which isn't a commit in this repository" % sha)
            continue
        if is_ancestor(root, sha, head):
            continue
        merge = len(git(root, "rev-list", "--parents", "-n", "1", sha).stdout.split()) > 2
        if not (merge and is_ancestor(root, sha, base)):
            problems.append("the PR body names %s, which isn't an ancestor of the pushed commit %s" % (sha, head[:8]))
    return problems


def task_issue(root, repository, task):
    """(the task issue's lane or None, its parent's number or None) from `gh api`."""
    done = gh(root, "api", "repos/%s/issues/%s" % (repository["slug"], task))
    if done.returncode != 0:
        message = (done.stderr.strip().splitlines() or ["exit %d" % done.returncode])[-1]
        raise Failure("gh api issue #%s failed: %s" % (task, message))
    try:
        record = json.loads(done.stdout)
        text, parent = record["body"] or "", record.get("parent_issue_url")
    except (ValueError, KeyError, TypeError):
        raise Failure("gh api issue #%s output has no body" % task)
    lines = LANE_LINE.findall(text)
    word = LANE_WORD.match(lines[0]).group(1) if lines and LANE_WORD.match(lines[0]) else None
    match = PARENT_URL.fullmatch(parent) if parent else None
    return word, (match.group(1) if match else None)


def body_problems(body, rules, task, task_lane, parent):
    """The PR body's problems; `task` is None when the body doesn't name exactly one."""
    problems = ["the PR body holds a local path: %s" % path for path in LOCAL_PATH.findall(body)]
    if "closing" in rules:
        found = numbers(rules["closing"], body)
        if len(found) != 1:
            problems.append("the PR body has %d closing keywords; it needs exactly one, such as Closes #<task>"
                            % len(found))
    problems += lane_problems("the PR body", body, task, task_lane)
    if "refs" in rules and parent is not None and parent not in numbers(rules["refs"], body):
        problems.append("the PR body has no Refs #%s line" % parent)
    return problems


def head_problems(body, head):
    """The body's Head line problems: none, or a SHA that isn't the head commit."""
    found = HEAD.findall(body)
    if not found:
        return ["the body has no Head: <sha> line"]
    return ["the body's Head: %s isn't the PR head %s" % (sha, head) for sha in found if not head.startswith(sha)]


def check_branch(root, project, branch, head, base, body_file, remote=None):
    """(problems, notes, the number of commits checked) for `branch` at `head`, its own commits being those `base`
    (a resolved ref) and the earlier open PRs don't reach; `body_file` is a body to check instead of the pull
    request's."""
    repository, rules = project
    problems, notes = [], []
    head = git(root, "rev-parse", "--verify", head + "^{commit}").stdout.strip()
    number = None
    if "branch" in rules:
        match = rules["branch"].fullmatch(branch)
        number = match.group(1) if match else None
    body, pr_number, github = None, None, repository.get("host") == "github" and "slug" in repository
    if body_file is not None:
        try:
            with open(body_file) as f:
                body = f.read()
        except OSError as error:
            raise Failure("cannot read %s: %s" % (body_file, error))
    elif github:
        view = pr_view(root, repository, branch)
        if view is None:
            notes.append("no pull request for %s yet; its body is not checked" % branch)
        else:
            body, pr_number = view
    earlier = earlier_heads(root, repository, pr_number) if github else []
    # A push adds only the commits past the remote branch's old tip. Without that tip here, the range can't be known.
    if remote is not None:
        if not (SHA40.fullmatch(remote) and is_commit(root, remote)):
            raise Failure("%s: the remote branch is at %s, which this clone doesn't have; fetch, then push again"
                          % (branch, remote[:10]))
        earlier = earlier + [remote]
    commits = own_commits(root, base, head, earlier)
    task = None
    if body is not None and "closing" in rules:
        found = numbers(rules["closing"], body)
        task = found[0] if len(found) == 1 else None
    if task is not None and number is not None and task != number:
        problems.append("branch %s names #%s, but the PR closes #%s" % (branch, number, task))
    expected = task if task is not None else number
    task_lane, parent = None, None
    if task is not None and github:
        task_lane, parent = task_issue(root, repository, task)
        if task_lane is None:
            problems.append("#%s has no Lane: line to check against" % task)
    for oid, text in commits:
        name = "commit %s" % oid[:8]
        problems += lane_problems(name, text, expected, task_lane)
        if "refs" in rules and expected is not None and expected not in numbers(rules["refs"], text):
            problems.append("%s has no Refs #%s line" % (name, expected))
    if body is not None:
        problems += body_problems(body, rules, expected, task_lane, parent)
        problems += head_problems(body, head)
        problems += sha_problems(root, body, head, base)
    return problems, notes, len(commits)


def report(branch, outcome):
    """Prints the notes and problems of check_branch's `outcome`; True when there are no problems."""
    problems, notes, count = outcome
    for note in notes:
        print("commit-check: " + note, file=sys.stderr)
    for problem in problems:
        print("commit-check: %s: %s" % (branch, problem), file=sys.stderr)
    if not problems:
        print("commit-check: %s: %d commit%s, no problems found" % (branch, count, "" if count == 1 else "s"))
    return not problems


def pushed_branches(stdin):
    """(branch, pushed SHA, the remote branch's old SHA or None for a new branch) for each branch git is pushing, from
    the pre-push hook's stdin lines `<local ref> <local SHA> <remote ref> <remote SHA>`: not a deleted ref or a tag."""
    found = []
    for line in stdin.splitlines():
        fields = line.split()
        if len(fields) != 4:
            raise Failure("unexpected pre-push line: %r" % line)
        local_ref, local_sha, remote_ref, remote_sha = fields
        if (not local_sha.strip("0") or not local_ref.startswith("refs/heads/")
                or not remote_ref.startswith("refs/heads/")):
            continue
        found.append((remote_ref[len("refs/heads/"):], local_sha, None if not remote_sha.strip("0") else remote_sha))
    return found


def parse(args):
    """(options, head or None) from the arguments, or a Failure naming the usage."""
    options, positional, index = {}, [], 0
    while index < len(args):
        arg = args[index]
        if arg in ("--base", "--branch", "--body-file") and index + 1 < len(args):
            options[arg[2:]] = args[index + 1]
            index += 2
        elif arg == "--pre-push" and index + 2 < len(args):
            options["pre-push"] = True
            index += 3
        elif arg.startswith("-"):
            raise Failure(USAGE)
        else:
            positional.append(arg)
            index += 1
    if len(positional) > 1 or ("pre-push" in options and positional):
        raise Failure(USAGE)
    return options, (positional[0] if positional else None)


def check_pushed(root, project, options, head=None):
    """0 when every non-default branch the pre-push hook is pushing passes, else 1; 0 for nothing to check."""
    pushed = pushed_branches(sys.stdin.read())
    if not pushed:
        return 0
    base, default = base_ref(root, project[0], options.get("base"))
    ok = True
    for branch, sha, remote in pushed:
        if branch != default:
            ok = report(branch, check_branch(root, project, branch, sha, base, None, remote)) and ok
    return 0 if ok else 1


def check_current(root, project, options, head=None):
    """0 when the named (or current) branch up to `head` passes, else 1."""
    base, _ = base_ref(root, project[0], options.get("base"))
    branch = options.get("branch") or git(root, "symbolic-ref", "--short", "HEAD", codes=(0, 128)).stdout.strip()
    if not branch:
        raise Failure("HEAD is detached; pass --branch")
    outcome = check_branch(root, project, branch, head or "HEAD", base, options.get("body-file"))
    return 0 if report(branch, outcome) else 1


def main(args):
    try:
        options, head = parse(args)
        root = run(["git", "rev-parse", "--show-toplevel"]).stdout.strip()
        project = load_project(root)
        return (check_pushed if "pre-push" in options else check_current)(root, project, options, head)
    except Failure as error:
        print("commit-check: %s" % error, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
