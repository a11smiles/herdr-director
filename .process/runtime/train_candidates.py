"""Resolve the Ready board inventory to ordered, exact-head train candidates."""
from datetime import datetime
import os
import re
import subprocess
import sys
import tempfile
import time

from . import check_budget
from .delivery import SHA
from .dispatch import Refused
from .tracker import query, status_queue
from .launch_argv import argv_for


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
    found=read_threads(binding,pr,read=read)
    # A comment of a closed draft train carried to the pull request as a general comment is a finding of it until answered.
    return len(found["threads"])+found.get("carried",0)


OWED_SAID = {}


def security_owed(binding,rows,*,run=None,checkout=None,read=query):
    """{pull request: reason} for each candidate whose block does not validate on the default branch's head: its risk
    level needs a security review (a pass stands for its head whatever the default branch is when the train's principal
    review covers the PR, and only on the base it was made on otherwise), or the block is out of compliance in any other way the validator words (no block, a field that says unknown, lines nobody is named for). A train merges nothing out
    of compliance, and its hosted validation would refuse it. The security review is named first when it is owed. A
    validator that cannot be read finds nothing wrong."""
    import subprocess
    from pathlib import Path
    from .metadata_assessment import SECURITY_OWED
    found = {}
    from . import train_measure
    keys = train_measure.fingerprints(binding,[number for number,_ in rows],read) if (train_measure.MEASURED_DIR and rows) else {}
    stale = []
    for number,head in rows:
        held,answer = train_measure.remembered(number,keys.get(number)) if keys.get(number) else (False,None)
        if held:
            if answer:
                found[number] = answer
        else:
            stale.append((number,head))
    if not stale:
        return found
    try:
        from .pull_review import review_checkout
        tool = Path(__file__).resolve().parents[1]/"scripts/pr-metadata"
        began = time.monotonic()
        with (checkout or review_checkout)(binding) as source:
            train_measure.PHASES["clone"] = train_measure.PHASES.get("clone",0)+time.monotonic()-began
            root = source["root"]
            # Every validator of this build shares what is the same for all of them: the answers about the default
            # branch and the signed state (one folder of its own, removed after), and the notes (fetched once).
            with tempfile.TemporaryDirectory(prefix="process-reads-") as shared:
                env = dict(os.environ,PROCESS_PROJECT_ROOT=root,PROCESS_GH_READ_CACHE=shared,PROCESS_BROKER_BUILD="1")
                if run is None and train_measure.prefetch_notes(root):
                    env["PROCESS_NOTES_PREFETCHED"] = "1"
                def validate(number,head):
                    if check_budget.expired(5):
                        return number,check_budget.PENDING%"metadata",False
                    try:
                        reply = (run or subprocess.run)([*argv_for(tool),str(number),"--notes-only","--expected-head",head,"--validate"],cwd=root,
                                                        env=env,stdin=subprocess.DEVNULL,
                                                        capture_output=True,text=True,timeout=check_budget.limit(180))
                    except subprocess.TimeoutExpired:
                        if check_budget.remaining() is None:
                            raise
                        return number,check_budget.PENDING%"metadata",False
                    lines = [row[2:] for row in (reply.stdout or "").splitlines() if row.startswith("- ")]
                    line = next((row for row in lines if SECURITY_OWED in row),lines[0] if lines else None)
                    # Only a decided answer is kept: 0 (valid) or 1 (invalid) with its report.
                    decided = reply.returncode in (0,1)
                    return number,(line if reply.returncode==1 and line else None),decided
                # Each member's validation is its own read of the hosted state: they run side by side (the gateway still
                # spaces the requests), so a train of N members costs about the slowest few, not their sum.
                from concurrent.futures import ThreadPoolExecutor
                from concurrent.futures import as_completed
                with train_measure.timed("metadata"), ThreadPoolExecutor(max_workers=VALIDATORS) as pool:
                    # Submitted in the order given (members first); each answer is kept the moment it arrives, so a
                    # worker that is killed leaves every finished measurement to its successor.
                    for done in as_completed([pool.submit(_quiet,validate,*row) for row in stale]):
                        result = done.result()
                        if result:
                            if result[1]:
                                found[result[0]] = result[1]
                            if result[2]:
                                train_measure.remember(result[0],keys.get(result[0]),result[1])
    except (Refused,OSError,KeyError,TypeError,ValueError,subprocess.SubprocessError):
        pass
    return found


VALIDATORS = 6


