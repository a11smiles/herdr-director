"""Read immutable proof of an individual PR landing on the configured default branch."""
from .delivery import SHA
from .dispatch import Refused, check_epoch
from .journal import Conflict
from .tracker import ITEMS, project_items, query
from .admission import claimed_files,release_claims
import hashlib
import json
import subprocess


MERGE = """query($owner:String!,$repo:String!,$pr:Int!,$cursor:String) {
  repository(owner:$owner,name:$repo) {
    nameWithOwner defaultBranchRef {name target {oid}}
    pullRequest(number:$pr) {
      number state merged baseRefName headRefOid mergeCommit {oid}
      closingIssuesReferences(first:100,after:$cursor) {
        totalCount pageInfo {hasNextPage endCursor}
        nodes {id number issueType {name} repository {nameWithOwner}}
      }
    }
  }
}"""


def ancestor(slug, commit, tip, read):
    result = read(["api",f"repos/{slug}/compare/{commit}...{tip}?per_page=1",
                   "--jq","{status,base:.base_commit.sha,common:.merge_base_commit.sha}"])
    if result["base"] != commit or result["status"] not in {"ahead","behind","identical","diverged"}:
        raise Refused("invalid comparison for the requested commit")
    return result["status"] in {"ahead","identical"} and result["common"] == commit


def inspect_manual_merge(binding, number, expected_head, *, read=query):
    if type(number) is not int or number < 1 or not isinstance(expected_head,str) or not SHA.fullmatch(expected_head):
        raise Refused("expected an individual PR number and full commit")
    slug = binding["slug"]
    owner, repo = slug.split("/")
    args = ["api","graphql","-f","query="+MERGE,"-f","owner="+owner,"-f","repo="+repo,"-F","pr="+str(number)]
    seen, cursors, tasks = set(),set(),[]
    first, count, cursor = None,None,None
    while True:
        result = read(args+(["-f","cursor="+cursor] if cursor else []))
        if result.get("errors"):
            raise Refused("incomplete closing issue inventory")
        repository = result["data"]["repository"]
        branch,pr = repository["defaultBranchRef"],repository["pullRequest"]
        if (repository["nameWithOwner"].casefold() != slug.casefold() or branch["name"] != binding["branch"]
                or pr["baseRefName"] != binding["branch"] or pr["number"] != number or pr["headRefOid"] != expected_head):
            raise Refused("default branch, repository or expected PR head differs")
        if not pr["merged"] or not pr["mergeCommit"]:
            raise Refused("GitHub has not recorded a PR merge")
        identity = (branch["target"]["oid"],pr["mergeCommit"]["oid"])
        if not all(SHA.fullmatch(value) for value in identity) or (first and identity != first):
            raise Refused("merge changed while reading the closing issues")
        first = identity
        page = pr["closingIssuesReferences"]
        if count is None:
            count = page["totalCount"]
        if type(count) is not int or count != page["totalCount"]:
            raise Refused("closing issue inventory changed")
        for row in page["nodes"]:
            if not row["id"] or row["id"] in seen:
                raise Refused("duplicate or missing closing issue")
            seen.add(row["id"])
            if row["repository"]["nameWithOwner"].casefold() == slug.casefold() and (row["issueType"] or {}).get("name") == "Task":
                tasks.append(dict(issue=row["number"],node=row["id"]))
        info = page["pageInfo"]
        if info["hasNextPage"] is False:
            break
        cursor = info["endCursor"]
        if info["hasNextPage"] is not True or not cursor or cursor in cursors:
            raise Refused("incomplete closing issue pagination")
        cursors.add(cursor)
    if len(seen) != count:
        raise Refused("closing issue count differs")
    tip,merged = first
    for commit in dict.fromkeys((expected_head,merged)):
        if not ancestor(slug,commit,tip,read):
            raise Refused("default branch ancestry not established for "+commit)
    return dict(repository=slug,pr=number,head=expected_head,merge=merged,branch=binding["branch"],tip=tip,tasks=tasks)


def import_landed_task(store, machine, binding, issue, number, head, *, read=query):
    revision,state = store.read()
    if (not state or (state.get("owner") or {}).get("machine") != machine
            or state["project"] != binding["slug"]):
        raise Refused("manual merge import requires the registered project owner")
    check_epoch(state,state["epoch"])
    proof = inspect_manual_merge(binding,number,head,read=read)
    linked = [row for row in proof["tasks"] if row["issue"] == issue]
    if len(linked) != 1:
        raise Refused("PR does not close this project's Task")
    project,_,items,_ = project_items(binding,ITEMS,read)
    matches = [row for row in items if row["content"]["id"] == linked[0]["node"]]
    config = binding["project"]
    terminal = {config["tracker"]["doneStatus"],config["train"]["mergedStatus"]}
    if len(matches) != 1 or (matches[0]["status"] or {}).get("name") not in terminal:
        raise Refused("Task needs confirmed Merged or Done tracker status")
    key = str(issue)
    record = dict(pr=number,head=head,merge=proof["merge"],branch=proof["branch"],node=linked[0]["node"],
                  project=project,item=matches[0]["id"])
    epoch = state["epoch"]
    # The hosted reads above take seconds and the journal is written every few seconds: what is written is decided
    # on the journal as it stands now, and a revision taken in between is tried again.
    for _ in range(8):
        revision,state = store.read()
        if (not state or (state.get("owner") or {}).get("machine") != machine or state["project"] != binding["slug"]
                or state["epoch"] != epoch):
            raise Refused("manual merge import requires the registered project owner")
        receipts = state.setdefault("landedTasks",{})
        if key in receipts:
            if receipts[key]["record"] != record:
                raise Refused("existing landed task evidence differs")
            return receipts[key]
        task = state.get("tasks",{}).get(key,{})
        action = state["actions"].get(task.get("artifact"),{})
        pending = any(entry["issue"] == issue and entry["status"] != "settled" for entry in state["actions"].values())
        if pending or task.get("active") or (task.get("artifact") and action.get("head") != head):
            raise Refused("active worker or different delivered head needs reconciliation")
        files = claimed_files(task)
        if files:
            if action.get("head") != head:
                raise Refused("cannot release claims without a matching delivered head")
            evidence = hashlib.sha256(json.dumps(record,sort_keys=True).encode()).hexdigest()
            release_claims(task,files,"merged",evidence)
        receipts[key] = dict(record=record,tip=proof["tip"],status=matches[0]["status"]["name"])
        try:
            store.append(revision,state)
        except Conflict:
            continue
        try:
            from .blocker_links import release_task
            release_task(binding,issue,read=read)   # the issues it blocked stop waiting on it; the repair sweep retries a failure
        except (Refused,KeyError,TypeError,ValueError,OSError,subprocess.SubprocessError):
            pass
        return receipts[key]
    raise Conflict("landed task import needs journal reconciliation")
