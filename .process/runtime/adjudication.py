"""Recover pending plan adjudications in the project broker without blocking worker receipts."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import sys
import subprocess
import tempfile
import time

from .dispatch import BudgetExhausted, check_epoch
from .governor import decide_case, governor_target, invoke
from .governor_delivery import deliver_branches
from .implementation_choice import handle_choices
from .journal import Conflict
from .reviews import apply_review_ruling, candidate, current_assignment, stopped_review_case
from .worker_receipts import action_area, source_for
from .alerts import queue_question, advance_question
from .plans import read_plan
from .directions import applicable,effective
from .authority import canonical


def deliver_review_assignment(cfg,store,receipt,*,clock=time.time,send=subprocess.run,locate=None):
    from .herdr import find_director
    tip,state=store.read()
    owner=state.get("owner") or {}
    row=state.get("reviewAssignments",{}).get(receipt) or {}
    launch=state.get("directorLaunch") or {}
    if (not current_assignment(state,receipt) or row.get("acceptedBy") or row.get("delivery")
            or owner.get("machine")!=cfg["machine"] or not launch.get("id") or launch.get("state")!="launched"):
        return
    try:
        terminal=(locate or find_director)(launch["id"],cfg["worktree"])
    except (OSError,RuntimeError,ValueError,subprocess.SubprocessError):
        return
    if terminal!=owner["terminal"]:
        return
    claim=dict(state="claimed",at=int(clock()),owner=owner)
    row["delivery"]=claim
    store.append(tip,state)
    try:
        result=send(["hc","send",owner["terminal"],"start"],capture_output=True,timeout=15)
        outcome="sent" if result.returncode==0 else "send-failed"
    except (OSError,subprocess.SubprocessError):
        outcome="delivery-unconfirmed"
    for _ in range(8):
        tip,live=store.read()
        target=live.get("reviewAssignments",{}).get(receipt,{})
        if live.get("owner")!=owner or target.get("delivery")!=claim:
            return
        target["delivery"]=dict(claim,state=outcome)
        try:
            store.append(tip,live)
            return
        except Conflict:
            continue


def overdue_review(cfg,store,receipt,*,clock=time.time):
    _,snapshot=store.read()
    assignment=snapshot["reviewAssignments"][receipt]
    issue=assignment["issue"]
    def outstanding(state):
        task=state.get("tasks",{}).get(str(issue),{})
        return (current_assignment(state,receipt) and task.get("reviewRoute")!="owner"
                and not state["reviewAssignments"][receipt].get("answer")
                and state.get("planLimitHandoffs",{}).get(str(issue),{}).get("status")!="complete")
    if (assignment["due"]>clock() or not outstanding(snapshot) or assignment.get("fallback")
            or snapshot.get("planLimitHandoffs",{}).get(str(issue),{}).get("status")=="complete"):
        return
    if assignment["finding"]:
        from .worker_receipts import load_review
        finding=load_review(cfg,snapshot["actions"][receipt])
    else:
        from .reviews import last_authoritative_review
        from .worker_receipts import load_review
        action=snapshot["actions"][receipt]
        finding=dict(result=action["disposition"],reason="No authoritative reviewer verdict.",
                     observation=action.get("missingVerdict"),stage=action["stage"],ordinal=action["ordinal"],
                     previousVerdict=last_authoritative_review(snapshot,action,lambda prior:load_review(cfg,prior)))
    evidence=canonical(dict(receipt=receipt,candidate=assignment["candidate"],finding=finding)).decode()
    packet=dict(project=cfg["project"],issue=issue,action="overdue-review/"+receipt,category="implementation",
                criteria=snapshot["tasks"][str(issue)]["criteria"],risk="unknown",evidence=evidence,
                measurement=hashlib.sha256(evidence.encode()).hexdigest(),
                options=(["Return the cited criterion to the Director for an evidenced correction.",
                          "Assign the cited criterion for scope adjudication."] if assignment["finding"] else
                         ["Assign the Director to recover the original review evidence.",
                          "Retain the approval hold pending an authorized decision."]))
    key=queue_question(cfg,store,snapshot["epoch"],packet,dict(route="owner",reason="The review recovery decision exceeded its deadline."),
                       eligible=outstanding)
    if key:
        for _ in range(8):
            tip,state=store.read()
            check_epoch(state,snapshot["epoch"])
            if state.get("owner")!=snapshot.get("owner") or not outstanding(state):
                return
            row=state["reviewAssignments"][receipt]
            if row.get("fallback")==key:
                return
            row["fallback"]=key
            try:
                store.append(tip,state)
                return key
            except Conflict:
                continue
        raise Conflict("overdue review delivery awaits journal reconciliation")


def adjudicate_gate(cfg,store,state,issue,authority,evaluate):
    task=state["tasks"][str(issue)]
    decision=task["gateDecision"]
    evidence=read_plan(Path(cfg["witness"]).with_suffix(".pr-evidence"),decision["digest"]).decode()
    directions=effective(cfg,state,issue,"delivery-gate/"+decision["digest"])
    if directions:
        evidence=canonical(dict(gate=evidence,ownerDirections=directions)).decode()
    exhausted=decision["exhausted"] or decision["reason"]=="stage limit"
    options=["retain-delivery-hold"] if exhausted else ["correct-within-approved-scope","retain-delivery-hold"]
    metadata=decision.get("gate")=="metadata"
    if decision.get("gate")=="provenance":
        options=["retain-delivery-hold"]
    elif metadata and decision["reason"]=="unchanged after remeasurement":
        options=["retain-delivery-hold"]
    elif metadata and not exhausted:
        options=["remeasure-published-metadata","retain-delivery-hold"]
    packet=dict(project=state["project"],issue=issue,action="delivery-gate/"+decision["digest"],category="implementation",
                criteria=task["criteria"],risk="unknown",options=options,
                nextActors=["application-architect"] if metadata else ["developer","application-architect"],
                evidence=evidence,measurement=hashlib.sha256(evidence.encode()).hexdigest())
    if exhausted:
        result=dict(route="owner",reason="A required stage has spent its task-lifetime budget. Delivery needs independent resolution.")
    elif metadata and decision["reason"]=="unchanged after remeasurement":
        result=dict(route="owner",reason="Independent remeasurement confirmed the same PR metadata finding.")
    else:
        try:
            result=decide_case(store,cfg["machine"],state["epoch"],packet,authority,cfg["governorEvidence"],evaluate,
                               target=governor_target(cfg))
        except BudgetExhausted:
            result=dict(route="owner",reason="governor-stage-exhausted")
    if result["route"]=="await-evidence":
        return
    if result.get("choice")=="retain-delivery-hold":
        result=dict(route="owner",reason=result.get("closure") or "The published delivery gate requires a decision.")
    queue_question(cfg,store,state["epoch"],packet,result)
    for _ in range(8):
        tip,fresh=store.read()
        check_epoch(fresh,state["epoch"])
        current=fresh["tasks"][str(issue)]
        if (fresh["owner"]!=state["owner"] or current!=task or current["publication"]["head"]!=decision["head"]
                or [r["id"] for r in applicable(fresh,issue,packet["action"])]!=[r["id"] for r in directions]):
            return
        if metadata and result["route"]=="implement" and result["choice"]=="remeasure-published-metadata" and not exhausted:
            current.update(stage="verify-task-completion",metadataRemeasured=decision["digest"])
            current.pop("gateDecision")
        elif not metadata and result["route"]=="implement" and result["choice"]=="correct-within-approved-scope" and not exhausted:
            current.update(stage="development",gateCorrection=dict(head=decision["head"],digest=decision["digest"]),
                           correction=decision["digest"])
            current.pop("gateDecision")
        else:
            current["stage"]="owner-decision"
        try:
            store.append(tip,fresh)
            return
        except Conflict:
            continue
    raise Conflict("delivery gate adjudication needs reconciliation")


def refer_stopped_coaching(cfg,store,state,slot):
    """No further agent turn is eligible at a hard stop. Give the project owner its exact evidence once."""
    job = state["jobs"][slot]
    digest = job["stopEvidence"]
    evidence = read_plan(Path(cfg["witness"]).with_suffix(".coaching-evidence"),digest).decode()
    stages = [slot,*(slot+"/"+stage for stage in ("qa","security","metadata"))]
    spent = {stage:len(state["stages"].get(stage,[])) for stage in stages}
    if not any(count>=5 for count in spent.values()):
        decision = json.loads(evidence)
        if (decision.get("slot")!=slot or decision.get("head")!=(job.get("published") or {}).get("head")
                or not any(f["path"] not in job["publishedFiles"] for f in decision["findings"])):
            raise ValueError("coaching referral requires an exhausted stage or a verified scope conflict")
    evidence = canonical(dict(slot=slot,receipt=digest,stageTurns=spent,finding=json.loads(evidence))).decode()
    packet = dict(project=state["project"],issue=None,category="implementation",action="coaching-stop/"+digest,
                  criteria=["Deliver the independently reviewed coaching changes for "+slot+" within the registered scope and stage limits."],
                  options=["take-ownership-of-unresolved-review"],risk="high",evidence=evidence,
                  measurement=hashlib.sha256(evidence.encode()).hexdigest())
    def current(fresh):
        return fresh["owner"]==state["owner"] and fresh["jobs"][slot]==job
    result = dict(route="owner",reason="No further automated correction is authorized for this coaching finding")
    key = queue_question(cfg,store,state["epoch"],packet,result,eligible=current)
    if key:
        for _ in range(8):
            tip,fresh = store.read()
            check_epoch(fresh,state["epoch"])
            if not current(fresh):
                return
            fresh["jobs"][slot].update(state="owner-decision",question=key)
            try:
                store.append(tip,fresh)
                return
            except Conflict:
                continue
        raise Conflict("coaching referral changed during handoff")


FORWARD = "The Governor referred this review to the owner"


def return_forwarded_scope(state):
    """Put back in its stage each Task that a rejected forward-default review sent to scope adjudication."""
    moved = []
    for issue, task in state.get("tasks",{}).items():
        scope = task.get("scopeReview") or {}
        stop = task.get("reviewStop") or {}
        action = state["actions"].get(scope.get("receipt"),{})
        granted = action.get("reviewAuthorization") or {}
        if (task.get("stage")!="adjudicate-review-scope" or scope.get("acceptedBy") or task.get("splitDelivery")
                or scope.get("owner")!="director" or stop.get("receipt")!=scope.get("receipt") or stop.get("stage")!=scope.get("stage")
                or not (granted.get("forward") or str(task.get("reviewRouteReason","")).startswith(FORWARD))
                or not granted or action.get("disposition")!="revision-required"):
            continue
        # The lead corrects the cited finding again; the stage's own turn limit ends the cycle.
        task["stage"] = scope["stage"]
        for field in ("scopeReview","reviewRoute","reviewRouteReason","reviewPermit","forwardPermit"):
            task.pop(field,None)
        moved.append(int(issue))
    return moved


def forward_reason(reason=None):
    text = FORWARD
    if reason:
        text += " ("+reason+")"
    return text+". The corrected candidate is reviewed within the stage's turn budget."


def forward_owner_routes(cfg,store):
    """Release every review still parked on an owner referral whose corrected candidate differs from the reviewed one."""
    root = Path(cfg["witness"]).with_suffix(".alerts")
    for _ in range(8):
        tip, state = store.read()
        if not state or (state.get("owner") or {}).get("machine") != cfg["machine"]:
            return []
        moved = return_forwarded_scope(state)
        for issue, task in state.get("tasks",{}).items():
            stop = task.get("reviewStop")
            if (not stop or task["stage"]!=stop["stage"] or task.get("reviewRoute")!="owner" or task.get("reviewPermit")
                    or stop["receipt"] not in state["actions"]):
                continue
            action = state["actions"][stop["receipt"]]
            corrected = candidate(state,int(issue),stop["stage"])
            reviewed = action.get("plan") if stop["stage"]=="plan" else action.get("inputHead")
            if not corrected or corrected==reviewed or task.get("adjudicatedCandidate")!=corrected:
                continue
            expected = f"review/{stop['stage']}/{stop['receipt']}/{corrected}"
            asked = [row for row in state.get("questions",{}).values()
                     if row.get("issue")==int(issue) and row.get("action")==expected]
            # The referral's own packet says whether this candidate was measured as reviewable.
            if asked:
                if not any("review-corrected-candidate" in json.loads(read_plan(root,row["details"]))["options"] for row in asked):
                    continue
            elif stop["stage"]!="plan":
                continue
            task.update(reviewRoute="review-corrected-candidate",reviewRouteReason=forward_reason(task.get("reviewRouteReason")),
                        reviewPermit={"candidate":corrected,"receipt":stop["receipt"]},forwardPermit=stop["receipt"])
            moved.append(int(issue))
        if not moved:
            return []
        try:
            store.append(tip,state)
            return moved
        except Conflict:
            continue
    raise Conflict("owner-routed review needs reconciliation")


def adjudicate_one(cfg, store, authority, evaluate):
    forward_owner_routes(cfg,store)
    _, state = store.read()
    if not state or (state.get("owner") or {}).get("machine") != cfg["machine"]:
        return
    for slot,job in state.get("jobs",{}).items():
        if job.get("job")=="coaching" and job["state"]=="adjudicate-coaching":
            refer_stopped_coaching(cfg,store,state,slot)
    def finding(action):
        return action_area(cfg,action["id"])/("finding-"+action["finding"])
    for issue_string, task in state.get("tasks",{}).items():
        if task["stage"]=="adjudicate-delivery-gate":
            adjudicate_gate(cfg,store,state,int(issue_string),authority,evaluate)
            continue
        if not task.get("reviewStop"):
            continue
        issue = int(issue_string)
        packet = stopped_review_case(cfg,state,issue,finding,source_for)
        if packet is None:
            continue
        direction_ids=[row["id"] for row in applicable(state,issue,packet["action"])]
        if packet["options"]==["return-for-correction"]:
            result=dict(route="return-for-correction",reason="the evidence does not establish a changed in-scope correction")
        else:
            try:
                result = decide_case(store,cfg["machine"],state["epoch"],packet,authority,cfg["governorEvidence"],evaluate,
                                     target=governor_target(cfg))
            except BudgetExhausted:
                result = {"route":"owner","reason":"governor-stage-exhausted"}
        if result["route"] == "await-evidence":
            continue
        # A referred review never waits on a person: the corrected candidate is reviewed within the stage's turn budget.
        forward = result["route"]=="owner" and "review-corrected-candidate" in packet["options"]
        if forward:
            result = dict(route="implement",choice="review-corrected-candidate",reason=forward_reason(result.get("reason")))
        else:
            queue_question(cfg,store,state["epoch"],packet,result)
            apply_review_ruling(store,cfg["machine"],state["epoch"],packet,result,direction_ids=direction_ids)
        # Publish the route once, including an indeterminate decision, for the Director's recovery brief.
        for _ in range(8):
            tip, fresh = store.read()
            check_epoch(fresh,state["epoch"])
            current = fresh["tasks"][issue_string]
            corrected = candidate(state,issue,task["reviewStop"]["stage"])
            if candidate(fresh,issue,task["reviewStop"]["stage"]) != corrected:
                return
            if direction_ids!=[row["id"] for row in applicable(fresh,issue,packet["action"])]:
                return
            if current.get("adjudicatedCandidate") == corrected and current.get("reviewDirectionIds",[])==direction_ids:
                return
            if forward:
                if current.get("reviewStop")!=task["reviewStop"] or current["stage"]!=task["reviewStop"]["stage"]:
                    return
                current["reviewPermit"] = {"candidate":corrected,"receipt":task["reviewStop"]["receipt"]}
                current["forwardPermit"] = task["reviewStop"]["receipt"]
            current.update(adjudicatedCandidate=corrected,
                           reviewDirectionIds=direction_ids,
                           reviewRoute=result.get("choice") if result["route"]=="implement" else result["route"])
            if result.get("reason"):
                current["reviewRouteReason"] = result["reason"]
            else:
                current.pop("reviewRouteReason",None)
            try:
                store.append(tip,fresh)
                return
            except Conflict:
                continue
        raise Conflict("review route needs reconciliation")


class ReviewService:
    def __init__(self, cfg, store, authority, enabled):
        self.cfg, self.store, self.authority = cfg, store, authority
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.future = None
        self.next_at = 0
        self.enabled = enabled

    def run(self):
        if not self.enabled():
            return
        def evaluate(case):
            with tempfile.TemporaryDirectory(dir=self.cfg["governorScratch"]) as scratch:
                return invoke(case,scratch,self.authority,self.cfg["governorSigningKey"],target=governor_target(self.cfg))
        try:
            _,latest=self.store.read()
            if latest and (latest.get("owner") or {}).get("machine")==self.cfg["machine"]:
                for receipt in latest.get("reviewAssignments",{}):
                    deliver_review_assignment(self.cfg,self.store,receipt)
                    overdue_review(self.cfg,self.store,receipt)
            handle_choices(self.cfg,self.store,self.authority,evaluate)
            _,state=self.store.read()
            if state:
                deliver_branches(self.cfg,state,self.authority)
            adjudicate_one(self.cfg,self.store,self.authority,evaluate)
            if self.cfg.get("worktree"):
                from .config import project_binding
                from .plan_limit import stopped,publish_limit
                _,state=self.store.read()
                if state and (state.get("owner") or {}).get("machine")==self.cfg["machine"]:
                    items=state.get("tasks",{}).keys() | state.get("planHistory",{}).keys()
                    for key in sorted(items,key=int):
                        if (state.get("planLimitHandoffs",{}).get(key,{}).get("status")=="complete" or
                                not stopped(state,int(key))):
                            continue
                        try:
                            binding=project_binding(self.cfg["worktree"])
                            publish_limit(self.cfg,self.store,binding,int(key),self.enabled)
                        except (ValueError,OSError,RuntimeError,subprocess.SubprocessError) as error:
                            print("Plan review handoff pending",key,type(error).__name__,file=sys.stderr,flush=True)
        finally:
            if self.cfg.get("installedHerdr"):
                _, state = self.store.read()
                questions = sorted((state or {}).get("questions",{}).items(),key=lambda pair:pair[1]["state"]=="pending")
                for key, record in questions:
                    if not record.get("released"):
                        try:
                            advance_question(self.cfg,self.store,key)
                        except (ValueError,OSError,RuntimeError,subprocess.SubprocessError) as error:
                            print("Owner Alert pending",key,type(error).__name__,file=sys.stderr,flush=True)

    def poll(self):
        if "governorSigningKey" not in self.cfg or time.monotonic() < self.next_at:
            return
        if self.future is not None:
            if not self.future.done():
                return
            try:
                self.future.result()
            except Exception as error:
                print("Review adjudication pending",type(error).__name__,file=sys.stderr,flush=True)
        self.next_at = time.monotonic()+15
        self.future = self.pool.submit(self.run)

    def close(self):
        self.pool.shutdown(wait=True)
