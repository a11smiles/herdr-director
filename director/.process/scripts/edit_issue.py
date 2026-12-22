"""Edit an issue in the registered repository and read the result back. Run through edit-issue.sh.

Verbs and their read-backs:
  body <n> <file|->            `gh issue edit --body-file`: replaces the body; reads the REST record back.
  scope <n> <file|->           applies a measured Requirement title and body together after checking the previous pair.
  comment <n> <file|->         `gh issue comment --body-file`: reads the issue's comments back; the last one must match.
  label <n> add|remove <label> `gh issue edit --add-label|--remove-label`: reads the REST labels back.
  sub-issue <parent> <child>   reads the child's database ID, POSTs it to the parent's sub_issues, reads them back.
  blocked-by <n> <blocker>     applies new-issue's type and parent boundary, then writes and reads back the permitted link.
                               A Question can block the existing issues listed under its "What it blocks" heading.
  unblock <n> <blocker>        removes the specified dependency if present and confirms its absence.
  close <n>, reopen <n>        `gh issue close|reopen`: reads the state back.
  milestone <n> <title>|none   `gh issue edit --milestone|--remove-milestone`: the title must be an open milestone (exit 2
                               otherwise, no write); reads the REST milestone back.
  iteration <n> <title>|none   sets or clears the project's Iteration with a GraphQL mutation and reads the item's Iteration
                               back. Only a Task can inherit its direct Requirement's current iteration.
  status <n> <status>          set-status.sh's rules and read-back, the one Status path.
sub-issue and blocked-by read both issues before any write, so a missing one exits 3 with nothing written.
The text comes from the file, or from stdin for "-" (written to a temporary file for gh). It is read once as UTF-8; a
comment must not be blank. A line ending or trailing space GitHub changes isn't a difference in the read-back.

Exit codes: 0 written and read back; 1 bad arguments, or an unreadable, non-UTF-8 or (for a comment) blank text (no gh
call); 2 refused: an issue linked to itself (no gh call); 3 a gh call failed or returned unexpected output, or the
read-back differs from what was written. Exit 2 is also a refused milestone or iteration value.
"""
import os
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
# python3 -I leaves this folder off sys.path.
import new_issue  # noqa: E402  (Refusal, iteration_field, iterations, current_iteration, iteration_ids, today)
import set_status  # noqa: E402  (gh, Failure, REPOSITORY, issue, sub_issues, api_listing and reported)
import state  # noqa: E402  (read_source and UsageError)

USAGE = """usage: edit-issue.sh body <n> <file|->
       edit-issue.sh scope <n> <file|->
       edit-issue.sh comment <n> <file|->
       edit-issue.sh label <n> add|remove <label>
       edit-issue.sh sub-issue <parent> <child>
       edit-issue.sh blocked-by <n> <blocker>
       edit-issue.sh unblock <n> <blocker>
       edit-issue.sh close <n>
       edit-issue.sh reopen <n>
       edit-issue.sh milestone <n> <title>|none
       edit-issue.sh iteration <n> <title>|none
       edit-issue.sh status <n> <status>"""
NUMBER = re.compile(r"[1-9][0-9]*")
# The errors from gh output of the wrong shape that set_status.reported reports as unexpected.
CLEAR_ITERATION = """mutation($project: ID!, $item: ID!, $field: ID!) {
  clearProjectV2ItemFieldValue(input: {projectId: $project, itemId: $item, fieldId: $field}) { projectV2Item { id } }
}"""
UNEXPECTED = (KeyError, IndexError, TypeError, StopIteration)


def same_text(written, read):
    """GitHub stores line endings as \\n and may trim the ends; neither is a difference."""
    return written.replace("\r\n", "\n").strip() == read.replace("\r\n", "\n").strip()


def issue_path(number):
    return "repos/%s/issues/%d" % (set_status.REPOSITORY, number)


def with_file(source, text, write):
    """write(path) on the file named by `source`, or, for stdin ("-"), on a temporary file holding `text`."""
    if source != "-":
        return write(source)
    with tempfile.TemporaryDirectory(prefix="edit-issue-") as tmp:
        path = os.path.join(tmp, "text.md")
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        return write(path)


def set_body(number, source, text):
    with_file(source, text, lambda path: set_status.gh("issue", "edit", str(number), "--repo", set_status.REPOSITORY,
                                                       "--body-file", path, parse=False))
    if not same_text(text, set_status.gh("api", issue_path(number))["body"] or ""):
        raise set_status.Failure("#%d's body read back differs from the text written" % number)
    print("#%d body: updated" % number)
    return 0


