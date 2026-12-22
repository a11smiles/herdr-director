"""Read the project's configured reviewer and every review thread at the expected PR head."""
import json
import hashlib
import os
import re
from pathlib import Path
import subprocess
from . import remote_retry
import tempfile
import runpy
from contextlib import contextmanager
from .authority import canonical
from .config import project_binding
from .delivery import SHA
from .exemptions import review_exemptions
from .dispatch import Refused
from .tracker import query,status_queue
from .launch_argv import argv_for


def hosted_checks_failed(pull):
    state = pull.get("checkRollup")
    return state=="ERROR" or (state=="FAILURE" and not pull.get("verifiedBillingChecks"))


def pull_facts(pull):
    """GitHub can advance updatedAt while all measured review facts stay identical. The named list of checks is carried
    beside the facts (the completion record keeps it): it is not one of them, so a pull request's digest is what it was."""
    return {key:value for key,value in pull.items() if key not in ("updatedAt","checks")}


def review_inputs(packet):
    """Identify the facts reviewed independently of polling times and journal history."""
    facts = {key:value for key,value in packet.items() if key not in {"reviewHistory","ownerReviewDependencies","Measured by the process at this head"}}
    if "pull" in facts:
        facts["pull"] = pull_facts(facts["pull"])
    return hashlib.sha256(canonical(facts)).hexdigest()


class ReviewTargetChanged(Refused):
    """GitHub positively identified that this hourly candidate is obsolete."""


class ReviewEvidenceChanged(Refused):
    """The PR still identifies the same head but its submitted evidence changed."""


class ReviewChecksPending(Refused):
    def __init__(self,names):
        self.names = names
        super().__init__("CI pending: "+", ".join(names))


CONTEXTS = """contexts(first:100,after:$checksAfter){totalCount pageInfo{hasNextPage endCursor}
    nodes{__typename ... on CheckRun{id databaseId name status conclusion checkSuite{id workflowRun{id databaseId runAttempt workflow{name}}}} ... on StatusContext{id context state createdAt}}}"""


def current_job_ids(slug, head, run, read):
    ids = set()
    total = None
    page = 1
    while True:
        batch = read(["api", f"repos/{slug}/actions/runs/{run}/jobs?filter=latest&per_page=100&page={page}"])
        jobs = batch.get("jobs")
        if total is None:
            total = batch.get("total_count")
        if type(total) is not int or total < 1 or batch.get("total_count") != total or not isinstance(jobs, list) or not jobs:
            raise Refused("current workflow job inventory is incomplete")
        for job in jobs:
            number = job.get("id")
            if type(number) is not int or number in ids or job.get("head_sha") != head or job.get("run_id") != run:
                raise Refused("current workflow jobs changed during verification")
            ids.add(number)
        if len(ids) == total:
            return ids
        if len(ids) > total:
            raise Refused("current workflow job inventory changed")
        page += 1


def current_check_rows(groups, slug, head, read):
    inventories = {}
    for siblings in groups.values():
        workflow = (siblings[0].get("checkSuite") or {}).get("workflowRun") or {}
        run = workflow.get("databaseId")
        if len(siblings) < 2 or type(run) is not int or (workflow.get("runAttempt") or 1) <= 1:
            yield from siblings
            continue
        if run not in inventories:
            inventories[run] = current_job_ids(slug, head, run, read)
        matches = [row for row in siblings if row["databaseId"] in inventories[run]]
        if not matches:
            raise Refused("current workflow jobs do not match the check rollup")
        yield from matches


