"""Fake gh for run_trunk_check.py. Logs each call's arguments as one JSON line to FAKE_GH_LOG, then answers from the JSON
scenario file named by FAKE_GH_SCENARIO (read on every call, so a test can change it between runs). The calls it knows:

- `gh api graphql` whose query holds reviewThreads: the full read, the step "read". The answer is built from base, head,
  created, closing (a flat list of issue numbers), rollup (false: no status rollup at all), contexts (a flat list of
  nodes as GraphQL gives them), threads (a list of pages, each a list of isResolved values) and open (a list of pages,
  each a list of {number, head}). closing and contexts are cut into pages of page_size (default 100); a cursor field
  (closing, contexts, threads, prs) holding "x<start>" (closing, contexts) or "t<n>" and "o<n>" asks for that page.
- `gh api graphql` without it: the head read, the step "end": end_head, else head.
- `gh api [--paginate --slurp] repos/<slug>/code-scanning/alerts?...`: the step "alerts": `alerts` open alerts, a list of
  pages of 100 as --slurp prints them, served to the one invocation.
- any other `gh api repos/...` and `gh pr view ...`: the delivery check's reads (a fixture's or the project's own), the
  step "delivery-read". It serves the project's own delivery check a fixture task: the PR (issue-42-fixture, closing
  #42, a Head, Refs and Lane body), the task's issue, main's head (main_head) and no comments.

scenario["fail"][<step>] makes that step fail: ratelimit (the primary rate-limit text, exit 1), exit75 (the gh gate's
refusal), error (exit 1), notjson, nopr (no pull request in the answer), and the wrong shapes nodata (no `data`),
badhead (a head that isn't 40 hex digits), nodes (nodes that aren't a list), nocursor (a next page with no cursor),
samecursor (a next page that repeats its cursor), cyclecursor (review-thread cursors tA, tB, then tA again), stringnext (hasNextPage as the text "true") and object (alerts as an object); scenario["sleep"] names a step that waits, for an interrupt. Any other call, `gh project ...` included, is logged and exits 1."""
import json
import os
import sys
import time

