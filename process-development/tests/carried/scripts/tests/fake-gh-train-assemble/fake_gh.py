"""Fake `gh` for the train-assemble tests. It answers only the one call train-assemble.py makes, `api graphql` with a
query, from the JSON state file FAKE_GH_STATE, and appends each call's argv as one JSON line to FAKE_GH_LOG. Any other
call, and any query that isn't a `query(...)`, exits 1 without an answer.

State keys:
- prs [<PullRequest node>]: the search results in order; the reply's pages are slices of it, as many as the query's
  `first: <n>` asks for, and the cursor of a page is the offset of its first item (`-f cursor=<offset>`).
- train [<node>]: the nodes of the `train` alias's `pullRequests` (the train's open PR, if any).
- failPage {"page": <n>, "text": "<stderr text>"}: the call for page n (from 1) prints the text on stderr and exits 1.
- failAlways "<stderr text>": every call does that.
- badReply true: the reply holds no data.
- sleepOnRead "<marker path>": the call writes its own process id to the marker, then sleeps 30 seconds.
"""
import json
import os
import re
import sys
import time


def main(argv):
    with open(os.environ["FAKE_GH_STATE"], encoding="utf-8") as f:
        state = json.load(f)
    with open(os.environ["FAKE_GH_LOG"], "a", encoding="utf-8") as log:
        log.write(json.dumps({"argv": argv}) + "\n")
    if argv[:2] != ["api", "graphql"]:
        print("fake gh: unexpected call %r" % argv, file=sys.stderr)
        return 1
    fields = {arg.split("=", 1)[0]: arg.split("=", 1)[1] for arg in argv if "=" in arg and not arg.startswith("-")}
    query = fields.get("query", "")
    if not query.lstrip().startswith("query"):
        print("fake gh: not a query: %r" % query[:40], file=sys.stderr)
        return 1
    size = int(re.search(r"search\(type: ISSUE, query: \$search, first: ([0-9]+)", query).group(1))
    offset = int(fields.get("cursor", "0"))
    if state.get("failAlways"):
        print(state["failAlways"], file=sys.stderr)
        return 1
    failing = state.get("failPage")
    if failing and failing["page"] == offset // size + 1:
        print(failing["text"], file=sys.stderr)
        return 1
    if state.get("sleepOnRead"):
        with open(state["sleepOnRead"], "w", encoding="utf-8") as marker:
            marker.write(str(os.getpid()))
        time.sleep(30)
    if state.get("badReply"):
        print(json.dumps({"data": {}}))
        return 0
    prs, end = state.get("prs", []), offset + size
    print(json.dumps({"data": {"train": {"pullRequests": {"nodes": state.get("train", [])}},
                               "prs": {"pageInfo": {"hasNextPage": end < len(prs), "endCursor": str(end)},
                                       "nodes": prs[offset:end]}}}))
    return 0


sys.exit(main(sys.argv[1:]))
