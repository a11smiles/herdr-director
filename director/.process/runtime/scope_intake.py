"""Register the tracker-selected written scope after governance cutover, preserving older task budgets."""
from datetime import datetime,timezone
import copy
import hashlib
import json
from pathlib import Path
import re
import runpy
import subprocess
import sys
import time
import uuid

from .authority import canonical
from .admission import check_files,declared_files,LaunchHeld
from .dispatch import Refused,check_epoch
from .journal import Conflict, look
from .manual_merge import import_landed_task
from .migration_completion import eligible
from .migration import history_baseline,inspect_existing_task
from .plans import read_plan,save_bytes
from .review_repair import RepairCriteriaMissing
from .pass_reads import during
from .step_clock import since,snapshot,words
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
    stated=None
    repair=None
    ancestor=None         # (checkout, Task) -> why the Task's ancestors hold it; the real one is set by selection
    seated=frozenset()
    hold_later=None
    put_off=()

    def passes(self,issue,reason):
        """Remember why selection moved past a Task, for the selection log."""
        self.passed.append((issue,reason))
    initial={}

    def __init__(self,**fields):
        self.unreadable={}
        self.preparing=set()
        self.reused=0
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
        _, state = look(ctx.store)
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
        if ctx.coverage and number>adopted_until(ctx.cutoff,ctx.binding) and ancestor_hold(ctx,number):
            return _SKIP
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
    slots=free_slots(look(ctx.store)[1],ctx.capacity,row["issue"])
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
    if getattr(ctx.ready,"__wrapped__",ctx.ready) is not ready_in_checkout:
        return [dict(issue=issue,reason="the Task's readiness check failed")]
    try:
        return task_readiness(ctx.binding["root"],issue,ancestors=True)["gaps"]
    except Exception as error:
        return [dict(issue=issue,reason=str(error) or fault(error))]


VERDICTS={}           # project -> {Task: what its last measurement found while it could not start, and what that depends on}
VERDICT_TTL=600       # seconds a kept verdict stands even when nothing it depends on shows a change


def verdict_key(ctx,row,named):
    """What a verdict about one Task depends on: the Task's row, and the state, last update and board status of the
    Task, its parent and every issue its reasons name (blockers, Questions). None when the scan gave no stamps."""
    stamps=(ctx.queue or {}).get("stamps")
    if not stamps or row["issue"] not in stamps:
        return None
    numbers=sorted({row["issue"],*named,*([row["parent"]] if row.get("parent") else [])})
    return json.dumps([row,[[number,stamps.get(number)] for number in numbers]],sort_keys=True,default=str)


def named_issues(reasons):
    return sorted({int(number) for reason in reasons for number in re.findall(r"#(\d+)",str(reason))})


def keep_verdict(ctx,row,kind,named,**found):
    """Keep what measuring a Task found while it could not start, to be reused in the next pass until something it depends on changes."""
    key=verdict_key(ctx,row,named)
    if key is not None:
        VERDICTS.setdefault(ctx.binding.get("slug"),{})[(kind,row["issue"])]=dict(key=key,named=named,at=ctx.clock(),**found)


def kept_verdict(ctx,row,kind):
    """The kept verdict for this Task if nothing it depends on has changed since, and it is not older than VERDICT_TTL."""
    entry=VERDICTS.get(ctx.binding.get("slug"),{}).get((kind,row["issue"]))
    if entry and entry["key"]==verdict_key(ctx,row,entry["named"]) and 0<=ctx.clock()-entry["at"]<VERDICT_TTL:
        return entry
    return None


def hold_unready(ctx,issue):
    """A Task whose readiness check failed is passed over: it is counted unready unless it only waits on an ancestor."""
    from .tracker import ANCESTOR_ONLY,unready_words
    if (str(ctx.binding.get("root")),issue) not in ANCESTOR_ONLY or issue in ctx.unreadable:
        ctx.unready.append(issue)
    # A Task that only waits on a blocked Requirement or Feature is not defective: it is passed over.
    ctx.passes(issue,ctx.unreadable.get(issue) or unready_words(ctx.binding.get("root"),issue))


def hold_review(ctx,issue,review):
    ctx.pending.append(review)
    gaps="; ".join(str(gap.get("reason")) for gap in review.get("gaps",[])[:2])
    ctx.passes(issue,f"{review.get('next')}"+(f" ({gaps or review.get('waits')})" if gaps or review.get("waits") else ""))


