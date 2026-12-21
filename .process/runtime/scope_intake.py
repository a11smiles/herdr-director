"""Register the tracker-selected written scope after governance cutover, preserving older task budgets."""
from datetime import datetime,timezone
import hashlib
import json
from pathlib import Path
import runpy
import subprocess
import sys
import time
import uuid

from .authority import canonical
from .admission import check_files,declared_files,LaunchHeld
from .dispatch import Refused,check_epoch
from .journal import Conflict
from .manual_merge import import_landed_task
from .migration_completion import eligible
from .migration import history_baseline,inspect_existing_task
from .plans import read_plan,save_bytes
from .review_repair import RepairCriteriaMissing
from .tracker import STARTABLE,query,ready_in_checkout,task_readiness
from .workflow import begin_task
from .seat_yield import fault


SCOPE = """query($item:ID!,$status:String!,$iteration:String!){
  node(id:$item){... on ProjectV2Item{id isArchived project{id}
    status:fieldValueByName(name:$status){... on ProjectV2ItemFieldSingleSelectValue{name}}
    iteration:fieldValueByName(name:$iteration){... on ProjectV2ItemFieldIterationValue{iterationId}}
    content{... on Issue{repository{nameWithOwner}
    number id state createdAt body issueType{name} parent{number repository{nameWithOwner}}
    closedByPullRequestsReferences(first:1,includeClosedPrs:true){totalCount}
  }}}}}"""


def delivery_lane(cfg, task):
    evidence = task.get("evidence") if task.get("next")=="resume-existing-pr" else task.get("scope_evidence")
    if not evidence:
        return None
    try:
        packet = json.loads(read_plan(Path(cfg["witness"]).with_suffix(".scope-evidence"), evidence))
    except FileNotFoundError:
        # Manually registered legacy scopes can cite external evidence.
        return None
    scope = packet.get("scope", {})
    check = runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/complete-check.py"))
    lane, _ = check["lane"](scope.get("number"), scope.get("body", ""))
    return lane


def commit_instructions(lane,issue):
    if not lane:
        return ""
    return (f"\nInclude exactly one Lane: {lane} line in every task commit message, "
            f"including the failing-test commit. Cite Refs #{issue} in each. "
            "Verify the entire assigned commit range before settlement.")


def latest_issue(slug,read=query):
    owner,repo=slug.split("/")
    doc="""query($owner:String!,$repo:String!){repository(owner:$owner,name:$repo){nameWithOwner
           issues(first:1,orderBy:{field:CREATED_AT,direction:DESC}){totalCount nodes{number}}}}"""
    reply=read(["api","graphql","-f","query="+doc,"-f","owner="+owner,"-f","repo="+repo])
    repository=reply["data"]["repository"]
    issues=repository["issues"]
    if reply.get("errors") or repository["nameWithOwner"].casefold()!=slug.casefold() or len(issues["nodes"])!=min(1,issues["totalCount"]):
        raise Refused("cannot establish the repository issue inventory at cutover")
    number=issues["nodes"][0]["number"] if issues["nodes"] else 0
    if type(number)!=int or number<0:
        raise Refused("invalid issue inventory at cutover")
    return number


def check_registration_target(binding,issue,observed,criteria,read=query):
    """Check the hosted Task before a manual scope receipt can introduce executable work."""
    owner,repo=binding["slug"].split("/")
    document="""query($owner:String!,$repo:String!,$issue:Int!){repository(owner:$owner,name:$repo){
        nameWithOwner issue(number:$issue){number state body issueType{name}
        closedByPullRequestsReferences(first:1,includeClosedPrs:true){totalCount nodes{number state headRefOid}}}}}"""
    result=read(["api","graphql","-f","query="+document,"-f","owner="+owner,"-f","repo="+repo,"-F","issue="+str(issue)])
    repository=(result.get("data") or {}).get("repository") or {}
    task=repository.get("issue") or {}
    if (result.get("errors") or repository.get("nameWithOwner","").casefold()!=binding["slug"].casefold()
            or task.get("number")!=issue or task.get("state")!="OPEN" or (task.get("issueType") or {}).get("name")!="Task"):
        raise Refused("scope registration requires an open Task in the registered project")
    parser=runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/criteria.py"))
    if [row["text"] for row in parser["parse"](task["body"])]!=criteria:
        raise Refused("registered scope differs from the Task's written criteria")
    links=task["closedByPullRequestsReferences"]
    if observed.get("pr"):
        current=[dict(number=observed["pr"],state="OPEN",headRefOid=observed["head"])]
        # A historical closed PR may precede the active one. Reconcile the complete inventory in that case.
        if links["totalCount"]!=1:
            inventory=inspect_existing_task(binding,issue,read=read)
            if inventory["next"]=="resume-existing-pr" and any(
                    (p["pr"],p["state"],p["head"])==(observed["pr"],"OPEN",observed["head"]) for p in inventory["pulls"]):
                return
            raise Refused("existing closing PR changed before registration")
    else:
        current=[]
    if links["totalCount"]!=len(current) or links["nodes"]!=current:
        raise Refused("reconcile the Task's current closing PR before scope registration")


ADOPTED=dict(issue=0,since="1970-01-01T00:00:00+00:00")


def holds_backlog(binding):
    """Whether the project asks, in its own settings, to keep the backlog that predates the process from starting."""
    return (binding or {}).get("project",{}).get("director",{}).get("settings",{}).get("holdExistingBacklog") is True


def adopted_until(cutoff,binding=None):
    """The newest issue that existed when the project joined the process. That backlog starts on its written readiness
    unless the project holds it."""
    cutoff=cutoff or {}
    return cutoff.get("adoptedBacklog",0) if holds_backlog(binding) else max(cutoff.get("adoptedBacklog",0),cutoff.get("issue",0))


def predates(ctx,issue,created):
    """A Task the project holds because it existed before the process started."""
    return holds_backlog(ctx.binding) and (issue<=ctx.cutoff["issue"] or
        datetime.fromisoformat(created.replace("Z","+00:00"))<=datetime.fromisoformat(ctx.cutoff["since"]))


def intake_start(store,machine,epoch,enabled,*,clock=lambda:datetime.now(timezone.utc),latest=latest_issue,hold_existing=False):
    for _ in range(8):
        tip,state=store.read()
        check_epoch(state,epoch)
        if not enabled() or (state.get("owner") or {}).get("machine")!=machine:
            raise Refused("scope intake requires enabled dispatch and current ownership")
        if "scopeIntake" in state:
            return state["scopeIntake"]
        # The first start adopts the existing backlog (nothing predates the cutover) unless the project opts to hold it.
        newest=latest(state["project"])
        cutoff=dict(issue=newest,since=clock().isoformat()) if hold_existing else dict(ADOPTED,adoptedBacklog=newest)
        state["scopeIntake"]=cutoff
        try:
            store.append(tip,state)
            return cutoff
        except Conflict:
            continue
    raise Conflict("scope intake ownership changed during registration")


def observe_scope(binding,row,*,read=query):
    issue=row["issue"]
    tracker=binding["project"]["tracker"]
    from .tracker import project_spelling
    reply=project_spelling(binding,read(["api","graphql","-f","query="+SCOPE,"-f","item="+row["item"],"-f","status="+tracker["statusField"],
                "-f","iteration="+tracker.get("iterationField","Iteration")]))
    item=reply["data"]["node"]
    if (reply.get("errors") or not item or item["isArchived"] or item["id"]!=row["item"] or item["project"]["id"]!=row["project"]
            or (item["status"] or {}).get("name")!=row["status"] or (item["iteration"] or {}).get("iterationId")!=row["iteration"]):
        raise Refused("selected Task changed project, iteration or status")
    task=item["content"]
    parent=task.get("parent") or {}
    if (task["repository"]["nameWithOwner"].casefold()!=binding["slug"].casefold()
            or task["state"]!="OPEN" or (task["issueType"] or {}).get("name")!="Task" or task["number"]!=issue
            or parent.get("number")!=row["parent"] or parent.get("repository",{}).get("nameWithOwner","").casefold()!=binding["slug"].casefold()):
        raise Refused("selected Task or parent changed during scope registration")
    parser=runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/criteria.py"))
    criteria=parser["parse"](task["body"])
    if not criteria or [item["number"] for item in criteria]!=list(range(1,len(criteria)+1)):
        raise RepairCriteriaMissing("scope registration needs each written criterion in numbered order")
    return task,[item["text"] for item in criteria]


class _Intake:
    """One registration pass: the project, the queue, the cutover and the collaborators the pass may call."""
    refresh_pr=None
    blockers=None
    repair=None
    seated=frozenset()
    hold_later=None
    put_off=()

    def passes(self,issue,reason):
        """Remember why selection moved past a Task, for the selection log."""
        self.passed.append((issue,reason))
    initial={}

    def __init__(self,**fields):
        self.unreadable={}
        self.unready=[]
        self.passed=[]
        self.__dict__.update(fields)


