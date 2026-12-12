"""Fake `gh` for the set-status, start-task, plan-status, state, status-report, open-pr and new-issue tests. It
answers only the calls those scripts are expected to make, from a JSON state file (FAKE_GH_STATE), and appends each
call's argv as one JSON line to FAKE_GH_LOG. Any other call exits 1. Repository and tracker values come from the
project.json beside this executable's real repository root, or FAKE_GH_PROJECT for a copied-project fixture.

State keys: project {id, title}, fields [...], items [...], sub_issues {"<n>": [...]} (paged; a value that isn't a
list is printed as given), rest_issues {"<n>": {...}}
(for `api repos/<repository>/issues/<n>`; a missing number is an HTTP 404; an issue of another repository is keyed
"<owner>/<name>#<n>" for the read-back and sub-issue queries; with no rest_issues key, every
issue is an open one with no type and no labels, and a body whose one criterion QA ticked), comments {"<n>" |
"<owner>/<repo>#<n>": [...]} (the comment objects `api repos/<owner>/<repo>/issues/<n>/comments` pages, oldest
first, any JSON value; "<n>" is an issue in the configured repository; default none; fail_comments makes that call
exit 1; `api repos/<owner>/<repo>/issues/<n>/comments --paginate --slurp` answers every page, 30 comments each, as
one list of lists, fails the same way with fail_comments, fails when the comments need fail_comments_page pages, and
prints slurp_raw["<n>"] as given when that key is set), issues [...] (for
`issue list`), closing_prs {"<n>": [{"number", "state"}, ...]} (the closedByPullRequestsReferences nodes of issue
<n>, any JSON value; a created PR whose closing lists <n> is added to a list, in its optional state, default OPEN,
except a submitted PR that wasn't edited; closing_count_extra makes its totalCount larger), stack {...} (for
`stack view --json`), open_prs (the open PRs, newest first, as REST pull objects; `api
repos/<repository>/pulls?state=open&sort=created&direction=desc&per_page=1` answers the first, or the
value as given when it isn't a list; default none), main_sha (the head commit `api
repos/<repository>/branches/main` answers), pr {number, url, closing: [...], state} (`pr create` with
--base, --title and --body-file prints url, marks it created and records the base; `stack submit --auto --open` marks
it created and submitted and gives the stack's current branch its pr entry; `pr edit <url> --title --body-file` marks a
created PR edited; `pr view <url> --json number,closingIssuesReferences` answers only for a created PR, with no closing
references for a submitted PR that wasn't edited, and `pr view <url> --json baseRefName,mergeable` with the recorded
base and the state's mergeable (default MERGEABLE); its threads [...] are the reviewThreads nodes `api graphql`
answers for a created PR, 100 a page, and thread_cursors [...] scripts that read's endCursors (review_threads_answer)),
delivered_pr {number, body, headRefName, headRefOid, commits,
closingIssuesReferences} (delivery_check.py's `pr view <number> --repo <repository> --json
number,body,headRefName,headRefOid,closingIssuesReferences` prints it as given, its commits included, before any pr
entry is consulted; set_status.py's `pr view <number> --repo <repository> --json body` prints only its body (body_reads [...] answers
the successive body reads first, each removed from the state as read, so a row can edit the body between reads) and
`pr edit <number> --repo <repository> --body-file <path>` replaces that body, or with fail_pr_edit exits 1;
set_status.py's `pr view <number> --repo <repository> --json headRefOid` prints
only its headRefOid, or the text head_read_output, or with fail_head_read exits 1; head_reads [...] answers the
successive headRefOid reads first, each removed from the state as read: a SHA is printed as the headRefOid and null
exits 1, so a row can move the head between reads, a push during set-status), new_issue {number, url} (`issue create` with exactly --repo
<repository>, --title and --body-file, and the optional repeated --label and --blocked-by and the optional --type,
--milestone and --parent, records the title as its `title` and the body file's UTF-8 text as its `body`, adds its
rest_issues record (type {"name"}, labels, milestone {"title"}, parent number, blocked_by numbers) unless one is
already there, and prints url; the read-back query's `body` is the recorded body, or read_back_body when the state
has it; the issue isn't on the project until `project item-add`), new_issues [{number, url}]
(each `issue create` takes the next entry as new_issue, so one run can file several issues), close_after_create (each
created issue's record is closed at once), repo_labels [names] (the repository's labels; default DEFAULT_LABELS),
milestones [{"title", "state"}] (the milestones; default MVP and Preview, open), project_value (what the project query
answers as projectV2, any JSON value), query_failures {"project" | "validate" | "question" | "issue_fields" |
"iteration" | "milestones" | "closing" | "project_item": {"error": stderr text, "code": exit code (default 1), "output": stdout text}} (that one
GraphQL read prints the output, then the error, and exits with the code; with no error and code 0 it prints the output
as given), iteration_field {id, configuration}
(the Iteration field query's answer, each iteration with a startDate and duration; default DEFAULT_ITERATION_FIELD:
MVP1 to MVP6 of 14 days, MVP1 from a week before today, and the completed Done0 before it), new_item_iteration (the iteration title that
`project item-add` gives the new item; an item's own `iteration` key is its Iteration value and its `type` key the
name of its issue's type, none by default; new_issue.py's Task-count query pages those items 100 at a time, and
fail_task_counts makes it exit 1; set_status.py's In Progress query pages those items' Status, number, title and
type 100 at a time, and fail_in_progress, in_progress_errors and in_progress_stuck break it), current_pr (the currentBranch
entry `pr status --json number,url,state` prints; left out when absent, as the real gh does for a branch without a
PR), edit-issue.sh's writes (`issue edit <n> --repo` with --body-file, --add-label or --remove-label, `issue comment`,
`issue close`, `issue reopen`, `issue edit <n> --repo --milestone <title>` or `--remove-milestone`, and `api -X POST repos/<repository>/issues/<n>/sub_issues -F sub_issue_id=<id>` or
`.../dependencies/blocked_by -F issue_id=<id>`) change the rest_issues record (body, labels, state, with an "id" for the
link calls), comments, sub_issues or blocked_by {"<n>": [...]} (the records `api .../dependencies/blocked_by` lists);
the Iteration mutation of `api graphql` has a clearing twin, clearProjectV2ItemFieldValue (project, item and field; iteration_noop and fail_iteration_mutation apply);
train_ref_records [{"ref", "object": {"sha"}}, ...] (the refs `api repos/<repository>/git/matching-refs/heads/<prefix>`
answers, those whose "ref" starts with refs/heads/<prefix>, all in one unpaged answer as GitHub gives them; any JSON
value that isn't a list is printed as given; default none), closing_merges {"<n>": [{"number", "state", "mergeCommit":
{"oid"} | null}, ...]} (the nodes of the GraphQL closedByPullRequestsReferences(first: 100, includeClosedPrs: true)
{ totalCount nodes { number state mergeCommit { oid } } } query about issue <n>, with the list's length as totalCount, plus
closing_merges_extra when set; default none) and compare {"<head sha>...<commit sha>": "<status>"} (the
status `api repos/<repository>/compare/<head sha>...<commit sha>` answers; a pair that isn't listed is `ahead`);
fail_issue_write makes them exit 1, fail_link_when_linked makes only a blocked-by POST exit 1 once its issue already
has a blocker, and write_noop makes them succeed and change nothing, sub_issues_later
{"<n>": [...]} (the sub-issues every read after the first answers, as if one were added between them) and optional
flags: fail_sub_issues (the sub_issues call exits 1; a string is its stdout), edit_noop (item-edit succeeds but
changes nothing), edit_removes (item-edit succeeds but the item leaves the project, as if someone removed it at the
same time), total_count_extra and field_count_extra (item-list, status_report.py's filtered query or field-list
reports more than it returns),
fail_stack, fail_issues, fail_issue_create, fail_issue_create_after_url (the issue is made with no parent, type or
blockers set, its URL is printed, and gh exits 1; a {"code": <n>, "text": <stderr>} value prints that text on stderr
and exits n instead), fail_issue_create_no_url (the same, with no URL printed, as gh does
when its parent or blocker step fails), iteration_noop (the Iteration mutation succeeds but changes nothing),
fail_iteration_mutation (the Iteration mutation exits 1), fail_iteration_item and noop_iteration_item (the item ID whose
Iteration mutation exits 1, or succeeds and changes nothing), fail_sub_issue_read (new_issue.py's sub-issue query about a
Feature, which answers the Feature's own project items and the REST records whose parent it is, 100 a page, exits 1),
sub_read_changes {"<n>": {"feature_iteration": title, "requirement": [number, title]}} (before the Nth read of a
Feature's sub-issues answers, the Feature's Iteration moves to the title and the Requirement is filed under it in
that iteration, as if another run did it between two reads), hide_from_sub_read [numbers] (the sub-issue query
leaves those issues out, as if the read didn't show them yet) and fail_issue_fields (the read-back
query about that issue number exits 1),
fail_pr_create, fail_stack_submit, fail_pr_edit, fail_pr_view,
fail_pr_status, fail_review_threads, fail_open_prs, fail_main_branch and fail_open_pr_list (that call exits 1),
open_pr_count_extra (the open-PR query's totalCount is larger), fail_stack_after_submit (stack view exits 1 once the PR
was submitted), submit_skips_current (stack submit gives the current branch no pr entry), submit_pr_state (the
state of the pr entry stack submit gives the current branch; default OPEN), expect_cwd (every call from another
directory exits 1; a relative path is taken from the state file's folder), raw_output
{"api" | "graphql" | "<subcommand>": text} (that call prints the text and exits 0) and raw_error
{"api" | "graphql" | "<subcommand>": text} (that call prints the text on stderr and exits raw_error_code, default 1),
and raw_pages {"<api path with its query>": value} (that one page of a sub-issue or comment listing prints the value
as JSON instead of its slice). Raw text is written as UTF-8 whatever the locale, and a lone surrogate from U+DC80 to U+DCFF is written as the byte it
stands for (surrogateescape), so a test can print bytes that aren't UTF-8.

set_status.py's review read (`query ReviewGate(`, review_gaps; one aliased PR per number) answers from review_reads
{"<pr>": {head, threads [...], reviews [...]}} (default: no threads and a review on the PR's head; threads are paged
100 at a time) and fails with fail_review_read.

The record-exemption skill's script's calls (#2334): delivered_head_ref {git_dir, ref} makes the delivered PR's headRefOid the commit
`git --git-dir <git_dir> rev-parse <ref>` names at the time of each `pr view`, as GitHub's head moves with a push;
fail_pr_view_after_post makes `pr view` exit 1 once a comment was posted; `pr list --repo <repository> --state open
--limit 200 --json number,headRefName` answers pr_list (fail_pr_list exits 1); `api repos/<repository>/issues/<n>/comments
-X POST -F body=@<file>` (`@-` reads stdin) appends a comment by `poster` (default a11smiles) with id 9001 plus the
number of comments the state holds, and html_url https://github.com/<repository>/pull/<n>#issuecomment-<id> to comments["<n>"], records its id in `posted`,
and prints it (fail_comment_post exits 1); hide_posted leaves the posted comments out of every comments read;
comments_once lists the comments on the first read only (later reads list comments_after, default none); main_reads [...] answers the successive reads of main's head.

Like the real gh, `project item-edit` prints plain text unless it is given `--format json`. `api graphql` answers the
review-threads query open_pr.py makes about the created PR, set_status.py's closing-PR query from closing_prs, its
open-PR query from open_prs (each with a body, default empty, and its head sha as headRefOid) and the created PR, and
status_report.py's filtered query for the Not Ready and Needs Review items, from the items list (a page of `first`
items, after the cursor `after` when given), and the one issue-to-project-items query set_status.py makes, from the
items list; it lists, before the issue's item,
decoy items with the configured project number for a user and another organization, and with the configured
organization and the next project number.

select_next.py's paged query for the items of project 2 (its Status, Iteration title and, for an issue, number, title,
state, creation time, issue type and labels; matched on its createdAt field) is answered from select_items, a list of
{number, title, status (a name, or a dictionary answered as given), iteration, labels [...], createdAt, state (default
OPEN; None is answered as null), repository (default the configured
one), type, draft} (a draft item has an empty content), each page read adding one to the state's select_calls, in the order of select_order, a list of issue numbers, when given, else as listed; a page holds
select_page_size items (default 100) after the cursor `after`, and select_total makes totalCount differ from the
items listed. fail_select_items and fail_iteration_field make that query and the Iteration-field query exit 1.
iteration_changes, a dict, is merged into every iteration of the Iteration field's answer (a title of None, a bad
startDate).
select_page_info, a dict, is merged into each page's pageInfo (for a page with no endCursor), and select_page_drop,
a list of pageInfo keys, removes them; the call that is the 21st select page fails, so a reader that never stops
paging fails instead of hanging. Output that
isn't a page at all uses select_raw, the text only the items query prints (the Iteration-field and task reads stay
valid, so a failure the test sees is the items query's); raw_output["graphql"] replaces every GraphQL answer.
"""
import datetime
import json
import os
import re
import subprocess
import sys

