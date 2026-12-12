"""The check before a task is set Complete. Run through complete-check: complete-check <task number> <pr number>

The repository slug comes from the checkout's .process/project.json (beside this script's folder), else from gh repo
view when it has no repository; it reads the task and the PR through gh, and names nothing else. It reuses
qa-gate-check.py's gh, project.json and error helpers, loaded from this folder.
The supplied task must be the PR's unique closing task before its lane is used. Native closing references take
precedence; with no native references, the existing closing-keyword forms in the body identify a queued task.
Repository identity is checked against project.json, ignoring case. An unusable selection is bad input (2);
a unique closing task different from the supplied existing task fails DoC 9 (1).
Success also requires the nested gate's exact success line at that same head and unchanged PR/task metadata on a
final read. A different nested head fails even if the PR returns to its initial head; body/closing/lane changes
also fail instead of combining different snapshots. There is no automatic retry or assertion of a tracker lock.

The inherited gate fetches git refs/objects, extracts and removes temporary archives, and executes delivery checks
and test runners. This operation reads tracker metadata but is not a purely read-only local operation.

- DoC 2, 4, 6, 7, 9, 10 (their scripted parts): qa-gate-check passes on the PR at its current head. When it exits
  nonzero, its failure lines are passed on after a "qa-gate-check <pr> exited <code>:" line (its "needs QA" lines
  aren't failures and are left out), then each line it printed on stderr.
- DoC 3: the task issue has exactly one Lane: line (LANE: optional spaces or tabs and one - or * bullet, Lane:, spaces
  or tabs, the lane word), and its word is one of LANES. For a lane in NEEDS_QA_PASS, the PR body has a line that is
  exactly "QA: PASS at <sha>" (QA_LINE: no indent, no trailing spaces) at the PR's full current head SHA, same case;
  every such line naming any other SHA, short or stale, fails.

Exit codes: 0 every check passes; 1 one line per failed check; 2 bad input (bad arguments, no such task or PR, an
unreadable project.json, a gh failure), with one line on stderr.
"""
import importlib.util
import os
import re
import subprocess
import sys

USAGE = "usage: complete-check <task number> <pr number>"
LANE = re.compile(r"[ \t]*(?:[-*][ \t]+)?Lane:[ \t]*([A-Za-z]+).*")
LANES = ("Trivial", "Standard", "High")
NEEDS_QA_PASS = ("Standard", "High")
QA_LINE = re.compile(r"QA: PASS at (\S+)")
GATE = "qa-gate-check"
PR_FIELDS = "headRefOid,body,closingIssuesReferences"