def pending_checks(binding,head,rollup,read,*,current=None,runs=None):
    if not rollup:
        return []
    page = rollup["contexts"]
    count,seen,cursors = page["totalCount"],set(),set()
    latest={}
    check_groups = {}
    while True:
        if type(count) is not int or count<0 or page["totalCount"]!=count:
            raise Refused("CI check inventory changed")
        for row in page["nodes"]:
            if not row["id"] or row["id"] in seen:
                raise Refused("duplicate or missing CI check identity")
            seen.add(row["id"])
            if row["__typename"]=="CheckRun":
                suite=row.get("checkSuite") or {}
                workflow=(suite.get("workflowRun") or {}).get("id") or suite.get("id")
                order=row.get("databaseId")
                key=("check",workflow,row["name"]) if workflow and isinstance(order,int) else ("id",row["id"])
                observation=(order or 0,row["name"],row["status"]!="COMPLETED")
                if current is not None:
                    check_groups.setdefault(key, []).append(row)
                if runs is not None:
                    runs.append(row)
            elif row["__typename"]=="StatusContext":
                if runs is not None:
                    runs.append(row)
                order=row.get("createdAt")
                key=("status",row["context"]) if order else ("id",row["id"])
                observation=(order or "",row["context"],row["state"] in {"PENDING","EXPECTED"})
            else:
                raise Refused("unknown CI check type")
            if key not in latest or latest[key]<observation:
                latest[key]=observation
                if current is not None and row["__typename"] == "StatusContext":
                    current[key]=row
        more = page["pageInfo"]
        if more["hasNextPage"] is False:
            break
        cursor = more["endCursor"]
        if not cursor or cursor in cursors:
            raise Refused("incomplete CI check inventory")
        cursors.add(cursor)
        owner,repo = binding["slug"].split("/")
        document = ("query($owner:String!,$repo:String!,$oid:GitObjectID!,$checksAfter:String!)"
                    "{repository(owner:$owner,name:$repo){object(oid:$oid){... on Commit{oid statusCheckRollup{state "
                    +CONTEXTS+"}}}}}")
        result = read(["api","graphql","-f","query="+document,"-f","owner="+owner,"-f","repo="+repo,
                       "-f","oid="+head,"-f","checksAfter="+cursor])
        commit = (result.get("data") or {}).get("repository",{}).get("object") or {}
        if result.get("errors") or commit.get("oid")!=head or commit["statusCheckRollup"]["state"]!=rollup["state"]:
            raise Refused("CI facts changed during pagination")
        page = commit["statusCheckRollup"]["contexts"]
    names={name for _,name,pending in latest.values() if pending}
    if len(seen)!=count or (rollup["state"] in {"PENDING","EXPECTED"} and not names):
        raise Refused("pending CI inventory could not be confirmed")
    if current is not None:
        current.update((("id", row["id"]), row) for row in current_check_rows(check_groups, binding["slug"], head, read))
    return sorted(names)


def named_conclusions(runs):
    """Each check of the head by name with its conclusion (a check run's, or a status context's state)."""
    return [dict(name=row["name"],conclusion=row.get("conclusion") or row.get("status")) if row["__typename"]=="CheckRun"
            else dict(name=row["context"],conclusion=row.get("state")) for row in runs]


FAILED_RUNS = {"FAILURE","TIMED_OUT","CANCELLED","STARTUP_FAILURE","ACTION_REQUIRED"}


def superseded_failures(runs):
    """Whether every failed check run of the head was superseded by a later run of the same check, in the same
    workflow, that succeeded. GitHub's aggregate rollup keeps counting a failed run of an earlier workflow run after a
    later one passed; the later run is the check's result. False when no run failed or one failed with no such later run."""
    def workflow(row):
        return (((row.get("checkSuite") or {}).get("workflowRun") or {}).get("workflow") or {}).get("name")
    contexts = {}
    for row in runs:
        if row.get("__typename")=="StatusContext" and (row["context"] not in contexts
                                                       or str(row.get("createdAt") or "")>=str(contexts[row["context"]].get("createdAt") or "")):
            contexts[row["context"]] = row
    if any(row.get("state")!="SUCCESS" for row in contexts.values()):
        return False
    runs = [row for row in runs if row.get("__typename")!="StatusContext"]
    failed = [row for row in runs if row.get("status")=="COMPLETED" and row.get("conclusion") in FAILED_RUNS]
    return bool(failed) and all(
        type(row.get("databaseId")) is int and any(
            other["name"]==row["name"] and workflow(other)==workflow(row) and type(other.get("databaseId")) is int
            and other["databaseId"]>row["databaseId"] and other.get("status")=="COMPLETED" and other.get("conclusion")=="SUCCESS"
            for other in runs) for row in failed)


def verified_billing_checks(binding,head,rows,read):
    """Return exact run IDs only if the billing policy explains every hosted failure."""
    gate = runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/qa-gate-check.py"))
    runs = {}
    for row in rows:
        if row["__typename"]=="StatusContext":
            if row["state"]!="SUCCESS":
                return []
        elif row["status"]!="COMPLETED":
            return []
        elif row.get("conclusion")!="SUCCESS":
            if row.get("conclusion") in {"SKIPPED","NEUTRAL"} and not gate["SCANNING"].fullmatch(row["name"]):
                continue
            number = row.get("databaseId")
            if row.get("conclusion")!="FAILURE" or not gate["SCANNING"].fullmatch(row["name"]) or type(number)!=int:
                return []
            runs.setdefault(row["name"],set()).add(number)
    if not runs:
        return []
    try:
        proven = gate["billing_disabled"](binding["slug"],head,runs,lambda *args:read(list(args)),expected_runs=runs)
    except gate["BadInput"] as error:
        raise Refused("could not verify hosted billing refusal") from error
    return sorted(n for ids in runs.values() for n in ids) if proven==set(runs) else []