with open(os.environ.get("FAKE_GH_PROJECT", os.path.join(os.path.dirname(os.path.realpath(__file__)),
               "..", "..", "..", "..", ".process", "project.json")), encoding="utf-8") as project_file:
    PROJECT_DATA = json.load(project_file)
OWNER = PROJECT_DATA["tracker"]["owner"]
PROJECT = PROJECT_DATA["tracker"]["number"]
REPOSITORY = PROJECT_DATA["repository"]["slug"]
REPOSITORY_OWNER, _, NAME = REPOSITORY.partition("/")
DEFAULT_LABELS = ["bug", "question", "debt", "tooling", "enhancement", "stream:tools", "stream:commerce"]
DEFAULT_MILESTONES = [{"title": "MVP", "state": "open"}, {"title": "Preview", "state": "open"}]
def iteration_entry(identifier, title, first, days=14):
    """An iteration of the field, with the startDate (a calendar date, as GitHub prints it) and duration in days."""
    start = datetime.date.today() + datetime.timedelta(days=first)
    return {"id": identifier, "title": title, "startDate": start.isoformat(), "duration": days}


# MVP1 holds today with a week either side, so a run across midnight stays inside it; MVP2 to MVP6 follow it in turn.
DEFAULT_ITERATION_FIELD = {"id": "PVTIF_test_iteration", "configuration": {
    "iterations": [iteration_entry("it_mvp%d" % n, "MVP%d" % n, -7 + 14 * (n - 1)) for n in range(1, 7)],
    "completedIterations": [iteration_entry("it_done", "Done0", -21)]}}
ITERATION_NAME = PROJECT_DATA["tracker"].get("iterationField", "Iteration")
STATUS_NAME = PROJECT_DATA["tracker"].get("statusField", "Status")
SUB_ISSUES = re.compile(r"repos/%s/issues/(\d+)/sub_issues(?:\?(.*))?" % re.escape(REPOSITORY))
REST_ISSUE = re.compile(r"repos/%s/issues/(\d+)" % re.escape(REPOSITORY))
REST_MILESTONES = re.compile(r"repos/%s/milestones\?per_page=([1-9]\d*)&page=([1-9]\d*)" % re.escape(REPOSITORY))
COMMENTS = re.compile(r"repos/([^/?]+/[^/?]+)/issues/(\d+)/comments(?:\?(.*))?")
ISSUE_URL = re.compile(r"https://github\.com/([^/]+/[^/]+)/issues/(\d+)")
# The node fields of the review-threads query that the fake answers, as the real query names them (saved from PR #353).
THREAD_FIELDS = ("pullRequest", "nodes", "isResolved", "path", "line", "originalLine", "comments(first: 1)", "author",
                 "login", "body")

# The body of an issue the state doesn't describe: one acceptance criterion that QA ticked and recorded, as
# .process/scripts/criteria.py writes it (#2316), so a task that reaches Complete in a test has met that rule.
TICKED_BODY = ("### Acceptance criteria\n\n- [x] 1. Given a task, when it is complete, then QA has ticked this.\n\n"
               '<!-- criteria-ledger {"1": {"by": "qa-analyst", "evidence": "test fixture", "hash": "46d51a9b825b"}} -->\n')

argv = sys.argv[1:]
with open(os.environ["FAKE_GH_LOG"], "a") as log:
    log.write(json.dumps(argv) + "\n")
state_path = os.environ["FAKE_GH_STATE"]
with open(state_path) as f:
    state = json.load(f)


def fail(message):
    print("fake gh: " + message, file=sys.stderr)
    sys.exit(1)


def parse(args, flags):
    """Split args into positionals and --flag values; any flag not in `flags` fails."""
    positional, values, i = [], {}, 0
    while i < len(args):
        if args[i].startswith("--"):
            name = args[i][2:]
            if name not in flags or i + 1 >= len(args):
                fail("unexpected flag " + args[i])
            values[name] = args[i + 1]
            i += 2
        else:
            positional.append(args[i])
            i += 1
    return positional, values


def project_call(args, flags, required):
    positional, values = parse(args, flags | {"owner", "format"})
    if positional != [str(PROJECT)] or values.get("owner") != OWNER or values.get("format") != "json":
        fail("unexpected project call " + json.dumps(args))
    for name in required:
        if name not in values:
            fail("missing --" + name)
    return values


def save():
    with open(state_path, "w") as f:
        json.dump(state, f)


def emit(value):
    print(json.dumps(value))
    sys.exit(0)


def emit_raw(stream, text, code):
    stream.buffer.write((text + "\n").encode("utf-8", "surrogateescape"))
    stream.buffer.flush()
    sys.exit(code)


# A relative expect_cwd is taken from the state file's folder, which run_set_status.run also runs the script from.
if "expect_cwd" in state and os.path.realpath(os.getcwd()) != os.path.realpath(
        os.path.join(os.path.dirname(state_path), state["expect_cwd"])):
    fail("called from %s, not the project directory" % os.getcwd())

raw_key = "graphql" if argv[:2] == ["api", "graphql"] else argv[0] if argv[:1] == ["api"] else \
    argv[1] if len(argv) > 1 else ""
raw = state.get("raw_output", {}).get(raw_key)
if raw is not None:
    emit_raw(sys.stdout, raw, 0)
raw = state.get("raw_error", {}).get(raw_key)
if raw is not None:
    emit_raw(sys.stderr, raw, state.get("raw_error_code", 1))
# G5: L249 -> L251-L254 ../../status_report.py:L53 ../../record_exemption.py:L439-L443
if argv[:2] == ["pr", "list"]:
    # The status report reads closing references; record-exemption explicitly scopes its branch listing to the repo.
    positional, values = parse(argv[2:], {"repo", "state", "limit", "json"})
    allowed = ({"state": "open", "limit": "200", "json": "number,title,body,headRefName,closingIssuesReferences"},
               {"repo": REPOSITORY, "state": "open", "limit": "200", "json": "number,headRefName"})
    if positional or values not in allowed:
        fail("unexpected pr list call " + json.dumps(argv))
    if state.get("fail_pr_list"):
        fail("HTTP 502: Bad Gateway")
    emit(state.get("pr_list", []))

if argv[:2] == ["issue", "list"]:
    _, values = parse(argv[2:], {"state", "limit", "json"})
    if values != {"state": "open", "limit": "10", "json": "number,title,createdAt"}:
        fail("unexpected issue list call " + json.dumps(argv))
    if state.get("fail_issues"):
        fail("HTTP 502: Bad Gateway")
    emit(state["issues"])

if argv[:2] == ["stack", "view"]:
    if argv[2:] != ["--json"]:
        fail("unexpected stack view call " + json.dumps(argv))
    if state.get("fail_stack"):
        fail("not in a stack")
    if state.get("fail_stack_after_submit") and state.get("pr", {}).get("submitted"):
        fail("HTTP 502: Bad Gateway")
    emit(state["stack"])

if argv[:2] == ["stack", "submit"]:
    # Like gh stack submit --auto: the current branch gets a PR with an auto-generated body, which closes nothing
    # until `pr edit` sets the body file. submit_skips_current leaves the current branch without a PR.
    if argv[2:] != ["--auto", "--open"]:
        fail("unexpected stack submit call " + json.dumps(argv))
    if state.get("fail_stack_submit"):
        fail("failed to push: HTTP 502")
    state["pr"].update(created=True, submitted=True)
    for branch in state["stack"]["branches"]:
        if branch.get("isCurrent") and not state.get("submit_skips_current"):
            branch["pr"] = {"number": state["pr"]["number"], "url": state["pr"]["url"],
                            "state": state.get("submit_pr_state", "OPEN")}
    save()
    print("Created 1 PR")
    sys.exit(0)

if argv[:2] == ["pr", "edit"] and "delivered_pr" in state:
    # set_status.py's Lane-line write: `pr edit <number> --repo <repository> --body-file <path>` replaces
    # delivered_pr's body with the file's text; fail_pr_edit makes it exit 1.
    positional, values = parse(argv[2:], {"repo", "body-file"})
    if positional != [str(state["delivered_pr"]["number"])] or values.get("repo") != REPOSITORY or \
            "body-file" not in values:
        fail("unexpected pr edit call " + json.dumps(argv))
    if state.get("fail_pr_edit"):
        fail("HTTP 502: Bad Gateway")
    with open(values["body-file"], encoding="utf-8") as f:
        state["delivered_pr"]["body"] = f.read()
    save()
    print("https://github.com/%s/pull/%d" % (REPOSITORY, state["delivered_pr"]["number"]))
    sys.exit(0)

if argv[:2] == ["pr", "edit"]:
    positional, values = parse(argv[2:], {"title", "body-file"})
    pr = state.get("pr", {})
    if positional != [pr.get("url")] or set(values) != {"title", "body-file"}:
        fail("unexpected pr edit call " + json.dumps(argv))
    if state.get("fail_pr_edit") or not pr.get("created"):
        fail("no pull requests found")
    with open(values["body-file"], encoding="utf-8") as f:
        pr.update(edited=True, body=f.read())
    save()
    print(pr["url"])
    sys.exit(0)

if argv[:2] == ["pr", "status"]:
    # Like the real gh: currentBranch is left out when the current branch has no PR, and is the PR's entry (open,
    # merged or closed) when it has one.
    if argv[2:] != ["--json", "number,url,state"]:
        fail("unexpected pr status call " + json.dumps(argv))
    if state.get("fail_pr_status"):
        fail("HTTP 502: Bad Gateway")
    status = {"createdBy": [], "needsReview": []}
    if "current_pr" in state:
        status["currentBranch"] = state["current_pr"]
    emit(status)

if argv[:2] == ["pr", "create"]:
    _, values = parse(argv[2:], {"base", "title", "body-file"})
    if set(values) != {"base", "title", "body-file"}:
        fail("unexpected pr create call " + json.dumps(argv))
    if state.get("fail_pr_create"):
        fail("pull request create failed: HTTP 422")
    with open(values["body-file"], encoding="utf-8") as f:
        state["pr"].update(created=True, base=values["base"], body=f.read())
    save()
    print(state["pr"]["url"])
    sys.exit(0)

