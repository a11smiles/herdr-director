"""Issue and consume a bounded review exception in the protected project journal."""
import hashlib
import re

from .authority import canonical
from .dispatch import Refused,check_epoch
from .journal import Conflict


def identity(subject):
    if (not isinstance(subject,dict) or set(subject)!={"issue","operation","version","candidate","head"}
            or type(subject["issue"])!=int or subject["issue"]<1 or type(subject["version"])!=int or subject["version"]<0
            or subject["operation"] not in ("revise","submit","conform")
            or not re.fullmatch("[0-9a-f]{64}",str(subject["candidate"]))
            or not re.fullmatch("[0-9a-f]{40}|[0-9a-f]{64}",str(subject["head"]))):
        raise Refused("review exception needs its exact issue, operation, version, commit and material digest")
    return hashlib.sha256(canonical(subject)).hexdigest()


def stopped_native(state,stage_key):
    """Identify a native stop after mixed entry points using durable delivery order."""
    histories=state["stages"]
    recent=[state["actions"][key] for key in histories.get(stage_key,[])+histories.get("native/"+stage_key,[])]
    completed=sorted((row for row in recent if row.get("disposition") in {"approved","revision-required","exhausted"}),
                     key=lambda row:row.get("ordinal",0))
    if not completed:
        return None
    latest=completed[-1]
    if latest.get("stage")!="native-review" or latest["disposition"]=="approved":
        return None
    if (latest.get("exception") or latest["disposition"]=="exhausted" or len(completed)>=2 and
            completed[-2]["disposition"] in {"revision-required","exhausted"}):
        return latest["id"]
    return None


def issue_permit(store,machine,project,request,clock):
    fields={"schema","operation","project","epoch","subject","source","reason","expires"}
    if (set(request)!=fields or type(request["schema"])!=int or request["schema"]!=1 or request["project"]!=project
            or type(request["expires"])!=int or request["expires"]<=clock()
            or not all(isinstance(request[k],str) and 0<len(request[k].strip())<=4000 for k in ("source","reason"))):
        raise Refused("invalid signed review exception")
    key=identity(request["subject"])
    for _ in range(8):
        tip,state=store.read()
        if not machine or not state or state["project"]!=project or (state.get("owner") or {}).get("machine")!=machine:
            raise Refused("issuing a review exception requires the owning broker")
        check_epoch(state,request["epoch"])
        permits=state.setdefault("nativeReviewPermits",{})
        if key in permits:
            return dict(id=key,status=permits[key]["status"])
        permits[key]=dict(subject=request["subject"],source=request["source"],reason=request["reason"],
                          expires=request["expires"],epoch=request["epoch"],status="issued")
        try:
            store.append(tip,state)
            return dict(id=key,status="issued")
        except Conflict:
            continue
    raise Conflict("review exception issuance needs journal reconciliation")


def require_request(subject,phase,observed_turns,worker):
    """The exact boundary and reviewer a consumption may name; returns the permit identity."""
    key=identity(subject)
    if phase not in {"inspect","hook","launch","ordinary"} or type(observed_turns)!=int or observed_turns<0:
        raise Refused("unknown review exception boundary")
    if worker is not None and (phase not in {"launch","ordinary"} or set(worker)!={"harness","model","evidence"}
            or worker["harness"] not in {"claude","codex","copilot"}
            or not re.fullmatch("[0-9a-f]{64}",worker["evidence"])):
        raise Refused("native reviewer needs a registered actor and exact review evidence")
    return key


def require_owned_project(state,machine,project,subject,enabled):
    if (not state or not enabled() or state["project"]!=project or
            (state.get("owner") or {}).get("machine")!=machine or str(subject["issue"]) in state.get("landedTasks",{})):
        raise Refused("review exception requires the enabled owning project")


def replay_reservation(state,key,phase,charge,worker,row,stage_key,adopted=None):
    """The earlier answer for this exact charge when a native reviewer is already reserved, else None."""
    active=state.get("nativeReviewWorkers",{}).get(stage_key)
    if not active:
        return None
    action=state["actions"][active]
    if (phase in {"inspect","hook"} and action["cause"]==charge and action["epoch"]==state["epoch"]
            and row.get("status")=="spent"):
        return dict(id=key,status="eligible" if phase=="inspect" else "checked",action=active)
    if (worker is not None and action["cause"]==charge and action["epoch"]==state["epoch"]
            and action["evidence"]==worker["evidence"] and action["assignedAgent"]==
            {k:worker[k] for k in ("harness","model")} and action.get("adoptedConformance")==adopted):
        return dict(id=key,status="reserved",action=active)
    if action["status"]!="settled":
        raise Refused("prior native reviewer needs reconciliation")
    return None