DEPENDENCIES = """query($owner:String!,$repo:String!,$number:Int!,$cursor:String){
 repository(owner:$owner,name:$repo){nameWithOwner issue(number:$number){id number issueType{name} parent{id}
 blockedBy(first:100,after:$cursor){totalCount pageInfo{endCursor hasNextPage}
 nodes{id number state repository{nameWithOwner} issueType{name} parent{id} comments(last:1){nodes{body}}}}}}}"""


def owner_review_dependencies(binding,issue,*,read=query):
    status = binding["project"].get("review",{}).get("queue",{}).get("needsReviewStatus")
    if not status:
        return []
    owner,repo = binding["slug"].split("/")
    args = ["api","graphql","-f","query="+DEPENDENCIES,"-f","owner="+owner,"-f","repo="+repo,"-F","number="+str(issue)]
    answered = runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/ready-check.py"))["answered_comment"]
    candidates,seen,cursors = {},set(),set()
    cursor,identity = None,None
    while True:
        reply = read(args+(["-f","cursor="+cursor] if cursor else []))
        if reply.get("errors"):
            raise Refused("incomplete native dependency inventory")
        repository = reply["data"]["repository"]
        task = repository["issue"]
        if (repository["nameWithOwner"].casefold()!=binding["slug"].casefold() or task["number"]!=issue
                or (task["issueType"] or {}).get("name")!="Task"):
            raise Refused("dependency inventory is for another Task")
        edges = task["blockedBy"]
        page_id = (task["id"],task["parent"],edges["totalCount"])
        if identity is not None and page_id!=identity:
            raise Refused("dependency inventory changed")
        identity = page_id
        for edge in edges["nodes"]:
            if not edge["id"] or edge["id"] in seen:
                raise Refused("duplicate dependency identity")
            seen.add(edge["id"])
            if edge["state"]!="OPEN" or edge["repository"]["nameWithOwner"].casefold()!=binding["slug"].casefold():
                continue
            kind = (edge["issueType"] or {}).get("name")
            if not kind or (kind=="Task" and not task["parent"]):
                raise Refused("cannot verify dependency type or Task parent")
            if kind == "Task" and task["parent"]==edge["parent"]:
                candidates[edge["id"]] = edge["number"]
            elif kind == "Question":
                last = edge["comments"]["nodes"]
                if not last or not answered(last[-1]["body"]):
                    candidates[edge["id"]] = edge["number"]
        info = edges["pageInfo"]
        if info["hasNextPage"] is False:
            break
        cursor = info["endCursor"]
        if info["hasNextPage"] is not True or not cursor or cursor in cursors:
            raise Refused("incomplete dependency pagination")
        cursors.add(cursor)
    if len(seen)!=identity[2]:
        raise Refused("incomplete native dependency count")
    if not candidates:
        return []
    board = status_queue(binding,status,read=read)
    return sorted(candidates[row["node"]] for row in board["items"] if row["node"] in candidates)


def review_metadata(binding, number, head):
    """Read the notes-only attribution, risk evidence and validation for one scheduled head."""
    if type(number) is not int or number < 1 or not isinstance(head, str) or not SHA.fullmatch(head):
        raise Refused("positive PR number and full head required")
    with review_checkout(binding) as source:
        return _read_metadata(source,number,head)


@contextmanager
def review_checkout(binding):
    """Keep scheduled Git fetches and default-branch tooling outside the owner's checkout."""
    with tempfile.TemporaryDirectory(prefix="process-review-") as scratch:
        clone = Path(scratch)/"verification"
        git = ["git","-c","core.hooksPath=/dev/null","-C",binding["root"]]
        origin = subprocess.check_output([*git,"remote","get-url","origin"],text=True,timeout=30).strip()
        # The owner's checkout already holds almost every object of the default branch: the clone borrows them
        # (alternates) and downloads only what the checkout lacks, instead of the whole history on every call.
        from .scratch_repo import checkout_objects
        objects = checkout_objects(binding["root"])
        borrowed = ["--reference-if-able",str(Path(objects).parent)] if objects else []
        reply = remote_retry.run([*git,"clone","--no-local","--single-branch","--branch",binding["branch"],*borrowed,
                                "--",origin,clone],stdin=subprocess.DEVNULL,capture_output=True,timeout=240)
        if reply.returncode:
            raise Refused("the project's remote could not be reached; nothing was decided and the step runs again"
                          if remote_retry.unreachable(reply.stderr) else "cannot clone the default branch for review")
        source = project_binding(clone)
        if (source["slug"],source["branch"]) != (binding["slug"],binding["branch"]):
            raise Refused("review configuration belongs to another repository or branch")
        yield source


