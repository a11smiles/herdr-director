"""Fake gh for run_review_queue.py. Logs each call's arguments as one JSON line to FAKE_GH_LOG, then answers the
`gh api graphql` reads review-queue makes from the JSON file FAKE_GH_DATA: the project listing (items, paged by the
`first` and `after` variables, cursors "c<offset>", and kept to the items whose Status field is data["field"] and whose
status is the one the `filter` variable `"<field>":"<status>"` names, but for an item marked "leak"; data["short"] caps
the nodes of a page; the board is answered under `repositoryOwner` or `organization` as the query asks, and
data["user_owned"] makes an `organization` read answer null, as GitHub does for a user's board), the batched issue read (one `i<issue>: issue(number: <n>)` alias per
issue), the reference rounds (`r<issue>: issue(number: <n>)` with `after: "c<offset>"`; an issue's closing references,
its data "prs", come REFERENCES (10) a page) and the changed-path pages (`p<pr>: pullRequest(number: <n>)` with
`after: "c<offset>"`). data["page_info"]["<issue>@<offset>"] replaces the pageInfo of the reference page that starts at
that offset (a dict), or leaves it out ("missing").

The comments of an
issue or pull request are listed oldest first in the data; the batch answers the last 100 of each with page info
(`hasPreviousPage`, `startCursor` "c<start>"), and an older-comments read (`ci<issue>: issue` or `cp<pr>: pullRequest`
with `comments(last: 100, before: "c<offset>")`) answers the 100 before the cursor.

FAKE_GH_MODE is `<mode>[:<kind>[@<n>]]`, kind being listing, batch, refs, pages or comments (default: every kind; `@<n>`
limits the mode to the n-th call of that kind in a run): ratelimit (a
primary rate-limit text on stderr, exit 1), exit75 (the gh gate's refusal), fail (exit 1 with a text), badshape (an
answer of the wrong shape), missing-alias (the batch leaves out its last alias), nopageinfo (every comment connection
comes without `pageInfo`), sleep (waits, for an interrupt) and noisy (answers normally but writes a text to stderr).
Listing modes for a board that isn't there: noowner (`repositoryOwner` null), noproject (`projectV2` null),
noproject-after (the first page normal, the page after the cursor answers `projectV2` null), noproject-error and
noowner-error (exit 1 with GitHub's `Could not resolve to a ProjectV2 with the number <n>.` or
`Could not resolve to a User with the login of '<owner>'.`). Any call that isn't `api graphql` exits 1."""
import json
import os
import re
import sys
import time

