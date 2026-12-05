"""Fake `gh` for the ready-check tests. It answers only the calls ready-check.py makes, from the JSON state file
FAKE_GH_STATE, and appends each call's argv as one JSON line to FAKE_GH_LOG. Any other call exits 1.

State keys:
- issues {"<api path>": {...}}: `api repos/<owner>/<repo>/issues/<n>` prints the record; a missing path is an HTTP
  404 (exit 1).
- lists {"<api path>": [...]}: `api <path>?per_page=<k>&page=<p>` prints that page's slice of the list (sub-issues,
  comments, blocked-by); a missing path is an empty list.
- closing {"<owner>/<repo>#<n>": [...]}: the closedByPullRequestsReferences nodes `api graphql` answers for issue n,
  given as -F owner=, -F name= and -F number=.
"""
import json
import os
import re
import sys

PAGED = re.compile(r"(repos/[^?]+)\?per_page=([0-9]+)&page=([0-9]+)")


def fail(message):
    print(message, file=sys.stderr)
    sys.exit(1)


def main(argv):
    with open(os.environ["FAKE_GH_LOG"], "a", encoding="utf-8") as log:
        log.write(json.dumps(argv) + "\n")
    with open(os.environ["FAKE_GH_STATE"], encoding="utf-8") as f:
        state = json.load(f)
    if len(argv) < 2 or argv[0] != "api":
        fail("fake gh: unexpected call %r" % argv)
    if argv[1] == "graphql":
        fields = dict(arg.split("=", 1) for arg in argv[2:] if "=" in arg and not arg.startswith("query="))
        key = "%s/%s#%s" % (fields.get("owner"), fields.get("name"), fields.get("number"))
        nodes = state.get("closing", {}).get(key, [])
        start = int(fields.get("after",0))
        found = nodes[start:start+100]
        page = {"hasNextPage":start+len(found)<len(nodes),"endCursor":str(start+len(found))}
        print(json.dumps({"data": {"repository": {"issue": {"closedByPullRequestsReferences": {"nodes": found,"pageInfo":page}}}}}))
        return
    if len(argv) != 2:
        fail("fake gh: unexpected call %r" % argv)
    paged = PAGED.fullmatch(argv[1])
    if paged:
        size, page = int(paged.group(2)), int(paged.group(3))
        items = state.get("lists", {}).get(paged.group(1), [])
        print(json.dumps(items[(page - 1) * size:page * size]))
        return
    if argv[1] in state.get("issues", {}):
        print(json.dumps(state["issues"][argv[1]]))
        return
    fail("gh: Not Found (HTTP 404)")


main(sys.argv[1:])