UNASSESSED=re.compile(r'- assessments\.(?:risk|confidence)\.assessor "unknown" ')


def tolerate_unassessed(metadata):
    """A PR whose description never received an assessment has a gap in its record, not a failed delivery.
    Its validator report stays for the program manager; the gap no longer holds the delivery back."""
    if (metadata.get("valid") is False and not metadata.get("malformed")
            and any(UNASSESSED.match(line) for line in metadata["validationReport"].splitlines())):
        return dict(metadata,valid=True,current=True,validationReport="",recordGaps=(
            "The description of this pull request was never assessed, so its written record has gaps for the program "
            "manager to correct. The broker verified the independent QA and security review of this head itself. "
            "These lines are not findings and do not hold this delivery back:\n"+metadata["validationReport"]))
    return metadata


def stale_domains(metadata):
    return metadata.get("valid") is False and any(
        line.startswith("- assessments.risk.domains ") for line in metadata["validationReport"].splitlines())


def metadata_comment(binding,number,read=query):
    pages=read(["api","--paginate","--slurp",f'repos/{binding["slug"]}/issues/{number}/comments?per_page=100'])
    comments=(row for page in pages for row in page if
              (row.get("user") or {}).get("login")=="github-actions[bot]" and row["user"].get("type")=="Bot"
              and (row.get("body") or "").splitlines()[:1]==["<!-- pr-metadata-validate -->"])
    latest=max(comments,key=lambda row:(row["updated_at"],row["id"]),default=None)
    return dict(id=latest["id"],body=latest["body"]) if latest else None


def refresh_attribution(binding,number,head,*,derived_domains=False,derived_security=False):
    """Repair derived attribution from remote notes and verify it at the same head."""
    command = Path(__file__).resolve().parents[1] / "scripts/pr-metadata"
    args = [*argv_for(command),str(number),"--notes-only","--expected-head",head]
    options = dict(cwd=binding["root"],env=dict(os.environ,PROCESS_PROJECT_ROOT=binding["root"]),
                   capture_output=True,stdin=subprocess.DEVNULL,text=True,timeout=180)
    checked = subprocess.run([*args,"--check"],**options)
    if checked.returncode == 0 and not (derived_domains or derived_security):
        return
    if checked.returncode not in (0,1):
        raise Refused("PR metadata attribution could not be measured")
    for flag in ("--write","--check"):
        result = subprocess.run([*args,flag],**options)
        if result.returncode:
            raise Refused(f"PR metadata attribution {flag} failed (exit {result.returncode})")


def _read_metadata(binding,number,head):
    command = Path(__file__).resolve().parents[1] / "scripts/pr-metadata"
    args = [*argv_for(command), str(number), "--notes-only", "--expected-head", head]
    env = dict(os.environ, PROCESS_PROJECT_ROOT=binding["root"])
    def read(flag):
        result = subprocess.run([*args, flag], cwd=binding["root"], env=env, text=True,
                                capture_output=True, timeout=180)
        if flag=="--check" and result.returncode==2:
            return result
        if result.returncode not in (0, 1) or (flag == "--evidence" and result.returncode):
            raise Refused(f"pr-metadata {flag} unavailable (exit {result.returncode}): {result.stderr.strip()}")
        return result
    evidence = json.loads(read("--evidence").stdout)
    if evidence["head"] != head:
        raise Refused("metadata evidence belongs to another PR head")
    attribution = read("--check")
    validation = read("--validate")
    if attribution.returncode==2:
        message=attribution.stderr.strip().removeprefix("pr-metadata: ")
        if (not re.fullmatch(r"the (?:pr-metadata block isn't (?:JSON|a JSON object)|description has [0-9]+ pr-metadata blocks; it must have one)",message)
                or validation.returncode!=1 or "- "+message not in validation.stdout.splitlines()):
            raise Refused("PR metadata syntax could not be independently confirmed")
        return dict(pr=number,head=head,evidence=evidence,current=False,valid=False,malformed=True,
                    attributionReport=message,validationReport=validation.stdout.strip())
    return dict(pr=number, head=head, evidence=evidence, current=attribution.returncode == 0,
                valid=validation.returncode == 0, attributionReport=(attribution.stdout or attribution.stderr).strip(),
                validationReport=(validation.stdout or validation.stderr).strip())


