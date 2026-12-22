"""A developer correction that is only a finding about the pull request's risk rationale is not a developer's to make.

A delivery review's Not Ready about the rationale of the pull request's risk assessment goes, at the verdict, to the risk
recheck (delivery_publish.route_risk_finding): a developer cannot change the pull request's metadata. A Task that already
carries such a finding as its recorded gate correction, or stands at the Governor's stop for the review that was run to its
limit on it, was recorded before that route existed. `sweep` gives it the same route, by the same classification and the
same function: the recheck once for a head and finding, and the Governor's one case when the recheck keeps the rationale.
A correction with any other finding in it is not touched."""
import json
from pathlib import Path
import sys

from .delivery_publish import risk_findings,route_risk_finding
from .dispatch import Refused
from .plans import read_plan

SPENT="no step is left to the team"
FAULTS=(OSError,KeyError,TypeError,ValueError,RuntimeError,Refused)


def storage(cfg):
    return Path(cfg["witness"]).with_suffix(".pr-evidence")


def brief(cfg,task,*,load=read_plan):
    """The delivery review's brief the Task's recorded gate correction is, when every finding in it is about the risk rationale
    of the published head and nothing else (no failed criterion, check or review comment) is in it; else None."""
    gate=task.get("gateCorrection") or {}
    published=task.get("publication") or {}
    if not gate.get("digest") or task.get("correction")!=gate["digest"] or task.get("active"):
        return None
    try:
        found=json.loads(load(storage(cfg),gate["digest"]))
    except (OSError,ValueError,Refused):
        return None
    findings=found.get("findings") if isinstance(found,dict) else None
    if (not findings or not isinstance(findings,list) or len(risk_findings(findings))!=len(findings)
            or found.get("gate")!="delivery-review" or found.get("criteria") or found.get("gateRows") or found.get("checks") or found.get("threads")
            or not (found.get("receipt") and found.get("pr") and found.get("head")==gate.get("head")==published.get("head"))):
        return None
    return found


def spent_stop(task,found):
    """Whether the Task is parked at the Governor's stop for the delivery review that was run to its limit on this very correction."""
    own=task.get("ownerDecision") or {}
    return (own.get("governor")=="stop" and own.get("stage")=="delivery-review" and SPENT in str(own.get("stopped") or "")
            and own.get("correction")==(task.get("gateCorrection") or {}).get("digest") and own.get("head")==found["head"]
            and not own.get("productQuestion") and not own.get("ownerChoice"))


def owed(cfg,task,*,load=read_plan):
    """The brief to route when the Task waits for a developer to make it, or stands at the stop of the spent review of it."""
    if task.get("stage") not in ("development","owner-decision"):
        return None
    found=brief(cfg,task,load=load)
    if found and task["stage"]=="owner-decision" and not spent_stop(task,found):
        return None
    return found


def reroute(cfg,state,issue,task,found,now):
    """Take the correction off the developer and send it the way a fresh verdict goes. Returns what was done."""
    parked=task["stage"]=="owner-decision"
    if parked:
        from .owner_stop import resume
        resume(state,issue,task,grant=0)
        task.pop("slotResumed",None)
        task.update(slotWait=now)
    gate=task.pop("gateCorrection")
    task["correction"]=None
    review=(state.get("actions",{}).get(found["receipt"]) or {})
    try:
        prior=json.loads(read_plan(storage(cfg).with_suffix(".review-evidence"),review["evidence"]))
    except (OSError,KeyError,ValueError,TypeError,Refused):
        prior=None
    receipt=dict(issue=issue,pr=found["pr"],head=found["head"],action=found["receipt"])
    if route_risk_finding(state,task,receipt,dict(findings=found["findings"]),storage(cfg),prior):
        where="the risk recheck of its conformance reviewer, or the Governor's one case when that reviewer already answered on this head"
    else:
        task.update(stage="verify-task-completion",gateRechecked=found["receipt"])
        where="the completion check, which measures the head again: this finding was already routed once for this head"
    return (f"correction {gate['digest'][:12]} is only a finding about the pull request's risk rationale, which no developer can "
            f"change: {'its stop is lifted and ' if parked else ''}the Task goes to {where}")


def sweep(cfg,store,snapshot,enabled,*,write=None,clock=None,out=None):
    """Route every Task whose recorded correction is only a risk-rationale finding, and lift the stop of a spent delivery review
    of it. A Task whose brief cannot be read is left as it is, and one Task never stops another. True when anything changed."""
    import time
    from .owner_stop import _write
    say=out or (lambda text: print(text,file=sys.stderr,flush=True))
    changed=False
    for key,task in snapshot.get("tasks",{}).items():
        try:
            if key in snapshot.get("landedTasks",{}) or not owed(cfg,task):
                continue
            done=[]

            def change(state,live,key=key):
                found=owed(cfg,live)
                if found:
                    done.append(reroute(cfg,state,int(key),live,found,int((clock or time.time)())))

            if (write or _write)(store,snapshot,enabled,key,task,change) and done:
                changed=True
                say(f"Task #{key} {done[0]}")
        except FAULTS as error:
            from .seat_yield import fault
            say(f"Task #{key} risk-rationale correction left as it is: {fault(error)} {str(error)[:200]}")
    return changed
