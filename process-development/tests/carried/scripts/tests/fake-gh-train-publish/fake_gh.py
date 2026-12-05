"""Fake `gh` for the train-publish tests. It answers only the calls train-publish.py (and the train-record write it
reuses) makes, from the JSON state file FAKE_GH_STATE, and appends each call's argv as one JSON line to FAKE_GH_LOG.
Any other call exits 1. It never reaches the network.

State keys:
- slug "<owner>/<name>": the one repository it knows; a GraphQL read of another owner or name finds no repository.
- board {"owner", "number", "field", "options": [names]}: the project the Status field lives on. The IDs it returns
  are derived, so a test can tell a value the fake returned from one the script invented: project `PROJECT_<owner>_
  <number>`, field `FIELD_<field>`, option `OPTION_<name>`, issue `ISSUE_<slug>_<n>` and item `ITEM_<slug>_<n>`.
- prs {"<n>": {"body", "headRefName", "headRefOid", "isDraft"}}: the open pull requests; next_pr is the number
  `pr create` gives (default 900).
- closing {"<pr>": [issue numbers]} and issues {"<n>": {"comments": [texts], "status": <name or null>, "onBoard": bool,
  "repository": its nameWithOwner, default the repository}}.
- ignoreStatus true: the Status mutation succeeds and leaves the Status as it was (a read-back that differs).
- fail [{"call", "nth", "mode", "after", "ready", "delay"}]: with "delay" the first call of that kind starts that many
  seconds late (before it is counted: a slow start). The nth (default 1) call of that kind misbehaves. Calls are
  counted in the state file, so a rerun's calls are counted on. Kinds: batch (the one aliased read), pages (the older
  comment pages), trread (a `pr: pullRequest(number:)` read), create, edit, comment, mutation, readback. Modes: rate (stderr
  `API rate limit exceeded`, exit 1), typed (stderr `gate says wait`, exit 75), graphql (a RATE_LIMITED GraphQL error
  with exit 0), match (stderr `HTTP 429 Too Many Requests`), fail (stderr `boom`, exit 1), garbage (stdout that isn't
  JSON, exit 0) and sleep (the file `ready` is written with the process id, then 30 seconds of sleep). With "after"
  true the call's effect lands first, then it fails.
"""
import json
import os
import re
import sys
import time

KINDS = {"comment": ("issue", "comment"), "create": ("pr", "create"), "edit": ("pr", "edit")}


def derived(state):
    slug = state["slug"]
    board = state["board"]
    return {"project": "PROJECT_%s_%s" % (board["owner"], board["number"]), "field": "FIELD_" + board["field"],
            "issue": lambda n: "ISSUE_%s_%s" % (slug, n), "item": lambda n: "ITEM_%s_%s" % (slug, n),
            "option": lambda name: "OPTION_" + name}


def page(comments, end=None):
    end = len(comments) if end is None else end
    start = max(0, end - 100)
    return {"pageInfo": {"hasPreviousPage": start > 0, "startCursor": str(start)},
            "nodes": [{"body": body} for body in comments[start:end]]}


def variables(argv):
    found = {}
    for flag, item in zip(argv, argv[1:]):
        if flag in ("-f", "-F") and "=" in item:
            key, _, value = item.partition("=")
            found[key] = value
    return found


def classify(argv):
    if argv[:2] == ["api", "graphql"]:
        query = next(arg[len("query="):] for arg in argv if arg.startswith("query="))
        if "pullRequests(headRefName" in query:
            return "batch", query
        if "comments(last: 100, before:" in query:
            return "pages", query
        if "pr: pullRequest(number:" in query:
            return "trread", query
        if "updateProjectV2ItemFieldValue" in query:
            return "mutation", query
        if "$item: ID!" in query:
            return "readback", query
        return "other", query
    for kind, head in KINDS.items():
        if argv[:2] == list(head):
            return kind, ""
    return "other", ""


def misbehave(state, kind, count):
    """The fault (a dict) due for this call, or None."""
    for fault in state.get("fail", []):
        if fault["call"] == kind and fault.get("nth", 1) == count:
            return fault
    return None