REVIEW = """
query($owner:String!, $repo:String!, $number:Int!, $reviewer:String!, $after:String, $checksAfter:String) {
  repository(owner:$owner,name:$repo) {
    nameWithOwner
    pullRequest(number:$number) {
      id number state isDraft baseRefName baseRef { target { oid } } headRefOid mergeable updatedAt body
      reviews(last:1,author:$reviewer) { nodes { id submittedAt commit { oid } } }
      commits(last:1) { nodes { commit { oid statusCheckRollup { state """+CONTEXTS+""" } } } }
      reviewThreads(first:100,after:$after) {
        totalCount pageInfo { hasNextPage endCursor }
        nodes { id isResolved isOutdated diffSide path line startLine originalLine }
      }
    }
  }
}"""

TASK = """query($owner:String!,$repo:String!,$issue:Int!) {
  repository(owner:$owner,name:$repo) {nameWithOwner issue(number:$issue) {
    id number body issueType {name} parent {number repository {nameWithOwner}}
    closedByPullRequestsReferences(first:2,includeClosedPrs:false) {
      totalCount nodes {number headRefOid baseRefOid baseRef {target {oid}} repository {nameWithOwner}}
    }
  }}
}"""


def task_evidence(binding,issue,pr,head,read=query,*,require_ticked=True):
    if type(issue) is not int or issue < 1:
        raise Refused("positive Task number required")
    slug = binding["slug"]
    owner,repo = slug.split("/")
    result = read(["api","graphql","-f","query="+TASK,"-f","owner="+owner,"-f","repo="+repo,"-F","issue="+str(issue)])
    if result.get("errors"):
        raise Refused("incomplete Task evidence")
    repository = result["data"]["repository"]
    task = repository["issue"]
    if (repository["nameWithOwner"].casefold() != slug.casefold() or task["number"] != issue
            or (task["issueType"] or {}).get("name") != "Task"):
        raise Refused("review requires the requested repository's typed Task")
    links = task["closedByPullRequestsReferences"]
    if links["totalCount"] == 0 and links["nodes"] == []:
        raise ReviewTargetChanged("Task no longer has an open closing PR")
    if links["totalCount"] != 1 or len(links["nodes"]) != 1:
        raise Refused("review requires one open PR closing the Task")
    link = links["nodes"][0]
    # GitHub can retain an older baseRefOid after the target branch advances.
    target = ((link.get("baseRef") or {}).get("target") or {}).get("oid")
    if not all(isinstance(oid,str) and SHA.fullmatch(oid) for oid in (target,link.get("baseRefOid"),link.get("headRefOid"))):
        raise Refused("Task PR link lacks an exact base or head")
    if (link["repository"]["nameWithOwner"].casefold() != slug.casefold() or link["number"] != pr
            or link["headRefOid"] != head):
        raise ReviewTargetChanged("Task points to another repository, PR or head")
    parser = runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/criteria.py"))
    body = task["body"]
    parent=task.get("parent")
    if parent and (parent["repository"]["nameWithOwner"].casefold()!=slug.casefold()
                   or type(parent["number"]) is not int or parent["number"]<1):
        raise Refused("Task parent is outside the registered repository or has an invalid number")
    return dict(issue=issue,node=task["id"],base=target,pullBase=link["baseRefOid"],criteria=parser["parse"](body),
                **({"parent":parent["number"]} if parent else {}),
                qaRecords=parser["ledger"](body),criterionProblems=parser["problems"](body,require_ticked=require_ticked))


def review_patch(root,pr,head,base,since,archive):
    git = ["git","--no-replace-objects","--literal-pathspecs","-c","core.hooksPath=/dev/null","-C",root]
    def read(*args):
        return subprocess.check_output([*git,*args],stderr=subprocess.PIPE,timeout=180)
    ref = f"refs/pull/{pr}/head:refs/process/review"
    read("fetch","--no-tags","--no-write-fetch-head","origin",ref)
    if read("rev-parse","refs/process/review").decode().strip() != head:
        raise ReviewTargetChanged("PR changed while fetching its review patch")
    ancestor = read("merge-base",base,head).decode().strip()
    diff = ["diff","--no-ext-diff","--no-textconv","--no-color","--no-renames"]
    own = set(read(*diff,"--name-only","-z",ancestor,head,"--").split(b"\0")) - {b""}
    if since:
        read("fetch","--no-tags","--no-write-fetch-head","origin",since)
        own.intersection_update(read(*diff,"--name-only","-z",since,head,"--").split(b"\0"))
    paths = sorted(own)
    data = b"".join(read(*diff,"--full-index","--binary",since or ancestor,head,"--",*paths[i:i+64])
                    for i in range(0,len(paths),64))
    digest = hashlib.sha256(data).hexdigest() if archive is None else archive(data)
    return dict(mergeBase=ancestor,fromCommit=since or ancestor,head=head,pathCount=len(paths),
                bytes=len(data),sha256=digest)


