"""Resolve the Ready board inventory to ordered, exact-head train candidates."""
from datetime import datetime
import re
import sys

from .delivery import SHA
from .dispatch import Refused
from .tracker import query, status_queue


PULLS = """closedByPullRequestsReferences(first:20,includeClosedPrs:false,after:$prCursor) {
  totalCount pageInfo {hasNextPage endCursor} nodes {
    id number repository {nameWithOwner} state isDraft baseRefName headRefOid createdAt
    commits(last:1){nodes{commit{oid committedDate}}}
  }
}"""
COMMENTS = """comments(last:20,before:$commentCursor) {
  pageInfo {hasPreviousPage startCursor} nodes {id body}
}"""
ISSUES = """query($ids:[ID!]!,$prCursor:String,$commentCursor:String){
  nodes(ids:$ids){... on Issue{id number repository{nameWithOwner} issueType{name} """ + PULLS + COMMENTS + "}}}"
MORE_PRS = "query($id:ID!,$prCursor:String!){node(id:$id){... on Issue{id " + PULLS + "}}}"
MORE_COMMENTS = "query($id:ID!,$commentCursor:String!){node(id:$id){... on Issue{id " + COMMENTS + "}}}"
VERDICT = re.compile(r"<!-- review-verdict head=([0-9a-f]{40}) verdict=(.+?) at=\S+ -->")
READY_LINE = re.compile(r"Ready at ([0-9a-f]{40})")


def graphql(read,document,*variables):
    args = ["api","graphql","-f","query="+document]
    for value in variables:
        args.extend(["-f",value])
    result = read(args)
    if result.get("errors"):
        raise Refused("incomplete train candidate inventory")
    return result["data"]


def pages(issue,connection,read,*,backwards=False):
    page = issue[connection]
    count = page.get("totalCount")
    seen,cursors = set(),set()
    while True:
        rows = page["nodes"]
        ids = [row["id"] for row in rows]
        if any(not key or key in seen for key in ids) or len(ids) != len(set(ids)):
            raise Refused("duplicate or missing train candidate evidence")
        seen.update(ids)
        if not backwards and (type(count) is not int or page["totalCount"] != count):
            raise Refused("closing PR inventory changed")
        yield reversed(rows) if backwards else rows
        info = page["pageInfo"]
        more = info["hasPreviousPage" if backwards else "hasNextPage"]
        if more is False:
            if not backwards and len(seen) != count:
                raise Refused("incomplete closing PR count")
            return
        cursor = info["startCursor" if backwards else "endCursor"]
        if more is not True or not cursor or cursor in cursors:
            raise Refused("incomplete candidate pagination")
        cursors.add(cursor)
        document,variable = (MORE_COMMENTS,"commentCursor") if backwards else (MORE_PRS,"prCursor")
        node = graphql(read,document,"id="+issue["id"],variable+"="+cursor)["node"]
        if node["id"] != issue["id"]:
            raise Refused("candidate pagination changed the Task")
        page = node[connection]


def latest_verdict(issue,ready,read):
    for rows in pages(issue,"comments",read,backwards=True):
        for row in rows:
            lines = row["body"].splitlines()
            # The machine verdict is authoritative when its human-readable line is also present.
            markers = [match for line in lines if (match := VERDICT.fullmatch(line))]
            if markers:
                return markers[-1][1] if markers[-1][2] == ready else False
            for line in reversed(lines):
                match = READY_LINE.fullmatch(line)
                if match:
                    return match[1]
    return None


def legacy_ready(pr,updated):
    commits = (pr.get("commits") or {}).get("nodes",[])
    if not updated or len(commits)!=1 or commits[0]["commit"]["oid"]!=pr["headRefOid"]:
        return False
    def instant(value):
        stamp = datetime.fromisoformat(value.replace("Z","+00:00"))
        if stamp.tzinfo is None:
            raise ValueError("missing offset")
        return stamp
    try:
        return instant(commits[0]["commit"].get("committedDate")) < instant(updated)
    except (TypeError,ValueError,AttributeError):
        return False