args = sys.argv[1:]
with open(os.environ["FAKE_GH_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps(args) + "\n")
with open(os.environ["FAKE_GH_SCENARIO"], encoding="utf-8") as f:
    data = json.load(f)
paths = [word for word in args[1:] if word.startswith("repos/")]


def field(name):
    """The value of `-f name=value` or `-F name=value`, or None."""
    for n, word in enumerate(args[:-1]):
        if word in ("-f", "-F") and args[n + 1].startswith(name + "="):
            return args[n + 1].split("=", 1)[1]
    return None


def flat(cursor, items):
    """(page, connection) of a flat list cut into pages of page_size."""
    size = data.get("page_size", 100)
    start = int(cursor[1:]) if cursor else 0
    more = start + size < len(items)
    return items[start:start + size], {"hasNextPage": more, "endCursor": "x%d" % (start + size) if more else None}


def paged(cursor, pages, prefix):
    index = int(cursor[1:]) if cursor else 0
    more = index + 1 < len(pages)
    return pages[index], {"hasNextPage": more, "endCursor": "%s%d" % (prefix, index + 1) if more else None}


if args[:2] == ["api", "graphql"]:
    step = "read" if "reviewThreads" in (field("query") or "") else "end"
elif args[:1] == ["api"] and paths and "/code-scanning/alerts" in paths[0]:
    step = "alerts"
elif (args[:1] == ["api"] and paths and "code-scanning" not in paths[0]) or args[:2] == ["pr", "view"]:
    step = "delivery-read"  # the delivery check's reads, a fixture's or the project's own
else:
    print("fake gh: unexpected call %s" % " ".join(args), file=sys.stderr)
    raise SystemExit(1)
if data.get("sleep") == step:
    time.sleep(60)
mode = (data.get("fail") or {}).get(step)
if mode == "ratelimit":
    print("gh: API rate limit exceeded for user ID 1.", file=sys.stderr)
    raise SystemExit(1)
if mode == "exit75":
    print("gh gate: refused", file=sys.stderr)
    raise SystemExit(75)
if mode == "error":
    print("gh: boom", file=sys.stderr)
    raise SystemExit(1)
if mode == "notjson":
    print("not json")
    raise SystemExit(0)
if mode == "nodata" and step in ("read", "end"):
    print(json.dumps({"errors": []}))
elif step == "delivery-read":
    path = paths[0] if paths else ""
    if args[:2] == ["pr", "view"]:  # the project's delivery check's first read: the PR of a fixture task
        print(json.dumps({"number": int(args[2]), "headRefName": "issue-42-fixture", "headRefOid": data["head"],
                          "body": "Head: %s\nCloses #42\nRefs #40\nLane: Standard" % data["head"],
                          "closingIssuesReferences": [{"number": 42, "repository": {
                              "owner": {"login": data.get("delivery_slug", "o/r").split("/")[0]},
                              "name": data.get("delivery_slug", "o/r").split("/")[1]}}]}))
    elif path.endswith("/branches/main"):
        print(json.dumps({"commit": {"sha": data.get("main_head", "0" * 40)}}))
    elif path.endswith("/comments"):
        print(json.dumps([[]]))
    elif "/issues/" in path:
        number = int(path.rsplit("/", 1)[1])
        repository = "https://api.github.com/repos/" + data.get("delivery_slug", "o/r")
        print(json.dumps({"number": number, "body": "Lane: Standard", "state": "open",
                          "type": {"name": "Task" if number == 42 else "Requirement"},
                          "parent_issue_url": repository + "/issues/40" if number == 42 else None,
                          "repository_url": repository}))
    else:
        print(json.dumps({"number": 0}))
elif step == "alerts":
    pages = [[{"number": n} for n in range(start, min(start + 100, data.get("alerts", 0)))]
             for start in range(0, max(data.get("alerts", 0), 1), 100)]
    print(json.dumps({"message": "not a list"} if mode == "object" else pages))
elif step == "end":
    pull = None if mode == "nopr" else {"headRefOid": data.get("end_head") or data["head"]}
    print(json.dumps({"data": {"pr": {"pullRequest": pull}}}))
else:
    closing, closing_info = flat(field("closing"), data["closing"])
    contexts, contexts_info = flat(field("contexts"), data["contexts"])
    # cyclecursor's tA and tB name no page; each read of them gives the first page again
    threads, threads_info = paged(None if mode == "cyclecursor" else field("threads"), data["threads"], "t")
    opened, opened_info = paged(field("prs"), data["open"], "o")
    contexts_node = {"nodes": contexts, "pageInfo": contexts_info}
    rollup = {"contexts": contexts_node} if data.get("rollup", True) else None
    pull = {"baseRefName": data["base"], "headRefOid": data["head"], "createdAt": data["created"],
            "closingIssuesReferences": {"nodes": [{"number": n} for n in closing], "pageInfo": closing_info},
            "commits": {"nodes": [{"commit": {"statusCheckRollup": rollup}}]},
            "reviewThreads": {"nodes": [{"isResolved": r} for r in threads], "pageInfo": threads_info}}
    if mode == "badhead":
        pull["headRefOid"] = "xyz"
    if mode == "nodes":
        pull["reviewThreads"]["nodes"] = "not a list"
    if mode == "nocursor":
        pull["reviewThreads"]["pageInfo"] = {"hasNextPage": True, "endCursor": None}
    if mode == "stringnext":  # hasNextPage as the text "true", not a JSON boolean
        pull["reviewThreads"]["pageInfo"] = {"hasNextPage": "true", "endCursor": "t1"}
    if mode in ("samecursor", "cyclecursor"):  # a next page whose cursor never moves, or goes tA, tB, tA, ...; the
        # fake stops a looping caller after 8 reads
        cycle = {None: "tA", "tA": "tB", "tB": "tA"}
        pull["reviewThreads"]["pageInfo"] = {"hasNextPage": True, "endCursor": "t1" if mode == "samecursor" else
                                             cycle.get(field("threads"), "tA")}
        with open(os.environ["FAKE_GH_LOG"], encoding="utf-8") as log:
            if sum(1 for line in log if "reviewThreads" in line) > 8:
                print("gh: fake stops a looping caller", file=sys.stderr)
                raise SystemExit(1)
    listed = {"nodes": [{"number": p["number"], "headRefOid": p["head"]} for p in opened], "pageInfo": opened_info}
    print(json.dumps({"data": {"pr": {"pullRequest": None if mode == "nopr" else pull},
                               "open": {"pullRequests": listed}}}))
