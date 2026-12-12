"""Fake gh for run_review_scope.py. Logs each call's arguments as one JSON line to FAKE_GH_LOG, then answers the one
`gh api graphql` read review-scope makes with the pull request head FAKE_GH_HEAD, unless FAKE_GH_MODE says otherwise:
ratelimit (a primary rate-limit text on stderr, exit 1), secondary (the secondary text), exit75 (the gh gate's
refusal), sleep (waits, for an interrupt), notjson, nopr (no such pull request), badhead (a head that isn't a SHA).
Any other call exits 1."""
import json
import os
import sys
import time

args = sys.argv[1:]
with open(os.environ["FAKE_GH_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps(args) + "\n")
mode = os.environ.get("FAKE_GH_MODE", "ok")
if args[:2] != ["api", "graphql"]:
    print("fake gh: unexpected call %s" % " ".join(args), file=sys.stderr)
    raise SystemExit(1)
if mode == "ratelimit":
    print("gh: API rate limit exceeded for user ID 1.", file=sys.stderr)
    raise SystemExit(1)
if mode == "secondary":
    print("You have exceeded a secondary rate limit.", file=sys.stderr)
    raise SystemExit(1)
if mode == "exit75":
    print("gh gate: refused", file=sys.stderr)
    raise SystemExit(75)
if mode == "sleep":
    time.sleep(60)
if mode == "notjson":
    print("not json")
    raise SystemExit(0)
head = os.environ.get("FAKE_GH_HEAD", "")
pull = {"headRefOid": "xyz"} if mode == "badhead" else {"headRefOid": head}
print(json.dumps({"data": {"pr": {"pullRequest": None if mode == "nopr" else pull}}}))