def ancestor_hold(ctx,issue):
    """Why the Task's Requirement or Feature holds it ('' when none does): the ancestor half of the readiness test, which the
    Requirement review (it measures without ancestors) does not ask. A read that fails holds the Task."""
    if not ctx.ancestor:
        return ""
    try:
        return ctx.ancestor(ctx.binding["root"],issue) or ""
    except Exception:
        from .ancestor_blockers import UNVERIFIED
        return UNVERIFIED


def hold_ancestors(ctx,row):
    """Pass over a Task that its ancestors hold, as the readiness check does for the Tasks it measures. True when held."""
    from .tracker import ANCESTOR_ONLY,MEASURED
    issue=row["issue"]
    held=ancestor_hold(ctx,issue)
    if not held:
        return False
    key=(str(ctx.binding.get("root")),issue)
    MEASURED[key]=[held]
    ANCESTOR_ONLY.add(key)
    hold_unready(ctx,issue)
    keep_verdict(ctx,row,"ready",named_issues([held]),reasons=[held],ancestorOnly=True)
    return True


def replay_verdict(ctx,row,entry):
    """Pass a Task over again for a verdict kept from an earlier pass, as that pass did, without measuring it."""
    from .tracker import ANCESTOR_ONLY,MEASURED
    issue=row["issue"]
    if entry["kind"]=="ready":
        key=(str(ctx.binding.get("root")),issue)
        MEASURED[key]=list(entry["reasons"])
        ANCESTOR_ONLY.discard(key)
        if entry["ancestorOnly"]:
            ANCESTOR_ONLY.add(key)
        hold_unready(ctx,issue)
    else:
        hold_review(ctx,issue,copy.deepcopy(entry["review"]))
    ctx.reused+=1