def review_qa_gate(binding,pr,head,*,run=subprocess.run,approved=None):
    if "gate" not in binding["project"]:
        return dict(required=False)
    root = binding["root"]
    command = Path(__file__).resolve().parents[1]/"scripts/qa-gate-check"
    result = run([*argv_for(command),"--expected-head",head,str(pr),"--no-delivery-check"],cwd=root,
                 env=dict({k:v for k,v in os.environ.items() if k!="PROCESS_QA_APPROVED_HEAD"},PROCESS_PROJECT_ROOT=root,
                  **({"PROCESS_QA_APPROVED_HEAD":approved} if approved else {})),
                 stdin=subprocess.DEVNULL,text=True,capture_output=True,timeout=300)
    if result.returncode not in (0,1):
        raise Refused(f"could not measure QA gates (exit {result.returncode})")
    return dict(required=True,passed=result.returncode == 0,report=result.stdout)


EXEMPTION_LINES = ("exempt (approved","unused exemption (","ignored exemption ","refused exemption ")


def review_delivery_check(binding,pr,head,*,run=subprocess.run,checkout=review_checkout):
    """Measure the project's delivery check for `head` now, READ-ONLY: in the disposable review clone, detached at the pull
    request's head, run the kit's delivery-check script (which only reads GitHub and git) for the pull request. It is never
    the status writer, so nothing on the board or the pull request is written. Returns {result,evidence}: passed only on the
    script's own pass line for this head; failed with its problem lines on exit 2; not measured when it could not run, moved,
    or printed something that is no report. It never raises for a command that fails."""
    def unmeasured(why):
        return dict(result="not measured",evidence=f"the project's delivery check was not run for this head: {why}")
    try:
        with checkout(binding) as source:
            root = str(source["root"])
            git = ["git","-c","core.hooksPath=/dev/null","-C",root]
            quiet = dict(stdin=subprocess.DEVNULL,text=True,capture_output=True)
            if run([*git,"fetch","--no-tags","origin",f"refs/pull/{pr}/head"],timeout=180,**quiet).returncode:
                return unmeasured("the pull request head could not be fetched")
            if run([*git,"rev-parse","FETCH_HEAD^{commit}"],timeout=30,**quiet).stdout.strip()!=head:
                return unmeasured("the pull request head moved while it was fetched")
            if run([*git,"checkout","--detach","--quiet",head],timeout=180,**quiet).returncode:
                return unmeasured("the head could not be checked out")
            script = Path(__file__).resolve().parents[1]/"scripts/delivery-check.sh"
            done = run([*argv_for(script),str(pr)],cwd=root,timeout=600,
                       env=dict(os.environ,PROCESS_PROJECT_ROOT=root,PROCESS_DELIVERY_RECORDS="tolerate"),**quiet)
    except (OSError,subprocess.SubprocessError,Refused) as error:
        from .seat_yield import fault
        return unmeasured(fault(error))
    lines = [line for line in done.stdout.splitlines() if line.strip()]
    if done.returncode==0 and lines and not done.stderr.strip() and lines[-1]==f"PR #{pr}: no delivery problems found (head {head})":
        return dict(result="passed",evidence=f"the project's delivery check, run read-only on this head, printed its pass line: {lines[-1]}")
    problems = [line for line in lines if not line.startswith(EXEMPTION_LINES)]
    if done.returncode==2 and problems and not done.stderr.strip():
        return dict(result="failed",evidence="the project's delivery check, run read-only on this head, reported: "+"; ".join(problems[:5]))
    return unmeasured(f"it exited {done.returncode} without a report for this head")


def review_trunk(binding,issue,pr,head,*,run=subprocess.run):
    if "noStackSince" not in binding["project"].get("review",{}):
        return dict(required=False)
    command = Path(__file__).resolve().parents[1]/"scripts/trunk-check"
    with tempfile.TemporaryDirectory(prefix="review-trunk-") as scratch:
        result = run([*argv_for(command),str(pr),"--task",str(issue),"--json"],cwd=binding["root"],
                     env=dict(os.environ,PROCESS_PROJECT_ROOT=binding["root"],TMPDIR=scratch),
                     stdin=subprocess.DEVNULL,text=True,capture_output=True,timeout=1200)
    if result.returncode not in (0,2,4):
        raise Refused(f"could not measure trunk checks (exit {result.returncode})")
    report = json.loads(result.stdout)
    if (report["pr"],report["task"],report["head"]) != (pr,issue,head):
        raise Refused("trunk evidence belongs to another Task, PR or head")
    report.pop("details",None)
    return dict(required=True,passed=result.returncode==0,exit=result.returncode,report=report)