def import_finished_merge(ctx):
    """Import the first finished task whose merged PR the journal can verify; None when there is none."""
    for issue in ctx.queue.get("finished",[]):
        if issue in ctx.claimed or str(issue) not in ctx.receipts:
            continue
        inventory = ctx.inspect(ctx.binding,issue)
        if inventory["next"] != "verify-landed-task":
            continue
        merged = next(p for p in inventory["pulls"] if p["state"] == "MERGED")
        _, state = ctx.store.read()
        check_epoch(state,ctx.epoch)
        if not ctx.enabled() or state["owner"]["machine"] != ctx.cfg["machine"]:
            raise Refused("merge import lost its current project owner")
        try:
            receipt = ctx.import_merge(ctx.store,ctx.cfg["machine"],ctx.binding,issue,merged["pr"],merged["head"])
        except Refused:
            continue
        return dict(next="imported-merge",issue=issue,pr=merged["pr"],head=merged["head"],status=receipt["status"])
    return None


def delivery_fields(cutoff,receipt,pull,task,issue):
    """Record how far an existing PR's delivery got, and whether it predates the cutover and may be verified."""
    delivery = pull["delivery"]
    if eligible(pull) and task.get("createdAt") and pull.get("createdAt"):
        cutoff_time = datetime.fromisoformat(cutoff["since"])
        receipt["verifyCompletion"] = (issue<=cutoff["issue"] and all(
            datetime.fromisoformat(at.replace("Z","+00:00"))<=cutoff_time
            for at in (task["createdAt"],pull["createdAt"])))
    if pull.get("planGate"):
        receipt["planGate"] = pull["planGate"]
    receipt["delivery"] = dict(missingQa=delivery["missingQa"], qaWithoutExactHead=delivery["qaWithoutExactHead"],
                               openThreads=len(delivery["unresolved"]), checks=delivery["checkRollup"],
                               reviewedHead=delivery["reviewedHead"], draft=delivery["draft"],
                               **({"mergeable":delivery["mergeable"]} if delivery.get("mergeable") else {}))


NO_ITERATION="9999-12-31"


def stamp_iterations(store,epoch,enabled,queue):
    """Give every record of the journal that names no iteration the start of the one its Task is in on the board, so
    the Tasks that wait for a seat stand in iteration order from the first board read after a release that knows
    the order. True when something was written. Records the board does not list are left as they are: they come
    last. The day the earliest open iteration starts is noted for the seat admission, in this process
    (director.WORKING) and in the journal (boardOrder) for the next one."""
    starts=queue.get("starts")
    if not starts:
        return False
    placed={row["issue"]:row.get("iteration") for field in ("others","existing","issues") for row in queue.get(field,[])}
    for _ in range(4):
        tip,state=store.read()
        if not state or state.get("epoch")!=epoch or not enabled():
            return False
        from . import director
        director.WORKING[state.get("project")]=starts.get(queue.get("iteration"))
        director.BOARD[state.get("project")]={issue:starts.get(found) or NO_ITERATION for issue,found in placed.items()}
        found=[(int(key),record) for field in ("tasks","migrationInventory") for key,record in state.get(field,{}).items()
               if "iterationStart" not in record and key.isdigit() and int(key) in placed]
        working=starts.get(queue.get("iteration"))
        known=(state.get("boardOrder") or {}).get("working")==working
        if not found and known:
            return False
        for issue,record in found:
            record["iterationStart"]=starts.get(placed[issue]) or NO_ITERATION
        if not known:
            # Kept in the journal: a broker that has just started knows the earliest open iteration before it has
            # read the board itself, so a restart is no moment for a later iteration to take a seat first.
            state["boardOrder"]=dict(working=working,at=int(time.time()))
        try:
            store.append(tip,state)
            return True
        except Conflict:
            continue
    return False


def iteration_start(queue,row):
    """What a record keeps of its iteration: the day it starts, which orders the Tasks that wait for a seat
    (director.wait_order). Nothing when the board's iterations were not read; a Task in no iteration comes last."""
    starts=(queue or {}).get("starts")
    if not starts:
        return {}
    return dict(iterationStart=starts.get((row or {}).get("iteration")) or NO_ITERATION)


def inventory_receipt(ctx,row,task,criteria,inventory,report):
    """The migration receipt for one observed Task, and its open PR when it resumes one."""
    issue=row["issue"]
    receipt=dict(row=row,next=inventory["next"],evidence=report,observedAt=int(ctx.clock()),
                 criteriaDigest=hashlib.sha256(canonical(criteria)).hexdigest(),**iteration_start(ctx.queue,row))
    pull=None
    if inventory["next"]=="resume-existing-pr":
        pull=next(p for p in inventory["pulls"] if p["state"]=="OPEN")
        receipt.update(pr=pull["pr"],head=pull["head"],minimumSpent={
            stage:max((r["minimumSpent"][stage] for r in pull.get("planRecords",[])),default=0) for stage in ("plan","conformance")})
        if "delivery" in pull:
            delivery_fields(ctx.cutoff,receipt,pull,task,issue)
    return receipt,pull


def carry_history(receipt,previous,inventory,pull,state,issue):
    """Fold the previous receipt's spent reviews and registration into the new one and record native plan history."""
    if inventory.get("planRecords"):
        receipt["minimumSpent"]={stage:max(r["minimumSpent"][stage] for r in inventory["planRecords"])
                                 for stage in ("plan","conformance")}
    if previous.get("minimumSpent"):
        measured=receipt.get("minimumSpent",{})
        receipt["minimumSpent"]={stage:max(previous["minimumSpent"].get(stage,0),measured.get(stage,0))
                                 for stage in previous["minimumSpent"].keys() | measured.keys()}
    if "registration" in previous:
        receipt["registration"]=previous["registration"]
    # Since when the pull request is known here: where it stands among the Tasks that wait for a seat.
    first=previous.get("firstObservedAt") or previous.get("observedAt") or receipt.get("observedAt")
    if first:
        receipt["firstObservedAt"]=first
    if previous.get("securityFindings"):
        receipt["securityFindings"]=previous["securityFindings"]
    if previous.get("securityReview") and previous["securityReview"].get("head")==receipt.get("head"):
        receipt["securityReview"]=previous["securityReview"]
    if previous.get("completionBase") and previous.get("head")==receipt.get("head"):
        receipt["completionBase"]=previous["completionBase"]
    if previous.get("gateRechecked") and previous.get("head")==receipt.get("head"):
        receipt["gateRechecked"]=previous["gateRechecked"]
    if previous.get("ownerTurns"):
        receipt["ownerTurns"]=previous["ownerTurns"]
    # What the Governor ruled stays with the pull request when it is measured again. Without it the referral a
    # ruling decided parks the head again, and the same case is carried out over and over.
    # The files a ruling added to the repair scope stay granted too: without them the next developer is held to the
    # scope the ruling widened and can only refer the same files again.
    for name in ("governorRulings","ruledReferral","seatYields","scopeGrants"):
        if name in previous:
            receipt[name]=previous[name]
    if previous.get("slotYielded") and previous.get("slotWait")==previous["slotYielded"] and "slotWait" not in receipt:
        # A seat that yielded stays yielded when the pull request is measured again.
        receipt.update(slotWait=previous["slotWait"],slotYielded=previous["slotYielded"])
    elif previous.get("slotWait") and "slotWait" not in receipt and inventory["next"]=="resume-existing-pr":
        # So does the place of one that was resumed and waits for a free team slot: a measurement between its
        # selection and its seat must not send it behind every Task that gave up a seat later.
        receipt.update(slotWait=previous["slotWait"],**({"slotResumed":True} if previous.get("slotResumed") else {}))
    if previous.get("governorBinding") and previous["governorBinding"].get("head")==receipt.get("head"):
        receipt["governorBinding"]=previous["governorBinding"]
    if previous.get("ownerDecision"):
        receipt["ownerDecision"]=previous["ownerDecision"]
        from .owner_park import parked,resume_turns
        if not parked(receipt):
            # The head moved while the PR waited for its owner: the park ends with fresh turns.
            resume_turns(state,issue,receipt)
    if inventory["next"]=="resume-existing-pr":
        from .review_repair import rejection_for_assignment
        rejection = rejection_for_assignment(state, dict(receipt, issue=issue))
        if rejection:
            receipt["trainRejection"] = rejection
        from .plan_history import include_native
        include_native(state,issue,pull.get("planRecords",[]))
    elif inventory.get("planRecords"):
        from .plan_history import include_native
        include_native(state,issue,inventory["planRecords"])


def record_scope_conflicts(receipt,state,records):
    conflicts=[dict(row["scopeRecovery"],blob=row["blob"],path=row["path"]) for row in records if row.get("scopeRecovery")]
    if conflicts:
        receipt.update(scopeRecovery=conflicts,decisionOwner=state["owner"])
        if any(row["history"] not in state.get("planHistoryDecisions",{}) for row in conflicts):
            receipt["next"]="resolve-inconsistent-plan-history"