def set_scope(number,text):
    try:
        change=json.loads(text)
        if (not isinstance(change,dict) or set(change)!={"before","after"} or
                any(not isinstance(row,dict) or set(row)!={"title","body"} or
                    any(not isinstance(v,str) or not v.strip() for v in row.values()) for row in change.values()) or
                len(change["after"]["title"].splitlines())!=1):
            raise ValueError
    except (ValueError,TypeError):
        raise new_issue.Refusal("scope needs the measured and requested Requirement title and body")
    def current():
        issue=set_status.gh("api",issue_path(number))
        if issue.get("number")!=number or (issue.get("type") or {}).get("name")!="Requirement":
            raise new_issue.Refusal("scope amendment requires the measured Requirement")
        return dict(title=issue["title"],body=issue["body"])
    def matches(live,expected):
        return live["title"]==expected["title"] and same_text(live["body"],expected["body"])
    before=current()
    target=change["after"]
    if not matches(before,target):
        if not matches(before,change["before"]):
            raise new_issue.Refusal("the Requirement title or body changed before editing")
        with_file("-",target["body"],lambda path:set_status.gh("issue","edit",str(number),"--repo",set_status.REPOSITORY,
                  "--title",target["title"],"--body-file",path,parse=False))
        if not matches(current(),target):
            raise set_status.Failure("Requirement scope needs native readback")
    print("#%d scope: updated" % number)
    return 0


def add_comment(number, source, text):
    with_file(source, text, lambda path: set_status.gh("issue", "comment", str(number), "--repo",
                                                       set_status.REPOSITORY, "--body-file", path, parse=False))
    comments = set_status.api_listing(issue_path(number) + "/comments")
    if not comments or not same_text(text, comments[-1]["body"]):
        raise set_status.Failure("#%d's last comment read back differs from the text written" % number)
    print("#%d comment: added" % number)
    return 0


def change_label(number, action, label):
    flag = "--add-label" if action == "add" else "--remove-label"
    set_status.gh("issue", "edit", str(number), "--repo", set_status.REPOSITORY, flag, label, parse=False)
    names = [x["name"] for x in set_status.gh("api", issue_path(number))["labels"]]
    if (label in names) != (action == "add"):
        raise set_status.Failure("#%d's labels read back (%s) don't show %s %s" % (number, ", ".join(names), label,
                                                                                    "added" if action == "add" else "removed"))
    print("#%d label %s: %s" % (number, label, "added" if action == "add" else "removed"))
    return 0


def parent_level(number, other):
    """(blocked, blocker, kind) a block of `number` by `other` is recorded at: the two issues when they share a parent,
    else their parents (Requirements under one Feature), else those parents' parents (Features); kind is the level's Type."""
    blocked, blocker = new_issue.read_issue(number), new_issue.read_issue(other, as_blocker=True)
    for _ in range(3):
        if blocked.parent == blocker.parent or blocked.parent is None or blocker.parent is None:
            return blocked.number, blocker.number, blocked.kind
        blocked, blocker = new_issue.read_issue(blocked.parent), new_issue.read_issue(blocker.parent)
        if blocked.number == blocker.number:
            break
    return number, other, "Task"


