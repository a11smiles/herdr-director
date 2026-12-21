"""One time: every closed Task on the board that reads the Done the project's own workflow wrote reads Merged.

Before the owner turned the workflow off, each Task the train merged was set Done by `github-project-automation` when its
issue closed. The periodic sweep (merged_status.py) reaches only the Tasks the journal still holds; this one pages the
whole board, one page of PAGE items a pass, and corrects at most WRITES items in a pass. Its place is kept in the journal
(`mergedBackfill`: the cursor of the page being read and a finished flag), so a restart resumes and the last page ends it
for good. It never touches a Done written by anyone else, and never a Requirement, Feature, Bug or Question."""
import subprocess
import sys
import time

from .dispatch import Refused
from .merged_status import correct, read_field, write_merged

EVERY = 120   # seconds between passes
PAGE = 50     # board items read in a pass
WRITES = 10   # corrections attempted in a pass
ITEMS = """query($project:ID!,$field:String!,$cursor:String){node(id:$project){... on ProjectV2{
  items(first:%d,after:$cursor){totalCount pageInfo{hasNextPage endCursor} nodes{id isArchived
    content{__typename ... on Issue{number state repository{nameWithOwner} issueType{name}
      closedByPullRequestsReferences(first:5,includeClosedPrs:true){nodes{merged}}}}
    status:fieldValueByName(name:$field){... on ProjectV2ItemFieldSingleSelectValue{name creator{login}}}}}}}}""" % PAGE


def read_page(binding, project, cursor):
    from .tracker import query
    args = ["api", "graphql", "-f", "query=" + ITEMS, "-f", "project=" + project,
            "-f", "field=" + binding["project"]["tracker"]["statusField"]]
    if cursor:
        args += ["-f", "cursor=" + cursor]
    return query(args)["data"]["node"]["items"]


def read_project(binding):
    from .tracker import query
    tracker = binding["project"]["tracker"]
    return query(["project", "view", str(tracker["number"]), "--owner", tracker["owner"], "--format", "json"])["id"]


def eligible(binding, row):
    """(issue number, row for merged_status.correct) of a closed Task with a merged closing pull request, or None."""
    issue = row.get("content") or {}
    if (row.get("isArchived") or issue.get("__typename") != "Issue" or issue.get("state") != "CLOSED"
            or (issue.get("issueType") or {}).get("name") != "Task"
            or str((issue.get("repository") or {}).get("nameWithOwner")).casefold() != binding["slug"].casefold()
            or not any(pr.get("merged") is True for pr in (issue.get("closedByPullRequestsReferences") or {}).get("nodes") or [])):
        return None
    value = row.get("status") or {}
    return issue["number"], (row["id"], None, binding["project"]["tracker"]["number"], value.get("name"),
                             (value.get("creator") or {}).get("login"))


def sweep(channel, memory, *, clock=time.time, out=None, page=read_page, project=read_project, write=write_merged,
          fields=read_field, binding=None):
    """One pass. Returns the issues written Merged. Nothing once the backfill is finished."""
    if not channel.enabled():
        return []
    now = clock()
    if now < memory.get("due", 0):
        return []
    memory["due"] = now + EVERY
    tip, state = channel.store.read()
    place = (state or {}).get("mergedBackfill") or {}
    if not state or place.get("finished"):
        return []
    say = out or (lambda text: print(text, file=sys.stderr, flush=True))
    if binding is None:
        from .config import project_binding
        binding = project_binding(channel.cfg["worktree"])
    if not (binding.get("project") or {}).get("tracker") or not ((binding.get("project") or {}).get("train") or {}).get("mergedStatus"):
        return []  # a project with no tracker board or no train has nothing to backfill
    tracker = binding["project"]["tracker"]
    if "id" not in memory:
        memory["id"] = project(binding)
    items = page(binding, memory["id"], place.get("cursor"))
    written, attempts, left = [], 0, False
    for row in items["nodes"]:
        found = eligible(binding, row)
        if not found:
            continue
        number, item = found
        if item[3] != tracker["doneStatus"] or item[4] != "github-project-automation":
            continue
        if attempts == WRITES:
            left = True  # this page is read again, from the same cursor, once these are written
            break
        attempts += 1
        item = (item[0], memory["id"], *item[2:])
        if correct(number, item, binding, memory, say, write, fields):
            written.append(number)
    if left:
        return written
    info = items["pageInfo"]
    if info["hasNextPage"] is True and info.get("endCursor"):
        new = dict(cursor=info["endCursor"])
    elif info["hasNextPage"] is False:
        new = dict(finished=True)
        say("Board backfill of Merged statuses finished")
    else:
        raise Refused("the board's page cursor is incomplete")
    state["mergedBackfill"] = new
    from .journal import Conflict
    try:
        channel.store.append(tip, state)
    except Conflict:
        memory["due"] = 0  # the journal moved: this page is read again at once (its writes are already made)
    return written