def reconcile_scope(ctx,row,task,criteria):
    """Record the migration receipt for a Task that already has delivery work, or ask for a fresh selection."""
    issue=row["issue"]
    inventory=ctx.inspect(ctx.binding,issue)
    from .native_review_worker import apply_adopted_verdict
    for candidate in inventory["pulls"]:
        if candidate["state"]=="OPEN":
            apply_adopted_verdict(ctx.initial,issue,candidate)
    if ctx.refresh_pr and (inventory["next"]!="resume-existing-pr" or not any(
            p["state"]=="OPEN" and (issue,p["pr"],p["head"])==ctx.refresh_pr for p in inventory["pulls"])):
        return dict(next="refresh-selection",issue=issue)
    if (inventory["node"]!=task["id"] or inventory["state"]!=task["state"]
            or len(inventory["pulls"])!=task["closedByPullRequestsReferences"]["totalCount"] or ctx.observe(ctx.binding,row)!=(task,criteria)):
        return dict(next="refresh-selection",issue=issue)
    report=save_bytes(Path(ctx.cfg["witness"]).with_suffix(".scope-evidence"),canonical(dict(row=row,scope=task,inventory=inventory)))
    receipt,pull=inventory_receipt(ctx,row,task,criteria,inventory,report)
    for turn in range(8):
        with held_after(ctx.store,turn):
            try:
                return publish_inventory(ctx,issue,inventory,pull,dict(receipt))
            except Conflict:
                continue
    raise Conflict("scope observation lost its journal revision")


def publish_inventory(ctx,issue,inventory,pull,receipt):
    """Journal the migration receipt unless ownership, the signed native review or the Task's state moved."""
    pull=pull or {}
    tip,state=ctx.store.read()
    check_epoch(state,ctx.epoch)
    if not ctx.enabled() or state["owner"]["machine"]!=ctx.cfg["machine"] or ctx.binding["slug"]!=state["project"]:
        raise Refused("migration lost its current project owner")
    previous=state.get("migrationInventory",{}).get(str(issue),{})
    review_key=f"{issue}/conformance"
    signed=ctx.initial.get("nativeReviewWorkers",{}).get(review_key)
    if (state.get("nativeReviewWorkers",{}).get(review_key)!=signed or
            (signed and ctx.initial["actions"][signed]!=state["actions"].get(signed))):
        return dict(next="refresh-selection",issue=issue)
    from .scope_reconciliation import pending_scope
    if pending_scope(state,issue):
        return dict(next="reconcile-task-scope",issue=issue)
    if (previous!=ctx.receipts.get(str(issue),{}) or str(issue) in state.get("tasks",{})
            or str(issue) in state.get("landedTasks",{})):
        return dict(next="refresh-selection",issue=issue)
    carry_history(receipt,previous,inventory,pull,state,issue)
    records=pull.get("planRecords",[]) if inventory["next"]=="resume-existing-pr" else inventory.get("planRecords",[])
    record_scope_conflicts(receipt,state,records)
    state.setdefault("migrationInventory",{})[str(issue)]=receipt
    ctx.store.append(tip,state)
    return dict(issue=issue,**{k:v for k,v in receipt.items() if k!="row"})


_SKIP,_STOP = object(),object()

# What one candidate's measurement may raise without ending the pass. Only the lack of a free seat does that.
UNMEASURED=(Refused,Conflict,OSError,subprocess.SubprocessError,KeyError,TypeError,ValueError,RuntimeError)


def measured(ctx,issue,measure):
    """What measuring ONE candidate answers, or None when it could not be measured. A candidate that raises is passed
    over in this pass and said once with its reason (ctx.passes): the queue head and the next candidates are still
    offered the free seat. Only CapacityFull, no seat free, ends the pass."""
    from .broker import CapacityFull
    try:
        return measure()
    except CapacityFull:
        raise
    except UNMEASURED as error:
        ctx.passes(issue,f"could not be measured in this pass ({fault(error)}: {' '.join(str(error).split())[:160]})")
        return None


def admit_sibling(ctx,row,task,criteria,sibling):
    """A later sibling Task that can join this start group: (sibling, task, criteria), or _SKIP or _STOP. A sibling
    that cannot be measured joins no group (_SKIP); the selected Task still starts."""
    if sibling==row:
        return (row,task,criteria)
    found=measured(ctx,sibling["issue"],lambda:measure_sibling(ctx,row,task,criteria,sibling))
    return _SKIP if found is None else found


def measure_sibling(ctx,row,task,criteria,sibling):
    if sibling==row:
        return (row,task,criteria)
    number=sibling["issue"]
    if number in ctx.claimed:
        return _SKIP
    if holds_backlog(ctx.binding) and number<=ctx.cutoff["issue"]:
        return _STOP
    try:
        body,written=ctx.observe(ctx.binding,sibling)
    except RepairCriteriaMissing:
        return _STOP
    if body["closedByPullRequestsReferences"]["totalCount"] or predates(ctx,number,body["createdAt"]):
        return _STOP
    try:
        startable=(ctx.coverage(number)["ready"] if ctx.coverage and number>adopted_until(ctx.cutoff,ctx.binding)
                   else ctx.ready(ctx.binding["root"],number))
    except Conflict:
        startable=False
    except Refused as error:
        from .broker import CapacityFull
        if isinstance(error,CapacityFull):
            raise
        # A sibling whose readiness could not be measured joins no group; the selected Task still starts.
        startable=False
    if not startable:
        return _SKIP
    try:
        confirmed=ctx.observe(ctx.binding,sibling)
    except RepairCriteriaMissing:
        return _STOP
    if confirmed!=(body,written):
        return _STOP
    return (sibling,body,written)


def start_group(ctx,row,task,criteria):
    """The Tasks to register together: the selected one, plus same-parent siblings while capacity allows."""
    issues=ctx.queue["issues"]
    slots=free_slots(ctx.store.read()[1],ctx.capacity,row["issue"])
    position=issues.index(row)
    previously_waiting={review["issue"] for review in ctx.pending if review.get("next")=="await-requirement-review"}
    earlier=[]
    for previous in reversed(issues[:position]):
        if previous.get("parent")!=row.get("parent") or previous["status"] not in STARTABLE:
            break
        if previous["issue"] in previously_waiting:
            earlier.append(previous)
    candidates=[]
    for sibling in [*reversed(earlier),*issues[position:]]:
        if len(candidates)>=slots or sibling.get("parent")!=row.get("parent") or sibling["status"] not in STARTABLE:
            break
        found=admit_sibling(ctx,row,task,criteria,sibling)
        if found is _STOP:
            break
        if found is not _SKIP:
            candidates.append(found)
    if len(candidates)<slots and not any(selected==row for selected,_,_ in candidates):
        candidates.append((row,task,criteria))
    return candidates


def held_after(store,turn):
    """The journal's writer hold for a write that already lost a turn, so the next read and write cannot lose
    another to this host's other writers; nothing for the first turn."""
    from contextlib import nullcontext
    hold=getattr(store,"hold",None)
    return hold() if turn and hold else nullcontext()


def register_candidates(ctx,issue,candidates):
    """Begin each candidate Task in the journal under the cutover and ownership checks; the first receipt or None.
    A registration that lost the journal to another writer is made again here, on the journal as it then reads:
    the selection that chose these candidates is not run again for it."""
    for turn in range(4):
        with held_after(ctx.store,turn):
            try:
                return register_once(ctx,issue,candidates)
            except Conflict:
                if turn==3:
                    raise


def register_once(ctx,issue,candidates):
    cfg,binding,epoch,origin,capacity = ctx.cfg,ctx.binding,ctx.epoch,ctx.origin,ctx.capacity
    tip,state=ctx.store.read()
    check_epoch(state,epoch)
    if (not ctx.enabled() or state.get("scopeIntake")!=ctx.cutoff or state["owner"]["machine"]!=cfg["machine"]
            or binding["slug"]!=state["project"]):
        raise Refused("scope registration lost its cutover or project owner")
    if origin and any(t.get("registrationOrigin")==origin for t in state.get("tasks",{}).values()):
        return dict(next="refresh-selection",issue=issue)
    limit=free_slots(state,capacity,issue) if capacity else 1
    registered=[]
    for selected,body,written in candidates[:limit]:
        number=selected["issue"]
        if str(number) in state.get("tasks",{}) or str(number) in state.get("landedTasks",{}):
            return dict(next="refresh-selection",issue=number)
        paths=declared_files(body.get("body",""))
        try:
            if paths:
                check_files(binding,state,number,paths)
        except LaunchHeld:
            continue
        observation=dict(project=binding["slug"],iteration=ctx.queue["iteration"],row=selected,scope=body)
        evidence=save_bytes(Path(cfg["witness"]).with_suffix(".scope-evidence"),canonical(observation))
        begin_task(state,number,written)
        entry=state["tasks"][str(number)]
        if paths:
            entry["declaredFiles"]=paths
        if origin:
            entry["registrationOrigin"]=str(uuid.uuid5(uuid.NAMESPACE_URL,f"{origin}/{number}")) if registered else origin
        entry.update(iteration_start(ctx.queue,selected))
        if capacity:
            entry["slotEpoch"]=epoch
            entry["startGroup"]=origin
            entry["groupOrder"]=len(registered)
        entry.update(scope_evidence=evidence,historyBaseline=history_baseline({"newTask":True}),
                     resourceAssessment="await-draft",resources=dict(files=paths,sql=False,heavy=False))
        registered.append(dict(next="dispatch",issue=number,iteration=ctx.queue["iteration"],scope=evidence))
    if registered:
        ctx.store.append(tip,state)
        return registered[0]
    return None