def stored_issue(number):
    """The REST record edit-issue.sh's writes change; a number with no record is an HTTP 404."""
    found = state.get("rest_issues", {}).get(str(number))
    if found is None:
        fail("Not Found (HTTP 404)")
    return found


if argv[:2] in (["issue", "edit"], ["issue", "comment"], ["issue", "close"], ["issue", "reopen"]):
    # edit-issue.sh's writes. fail_issue_write makes any of them exit 1; write_noop makes it succeed and change
    # nothing, so the read-back differs.
    flags = argv[3:]
    removing = "--remove-milestone" in flags  # a boolean flag, unlike the others
    positional, values = parse([a for a in flags if a != "--remove-milestone"],
                               {"repo", "body-file", "add-label", "remove-label", "milestone"})
    if len(argv) < 4 or not argv[2].isdigit() or values.get("repo") != REPOSITORY:
        fail("unexpected issue write call " + json.dumps(argv))
    record = stored_issue(argv[2])
    if state.get("fail_issue_write"):
        fail("HTTP 502: Bad Gateway")
    if state.get("write_noop"):
        print("https://github.com/%s/issues/%s" % (REPOSITORY, argv[2]))
        sys.exit(0)
    if argv[1] == "edit" and "body-file" in values:
        with open(values["body-file"], encoding="utf-8") as f:
            record["body"] = f.read()
    elif argv[1] == "edit" and "add-label" in values:
        record["labels"].append({"name": values["add-label"]})
    elif argv[1] == "edit" and "milestone" in values:
        record["milestone"] = {"title": values["milestone"]}
    elif argv[1] == "edit" and removing:
        record["milestone"] = None
    elif argv[1] == "edit" and "remove-label" in values:
        record["labels"] = [x for x in record["labels"] if x["name"] != values["remove-label"]]
    elif argv[1] == "comment" and "body-file" in values:
        with open(values["body-file"], encoding="utf-8") as f:
            state.setdefault("comments", {}).setdefault(argv[2], []).append({"body": f.read()})
    elif argv[1] in ("close", "reopen") and len(argv) == 5:
        record["state"] = "closed" if argv[1] == "close" else "open"
    else:
        fail("unexpected issue write call " + json.dumps(argv))
    save()
    print("https://github.com/%s/issues/%s" % (REPOSITORY, argv[2]))
    sys.exit(0)

LINK = re.compile(r"repos/%s/issues/(\d+)/(sub_issues|dependencies/blocked_by)" % re.escape(REPOSITORY))

if argv[:3] == ["api", "-X", "DELETE"] and len(argv) == 4:
    deletion = re.fullmatch(r"repos/%s/issues/(\d+)/dependencies/blocked_by/(\d+)" % re.escape(REPOSITORY), argv[3])
    if deletion:
        number, database_id = deletion.groups()
        if not state.get("write_noop"):
            edges = state.get("blocked_by", {}).get(number, [])
            state["blocked_by"][number] = [item for item in edges if item["id"] != int(database_id)]
            removed = {item["number"] for item in edges if item["id"] == int(database_id)}
            record = state.get("rest_issues", {}).get(number, {})
            if "blocked_by" in record:
                record["blocked_by"] = [n for n in record["blocked_by"] if n not in removed]
            save()
        sys.exit(0)

if argv[:3] == ["api", "-X", "POST"] and len(argv) == 6 and LINK.fullmatch(argv[3]) and argv[4] == "-F":
    # A sub-issue or blocked-by link: `-F sub_issue_id=<database id>` or `-F issue_id=<database id>`.
    match = LINK.fullmatch(argv[3])
    field, _, value = argv[5].partition("=")
    if field != ("sub_issue_id" if match.group(2) == "sub_issues" else "issue_id") or not value.isdigit():
        fail("unexpected link call " + json.dumps(argv))
    holder = stored_issue(match.group(1))
    linked = [r for r in state.get("rest_issues", {}).values() if r.get("id") == int(value)]
    if not linked:
        fail("Not Found (HTTP 404)")
    if state.get("fail_issue_write"):
        fail("HTTP 502: Bad Gateway")
    # fail_link_when_linked: a blocked-by POST fails once the issue already has a blocker (made earlier, or there).
    if state.get("fail_link_when_linked") and (state.get("blocked_by", {}).get(match.group(1))
                                               or holder.get("blocked_by")):
        fail("HTTP 502: Bad Gateway")
    if not state.get("write_noop"):
        key = "sub_issues" if match.group(2) == "sub_issues" else "blocked_by"
        state.setdefault(key, {}).setdefault(match.group(1), []).append(linked[0])
        if key == "blocked_by" and linked[0]["number"] not in holder.get("blocked_by", []):
            holder.setdefault("blocked_by", []).append(linked[0]["number"])
        save()
    emit(linked[0])

if argv[:1] == ["api"] and len(argv) == 2 and LINK.fullmatch(argv[1].partition("?")[0]) and "blocked_by" in argv[1]:
    # Like the real gh api: a page of the issue's blocked-by list (per_page default 30, page default 1); a value that
    # isn't a list is printed as given; fail_blocked_by [numbers] makes the listing of those issues exit 1 and raw_pages
    # {"<api path with its query>": value} replaces one page.
    number = LINK.fullmatch(argv[1].partition("?")[0]).group(1)
    if int(number) in state.get("fail_blocked_by", []) or number in state.get("fail_blocked_by", []):
        print(json.dumps({"message": "Server Error", "status": "502"}))
        fail("HTTP 502: Bad Gateway")
    if argv[1] in state.get("raw_pages", {}):
        emit(state["raw_pages"][argv[1]])
    query = dict(pair.split("=", 1) for pair in argv[1].partition("?")[2].split("&") if pair)
    per_page, page = int(query.get("per_page", "30")), int(query.get("page", "1"))
    found = state.get("blocked_by", {}).get(number, [])
    emit(found[(page - 1) * per_page:page * per_page] if isinstance(found, list) else found)

TRAIN_REFS = re.compile(r"repos/%s/git/matching-refs/heads/([^?]+)(?:\?.*)?" % re.escape(REPOSITORY))
COMPARE = re.compile(r"repos/%s/compare/(.+)\.\.\.([0-9a-f]{40})" % re.escape(REPOSITORY))

if argv[:1] == ["api"] and len(argv) == 2 and TRAIN_REFS.fullmatch(argv[1]):
    # The refs matching-refs lists, as GitHub answers it: every ref in one array, whatever the query (the endpoint
    # isn't paginated). State train_refs: branch names as given (a test may list one outside the prefix).
    # train_ref_heads maps branch names to commit SHAs for start_task.py's ancestor-blocker check.
    if state.get("fail_train_refs"):
        fail("HTTP 502: Bad Gateway")
    if argv[1] in state.get("raw_pages", {}):
        emit(state["raw_pages"][argv[1]])
    if "train_ref_records" in state:
        # start_task.py's own-blocker check (#2308): every record whose name starts with the prefix, in one unpaged
        # answer as GitHub gives it; a value that isn't a list is printed as given.
        records = state["train_ref_records"]
        if not isinstance(records, list):
            emit(records)
        prefix = "refs/heads/" + TRAIN_REFS.fullmatch(argv[1]).group(1)
        emit([r for r in records if r.get("ref", "").startswith(prefix)])
    if "train_ref_heads" in state:
        prefix = TRAIN_REFS.fullmatch(argv[1]).group(1)
        emit([{"ref": "refs/heads/" + name, "object": {"type": "commit", "sha": sha}}
              for name, sha in state["train_ref_heads"].items() if name.startswith(prefix)])
    found = state.get("train_refs", [])
    if not isinstance(found, list):
        emit(found)
    refs = [{"ref": "refs/heads/" + name} for name in found]
    emit(refs)

if argv[:1] == ["api"] and len(argv) == 2 and COMPARE.fullmatch(argv[1].partition("?")[0]):
    # state compare {"<branch>...<sha>": answer}: the compare API's answer, any JSON value; an unlisted pair is a 404.
    base, head = COMPARE.fullmatch(argv[1].partition("?")[0]).groups()
    if state.get("fail_compare"):
        fail("HTTP 502: Bad Gateway")
    if argv[1] in state.get("raw_pages", {}):
        emit(state["raw_pages"][argv[1]])
    key = "%s...%s" % (base, head)
    if re.fullmatch(r"[0-9a-f]{40}", base):
        emit({"status": state.get("compare", {}).get(key, "ahead")})
    if key not in state.get("compare", {}):
        fail("Not Found (HTTP 404)")
    emit(state["compare"][key])

def issue_create_values(args):
    """The --flag values of an `issue create` call; --label and --blocked-by repeat and take comma lists, as gh's."""
    flags = {"repo", "title", "body-file", "label", "type", "milestone", "parent", "blocked-by"}
    values = {}
    for i in range(0, len(args), 2):
        name = args[i][2:]
        if not args[i].startswith("--") or name not in flags or i + 1 >= len(args):
            fail("unexpected issue create call " + json.dumps(["issue", "create"] + args))
        if name in ("label", "blocked-by"):
            values.setdefault(name, []).extend(args[i + 1].split(","))
        elif name in values:
            fail("repeated --" + name)
        else:
            values[name] = args[i + 1]
    return values


def new_issue_record(number, values, partial):
    """The new issue's REST record; a partial create (gh's deferred steps failed) leaves out type, parent and
    blockers."""
    return {"number": number, "state": "open",
            "type": None if partial or "type" not in values else {"name": values["type"]},
            "labels": [{"name": name} for name in values.get("label", [])],
            "milestone": {"title": values["milestone"]} if "milestone" in values else None,
            "parent": None if partial or "parent" not in values else int(values["parent"]),
            "blocked_by": [] if partial else [int(n) for n in values.get("blocked-by", [])]}


if argv[:2] == ["issue", "create"]:
    values = issue_create_values(argv[2:])
    if not {"repo", "title", "body-file"} <= set(values) or values["repo"] != REPOSITORY:
        fail("unexpected issue create call " + json.dumps(argv))
    if state.get("fail_issue_create"):
        fail("HTTP 422: Validation Failed")
    if state.get("new_issues"):
        state["new_issue"] = state["new_issues"].pop(0)
    with open(values["body-file"], encoding="utf-8") as f:
        values["body"] = f.read()
    state["new_issue"].update(title=values["title"], body=values["body"])
    # The new issue's REST record, unless the state already has one for its number (as if GitHub showed the issue
    # otherwise).
    number = state["new_issue"]["number"]
    partial = bool(state.get("fail_issue_create_after_url") or state.get("fail_issue_create_no_url"))
    state.setdefault("rest_issues", {}).setdefault(
        str(number), dict(new_issue_record(number, values, partial), title=values["title"], body=values["body"]))
    if not partial and values.get("parent"):
        state.setdefault("sub_issues", {}).setdefault(values["parent"], []).append(state["rest_issues"][str(number)])
    if state.get("close_after_create"):
        state["rest_issues"][str(number)]["state"] = "closed"
    save()
    if state.get("fail_issue_create_no_url"):
        fail("resolving --parent reference: HTTP 502: Bad Gateway")
    print(state["new_issue"]["url"])
    after = state.get("fail_issue_create_after_url")
    if isinstance(after, dict):  # {"code": <exit>, "text": <stderr>}: gh's rate limit after the URL, say
        sys.stdout.flush()
        print(after["text"], file=sys.stderr)
        sys.exit(after["code"])
    if after:
        sys.exit(1)
    sys.exit(0)