def consider_row(ctx,row):
    """Decide one queued Task: a result to return, or None to move on to the next row."""
    issue=row["issue"]
    if issue in ctx.seated:
        # Its lead is at work in this epoch: selecting it again starts nothing and hides the next startable Task.
        ctx.passes(issue,"its team is already at work")
        return None
    from .backlog_structure import returned_held,returned_wait
    waits=returned_wait(ctx.initial,issue)
    if not waits and returned_held(ctx.initial,issue):
        # Returned by the sweep for a blocker that is not a registered Task (a Requirement, a Feature, a recorded Task blocker):
        # not started again until the sweep finds the readiness test passing.
        ctx.passes(issue,"returned to the backlog: "+"; ".join(returned_held(ctx.initial,issue))[:300])
        return None
    if waits:
        # First step, before any read of GitHub or any model turn: a Task returned to the backlog for an undelivered Task is
        # not started again while that Task is undelivered.
        ctx.passes(issue,"returned to the backlog: waits for "+", ".join(f"Task #{n}" for n in waits)+", which is not delivered")
        return None
    for kind in ("ready","coverage"):
        # What an earlier pass measured about this Task while it could not start stands until something it depends on changes.
        kept=kept_verdict(ctx,row,kind)
        if kept:
            replay_verdict(ctx,row,dict(kept,kind=kind))
            return None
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
        return None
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
            return None
        if ctx.origin and row["status"]=="Not Ready" and needs_qa_dispatch(ctx.initial,issue,previous):
            return reconcile_scope(ctx,row,task,criteria)
        if task["closedByPullRequestsReferences"]["totalCount"] and (
                ctx.refresh_pr or previous.get("row")!=row or (issue==ctx.repair_issue and row["status"]=="Not Ready")):
            return reconcile_scope(ctx,row,task,criteria)
        ctx.legacy.append(issue)
        ctx.passes(issue,"its earlier delivery was already measured and nothing about it changed" if previous
                   else "it has earlier delivery history to reconcile")
        return None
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
            hold_unready(ctx,issue)
            if (getattr(ctx.ready,"__wrapped__",ctx.ready) is ready_in_checkout and issue not in ctx.unreadable):
                from .tracker import ANCESTOR_ONLY,MEASURED
                key=(str(ctx.binding.get("root")),issue)
                reasons=list(MEASURED.get(key,[]))
                keep_verdict(ctx,row,"ready",named_issues(reasons),reasons=reasons,ancestorOnly=key in ANCESTOR_ONLY)
            return None
    if ctx.coverage and not adopted:
        if hold_ancestors(ctx,row):
            return None
        try:
            review=ctx.coverage(issue)
        except Conflict as busy:
            # The journal was busy while this Task's Requirement review was sent: the Task is passed over in this
            # pass, and the queue and the next candidates are still offered the seat. The review is sent again.
            ctx.passes(issue,f"its Requirement review could not be sent: {' '.join(str(busy).split())[:120]}")
            return None
        if not review["ready"]:
            hold_review(ctx,issue,review)
            if review.get("next")=="correct-task-readiness" and review.get("gaps") and not review.get("requirement"):
                # A Task that fails its written readiness is measured again only when what it names changes.
                keep_verdict(ctx,row,"coverage",named_issues([gap.get("reason") for gap in review["gaps"]]),review=review)
            return None
    if ctx.stated:
        # The tracker's dependencies are what orders the work: a Task whose description names blockers the tracker does not
        # record has them recorded by the process at once; one it cannot record waits for the named blockers that are open.
        found=ctx.stated(ctx.binding,issue,task.get("body") or "")
        if found["recorded"]:
            ctx.passes(issue,"the process recorded its stated dependencies on "+", ".join(f"#{n}" for n in found["recorded"])
                       +" on the tracker; it is judged on them in the next pass")
            return None
        if found["waits"]:
            ctx.passes(issue,"waits for "+", ".join(f"Task #{n}" for n in found["waits"])+" named in its description")
            return None
    latest=ctx.observe(ctx.binding,row)
    if latest!=(task,criteria):
        # Readiness writes the default lane onto a Task that has none. That is the process's own edit: the Task is
        # taken as it now reads, with the same criteria, and the selection is not thrown away for it.
        changed={key for key in set(task)|set(latest[0]) if task.get(key)!=latest[0].get(key)}
        if (latest[1]!=criteria or changed-{"body","updatedAt"} or "- Lane: " in (task.get("body") or "")
                or "- Lane: " not in (latest[0].get("body") or "")):
            return dict(next="refresh-selection",issue=issue)
        task=latest[0]
    if ctx.capacity and ctx.origin:
        # A net new Task starts only while the queue of started work is inside its guard (3 times the seat cap).
        from .queue_first import guard_refusal,say as said_once
        try:
            refused=guard_refusal(ctx.initial,ctx.capacity()[0])
        except (Refused,OSError,KeyError,TypeError,ValueError):
            refused=None
        if refused:
            said_once(("guard",refused),refused)
            ctx.passes(issue,refused)
            return None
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
        if str(result["issue"]) not in (ctx.initial.get("tasks") or {}) and ctx.capacity and ctx.origin:
            from .queue_first import started_line
            try:
                lines.append(started_line(ctx.initial,result["issue"],ctx.capacity()[0]))
            except (Refused,OSError,KeyError,TypeError,ValueError):
                pass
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
            return reconcile_scope(ctx,row,*ctx.observe(ctx.binding,row))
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


COVERAGE_WAIT=8        # seconds a pass waits for one candidate's Requirement review before it goes on to the next candidate
SELECTION_BUDGET=60   # seconds one selection pass may measure candidates while a seat waits
MEASURED={}           # project -> {candidate: the count of candidates measured when this one last was}: a swept queue goes round from the longest ago
SWEPT={}              # project -> the candidates measured unstartable since the last pass that ran to its end


def select_next(cfg,store,binding,queue,claimed,epoch,enabled,**options):
    """Select the project's next Task. What earlier passes of this project measured before one ran out of time is
    handed to this one (SWEPT). Passes that end early, on a Task chosen or on a seat the queue takes, leave it as it was;
    it ends when a pass has measured every candidate, and it is replaced when a pass runs out of time again."""
    return _select_next(cfg,store,binding,queue,claimed,epoch,enabled,swept=SWEPT.get(binding.get("slug")),**options)


