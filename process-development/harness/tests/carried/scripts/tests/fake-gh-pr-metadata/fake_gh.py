"""Fake `gh` for the pr-metadata tests. It answers only the calls pr-metadata.py makes, from the JSON state file
FAKE_GH_STATE, and appends each call's argv as one JSON line to FAKE_GH_LOG. Any other call exits 1.

State keys:
- prs {"<n>": {...}}: the pull request records `api graphql` returns for each `p<n>: pullRequest(number: <n>)`
  alias of its query; a missing number is null. A record holds whatever the test gives it (comments, reviews and
  labels included).
- trains [...]: the nodes a `trains: search(...)` alias in the same query answers (the train PR candidates: number,
  state, headRefName, body); default none.
- bodyAfterFirstRead {"<n>": "<body>"}: from the second read of PR n on, its body is this (a concurrent edit).
- token: what `auth token` prints; without it `auth token` exits 1 and prints nothing.
- checkRuns {"<sha>": [run, ...]}: the check runs `api repos/<owner>/<name>/commits/<sha>/check-runs?per_page=100&
  page=<n>` returns, 100 to a page, as {"total_count", "check_runs"}.
- journal {"json": {path: value}, "raw": {path: text}}: the answers of the other `api <path>` calls (the signed
  process-state journal, its trust anchor and ruleset policy), keyed by the call's last argument.
`pr edit <n> -R <slug> --body-file <path>` logs {"edit": n, "body": <the file's text>} and exits 0.
"""
import json
import os
import re
import sys

CHECK_RUNS = re.compile(r"repos/[^/]+/[^/]+/commits/([0-9a-f]{40})/check-runs\?per_page=100&page=([1-9][0-9]*)")


def main(argv):
    log_path, state_path = os.environ["FAKE_GH_LOG"], os.environ["FAKE_GH_STATE"]
    with open(state_path, encoding="utf-8") as f:
        state = json.load(f)
    entry = {"argv": argv}
    code = 0
    if argv[:2] == ["api", "graphql"]:
        query = next(arg[len("query="):] for arg in argv if arg.startswith("query="))
        reads = state.setdefault("reads", {})
        repository = {}
        for number in re.findall(r"p([0-9]+): pullRequest\(number: \1\)", query):
            record = state.get("prs", {}).get(number)
            if record is not None and reads.get(number, 0) >= 1 and number in state.get("bodyAfterFirstRead", {}):
                record = dict(record, body=state["bodyAfterFirstRead"][number])
            if record is not None and reads.get(number, 0) >= 1 and number in state.get("headAfterFirstRead", {}):
                record = dict(record, headRefOid=state["headAfterFirstRead"][number])
            reads[number] = reads.get(number, 0) + 1
            repository["p" + number] = record
        with open(state_path, "w", encoding="utf-8") as f:
            json.dump(state, f)
        data = {"repository": repository}
        if "blockedBy(" in query:
            data = {"repository":state["packetDependencies"]}
        elif "closedByPullRequestsReferences(" in query:
            data = {"repository":state["packetTask"]}
        elif "reviewThreads(" in query:
            data = {"repository":state["packetReview"]}
        elif "pr: repository(" in query:
            data = {"pr":{"pullRequest":{"headRefOid":state["prs"]["12"]["headRefOid"]}}}
        if "trains: search(" in query:
            data["trains"] = {"nodes": state.get("trains", [])}
        print(json.dumps({"data": data}))
    elif argv == ["auth", "token"]:
        if state.get("token"):
            print(state["token"])
        else:
            code = 1
    elif len(argv) == 2 and argv[0] == "api" and CHECK_RUNS.fullmatch(argv[1]):
        match = CHECK_RUNS.fullmatch(argv[1])
        runs = state.get("checkRuns", {}).get(match.group(1), [])
        page = int(match.group(2))
        print(json.dumps({"total_count": len(runs), "check_runs": runs[(page - 1) * 100:page * 100]}))
    elif argv[:1] == ["api"] and argv[-1] in state.get("journal", {}).get("json", {}):
        print(json.dumps(state["journal"]["json"][argv[-1]]))
    elif argv[:1] == ["api"] and argv[-1] in state.get("journal", {}).get("raw", {}):
        sys.stdout.write(state["journal"]["raw"][argv[-1]])
    elif argv[:2] == ["pr", "edit"] and "--body-file" in argv:
        with open(argv[argv.index("--body-file") + 1], encoding="utf-8") as f:
            entry = {"edit": int(argv[2]), "body": f.read()}
    else:
        print("fake gh: unexpected call %r" % argv, file=sys.stderr)
        sys.exit(1)
    with open(log_path, "a", encoding="utf-8") as log:
        log.write(json.dumps(entry) + "\n")
    sys.exit(code)


main(sys.argv[1:])