def unready_gaps(ctx,issue):
    """Why the Task cannot start, in the words of its readiness check (read again only for the Tasks being reported)."""
    if issue in ctx.unreadable:
        return [dict(issue=issue,reason=ctx.unreadable[issue])]
    if ctx.ready is not ready_in_checkout:
        return [dict(issue=issue,reason="the Task's readiness check failed")]
    try:
        return task_readiness(ctx.binding["root"],issue,ancestors=True)["gaps"]
    except Exception as error:
        return [dict(issue=issue,reason=str(error) or fault(error))]


class Measure:
    """What measuring one queued Task found: done with a result (or None, passed over) or ready to be registered."""
    def __init__(self,done,result=None,task=None,criteria=None):
        self.done,self.result,self.task,self.criteria=done,result,task,criteria


def consider_row(ctx,row):
    """Measure one queued Task and, when it can start, register it: a result to return, or None to move on."""
    found=measure_row(ctx,row)
    return found.result if found.done else hand_out_row(ctx,row,found.task,found.criteria)


def measure_row(ctx,row):
    """Measure one queued Task up to its registration: its readiness and Requirement review, or the delivery it
    already has. Changes nothing that selection decides with."""
    issue=row["issue"]
    if issue in ctx.seated:
        # Its lead is at work in this epoch: selecting it again starts nothing and hides the next startable Task.
        ctx.passes(issue,"its team is already at work")
        return Measure(True)
    try:
        try:
            task,criteria=ctx.observe(ctx.binding,row)
        except RepairCriteriaMissing as problem:
            # Criteria written without their numbers are a description in the wrong form, not a reason to skip the
            # Task: the process numbers them through the registered issue writer and reads the Task again. A
            # description that needs judgment goes to the business analyst, and the Task is passed over meanwhile.
            if not ctx.repair or not ctx.repair(ctx.binding,issue,str(problem)):
                raise
            task,criteria=ctx.observe(ctx.binding,row)
    except Refused as error:
        # One Task that cannot be read as written never stops the queue. It is reported and the next Task is tried.
        ctx.unreadable[issue]=str(error)
        ctx.unready.append(issue)
        ctx.passes(issue,str(error))
        return Measure(True)
    # Only a Task that already has a pull request carries earlier delivery to reconcile. Backlog that existed
    # before the project joined the process starts like any other Task.
    # A Task returned as Not Ready that has no pull request has nothing to resume: its team starts it like new work
    # and addresses the recorded findings first.
    returned_unstarted=(row["status"]=="Not Ready" and task["closedByPullRequestsReferences"]["totalCount"]==0
                        and not predates(ctx,issue,task["createdAt"]))
    if not returned_unstarted and (predates(ctx,issue,task["createdAt"]) or row["status"] not in STARTABLE
            or task["closedByPullRequestsReferences"]["totalCount"]!=0):
        previous=ctx.receipts.get(str(issue),{})
        from .owner_park import parked
        if parked(previous) and previous.get("row")==row and not ctx.refresh_pr:
            # An existing PR that waits for its owner is passed over until its head or its row moves.
            waited="the process" if previous["ownerDecision"].get("governor") else "its owner"
            ctx.passes(issue,f"PR #{previous.get('pr')} waits for {waited} ({previous['ownerDecision'].get('reason')})")
            return Measure(True)
        if ctx.origin and row["status"]=="Not Ready" and needs_qa_dispatch(ctx.initial,issue,previous):
            return Measure(True,reconcile_scope(ctx,row,task,criteria))
        if task["closedByPullRequestsReferences"]["totalCount"] and (
                ctx.refresh_pr or previous.get("row")!=row or (issue==ctx.repair_issue and row["status"]=="Not Ready")):
            return Measure(True,reconcile_scope(ctx,row,task,criteria))
        ctx.legacy.append(issue)
        ctx.passes(issue,"its earlier delivery was already measured and nothing about it changed" if previous
                   else "it has earlier delivery history to reconcile")
        return Measure(True)
    # Tasks that existed when the project first started are adopted on their written readiness alone; later Tasks
    # also need the Requirement review that the board policy asks for.
    adopted=issue<=adopted_until(ctx.cutoff,ctx.binding)
    if not ctx.coverage or adopted:
        try:
            startable=ctx.ready(ctx.binding["root"],issue)
        except Refused as error:
            # A readiness check that could not run for one Task never ends the selection: the next Task is tried.
            ctx.unreadable[issue]=str(error)
            startable=False
        if not startable:
            from .tracker import ANCESTOR_ONLY,unready_words
            if (str(ctx.binding.get("root")),issue) not in ANCESTOR_ONLY or issue in ctx.unreadable:
                ctx.unready.append(issue)
            # A Task that only waits on a blocked Requirement or Feature is not defective: it is passed over.
            ctx.passes(issue,ctx.unreadable.get(issue) or unready_words(ctx.binding.get("root"),issue))
            return Measure(True)
    if ctx.coverage and not adopted:
        try:
            review=ctx.coverage(issue)
        except Conflict as busy:
            # The journal was busy while this Task's Requirement review was sent: the Task is passed over in this
            # pass, and the queue and the next candidates are still offered the seat. The review is sent again.
            ctx.passes(issue,f"its Requirement review could not be sent: {' '.join(str(busy).split())[:120]}")
            return Measure(True)
        if not review["ready"]:
            ctx.pending.append(review)
            gaps="; ".join(str(gap.get("reason")) for gap in review.get("gaps",[])[:2])
            ctx.passes(issue,f"{review.get('next')}"+(f" ({gaps or review.get('waits')})" if gaps or review.get("waits") else ""))
            return Measure(True)
    return Measure(False,None,task,criteria)


def hand_out_row(ctx,row,task,criteria):
    """Register a measured Task that can start: its team group, or None when a file it declares is claimed."""
    issue=row["issue"]
    latest=ctx.observe(ctx.binding,row)
    if latest!=(task,criteria):
        # Readiness writes the default lane onto a Task that has none. That is the process's own edit: the Task is
        # taken as it now reads, with the same criteria, and the selection is not thrown away for it.
        changed={key for key in set(task)|set(latest[0]) if task.get(key)!=latest[0].get(key)}
        if (latest[1]!=criteria or changed-{"body","updatedAt"} or "- Lane: " in (task.get("body") or "")
                or "- Lane: " not in (latest[0].get("body") or "")):
            return dict(next="refresh-selection",issue=issue)
        task=latest[0]
    grouped=ctx.capacity and ctx.origin and row in ctx.queue["issues"]
    candidates=start_group(ctx,row,task,criteria) if grouped else [(row,task,criteria)]
    registered=register_candidates(ctx,issue,candidates)
    if registered is None:
        ctx.passes(issue,"a file it declares is claimed by work under way")
    return registered


def open_blockers(binding,issue,*,report=None):
    """The open Tasks of this repository that the tracker records as blocking the Task."""
    from .blockers import blocker_report
    try:
        edges=(report or blocker_report)(binding,issue)["relationships"]
    except (Refused,OSError,KeyError,TypeError,ValueError,subprocess.SubprocessError):
        return []
    return [edge["number"] for edge in edges if edge["state"]=="open" and edge["type"]=="Task"
            and edge["repository"].casefold()==binding["slug"].casefold()]


def work_blockers(ctx,row,seen):
    """A Task that fails readiness while another Task blocks it puts that blocker first, wherever the blocker sits
    on the board. The blocked Task follows on a later selection, once its blocker is delivered."""
    issue=row["issue"]
    held=issue in ctx.unready or any(review.get("issue")==issue and review.get("next")=="correct-task-readiness"
                                     for review in ctx.pending)
    if not ctx.blockers or not held:
        return None
    rows={found["issue"]:found for found in [*ctx.queue.get("others",[]),*ctx.queue["issues"]]}
    for number in ctx.blockers(ctx.binding,issue):
        if number in seen or number in ctx.claimed or number not in rows:
            continue
        if ctx.hold_later and ctx.hold_later(rows[number]):
            # A blocker of a later iteration waits until the earliest open one was offered the seat.
            ctx.put_off.append(rows[number])
            continue
        seen.add(number)
        result=measured(ctx,number,lambda:consider_row(ctx,rows[number]) or work_blockers(ctx,rows[number],seen))
        if result:
            return result
    return None


SELECTION_LOG={}
PASSED={}


def passed_over(binding):
    """{Task: why} for each Task the project's last own selection moved past."""
    return dict(PASSED.get(binding.get("slug"),{}))



def selection_log(ctx,result,*,emit=None):
    """Say what selection decided: the Task it selected and its route, and each Task it moved past and why.
    The same decision is said once, however often selection runs."""
    queue=ctx.queue
    if queue.get("filtered") or ctx.refresh_pr:
        # A selection narrowed to named Tasks is a repair or a refill of one Task, and one made to measure an existing
        # PR again is a readback: neither is the project's next choice, and neither is logged as one.
        return result
    rows={row["issue"]:row for field in ("others","existing","issues") for row in queue.get(field,[])}
    titles=queue.get("titles",{})
    def place(issue):
        found=rows.get(issue,{}).get("iteration",queue.get("iteration"))
        return titles.get(found) or found or "the backlog"
    lines=[]
    if result.get("issue") is not None and result.get("next") not in {None,"refresh-selection"}:
        lines.append(f"Selected #{result['issue']} from {place(result['issue'])}: {result['next']}")
    else:
        lines.append(f"Selected nothing: {result.get('next')}"+(f" ({result['reason']})" if result.get("reason") else ""))
    lines.extend(f"Passed over #{issue}: {reason}" for issue,reason in ctx.passed[:20])
    if len(ctx.passed)>20:
        lines.append(f"Passed over {len(ctx.passed)-20} more Tasks")
    key=ctx.binding.get("slug")
    PASSED[key]=dict(ctx.passed)
    # The project's own selection ran to its end: the earliest open iteration was offered the free seat.
    from . import director
    director.OFFERED[key]=time.time()
    if SELECTION_LOG.get(key)!=lines:
        SELECTION_LOG[key]=lines
        for line in lines:
            (emit or (lambda text:print(text,file=sys.stderr,flush=True)))(line)
    return result