def _quiet(validate,number,head):
    """One member's validation; a validator that cannot be read finds nothing wrong with that member."""
    try:
        return validate(number,head)
    except (Refused,OSError,KeyError,TypeError,ValueError,subprocess.SubprocessError):
        return None


def train_inventory(binding,ready,*,read=query,comments=open_comments,metadata=security_owed,hosted=None,on_trains=None):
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
                    if number not in prs and number not in commented and check_budget.expired(5):
                        excluded.append(dict(issue=issue,pr=number,head=pr["headRefOid"],detail=check_budget.PENDING%"inventory",
                                             reason="metadata-out-of-compliance"))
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
    # A pull request that owes a review comment of a draft train joins no train until it is resolved: the train that
    # carries it no longer matches the inventory and is rebuilt without it, so the others are not held for it.
    held = {}
    try:
        if on_trains is None:
            from .train_threads import owed_on_trains as on_trains
        from . import train_measure
        with train_measure.timed("threads"):
            held = on_trains(binding,set(prs),read=read) if prs else {}
    except (Refused,OSError,KeyError,TypeError,ValueError,subprocess.SubprocessError) as error:
        print(f"Draft train review comments not read for the inventory: {error}",file=sys.stderr,flush=True)
    for number,rows in sorted(held.items()):
        row = prs.pop(number,None)
        if row is None:
            continue
        excluded.extend(dict(issue=issue,pr=number,head=row["head"],reason="unresolved-review-comments",comments=len(rows),
                             train=sorted({item["train"]["pr"] for item in rows})) for issue in row["issues"])
        if OWED_SAID.get(("threads",number))!=(row["head"],len(rows)):
            OWED_SAID[("threads",number)] = (row["head"],len(rows))
            print(f"PR #{number} is held out of the train at {row['head'][:12]}: {len(rows)} review comment"
                  f"{'' if len(rows)==1 else 's'} on draft train #{rows[0]['train']['pr']} are its Task's to answer; the "
                  "train is assembled again without it",file=sys.stderr,flush=True)

    def order(row):
        created = row["created"]
        # GitHub returns UTC timestamps ending in Z. macOS system Python needs the offset.
        if created.endswith("Z"):
            created = created[:-1] + "+00:00"
        return datetime.fromisoformat(created), row["pr"]

    # A pull request whose level needs a security review on this base, and has none, joins no train: a train that
    # carries it no longer matches the inventory and is assembled again without it.
    from . import train_measure
    # Members of this slot's draft train are measured before the other Ready candidates, so a build cut short has
    # measured (and kept) the ones its train needs first.
    ranked = sorted(prs.values(),key=lambda row:row["pr"] not in train_measure.FIRST)
    owed = metadata(binding,[(row["pr"],row["head"]) for row in ranked]) if prs else {}
    for number,reason in sorted(owed.items()):
        row = prs.pop(number,None)
        if row is None:
            continue
        from .metadata_assessment import SECURITY_OWED
        owes = SECURITY_OWED in reason
        excluded.extend(dict(issue=issue,pr=number,head=row["head"],detail=reason,
                             reason="security-review-owed" if owes else "metadata-out-of-compliance")
                        for issue in row["issues"])
        if OWED_SAID.get(number)!=(row["head"],reason):
            OWED_SAID[number] = (row["head"],reason)
            print(f"PR #{number} is held out of the train at {row['head'][:12]}: {reason}; "
                  +("its security review is owed on this head" if owes else
                    "its metadata is out of compliance. The process fills the block from the journal, and what it "
                    "cannot compute goes back to the stage that owns the field"),file=sys.stderr,flush=True)
    # An adopted pull request whose security review the hosted validator on the default branch cannot find would
    # fail the hosted validation of every train that carries it: it stays Ready and joins none until that copy is
    # the kit's (hosted_validator).
    try:
        from .hosted_validator import unverifiable
        blind = (hosted or unverifiable)(binding,list(prs.values())) if prs else {}
    except (Refused,OSError,KeyError,TypeError,ValueError,subprocess.SubprocessError):
        blind = {}
    for number,reason in sorted(blind.items()):
        row = prs.pop(number,None)
        if row is not None:
            excluded.extend(dict(issue=issue,pr=number,head=row["head"],reason="hosted-validator-cannot-verify",detail=reason)
                            for issue in row["issues"])
    ordered = sorted(prs.values(),key=order)
    return dict(board,candidates=ordered,excluded=excluded)