if argv[:2] == ["pr", "view"] and argv[2:3] and argv[2] in state.get("delivered_prs", {}):
    # verify-train's PRs (#2324): delivered_prs {"<n>": {number, body, headRefName, headRefOid, commits,
    # closingIssuesReferences, head_ref: {git_dir, ref}}} answers `pr view <n> --repo <repository> --json <FIELDS>` for
    # each PR of a train; head_ref, when given, names the headRefOid at the time of the read.
    found = dict(state["delivered_prs"][argv[2]])
    positional, values = parse(argv[2:], {"repo", "json"})
    if values != {"repo": REPOSITORY, "json": "number,body,headRefName,headRefOid,closingIssuesReferences"}:
        fail("unexpected pr view call " + json.dumps(argv))
    head_ref = found.pop("head_ref", None)
    if head_ref:
        found["headRefOid"] = subprocess.run(["git", "--git-dir", head_ref["git_dir"], "rev-parse", head_ref["ref"]],
                                             capture_output=True, text=True).stdout.strip()
    if state.get("train_head_reads"):
        found["headRefOid"] = state["train_head_reads"].pop(0)
        save()
    emit(found)

if argv[:2] == ["pr", "view"] and "delivered_pr" in state:
    if state.get("fail_pr_view_after_post") and state.get("posted"):
        fail("HTTP 502: Bad Gateway")
    if "delivered_head_ref" in state:
        found = subprocess.run(["git", "--git-dir", state["delivered_head_ref"]["git_dir"], "rev-parse",
                                state["delivered_head_ref"]["ref"]], capture_output=True, text=True)
        state["delivered_pr"]["headRefOid"] = found.stdout.strip()
    positional, values = parse(argv[2:], {"repo", "json"})
    if positional != [str(state["delivered_pr"]["number"])] or values.get("repo") != REPOSITORY or (
            values.get("json") not in ("number,body,headRefName,headRefOid,closingIssuesReferences", "headRefOid",
                                       "body")):
        fail("unexpected pr view call " + json.dumps(argv))
    if values["json"] == "body":
        if state.get("body_reads"):
            read = state["body_reads"].pop(0)
            save()
            emit({"body": read})
        emit({"body": state["delivered_pr"]["body"]})
    if values["json"] == "headRefOid":
        if state.get("fail_head_read"):
            fail("HTTP 502: Bad Gateway")
        if "head_read_output" in state:
            emit_raw(sys.stdout, state["head_read_output"], 0)
        if state.get("head_reads"):
            read = state["head_reads"].pop(0)
            save()
            if read is None:
                fail("HTTP 502: Bad Gateway")
            emit({"headRefOid": read})
        emit({"headRefOid": state["delivered_pr"]["headRefOid"]})
    emit(state["delivered_pr"])

if argv[:2] == ["pr", "view"]:
    positional, values = parse(argv[2:], {"json"})
    pr = state.get("pr", {})
    if positional != [pr.get("url")] or values.get("json") not in ("number,closingIssuesReferences",
                                                                   "baseRefName,mergeable"):
        fail("unexpected pr view call " + json.dumps(argv))
    if state.get("fail_pr_view") or not pr.get("created"):
        fail("no pull requests found")
    if values["json"] == "baseRefName,mergeable":
        emit({"baseRefName": pr["base"], "mergeable": state.get("mergeable", "MERGEABLE")})
    emit({"number": pr["number"],
          "closingIssuesReferences": [] if pr.get("submitted") and not pr.get("edited") else pr["closing"]})


def project_node(item_id, number, login, status):
    owner = {} if login is None else {"login": login}
    return {"id": item_id, "project": {"number": number, "owner": owner},
            "fieldValueByName": None if status is None else {"name": status}}


def iteration_node(item, number, login, status, iteration):
    owner = {} if login is None else {"login": login}
    return {"id": item, "project": {"number": number, "owner": owner},
            "status": None if status is None else {"name": status},
            "iteration": None if iteration is None else {"title": iteration}}


def issue_iteration_answer(variables, argv):
    """issue-iteration.sh's query about issue n: the state's issue_iterations {"<n>": {"has_next": bool, "items":
    [{"login": owner login, "number": project number, "iteration": {title, startDate, duration} or None}]}}; an
    issue the state doesn't list is null, as the real query answers a missing issue."""
    if set(variables) != {"query", "owner", "name", "n"} or not isinstance(variables["n"], int):
        fail("unexpected api graphql call " + json.dumps(argv))
    found = state.get("issue_iterations", {}).get(str(variables["n"]))
    if found is None:
        return {"data": {"repository": {"issue": None}}}
    nodes = [{"project": {"number": i["number"], "owner": {} if i["login"] is None else {"login": i["login"]}},
              "iteration": i["iteration"]} for i in found["items"]]
    return {"data": {"repository": {"issue": {"projectItems": {
        "pageInfo": {"hasNextPage": found.get("has_next", False)}, "nodes": nodes}}}}}


CASCADE_DECOY = {"title": "Decoy", "startDate": "2099-01-01"}


def cascade_page(nodes, after, prefix):
    """One page of 100 of `nodes` after the opaque cursor `after` ("<prefix>-<offset>"; None is the first page)."""
    start = 0
    if after is not None:
        if not re.fullmatch(re.escape(prefix) + r"-[1-9]\d*", after):
            fail("unexpected cursor " + json.dumps(after))
        start = int(after.rpartition("-")[2])
    end = start + 100
    return {"pageInfo": {"hasNextPage": end < len(nodes), "endCursor": "%s-%d" % (prefix, end)},
            "nodes": nodes[start:end]}


def cascade_items(number, record, after=None):
    """Issue <number>'s project items: extra_projects decoys (on project PROJECT + 1, in a late Decoy iteration), then
    the configured project's item with the record's iteration, 100 a page by the cursor "items-<number>-<offset>"."""
    decoy = {"project": {"number": PROJECT + 1, "owner": {"login": OWNER}}, "iteration": CASCADE_DECOY}
    own = {"project": {"number": PROJECT, "owner": {"login": OWNER}}, "iteration": record["iteration"]}
    return cascade_page([decoy] * record.get("extra_projects", 0) + [own], after, "items-%d" % number)


def cascade_summary(number, record):
    return {"number": number, "state": record["state"],
            "issueType": None if record["type"] is None else {"name": record["type"]},
            "projectItems": cascade_items(number, record)}


def cascade_answer(variables, argv):
    """iteration-cascade.sh's three reads about issue n, from the state's cascade_issues {"<n>": {"type": the issue
    type's name or None, "state": "OPEN" | "CLOSED", "parent": a number or None, "iteration": {title, startDate} or
    None}, each with an optional extra_projects count (decoy items on another project listed before the configured
    one) and an optional fail flag (every read about that issue exits 1)}. `query CascadeIssue(` answers the issue's
    fields, its first 100 project items and its first 100 sub-issues (the records whose parent is n, by number, each
    with its own first 100 project items); `query CascadeSubIssues(` answers the sub-issue page after the cursor
    "subs-<n>-<offset>" and `query CascadeProjectItems(` the project-item page after "items-<n>-<offset>". A number
    the state doesn't list is a null issue."""
    query = variables["query"]
    kind = query[len("query "):query.find("(")]
    expected = {"query", "owner", "name", "n"} | (set() if kind == "CascadeIssue" else {"after"})
    if (kind not in ("CascadeIssue", "CascadeSubIssues", "CascadeProjectItems") or set(variables) != expected
            or not repository_pair(variables) or not isinstance(variables["n"], int)):
        fail("unexpected api graphql call " + json.dumps(argv))
    issues = state["cascade_issues"]
    number = variables["n"]
    record = issues.get(str(number))
    if record is None:
        return {"data": {"repository": {"issue": None}}}
    if record.get("fail"):
        fail("HTTP 502: Bad Gateway")
    if kind == "CascadeProjectItems":
        return {"data": {"repository": {"issue": {"projectItems": cascade_items(number, record, variables["after"])}}}}
    children = sorted(int(key) for key, child in issues.items() if child["parent"] == number)
    subs = cascade_page([cascade_summary(k, issues[str(k)]) for k in children], variables.get("after"),
                        "subs-%d" % number)
    if kind == "CascadeSubIssues":
        return {"data": {"repository": {"issue": {"subIssues": subs}}}}
    issue = cascade_summary(number, record)
    issue.update(parent=None if record["parent"] is None else {"number": record["parent"]}, subIssues=subs)
    return {"data": {"repository": {"issue": issue}}}


def issue_fields_answer(variables, argv):
    """The read-back query's answer about one issue: its REST record's type, labels, milestone, parent and blockers,
    and its project items (decoys on other projects first, as for the Status query)."""
    if (set(variables) - {"statusField"} != {"query", "owner", "name", "number", "iterationField"}
            or variables.get("statusField", STATUS_NAME) != STATUS_NAME
            or variables["iterationField"] != ITERATION_NAME or not isinstance(variables["number"], int)):
        fail("unexpected api graphql call " + json.dumps(argv))
    repository, number = "%s/%s" % (variables["owner"], variables["name"]), variables["number"]
    if "rest_issues" not in state:
        record = {"type": None, "labels": []}
    else:
        record = state["rest_issues"].get(str(number) if repository == REPOSITORY else "%s#%d" % (repository, number))
    if record is None:
        return {"data": {"repository": {"issue": None}}}
    kind, parent = record.get("type"), record.get("parent")
    nodes = [iteration_node("PVTI_user_project_%d" % number, PROJECT, None, "Done", "Decoy"),
             iteration_node("PVTI_other_org_%d" % number, PROJECT, OWNER + "-other", "Done", "Decoy"),
             iteration_node("PVTI_other_project_%d" % number, PROJECT + 1, OWNER, "Done", "Decoy")]
    nodes += [iteration_node(i["id"], PROJECT, OWNER, i.get("status"), i.get("iteration")) for i in state["items"]
              if i["content"].get("repository") == repository and i["content"].get("number") == number]
    return {"data": {"repository": {"issue": {
        "issueType": kind, "labels": {"nodes": record["labels"]},
        "milestone": record.get("milestone"),
        "body": state.get("read_back_body", record.get("body", state.get("new_issue", {}).get("body"))),
        "parent": None if parent is None else {"number": parent},
        "blockedBy": {"nodes": [{"number": n} for n in record.get("blocked_by", [])]},
        "projectItems": {"nodes": nodes}}}}}


def task_counts_answer(variables, argv):
    """new_issue.py's Task-count query: a page of `first` items of project 2, after the cursor `after` when given (one
    this fake gave), each with its Iteration title and, for an issue, its type (the item's `type` key; none: an issue
    with no type) and, when the query asks, its state (Done is closed). A draft issue has an empty content."""
    query = variables["query"]
    first = re.search(r"items\(first: (\d+), after: \$after\)", query)
    after = variables.get("after", "cursor-0")
    if (not first or set(variables) - {"query", "owner", "number", "after", "iterationField"}
            or variables.get("iterationField") != ITERATION_NAME or variables.get("owner") != OWNER
            or variables.get("number") != PROJECT or not re.fullmatch(r"cursor-\d+", after)
            or "ProjectV2ItemFieldIterationValue" not in query or "issueType" not in query):
        fail("unexpected api graphql call " + json.dumps(argv))
    if state.get("fail_task_counts"):
        fail("HTTP 502: Bad Gateway")
    start = int(after[len("cursor-"):])
    page = state["items"][start:start + int(first.group(1))]
    nodes = []
    for found in page:
        content = {}
        if found["content"].get("type") == "Issue":
            kind = found.get("type")
            content["issueType"] = None if kind is None else {"name": kind}
            if re.search(r"\bstate\b", query):
                content["state"] = "CLOSED" if found.get("status") == "Done" else "OPEN"
        iteration = found.get("iteration")
        nodes.append({"iteration": None if iteration is None else {"title": iteration}, "content": content})
    end = start + len(page)
    return {"data": {"organization": {"projectV2": {"items": {
        "pageInfo": {"hasNextPage": end < len(state["items"]), "endCursor": "cursor-%d" % end}, "nodes": nodes}}}}}