def review_provenance(binding,pr,head,body,*,run=subprocess.run,required=False):
    if not required and not binding["project"].get("codex",{}).get("reviewer"):
        return dict(required=False)
    checker = Path(__file__).resolve().parents[1]/"scripts/provenance-check"
    result = run([*argv_for(checker),"--pr",str(pr),"--json"],cwd=binding["root"],
                 env=dict(os.environ,PROCESS_PROJECT_ROOT=binding["root"]),
                 stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=600)
    if result.returncode not in (0,2):
        raise Refused(f"provenance verification unavailable (exit {result.returncode})")
    report = json.loads(result.stdout)
    if (report["pr"],report["head"],report["body_sha256"]) != (pr,head,hashlib.sha256(body.encode()).hexdigest()):
        raise ReviewEvidenceChanged("provenance belongs to another PR body or head")
    counts = {"VERIFIED":0,"FAILED":0,"UNVERIFIABLE":0}
    manual = []
    for index,claim in enumerate(report["claims"],1):
        counts[claim["verdict"]] += 1
        if claim["verdict"] == "UNVERIFIABLE":
            manual.append(index)
    if (result.returncode == 2) != bool(counts["FAILED"]):
        raise Refused("provenance exit and findings disagree")
    return dict(required=True,counts=counts,manual=manual,claims=report["claims"],exit=result.returncode)


def review_packet(binding,issue,pr,head,since=None,archive=None,approved=None):
    """Collect only measured inputs to the scheduled reviewer. Creating the packet cannot publish a verdict."""
    if type(pr) is not int or pr < 1 or not isinstance(head,str) or not SHA.fullmatch(head):
        raise Refused("positive PR number and full head required")
    if since is not None and not SHA.fullmatch(since):
        raise Refused("expected a full previously reviewed head")
    task = task_evidence(binding,issue,pr,head)
    before = inspect_pull(binding,pr,head,include_body=True)
    if before["pendingChecks"]:
        raise ReviewChecksPending(before["pendingChecks"])
    if before["state"] != "OPEN" or before["base"] != binding["branch"]:
        raise ReviewTargetChanged("PR is no longer open against the registered default branch")
    with review_checkout(binding) as source:
        root = Path(source["root"])
        base = subprocess.check_output(["git","-C",root,"rev-parse","HEAD"],text=True,timeout=30).strip()
        if base != task["base"]:
            raise Refused("PR base moved before reading reviewer evidence")
        patch = review_patch(root,pr,head,base,since,archive)
        scope = None
        if "scopes" in source["project"].get("review",{}):
            program = Path(__file__).resolve().parents[1]/"scripts/review-scope"
            args = [*argv_for(program),str(pr),"--json"]+(["--since",since] if since else [])
            reply = subprocess.run(args,cwd=root,env=dict(os.environ,PROCESS_PROJECT_ROOT=str(root),TMPDIR=str(root.parent)),
                                   text=True,capture_output=True,timeout=180)
            if reply.returncode not in (0,2):
                raise Refused(f"review scope unavailable (exit {reply.returncode})")
            scope = json.loads(reply.stdout)
            if (scope["pr"],scope["head"],scope["since"]) != (pr,head,since):
                raise Refused("scope belongs to another PR or review delta")
            scope.pop("details",None)
        metadata = tolerate_unassessed(_read_metadata(source,pr,head))
        exemptions = review_exemptions(source,pr,head)
        qa_gate = review_qa_gate(source,pr,head,approved=approved)
        trunk = review_trunk(source,issue,pr,head)
        provenance = review_provenance(source,pr,head,before["body"])
    if task_evidence(binding,issue,pr,head) != task or pull_facts(inspect_pull(binding,pr,head,include_body=True)) != pull_facts(before):
        raise Refused("scheduled review evidence changed during preparation")
    return dict(task=task,pull=before,metadata=metadata,scope=scope,previousHead=since,
                exemptions=exemptions,qaGate=qa_gate,trunk=trunk,provenance=provenance,patch=patch,
                ownerReviewDependencies=owner_review_dependencies(binding,issue))


