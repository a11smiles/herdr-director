"""Fake `gh` for the train-record tests. It answers only the calls train-record.py makes, from the JSON state file
FAKE_GH_STATE, and appends each call's argv as one JSON line to FAKE_GH_LOG. Any other call exits 1.

State keys:
- prs {"<n>": {"body", "headRefName", "headRefOid"}}: `api graphql` prints {"data": {"repository": {"pr": <record>}}}
  for the `pr: pullRequest(number: <n>)` alias of its query; a missing number is null.
- failRead, failEdit "<stderr text>": that call prints the text on stderr and exits 1.
- badReply true: `api graphql` prints a reply with no repository data.
- ignoreEdit true: `pr edit` succeeds but leaves the body as it was (a read-back that differs).
- sleepOnRead "<marker path>": `api graphql` creates the marker file holding its own process id and its parent's
  ("<pid> <ppid>"), then sleeps 30 seconds (a run to interrupt; the ids let a test check the call is still blocked
  when it sends the signal, and that the run itself started it).
`pr edit <n> -R <slug> --body-file <path>` stores the file's text as PR n's body (unless ignoreEdit) and exits 0.
"""
import json
import os
import re
import sys
import time


def main(argv):
    log_path, state_path = os.environ["FAKE_GH_LOG"], os.environ["FAKE_GH_STATE"]
    with open(state_path, encoding="utf-8") as f:
        state = json.load(f)
    with open(log_path, "a", encoding="utf-8") as log:
        log.write(json.dumps({"argv": argv}) + "\n")
    if argv[:2] == ["api", "graphql"]:
        if state.get("failRead"):
            print(state["failRead"], file=sys.stderr)
            return 1
        if state.get("sleepOnRead"):
            with open(state["sleepOnRead"], "w", encoding="utf-8") as marker:
                marker.write("%d %d" % (os.getpid(), os.getppid()))
            time.sleep(30)
        if state.get("badReply"):
            print(json.dumps({"data": {}}))
            return 0
        query = next(arg[len("query="):] for arg in argv if arg.startswith("query="))
        number = re.search(r"pr: pullRequest\(number: ([0-9]+)\)", query).group(1)
        print(json.dumps({"data": {"repository": {"pr": state.get("prs", {}).get(number)}}}))
        return 0
    if argv[:2] == ["pr", "edit"] and "--body-file" in argv:
        if state.get("failEdit"):
            print(state["failEdit"], file=sys.stderr)
            return 1
        if not state.get("ignoreEdit"):
            with open(argv[argv.index("--body-file") + 1], encoding="utf-8", newline="") as f:
                state["prs"][argv[2]]["body"] = f.read()
            with open(state_path, "w", encoding="utf-8") as f:
                json.dump(state, f)
        return 0
    print("fake gh: unexpected call %r" % argv, file=sys.stderr)
    return 1


sys.exit(main(sys.argv[1:]))