def settle_scan(ctx):
    """What to report once no queued Task registered: a stale receipt refresh, legacy history, pending reviews or idle."""
    queue,claimed,receipts = ctx.queue,ctx.claimed,ctx.receipts
    refreshable=[row for row in [*queue.get("existing",[]),*queue["issues"]]
                 if row["issue"] not in claimed and receipts.get(str(row["issue"]),{}).get("pr")]
    if refreshable:
        row=min(refreshable,key=lambda item:receipts[str(item["issue"])].get("observedAt",0))
        if ctx.clock()-receipts[str(row["issue"])].get("observedAt",0)>=300:
            # A refresh that cannot be read is passed over like any measurement: what is left to report is still reported.
            refreshed=measured(ctx,row["issue"],lambda:reconcile_scope(ctx,row,*ctx.observe(ctx.binding,row)))
            if refreshed is not None:
                return refreshed
    if ctx.legacy:
        return dict(next="reconcile-existing-task-history",iteration=queue["iteration"],count=len(ctx.legacy),issues=ctx.legacy[:5])
    if ctx.unready:
        return dict(next="correct-task-readiness",iteration=queue["iteration"],count=len(ctx.unready),
                    items=[dict(issue=issue,gaps=unready_gaps(ctx,issue)) for issue in ctx.unready[:5]])
    if ctx.pending:
        return dict(next="await-requirement-review",iteration=queue["iteration"],count=len(ctx.pending),items=ctx.pending[:5])
    return dict(next="no-eligible-task",iteration=queue["iteration"])


def needs_qa_dispatch(state,issue,inventory):
    delivery=inventory.get("delivery",{})
    if (not inventory.get("pr") or delivery.get("checks")!="SUCCESS"
            or not (delivery.get("missingQa") or delivery.get("qaWithoutExactHead"))):
        return False
    history=state["stages"].get(f"{issue}/qa",[])
    available=inventory.get("registration",{}).get("historyBaseline",{}).get("remaining",{}).get("qa",5)
    if len(history)>=available:
        return False
    if not history:
        return True
    previous=state["actions"][history[-1]]
    if previous.get("existingPr")==inventory["pr"] and previous.get("disposition")=="interrupted":
        return True
    return (previous.get("existingPr")==inventory["pr"] and previous.get("disposition")=="approved"
            and previous.get("inputHead")!=inventory.get("head"))


def register_selected(cfg,store,binding,queue,claimed,epoch,enabled,**options):
    """Select the project's next Task. A kept slot that this pass lent is said once the pass ended, with the Task
    that was selected for it."""
    lent,result=[],None
    try:
        result=select_next(cfg,store,binding,queue,claimed,epoch,enabled,lent=lent,**options)
        return result
    finally:
        taken=(result or {}).get("issue") if (result or {}).get("next") not in {None,"refresh-selection"} else None
        for number,reason in lent:
            print(f"Slot kept for #{number} lent to "+(f"#{taken}" if taken is not None else "the next Task selected")
                  +(f": {reason}" if reason.startswith("#") else f": #{number} is not startable ({reason})"),
                  file=sys.stderr,flush=True)


def _dict(value):
    return value if isinstance(value,dict) else {}


def _rows(queue,field):
    return [row for row in (queue.get(field) if isinstance(queue.get(field),list) else [])
            if isinstance(row,dict) and type(row.get("issue")) is int]


def digest(value):
    try:
        return hashlib.sha1(json.dumps(value,sort_keys=True,default=str).encode()).hexdigest()[:16]
    except (TypeError,ValueError):
        return "?"


def fact_inputs(row,receipts,issue):
    """What a fact was measured from: the row as the board gave it and the receipt the journal keeps for it. The
    fact is stale when either moved."""
    entry=_dict(_dict(receipts).get(str(issue)))
    return dict(row=digest(row),receipt=digest([entry.get("row"),entry.get("pr"),entry.get("head"),entry.get("ownerDecision")]))


def waiting(result):
    """A reconciled existing PR that still waits for its owner is never handed a team: the scan goes on."""
    from .owner_park import parked
    return bool(result) and result.get("next")=="resume-existing-pr" and parked(result)


WAITING=dict(kind="waiting")   # what a candidate whose existing PR waits for its owner answers: not a pick, yet it ends a scan


class Decision(tuple):
    """(pick or None, [(issue, reason)] passed over, [measurements] wanted, {issue: reason or None} loans). The lists
    selection reports from are attributes: unready, pending, legacy, unreadable, `events` (the loans in the order they were
    decided), `after` (the loans that end once the pick was handed out), `faults` (what in the record was skipped, in
    words) and `marks`: how many measurements were wanted
    when the walk got past the blockers ("past") and past the earliest open iteration ("offered")."""
    pick=property(lambda self:self[0])
    passed=property(lambda self:self[1])
    wanted=property(lambda self:self[2])
    loans=property(lambda self:self[3])

    def __new__(cls,pick,passed,wanted,loans,**extra):
        found=super().__new__(cls,(pick,passed,wanted,loans))
        found.unready,found.pending,found.legacy,found.unreadable,found.after,found.firm,found.marks,found.events,found.faults=[],[],[],{},[],None,{},[],[]
        found.__dict__.update(extra)
        return found


def decide(state,queue,claimed,capacity,now,*,own=False,blockers=False,refresh_pr=None,seated=(),tried=None,measured_now=(),known_working=None):
    """Which Task selection hands out next, decided from the recorded facts alone. It reads the state, the queue and the
    clock it is given and nothing else: it reads no file and no tracker, starts nothing and writes nothing (the
    `capacity` of the caller is never called). A candidate with no fresh fact (none, or one measured from a row or receipt that
    has moved since) is not startable ("not measured yet") and is returned in `wanted` for the act phase to measure; a fact
    the caller measured itself in this pass (`measured_now`) is fresh. A record that cannot be read is a reason for the
    candidate, or a named fault in `faults` that skips just that element; it is never an error.

    Two things differ on purpose from the loop this replaced (select_next_reference): the slot queue is read from the
    receipts as this pass's own measurements left them, so a slot-queued existing PR that the pass's re-measurement parks
    for its owner is not seated; and the stale-receipt refresh at the end of a pass does not measure a row that was
    reconciled in this pass again."""
    try:
        return _decide(state,queue,claimed,capacity,now,own,blockers,refresh_pr,seated,tried,measured_now,known_working)
    except Exception as error:
        text=f"decision failed on {fault(error)} {' '.join(str(error).split())[:160]}; nothing is selected this pass"
        return Decision(None,[(None,text)],[],{},faults=[text])