PAGE = 100
REFERENCES = 10
args = sys.argv[1:]
with open(os.environ["FAKE_GH_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps(args) + "\n")
if args[:2] != ["api", "graphql"]:
    print("fake gh: unexpected call %s" % " ".join(args), file=sys.stderr)
    raise SystemExit(1)


def read_variables(call):
    found = {}
    rest = call[2:]
    while rest:
        flag = rest.pop(0)
        if flag in ("-f", "-F") and rest:
            key, _, value = rest.pop(0).partition("=")
            found[key] = value
    return found


def kind_of(query):
    return "listing" if "projectV2(" in query else "comments" if "comments(last: 100, before:" in query \
        else "refs" if re.search(r"\br\d+: issue\(", query) \
        else "batch" if "closedByPullRequestsReferences" in query else "pages"


variables = read_variables(args)
query = variables.get("query", "")
kind = kind_of(query)
mode, _, only = os.environ.get("FAKE_GH_MODE", "ok").partition(":")
only, _, nth = only.partition("@")
if only and only != kind:
    mode = "ok"
if nth:
    # `<kind>@<n>`: only the n-th call of that kind in this run takes the mode (the log holds this run's calls)
    with open(os.environ["FAKE_GH_LOG"], encoding="utf-8") as log:
        same = [call for call in map(json.loads, log) if kind_of(read_variables(call).get("query", "")) == kind]
    if len(same) != int(nth):
        mode = "ok"
if mode == "ratelimit":
    print("gh: API rate limit exceeded for user ID 1.", file=sys.stderr)
    raise SystemExit(1)
if mode == "exit75":
    print("gh gate: refused", file=sys.stderr)
    raise SystemExit(75)
if mode == "fail":
    print("FAKE-GH-SECRET-STDERR boom", file=sys.stderr)
    raise SystemExit(1)
if mode == "noproject-error":
    print("gh: Could not resolve to a ProjectV2 with the number %s." % variables["number"], file=sys.stderr)
    raise SystemExit(1)
if mode == "noowner-error":
    print("gh: Could not resolve to a User with the login of '%s'." % variables["owner"], file=sys.stderr)
    raise SystemExit(1)
if mode == "sleep":
    time.sleep(60)
if mode == "badshape":
    print(json.dumps({"data": {}}))
    raise SystemExit(0)
if mode == "noisy":
    print("FAKE-GH-SECRET-STDERR note", file=sys.stderr)
with open(os.environ["FAKE_GH_DATA"], encoding="utf-8") as f:
    data = json.load(f)


def offset(cursor):
    return int(cursor[1:]) if cursor else 0


def page(files, after):
    start = offset(after)
    end = start + PAGE
    return {"pageInfo": {"hasNextPage": end < len(files), "endCursor": "c%d" % end},
            "nodes": [{"path": path} for path in files[start:end]]}


def references(number, prs, after):
    """One page of an issue's closing references, REFERENCES of them from the cursor."""
    start = offset(after)
    nodes = []
    for pr in prs[start:start + REFERENCES]:
        nodes.append({"number": pr["number"], "state": pr["state"], "createdAt": pr["createdAt"],
                      "headRefOid": pr["head"], "baseRefName": pr["base"], "isDraft": pr["draft"],
                      "closingIssuesReferences": {"nodes": [{"number": n} for n in pr["closes"]]},
                      "files": dict(page(pr["files"], None), totalCount=len(pr["files"])),
                      "comments": comment_page(pr["comments"])})
    end = start + REFERENCES
    found = {"nodes": nodes, "pageInfo": {"hasNextPage": end < len(prs), "endCursor": "c%d" % end}}
    replaced = data.get("page_info", {}).get("%s@%d" % (number, start))
    if replaced == "missing":
        del found["pageInfo"]
    elif replaced is not None:
        found["pageInfo"] = replaced
    return found


def comment_page(comments, before=None):
    """A comment connection holding the last 100 of `comments` (oldest first), or the 100 before the cursor
    "c<offset>"; its page info says whether older ones remain and where they end, unless the mode drops it."""
    end = offset(before) if before else len(comments)
    start = max(end - PAGE, 0)
    connection = {"nodes": comments[start:end]}
    if mode != "nopageinfo":
        connection["pageInfo"] = {"hasPreviousPage": start > 0, "startCursor": "c%d" % start}
    return connection


if kind == "listing":
    wanted = re.fullmatch(r'"?([^":]+)"?:"(.*)"', variables["filter"])
    items = [item for item in data["items"] if wanted and wanted.group(1) == "-".join(data.get("field", "Status").lower().split())
             and (wanted.group(2) == item["status"] or item.get("leak"))]
    first = min(int(variables["first"]), data.get("short", 10 ** 9))
    start = offset(variables.get("after"))
    nodes = []
    for item in items[start:start + first]:
        content = {"__typename": "Issue", "number": item["issue"], "repository": {"nameWithOwner": item["repo"]}}
        if item.get("other"):
            content = {"__typename": item["other"]}
        nodes.append({"content": content, "status": {"name": item["status"]}})
    end = start + len(nodes)
    owner = "repositoryOwner" if "repositoryOwner(" in query else "organization"
    board = {"projectV2": {"items": {
        "totalCount": data.get("total", len(items)),
        "pageInfo": {"hasNextPage": end < len(items), "endCursor": "c%d" % end}, "nodes": nodes}}}
    # an `organization(login:)` read finds no organization when the board belongs to a user
    answer = {"data": {owner: None if owner == "organization" and data.get("user_owned") else board}}
    if mode == "noowner":  # gh can't resolve the owner
        answer = {"data": {"repositoryOwner": None}}
    elif mode == "noproject" or (mode == "noproject-after" and variables.get("after")):  # the owner has no such board
        answer = {"data": {"repositoryOwner": {"projectV2": None}}}
elif kind == "batch":
    found = {}
    for alias, number in re.findall(r"\b(i\d+): issue\(number: (\d+)\)", query):
        issue = data["issues"].get(number, {"comments": [], "prs": []})
        found[alias] = {"comments": comment_page(issue["comments"]),
                        "closedByPullRequestsReferences": references(number, issue["prs"], None)}
    if mode == "missing-alias" and found:
        found.pop(sorted(found)[-1])
    answer = {"data": {"repository": found}}
elif kind == "refs":
    found = {}
    for alias, number, after in re.findall(
            r"\b(r\d+): issue\(number: (\d+)\) \{ closedByPullRequestsReferences\(first: \d+, after: \"(c\d+)\"", query):
        found[alias] = {"closedByPullRequestsReferences": references(number, data["issues"][number]["prs"], after)}
    answer = {"data": {"repository": found}}
elif kind == "comments":
    found = {}
    owners = {pr["number"]: pr for issue in data["issues"].values() for pr in issue["prs"]}
    for alias, number, before in re.findall(
            r"\b(c[ip]\d+): (?:issue|pullRequest)\(number: (\d+)\) \{ comments\(last: 100, before: \"(c\d+)\"", query):
        thread = data["issues"][number] if alias.startswith("ci") else owners[int(number)]
        found[alias] = {"comments": comment_page(thread["comments"], before)}
    answer = {"data": {"repository": found}}
else:
    found = {}
    owners = {pr["number"]: pr for issue in data["issues"].values() for pr in issue["prs"]}
    for alias, number, after in re.findall(
            r"\b(p\d+): pullRequest\(number: (\d+)\) \{ files\(first: \d+, after: \"(c\d+)\"", query):
        found[alias] = {"files": page(owners[int(number)]["files"], after)}
    answer = {"data": {"repository": found}}
print(json.dumps(answer))