def project_items(number, repository=REPOSITORY):
    """The `projectItems` of issue `repository`#number as the sub-issue query shapes them: decoys on other projects
    first, then the item the state holds for it with its Iteration."""
    items = [iteration_node("PVTI_other_project_%d" % number, PROJECT + 1, OWNER, "Done", "Decoy"),
             iteration_node("PVTI_other_org_%d" % number, PROJECT, OWNER + "-other", "Done", "Decoy")]
    items += [iteration_node(i["id"], PROJECT, OWNER, i.get("status"), i.get("iteration")) for i in state["items"]
              if i["content"].get("repository") == repository and i["content"].get("number") == number]
    return {"nodes": items}


def change_before_sub_read(feature, change):
    """A change another run makes between two reads of Feature #feature's sub-issues: its own Iteration moves to
    change["feature_iteration"], and the Requirement change["requirement"] = [number, iteration] is filed under it (its item, when the state holds
    one, moves to that iteration; else one is added)."""
    if "feature_iteration" in change:
        for found in state["items"]:
            if found["content"].get("repository") == REPOSITORY and found["content"].get("number") == feature:
                found["iteration"] = change["feature_iteration"]
    if "requirement" in change:
        number, title = change["requirement"]
        state.setdefault("rest_issues", {})[str(number)] = {"number": number, "parent": feature, "state": "open",
                                                            "labels": [], "type": {"name": "Requirement"}}
        held = next((i for i in state["items"] if i["content"].get("repository") == REPOSITORY
                     and i["content"].get("number") == number), None)
        if held is not None:
            held["iteration"] = title
        else:
            state["items"].append({"id": "PVTI_added_%d" % number, "status": "Todo", "iteration": title,
                                   "content": {"number": number, "repository": REPOSITORY, "type": "Issue"}})


def sub_issues_answer(variables, argv):
    """new_issue.py's sub-issue query about a Feature: the Feature's own project items, and a page of `first` of its
    sub-issues (the REST records whose parent is the Feature, by number), after the cursor `after` when given (one this
    fake gave), each with its number, repository (the record's repository_url), issue type, labels and project items
    (decoys on other projects first, then the item the state holds for it in that repository with its Iteration). The first page of the Nth read first applies state["sub_read_changes"]["N"]
    (see change_before_sub_read)."""
    query = variables["query"]
    first = re.search(r"subIssues\(first: (\d+), after: \$after\)", query)
    after = variables.get("after", "cursor-0")
    if (not first or set(variables) - {"query", "owner", "name", "number", "after"}
            or "%s/%s" % (variables.get("owner"), variables.get("name")) != REPOSITORY
            or not isinstance(variables.get("number"), int) or not re.fullmatch(r"cursor-\d+", after)):
        fail("unexpected api graphql call " + json.dumps(argv))
    if state.get("fail_sub_issue_read"):
        fail("HTTP 502: Bad Gateway")
    if "after" not in variables:
        state["sub_reads"] = state.get("sub_reads", 0) + 1
        change_before_sub_read(variables["number"], state.get("sub_read_changes", {}).get(str(state["sub_reads"]), {}))
        save()
    children = sorted((r for r in state.get("rest_issues", {}).values() if r.get("parent") == variables["number"]
                       and r["number"] not in state.get("hide_from_sub_read", [])), key=lambda r: r["number"])
    start = int(after[len("cursor-"):])
    page = children[start:start + int(first.group(1))]
    nodes = []
    for record in page:
        repository = record.get("repository_url", "https://api.github.com/repos/" + REPOSITORY).partition("/repos/")[2]
        nodes.append({"number": record["number"], "repository": {"nameWithOwner": repository},
                      "issueType": record.get("type"), "labels": {"nodes": record.get("labels", [])},
                      "projectItems": project_items(record["number"], repository)})
    end = start + len(page)
    return {"data": {"repository": {"issue": {"projectItems": project_items(variables["number"]), "subIssues": {
        "pageInfo": {"hasNextPage": end < len(children), "endCursor": "cursor-%d" % end}, "nodes": nodes}}}}}


def in_progress_answer(variables, argv):
    """set_status.py's In Progress query (#2307): a page of 100 project items whose Status is In Progress, after the
    cursor `cursor` when given (one this fake gave), each with its Status and its content's type name, and for an issue
    its number, title, issue type (the item's `type` key; none: no type) and repository. fail_in_progress makes it
    exit 1 (fail_task_cap fails only this count query), in_progress_errors answers GraphQL errors, and
    in_progress_stuck answers a page that has a next page and no
    cursor."""
    query, cursor = variables["query"], variables.get("cursor", "cursor-0")
    if (set(variables) - {"query", "owner", "number", "filter", "field", "cursor"} or variables.get("owner") != OWNER
            or variables.get("number") != PROJECT or variables.get("field") != "Status"
            or variables.get("filter") != '"Status":"In Progress"' or not re.fullmatch(r"cursor-\d+", cursor)
            or "items(first: 100, after: $cursor, query: $filter)" not in query):
        fail("unexpected api graphql call " + json.dumps(argv))
    if state.get("fail_in_progress") or state.get("fail_task_cap"):
        fail("HTTP 502: Bad Gateway")
    if state.get("in_progress_errors"):
        emit({"errors": [{"message": "Something went wrong"}], "data": None})
    matching = [i for i in state["items"] if i.get("status") == "In Progress"]
    start = int(cursor[len("cursor-"):])
    nodes = []
    for found in matching[start:start + 100]:
        content = {"__typename": found["content"].get("type")}
        if content["__typename"] == "Issue":
            kind = found.get("type")
            content.update(number=found["content"]["number"], title=found["content"].get("title"),
                           issueType=None if kind is None else {"name": kind},
                           repository={"nameWithOwner": found["content"]["repository"]})
        nodes.append({"fieldValueByName": {"name": found["status"]}, "content": content})
    end = start + len(nodes)
    info = {"hasNextPage": end < len(matching), "endCursor": "cursor-%d" % end}
    if state.get("in_progress_stuck"):
        info = {"hasNextPage": True, "endCursor": None}
    return {"data": {"organization": {"projectV2": {"items": {"pageInfo": info, "nodes": nodes}}}}}


def field_value(value, key):
    """A Status or Iteration value as the query returns it: None as null, a dictionary as given (so a test can send an
    object with no usable name or title), anything else as an object with that one key."""
    return value if isinstance(value, dict) else None if value is None else {key: value}


def select_node(found):
    """One item of select_items as the select_next.py query returns it."""
    if found.get("draft"):
        return {"status": None, "iteration": None, "content": {}}
    status, iteration, kind = found.get("status"), found.get("iteration"), found.get("type")
    return {"status": field_value(status, "name"), "iteration": field_value(iteration, "title"),
            "content": {"number": found["number"], "title": found.get("title", "Issue %d" % found["number"]),
                        "state": found.get("state", "OPEN"), "createdAt": found["createdAt"],
                        "repository": {"nameWithOwner": found.get("repository", REPOSITORY)},
                        "issueType": None if kind is None else {"name": kind},
                        "labels": {"nodes": [{"name": name} for name in found.get("labels", [])]}}}


SELECT_PAGE_LIMIT = 20  # pages of the select query a test may read before the fake fails the call


def select_items_answer(variables, argv):
    """select_next.py's items query: a page of select_page_size items after the cursor `after` (one this fake gave)."""
    query = variables["query"]
    after = variables.get("after", "cursor-0")
    if (set(variables) - {"query", "owner", "number", "after"} or variables.get("owner") != OWNER
            or variables.get("number") != PROJECT or not re.fullmatch(r"cursor-\d+", after)
            or "ProjectV2ItemFieldIterationValue" not in query or 'fieldValueByName(name: "Status")' not in query):
        fail("unexpected api graphql call " + json.dumps(argv))
    if state.get("fail_select_items"):
        fail("HTTP 502: Bad Gateway")
    if "select_raw" in state:  # this query alone prints the given text; the iteration and task reads stay valid
        emit_raw(sys.stdout, state["select_raw"], 0)
    state["select_calls"] = state.get("select_calls", 0) + 1  # the pages read, for a test that counts them
    save()
    if state["select_calls"] > SELECT_PAGE_LIMIT:  # a reader that never stops paging fails instead of hanging
        fail("more than %d pages of the select query were read" % SELECT_PAGE_LIMIT)
    found = state.get("select_items", [])
    order = state.get("select_order")
    if order is not None:
        found = sorted(found, key=lambda i: order.index(i["number"]) if i.get("number") in order else len(order))
    start = int(after[len("cursor-"):])
    page = found[start:start + state.get("select_page_size", 100)]
    end = start + len(page)
    info = {"hasNextPage": end < len(found), "endCursor": "cursor-%d" % end}
    info.update(state.get("select_page_info", {}))
    for key in state.get("select_page_drop", []):  # a pageInfo key the reply leaves out
        info.pop(key, None)
    return {"data": {"organization": {"projectV2": {"items": {
        "totalCount": state.get("select_total", len(found)), "pageInfo": info,
        "nodes": [select_node(i) for i in page]}}}}}


def iteration_mutation_answer(variables, argv):
    if set(variables) != {"query", "project", "item", "field", "iteration"}:
        fail("unexpected api graphql call " + json.dumps(argv))
    if state.get("fail_iteration_item") == variables["item"]:
        fail("HTTP 502: Bad Gateway")
    field = state.get("iteration_field", DEFAULT_ITERATION_FIELD)
    iterations = field["configuration"]["iterations"] + field["configuration"]["completedIterations"]
    chosen = next((i for i in iterations if i["id"] == variables["iteration"]), None)
    item = next((i for i in state["items"] if i["id"] == variables["item"]), None)
    if (variables["project"] != state["project"]["id"] or variables["field"] != field["id"] or chosen is None
            or item is None):
        fail("unknown project, field, iteration or item")
    if not state.get("iteration_noop") and state.get("noop_iteration_item") != item["id"]:
        item["iteration"] = chosen["title"]
        save()
    return {"data": {"updateProjectV2ItemFieldValue": {"projectV2Item": {"id": item["id"]}}}}


def iteration_clear_answer(variables, argv):
    if set(variables) != {"query", "project", "item", "field"}:
        fail("unexpected api graphql call " + json.dumps(argv))
    field = state.get("iteration_field", DEFAULT_ITERATION_FIELD)
    item = next((i for i in state["items"] if i["id"] == variables["item"]), None)
    if variables["project"] != state["project"]["id"] or variables["field"] != field["id"] or item is None:
        fail("unknown project, field or item")
    if not state.get("iteration_noop"):
        item.pop("iteration", None)
        save()
    return {"data": {"clearProjectV2ItemFieldValue": {"projectV2Item": {"id": item["id"]}}}}


def query_failure(name):
    """The configured failure of the GraphQL read `name` (state query_failures): its output on stdout, then its error
    on stderr, and its exit code; a read with no failure goes on."""
    found = state.get("query_failures", {}).get(name)
    if found is None:
        return
    if "output" in found:
        sys.stdout.buffer.write((found["output"] + "\n").encode("utf-8", "surrogateescape"))
        sys.stdout.buffer.flush()
    if "error" in found:
        emit_raw(sys.stderr, found["error"], found.get("code", 1))
    sys.exit(found.get("code", 0))


def repository_pair(variables):
    return (variables.get("owner"), variables.get("name")) == (REPOSITORY_OWNER, NAME)