def _decide(state,queue,claimed,capacity,now,own,blockers,refresh_pr,seated,tried,measured_now,known_working):
    from .owner_park import parked
    from .question_hold import task_blockers
    from .director import slot_queue,teamed_issues
    state,queue=_dict(state),_dict(queue)
    claimed,seated,tried=set(claimed or ()),set(seated or ()),_dict(tried)
    measured_now=set(measured_now or ())
    facts,receipts,tasks,lent=(_dict(state.get(key)) for key in ("candidateFacts","migrationInventory","tasks","slotLent"))
    others,issues,existing=_rows(queue,"others"),_rows(queue,"issues"),_rows(queue,"existing")
    listed={row["issue"]:row for row in [*others,*issues]}
    starts=_dict(queue.get("starts"))
    working=starts.get(queue.get("iteration"))
    passed,wanted,loans,seen,put_rows,events=[],[],{},set(),[],[]
    out=Decision(None,passed,wanted,loans,events=events)
    def safe(what,call,default):
        # A part of the record that cannot be read is named and left out: the rest of the decision stands.
        try:
            return call()
        except Exception as error:
            out.faults.append(f"{what} could not be read ({fault(error)} {' '.join(str(error).split())[:120]}) and is ignored")
            return default
    def lend(number,reason):
        # What a slot kept for a blocker is lent for, or None when it is its own again; the events keep the order they were decided in.
        loans[number]=reason
        events.append((number,reason))
    hold=[own]
    def later(start):
        return working is not None and (start or NO_ITERATION)>working
    def behind(row):
        return later(starts.get(row.get("iteration")))
    def fresh(issue,row):
        fact=facts.get(str(issue))
        if not isinstance(fact,dict):
            return None
        if issue in measured_now:
            return fact
        if fact.get("kind") not in ("row","existing") or fact.get("inputs")!=fact_inputs(row,receipts,issue):
            return None
        return fact
    def listing(fact):
        # What a measurement found, kept for the reports that settle a pass.
        if fact.get("unready") is True:
            out.unready.append(fact["issue"])
        if fact.get("legacy") is True:
            out.legacy.append(fact["issue"])
        if fact.get("unreadable"):
            out.unreadable[fact["issue"]]=str(fact["unreadable"])
        if isinstance(fact.get("review"),dict):
            out.pending.append(fact["review"])
    def judge(row,kind):
        """(pick or WAITING or None, the fact it was judged by or None, whether the candidate was measured)."""
        issue=row["issue"]
        if issue in seated and kind=="row":
            # Its lead is at work in this epoch: selecting it again starts nothing and hides the next startable Task.
            passed.append((issue,"its team is already at work"))
            return None,None,True
        fact=fresh(issue,row)
        fact=dict(fact,issue=issue) if fact else None
        if issue in tried:
            if fact:
                listing(fact)
                if fact.get("reason") and not fact.get("waits"):
                    passed.append((issue,str(fact["reason"])))
            passed.append((issue,str(tried[issue])))
            return None,None,True
        if fact is None:
            wanted.append(dict(issue=issue,kind=kind,row=row))
            if out.firm is None:
                out.firm=list(events)    # the loans decided before the first candidate that is still to be measured
            passed.append((issue,"not measured yet"))
            return None,None,False
        if fact.get("startable") is True:
            return dict(kind=kind,issue=issue,row=row),fact,True
        if fact.get("reason") and not fact.get("waits"):
            passed.append((issue,str(fact["reason"])))
        listing(fact)
        return (WAITING if fact.get("waits") is True else None),fact,True
    def work_blockers(row,fact):
        # A Task that fails readiness while another Task blocks it puts that blocker first, wherever the blocker sits.
        if not blockers or not fact or fact.get("held") is not True or not isinstance(fact.get("blockedBy"),list):
            return None
        for number in fact["blockedBy"]:
            if type(number) is not int or number in seen or number in claimed or number not in listed:
                continue
            if hold[0] and behind(listed[number]):
                put_rows.append(listed[number])
                continue
            seen.add(number)
            found=visit(listed[number])
            if found:
                return found
        return None
    def visit(row,kind="row"):
        found,fact,_=judge(row,kind)
        return found or (work_blockers(row,fact) if kind=="row" else None)
    def blocker(number):
        # A Task that a held Task waits on starts before the other work of its iteration, a queued existing PR included.
        seen.add(number)
        start,asked=len(passed),len(out.pending)
        found,fact,known=judge(listed[number],"row")
        found=found or work_blockers(listed[number],fact)
        if found and found is not WAITING:
            out.after.append((number,None))
            return found
        if known:
            # It cannot be seated in this pass: its slot is lent to the next Task in the queue instead of sitting empty.
            review=out.pending[asked] if len(out.pending)>asked else {}
            lend(number,next((why for issue,why in passed[start:] if issue==number),None) or review.get("next") or "not ready")
        return None
    def of_later(number):
        record=_dict(tasks.get(str(number)))
        day=known_working
        return bool(record) and day is not None and str(record.get("iterationStart") or NO_ITERATION)>day
    def queued(after):
        # An existing pull request that waits for a free team slot is next in its turn: no measurement is owed to it.
        for number in safe("the slot queue",lambda:slot_queue(state,now),[]) if own else ():
            entry=_dict(receipts.get(str(number)))
            if (number not in claimed and str(number) not in tasks and later(entry.get("iterationStart"))==after
                    and entry.get("next")=="resume-existing-pr" and not parked(entry)):
                result={key:value for key,value in entry.items() if key!="row"}
                result["issue"]=number
                return dict(kind="queued",issue=number,result=result)
    def rows(after):
        for row in issues:
            if row["issue"] in claimed or row["issue"] in seen or later(starts.get(row.get("iteration")))!=after:
                continue
            seen.add(row["issue"])
            found=visit(row)
            if found and found is not WAITING:
                return found
    def finish(pick):
        if pick and pick.get("kind")=="queued":
            # A queued PR is next before the existing ones are walked: what this pass already could not measure of them is still said.
            said={number for number,_ in passed}
            passed.extend((number,str(why)) for number,why in tried.items() if number not in said)
        done=Decision(pick,passed,wanted,loans,events=events)
        done.__dict__.update(unready=out.unready,pending=out.pending,legacy=out.legacy,unreadable=out.unreadable,
                             after=out.after,firm=out.firm,marks=out.marks,faults=out.faults)
        return done
    waited=safe("the Tasks a held Task waits on",lambda:task_blockers(state),[])
    for key in lent:
        if not str(key).isdigit():
            out.faults.append(f"the lent slot {key!r} is not a Task number and is ignored")
    if own:
        for number in spent_loans(state,waited):
            # Nothing waits on it any more, or it is delivered: the record of its lent slot goes with its reason.
            lend(number,None)
    put_off,registered=[],[]
    teamed=safe("the teams at work",lambda:teamed_issues(state),set()) if own else set()
    for number in waited:
        if number in listed and number not in claimed and number not in seen:
            if own and behind(listed[number]):
                put_off.append(number)
                continue
            found=blocker(number)
            if found:
                return finish(found)
        elif number not in listed and number not in claimed and own:
            # A blocker the project's own queue does not list cannot be selected at all: it keeps no slot empty.
            lend(number,"it is not in the selection queue")
        elif str(number) in tasks and own:
            held=_dict(_dict(state.get("taskRecovery")).get(str(number))).get("admissionHold")
            if held and number not in teamed:
                lend(number,"its launch is held: "+str(held)[:160])
            elif of_later(number) and number not in teamed:
                registered.append(number)
            elif not held and str(number) in lent:
                lend(number,None)
    if put_off or registered:
        name=_dict(queue.get("titles")).get(queue.get("iteration")) or "the earliest open iteration"
        for number in [*put_off,*registered]:
            if str(number) not in lent:
                lend(number,f"#{number} belongs to a later iteration and {name} is offered the seat first")
    out.marks["past"]=len(wanted)     # the blockers are done: the pass goes on to the rest of the queue
    out.marks["pastEvents"]=len(events)
    found=queued(False)
    if found:
        return finish(found)
    for row in existing:
        issue=row["issue"]
        if issue not in claimed and (_dict(receipts.get(str(issue))).get("row")!=row or issue in measured_now):
            found,_,_=judge(row,"existing")
            if found and found is not WAITING:
                return finish(found)
    found=rows(False)
    if found:
        return finish(found)
    # Nothing of the earliest open iteration can start now: the later blockers come first among the later work.
    hold[0]=False
    out.marks["offered"]=len(wanted)     # the earliest open iteration was offered the seat
    for number in put_off:
        if number not in seen:
            found=blocker(number)
            if found:
                return finish(found)
    for row in list(put_rows):
        if row["issue"] not in seen and row["issue"] not in claimed:
            seen.add(row["issue"])
            found=visit(row)
            if found and found is not WAITING:
                return finish(found)
    found=queued(True) or rows(True)
    return finish(found)


def _json_safe(value):
    return json.loads(json.dumps(value,default=str))


def measure_candidate(ctx,want):
    """Measure one wanted candidate and keep what was found as its fact for the rest of this pass: the act phase's only way
    to learn. Nothing is written to the journal."""
    issue,row,kind=want["issue"],want["row"],want["kind"]
    marks=(len(ctx.passed),len(ctx.pending),len(ctx.unready),len(ctx.legacy))
    def fact_of(found):
        review=ctx.pending[marks[1]] if len(ctx.pending)>marks[1] else None
        unready=len(ctx.unready)>marks[2]
        legacy=len(ctx.legacy)>marks[3]
        reason=next((why for number,why in reversed(ctx.passed[marks[0]:]) if number==issue),"")
        startable=found is not None and ((not found.done) or (found.result is not None and not waiting(found.result)))
        return dict(kind=kind,startable=startable,reason="" if startable else reason,blockedBy=[],measuredAt=int(ctx.clock()),
                    held=unready or bool(review and review.get("next")=="correct-task-readiness"),unready=unready,legacy=legacy,
                    unreadable=ctx.unreadable.get(issue),waits=bool(found and found.done and found.result is not None and not startable),
                    review=_json_safe(review) if review else None,inputs=fact_inputs(row,ctx.receipts,issue))
    try:
        if kind=="existing":
            found=Measure(True,reconcile_scope(ctx,row,*ctx.observe(ctx.binding,row)))
        else:
            found=measure_row(ctx,row)
    except Exception:
        # What it said before it failed is still reported: the candidate is passed over with that and the reason.
        ctx.facts[str(issue)]=fact_of(None)
        ctx.measured_now.add(issue)
        raise
    fact=fact_of(found)
    held=fact["held"]
    ctx.facts[str(issue)]=fact
    ctx.measured_now.add(issue)
    ctx.results[issue]=found
    if kind=="row" and held and ctx.blockers:
        # The open Tasks that block it are read once, with the measurement; they are what selection offers the seat to first.
        fact["blockedBy"]=[number for number in ctx.blockers(ctx.binding,issue) if type(number) is int]
    return found


def with_extras(passed,extras):
    """The Tasks passed over, with what a failed hand-out said of the Tasks around it put in front of its own line."""
    if not extras:
        return list(passed)
    found=[]
    for entry in passed:
        found.extend(extra for extra in extras.get(entry[0],()) if extra not in found and extra not in passed)
        found.append(entry)
    return found


