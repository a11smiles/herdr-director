"""Check a task against the conditions of definition-of-ready.md that a script can check. Run through ready-check.

Usage: ready-check <task> [--branch <name>] [--base <ref>]

The repository (`repository.slug`, "<owner>/<name>") and the optional labels (`labels.question`, `labels.blocked`)
come from ../project.json beside this folder. The task, its parent (the REST `parent_issue_url`), their sub-issues
(every page), the task's blocked-by list and each blocker's closing changes are read through gh.

A Question is a sub-issue whose issue type is Question, or that carries `labels.question` when project.json has it.
A Question is open unless it's closed or its last comment is `Closed YYYY-MM-DD.` with a real calendar date,
whitespace around it aside (the definition's rule 1).

Checked, each printed as "Condition N holds." or "Condition N failed: <why>.":
1. The task has no sub-issue that isn't a Question.
2. No Question under the task or under its parent is open.
3. The task doesn't carry `labels.blocked`; with no `labels.blocked` in project.json, skipped with no output.
5. Every issue the task is blocked by has a merged closing change, or, with --branch, an open closing change whose
   head commit is in the branch's history (git, in the current folder). With --base, the open change's head must be
   in <ref>'s history instead, so a stacked task passes before its branch exists. Complete or closed alone doesn't
   pass.
6. The task's body has exactly one `Lane:` line in risk-lanes.md's form (spaces or tabs, an optional `-` or `*`
   bullet, `Lane:`, spaces or tabs, then Trivial, Standard or High as the whole run of letters).
7. With --branch: the branch name holds the task's number as a whole number, and not the parent's (the name only;
   the branch needn't exist).
Then conditions 3, 4, 6, 8 and 9 are printed as "reported, not checked"; they don't change the exit code.

Exit codes: 0 every checked condition holds; 1 any failed, each named by its number ("Not ready: conditions 2, 5
failed."); 2 bad input: bad arguments, an unreadable or invalid project.json, a tracker read that fails (a task
that doesn't exist included), or a task number that is a pull request. Nothing is changed.
"""
import datetime
import hashlib
import json
import os
import re
import runpy
import subprocess
import sys
import time

USAGE = "usage: ready-check <task> [--branch <name>] [--base <ref>]"
OPTIONS = ("--branch", "--base")
PROJECT = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "project.json")
PAGE = 100
QUESTION_TYPE = "Question"
LANES = ("Trivial", "Standard", "High")
LANE_LINE = re.compile(r"[ \t]*(?:[-*][ \t]+)?Lane:[ \t]*([A-Za-z]*)")
NUMBER = re.compile(r"[1-9][0-9]*")
SLUG = re.compile(r"[^/\s]+/[^/\s]+")
ISSUE_URL = re.compile(r"https://api\.github\.com/(repos/([^/]+)/([^/]+)/issues/([1-9][0-9]*))")
ANSWERED = re.compile(r"Closed ([0-9]{4}-[0-9]{2}-[0-9]{2})\.")
# The process signs the comments it posts with a hidden marker ahead of the text: the closing line follows it.
PROCESS_MARK = re.compile(r"\A\s*<!-- process-[a-z-]+:[a-f0-9]{64} -->\s*")
CLOSING = ("query($owner: String!, $name: String!, $number: Int!, $after: String) { repository(owner: $owner, name: $name) { "
           "issue(number: $number) { closedByPullRequestsReferences(first: 100, after: $after, includeClosedPrs: true) { "
           "nodes { number state merged headRefOid } pageInfo { hasNextPage endCursor } } } } }")
REPORTED = (
    (3, "every product-owner ruling the criteria depend on is quoted with its time, and none is awaited"),
    (4, "the acceptance criteria are complete and testable"),
    (6, "the lane is the highest one risk-lanes.md matches"),
    (8, "every file the task will edit is claimed, with no overlap"),
    (9, "QA's probe inputs and planned mutants are in the brief"),
)


class BadInput(Exception):
    pass


def arguments(argv):
    """(task number, branch or None, base or None), or BadInput with the usage line."""
    if not argv or not NUMBER.fullmatch(argv[0]):
        raise BadInput(USAGE)
    options, rest = {}, argv[1:]
    while rest:
        if len(rest) < 2 or rest[0] not in OPTIONS or rest[0] in options or not rest[1]:
            raise BadInput(USAGE)
        options[rest[0]] = rest[1]
        rest = rest[2:]
    return int(argv[0]), options.get("--branch"), options.get("--base")


def project():
    """(slug, labels) from project.json, or BadInput naming it."""
    try:
        config = PROJECT
        scripts = os.path.dirname(os.path.realpath(__file__))
        if os.path.basename(os.path.dirname(scripts)) != ".process" or os.path.isfile(os.path.join(scripts, "..", "release-manifest.json")):
            sys.path.insert(0,scripts)
            from train_project import project_file
            config = project_file(scripts)
        with open(config, encoding="utf-8") as f:
            data = json.load(f)
        if os.path.isfile(os.path.join(scripts, "..", "config.json")):
            data = runpy.run_path(os.path.join(scripts, "train_project.py"))["effective_project"](data)
        slug = data["repository"]["slug"]
        labels = data.get("labels", {})
        if not isinstance(slug, str) or not SLUG.fullmatch(slug) or not isinstance(labels, dict):
            raise ValueError("repository.slug must be <owner>/<name> and labels an object")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise BadInput("can't read project.json: %s" % error)
    return slug, labels


