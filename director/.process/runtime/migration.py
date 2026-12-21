"""Determine conservative starting budgets from known history before dispatch is enabled."""

from .dispatch import STAGES, Refused, Unreadable
from .config import registered_program
import hashlib
import json
from pathlib import Path,PurePosixPath
import subprocess
import sys
import tempfile
from .delivery import SHA
from .tracker import query
from .authority import canonical
from .pull_review import inspect_pull, review_checkout, task_evidence
from .train_source import git as source_git


def existing_delivery(binding, issue, pr, *, read=query):
    head = pr["head"]
    task = task_evidence(binding, issue, pr["pr"], head, read=read)
    pull = inspect_pull(binding, pr["pr"], head, read=read)
    if pull["state"] != "OPEN" or pull["base"] != binding["branch"] or pull["draft"] != pr["draft"]:
        raise Refused("existing PR changed during delivery inspection")
    missing, earlier = [], []
    for criterion in task["criteria"]:
        number = criterion["number"]
        record = task["qaRecords"].get(str(number))
        if not isinstance(record, dict) or not criterion["ticked"]:
            missing.append(number)
        elif not str(record.get("evidence", "")).startswith(head + " "):
            earlier.append(number)
    return dict(pr=pr["pr"],head=head,base=task["base"],criteria=len(task["criteria"]),qaSnapshot=hashlib.sha256(canonical(task)).hexdigest(),
                criterionProblems=task["criterionProblems"],
                missingQa=missing,qaWithoutExactHead=earlier,reviewedHead=pull["reviewedHead"],
                draft=pull["draft"],mergeable=pull["mergeable"],checkRollup=pull["checkRollup"],
                pendingChecks=pull["pendingChecks"],unresolved=pull["unresolved"])


def existing_plan_gate(binding, issue, pr, *, review=False):
    records = pr["planRecords"]
    if not records:
        return dict(approved=False, scope=False, conforms=False, reason="no-record")
    if len(records) != 1:
        return dict(approved=False, scope=False, conforms=False, reason="no-unique-record")
    record = records[0]
    approval = record["storedApproval"]
    if not approval:
        return dict(approved=False, scope=False, conforms=False, reason="latest-version-lacks-approval")
    with review_checkout(binding) as trusted, tempfile.TemporaryDirectory() as scratch:
        root = Path(trusted["root"])
        program = registered_program(trusted, "planRecord")
        if source_git(root,"rev-parse","HEAD") != pr["delivery"]["base"]:
            raise Refused("PR base moved during native gate verification")
        source_git(root,"fetch","--no-tags","origin",f'refs/pull/{pr["pr"]}/head')
        if source_git(root,"rev-parse","FETCH_HEAD^{commit}") != pr["head"]:
            raise Refused("PR head moved during native gate verification")
        source_git(root,"check-ref-format","--branch",pr["branch"])
        tree = Path(scratch)/"task"
        source_git(root,"worktree","add","-b",pr["branch"],tree,pr["head"])
        request = dict(operation="verify-existing",root=str(root),tree=str(tree),program=str(program),issue=issue,
                       record=record["path"],sha256=record["sha256"],review=review)
        result = subprocess.run([sys.executable,"-I","-B",Path(__file__).with_name("native_plan_record.py")],
                                input=json.dumps(request),text=True,capture_output=True,timeout=300)
        if result.returncode:
            raise Refused("existing native gate could not be verified on the pinned PR")
        return json.loads(result.stdout)


def pull_files(binding, number, *, read=None):
    """The paths an open PR changes. This is the correction scope of a PR opened before plan records existed."""
    from .tracker import query
    read = read or query
    names, page = [], 1
    while True:
        rows = read(["api",f'repos/{binding["slug"]}/pulls/{number}/files?per_page=100&page={page}'])
        if not isinstance(rows,list) or not all(isinstance(row.get("filename"),str) for row in rows):
            raise Refused("PR file list unavailable")
        names += [row["filename"] for row in rows]
        if len(rows) < 100:
            return sorted(set(names))
        page += 1


def correction_scope(files):
    """The paths a correction of a PR without a plan may change: its files and the packages they belong to."""
    roots=set()
    for name in files:
        parts=PurePosixPath(name).parts
        roots.add(name if len(parts)==1 else str(PurePosixPath(*parts[:2 if len(parts)>2 else 1])))
    return sorted(set(files)|roots)