def link(kind, number, other):
    """`sub-issue`: `other` becomes a sub-issue of `number`. `blocked-by`: `other` blocks `number`."""
    sub = kind == "sub-issue"
    suffix, field = ("sub_issues", "sub_issue_id") if sub else ("dependencies/blocked_by", "issue_id")
    parent = set_status.gh("api", issue_path(number))
    child = set_status.gh("api", issue_path(other))
    # A Task filed for an owner's answer blocks the Task that raised the Question, and the backlog rule still holds: the
    # broker names the one pair it means, both must be open Tasks of this repository, and a pair that has different
    # parents is recorded where the rule puts it (the Requirements under one Feature, else the Features), never as
    # a Task blocked by a Task of another Requirement. The Task's own record in the broker holds the Task meanwhile.
    answer = False
    if (not sub and os.environ.get("PROCESS_ANSWER_BLOCKER") == "%d:%d" % (number, other)
            and all(set_status.type_name(row, n) == "Task" and row.get("state") == "open"
                    for row, n in ((parent, number), (child, other)))):
        found = parent_level(number, other)
        pair = found[:2]
        if pair != (number, other) and found[2] == "Feature" and os.environ.get("PROCESS_FEATURE_BLOCKERS", "order") == "order":
            # A Feature's block holds no Task under this setting: the block stays on the Task, where it holds.
            print("Backlog fault: #%d is blocked by #%d, which has a different parent; not moved to Feature #%d<-#%d because "
                  "Feature blocks do not hold Tasks under this project's setting (featureBlockers: order): the owner decides"
                  % (number, other, *pair), file=sys.stderr)
            answer = True
        elif pair != (number, other):
            print("#%d and #%d have different parents: the block is recorded at #%d is blocked by #%d" % (number, other, *pair))
            return link("blocked-by", *pair)
    if not sub and not answer:
        target=new_issue.read_issue(number)
        own=new_issue.read_parent(target.parent)
        blockers,parents=new_issue.read_blockers([other],own)
        _,promoted,refusal=new_issue.boundary(target.kind,own,blockers,parents,target.number)
        if refusal:
            raise new_issue.Refusal(refusal)
        if promoted:
            feature,other_feature,already=promoted[0]
            if already:
                print("#%d is already blocked by #%d" % (feature,other_feature))
                return 0
            return link("blocked-by",feature,other_feature)
    task_link=sub and set_status.type_name(child,other)=="Task"
    parent_kind=set_status.type_name(parent,number) if task_link else None
    if task_link:
        new_issue.check_task_parent(number,parent_kind)
    if task_link and parent_kind=="Requirement":
        root=Path(set_status.PROJECT_FILE).parent.parent
        program=Path(__file__).resolve().parents[1]/"bin/process"
        result=subprocess.run(new_issue.argv_for(program,"link-task","--project",root,"--requirement",str(number),"--task",str(other)),
                              capture_output=True,text=True,timeout=390)
        if result.returncode:
            raise set_status.Failure(result.stderr.strip() or "Requirement Task link refused")
        if json.loads(result.stdout)!=dict(requirement=number,task=other,linked=True):
            raise set_status.Failure("Requirement Task link lacks its broker readback")
    else:
        set_status.gh("api", "-X", "POST", "%s/%s" % (issue_path(number), suffix), "-F", "%s=%d" % (field, child["id"]))
    if other not in [x["number"] for x in set_status.api_listing("%s/%s" % (issue_path(number), suffix))]:
        raise set_status.Failure("#%d isn't in #%d's %s read back" % (other, number, suffix))
    print("#%d is a sub-issue of #%d" % (other, number) if sub else "#%d is blocked by #%d" % (number, other))
    return 0


def unblock(number, other):
    path = issue_path(number) + "/dependencies/blocked_by"
    existing = {item["number"]: item["id"] for item in set_status.api_listing(path)}
    if other in existing:
        try:
            set_status.gh("api", "-X", "DELETE", "%s/%d" % (path, existing[other]), parse=False)
        except set_status.NotFound:
            pass  # A concurrent removal also satisfies the read-back.
        if any(item["number"] == other for item in set_status.api_listing(path)):
            raise set_status.Failure("#%d still lists #%d as a blocker" % (number, other))
    print("#%d has no blocker #%d" % (number, other))
    return 0


def set_state(number, wanted):
    """wanted is closed or open."""
    set_status.gh("issue", "close" if wanted == "closed" else "reopen", str(number), "--repo", set_status.REPOSITORY,
                  parse=False)
    found = set_status.gh("api", issue_path(number))["state"]
    if found != wanted:
        raise set_status.Failure("#%d's state read back is %s, not %s" % (number, found, wanted))
    print("#%d state: %s" % (number, wanted))
    return 0


def set_milestone(number, title):
    """`milestone`: title is an open milestone's, or none to remove it; the REST milestone is read back."""
    if title == "none":
        flags = ["--remove-milestone"]
    else:
        milestones = set_status.api_listing("repos/%s/milestones" % set_status.REPOSITORY)
        if title not in {m["title"] for m in milestones if m["state"] == "open"}:
            raise new_issue.Refusal("%s is not an open milestone of %s" % (title, set_status.REPOSITORY))
        flags = ["--milestone", title]
    set_status.gh("issue", "edit", str(number), "--repo", set_status.REPOSITORY, *flags, parse=False)
    found = (set_status.gh("api", issue_path(number)).get("milestone") or {}).get("title")
    if found != (None if title == "none" else title):
        raise set_status.Failure("#%d's milestone read back is %s, not %s" % (number, found, title))
    print("#%d milestone: %s" % (number, title))
    return 0


def check_iteration(ordered, title, day, number=None):
    """Validate the target. Only a Task under a Requirement already in the current iteration can inherit it."""
    if title == "none":
        return
    if title not in [found["title"] for found in ordered]:
        raise new_issue.Refusal("the Iteration field has no iteration %r" % title)
    current = ordered[new_issue.current_iteration(ordered, day)]["title"]
    if title == current:
        task = new_issue.read_back(number, require_local_parent=True) if number is not None else None
        if task and task["Type"] == "Task" and set_status.QUESTION_LABEL not in task["Labels"] and task["Parent"]:
            parent = new_issue.read_back(task["Parent"])
            if (parent["Type"] == "Requirement" and set_status.QUESTION_LABEL not in parent["Labels"]
                    and parent["Iteration"] == current):
                return
        raise new_issue.Refusal("%s is the current iteration; only the product owner puts work into it. Moving "
                                "an issue out of it is allowed" % title)


