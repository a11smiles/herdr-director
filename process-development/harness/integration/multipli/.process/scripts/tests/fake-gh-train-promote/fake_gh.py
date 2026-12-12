"""Fake `gh` for the train-promote tests. It answers only the calls train-promote.py makes, from the JSON state file
FAKE_GH_STATE (which it updates, so a rerun sees what an earlier run did), and appends each call's argv as one JSON line
to FAKE_GH_LOG. Any other call exits 1.

State keys:
- prs {"<n>": {state, merged, mergeCommit (a sha or null), isDraft, title, body, headRefName, headRefOid,
  closes [issue numbers]}}: `api graphql` answers each alias `<a>: pullRequest(number: <n>)` of the query with that
  record, only the fields the query names, `mergeCommit` as {"oid"} and `closes` as closingIssuesReferences (each
  issue's project items on project projectNumber of projectOwner, with the Status read from `issues`). Null for a
  number not listed.
- issues {"<n>": {item, status}}: the project item id of the issue (null: not on the project) and its Status name (or
  null). bugs {"<n>": {state, labels}}: answers `<a>: issue(number: <n>)`; a number not listed is null.
- board {id, field {id, name, options}}, projectNumber, projectOwner: answers `board:`.
- fail {"read", "edit", "ready", "merge", "mutation", "readback": "<stderr text>"}: that kind of call prints the text on
  stderr and exits 1. failItem {"<item id>": "<text>"}: the mutation on that item fails. ignoreItems [item ids]: a
  mutation on them succeeds and changes nothing (a read-back that differs). badRead true: a read prints a reply with no
  data.
- closingTotal (in a PR record): the totalCount its closingIssuesReferences reports (default: the number of nodes).
  failExit {"<kind>": code}: the exit status of that kind's `fail` (default 1; 75 is the local gate's refusal).
  badReadBack true: a read-back prints a reply with no data. leaveUnmerged true: a successful `pr merge` records the
  merge commit but leaves the PR's merged flag and state as they were.
- markMerged [pr numbers], mergeSha: a successful `pr merge` marks those PRs merged (their state MERGED) and the PR
  merged with that merge commit. mergeCommand [argv]: run after a successful merge (the test pushes the merge to origin).
- grandchild {"op": "<kind>", "marker": "<path>", "record": "<path>", "delay": <seconds>}: that kind of call acts as a
  supervisor: it starts a grandchild that writes the record file after the delay, writes the marker (the grandchild's
  process id; the supervisor's own is in <marker>.supervisor; on SIGTERM the grandchild shuts down for a second,
  then writes <record>.term; it writes <record>.ready once its SIGTERM handling is set, and the markers wait for that) and waits for it before answering as usual. Like the gh gate, on SIGINT or SIGTERM it forwards SIGTERM to
  the grandchild, waits for it and exits, after "forwardDelay" seconds when that is given. "stubborn": true: the
  supervisor and the grandchild both ignore SIGTERM (and the supervisor SIGINT), so only SIGKILL ends them.
- sleepOn {"op": "<kind>", "marker": "<path>"}: that kind of call creates the marker file holding its process id, then
  sleeps 30 seconds (a run to interrupt).
`pr merge` refuses (exit 1) when --match-head-commit isn't the PR's headRefOid, as GitHub does.
"""
import json
import os
import re
import signal
import subprocess
import sys
import time

PULL = re.compile(r"(\w+): pullRequest\(number: ([0-9]+)\)")
ISSUE = re.compile(r"(\w+): issue\(number: ([0-9]+)\)")


def option(argv, key):
    return next((arg[len(key) + 1:] for arg in argv if arg.startswith(key + "=")), None)


def kind_of(argv):
    if argv[:2] == ["pr", "edit"]:
        return "edit"
    if argv[:2] == ["pr", "ready"]:
        return "ready"
    if argv[:2] == ["pr", "merge"]:
        return "merge"
    if argv[:2] == ["api", "graphql"]:
        query = option(argv, "query")
        if "removeBlockedBy(" in query:
            return "remove-block"
        if option(argv,"id") and "node(id:$id)" in query:
            return "hierarchy"
        if "updateProjectV2ItemFieldValue" in query:
            return "mutation"
        return "readback" if "node(id:" in query else "read"
    return "other"