@during
def _select_next(cfg,store,binding,queue,claimed,epoch,enabled,*,swept=None,observe=observe_scope,ready=ready_in_checkout,
                      inspect=inspect_existing_task,import_merge=import_landed_task,clock=time.time,origin=None,coverage=None,
                      repair_issue=None,capacity=None,refresh_pr=None,blockers=None,repair=None,lent=None,stated=None,ancestor=None):
    from .ancestor_blockers import begin_pass,task_reason
    if ancestor is None and ready is ready_in_checkout:
        ancestor=task_reason
    begin_pass(binding,{row["issue"]:row.get("parent") for field in ("others","existing","issues") for row in queue.get(field,[])
                        if row.get("parent") is not None})
    hold=holds_backlog(binding)
    cutoff=intake_start(store,cfg["machine"],epoch,enabled,hold_existing=hold)
    _,initial=store.read()
    ctx=_Intake(cfg=cfg,store=store,binding=binding,queue=queue,claimed=claimed,epoch=epoch,enabled=enabled,observe=observe,
                ready=ready,inspect=inspect,import_merge=import_merge,clock=clock,origin=origin,coverage=coverage,
                repair_issue=repair_issue,capacity=capacity,refresh_pr=refresh_pr,blockers=blockers,stated=stated,repair=repair,cutoff=cutoff,ancestor=ancestor,legacy=[],pending=[],unready=[],lent=lent,
                initial=initial,receipts=initial.get("migrationInventory",{}))
    # How long each step of measuring a candidate takes at most in this pass, to name the slow one when the pass overruns.
    ctx.steps={}
    ctx.slowest=(0,None,"none","")   # the longest one step on one candidate: (seconds, candidate, step, where its seconds went)
    def timed(name,step):
        def run(*args,**kwargs):
            begun,before=clock(),snapshot()
            try:
                return step(*args,**kwargs)
            finally:
                took=clock()-begun
                ctx.steps[name]=max(ctx.steps.get(name,0),took)
                if took>ctx.slowest[0]:
                    who=args[-1] if args else None
                    who=who.get("issue") if isinstance(who,dict) else who
                    ctx.slowest=(took,who,name,words(since(before)))
        run.__wrapped__=step   # what the step is stays readable (unready_gaps asks whether it is the checkout's own readiness check)
        return run
    if ctx.blockers:
        # The open blockers of a held Task are read from the tracker again only when the Task or one of them changed.
        asked=ctx.blockers
        def kept_blockers(binding,issue):
            found=kept_verdict(ctx,dict(issue=issue),"blockers")
            if found:
                ctx.reused+=1
                return list(found["numbers"])
            numbers=asked(binding,issue)
            keep_verdict(ctx,dict(issue=issue),"blockers",list(numbers),numbers=list(numbers))
            return numbers
        ctx.blockers=kept_blockers
    if ctx.coverage:
        # The review of a Requirement is carried on beside the pass (coverage_wait): one candidate's review never holds the rest.
        from . import coverage_wait
        parents={row["issue"]:row.get("parent") for field in ("issues","others","existing") for row in queue.get(field,[])}
        # A step hung past its bound is abandoned at the start of every pass, whether or not its Task is asked about; the project's own
        # pass (not one filtered to a few Tasks) also drops the record of hangs of a Task that left the queue.
        coverage_wait.sweep_all(project=binding.get("slug"),present=set(parents) if (
            blockers is not None and not queue.get("filtered") and refresh_pr is None and repair_issue is None) else None)
        carried=ctx.coverage
        # A review still being prepared holds nothing: not even for a Task a held Task waits on (blocker), whose seat stays kept for it.
        spent=[COVERAGE_WAIT]    # the wait for reviews is paid once in a pass, by the first asks, not by each candidate
        ctx.coverage=lambda issue:coverage_wait.bounded(binding.get("slug"),issue,carried,COVERAGE_WAIT,
                                                        group=parents.get(issue),budget=spent)
    for name in ("observe","ready","coverage","blockers"):
        if getattr(ctx,name,None):
            setattr(ctx,name,timed(name,getattr(ctx,name)))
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
    started,timed,opening=clock(),[False],snapshot()
    swept=set(swept or ()) if own else set()
    def queue_first():
        # The registered Tasks of the earliest open iteration that wait for a seat and can launch now: they are served
        # before any selection (director.seat_order), and a Task of a later iteration never takes a seat they wait for.
        from .director import launchable_queue,of_later
        return [number for number in launchable_queue(initial)
                if str(number) in initial.get("tasks",{}) and not of_later(initial,number)] if own else []
    def queue_admitted():
        # Only a head that admission lets take the seat keeps selection from running: one that is refused it (a blocker
        # undelivered, a yield, a later iteration) is named by the lead service and never holds the seat from the next Task.
        from .broker import CapacityFull
        from .director import occupied_issues,require_slot
        cap,live=capacity()
        taken=occupied_issues(initial,live)
        found=[]
        for number in queue_first():
            try:
                require_slot(initial,set(taken),cap,number)
            except CapacityFull:
                continue
            found.append(number)
        return cap,taken,found
    if own and capacity and queue_first():
        # The queue goes first, and selection only for a seat the queue leaves over: nothing is measured while it has none.
        cap,taken,heads=queue_admitted()
        if heads and cap-len(taken)<=len(heads):
            print(f"Selection not run: the free seat goes to the slot queue head #{heads[0]}",file=sys.stderr,flush=True)
            print(f"Net new refused: queue entry #{heads[0]} is ready",file=sys.stderr,flush=True)
            return dict(next="no-eligible-task",iteration=queue["iteration"],reason="the slot queue has the free seats")
    def late():
        # A pass that measured longer than its budget stops measuring: what it measured is kept in SWEPT, so the next
        # pass goes on with the candidates nobody measured yet.
        if own and clock()-started>=SELECTION_BUDGET:
            timed[0]=True
        return timed[0]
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
        if review.get("preparing"):
            # Its Requirement review is being prepared beside the pass: nothing is waited for and its seat is kept for it, and
            # the pass goes on to the next candidate; the first pass after the review ends takes it. A review prepared for
            # LEND_AFTER seconds lends the seat to the next Task: no seat sits empty for a step that does not end.
            ctx.preparing.add(number)
            running=coverage_wait.age(binding.get("slug"),number)
            if review.get("held"):
                lend_slot(ctx,number,"the review of its Requirement hung repeatedly and is tried again later")
            elif running is not None and running>=coverage_wait.LEND_AFTER:
                lend_slot(ctx,number,f"the review of its Requirement has been prepared for {int(running)} s")
            return None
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
            if number in swept or late():
                continue
            result=blocker(number)
            if result:
                return selection_log(ctx,result)
            if number not in ctx.preparing:
                swept.add(number)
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
        slug=binding.get("slug")
        def rank(found):
            # A candidate whose review has ended goes first (its answer is waiting), then the candidates no pass has measured, and last
            # those whose review is still being prepared: they are never swept, and ahead of the unmeasured ones they would take the
            # whole budget of every pass and leave the rest of the queue unreached.
            if not ctx.coverage:
                return 1
            return 0 if coverage_wait.collected(slug,found["issue"]) else 2 if coverage_wait.age(slug,found["issue"]) is not None else 1
        # What was measured in an earlier pass goes last.
        # Among the candidates already swept (every one, once the passes keep running out of time) the one measured longest ago goes first,
        # earliest iteration first: re-measuring from the front of the queue each time would never reach the ones behind it.
        last=MEASURED.setdefault(slug,{})
        if own:         # a pass filtered to a few Tasks neither forgets nor stamps what the project's own passes measured
            for gone in set(last)-{found["issue"] for found in queue["issues"]}:
                last.pop(gone)
        place={}
        for index,found in enumerate(queue["issues"]):
            place.setdefault(found.get("iteration"),index)
        def turn(found):
            if found["issue"] not in swept:
                return (False,rank(found),0,0)
            return (True,rank(found),place.get(found.get("iteration"),0),last.get(found["issue"],0))
        order=[row for row in sorted(queue["issues"],key=turn)
               if not (row["issue"] in claimed or row["issue"] in seen or later((queue.get("starts") or {}).get(row.get("iteration")))!=after)]
        ahead=reading_ahead(ctx,[row for row in order if not any(kept_verdict(ctx,row,kind) for kind in ("ready","coverage"))],
                            observe,ready,lambda:SELECTION_BUDGET-(clock()-started)) if own else None
        try:
            for row in order:
                if row["issue"] in claimed or row["issue"] in seen:
                    continue
                if late():
                    return None
                seen.add(row["issue"])
                if own:
                    last[row["issue"]]=max(last.values(),default=0)+1
                result=measured(ctx,row["issue"],lambda:consider_row(ctx,row) or work_blockers(ctx,row,seen))
                if result and not waiting(result):
                    return result
                if ahead:
                    ahead.reached(row["issue"])     # it is not startable: the reads of the candidates beyond it start now
                if not any(review.get("preparing") and review.get("issue")==row["issue"] for review in ctx.pending):
                    swept.add(row["issue"])
        finally:
            if ahead:
                ahead.close()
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
        if late():
            break
        if issue not in claimed and ctx.receipts.get(str(issue),{}).get("row")!=row:
            result=measured(ctx,issue,lambda:reconcile_scope(ctx,row,*observe(binding,row)))
            if result is not None and not waiting(result):
                return selection_log(ctx,result)
    result=rows(False)
    if result:
        return selection_log(ctx,result)
    if timed[0]:
        # The pass spent its budget with a seat waiting and nothing of the earliest open iteration proven startable:
        # the queued existing pull request that is known to start takes the seat now, and the next pass goes on.
        SWEPT[binding.get("slug")]=swept
        result=None if queue_first() else queued(True)
        slow=(ctx.slowest[2],ctx.slowest[0])
        slowest=f" on candidate #{ctx.slowest[1]} ({ctx.slowest[3]})" if ctx.slowest[1] is not None else ""
        left=[row["issue"] for row in queue["issues"] if row["issue"] not in swept and row["issue"] not in claimed
              and row["issue"] not in seen and not behind(row)]
        print(f"Selection pass ran {int(clock()-started)} s measuring {len(swept)} candidates, slowest step {slow[0]} {int(slow[1])} s{slowest}; seat given to "
              +(f"#{result['issue']}" if result else f"the slot queue head #{queue_first()[0]}" if queue_first() else "nobody (nothing known to start)")+" meanwhile"+(f" ({ctx.reused} answers came from the record)" if ctx.reused else "")+f"; the pass spent {words(since(opening))}"
              +(f"; {len(left)} candidates of the earliest open iteration are not measured yet (first #{left[0]}) and the next pass goes on with them" if left else ""),file=sys.stderr,flush=True)
        return selection_log(ctx,result or dict(next="no-eligible-task",iteration=queue["iteration"],reason="the selection pass ran out of time"))
    # Nothing of the earliest open iteration can start now: the later blockers come first among the later work, and
    # one that asks for a seat by itself is no longer put off.
    ctx.hold_later=None
    from . import director
    director.OFFERED[binding.get("slug")]=time.time()
    for number in put_off:
        if late():
            break
        if number not in seen:
            result=blocker(number)
            if result:
                return selection_log(ctx,result)
    for row in ctx.put_off:
        if late():
            break
        if row["issue"] not in seen and row["issue"] not in claimed:
            seen.add(row["issue"])
            result=measured(ctx,row["issue"],lambda:consider_row(ctx,row) or work_blockers(ctx,row,seen))
            if result and not waiting(result):
                return selection_log(ctx,result)
    result=queued(True) or rows(True)
    if result:
        return selection_log(ctx,result)
    if own and timed[0]:
        SWEPT[binding.get("slug")]=swept   # the budget of the pass ended it: the next pass goes on with the candidates not measured
    elif own:
        SWEPT.pop(binding.get("slug"),None)   # every candidate was measured: the next pass starts over in the queue's own order
    result=settle_scan(ctx)
    return selection_log(ctx,dict(next="no-eligible-task",iteration=queue["iteration"]) if waiting(result) else result)


def reading_ahead(ctx,rows,observe,ready,remaining=None):
    """Start the reads of the next candidates (read_ahead) when the pass reads GitHub itself, and make the pass's first read of
    each Task the one made ahead. None for any other reader: a test's or a rehearsal's reads are made one at a time."""
    if observe is not observe_scope or ready is not ready_in_checkout or not rows:
        return None
    from .read_ahead import Ahead
    ahead=Ahead(ctx,rows,observe=observe_scope,readiness=lambda root,issue:task_readiness(root,issue,assign=lambda *found:False),
                remaining=remaining)
    taken,counted=set(),ctx.observe
    def first(binding,row):
        if row["issue"] in taken:
            return counted(binding,row)
        taken.add(row["issue"])
        return ahead.first(row,counted)
    ctx.observe=first
    return ahead


def spent_loans(state,blockers):
    """The lent-slot records that no longer describe anything: the Task is delivered, or no held Task waits on it."""
    waited=set(blockers)
    return [int(key) for key in state.get("slotLent",{})
            if int(key) not in waited or key in state.get("landedTasks",{})
            or state.get("tasks",{}).get(key,{}).get("stage") in ("complete","done")]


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