def exemption_question(variables):
    number = variables["number"]
    issue = stored_issue(number)
    if "pull_request" in issue:
        return {"data": {"repository": {"issue": None}}}
    pages = state.get("exemption_question_pages", [])
    cursor = int(variables.get("endCursor", "0"))
    if pages and "endCursor" not in variables:
        cursor = state.get("exemption_question_reads", 0)
        state["exemption_question_reads"] = cursor + 1
        save()
    snapshot = pages[cursor] if cursor < len(pages) else {}
    comments = state.get("slurp_raw", {}).get(str(number), [[]])[0]
    nodes = [{"body": comment["body"], "author": comment["user"], "createdAt": comment["created_at"],
              "updatedAt": comment["updated_at"], "url": comment["html_url"]} for comment in comments]
    next_page = cursor + 1 < len(pages) and snapshot.get("hasNextPage", False)
    fields = {"body": issue["body"], "title": issue["title"], "lastEditedAt": issue.get("lastEditedAt"),
              "updatedAt": "2026-11-20T15:11:12Z", "issueType": issue.get("type"),
              "repository": {"nameWithOwner": REPOSITORY}}
    fields.update({key: value for key, value in snapshot.items() if key in fields})
    fields["comments"] = {"nodes": snapshot.get("nodes", nodes),
                          "pageInfo": {"hasNextPage": next_page, "endCursor": str(cursor + 1) if next_page else None}}
    return {"data": {"repository": {"issue": fields}}}


def project_answer(variables, argv):
    """set_status.py's project query: the project's id and the field named statusField with its options."""
    if (set(variables) != {"query", "owner", "number", "statusField"} or variables["owner"] != OWNER
            or variables["number"] != PROJECT):
        fail("unexpected api graphql call " + json.dumps(argv))
    query_failure("project")
    if "project_value" in state:
        value = state["project_value"]
    else:
        field = next((f for f in state["fields"] if f["name"] == variables["statusField"] and "options" in f), None)
        value = {"id": state["project"]["id"], "field": None if field is None else {
            "id": field["id"], "options": [{"id": o["id"], "name": o["name"]} for o in field["options"]]}}
    return {"data": {"organization": {"projectV2": value}}}


def review_threads_answer(variables, pr):
    """open_pr.py's review-threads query about the created PR: a page of 100 of the PR's threads (every thread,
    resolved or not, as the real reviewThreads connection lists them), after the cursor `after` when given (one this
    fake gave), with only the connection fields the query asks for, as GitHub answers: totalCount (every thread) and
    pageInfo. The query must ask for every node field the fake answers, and for the first comment only. State
    thread_cursors [...] scripts the continuation instead: the first read gives every thread, each read gives the next
    entry (null included) as its endCursor with hasNextPage true, and a read past the list gives no next page; a
    scripted cursor is the only `after` it takes, and thread_reads counts the reads."""
    query, after, scripted = variables["query"], variables.get("after"), state.get("thread_cursors")
    fields = set(re.findall(r"[A-Za-z]+(?:\(first: \d+\))?", query))
    known = (lambda cursor: cursor in scripted) if scripted is not None else re.compile(r"cursor-\d+").fullmatch
    if (not set(THREAD_FIELDS) <= fields or not re.search(r"reviewThreads\(first: 100(?:, after: \$after)?\)", query)
            or ("pageInfo" in fields and not {"hasNextPage", "endCursor"} <= fields)
            or set(variables) - {"after"} != {"query", "owner", "name", "number"}
            or variables["number"] != pr.get("number")
            or (variables["owner"], variables["name"]) != (REPOSITORY_OWNER, NAME) or not pr.get("created")
            or (after is not None and ("after: $after" not in query or not known(after)))):
        fail("unexpected api graphql call " + json.dumps(argv))
    if state.get("fail_review_threads"):
        fail("HTTP 502: Bad Gateway")
    threads = pr.get("threads", [])
    listed = threads if isinstance(threads, list) else []
    if scripted is None:
        start = 0 if after is None else int(after[len("cursor-"):])
        end = start + len(listed[start:start + 100])
        nodes = listed[start:end] if isinstance(threads, list) else threads
        info = {"hasNextPage": end < len(listed), "endCursor": "cursor-%d" % end}
    else:
        read = state.get("thread_reads", 0)
        state["thread_reads"] = read + 1
        save()
        nodes = threads if read == 0 else []
        info = {"hasNextPage": read < len(scripted), "endCursor": scripted[read] if read < len(scripted) else None}
    connection = {"nodes": nodes}
    if "totalCount" in fields:
        connection["totalCount"] = len(listed)
    if "pageInfo" in fields:
        connection["pageInfo"] = info
    return {"data": {"repository": {"pullRequest": {"reviewThreads": connection}}}}


def milestone_page(after):
    """A page of 100 of the open milestones, after the cursor `after` when given (one this fake gave)."""
    found = [m for m in state.get("milestones", DEFAULT_MILESTONES) if m["state"] == "open"]
    start = 0 if after is None else int(after[len("cursor-"):])
    page = found[start:start + 100]
    end = start + len(page)
    return {"nodes": [{"title": m["title"]} for m in page],
            "pageInfo": {"hasNextPage": end < len(found), "endCursor": "cursor-%d" % end}}


def validate_answer(variables, argv):
    """new_issue.py's batched validate query (or its milestone continuation page): each aliased label, the open
    milestones, and each aliased parent or blocker from rest_issues. A missing issue is null with a NOT_FOUND error,
    printed with the real gh's stderr and exit 1, the data still on stdout."""
    query = variables["query"]
    if "after" in variables:
        if (set(variables) != {"query", "owner", "name", "milestone", "after"} or not repository_pair(variables)
                or "m: milestones(first: 100, after: $after, states: OPEN, query: $milestone)" not in query
                or not re.fullmatch(r"cursor-\d+", variables["after"])):
            fail("unexpected api graphql call " + json.dumps(argv))
        query_failure("milestones")
        return {"data": {"repository": {"m": milestone_page(variables["after"])}}}
    labels = re.findall(r"(\w+): label\(name: \$(\w+)\)", query)
    pulls = re.findall(r"(\w+): issueOrPullRequest\(number: \$(\w+)\)", query)
    if (set(variables) != {"query", "owner", "name", "milestone"} | {v for _, v in labels} | {v for _, v in pulls}
            or not repository_pair(variables)
            or "m: milestones(first: 100, states: OPEN, query: $milestone)" not in query):
        fail("unexpected api graphql call " + json.dumps(argv))
    query_failure("validate")
    names = state.get("repo_labels", DEFAULT_LABELS)
    repository = {}
    for alias, name in labels:
        found = next((n for n in names if n.casefold() == variables[name].casefold()), None)
        repository[alias] = None if found is None else {"name": found}
    repository["m"] = milestone_page(None)
    errors = []
    for alias, name in pulls:
        number = variables[name]
        record = {"state": "open"} if "rest_issues" not in state else state["rest_issues"].get(str(number))
        if record is None:
            repository[alias] = None
            errors.append({"type": "NOT_FOUND", "path": ["repository", alias], "locations": [],
                           "message": "Could not resolve to an issue or pull request with the number of %d." % number})
        elif "pull_request" in record:
            repository[alias] = {"__typename": "PullRequest"}
        else:
            repository[alias] = {"__typename": "Issue", "state": record["state"].upper()}
    answer = {"data": {"repository": repository}}
    if errors:
        print(json.dumps(dict(answer, errors=errors)))
        sys.stdout.flush()
        emit_raw(sys.stderr, "gh: " + errors[0]["message"], 1)
    return answer


def question_answer(variables, argv):
    """set_status.py's Question record query: the issue's number, issue type and one page of 100 of its labels, from
    its rest_issues record (an open issue with no type or labels when the state has none)."""
    if set(variables) - {"after"} != {"query", "owner", "name", "number"} or not repository_pair(variables):
        fail("unexpected api graphql call " + json.dumps(argv))
    query_failure("question")
    number = variables["number"]
    if "rest_issues" not in state:
        record = {"number": number, "type": None, "labels": []}
    else:
        record = state["rest_issues"].get(str(number))
    if record is None:
        print(json.dumps({"data": {"repository": {"issue": None}}, "errors": [{
            "type": "NOT_FOUND", "path": ["repository", "issue"],
            "message": "Could not resolve to an Issue with the number of %d." % number}]}))
        sys.stdout.flush()
        emit_raw(sys.stderr, "gh: Could not resolve to an Issue with the number of %d." % number, 1)
    labels = record.get("labels")
    if isinstance(labels, list):
        start = int(variables.get("after", "cursor-0")[len("cursor-"):])
        nodes = labels[start:start + 100]
        end = start + len(nodes)
        page = {"nodes": nodes, "pageInfo": {"hasNextPage": end < len(labels), "endCursor": "cursor-%d" % end}}
    else:
        page = None if labels is None else {"nodes": labels, "pageInfo": {"hasNextPage": False, "endCursor": None}}
    issue = {"issueType": record.get("type"), "labels": page}
    if "number" in record:
        issue["number"] = record["number"]
    return {"data": {"repository": {"issue": issue}}}


def waiting_node(item, query):
    """An items node of the filtered query, as GitHub shapes it, from a state item: like GraphQL, the content has only
    __typename unless the query holds that type's fragment."""
    content = item["content"]
    kind = content.get("type")
    shaped = {"__typename": kind}
    if kind == "DraftIssue" and "... on DraftIssue{title}" in query:
        shaped["title"] = content.get("title")
    elif "... on %s{number title repository{nameWithOwner}}" % kind in query:
        shaped.update(number=content.get("number"), title=content.get("title"),
                      repository={"nameWithOwner": content.get("repository")})
    return {"content": shaped, "fieldValueByName": {"name": item["status"]}}