def legacy_plan(record,issue,branch):
    if (record.get("schema")!=1 or record.get("issue")!=issue or record.get("branch")!=branch
            or not isinstance(record.get("versions"),list)):
        raise Refused("legacy plan record differs from its Task or PR branch")
    versions=record["versions"]
    reviews=[]
    for index,version in enumerate(versions,1):
        if (version.get("version")!=index or not isinstance(version.get("text"),str)
                or hashlib.sha256(version["text"].encode()).hexdigest()!=version.get("sha256")
                or not isinstance(version.get("reviews"),list)):
            raise Refused("legacy plan content differs from its stored version")
        reviews.extend(version["reviews"])
    approved=record.get("approved")
    if approved:
        number=approved.get("version")
        if (type(number)!=int or not 1<=number<=len(versions) or versions[number-1]["sha256"]!=approved.get("sha256")
                or not any(r.get("result")=="approved" and all(r.get(k)==approved.get(k) for k in ("reviewer","at","reviewerVersion"))
                           for r in versions[number-1]["reviews"])):
            raise Refused("legacy approval does not match a recorded review")
    conformance=record.get("conformance",[])
    if not isinstance(conformance,list) or not all(isinstance(r,dict) and r.get("result") for r in reviews+conformance):
        raise Refused("legacy review history is incomplete")
    counts=dict(plan=len(reviews),conformance=len(conformance))
    initial=versions[0]["sha256"] if versions else None
    candidates=[]
    latest=None
    for version in versions:
        for review in version["reviews"]:
            if review["result"] not in {"approved","rejected"}:
                continue
            candidate=version["sha256"]
            if candidate not in candidates:
                candidates.append(candidate)
            latest=dict(candidate=candidate,version=version["version"],result=review["result"],feedback=review.get("text") or "")
    history=dict(initial=initial,completed=candidates,changedRevisions=len(set(candidates)-{initial}),
                 turns=counts["plan"],latest=latest)
    result=dict(minimumSpent=counts,exhausted=[stage for stage,n in counts.items() if n>=5],latestVersion=len(versions),
                planHistory=history,storedApproval=dict(version=approved["version"],sha256=approved["sha256"]) if approved else None)
    if approved and approved["version"]!=len(versions):
        scope={key:record.get(key) for key in ("issue","branch","criteria","versions","approved")}
        result["scopeRecovery"]=dict(approved=result["storedApproval"],latestVersion=len(versions),
                                     latest=versions[-1]["sha256"],result=latest["result"] if latest else None,
                                     criteria=[row["text"] for row in (record.get("criteria") or [])],
                                     history=hashlib.sha256(canonical(scope)).hexdigest())
    return result


def inspect_plan_records(binding,pr,issue):
    roots=binding["project"].get("legacyPlanDirectories",[".process-records/plans"])
    if not roots:
        return []
    if not isinstance(roots,list) or not all(isinstance(p,str) and p and not p.startswith(("/","-",":"))
            and str(PurePosixPath(p))==p and not {"..","."}.intersection(PurePosixPath(p).parts) for p in roots):
        raise Refused("legacy plan locations must name repository-relative directories")
    root=Path(binding["root"])
    head=pr["head"]
    with tempfile.TemporaryDirectory() as tmp:
        def git(*args):
            return subprocess.check_output(["git","--no-replace-objects","--literal-pathspecs","-c","core.hooksPath=/dev/null",
                                           "-C",root,*args],stdin=subprocess.DEVNULL,stderr=subprocess.PIPE,timeout=180)
        try:
            git("cat-file","-e",head+"^{commit}")
        except subprocess.CalledProcessError:
            remote=git("remote","get-url","origin").decode().strip()
            root=Path(tmp)
            git("init","-q","--bare","--template=")
            ref=f"refs/pull/{pr['pr']}/head" if pr.get("pr") else "refs/heads/"+binding["branch"]
            git("fetch","--no-tags","--depth=1","--",remote,ref)
            if git("rev-parse","FETCH_HEAD^{commit}").decode().strip()!=head:
                raise Refused("PR head advanced during migration")
        listing=git("ls-tree","-r","-z",head,"--",*roots)
        records=[]
        for raw in listing.split(b"\0"):
            if not raw:
                continue
            spec,name=raw.decode().split("\t",1)
            path=PurePosixPath(name)
            if str(path.parent) not in roots or not path.name.startswith(f"issue-{issue}-") or path.suffix!=".json":
                continue
            mode,kind,oid=spec.split()
            if mode not in {"100644","100755"} or kind!="blob":
                raise Refused("legacy plan evidence must be a committed regular file")
            data=git("cat-file","blob",oid)
            record=json.loads(data)
            branch=pr.get("branch") or record.get("branch")
            if not isinstance(branch,str) or not branch.strip():
                raise Refused("legacy plan record has no Task branch")
            records.append(dict(path=name,blob=oid,sha256=hashlib.sha256(data).hexdigest(),
                                **legacy_plan(record,issue,branch)))
        return records