def project_items(state, number):
    record = state["issues"].get(str(number))
    if not record or record.get("item") is None:
        return []
    return [{"id": record["item"], "project": {"number": state["projectNumber"], "owner": {"login": state["projectOwner"]}},
             "fieldValueByName": {"name": record["status"]} if record.get("status") else None},
            {"id": "OTHER_" + str(number), "project": {"number": 99, "owner": {"login": "elsewhere"}},
             "fieldValueByName": {"name": "Merged"}}]


def pull(state, number, query):
    record = state["prs"].get(number)
    if record is None:
        return None
    wanted = {key: value for key, value in record.items() if key not in ("closes", "closingTotal", "mergeCommit") and
              re.search(r"\b%s\b" % key, query)}
    if "mergeCommit" in query:
        wanted["mergeCommit"] = {"oid": record["mergeCommit"]} if record.get("mergeCommit") else None
    if "closingIssuesReferences" in query:
        nodes = [{"number": issue, "id":"I"+str(issue), "issueType":state["issues"].get(str(issue),{}).get("issueType"),
                  "projectItems": {"nodes": project_items(state, issue)}} for issue in record["closes"]]
        wanted["closingIssuesReferences"] = {"totalCount": record.get("closingTotal", len(nodes)), "nodes": nodes}
    return wanted


def read(state, query):
    repository = {alias: pull(state, number, query) for alias, number in PULL.findall(query)}
    for alias, number in ISSUE.findall(query):
        bug = state.get("bugs", {}).get(number)
        repository[alias] = None if bug is None else {"state": bug["state"], "labels": {"nodes": [{"name": n} for n in
                                                                                                bug["labels"]]}}
    data = {"repository": repository}
    if "board:" in query:
        data["board"] = {"projectV2": state["board"]}
    return {"data": data}


def find_item(state, item):
    return next((record for record in state["issues"].values() if record.get("item") == item), None)