def gh(*args, timeout=None):
    result = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=timeout)
    if result.returncode != 0:
        raise BadInput("gh %s failed: %s" % (" ".join(args[:2]), result.stderr.strip()))
    return json.loads(result.stdout)


KEPT_FOR = 45   # seconds a list kept in the pass's folder stands


def kept_listing(path):
    """A list another check of the same selection pass read a moment ago, or None. The runtime names a folder for the
    pass (PROCESS_PASS_READS); outside a pass there is none and every check reads. Whatever cannot be read back whole is
    not used."""
    folder = os.environ.get("PROCESS_PASS_READS")
    if not folder:
        return None, None
    name = os.path.join(folder, hashlib.sha256(path.encode()).hexdigest())
    try:
        with open(name, encoding="utf-8") as f:
            record = json.load(f)
        if record["path"] == path and isinstance(record["items"], list) and 0 <= time.time() - record["at"] < KEPT_FOR:
            return name, record["items"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return name, None


def keep_listing(name, path, items):
    if name:
        try:
            scratch = "%s.%d" % (name, os.getpid())
            with open(scratch, "w", encoding="utf-8") as f:
                json.dump(dict(path=path, at=time.time(), items=items), f)
            os.replace(scratch, name)
        except OSError:
            pass


def shared_listing(path):
    """The list of a parent's sub-issues, which every Task of that parent asks for: read once for the pass."""
    name, items = kept_listing(path)
    if items is None:
        items = listing(path)
        keep_listing(name, path, items)
    return items


def listing(path):
    """Every item of a REST list, page by page."""
    items, page = [], 1
    while True:
        found = gh("api", "%s?per_page=%d&page=%d" % (path, PAGE, page))
        items.extend(found)
        if len(found) < PAGE:
            return items
        page += 1


def location(url):
    """(api path, owner, repo, number) of a REST issue URL."""
    match = ISSUE_URL.fullmatch(url or "")
    if match is None:
        raise BadInput("unexpected issue URL %r" % url)
    return match.group(1), match.group(2), match.group(3), int(match.group(4))


def is_question(issue, labels):
    kind = (issue.get("type") or {}).get("name")
    label = labels.get("question")
    return kind == QUESTION_TYPE or (label is not None and label in label_names(issue))


def label_names(issue):
    return [label["name"] for label in issue.get("labels") or []]


def is_open(question):
    if question["state"] != "open":
        return False
    comments = listing(location(question["url"])[0] + "/comments")
    if not comments:
        return True
    return not answered_comment(comments[-1].get("body"))


def question_targets(question):
    """The issue numbers a Question's "What it blocks" section names, or an empty set when it names none ("nothing", no
    section, or words that are not a list of issue references): a Question that names no Task concerns its whole parent."""
    found = re.search(r"(?m)^### +What it blocks[ \t]*\n(.*?)(?=^### |\Z)", question.get("body") or "", re.S)
    refs = [ref for ref in (found.group(1) if found else "").replace(",", " ").split() if ref not in ("-", "*")]
    if not refs or not all(re.fullmatch(r"#[1-9][0-9]*", ref) for ref in refs):
        return set()
    return {int(ref[1:]) for ref in refs}


def answered_comment(body):
    match = ANSWERED.fullmatch(PROCESS_MARK.sub("", body or "").strip())
    if match is None:
        return False
    try:
        datetime.date.fromisoformat(match.group(1))
    except ValueError:
        return False
    return True


def in_branch(commit, branch):
    """Whether the commit is in the branch's history, by git in the current folder."""
    return subprocess.run(["git", "merge-base", "--is-ancestor", commit, branch],
                          capture_output=True).returncode == 0


def delivered(blocker, start):
    """Whether the blocker has a merged closing change, or an open one whose head is in `start`'s history."""
    _, owner, name, number = location(blocker["url"])
    args = ["api","graphql","-f","query="+CLOSING,"-F","owner="+owner,"-F","name="+name,"-F","number=%d"%number]
    cursor,seen = None,set()
    while True:
        data = gh(*(args+(["-f","after="+cursor] if cursor else [])))
        try:
            if data.get("errors"):
                raise BadInput("GitHub returned partial closing PR evidence")
            connection = data["data"]["repository"]["issue"]["closedByPullRequestsReferences"]
            for change in connection["nodes"]:
                if change["merged"] is True or (start and change["state"] == "OPEN" and in_branch(change["headRefOid"],start)):
                    return True
            page = connection["pageInfo"]
            if page["hasNextPage"] is False:
                return False
            cursor = page["endCursor"]
            if page["hasNextPage"] is not True or not isinstance(cursor,str) or not cursor or cursor in seen:
                raise BadInput("incomplete closing PR pagination")
            seen.add(cursor)
        except (KeyError,TypeError) as error:
            raise BadInput("invalid closing PR inventory") from error


def numbers(issues):
    return ", ".join("#%d" % issue["number"] for issue in issues)


def relationship_rule(task,edge,labels):
    if is_question(edge,labels):
        return "question"
    kind = (task.get("type") or {}).get("name")
    if not kind:
        return "untyped-source"
    peer_kind=(edge.get("type") or {}).get("name")
    if not peer_kind:
        return "unverified-type"
    if kind!=peer_kind:
        return "different-type"
    if not task.get("parent_issue_url") or "parent_issue_url" not in edge:
        return "unverified-parent"
    if (edge["parent_issue_url"] or "").casefold()!=task["parent_issue_url"].casefold():
        return "different-parent"
    return "same-parent-peer"


def blocking_reason(task, edges, labels, start):
    late, questions = [], []
    for edge in edges:
        rule=relationship_rule(task,edge,labels)
        if rule=="question":
            if is_open(edge):
                questions.append(edge)
            continue
        if rule=="unverified-type":
            raise BadInput("can't verify the type of native dependency #%d" % edge["number"])
        if rule=="unverified-parent":
            raise BadInput("can't verify the parent for native dependency #%d" % edge["number"])
        if rule=="different-type":
            continue
        # A different-parent edge is a fault of the backlog (backlog_structure moves it to the parents' level), and it holds
        # the Task until it is moved: the process never starts work that a recorded blocker still holds.
        if not delivered(edge,start):
            late.append(edge)
    reasons = []
    if late:
        reasons.append("blockers not merged or in the change the branch starts from: " + numbers(late))
    if questions:
        reasons.append("open blocking Questions: " + numbers(questions))
    return "; ".join(reasons)


def check(task_number, branch, base, slug, labels):
    """[(condition, None when it holds or the reason it failed)], in condition order."""
    path = "repos/%s/issues/%d" % (slug, task_number)
    try:
        task = gh("api", path)
    except BadInput as error:
        raise BadInput("can't read #%d: %s" % (task_number, error))
    if "pull_request" in task:
        raise BadInput("#%d is a pull request, not an issue" % task_number)
    parent = None if task.get("parent_issue_url") is None else location(task["parent_issue_url"])
    results = []
    subs = listing(path + "/sub_issues")
    others = [sub for sub in subs if not is_question(sub, labels)]
    results.append((1, others and "#%d has sub-issues that aren't Questions: %s" % (task_number, numbers(others))))
    questions = [sub for sub in subs if is_question(sub, labels)]
    if parent is not None:
        # A Question filed under the parent that names other Tasks as what it blocks is theirs, not this Task's.
        questions += [sub for sub in shared_listing(parent[0] + "/sub_issues") if is_question(sub, labels)
                      and (not question_targets(sub) or task_number in question_targets(sub))]
    waiting = [question for question in questions if is_open(question)]
    results.append((2, waiting and "open Questions: %s" % numbers(waiting)))
    blocked = labels.get("blocked")
    if blocked is not None:
        results.append((3, blocked in label_names(task)
                        and "#%d carries the blocked label %s" % (task_number, blocked)))
    edges = listing(path + "/dependencies/blocked_by")
    results.append((5,blocking_reason(task,edges,labels,branch if base is None else base)))
    lanes = [match.group(1) for match in map(LANE_LINE.match, (task.get("body") or "").splitlines()) if match]
    lane_ok = len(lanes) == 1 and lanes[0] in LANES
    results.append((6, not lane_ok and "#%d's body needs exactly one Lane: line naming %s, found %d"
                    % (task_number, ", ".join(LANES), len(lanes))))
    if branch is not None:
        held = set(int(n) for n in re.findall(r"[0-9]+", branch))
        if parent is not None and parent[3] in held:
            results.append((7, "branch %s carries the parent #%d" % (branch, parent[3])))
        elif task_number not in held:
            results.append((7, "branch %s doesn't carry #%d" % (branch, task_number)))
        else:
            results.append((7, None))
    return results


def main(argv):
    try:
        task_number, branch, base = arguments(argv)
        slug, labels = project()
        results = check(task_number, branch, base, slug, labels)
    except BadInput as error:
        print(error, file=sys.stderr)
        return 2
    failed = []
    for number, reason in results:
        if reason:
            failed.append(number)
            print("Condition %d failed: %s." % (number, reason))
        else:
            print("Condition %d holds." % number)
    for number, text in REPORTED:
        print("Condition %d reported, not checked: %s." % (number, text))
    if failed:
        print("Not ready: condition%s %s failed." % ("s" if len(failed) > 1 else "",
                                                       ", ".join(str(n) for n in failed)))
        return 1
    print("Ready: every checked condition holds.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