PULLS = """query($owner:String!,$repo:String!,$issue:Int!,$cursor:String){
  repository(owner:$owner,name:$repo){nameWithOwner defaultBranchRef{name}
    issue(number:$issue){id number state issueType{name}
      closedByPullRequestsReferences(first:100,after:$cursor,includeClosedPrs:true){totalCount
        pageInfo{hasNextPage endCursor} nodes{number state createdAt isDraft headRefOid headRefName baseRefName
        headRepository{nameWithOwner} baseRepository{nameWithOwner} mergeCommit{oid}}}}}}"""


def linked_pull_inventory(binding,issue,*,read=query):
    """Read every linked closing PR without running a delivery or plan review."""
    if type(issue)!=int or issue<1:
        raise Refused("migration requires a positive Task number")
    slug=binding["slug"]
    owner,repo=slug.split("/")
    args=["api","graphql","-f","query="+PULLS,"-f","owner="+owner,"-f","repo="+repo,"-F","issue="+str(issue)]
    pulls={}
    cursors=set()
    identity=cursor=None
    while True:
        result=read(args+(["-f","cursor="+cursor] if cursor else []))
        if not isinstance(result,dict):
            raise Unreadable("GitHub returned an unusable Task inventory")
        repository=(result.get("data") or {}).get("repository") or {}
        task=repository.get("issue") or {}
        if (result.get("errors") or repository.get("nameWithOwner","").casefold()!=slug.casefold()
                or (repository.get("defaultBranchRef") or {}).get("name")!=binding["branch"]
                or task.get("number")!=issue or (task.get("issueType") or {}).get("name")!="Task" or not task.get("id")):
            if not result.get("errors") and (not repository.get("nameWithOwner") or not task):
                raise Unreadable("migration could not read the registered Task")
            raise Refused("migration could not confirm the registered Task")
        # The host can answer with a field missing or null while a PR is changing: that is an incomplete read,
        # refused and read again, never a fault of the reader.
        try:
            page=task["closedByPullRequestsReferences"]
            observed=(task["id"],task["state"],page["totalCount"])
            if (identity and observed!=identity) or type(observed[2])!=int or observed[2]<0:
                raise Refused("migration inventory changed during pagination")
            identity=observed
            for pr in page["nodes"]:
                number,head=pr["number"],pr["headRefOid"]
                if (type(number)!=int or number<1 or number in pulls or not SHA.fullmatch(head)
                        or pr["state"] not in {"OPEN","CLOSED","MERGED"} or type(pr["isDraft"])!=bool
                        # A branch that is not text would be an error no caller words where it compares the name.
                        or type(pr["headRefName"])!=str or type(pr["baseRefName"])!=str):
                    raise Refused("ambiguous migration PR inventory")
                pulls[number]=dict(pr=number,head=head,branch=pr["headRefName"],base=pr["baseRefName"],state=pr["state"],
                                   createdAt=pr.get("createdAt"),
                                   draft=pr["isDraft"],merge=(pr["mergeCommit"] or {}).get("oid"),
                                   headRepository=(pr["headRepository"] or {}).get("nameWithOwner"),
                                   baseRepository=(pr["baseRepository"] or {}).get("nameWithOwner"))
            info=page["pageInfo"]
            if info["hasNextPage"] is False:
                break
            cursor=info["endCursor"]
            if info["hasNextPage"] is not True or not cursor or cursor in cursors:
                raise Refused("incomplete migration PR pagination")
            cursors.add(cursor)
        except (KeyError,TypeError,AttributeError) as error:
            from .seat_yield import fault
            raise Unreadable("incomplete migration PR inventory: the host left out "+fault(error)) from error
    if len(pulls)!=identity[2]:
        raise Unreadable("missing migration PRs")
    return dict(project=slug,issue=issue,node=identity[0],state=identity[1],
                pulls=[pulls[n] for n in sorted(pulls)])