def open_comments(binding,pr,*,read=query):
    """How many review comments on this pull request nobody resolved."""
    from .review_threads import read_threads
    return len(read_threads(binding,pr,read=read)["threads"])


def train_inventory(binding,ready,*,read=query,comments=open_comments):
    board = status_queue(binding,ready,read=read)
    items = board["items"]
    prs,excluded,commented = {},[],{}
    for offset in range(0,len(items),40):
        batch = items[offset:offset+40]
        nodes = graphql(read,ISSUES,*("ids[]="+item["node"] for item in batch))["nodes"]
        if len(nodes) != len(batch):
            raise Refused("incomplete batch of Ready items")
        for item,node in zip(batch,nodes):
            issue = item["issue"]
            if (not node or node["id"] != item["node"] or node["number"] != issue
                    or node["repository"]["nameWithOwner"].casefold() != binding["slug"].casefold()):
                raise Refused("Ready item identity changed")
            if (node["issueType"] or {}).get("name") != "Task":
                excluded.append(dict(issue=issue,reason="not-task"))
                continue
            head = latest_verdict(node,ready,read)
            found = False
            for rows in pages(node,"closedByPullRequestsReferences",read):
                for pr in rows:
                    if (pr["repository"]["nameWithOwner"].casefold() != binding["slug"].casefold()
                            or pr["baseRefName"] != binding["branch"] or pr["state"] != "OPEN" or pr["isDraft"] is not False):
                        continue
                    found = True
                    number = pr["number"]
                    if type(number) is not int or number < 1 or not SHA.fullmatch(pr["headRefOid"]):
                        raise Refused("invalid PR identity in Ready inventory")
                    inferred = head is None and legacy_ready(pr,item.get("statusUpdatedAt"))
                    if head != pr["headRefOid"] and not inferred:
                        excluded.append(dict(issue=issue,pr=number,head=pr["headRefOid"],reason="head-moved" if head else "missing-ready-head"))
                        continue
                    if number not in prs and number not in commented:
                        try:
                            commented[number] = comments(binding,number,read=read)
                        except Refused as error:
                            # Its comments could not be read: it stays out of this train, and the inventory goes on.
                            commented[number] = None
                            print(f"Task #{issue}: PR #{number} is held out of the train: its review comments could "
                                  f"not be read ({error})",file=sys.stderr,flush=True)
                    if number in commented and commented[number] is None:
                        excluded.append(dict(issue=issue,pr=number,head=pr["headRefOid"],reason="review-comments-unreadable"))
                        continue
                    if commented.get(number):
                        # A pull request is not ready while a review comment on it is unresolved: it joins no train,
                        # and a train that carries it no longer matches the inventory and is rebuilt without it.
                        excluded.append(dict(issue=issue,pr=number,head=pr["headRefOid"],reason="unresolved-review-comments",
                                             comments=commented[number]))
                        continue
                    value = dict(pr=number,head=pr["headRefOid"],created=pr["createdAt"])
                    saved = prs.setdefault(number,dict(**value,issues=[]))
                    if any(saved[k] != v for k,v in value.items()):
                        raise Refused("Ready tasks disagree about the PR")
                    saved["issues"].append(issue)
                    if inferred:
                        saved.setdefault("inferredIssues",[]).append(issue)
            if not found:
                excluded.append(dict(issue=issue,reason="no-open-nondraft-pr-against-default"))
    def order(row):
        created = row["created"]
        # GitHub returns UTC timestamps ending in Z. macOS system Python needs the offset.
        if created.endswith("Z"):
            created = created[:-1] + "+00:00"
        return datetime.fromisoformat(created), row["pr"]

    ordered = sorted(prs.values(),key=order)
    return dict(board,candidates=ordered,excluded=excluded)