if argv[:2] == ["api", "graphql"]:
    # Like the real gh: -f sends a string, -F sends a number when the value is one.
    pairs = argv[2:]
    if len(pairs) % 2 or any(flag not in ("-f", "-F") for flag in pairs[::2]):
        fail("unexpected api graphql call " + json.dumps(argv))
    variables = {}
    for flag, pair in zip(pairs[::2], pairs[1::2]):
        name, _, value = pair.partition("=")
        variables[name] = int(value) if flag == "-F" and value.isdigit() else value
    pr = state.get("pr", {})
    query = variables.get("query", "")
    if "query ExemptionQuestion(" in query:
        if not repository_pair(variables) or set(variables) - {"query", "owner", "name", "number", "endCursor"}:
            fail("unexpected exemption Question read " + json.dumps(argv))
        emit(exemption_question(variables))
    if "query VerifyTrainItem(" in query:
        # record_exemption.py's verify-train item read (#2324): the issue's project items (from items, with the
        # configured project) and the project's id and Status field with its options (from fields).
        if (set(variables) != {"query", "owner", "name", "number", "projectOwner", "projectNumber", "field"}
                or not repository_pair(variables) or variables["projectOwner"] != OWNER
                or variables["projectNumber"] != PROJECT or variables["field"] != STATUS_NAME):
            fail("unexpected api graphql call " + json.dumps(argv))
        nodes = [{"id": i["id"], "project": {"number": PROJECT, "owner": {"login": OWNER}},
                  "fieldValueByName": {"name": i["status"]} if i.get("status") else None} for i in state["items"]
                 if i["content"].get("repository") == REPOSITORY and i["content"].get("number") == variables["number"]]
        field = next(f for f in state["fields"] if f["name"] == STATUS_NAME)
        emit({"data": {"repository": {"issue": {"projectItems": {"nodes": nodes}}}, "board": {"projectV2": {
            "id": state["project"]["id"], "field": {"id": field["id"], "name": field["name"],
                                                    "options": field["options"]}}}}})
    if "singleSelectOptionId" in query and "updateProjectV2ItemFieldValue" in query:
        # status_write.write_status's mutation: the item's Status becomes the option's name; each write is appended
        # to status_writes as [item id, name].
        field = next(f for f in state["fields"] if f["name"] == STATUS_NAME)
        option = next((o for o in field["options"] if o["id"] == variables.get("option")), None)
        item = next((i for i in state["items"] if i["id"] == variables.get("item")), None)
        if (set(variables) != {"query", "project", "item", "field", "option"} or option is None or item is None
                or variables["project"] != state["project"]["id"] or variables["field"] != field["id"]):
            fail("unexpected api graphql call " + json.dumps(argv))
        item["status"] = option["name"]
        state.setdefault("status_writes", []).append([item["id"], option["name"]])
        save()
        emit({"data": {"updateProjectV2ItemFieldValue": {"projectV2Item": {"id": item["id"]}}}})
    if "node(id: $item)" in query and "fieldValueByName" in query:
        # status_write.write_status's read-back of the item's Status.
        item = next((i for i in state["items"] if i["id"] == variables.get("item")), None)
        if set(variables) != {"query", "item", "field"} or item is None or variables["field"] != STATUS_NAME:
            fail("unexpected api graphql call " + json.dumps(argv))
        emit({"data": {"node": {"fieldValueByName": {"name": item["status"]} if item.get("status") else None}}})
    if query.startswith("query Cascade") and "cascade_issues" in state:
        emit(cascade_answer(variables, argv))
    if "ProjectV2ItemFieldIterationValue" in query and "projectItems" in query and "$n: Int!" in query:
        emit(issue_iteration_answer(variables, argv))
    if "query: $filter" in query and "after: $cursor" in query:
        emit(in_progress_answer(variables, argv))
    if "items(first: 100, after: $after)" in query and "createdAt" in query:
        emit(select_items_answer(variables, argv))
    if "InProgressTasks" in query:
        # resume_check.py's query: the project items whose Status is In Progress, project order, 100 a page after the
        # cursor `after` (one this fake gave). State in_progress_items: {number, title, state, type, status,
        # repository}; the query's own filter is the Status, so it is the only one the fake applies.
        # fail_in_progress fails it; in_progress_count_extra makes totalCount larger.
        after = variables.get("after", "cursor-0")
        if set(variables) - {"query", "after"} or not re.fullmatch(r"cursor-\d+", after) \
                or 'status:\\"In Progress\\"' not in query:
            fail("unexpected api graphql call " + json.dumps(argv))
        if state.get("fail_in_progress"):
            fail("HTTP 502: Bad Gateway")
        listed = [i for i in state.get("in_progress_items", []) if i.get("status") == "In Progress"]
        start = int(after[len("cursor-"):])
        nodes = [{"fieldValueByName": {"name": i["status"]},
                  "content": {"__typename": "Issue", "number": i["number"], "title": i["title"],
                              "state": i["state"], "issueType": i["type"] and {"name": i["type"]},
                              "repository": {"nameWithOwner": i.get("repository", REPOSITORY)}}}
                 for i in listed[start:start + 100]]
        end = start + len(nodes)
        emit({"data": {"organization": {"projectV2": {"items": {
            "totalCount": len(listed) + state.get("in_progress_count_extra", 0),
            "pageInfo": {"hasNextPage": end < len(listed), "endCursor": "cursor-%d" % end}, "nodes": nodes}}}}})
    if "query ReviewGate(" in query:
        # set_status.py's Complete-path read of PRs' review state (review_gaps): one alias `pr<k>: pullRequest(number:
        # <k>)` per PR, each with its headRefOid, its first 100 review threads, or, with the variable `after` (one this
        # fake gave, "cursor-<offset>"), the 100 after that cursor, and, when the query holds `reviews(`, the latest
        # review by `reviewer`. State review_reads {"<pr>": {head, threads [...], reviews [...]}}: by default the
        # delivered_pr's headRefOid (else 40 zeros), no threads and one review on that head. fail_review_read makes
        # the call exit 1.
        aliases = re.findall(r"pr([0-9]+): pullRequest\(number: ([0-9]+)\)", query)
        after = variables.get("after", "cursor-0")
        wanted = {"query", "owner", "name"} | ({"reviewer"} if "reviews(" in query else set()) \
            | ({"after"} if "after" in variables else set())
        if (set(variables) != wanted or not aliases or any(a != n for a, n in aliases)
                or (variables["owner"], variables["name"]) != (REPOSITORY_OWNER, NAME)
                or ("reviewThreads(first: 100, after: $after)" if "after" in variables else "reviewThreads(first: 100)")
                not in query or "pageInfo" not in query or not re.fullmatch(r"cursor-\d+", after)):
            fail("unexpected api graphql call " + json.dumps(argv))
        if state.get("fail_review_read"):
            fail("HTTP 502: Bad Gateway")
        answer = {}
        for _, number in aliases:
            gate = state.get("review_reads", {}).get(number, {})
            head = gate.get("head") or state.get("delivered_pr", {}).get("headRefOid") or "0" * 40
            threads = gate.get("threads", [])
            start = int(after[len("cursor-"):])
            page = threads[start:start + 100]
            end = start + len(page)
            found = {"headRefOid": head, "reviewThreads": {"pageInfo": {
                "hasNextPage": end < len(threads), "endCursor": "cursor-%d" % end}, "nodes": page}}
            if "reviews(" in query:
                found["reviews"] = {"nodes": gate.get("reviews", [{"commit": {"oid": head},
                                                                   "submittedAt": "2026-11-20T10:00:00Z"}])}
            answer["pr" + number] = found
        emit({"data": {"repository": answer}})
    if "items(first: 100, after: $after)" in query:
        emit(task_counts_answer(variables, argv))
    if "subIssues(" in query:
        emit(sub_issues_answer(variables, argv))
    if "issueType" in query and "projectItems" in query:
        if state.get("fail_issue_fields") == variables.get("number"):
            fail("HTTP 502: Bad Gateway")
        query_failure("issue_fields")
        emit(issue_fields_answer(variables, argv))
    if "issueType" in query:
        emit(question_answer(variables, argv))
    if "ProjectV2SingleSelectField" in query:
        emit(project_answer(variables, argv))
    if "issueOrPullRequest" in query or "m: milestones(" in query:
        emit(validate_answer(variables, argv))
    if "ProjectV2IterationField" in query:
        if (set(variables) != {"query", "owner", "number", "iterationField"} or variables["owner"] != OWNER
                or variables["number"] != PROJECT or variables["iterationField"] != ITERATION_NAME):
            fail("unexpected api graphql call " + json.dumps(argv))
        query_failure("iteration")
        if state.get("fail_iteration_field"):
            fail("HTTP 502: Bad Gateway")
        field = json.loads(json.dumps(state.get("iteration_field", DEFAULT_ITERATION_FIELD)))
        for entries in field["configuration"].values():  # iteration_changes replace keys of every iteration
            for entry in entries:
                entry.update(state.get("iteration_changes", {}))
        emit({"data": {"organization": {"projectV2": {"field": field}}}})
    if "clearProjectV2ItemFieldValue" in query:
        if state.get("fail_iteration_mutation"):
            fail("HTTP 502: Bad Gateway")
        emit(iteration_clear_answer(variables, argv))
    if "updateProjectV2ItemFieldValue" in query:
        if state.get("fail_iteration_mutation"):
            fail("HTTP 502: Bad Gateway")
        emit(iteration_mutation_answer(variables, argv))
    if "projectV2(" in variables.get("query", ""):
        # status_report.py's filtered query: the items whose Status is Not Ready or Needs Review, in project order,
        # `first` of them from the start or after the cursor `after` (one this fake gave); the test checks the text.
        first = re.search(r"items\(first:(\d+)", variables["query"])
        after = variables.get("after", "cursor-0")
        if not first or set(variables) - {"query", "after"} or not re.fullmatch(r"cursor-\d+", after):
            fail("unexpected api graphql call " + json.dumps(argv))
        waiting = [i for i in state["items"] if i.get("status") in ("Not Ready", "Needs Review")]
        start = int(after[len("cursor-"):])
        page = [waiting_node(i, variables["query"]) for i in waiting[start:start + int(first.group(1))]]
        end = start + len(page)
        emit({"data": {"organization": {"projectV2": {"items": {
            "totalCount": len(waiting) + state.get("total_count_extra", 0),
            "pageInfo": {"hasNextPage": end < len(waiting), "endCursor": "cursor-%d" % end}, "nodes": page}}}}})
    if "closedByPullRequestsReferences" in query and "mergeCommit" in query:
        # start_task.py's merge-commit query: closed PRs too, and each PR's state and merge commit.
        if (set(variables) != {"query", "owner", "name", "number"} or not isinstance(variables["number"], int)
                or (variables["owner"], variables["name"]) != (REPOSITORY_OWNER, NAME)
                or "closedByPullRequestsReferences(first: 100, includeClosedPrs: true)" not in query
                or not re.search(r"\{ (?:totalCount )?nodes \{ number state mergeCommit \{ oid \} \} \}", query)):
            fail("unexpected api graphql call " + json.dumps(argv))
        nodes = state.get("closing_merges", {}).get(str(variables["number"]), [])
        emit({"data": {"repository": {"issue": {"closedByPullRequestsReferences": {
            "totalCount": len(nodes) + state.get("closing_merges_extra", 0), "nodes": nodes}}}}})
    if "closedByPullRequestsReferences" in variables.get("query", ""):
        query_failure("closing")
        # The query must ask for closed PRs too, as the real one leaves them out by default, and for each PR's state.
        if (set(variables) != {"query", "owner", "name", "number"} or not isinstance(variables["number"], int)
                or (variables["owner"], variables["name"]) != (REPOSITORY_OWNER, NAME)
                or "closedByPullRequestsReferences(first: 100, includeClosedPrs: true)" not in variables["query"]
                or not re.search(r"\{ totalCount nodes \{[^}]*\bstate\b", variables["query"])):
            fail("unexpected api graphql call " + json.dumps(argv))
        if (variables["number"] in state.get("fail_closing_prs", [])
                or str(variables["number"]) in state.get("fail_closing_prs", [])):
            fail("HTTP 502: Bad Gateway")
        nodes = state.get("closing_prs", {}).get(str(variables["number"]), [])
        url = "https://github.com/%s/issues/%d" % (REPOSITORY, variables["number"])
        closes = [r for r in pr.get("closing", []) if isinstance(r, dict) and r.get("url") == url]
        if isinstance(nodes, list) and closes and pr.get("created") and not (pr.get("submitted")
                                                                             and not pr.get("edited")):
            nodes = nodes + [{"number": pr["number"], "state": pr.get("state", "OPEN")}]
        count = (len(nodes) if isinstance(nodes, list) else 0) + state.get("closing_count_extra", 0)
        emit({"data": {"repository": {"issue": {"closedByPullRequestsReferences": {"totalCount": count,
                                                                                   "nodes": nodes}}}}})
    if "reviewThreads" in variables.get("query", ""):
        emit(review_threads_answer(variables, pr))
    if "pullRequests(" in variables.get("query", ""):
        # set_status.py's open-PR query: open_prs, then the created PR while it is open (its base, the head
        # issue-3-task unless pr has a head, and the body it was created or edited with).
        fields = re.findall(r"[A-Za-z]+(?:\([^)]*\))?", variables["query"])
        if ("pullRequests(states: OPEN, first: 100)" not in fields
                or not {"totalCount", "nodes", "number", "headRefName", "baseRefName", "body"} <= set(fields)
                or set(variables) != {"query", "owner", "name"} or (variables["owner"], variables["name"]) != (
                    REPOSITORY_OWNER, NAME)):
            fail("unexpected api graphql call " + json.dumps(argv))
        if state.get("fail_open_pr_list"):
            fail("HTTP 502: Bad Gateway")
        prs = state.get("open_prs", [])
        nodes = [{"number": p["number"], "headRefName": p["head"]["ref"], "headRefOid": p["head"].get("sha"),
                  "baseRefName": p["base"]["ref"], "body": p.get("body", "")} for p in prs] if isinstance(prs, list) else prs
        if pr.get("created") and pr.get("state", "OPEN") == "OPEN" and isinstance(nodes, list):
            nodes = nodes + [{"number": pr["number"], "headRefName": pr.get("head", "issue-3-task"),
                              "baseRefName": pr.get("base", "main"), "body": pr.get("body", "")}]
        count = (len(nodes) if isinstance(nodes, list) else 0) + state.get("open_pr_count_extra", 0)
        emit({"data": {"repository": {"pullRequests": {"totalCount": count, "nodes": nodes}}}})
    if (set(variables) - {"statusField"} != {"query", "owner", "name", "number"}
            or variables.get("statusField", STATUS_NAME) != STATUS_NAME or not isinstance(variables["number"], int)
            or "projectItems" not in variables["query"]):
        fail("unexpected api graphql call " + json.dumps(argv))
    query_failure("project_item")
    repository, number = "%s/%s" % (variables["owner"], variables["name"]), variables["number"]
    nodes = [project_node("PVTI_user_project_%d" % number, PROJECT, None, "Done"),
             project_node("PVTI_other_org_%d" % number, PROJECT, OWNER + "-other", "Done"),
             project_node("PVTI_other_project_%d" % number, PROJECT + 1, OWNER, "Done")]
    nodes += [project_node(i["id"], PROJECT, OWNER, i.get("status")) for i in state["items"]
              if i["content"].get("repository") == repository and i["content"].get("number") == number]
    emit({"data": {"repository": {"issue": {"projectItems": {"nodes": nodes}}}}})