def main(argv):
    log_path, state_path = os.environ["FAKE_GH_LOG"], os.environ["FAKE_GH_STATE"]
    with open(state_path, encoding="utf-8") as f:
        state = json.load(f)
    with open(log_path, "a", encoding="utf-8") as log:
        log.write(json.dumps({"argv": argv}) + "\n")
    kind = kind_of(argv)
    sleep = state.get("sleepOn")
    if sleep and sleep["op"] == kind:
        with open(sleep["marker"], "w", encoding="utf-8") as marker:
            marker.write(str(os.getpid()))
        time.sleep(30)
    grand = state.get("grandchild")
    if grand and grand["op"] == kind:
        # A supervisor, as the gh gate is: it starts the real gh (here a grandchild that records the call only after
        # its delay), writes the marker and waits for it.
        stubborn = grand.get("stubborn", False)
        code = ("import os, signal, sys, time\n"
                "def stop(number, frame):\n"
                "    time.sleep(1)  # a clean shutdown that a SIGKILL would cut short\n"
                "    open(sys.argv[2] + '.term', 'w').write('stopped')\n"
                "    os._exit(0)\n"
                "signal.signal(signal.SIGTERM, signal.SIG_IGN if sys.argv[3] == '1' else stop)\n"
                "open(sys.argv[2] + '.ready', 'w').write('ready')\n"
                "time.sleep(float(sys.argv[1]))\n"
                "open(sys.argv[2], 'w').write('recorded')")
        child = subprocess.Popen([sys.executable, "-I", "-c", code, str(grand["delay"]), grand["record"],
                                  "1" if stubborn else "0"])

        forwarded = []

        def forward(number, frame):  # the gate forwards SIGINT and SIGTERM to the real gh; the wait below then ends
            time.sleep(grand.get("forwardDelay", 0))
            forwarded.append(number)
            child.terminate()

        signal.signal(signal.SIGTERM, signal.SIG_IGN if stubborn else forward)
        signal.signal(signal.SIGINT, signal.SIG_IGN if stubborn else forward)
        for _ in range(600):  # the markers tell a test the grandchild can take SIGTERM as its handler says
            if os.path.exists(grand["record"] + ".ready"):
                break
            time.sleep(0.05)
        with open(grand["marker"] + ".supervisor", "w", encoding="utf-8") as marker:
            marker.write(str(os.getpid()))
        with open(grand["marker"], "w", encoding="utf-8") as marker:
            marker.write(str(child.pid))
        child.wait()
        if forwarded:  # the real gh has ended: exit as the gate does
            os._exit(128 + forwarded[0])
    failure = state.get("fail", {}).get(kind)
    if kind == "mutation":
        failure = state.get("failItem", {}).get(option(argv, "item")) or failure
    if failure:
        print(failure, file=sys.stderr)
        return state.get("failExit", {}).get(kind, 1)
    if kind == "read":
        if state.get("badRead"):
            print(json.dumps({"data": {}}))
        else:
            print(json.dumps(read(state, option(argv, "query"))))
        return 0
    if kind == "remove-block":
        edge = [option(argv,"source"),option(argv,"target")]
        if edge in state["blocks"]:
            state["blocks"].remove(edge)
            save(state_path,state)
        print(json.dumps({"data":{"removeBlockedBy":{"clientMutationId":None}}}))
        return 0
    if kind == "hierarchy":
        issue = option(argv,"id")
        record = state["issues"][issue[1:]]
        query = option(argv,"query")
        node = {"id":issue}
        if "projectItems(" in query:
            field = "projectItems"
            node["issueType"] = record["issueType"]
            nodes = [dict(id=record["item"], project=dict(id=state["board"]["id"]),
                          isArchived=False,value=dict(name=record["status"]))]
        elif "subIssues(" in query:
            field = "subIssues"
            nodes = [dict(id="I"+key) for key,value in state["issues"].items() if value.get("parent")==issue]
        elif "blocking(" in query:
            field = "blocking"
            nodes = [dict(id=b) for a,b in state["blocks"] if a==issue]
        else:
            field = None
            node["parent"] = dict(id=record["parent"]) if record.get("parent") else None
        if field:
            offset = int(option(argv,"cursor") or 0)
            more = offset + 1 < len(nodes)
            node[field] = dict(nodes=nodes[offset:offset+1],totalCount=len(nodes),
                               pageInfo=dict(hasNextPage=more,endCursor=str(offset+1) if more else None))
        print(json.dumps({"data":{"node":node}}))
        return 0
    if kind == "mutation":
        item, chosen = option(argv, "item"), option(argv, "option")
        record = find_item(state, item)
        if item not in state.get("ignoreItems", []):
            record["status"] = next(o["name"] for o in state["board"]["field"]["options"] if o["id"] == chosen)
            save(state_path, state)
        print(json.dumps({"data": {"updateProjectV2ItemFieldValue": {"projectV2Item": {"id": item}}}}))
        return 0
    if kind == "readback":
        if state.get("badReadBack"):
            print(json.dumps({"data": {}}))
            return 0
        record = find_item(state, option(argv, "item"))
        status = record.get("status")
        print(json.dumps({"data": {"node": {"fieldValueByName": {"name": status} if status else None}}}))
        return 0
    number = argv[2]
    pr = state["prs"][number]
    if kind == "edit":
        pr["title"] = argv[argv.index("--title") + 1]
        with open(argv[argv.index("--body-file") + 1], encoding="utf-8", newline="") as f:
            pr["body"] = f.read()
    elif kind == "ready":
        pr["isDraft"] = False
    elif kind == "merge":
        if argv[argv.index("--match-head-commit") + 1] != pr["headRefOid"]:
            print("Head branch was modified. Review and try the merge again.", file=sys.stderr)
            return 1
        pr.update(mergeCommit=state["mergeSha"])
        if not state.get("leaveUnmerged"):
            pr.update(merged=True, state="MERGED")
        for other in state.get("markMerged", []):
            state["prs"][str(other)].update(merged=True, state="MERGED")
        save(state_path, state)
        if state.get("mergeCommand"):
            subprocess.run(state["mergeCommand"], check=True, capture_output=True)
        return 0
    else:
        print("fake gh: unexpected call %r" % argv, file=sys.stderr)
        return 1
    save(state_path, state)
    return 0


def save(path, state):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f)


sys.exit(main(sys.argv[1:]))