def set_iteration(number, title):
    """`iteration`: the field is read once, the value checked, then one mutation and the item's Iteration read back."""
    field = new_issue.iteration_field()
    check_iteration(new_issue.iterations(field), title, new_issue.today(), number)
    item = set_status.project_item(set_status.REPOSITORY, number)
    if item is None:
        raise set_status.Failure("#%d isn't on project %s" % (number, set_status.PROJECT))
    project_id = set_status.gh("project", "view", set_status.PROJECT, "--owner", set_status.OWNER, "--format",
                               "json")["id"]
    base = ["api", "graphql", "-f", "project=" + project_id, "-f", "item=" + item["id"], "-f", "field=" + field["id"]]
    if title == "none":
        set_status.gh(*base, "-f", "query=" + CLEAR_ITERATION)
    else:
        set_status.gh(*base, "-f", "iteration=" + new_issue.iteration_ids(field, title)[1],
                      "-f", "query=" + new_issue.SET_ITERATION)
    found = new_issue.read_back(number)["Iteration"]
    if found != (None if title == "none" else title):
        raise set_status.Failure("#%d's iteration read back is %s, not %s" % (number, found, title))
    print("#%d iteration: %s" % (number, "none (backlog)" if title == "none" else title))
    return 0


def valid(args):
    """True when args are one verb with its arguments in the shape USAGE shows (issue numbers are positive integers)."""
    verb, rest = args[0], args[1:]
    shapes = {"body": 2, "scope": 2, "comment": 2, "label": 3, "sub-issue": 2, "blocked-by": 2, "unblock": 2, "close": 1, "reopen": 1,
              "milestone": 2, "iteration": 2, "status": 2}
    if verb not in shapes or len(rest) != shapes[verb]:
        return False
    numbers = rest[:2] if verb in ("sub-issue", "blocked-by", "unblock") else rest[:1]
    return all(NUMBER.fullmatch(n) for n in numbers) and (verb != "label" or rest[1] in ("add", "remove")) and (
        verb != "label" or bool(rest[2].strip())) and (verb not in ("milestone", "iteration", "status")
                                                        or bool(rest[1].strip()))


def text_call(verb, args):
    """The call for body or comment, with the text read once; a UsageError is the caller's to report."""
    number, source = int(args[0]), args[1]
    text = state.read_source(source)
    if verb == "comment" and not text.strip():
        raise state.UsageError("the comment is blank")
    return lambda: (set_body if verb == "body" else add_comment)(number, source, text)


def refusing(call):
    """call, with a Refusal printed as one line and exit 2."""
    def run():
        try:
            return call()
        except new_issue.Refusal as error:
            print("edit-issue: %s" % error, file=sys.stderr)
            return 2
    return run


def main(args):
    if not args or not valid(args):
        print(USAGE, file=sys.stderr)
        return 1
    verb, rest = args[0], args[1:]
    if verb in ("sub-issue", "blocked-by") and rest[0] == rest[1]:
        print("edit-issue: can't link #%s to itself" % rest[0], file=sys.stderr)
        return 2
    if verb in ("body", "comment", "scope"):
        try:
            if verb=="scope":
                content=state.read_source(rest[1])
                call=lambda:set_scope(int(rest[0]),content)
            else:
                call = text_call(verb, rest)
        except state.UsageError as error:
            print("edit-issue: %s" % error, file=sys.stderr)
            return 1
    elif verb == "label":
        call = lambda: change_label(int(rest[0]), rest[1], rest[2])  # noqa: E731
    elif verb in ("sub-issue", "blocked-by"):
        call = lambda: link(verb, int(rest[0]), int(rest[1]))  # noqa: E731
    elif verb == "unblock":
        call = lambda: unblock(int(rest[0]), int(rest[1]))
    elif verb == "status":
        return set_status.main(rest)
    elif verb in ("milestone", "iteration"):
        call = lambda: (set_milestone if verb == "milestone" else set_iteration)(int(rest[0]), rest[1])  # noqa: E731
    else:
        call = lambda: set_state(int(rest[0]), "closed" if verb == "close" else "open")  # noqa: E731
    return set_status.reported("edit-issue", refusing(call), UNEXPECTED)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