def load_gate(scripts):
    """qa-gate-check.py beside this script, for its gh, project.json and error helpers."""
    spec = importlib.util.spec_from_file_location("qa_gate_check", os.path.join(scripts, GATE + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def lane(number, body):
    """The task's lane word and the problems with its Lane: lines."""
    words = [match.group(1) for match in map(LANE.fullmatch, body.splitlines()) if match]
    if len(words) != 1:
        return None, ["DoC 3: task #%s has %d Lane: lines, not 1" % (number, len(words))]
    if words[0] not in LANES:
        return None, ["DoC 3: task #%s's lane %s isn't one of %s" % (number, words[0], ", ".join(LANES))]
    return words[0], []


def check_qa_line(lines, head, short):
    """DoC 3: a QA: PASS line at the head, and none at another SHA."""
    recorded = [match.group(1) for match in map(QA_LINE.fullmatch, lines) if match]
    problems = ["DoC 3: QA: PASS at %s is %snot the PR head %s"
                % (sha, "a short SHA, " if short.fullmatch(sha) else "", head) for sha in recorded if sha != head]
    if head not in recorded and not problems:
        problems.append("DoC 3: the PR body has no line QA: PASS at %s" % head)
    return problems


def check_gate(scripts, root, pr, head):
    """qa-gate-check exits 0 on the PR; otherwise its failure and stderr lines, after a line naming its exit code."""
    try:
        done = subprocess.run(["bash", os.path.join(scripts, GATE), pr], capture_output=True, cwd=root)
    except OSError as error:
        return ["%s %s can't be run: %s" % (GATE, pr, error.strerror)]
    out = [line for line in done.stdout.decode("utf-8", "replace").splitlines() if not line.startswith("needs QA")]
    if done.returncode == 0:
        expected = "PR #%s: every scripted gate line passes at %s" % (pr, head)
        return [] if out == [expected] else ["DoC 3: qa-gate-check did not confirm PR #%s's snapshot at %s"
                                            % (pr, head)]
    return (["%s %s exited %d:" % (GATE, pr, done.returncode)] + out
            + done.stderr.decode("utf-8", "replace").splitlines())


def closing_task(gate, view, slug):
    """Resolve one same-repository task using the existing native-first closing convention."""
    references = gate.need(view.get("closingIssuesReferences"), list, "closingIssuesReferences")
    if references:
        if len(references) != 1:
            raise gate.BadInput("the PR must identify one closing task")
        reference = gate.need(references[0], dict, "a closing issue")
        repository = gate.need(reference.get("repository"), dict, "closing issue repository")
        owner = gate.need(repository.get("owner"), dict, "closing issue repository owner")
        repository = (gate.need(owner.get("login"), str, "closing issue owner login") + "/"
                      + gate.need(repository.get("name"), str, "closing issue repository name"))
        number = reference.get("number")
        if type(number) is not int or number <= 0:
            raise gate.BadInput("the closing task number must be a positive integer")
        number = str(number)
    else:
        keywords = list(gate.CLOSING.finditer(gate.need(view.get("body"), str, "the PR body")))
        if len(keywords) != 1:
            raise gate.BadInput("the PR must identify one closing task")
        match = keywords[0]
        repository = match.group("repository") or match.group("url_repository") or slug
        number = match.group("number") or match.group("url_number")
        # set_status.issue_number's canonical-number convention and interpreter-independent digit limit.
        if len(number) > 4300 or number.startswith("0"):
            raise gate.BadInput("the closing task number must be canonical")
    if repository.casefold() != slug.casefold():
        raise gate.BadInput("the closing task is outside repository " + slug)
    return number


def read_pr(gate, slug, pr):
    """The PR metadata consumed by completion, validated on both reads."""
    view = gate.need(gate.gh("pr", "view", pr, "--repo", slug, "--json",
                             PR_FIELDS), dict, "gh pr view")
    head = view.get("headRefOid")
    if not isinstance(head, str) or not gate.SHA.fullmatch(head):
        raise gate.BadInput("gh pr view gave no head SHA")
    gate.need(view.get("body"), str, "the PR body")
    closing_task(gate, view, slug)
    return {field: view[field] for field in PR_FIELDS.split(",")}


def check(gate, task, pr, scripts, root):
    slug = gate.repository(root)[0]
    view = read_pr(gate, slug, pr)
    head, lines = view["headRefOid"], view["body"].splitlines()
    issue = gate.need(gate.gh("issue", "view", task, "--repo", slug, "--json", "body"), dict, "gh issue view")
    closed = closing_task(gate, view, slug)
    if closed != task.lstrip("0"):
        return head, ["DoC 9: PR #%s closes task #%s, not supplied task #%s" % (pr, closed, task)]
    task_body = gate.need(issue.get("body"), str, "the task body")
    word, problems = lane(task, task_body)
    problems = check_gate(scripts, root, pr, head) + problems
    if word in NEEDS_QA_PASS:
        problems += check_qa_line(lines, head, gate.SHORT_SHA)
    if not problems:
        current = read_pr(gate, slug, pr)
        current_issue = gate.need(gate.gh("issue", "view", task, "--repo", slug, "--json", "body"),
                                  dict, "gh issue view")
        current_body = gate.need(current_issue.get("body"), str, "the task body")
        if current != view or current_body != task_body:
            problems.append("DoC 3: PR #%s or task #%s changed snapshot during complete-check" % (pr, task))
    return head, problems


def main(argv):
    if len(argv) != 2 or not all(re.fullmatch(r"[0-9]{1,9}", arg) for arg in argv):
        print(USAGE, file=sys.stderr)
        return 2
    scripts = os.path.dirname(os.path.abspath(__file__))
    root = os.path.dirname(os.path.dirname(scripts))
    if os.path.basename(os.path.dirname(scripts))!=".process" or os.path.isfile(os.path.join(scripts, "..", "release-manifest.json")):
        sys.path.insert(0,scripts)
        from train_project import checkout_for
        root=checkout_for(scripts)
    try:
        gate = load_gate(scripts)
    except (OSError, SyntaxError) as error:
        print("complete-check: %s can't be loaded: %s" % (os.path.join(scripts, GATE + ".py"),
                                                           getattr(error, "strerror", None) or error), file=sys.stderr)
        return 2
    try:
        head, problems = check(gate, argv[0], argv[1], scripts, root)
    except gate.BadInput as error:
        print("complete-check: %s" % error, file=sys.stderr)
        return 2
    for problem in problems:
        print(problem)
    if not problems:
        print("Task #%s, PR #%s: complete-check passes at %s" % (argv[0], argv[1], head))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
