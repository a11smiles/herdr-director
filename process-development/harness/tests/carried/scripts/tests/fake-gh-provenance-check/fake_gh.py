"""Test double for `gh`, for run_provenance_check.py. It answers the three calls provenance-check and provenance-claims
make, from the JSON file FAKE_GH_STATE, and appends the arguments of every call as one line to FAKE_GH_LOG.

State keys:
  slug         the repository every call must name, else the call fails as GitHub's missing repository does
  items        {"<number>": {"kind": "issue"|"pr", "state", "body", "labels": [names], "head" (a pr), "parent" (an
               issue), "closing": [numbers] (a pr), "comments": [{"body", "createdAt", "url"}]}}; a number it lacks
               fails with gh's own text for a number that does not resolve
  comments     {"issues": {"<id>": {...}}, "pulls": {"<id>": {...}}}: the records `gh api repos/<slug>/issues/comments/<id>`
               and `.../pulls/comments/<id>` print; an id it lacks fails with gh's own HTTP 404 text
  page_size    comments per GraphQL page (default 100); a listing of more is printed as several pages
  fail_after   the number of calls that succeed before every later call fails with `fail`
  fail         {"code": <exit status>, "stderr": <text>} (default exit 1)
  raw          text printed in place of the answer of every GraphQL call (a wrong-shaped answer)
  changed_body {"<number>": <body>}: the body the GraphQL read prints once FAKE_GH_BODY_CHANGED is set, while `gh pr view`
               (the listing) still prints the original: a body edited after the listing was made
With FAKE_GH_HANG set it waits instead of answering, after writing its process id to FAKE_GH_PID.
"""
import json
import os
import sys
import time

NOT_RESOLVED = "gh: Could not resolve to an issue or pull request with the number of %s."
NOT_FOUND = "gh: Not Found (HTTP 404)"


def fail(code, text):
    print(text, file=sys.stderr)
    sys.exit(code)


def fields_of(args):
    """{name: value} of every `-f name=value` and `-F name=value` pair."""
    values = {}
    for index, word in enumerate(args):
        if word in ("-f", "-F") and index + 1 < len(args):
            name, _, value = args[index + 1].partition("=")
            values[name] = value
    return values


def page(number, item, comments, more, cursor):
    node = {"__typename": "PullRequest" if item["kind"] == "pr" else "Issue", "state": item.get("state", "OPEN"),
            "body": item.get("body", ""), "labels": {"nodes": [{"name": name} for name in item.get("labels", [])]},
            "comments": {"nodes": comments, "pageInfo": {"hasNextPage": more, "endCursor": cursor}}}
    if item["kind"] == "pr":
        node["headRefOid"] = item.get("head")
        node["closingIssuesReferences"] = {"nodes": [{"number": n} for n in item.get("closing", [])]}
    else:
        node["parent"] = None if item.get("parent") is None else {"number": item["parent"]}
    return {"data": {"repository": {"issueOrPullRequest": node}}}


def main(args):
    state_path, log = os.environ["FAKE_GH_STATE"], os.environ["FAKE_GH_LOG"]
    with open(log, "a", encoding="utf-8") as f:
        f.write(" ".join(args).replace("\n", " ") + "\n")
    with open(log, encoding="utf-8") as f:
        calls = len(f.read().splitlines())
    with open(state_path, encoding="utf-8") as f:
        state = json.load(f)
    if os.environ.get("FAKE_GH_HANG"):
        with open(os.environ["FAKE_GH_PID"], "w") as f:
            f.write(str(os.getpid()))
        time.sleep(30)
    if "fail_after" in state and calls > state["fail_after"]:
        fail(state.get("fail", {}).get("code", 1), state.get("fail", {}).get("stderr", "gh: failed"))
    items, slug = state.get("items", {}), state["slug"]
    if args[:2] == ["pr", "view"]:
        number = args[2]
        if args[3:6] != ["--repo", slug, "--json"] or args[6] != "body,headRefOid,number":
            fail(1, "gh: unexpected pr view arguments: %s" % " ".join(args))
        item = items.get(number)
        if item is None or item["kind"] != "pr":
            fail(1, NOT_RESOLVED % number)
        print(json.dumps({"body": item["body"], "headRefOid": item["head"], "number": int(number)}))
    elif args[:2] == ["api", "graphql"]:
        fields = fields_of(args)
        if fields.get("owner") + "/" + fields.get("name") != slug:
            fail(1, "gh: Could not resolve to a Repository with the name '%s/%s'." % (fields.get("owner"), fields.get("name")))
        if "raw" in state:
            print(state["raw"])
            return
        number = fields["number"]
        item = items.get(number)
        if item is None:
            fail(1, NOT_RESOLVED % number)
        if os.environ.get("FAKE_GH_BODY_CHANGED") and number in state.get("changed_body", {}):
            item = dict(item, body=state["changed_body"][number])
        size = state.get("page_size", 100)
        comments = item.get("comments", [])
        chunks = [comments[i:i + size] for i in range(0, len(comments), size)] or [[]]
        pages = [page(number, item, chunk, index < len(chunks) - 1, "cursor%d" % index) for index, chunk in enumerate(chunks)]
        if "--paginate" in args and "--slurp" in args:
            print(json.dumps(pages))
        elif "--paginate" in args:
            print("".join(json.dumps(p) for p in pages))  # what gh prints without --slurp: not one JSON value
        else:
            print(json.dumps(pages[0]))
    elif len(args) == 2 and args[0] == "api" and args[1].startswith("repos/"):
        parts = args[1].split("/")
        if parts[1] + "/" + parts[2] != slug or parts[3] not in ("issues", "pulls") or parts[4] != "comments":
            fail(1, "gh: unexpected api path: %s" % args[1])
        record = state.get("comments", {}).get(parts[3], {}).get(parts[5])
        if record is None:
            fail(1, NOT_FOUND)
        print(json.dumps(record))
    else:
        fail(1, "gh: unexpected arguments: %s" % " ".join(args))


main(sys.argv[1:])