def explode(fault):
    """Print the fault's symptom; the exit code."""
    mode = fault["mode"]
    if mode == "rate":
        print("API rate limit exceeded for user", file=sys.stderr)
        return 1
    if mode == "typed":
        print("gate says wait", file=sys.stderr)
        return 75
    if mode == "graphql":
        print(json.dumps({"errors": [{"type": "RATE_LIMITED", "message": "slow down"}]}))
        return 0
    if mode == "match":
        print("HTTP 429 Too Many Requests", file=sys.stderr)
        return 1
    if mode == "garbage":
        print("this is not json")
        return 0
    print("boom", file=sys.stderr)
    return 1


def known(state, who):
    return "%s/%s" % (who.get("owner"), who.get("name")) == state["slug"]


def board_for(state, who):
    board, ids = state["board"], derived(state)
    if (who.get("projectOwner"), who.get("projectNumber"), who.get("field")) != (
            board["owner"], str(board["number"]), board["field"]):
        return None
    return {"projectV2": {"id": ids["project"], "field": {
        "id": ids["field"], "name": board["field"],
        "options": [{"id": ids["option"](name), "name": name} for name in board["options"]]}}}


def issue_node(state, number):
    """The node for a closing issue: a number in the repository, or "<owner>/<name>#<n>" in another one."""
    ids = derived(state)
    if isinstance(number, str):
        repo, local = number.split("#")
        issue = {**state["foreignIssues"][number], "repository": repo}
        return {"id": "ISSUE_%s_%s" % (repo, local), "number": int(local), "repository": {"nameWithOwner": repo},
                "projectItems": {"nodes": []}, "comments": page(issue["comments"])}
    issue = state["issues"][str(number)]
    items = [{"id": ids["item"](number), "project": {"number": state["board"]["number"],
                                                     "owner": {"login": state["board"]["owner"]}},
              "fieldValueByName": {"name": issue["status"]} if issue.get("status") else None}] \
        if issue.get("onBoard", True) else []
    return {"id": ids["issue"](number), "number": number,
            "repository": {"nameWithOwner": issue.get("repository", state["slug"])}, "projectItems": {"nodes": items},
            "comments": page(issue["comments"])}


def batch(state, who, query):
    if not known(state, who):
        return {"data": {"repository": None, "board": None}}
    repository = {"train": {"nodes": [
        {"number": int(number), "isDraft": pr["isDraft"], "body": pr["body"]} for number, pr in state["prs"].items()
        if pr["headRefName"] == who["train"]]}}
    for alias, number in re.findall(r"(d[0-9]+): pullRequest\(number: ([0-9]+)\)", query):
        issues = state.get("closing", {}).get(number)
        repository[alias] = None if issues is None else {"closingIssuesReferences": {
            "totalCount": len(issues), "nodes": [issue_node(state, n) for n in issues[:2]]}}
    return {"data": {"repository": repository, "board": board_for(state, who)}}


def pages(state, query):
    found = {}
    for alias, _id, cursor in re.findall(r'(i[0-9]+): node\(id: "([^"]+)"\) \{ \.\.\. on Issue \{ comments\(last: 100, '
                                         r'before: "([0-9]+)"\)', query):
        repo, number = _id[len("ISSUE_"):].rsplit("_", 1)
        issue = state["issues"][number] if repo == state["slug"] else state["foreignIssues"]["%s#%s" % (repo, number)]
        found[alias] = {"comments": page(issue["comments"], int(cursor))}
    return {"data": found}


def trread(state, who, query):
    number = re.search(r"pr: pullRequest\(number: ([0-9]+)\)", query).group(1)
    pr = state["prs"].get(number) if known(state, who) else None
    shown = None if pr is None else {key: pr[key] for key in ("body", "headRefName", "headRefOid")}
    return {"data": {"repository": {"pr": shown}}}


def item_number(state, item):
    prefix = "ITEM_%s_" % state["slug"]
    return item[len(prefix):] if item.startswith(prefix) else None