def require_admission(state,subject,phase,row,stage,stage_key,charge,clock):
    """Refuse unless an ordinary review is not stopped or charged, or an exception permit is unspent and current."""
    if phase=="ordinary":
        if (stopped_native(state,stage_key) or
                (state.get("tasks",{}).get(str(subject["issue"]),{}).get("reviewStop") or {}).get("stage")==stage):
            raise Refused("review is stopped and requires the exact corrected candidate authorization")
        if charge in state.get("nativeReviewAttempts",{}):
            raise Refused("native review attempt already charged for this unchanged record")
        check_epoch(state,state["epoch"])
        return
    allowed=("issued",) if phase=="hook" else ("issued","checked")
    if row.get("status") not in allowed or row["subject"]!=subject or row["expires"]<=clock():
        raise Refused("no unspent review exception matches the measured material")
    check_epoch(state,row["epoch"])


def stage_position(state,subject,stage,stage_key,observed_turns):
    """(reviews already used, central deliveries) for the stage; refuses at the limit or with an unsettled delivery."""
    task=state.get("tasks",{}).get(str(subject["issue"]),{})
    observed=state.get("migrationInventory",{}).get(str(subject["issue"]),{})
    history=task.get("historyBaseline") or observed.get("registration",{}).get("historyBaseline",{})
    baseline=max(5-history["remaining"].get(stage,0) if history else 0,observed.get("minimumSpent",{}).get(stage,0))
    receipts=state["stages"].get(stage_key,[])
    if receipts and state["actions"][receipts[-1]]["status"]!="settled":
        raise Refused("prior delivery needs reconciliation")
    central=baseline+len(receipts)
    prior=max(central+state.get("nativeReviewCharges",{}).get(stage_key,0),observed_turns)
    if prior>=5:
        raise Refused("stage limit reached")
    return prior,central


def reserve_worker(state,subject,worker,capacity,project,charge,prior,stage,stage_key,phase,clock,adopted=None):
    from .broker import require_capacity
    require_capacity(state,capacity,subject["issue"])
    receipt=hashlib.sha256(canonical([project,"native-review",charge,prior+1])).hexdigest()
    action=dict(id=receipt,epoch=state["epoch"],issue=subject["issue"],stage="native-review",cause=charge,
                ordinal=prior+1,status="reserved",transport="not-sent",reservedAt=int(clock()),
                reviewStage=stage,subject=subject,evidence=worker["evidence"],exception=phase=="launch",
                assignedAgent={k:worker[k] for k in ("harness","model")})
    state["actions"][receipt]=action
    from .effects import bind_architect
    bind_architect(state,action)
    if adopted:
        action["adoptedConformance"]=adopted
    state["stages"].setdefault("native/"+stage_key,[]).append(receipt)
    state.setdefault("nativeReviewWorkers",{})[stage_key]=receipt
    return receipt


def consume(store,machine,project,subject,phase,clock,enabled,observed_turns,*,worker=None,capacity=None,
            verify_assignment=None, adopted=None):
    key=require_request(subject,phase,observed_turns,worker)
    for _ in range(8):
        tip,state=store.read()
        require_owned_project(state,machine,project,subject,enabled)
        if verify_assignment is not None:
            verify_assignment(state)
        row=state.get("nativeReviewPermits",{}).get(key,{})
        stage="conformance" if subject["operation"]=="conform" else "plan"
        stage_key=f"{subject['issue']}/{stage}"
        charge=key+"/"+str(observed_turns)
        replay=replay_reservation(state,key,phase,charge,worker,row,stage_key,adopted)
        if replay:
            return replay
        require_admission(state,subject,phase,row,stage,stage_key,charge,clock)
        from .directions import require_released
        require_released(state,subject["issue"],stage)
        prior,central=stage_position(state,subject,stage,stage_key,observed_turns)
        if phase=="inspect":
            return dict(id=key,status="eligible")
        if phase!="hook":
            state.setdefault("nativeReviewCharges",{})[stage_key]=prior-central+1
        status={"hook":"checked","launch":"spent","ordinary":"charged"}[phase]
        if phase=="ordinary":
            state.setdefault("nativeReviewAttempts",{})[charge]=dict(subject=subject,ordinal=prior+1)
        else:
            row["status"]=status
        result=dict(id=key,status=status)
        if worker is not None:
            receipt=reserve_worker(state,subject,worker,capacity,project,charge,prior,stage,stage_key,phase,clock,adopted)
            result.update(status="reserved",action=receipt)
        try:
            store.append(tip,state)
            return result
        except Conflict:
            continue
    raise Conflict("review exception consumption needs journal reconciliation")