def inspect_pull(binding, number, head, *, read=query,include_body=False,promotion=False):
    if type(number) is not int or number < 1 or not isinstance(head,str) or not SHA.fullmatch(head):
        raise Refused("positive PR number and full head required")
    reviewer = binding["project"]["review"].get("codeReviewer")
    if not isinstance(reviewer,str) or not reviewer.strip():
        raise Refused("project has no configured code reviewer")
    owner, repo = binding["slug"].split("/")
    document = REVIEW
    if promotion:
        document = document.replace("mergeable updatedAt body", "mergeable updatedAt body createdAt lastEditedAt mergeStateStatus headRefName "
                                    "timelineItems(last:1,itemTypes:[READY_FOR_REVIEW_EVENT]){nodes{... on ReadyForReviewEvent{createdAt}}}")
    args = ["api","graphql","-f","query="+document,"-f","owner="+owner,"-f","repo="+repo,
            "-F","number="+str(number),"-f","reviewer="+reviewer]
    first, count, cursor = None,None,None
    seen, cursors, unresolved = set(),set(),[]
    while True:
        result = read(args + (["-f","after="+cursor] if cursor else []))
        if result.get("errors"):
            raise Refused("GitHub returned incomplete review evidence")
        repository = result["data"]["repository"]
        pr = repository["pullRequest"]
        if repository["nameWithOwner"].casefold() != binding["slug"].casefold() or pr["number"] != number:
            raise Refused("PR head or repository differs from the request")
        if pr["headRefOid"] != head:
            if not SHA.fullmatch(pr["headRefOid"]):
                raise Refused("PR head evidence is invalid")
            raise ReviewTargetChanged("PR head differs from the request")
        facts = {k:v for k,v in pr.items() if k != "reviewThreads"}
        if first is not None and facts != first:
            raise Refused("PR changed while reading review evidence")
        first = facts
        page = pr["reviewThreads"]
        if count is None:
            count = page["totalCount"]
        if type(count) is not int or count < 0 or count != page["totalCount"] or not isinstance(page["nodes"],list):
            raise Refused("review thread inventory changed")
        for row in page["nodes"]:
            key = row["id"]
            if not isinstance(key,str) or not key or key in seen or type(row["isResolved"]) is not bool:
                raise Refused("invalid or repeated review thread")
            seen.add(key)
            if not row["isResolved"]:
                unresolved.append(dict(thread=key,path=row["path"],
                                       line=row["line"] if row["line"] is not None else row["originalLine"],
                                       **({"start":row["startLine"]} if row.get("startLine") is not None else {}),
                                       **({"side":row["diffSide"]} if row.get("diffSide") else {}),
                                       **({"outdated":True} if row.get("isOutdated") is True or ("isOutdated" in row and row["line"] is None) else {})))
        info = page["pageInfo"]
        if info["hasNextPage"] is False:
            break
        cursor = info["endCursor"]
        if info["hasNextPage"] is not True or not isinstance(cursor,str) or not cursor or cursor in cursors:
            raise Refused("incomplete review thread pagination")
        cursors.add(cursor)
    if len(seen) != count:
        raise Refused("review thread inventory is incomplete")
    commits, reviews = first["commits"]["nodes"], first["reviews"]["nodes"]
    if len(commits) != 1 or commits[0]["commit"]["oid"] != head or len(reviews) > 1:
        raise Refused("review evidence does not identify the requested head")
    latest = reviews[0] if reviews else {}
    reviewed = bool(latest.get("submittedAt") and (latest.get("commit") or {}).get("oid") == head)
    rollup = commits[0]["commit"]["statusCheckRollup"]
    details = {"body":first["body"],"baseOid":((first.get("baseRef") or {}).get("target") or {}).get("oid")} if include_body else {}
    if promotion:
        events = first["timelineItems"]["nodes"]
        details.update(mergeState=first["mergeStateStatus"], headBranch=first["headRefName"], lastEditedAt=first["lastEditedAt"],
                       readyAt=events[-1]["createdAt"] if events else first["createdAt"])
    current = {}
    check_billing = rollup and rollup["state"]=="FAILURE" and binding["project"].get("codeScanningBillingException") is True
    runs = []
    pending = pending_checks(binding,head,rollup,read,current=current if check_billing else None,runs=runs)
    state = rollup["state"] if rollup else None
    if state=="FAILURE" and not pending and superseded_failures(runs):
        # Every failed run has a later successful run of the same check, and that the newest state of every status context is a success: that run is the check's result.
        state = "SUCCESS"
        check_billing = False
    if check_billing:
        verified = verified_billing_checks(binding,head,current.values(),read)
        if verified:
            details["verifiedBillingChecks"]=verified
    return dict(**details,repository=binding["slug"],pr=number,head=head,state=first["state"],draft=first["isDraft"],
                base=first["baseRefName"],mergeable=first["mergeable"],reviewer=reviewer,
                reviewedHead=reviewed,updatedAt=first["updatedAt"],threadCount=count,unresolved=unresolved,
                checkRollup=state,pendingChecks=pending,checks=named_conclusions(runs))