def mutation(state, who):
    ids = derived(state)
    number = item_number(state, who.get("item", ""))
    option = who.get("option", "")
    names = {ids["option"](name): name for name in state["board"]["options"]}
    if (who.get("project"), who.get("field")) != (ids["project"], ids["field"]) or number not in state["issues"] \
            or option not in names:
        print("fake gh: a mutation named an ID this repository's read never returned: %r" % who, file=sys.stderr)
        return None
    if not state.get("ignoreStatus"):
        state["issues"][number]["status"] = names[option]
    return {"data": {"updateProjectV2ItemFieldValue": {"projectV2Item": {"id": who["item"]}}}}


def readback(state, who):
    number = item_number(state, who.get("item", ""))
    if number not in state["issues"] or who.get("field") != state["board"]["field"]:
        print("fake gh: a read-back named an item or field this repository's read never returned: %r" % who,
              file=sys.stderr)
        return None
    status = state["issues"][number].get("status")
    return {"data": {"node": {"fieldValueByName": {"name": status} if status else None}}}


def option_of(argv, flag):
    return argv[argv.index(flag) + 1]


def create(state, argv):
    if option_of(argv, "-R") != state["slug"]:
        print("fake gh: pr create named another repository", file=sys.stderr)
        return 1
    number = state.get("next_pr", 900)
    state["next_pr"] = number + 1
    with open(option_of(argv, "--body-file"), encoding="utf-8", newline="") as f:
        body = f.read()
    state["prs"][str(number)] = {"body": body, "headRefName": option_of(argv, "--head"), "headRefOid": "0" * 40,
                                 "isDraft": "--draft" in argv, "title": option_of(argv, "--title"),
                                 "base": option_of(argv, "--base")}
    print("https://github.com/%s/pull/%d" % (state["slug"], number))
    return 0


def edit(state, argv):
    with open(option_of(argv, "--body-file"), encoding="utf-8", newline="") as f:
        state["prs"][argv[2]]["body"] = f.read()
    return 0


def comment(state, argv):
    if option_of(argv, "-R") != state["slug"]:
        print("fake gh: issue comment named another repository", file=sys.stderr)
        return 1
    with open(option_of(argv, "--body-file"), encoding="utf-8", newline="") as f:
        state["issues"][argv[2]]["comments"].append(f.read())
    return 0


def answer(state, argv, kind, query):
    """(exit code, JSON reply or None) for a call that misbehaves in no way."""
    who = variables(argv)
    if kind == "create":
        return create(state, argv), None
    if kind == "edit":
        return edit(state, argv), None
    if kind == "comment":
        return comment(state, argv), None
    reply = {"batch": lambda: batch(state, who, query), "pages": lambda: pages(state, query),
             "trread": lambda: trread(state, who, query), "mutation": lambda: mutation(state, who),
             "readback": lambda: readback(state, who)}.get(kind, lambda: None)()
    return (0, reply) if reply is not None else (1, None)


def main(argv):
    log_path, state_path = os.environ["FAKE_GH_LOG"], os.environ["FAKE_GH_STATE"]
    with open(state_path, encoding="utf-8") as f:
        state = json.load(f)
    with open(log_path, "a", encoding="utf-8") as log:
        log.write(json.dumps({"argv": argv}) + "\n")
    kind, query = classify(argv)
    for item in state.get("fail", []):  # a slow start: before the call is counted, on the first call of that kind
        if item["call"] == kind and item.get("delay") and not state.get("counts", {}).get(kind):
            time.sleep(item["delay"])
    count =state.setdefault("counts", {}).get(kind, 0) + 1
    state["counts"][kind] = count
    fault = misbehave(state, kind, count)
    if fault and fault["mode"] == "sleep":
        with open(state_path, "w", encoding="utf-8") as f:  # the count survives the interrupt that ends the sleep
            json.dump(state, f)
        with open(fault["ready"], "w", encoding="utf-8") as marker:
            marker.write(str(os.getpid()))
        time.sleep(30)
    code, reply = (0, None) if fault and not fault.get("after") else answer(state, argv, kind, query)
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(state, f)
    if fault:
        return explode(fault)
    if reply is not None:
        print(json.dumps(reply))
    return code


sys.exit(main(sys.argv[1:]))