def say_fault(ctx,text):
    """A fault of selection itself, said once for each cause. It is a line of the log and never a journal write."""
    key=(ctx.binding.get("slug"),"fault",text)
    if key not in LOAN_FAULTS:
        LOAN_FAULTS.add(key)
        print(f"Selection fault: {text}",file=sys.stderr,flush=True)


def say_once(ctx,issue,text):
    key=(ctx.binding.get("slug"),issue,text)
    if key not in LOAN_FAULTS:
        LOAN_FAULTS.add(key)
        print(f"Selection: #{issue}: {text}",file=sys.stderr,flush=True)


LOAN_FAULTS=set()


def record_loans(ctx,events):
    """Lend (or give back) the slots the decision named, in the order it decided them, each once in a pass. A loan that
    cannot be recorded is said once and recorded on the next pass: it never stops the pick from being handed out. A seat
    that is not free still ends the pass."""
    from .broker import CapacityFull
    for event in events:
        if event in ctx.applied:
            continue
        number,reason=event
        try:
            lend_slot(ctx,number,reason)
            ctx.applied.add(event)
        except CapacityFull:
            raise
        except Exception as error:
            say_once(ctx,number,f"its slot loan could not be recorded ({fault(error)}: {' '.join(str(error).split())[:120]})")


class _Retry:
    pass


RETRY=_Retry()


def hand_out(ctx,pick):
    """Give out the decided pick. RETRY when it can no longer start: it is passed over, with the reason, and the decision
    is made again. A seat that is not free ends the pass."""
    issue,kind,row=pick["issue"],pick["kind"],pick.get("row")
    if kind=="queued":
        return pick["result"]
    found=ctx.results.pop(issue,None)
    if found is None:
        ctx.tried[issue]="its measurement is not at hand"
        return RETRY
    before=len(ctx.passed)
    result=measured(ctx,issue,lambda:found.result if found.done else hand_out_row(ctx,row,found.task,found.criteria))
    if result is None:
        said=ctx.passed[before:]
        ctx.tried[issue]=next((why for number,why in said if number==issue),"could not be measured in this pass")
        # What the failed hand-out said of the other Tasks it looked at (its start group) is kept for the report.
        ctx.extras.setdefault(issue,[]).extend(entry for entry in said if entry[0]!=issue)
        return RETRY
    return result


def select_next(cfg,store,binding,queue,claimed,epoch,enabled,*,observe=observe_scope,ready=ready_in_checkout,
                      inspect=inspect_existing_task,import_merge=import_landed_task,clock=time.time,origin=None,coverage=None,
                      repair_issue=None,capacity=None,refresh_pr=None,blockers=None,repair=None,lent=None):
    """The project's next Task. The decision (decide) is made from facts alone; this is the act phase around it: it
    measures what the decision has no fact for, records the loans, hands the pick out, and keeps the books. Within one
    pass a candidate is measured at most once, and nothing is written to the journal for a fact.

    Two things differ on purpose from the loop this replaced (select_next_reference): the slot queue is read from the
    receipts as this pass's own measurements left them, so a slot-queued existing PR that the pass's re-measurement parks
    for its owner is not seated; and the stale-receipt refresh at the end of a pass does not measure a row that was
    reconciled in this pass again."""
    from .ancestor_blockers import begin_pass
    from .broker import CapacityFull
    begin_pass(binding,{row["issue"]:row.get("parent") for field in ("others","existing","issues") for row in queue.get(field,[])
                        if row.get("parent") is not None})
    hold=holds_backlog(binding)
    cutoff=intake_start(store,cfg["machine"],epoch,enabled,hold_existing=hold)
    _,initial=store.read()
    ctx=_Intake(cfg=cfg,store=store,binding=binding,queue=queue,claimed=claimed,epoch=epoch,enabled=enabled,observe=observe,
                ready=ready,inspect=inspect,import_merge=import_merge,clock=clock,origin=origin,coverage=coverage,
                repair_issue=repair_issue,capacity=capacity,refresh_pr=refresh_pr,blockers=blockers,repair=repair,cutoff=cutoff,legacy=[],pending=[],unready=[],lent=lent,
                initial=initial,receipts=initial.get("migrationInventory",{}),facts={},results={},tried={},measured_now=set(),applied=set(),extras={})
    imported=import_finished_merge(ctx)
    if imported:
        return imported
    own=blockers is not None and not queue.get("filtered") and refresh_pr is None and repair_issue is None
    if own:
        # The project's own next choice is never a Task whose team is already seated.
        from .director import teamed_issues
        ctx.seated=frozenset(teamed_issues(initial))
    from . import director
    offered,stamped=False,False
    known=director.WORKING.get(initial.get("project")) or (initial.get("boardOrder") or {}).get("working")     # what was known of the board before the pass
    result,decision=None,None
    bound=4*(len(queue.get("issues",[]))+len(queue.get("existing",[]))+len(queue.get("others",[])))+8
    for _ in range(bound):
        _,state=store.read()
        ctx.initial,ctx.receipts=state,state.get("migrationInventory",{})
        decision=decide(dict(state,candidateFacts=ctx.facts),queue,claimed,capacity,clock(),own=own,blockers=blockers is not None,refresh_pr=refresh_pr,
                        seated=ctx.seated,tried=ctx.tried,measured_now=ctx.measured_now,known_working=known)
        ctx.passed,ctx.unready,ctx.pending,ctx.legacy,ctx.unreadable=with_extras(decision.passed,ctx.extras),decision.unready,decision.pending,decision.legacy,decision.unreadable
        for text in decision.faults:
            say_fault(ctx,text)
        # The loans of what was measured so far are recorded before anything else is measured or handed out, so a seat
        # that ends the pass later never leaves a blocker's slot empty.
        marks=decision.marks
        due=(decision.firm or []) if decision.wanted else decision.events
        # The iterations are stamped after the loans of the blockers and before the loans of the rest of the queue.
        record_loans(ctx,due[:marks.get("pastEvents",len(due))] if own and not stamped and marks.get("past")==0 else due)
        if own and not stamped and marks.get("past")==0:
            # Every blocker was offered the seat: the iterations the journal does not know yet are stamped, and the queue
            # is read again with them.
            stamped=True
            try:
                if stamp_iterations(store,epoch,enabled,queue):
                    continue
            except CapacityFull:
                raise
            except Exception as error:
                say_once(ctx,0,f"iterations could not be stamped ({fault(error)})")
            record_loans(ctx,due)
        if not offered and marks.get("offered")==0:
            # The earliest open iteration was offered the free seat: a later one waits no longer for a selection to run.
            offered=True
            director.OFFERED[binding.get("slug")]=time.time()
        if decision.wanted:
            # What stands before the pick in the documented order and has no fact is measured first, one candidate a round
            # and in that order, so that the order holds and what each measurement found (its slot lent, the stamps, the
            # offer) is recorded before the next one is measured. A candidate that cannot be measured is passed over and
            # never changes the pick.
            want=decision.wanted[0]
            found=measured(ctx,want["issue"],lambda:measure_candidate(ctx,want))
            if found is None:
                ctx.tried[want["issue"]]=next((why for number,why in reversed(ctx.passed) if number==want["issue"]),"could not be measured in this pass")
            continue
        if not decision.pick:
            break
        result=hand_out(ctx,decision.pick)
        if result is not RETRY:
            record_loans(ctx,decision.after)
            break
        result=None
    else:
        say_fault(ctx,f"pass bound reached after {bound} rounds")
    if result is not None:
        return selection_log(ctx,result)
    result=settle_scan(ctx)
    return selection_log(ctx,dict(next="no-eligible-task",iteration=queue["iteration"]) if waiting(result) else result)


