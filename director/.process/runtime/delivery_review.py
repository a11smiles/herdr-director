"""Admit an independent hourly reviewer from the broker's measured Complete queue."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from .plans import read_plan, save_bytes
from .dispatch import BudgetExhausted, Refused, check_epoch, reserve


def review_cause(prepared):
    cause = f'review/{prepared["pr"]}/{prepared["head"]}'
    return cause + "/" + prepared["inputs"] if "inputs" in prepared else cause


def repair_owed(state,issue):
    """Whether the process is still repairing a published Task after its last review: its publication or
    completion check is running, its conformance reviewer owes the risk verdict the process asked for, or the gates
    its last Not Ready named are not yet measured again. A review of it now would only repeat the last finding."""
    task=state.get("tasks",{}).get(str(issue))
    published=(task or {}).get("publication") or {}
    if not task or not published.get("pr") or str(issue) in state.get("landedTasks",{}):
        return False
    from .workflow import kept_recheck,risk_recheck_owed
    if task.get("stage") in ("publish-task-pr","verify-task-completion") or risk_recheck_owed(
            task,published.get("head"),kept_recheck(state,issue,task,"conformance")):
        return True
    from .task_publication import returned_gate
    return task.get("stage")=="complete" and bool(returned_gate(state,str(issue),task))


RERUNS=2
AGAIN="/again/"


def review_holder(state,issue):
    """The registered Task, or the adopted existing PR, whose delivery this review judges."""
    return state.get("tasks",{}).get(str(issue)) or state.get("migrationInventory",{}).get(str(issue)) or {}


def issue_registered(state,issue):
    return str(issue) in state.get("tasks",{})


def ruled_since(state,issue,review):
    """Whether the Governor ruled on a stop of this registered Task after this review began to judge (after it settled, for a
    record without its start): the review was the ground of that stop, and a Task the ruling resumed is judged by a new review
    of its then-current state."""
    task=state.get("tasks",{}).get(str(issue)) or {}
    began=review.get("reservedAt")
    settled=review.get("settledAt") or 0
    return any(row.get("stage")=="stop" and row.get("choice") and ((row.get("at") or 0)>began if began else (row.get("at") or 0)>=settled)
               for row in task.get("governorRulings",[]))


CORRECTING=("conformance","security","qa")


def corrected_since(state,issue,review):
    """Whether what this review judged was corrected after it: the Governor ruled on a stop of the Task, or a conformance (risk
    recheck), security or QA turn of the Task that was reserved after the review settled ended approved. The review was the
    ground of that stop, and what is judged now is the Task as corrected: its earlier reviews are not counted against the limit."""
    settled=review.get("settledAt") or 0
    return ruled_since(state,issue,review) or any(
        state["actions"][name].get("status")=="settled" and state["actions"][name].get("disposition")=="approved"
        and (state["actions"][name].get("reservedAt") or 0)>settled
        for stage in CORRECTING for name in state.get("stages",{}).get(f"{issue}/{stage}",[]) if name in state["actions"])


def review_runs(state,issue,cause):
    """Every review admitted for this evidence, in order: the first and the ones the process ran again."""
    base=cause.split(AGAIN)[0]
    rows=[state["actions"][key] for key in state.get("stages",{}).get(f"{issue}/delivery-review",[])]
    return [row for row in rows if row["cause"]==base or row["cause"].startswith(base+AGAIN)]


def awaiting_review(state,issue):
    """Whether the Task waits for its delivery review. A registered Task does only at `complete`: a ruling that sent it back to
    development leaves the completion check it had, and that stale `complete` is not a Task waiting for a review."""
    own=review_holder(state,issue)
    return own.get("stage")=="complete" if issue_registered(state,issue) else (own.get("completionCheck") or {}).get("next")=="complete"


def rerun_owed(state,issue,last,slot):
    """Why the process runs this settled review again by itself, or None.

    A review that ended with no verdict judged nothing: it is not a Not Ready. A Not Ready that passed every
    criterion named a delivery gate; once the process has measured the gates again and they hold, a later hourly
    review looks at them as they now stand."""
    if last.get("status")!="settled":
        return None
    if not last.get("assessment") and (last.get("missingVerdict") or last.get("idleClosed") or last.get("disposition") in
                                       {"interrupted","not-delivered","referred-to-owner","exhausted"}):
        return "it ended without a verdict"
    own=review_holder(state,issue)
    done=awaiting_review(state,issue)
    if (last.get("disposition") in {"revision-required","exhausted"} and own.get("gateRechecked")==last["id"] and done
            and last.get("slot")!=slot):
        return "the gates its Not Ready named were measured again and hold"
    return None


def review_step(state,issue,runs,slot):
    """What the scheduled review does with a candidate whose reviews of this evidence are `runs`, as (step, why, counted): "launch"
    (none yet), "again" (the process runs the last one again), "stop" (it was run again as often as it is and would say the same:
    the Governor rules), "held" (stopped on this review for the Governor) or None (nothing to launch). The reviews a Governor ruling
    came after grounded that stop and are not counted again. ONE answer for the scheduled job and for the request made on demand."""
    if not runs:
        return "launch",None,0
    from .stop_rulings import STOP
    stopped=review_holder(state,issue).get("ownerDecision") or {}
    if stopped.get("governor")==STOP and stopped.get("stage")=="delivery-review":
        return "held",None,0
    why=rerun_owed(state,issue,runs[-1],slot)
    if not why and awaiting_review(state,issue) and runs[-1].get("disposition")!="approved" and corrected_since(state,issue,runs[-1]):
        why="what it judged was corrected after it"
    if not why:
        return None,None,0
    counted=[run for run in runs if not corrected_since(state,issue,run)]
    return ("again" if len(counted)<=RERUNS else "stop"),why,len(counted)


def extend_review(state,issue,stage,last,slot):
    """Give the review stage one more turn when its last turn does not end it: that turn gave no verdict, judged
    an earlier head, or named gates the process has since measured again. Recorded, and at most RERUNS times."""
    own=review_holder(state,issue)
    given=own.get("reviewExtensions",[])
    spent=[name for name in given if name not in state["actions"] or not corrected_since(state,issue,state["actions"][name])]
    if not own or not last or last["id"] in given or len(spent)>=RERUNS:
        return False
    current=own.get("head") or (own.get("publication") or {}).get("head")
    if not (rerun_owed(state,issue,last,slot) or (last.get("disposition")=="exhausted" and (
            last.get("head")!=current or own.get("gateRechecked")==last["id"]
                                                                        or corrected_since(state,issue,last)))):
        return False
    turns=dict(own.get("ownerTurns",{}))
    turns[stage]=turns.get(stage,0)+1
    own.update(ownerTurns=turns,reviewExtensions=[*given,last["id"]])
    return True


def admit_review(state,issue,stage,cause,epoch,*,slot,evidence):
    check_epoch(state,epoch)
    if str(issue) in state.get("landedTasks",{}):
        raise Refused("task already landed")
    if stage != "delivery-review":
        raise Refused("hourly inventory admits only delivery reviewers")
    job = state["jobs"][slot]
    prepared = job.get("preparations",{}).get(str(issue),{})
    row = next((candidate for candidate in job["candidates"] if candidate["issue"] == issue),None)
    if (job["job"] != "completed-work-review" or job["state"] == "complete" or not row
            or prepared.get("next") != "review-evidence" or prepared.get("evidence") != evidence
            or (prepared["pr"],prepared["head"]) != (row["pr"],row["head"])
            or cause.split(AGAIN)[0] != review_cause(prepared)):
        raise Refused("delivery review must match the measured Task, PR and head")
    history = state["stages"].get(f"{issue}/{stage}",[])
    for key in history:
        action = state["actions"][key]
        if action["cause"] == cause:
            return action
    if row["claim"] != "free":
        raise Refused("another reviewer holds this PR head")
    task = state.get("tasks",{}).get(str(issue))
    if task is None:
        migrated=state.get("migrationInventory",{}).get(str(issue),{})
        result=migrated.get("completionCheck") or {}
        if (migrated.get("verifyCompletion") and migrated.get("completionSource")==migrated.get("evidence")
                and result.get("next")=="complete" and all(
                    migrated.get(k)==result.get(k)==row[k] for k in ("pr","head"))):
            # An existing PR the process completed itself needs no registered history: its review starts a fresh budget.
            task=migrated.get("registration") or dict(historyBaseline=dict(remaining={stage:5}))
    if not task or "historyBaseline" not in task:
        raise Refused("commissioned review history required")
    if task.get("active"):
        raise Refused("task still has an active implementation stage")
    if repair_owed(state,issue):
        raise Refused("the process is still repairing this Task after its last review")
    if sum(a["stage"] == stage and a["status"] != "settled" for a in state["actions"].values()) >= 3:
        raise Refused("three hourly reviews already admitted")
    if history:
        last=state["actions"][history[-1]]
        extend_review(state,issue,stage,last,slot)
        if last.get("disposition")=="exhausted" and last["id"] not in review_holder(state,issue).get("reviewExtensions",()):
            # The stage's last turn stands and the process has no further review of its own to give.
            raise BudgetExhausted("stage limit reached")
    action = reserve(state,issue,stage,cause,epoch,verified_delivery_head=bool(history))
    action.update(slot=slot,pr=row["pr"],head=row["head"],evidence=evidence)
    return action


def verify_assessment(packet,action,assessment,outcome):
    if packet["pull"].get("pendingChecks") or packet["pull"].get("checkRollup") in {"PENDING","EXPECTED"}:
        raise Refused("pending CI keeps the Task Complete")
    keys = {"issue","pr","head","evidence","criteria","checks","findings"}
    manual = packet["provenance"].get("manual",[])
    if manual or assessment.get("provenance")==[]:
        keys.add("provenance")
    if (set(assessment) != keys
            or (assessment["issue"],assessment["pr"],assessment["head"],assessment["evidence"]) !=
               (action["issue"],action["pr"],action["head"],action["evidence"])):
        raise Refused("delivery assessment must identify its assigned evidence and PR head")
    if manual:
        decisions = assessment["provenance"]
        if (not isinstance(decisions,list) or [d["claim"] for d in decisions] != manual
                or any(set(d) != {"claim","verified","evidence"} or type(d["verified"]) != bool
                       or not isinstance(d["evidence"],str) or not d["evidence"].strip() for d in decisions)):
            raise Refused("each unverifiable provenance claim needs an independent evidence citation")
    criteria = packet["task"]["criteria"]
    results = assessment["criteria"]
    if not isinstance(results,list) or [r.get("number") for r in results] != [c["number"] for c in criteria]:
        raise Refused("delivery assessment must cover every written criterion in order")
    for row in results:
        if (set(row) != {"number","result","evidence"} or row["result"] not in {"passed","failed","unverified"}
                or not isinstance(row["evidence"],str) or not row["evidence"].strip()):
            raise Refused("each reviewed criterion requires its result and evidence")
    checks,findings = assessment["checks"],assessment["findings"]
    if (not isinstance(checks,list) or not checks or not isinstance(findings,list)
            or not all(isinstance(line,str) and line.strip() for line in checks+findings)):
        raise Refused("delivery assessment must name the verified checks and findings")
    if outcome == "approved":
        from .pull_review import hosted_checks_failed
        qa,exempt,pr = packet["qaGate"],packet["exemptions"],packet["pull"]
        trunk = packet["trunk"]
        if (not results or any(row["result"] != "passed" for row in results) or findings or packet["task"]["criterionProblems"]
                or hosted_checks_failed(pr) or pr["unresolved"] or pr.get("reviewedHead") is False or pr["draft"] or pr["state"] != "OPEN" or pr["mergeable"] != "MERGEABLE"
                or (qa["required"] and not qa["passed"]) or (exempt["required"] and not exempt["eligible"])
                or (trunk["required"] and not trunk["passed"])
                or packet["provenance"].get("exit",0) != 0
                or (manual and not all(d["verified"] for d in assessment["provenance"]))
                or not packet["metadata"]["current"] or not packet["metadata"]["valid"]):
            raise Refused("Ready conflicts with the recorded review evidence")
    elif outcome != "revision-required" or not findings:
        raise Refused("Not Ready requires reported findings")


def assessment_bytes(area,digest,*,limit=131072):
    if not isinstance(digest,str) or not re.fullmatch("[a-f0-9]{64}",digest):
        raise Refused("signed delivery assessment required")
    fd = os.open(Path(area)/"outbox"/(digest+".assessment"),os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as reply:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Refused("delivery assessment must be a regular file")
        raw = reply.read(limit+1)
    if len(raw)>limit or hashlib.sha256(raw).hexdigest() != digest:
        raise Refused("delivery assessment differs from its signed receipt")
    return raw


def receive_assessment(area,archive,action,digest,outcome,*,validate=verify_assessment):
    raw = assessment_bytes(area,digest)
    packet = json.loads(read_plan(archive,action["evidence"]))
    verified = validate(packet,action,json.loads(raw),outcome)
    save_bytes(archive,raw)
    return verified