if argv == ["api", "repos/%s/pulls?state=open&sort=created&direction=desc&per_page=1" % REPOSITORY]:
    if state.get("fail_open_prs"):
        fail("HTTP 502: Bad Gateway")
    prs = state.get("open_prs", [])
    emit(prs[:1] if isinstance(prs, list) else prs)

if argv == ["api", "repos/%s/branches/main" % REPOSITORY]:
    if state.get("fail_main_branch"):
        fail("HTTP 502: Bad Gateway")
    if state.get("main_reads"):
        # main_reads [...] answers the successive reads first, each removed from the state as read.
        read = state["main_reads"].pop(0)
        save()
        emit({"name": "main", "commit": {"sha": read}})
    emit({"name": "main", "commit": {"sha": state["main_sha"]}})

if argv[:1] == ["api"] and len(argv) == 2 and REST_ISSUE.fullmatch(argv[1]):
    number = REST_ISSUE.fullmatch(argv[1]).group(1)
    if "rest_issues" not in state:
        # No rest_issues in the state: every issue is an open one with no type and no labels.
        emit({"number": int(number), "state": "open", "type": None, "labels": [], "body": TICKED_BODY})
    found = state["rest_issues"].get(number)
    if found is None:
        print(json.dumps({"message": "Not Found", "status": "404"}))
        fail("Not Found (HTTP 404)")
    emit(found)

if argv[:1] == ["api"] and len(argv) == 2 and argv[1] in state.get("raw_pages", {}):
    emit(state["raw_pages"][argv[1]])

# start_task.py reads the default branch when deciding whether an ancestor's blocker is merged.
if argv == ["api", "repos/%s" % REPOSITORY]:
    if state.get("fail_default_branch"):
        fail("HTTP 502: Bad Gateway")
    emit({"full_name": REPOSITORY, "default_branch": state.get("default_branch", "main")})

def visible(found):
    """The comments a read lists: hide_posted leaves out the ones a POST added; comments_once lists them on the first
    read only (the count is in comment_reads)."""
    if state.get("comments_once"):
        state["comment_reads"] = state.get("comment_reads", 0) + 1
        save()
        if state["comment_reads"] > 1:
            return state.get("comments_after", [])
    if not state.get("hide_posted") or not isinstance(found, list):
        return found
    return [c for c in found if not (isinstance(c, dict) and c.get("id") in state.get("posted", []))]


if argv[:1] == ["api"] and len(argv) == 6 and argv[2:5] == ["-X", "POST", "-F"] and COMMENTS.fullmatch(argv[1]) \
        and argv[5].startswith("body=@"):
    # An issue comment POST, as `gh api repos/<repository>/issues/<n>/comments -X POST -F body=@<file>` makes it.
    match = COMMENTS.fullmatch(argv[1])
    if match.group(1) != REPOSITORY or state.get("fail_comment_post"):
        fail("HTTP 502: Bad Gateway")
    if argv[5] == "body=@-":
        text = sys.stdin.read()
    else:
        with open(argv[5][6:], encoding="utf-8") as f:
            text = f.read()
    found = state.setdefault("comments", {}).setdefault(match.group(2), [])
    state.setdefault("posted", [])
    identifier = 9001 + sum(len(value) for value in state["comments"].values())
    created = {"id": identifier, "html_url": "https://github.com/%s/pull/%s#issuecomment-%d" % (
        REPOSITORY, match.group(2), identifier), "user": {"login": state.get("poster", "a11smiles")}, "body": text}
    found.append(created)
    state["posted"].append(identifier)
    save()
    emit(created)

if argv[:1] == ["api"] and len(argv) == 4 and argv[2:] == ["--paginate", "--slurp"] and COMMENTS.fullmatch(argv[1]):
    # Like the real gh api --paginate --slurp: every page of the issue's comments (30 each) as one list of lists.
    # fail_comments_page N fails once the comments need N pages; slurp_raw {"<key>": value} prints value as given.
    match = COMMENTS.fullmatch(argv[1])
    key = match.group(2) if match.group(1) == REPOSITORY else "%s#%s" % (match.group(1), match.group(2))
    if state.get("fail_comments"):
        print(json.dumps({"message": "Server Error", "status": "502"}))
        fail("HTTP 502: Bad Gateway")
    if "fail_slurp_after" in state:
        # fail_slurp_after N (#2324): the slurped comment reads after the Nth fail, as a read that breaks mid-run.
        state["slurp_reads"] = state.get("slurp_reads", 0) + 1
        save()
        if state["slurp_reads"] > state["fail_slurp_after"]:
            fail("HTTP 502: Bad Gateway")
    if key in state.get("slurp_raw", {}):
        emit(state["slurp_raw"][key])
    found = visible(state.get("comments", {}).get(key, []))
    if state.get("train_comment_reads", {}).get(key):
        found = state["train_comment_reads"][key].pop(0)
        save()
    pages = [found[start:start + 30] for start in range(0, len(found), 30)] or [[]]
    if state.get("fail_comments_page") and len(pages) >= state["fail_comments_page"]:
        fail("HTTP 502: Bad Gateway")
    emit(pages)

if argv[:1] == ["api"] and len(argv) == 2 and COMMENTS.fullmatch(argv[1]):
    # Like the real gh api: a page of the issue's comments, oldest first (per_page default 30, page default 1).
    match = COMMENTS.fullmatch(argv[1])
    if state.get("fail_comments"):
        print(json.dumps({"message": "Server Error", "status": "502"}))
        fail("HTTP 502: Bad Gateway")
    query = dict(pair.split("=", 1) for pair in (match.group(3) or "").split("&") if pair)
    per_page, page = int(query.get("per_page", "30")), int(query.get("page", "1"))
    key = match.group(2) if match.group(1) == REPOSITORY else "%s#%s" % (match.group(1), match.group(2))
    found = visible(state.get("comments", {}).get(key, []))
    emit(found[(page - 1) * per_page:page * per_page] if isinstance(found, list) else found)

if argv[:1] == ["api"] and len(argv) == 2:
    match = REST_MILESTONES.fullmatch(argv[1])
    if match:
        per_page, page = map(int, match.groups())
        milestones = state.get("milestones", DEFAULT_MILESTONES)
        emit(milestones[(page - 1) * per_page:page * per_page])
    match = SUB_ISSUES.fullmatch(argv[1])
    if not match:
        fail("unexpected api path " + argv[1])
    body = state.get("fail_sub_issues")
    if body:
        # Like the real gh api: the error body on stdout (a string flag sets it), the HTTP error on stderr, exit 1.
        print(body if isinstance(body, str) else json.dumps({"message": "Server Error", "status": "502"}))
        fail("HTTP 502: Bad Gateway")
    query = dict(pair.split("=", 1) for pair in (match.group(2) or "").split("&") if pair)
    per_page, page = int(query.get("per_page", "30")), int(query.get("page", "1"))
    subs = state["sub_issues"].get(match.group(1), [])
    later = state.get("sub_issues_later", {})
    if match.group(1) in later:
        # A sub-issue added after the first read: every later read of this issue answers the later list.
        state["sub_issues"][match.group(1)] = later.pop(match.group(1))
        save()
    emit(subs[(page - 1) * per_page:page * per_page] if isinstance(subs, list) else subs)

if argv[:2] == ["project", "view"]:
    project_call(argv[2:], set(), [])
    emit(state["project"])

if argv[:2] == ["project", "field-list"]:
    values = project_call(argv[2:], {"limit"}, [])
    fields = state["fields"]
    emit({"fields": fields[:int(values.get("limit", "30"))],
          "totalCount": len(fields) + state.get("field_count_extra", 0)})

if argv[:2] == ["project", "item-list"]:
    values = project_call(argv[2:], {"limit"}, [])
    limit = int(values.get("limit", "30"))
    items = state["items"]
    emit({"items": items[:limit], "totalCount": len(items) + state.get("total_count_extra", 0)})

if argv[:2] == ["project", "item-add"]:
    values = project_call(argv[2:], {"url"}, ["url"])
    match = ISSUE_URL.fullmatch(values["url"])
    if not match:
        fail("unexpected url " + values["url"])
    repository, number = match.group(1), int(match.group(2))
    item = {"id": "PVTI_added_%d" % number, "content": {"number": number, "repository": repository,
                                                         "type": "Issue", "url": values["url"]}}
    if "new_item_iteration" in state:
        item["iteration"] = state["new_item_iteration"]
    state["items"].append(item)
    save()
    emit({"id": item["id"]})

if argv[:2] == ["project", "item-edit"]:
    _, values = parse(argv[2:], {"id", "project-id", "field-id", "single-select-option-id", "format"})
    if values.get("format", "json") != "json":
        fail("unexpected --format " + values["format"])
    if values.get("project-id") != state["project"]["id"]:
        fail("unknown project id")
    field = next((f for f in state["fields"] if f["id"] == values.get("field-id")), None)
    if field is None or field["name"] != STATUS_NAME:
        fail("not the Status field")
    option = next((o for o in field["options"] if o["id"] == values.get("single-select-option-id")), None)
    item = next((i for i in state["items"] if i["id"] == values.get("id")), None)
    if option is None or item is None:
        fail("unknown option or item")
    if state.get("edit_removes"):
        state["items"].remove(item)
        save()
    elif not state.get("edit_noop"):
        item["status"] = option["name"]
        save()
    if "format" not in values:
        print('Edited item "Issue %s"' % item["content"].get("number"))
        sys.exit(0)
    emit({"id": item["id"]})

fail("unexpected call " + json.dumps(argv))