# TEST-ONLY: the selection loop as it was before the decision was separated from the measuring, kept so that a test can
# check that the two answer alike. Nothing in the runtime calls it.
def select_next_reference(cfg,store,binding,queue,claimed,epoch,enabled,*,observe=observe_scope,ready=ready_in_checkout,
                      inspect=inspect_existing_task,import_merge=import_landed_task,clock=time.time,origin=None,coverage=None,
                      repair_issue=None,capacity=None,refresh_pr=None,blockers=None,repair=None,lent=None):
    from .ancestor_blockers import begin_pass
    begin_pass(binding,{row["issue"]:row.get("parent") for field in ("others","existing","issues") for row in queue.get(field,[])
                        if row.get("parent") is not None})
    hold=holds_backlog(binding)
    cutoff=intake_start(store,cfg["machine"],epoch,enabled,hold_existing=hold)
    _,initial=store.read()
    ctx=_Intake(cfg=cfg,store=store,binding=binding,queue=queue,claimed=claimed,epoch=epoch,enabled=enabled,observe=observe,
                ready=ready,inspect=inspect,import_merge=import_merge,clock=clock,origin=origin,coverage=coverage,
                repair_issue=repair_issue,capacity=capacity,refresh_pr=refresh_pr,blockers=blockers,repair=repair,cutoff=cutoff,legacy=[],pending=[],unready=[],lent=lent,
                initial=initial,receipts=initial.get("migrationInventory",{}))
    imported=import_finished_merge(ctx)
    if imported:
        return imported
    if blockers is not None and not queue.get("filtered") and refresh_pr is None and repair_issue is None:
        # The project's own next choice is never a Task whose team is already seated.
        from .director import teamed_issues
        ctx.seated=frozenset(teamed_issues(initial))
    from .owner_park import parked
    def waiting(result):
        # A reconciled existing PR that still waits for its owner is never handed a team: the scan goes on.
        return bool(result) and result.get("next")=="resume-existing-pr" and parked(result)
    seen=set()
    from .question_hold import task_blockers
    if blockers is not None and not queue.get("filtered") and refresh_pr is None and repair_issue is None:
        for number in spent_loans(initial,task_blockers(initial)):
            # Nothing waits on it any more, or it is delivered: the record of its lent slot goes with its reason.
            lend_slot(ctx,number,None)
    listed={found["issue"]:found for found in [*queue.get("others",[]),*queue["issues"]]}
    own=blockers is not None and not queue.get("filtered") and refresh_pr is None and repair_issue is None
    working=(queue.get("starts") or {}).get(queue.get("iteration"))
    def later(start):
        # Whether work that starts on this day belongs to an iteration after the earliest one that is still open.
        return working is not None and (start or NO_ITERATION)>working
    def behind(row):
        return later((queue.get("starts") or {}).get(row.get("iteration")))
    def blocker(number):
        # A Task that a held Task waits on starts before the other work of its iteration, a queued existing PR
        # included.
        seen.add(number)
        asked,passed=len(ctx.pending),len(ctx.passed)
        result=measured(ctx,number,lambda:consider_row(ctx,listed[number]) or work_blockers(ctx,listed[number],seen))
        if result and not waiting(result):
            lend_slot(ctx,number,None)
            return result
        # It cannot be seated in this pass: its slot is lent to the next Task in the queue instead of sitting
        # empty, and it is considered first again on every later pass.
        review=ctx.pending[asked] if len(ctx.pending)>asked else {}
        reason=next((why for issue,why in ctx.passed[passed:] if issue==number),None) or review.get("next") or "not ready"
        lend_slot(ctx,number,reason)
        return None
    # A blocker of a later iteration never outranks work of the earliest open one that can start now: it is put off
    # until that work was offered the seat, and its kept slot is lent meanwhile.
    put_off,registered=[],[]
    ctx.hold_later,ctx.put_off=(behind if own else None),[]
    for number in task_blockers(initial):
        if number in listed and number not in claimed and number not in seen:
            if own and behind(listed[number]):
                put_off.append(number)
                continue
            result=blocker(number)
            if result:
                return selection_log(ctx,result)
        elif (number not in listed and number not in claimed and blockers is not None and not queue.get("filtered")
              and refresh_pr is None and repair_issue is None):
            # A blocker the project's own queue does not list cannot be selected at all: it keeps no slot empty.
            lend_slot(ctx,number,"it is not in the selection queue")
        elif (str(number) in initial.get("tasks",{}) and blockers is not None and not queue.get("filtered")
              and refresh_pr is None and repair_issue is None):
            # A registered blocker whose launch is held cannot be seated either: its slot is lent the same way, and
            # is its own again once nothing holds the launch.
            from .director import teamed_issues
            from .director import of_later
            held=(initial.get("taskRecovery",{}).get(str(number)) or {}).get("admissionHold")
            if held and number not in teamed_issues(initial):
                lend_slot(ctx,number,"its launch is held: "+held[:160])
            elif of_later(initial,number) and number not in teamed_issues(initial):
                # It takes a seat by itself, after the earliest open iteration was offered it.
                registered.append(number)
            elif not held and str(number) in initial.get("slotLent",{}):
                lend_slot(ctx,number,None)
    if put_off or registered:
        # The seat is free for the earlier work while it is offered: a later blocker's kept slot is lent from the
        # start of the pass, and is its own again the moment the blocker itself is seated below.
        name=(queue.get("titles") or {}).get(queue.get("iteration")) or "the earliest open iteration"
        for number in [*put_off,*registered]:
            if str(number) not in initial.get("slotLent",{}):
                lend_slot(ctx,number,f"#{number} belongs to a later iteration and {name} is offered the seat first")
    def queued(after):
        # An existing pull request that waits for a free team slot is next in its turn. Its measurement has not
        # changed, so nothing below would hand it out: it is taken from the slot queue itself.
        from .director import slot_queue
        for number in slot_queue(initial) if own else ():
            entry=ctx.receipts.get(str(number),{})
            if (number not in claimed and str(number) not in initial.get("tasks",{}) and later(entry.get("iterationStart"))==after
                    and entry.get("next")=="resume-existing-pr" and not parked(entry)):
                return dict(issue=number,**{k:v for k,v in entry.items() if k!="row"})
    def rows(after):
        for row in queue["issues"]:
            if row["issue"] in claimed or row["issue"] in seen or later((queue.get("starts") or {}).get(row.get("iteration")))!=after:
                continue
            seen.add(row["issue"])
            result=measured(ctx,row["issue"],lambda:consider_row(ctx,row) or work_blockers(ctx,row,seen))
            if result and not waiting(result):
                return result
    if own and stamp_iterations(store,epoch,enabled,queue):
        _,initial=store.read()
        ctx.initial,ctx.receipts=initial,initial.get("migrationInventory",{})
    # The earliest open iteration has the free seat first, whether its Task is queued or was never started. A pull
    # request of a later iteration that is under work is taken only when nothing of the earlier one can start now,
    # and then before the unstarted Tasks of its own iteration.
    result=queued(False)
    if result:
        return selection_log(ctx,result)
    for row in queue.get("existing",[]):
        issue=row["issue"]
        if issue not in claimed and ctx.receipts.get(str(issue),{}).get("row")!=row:
            result=measured(ctx,issue,lambda:reconcile_scope(ctx,row,*observe(binding,row)))
            if result is not None and not waiting(result):
                return selection_log(ctx,result)
    result=rows(False)
    if result:
        return selection_log(ctx,result)
    # Nothing of the earliest open iteration can start now: the later blockers come first among the later work, and
    # one that asks for a seat by itself is no longer put off.
    ctx.hold_later=None
    from . import director
    director.OFFERED[binding.get("slug")]=time.time()
    for number in put_off:
        if number not in seen:
            result=blocker(number)
            if result:
                return selection_log(ctx,result)
    for row in ctx.put_off:
        if row["issue"] not in seen and row["issue"] not in claimed:
            seen.add(row["issue"])
            result=measured(ctx,row["issue"],lambda:consider_row(ctx,row) or work_blockers(ctx,row,seen))
            if result and not waiting(result):
                return selection_log(ctx,result)
    result=queued(True) or rows(True)
    if result:
        return selection_log(ctx,result)
    result=settle_scan(ctx)
    return selection_log(ctx,dict(next="no-eligible-task",iteration=queue["iteration"]) if waiting(result) else result)


def spent_loans(state,blockers):
    """The lent-slot records that no longer describe anything: the Task is delivered, or no held Task waits on it. A record
    that is not a Task number describes nothing selection can act on and is left alone."""
    waited=set(blockers)
    found=[]
    for key in state.get("slotLent",{}):
        try:
            number=int(key)
        except (TypeError,ValueError):
            continue
        if (number not in waited or key in state.get("landedTasks",{})
                or state.get("tasks",{}).get(key,{}).get("stage") in ("complete","done")):
            found.append(number)
    return found


def lend_slot(ctx,number,reason,*,out=None):
    """Record that the slot kept for a blocker is lent because the blocker is not startable, or with no reason that
    the blocker is being seated and keeps its slot again. Said once for each blocker and reason."""
    from .director import slot_queue
    for _ in range(8):
        tip,state=ctx.store.read()
        lent=state.get("slotLent",{})
        if (str(number) not in lent) if reason is None else (lent.get(str(number)) or {}).get("reason")==reason:
            return
        if state.get("epoch")!=ctx.epoch or not ctx.enabled():
            return
        if reason is None:
            lent.pop(str(number))
        else:
            state.setdefault("slotLent",{})[str(number)]=dict(reason=reason,at=int(ctx.clock()))
        try:
            ctx.store.append(tip,state)
        except Conflict:
            continue
        if reason and out is None and getattr(ctx,"lent",None) is not None:
            ctx.lent.append((number,reason))
        elif reason:
            waiting=slot_queue(state)
            print(f"Slot kept for #{number} lent to "+(f"#{waiting[0]}" if waiting else "the next Task selected")
                  +(f": {reason}" if reason.startswith("#") else f": #{number} is not startable ({reason})"),
                  file=out or sys.stderr,flush=True)
        return


def free_slots(state,capacity,issue=None):
    """How many new Tasks may be seated now, the named one first. The slots that released Tasks wait for and the
    slot kept for a Task a held Task waits on are not counted, except for that Task itself."""
    from .broker import CapacityFull
    from .director import kept_slots,occupied_issues,require_slot,slot_queue
    cap,live=capacity()
    occupied=occupied_issues(state,live)
    count=cap-len(occupied)
    if count<1:
        raise CapacityFull("project issue cap reached")
    if issue is None:
        return count
    require_slot(state,occupied,cap,issue)
    kept=kept_slots(state,set(occupied))
    if any(issue in numbers for numbers in kept.values()):
        return 1
    return max(1,count-len(slot_queue(state))-len(kept))