def inspect_existing_task(binding,issue,*,read=query):
    """Inventory all closing PRs without consuming a turn or certifying historical coverage."""
    inventory=linked_pull_inventory(binding,issue,read=read)
    slug=inventory["project"]
    open_prs=[pr for pr in inventory["pulls"] if pr["state"]=="OPEN"]
    merged=[pr for pr in inventory["pulls"] if pr["state"]=="MERGED"]
    def local(pr):
        return (pr["base"]==binding["branch"] and (pr["baseRepository"] or "").casefold()==slug.casefold()
                and (pr["headRepository"] or "").casefold()==slug.casefold())
    route="reconcile-existing-task-history"
    if len(open_prs)==1 and local(open_prs[0]) and not merged:
        route="resume-existing-pr"
    elif len(merged)==1 and not open_prs and local(merged[0]):
        route="verify-landed-task"
    project=binding.get("project",{})
    managed_plan=project.get("scripts",{}).get("planRecord")=="@process"
    if route=="resume-existing-pr" and project.get("legacyPlanDirectories",managed_plan):
        open_prs[0]["planRecords"]=inspect_plan_records(binding,open_prs[0],issue)
    elif not open_prs and not merged and binding.get("project",{}).get("legacyPlanDirectories"):
        from urllib.parse import quote
        commit=read(["api",f"repos/{slug}/commits/{quote(binding['branch'],safe='')}"])
        head=commit.get("sha")
        if not isinstance(head,str) or not SHA.fullmatch(head):
            raise Refused("historical review inventory needs a verified default-branch commit")
        inventory["planRecords"]=inspect_plan_records(binding,dict(head=head),issue)
        inventory["recordHead"]=head
    if route=="resume-existing-pr" and binding.get("project",{}).get("review",{}).get("codeReviewer"):
        open_prs[0]["delivery"]=existing_delivery(binding,issue,open_prs[0],read=read)
        if "planRecords" in open_prs[0] and binding["project"].get("scripts",{}).get("planRecord"):
            open_prs[0]["planGate"]=existing_plan_gate(binding,issue,open_prs[0])
    return dict(inventory,next=route)


def recover_remaining(stage, delivered_action_ids, *, known_complete, prior_stop=False):
    if stage not in STAGES:
        raise Refused("unknown stage")
    if known_complete is not True or prior_stop:
        return 0
    if not isinstance(delivered_action_ids, (tuple, list)) or not all(
        isinstance(item, str) and item for item in delivered_action_ids
    ):
        raise Refused("ambiguous historical delivery evidence")
    return max(0, 5 - len(set(delivered_action_ids)))


def history_baseline(history):
    """Freeze the scope authority's pre-cutover receipts. An omitted stage has zero available turns."""
    rejected = []
    if history == {"newTask": True} and history["newTask"] is True:
        remaining = {stage:5 for stage in STAGES}
    else:
        if not isinstance(history, dict) or set(history) - STAGES:
            raise Refused("invalid pre-cutover stage history")
        remaining = {stage:0 for stage in STAGES}
        for stage, row in history.items():
            if (not isinstance(row, dict) or set(row) - {"lastRejected"} != {"receipts","complete","stopped"}
                    or type(row["complete"]) is not bool or type(row["stopped"]) is not bool
                    or not isinstance(row["receipts"],list)):
                raise Refused("invalid stage migration evidence")
            if stage in {"plan","conformance"} and row["receipts"] and row["complete"] and not row["stopped"]:
                if type(row.get("lastRejected")) is not bool:
                    raise Refused("last review disposition required")
                if row["lastRejected"]:
                    rejected.append(stage)
            remaining[stage] = recover_remaining(stage,row["receipts"],known_complete=row["complete"],
                                                 prior_stop=row["stopped"])
    digest = hashlib.sha256(json.dumps(history,sort_keys=True,separators=(",",":")).encode()).hexdigest()
    return {"evidence":digest,"remaining":remaining,"lastRejected":sorted(rejected)}
