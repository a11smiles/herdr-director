"""End every registered Task that reached owner-decision the same way.

A development referral with delivered work goes on to review. Any other stop parks the Task: its lead is settled and
its terminal closed, its slot goes to other work, the issue gets one notice, and one Alert asks its owner only when
an answer is what resumes it."""
import hashlib
import subprocess
import sys
import threading
import time

from .authority import canonical
from .dispatch import Refused,check_epoch,exhausted_stages,last_turn,refunded_turns,turns_used
from .journal import Conflict
from .owner_park import post_notice
from .seat_yield import fault


MARK="<!-- process-owner-stop receipt=%s -->"
RESUME,HOLD="resume-with-five-more-turns","keep-parked"
WORK=("refinement","plan","development","conformance","qa","completion")
STOPPED=frozenset(("exhausted","referred-to-owner"))


def parked(task):
    """Whether this registered Task waits for its owner with its team released."""
    return bool(task) and task.get("stage")=="owner-decision" and bool(task.get("ownerDecision"))


def stopping_action(state,issue,task):
    """The settled turn that stopped this Task, or None when no turn of its own did."""
    named=state["actions"].get(task.get("exhaustedLaunch"))
    if named:
        return named
    rows=[state["actions"][key] for stage in WORK for key in state.get("stages",{}).get(f"{issue}/{stage}",[])]
    rows=[row for row in rows if row.get("status")=="settled" and row.get("disposition") in STOPPED]
    return max(rows,key=lambda row:(row.get("settledAt",0),row.get("ordinal",0))) if rows else None


def spent_correction(state,issue,task):
    """The rejection this Task must correct although development has no turn left, or None.

    The lead's next step would be a correction the broker refuses, and no turn of the Task's own ended a stage:
    without a route to the owner it idles with a team."""
    from .director_channel import correction_for_head
    if (task.get("stage") not in ("conformance","qa") or task.get("active") or task.get("gateDecision")
            or not correction_for_head(state,issue,task) or not exhausted_stages(state,task,issue,["development"])):
        return None
    history=state.get("stages",{}).get(f"{issue}/{task['stage']}",[])
    return state["actions"][history[-1]]


def finding_summary(finding,limit=260):
    """One line naming what a review found, for the owner's notice and Alert."""
    rows=finding.get("findings") if isinstance(finding,dict) and isinstance(finding.get("findings"),list) else [finding]
    row=rows[0] if rows and isinstance(rows[0],dict) else {}
    text=" ".join(str(row.get("observed") or row.get("expected") or "").split())
    return text if len(text)<=limit else text[:limit].rsplit(" ",1)[0]+" (shortened)"


def route_spent(state,issue,task,now,summary=None):
    """Send a Task whose correction has no development turn left to its owner, and park it in the same step."""
    review=spent_correction(state,issue,task)
    if not review:
        return
    task["spentStage"]=dict(stage="development",back=task["stage"],receipt=review["id"],
                            **({"summary":summary} if summary else {}))
    task["stage"]="owner-decision"
    forward_or_park(state,issue,task,now)


def describe(state,issue,task,last,now):
    """What stopped the Task, where it resumes, and whether an answer from its owner is what moves it."""
    gate=task.get("gateDecision")
    spent=task.get("spentStage")
    if spent and not gate:
        reason=f"the {spent['stage']} turn budget is used up and the {spent['back']} review still has an open finding"
        if spent.get("summary"):
            reason+=": "+spent["summary"].rstrip(".")
        return dict(stage=spent["stage"],resume=spent["back"],receipt=spent["receipt"],reason=reason,ask=True,at=now)
    stage=last["stage"] if last else "plan" if not task.get("approvedPlan") else "development"
    # A refinement draft is a turn of the plan stage.
    back="plan" if stage=="refinement" else stage
    receipt=last["id"] if last else hashlib.sha256(canonical([state["project"],issue,"owner-stop",state["epoch"]])).hexdigest()
    if gate:
        # The delivery gate has its own Alert, and a hold the owner chose stays until the owner moves the PR.
        if gate.get("ownerAnswer"):
            return dict(stage="completion",resume="completion",receipt=gate.get("digest") or receipt,
                        reason="you kept the delivery hold",ask=False,gate=True,at=now)
        held=str(gate.get("held") or gate.get("reason"))
        from .adjudication import GATE_HELD
        if held.startswith(GATE_HELD[2]):
            # The Governor already ruled on this gate and kept the hold: it is not asked the same thing again. What
            # it ruled on is recorded, so a new kit release or a change of the Task has the gates measured again
            # (stop_rulings.reexamine), as every other hold that waits for a repair is looked at again.
            from .stop_rulings import examined
            return dict(stage="completion",resume="completion",receipt=gate.get("digest") or receipt,ask=False,gate=True,at=now,
                        process=True,examined=examined(state,issue),
                        reason="the Governor kept the delivery hold and nobody else is asked: "+held)
        # A gate the process holds with no route left is the Governor's to rule on (stop_rulings): a ruling that
        # resumes it gives the spent stages turns and has the gates measured again.
        return dict(stage="completion",resume="verify-task-completion",receipt=gate.get("digest") or receipt,ask=True,at=now,
                    reason="its delivery gate is held and the process has no route left: "+str(gate.get("held") or gate.get("reason")))
    if not last:
        reason="automatic plan review used all its turns" if stage=="plan" else "no turn is left to continue it"
    elif last.get("disposition")=="referred-to-owner":
        reason=("the reviewer session ended without a verdict" if last.get("missingVerdict")
                else f"the {stage} worker referred it without delivering a change"
                +(", as the turn before it did on the same head; that head was reviewed again in between and nothing changed, "
                  "so no further turn or review is given" if last.get("referralLoop") else ""))
    elif last.get("interruptedEvidence") or task.get("interruptedWorker")==last["id"]:
        reason="the developer session was interrupted on its last turn"
    elif task.get("exhaustedLaunch")==last["id"]:
        reason=f"the {stage} worker could not be launched on its last turn"
    else:
        reason=f"the {stage} turn budget is used up"
    return dict(stage=stage,resume=back,receipt=receipt,reason=reason,ask=True,at=now)


def refundable(state,issue,task):
    """The rejection that stopped this Task as its stage's last turn although overturned turns are owed back to it."""
    own=task.get("ownerDecision") or {}
    if own.get("scope") or own.get("scopeHandoff"):
        # Stopped for a plan scope decision, not by that rejection: the turns the stop left uncounted make the
        # rejection look refundable, and a refund would end the stop with its scope undecided and review the same
        # unchanged head once more.
        return None
    last=stopping_action(state,issue,task)
    if (not last or last["stage"] not in ("conformance","qa") or last.get("disposition")!="exhausted" or not last.get("finding")
            or task.get("gateDecision") or task.get("exhaustedLaunch") or own.get("held") or own.get("waitsOn") or own.get("waitsOnTasks") or own.get("waitsOnFiling") or last_turn(state,last)
            or last["ordinal"]<5 or state.get("stages",{}).get(f"{issue}/{last['stage']}",[])[-1:]!=[last["id"]]):
        return None
    return last


def restore_refunded(state,issue,task,last):
    """Return the Task to its review stage with that turn standing as the ordinary rejection it was."""
    from .reviews import record_stop
    last["disposition"]="revision-required"
    # The Task gave its slot up when it parked: it takes the next free one in its turn, like a resumed Task.
    task.update(stage=last["stage"],active=None,slotWait=int(time.time()))
    state.get("reviewAssignments",{}).pop(last["id"],None)
    record_stop(state,task,last)
    # A park already told and asked ends here: its Alert goes stale and the team service admits a lead again.
    moved_on(state,issue,task)


def unsupplied_rounds(cfg,state,issue,task):
    """The review turns of this Task that judged it without the issue text its criteria name: the process attached no
    issues/ folder to their grant (a worker runs offline and could not read the tracker), so what they rejected or
    referred was the missing text, not the work. Turns whose grant is not on disk are not judged."""
    from .issue_text import numbers
    from .worker_receipts import action_area
    mirror=task.get("trackerMirror") or {}
    found=[]
    if mirror.get("changed"):
        # The process wrote the criterion this head delivers to its issue after these reviews read the old words.
        for stage in ("conformance","qa"):
            for key in state.get("stages",{}).get(f"{issue}/{stage}",[]):
                row=state["actions"][key]
                if (key not in task.get("processFaultTurns",[]) and row.get("disposition") in ("revision-required","referred-to-owner")
                        and row.get("inputHead")==mirror.get("head") and row.get("settledAt",0)<=mirror.get("at",0)):
                    found.append(key)
    if not numbers(*(task.get("criteria") or [])):
        return found
    for stage in ("conformance","qa"):
        for key in state.get("stages",{}).get(f"{issue}/{stage}",[]):
            row=state["actions"][key]
            if key in found or key in task.get("processFaultTurns",[]) or row.get("disposition") not in ("revision-required","referred-to-owner"):
                continue
            try:
                grant=action_area(cfg,key)/"grant"
                if grant.is_dir() and not (grant/"issues").exists():
                    found.append(key)
            except (OSError,Refused):
                continue
    return found


def credit_unsupplied(cfg,store,snapshot,enabled):
    """Count those turns as lost to a fault of the process (dispatch.process_fault_turns), before any park is decided
    on the turns a Task has used. Returns whether anything was written."""
    changed=False
    for key,task in snapshot.get("tasks",{}).items():
        if task.get("stage") not in ("conformance","qa","owner-decision") or key in snapshot.get("landedTasks",{}):
            continue
        found=unsupplied_rounds(cfg,snapshot,int(key),task)
        if found:
            changed|=_write(store,snapshot,enabled,key,task,
                            lambda state,live:live.update(processFaultTurns=[*live.get("processFaultTurns",[]),*found]))
    return changed


def faulted_park(state,issue,task):
    """The review turn that parked this Task for its owner although the process had not supplied the issue text it
    needed (it is credited as a process-fault turn), or None."""
    own=task.get("ownerDecision") or {}
    last=stopping_action(state,issue,task)
    if (not own.get("ask") or own.get("held") or own.get("waitsOn") or own.get("waitsOnTasks") or own.get("waitsOnFiling")
            or not last or last["stage"] not in ("conformance","qa") or last.get("disposition")!="referred-to-owner"
            or last["id"] not in task.get("processFaultTurns",[])
            or state.get("stages",{}).get(f"{issue}/{last['stage']}",[])[-1:]!=[last["id"]]):
        return None
    return last


def restore_faulted(state,issue,task,last):
    """Undo that park: the review that was referred without the text is not a review of the head, so the stage is
    owed again with what its turn took (its recheck, the Governor's dismissal it carried), and the Alert is withdrawn."""
    from .workflow import restore_recheck
    last["missingVerdict"]=True
    restore_recheck(state,last)
    if last.get("dispute"):
        task["disputedReview"]=dict(last["dispute"])
    task.update(stage=last["stage"],active=None,slotWait=int(time.time()))
    state.get("reviewAssignments",{}).pop(last["id"],None)
    moved_on(state,issue,task)


ALERT_GAP=120
LIVE_ALERT=("pending","reserved","open")


def alert_live(state,own):
    """Whether the Alert of this park is queued or open: one that is answered, withdrawn or never made is not."""
    action="owner-stop/"+str(own.get("receipt"))
    return any(rec.get("action")==action and rec.get("state") in LIVE_ALERT and not rec.get("withdrawn")
               for rec in state.get("questions",{}).values())


def alert_owed(task):
    """Whether this Task's own record has it wait on its owner through an Alert of its own."""
    from .stop_kinds import asks_owner_of
    own=task.get("ownerDecision") or {}
    return bool(task.get("stage")=="owner-decision" and not task.get("active") and asks_owner_of(own)
                and not own.get("waitsOn") and not own.get("verify"))


def requeue_alert(state,issue,task,now):
    """Name the park anew so that its Alert is a new one: the earlier key was answered, closed or never launched."""
    own=task["ownerDecision"]
    rounds=own.get("alertFaults",0)+1
    own.update(alertFaults=rounds,receipt=hashlib.sha256(canonical([own["receipt"],"alert-fault",rounds])).hexdigest())
    for name in ("question","alertGap"):
        own.pop(name,None)


def check_alerts(store,snapshot,enabled,clock):
    """Every Task the record says waits on its owner has an Alert within ALERT_GAP seconds, or it is raised again under a
    fresh key and the fault is logged: a panel that says "waiting on you" with nothing to answer is the process's fault."""
    changed=False
    for key,task in snapshot.get("tasks",{}).items():
        if key in snapshot.get("landedTasks",{}) or not alert_owed(task):
            continue
        own=task["ownerDecision"]
        now=int(clock())
        if alert_live(snapshot,own):
            if own.get("alertGap"):
                changed|=_write(store,snapshot,enabled,key,task,lambda state,live:live["ownerDecision"].pop("alertGap",None))
        elif not own.get("alertGap"):
            changed|=_write(store,snapshot,enabled,key,task,lambda state,live:live["ownerDecision"].update(alertGap=now))
        elif now-own["alertGap"]>=ALERT_GAP:
            print(f"Alert fault: Task #{key} waits on its owner and has had no live Alert for {now-own['alertGap']} seconds; "
                  "it is raised again under a fresh key",file=sys.stderr,flush=True)
            changed|=_write(store,snapshot,enabled,key,task,lambda state,live:requeue_alert(state,int(key),live,now))
    return changed


def restore_fault_hold(state,issue,task,now):
    """A park an earlier release made for its owner on a fault of the process is held for the process's repair instead: no
    Governor turn, no Alert (this stop has a new receipt, so the Alert asked about the old one goes stale and is withdrawn)."""
    from .stop_rulings import task_stop
    own=task["ownerDecision"]
    state.get("reviewAssignments",{}).pop(own.get("receipt"),None)
    held={key:value for key,value in task_stop(state,issue,task,own,now).items() if key not in ("noticed","question")}
    held["receipt"]=hashlib.sha256(canonical([own["receipt"],"process-fault-held"])).hexdigest()
    task["ownerDecision"]=held


def credited_stage(state,issue,task):
    """Whether this park asks the owner because a stage had no turn left, although counted without the turns the process
    lost (host-refused rounds, process-defect rounds) the stage has one: the park is undone."""
    from .stop_rulings import spent_stage
    own=task.get("ownerDecision") or {}
    stage=spent_stage(own)
    return bool(stage and own.get("ask") and own.get("governorSpent") and not own.get("held") and not task.get("active")
                and not exhausted_stages(state,task,issue,[stage]))


def restore_credited_stage(state,issue,task,now):
    """Undo that park: the Task goes on from where it stood, its Alert is withdrawn, no turn is granted."""
    resume(state,issue,task,grant=0)
    task.pop("slotResumed",None)
    task.update(slotWait=now)


def governor_credited(state,issue,task):
    """Whether this park asks the owner because the Governor's turns were spent, although counted without the turns
    the process lost the Governor has one left: the ruling is the Governor's, not the owner's."""
    own=task.get("ownerDecision") or {}
    return bool(own.get("ask") and own.get("governorSpent") and not own.get("governor") and not own.get("held")
                and refunded_turns(state,issue,"governor") and not task.get("active")
                and (own.get("asked") or own.get("resume") in ("conformance","qa"))
                and not exhausted_stages(state,task,issue,["governor"]))


def restore_governor(state,issue,task,now):
    """Withdraw that question: its Alert goes stale, no owner is asked, and the Governor rules on the stop."""
    from .stop_rulings import task_stop
    from .stop_rulings import NO_TURNS,rows
    own=task["ownerDecision"]
    state.get("reviewAssignments",{}).pop(own.get("receipt"),None)
    if not own.get("asked"):
        # A review loop that used the Governor's turns (convergence.restop): its case opens again, with its ruling.
        from .convergence import SPENT,ruling_stop
        for row in task.get("governorRulings",[]):
            if str(row.get("case","")).startswith("convergence/") and row.get("reason")==SPENT:
                row["credited"]=True
        again=ruling_stop(state,issue,task,None if task.get("spentStage") else stopping_action(state,issue,task),now)
        if again:
            task["ownerDecision"]={key:value for key,value in again.items() if key!="noticed"}
            task["ownerDecision"]["receipt"]=hashlib.sha256(canonical([own["receipt"],"governor-credited"])).hexdigest()
        return
    for row in rows(task):
        if str(row.get("case","")).startswith(f"stop/task/{own['asked']}/") and row.get("reason")==NO_TURNS:
            row["credited"]=True
    task["ownerDecision"]={key:value for key,value in task_stop(state,issue,task,own,now).items() if key!="noticed"}
    task["ownerDecision"]["receipt"]=hashlib.sha256(canonical([own["receipt"],"governor-credited"])).hexdigest()


def forward_or_park(state,issue,task,now):
    """Carry the Task forward when its stop is a development referral with delivered work, else park it."""
    from .workflow import forward_referral
    last=refundable(state,issue,task)
    if last:
        restore_refunded(state,issue,task,last)
        return
    last=None if task.get("spentStage") else stopping_action(state,issue,task)
    if last and last["stage"]=="development" and last.get("disposition")=="referred-to-owner" and forward_referral(state,issue,last):
        return
    if (last and last.get("missingVerdict") and not task.get("gateDecision")
            and not exhausted_stages(state,task,issue,[last["stage"]])):
        # A reviewer session that ended without a verdict is no decision for the owner: the review runs again
        # within the stage's turn budget.
        task.update(stage=last["stage"],active=None,ownerReopened=[last["id"]])
        state.get("reviewAssignments",{}).pop(last["id"],None)
        return
    from .convergence import ruling_stop
    if last and last["stage"]=="development" and last.get("disposition")=="referred-to-owner" and last.get("scopeAsked"):
        # The referral names files outside the plan and its lead has no decision left for it: the Governor's scope kind.
        from .scope_amendment import scope_stop
        own=scope_stop(state,issue,task,last,last["scopeAsked"],now)
    else:
        # A loop that used its turns with a review finding open goes to the Governor, never to the owner.
        own=task["ownerDecision"]=ruling_stop(state,issue,task,last,now) or describe(state,issue,task,last,now)
    if own.get("ask") and not own.get("governor"):
        # No stop asks its owner to resume it: the Governor decides how it goes on.
        from .stop_rulings import task_stop
        own=task["ownerDecision"]=dict(task_stop(state,issue,task,own,now),noticed=True)
        if own.get("defect"):
            own.pop("noticed")
    # The Alert and the notice carry this stop; the Director is not reminded of a Task that has no team.
    for key in (own["receipt"],own.get("asked")):
        state.get("reviewAssignments",{}).pop(key,None)
    lead=state["actions"].get(state.get("issueTeams",{}).get(str(issue)))
    if lead and lead["epoch"]==state["epoch"] and lead["status"]!="settled":
        lead.update(status="settled",disposition="owner-decision")


def notice(own):
    if own.get("governor"):
        from .convergence import notice_lines as ruling_lines
        return "\n".join([MARK%own["receipt"],"",*ruling_lines(own)])
    if own.get("waitsOn"):
        from .question_hold import notice_lines
        return "\n".join([MARK%own["receipt"],"",*notice_lines(own)])
    if own.get("verify"):
        from .operational import notice_lines as verify_lines
        return "\n".join([MARK%own["receipt"],"",*verify_lines(own)])
    lines=[MARK%own["receipt"],"",f"Product owner: work on this Task stopped at {own['stage']}: {own['reason']}.",
           "The team has been released and its slot went to other work."]
    if own.get("ask"):
        lines.append("Answer the Alert for this Task in Herdr: one answer resumes it with five more turns in each used-up "
                     "stage, the other keeps it parked.")
    elif own.get("process"):
        lines.append("No answer is needed.")
    elif own.get("gate"):
        lines.append("The delivery-gate decision for its PR moves it on.")
    return "\n".join(lines)


def packet(state,issue,task,own):
    evidence=(f"Task #{issue} stopped at {own['stage']} (receipt {own['receipt'][:12]}). {RESUME} gives every used-up stage "
              f"five more turns and assigns a new team. {HOLD} leaves it parked with no team.")
    return dict(project=state["project"],issue=issue,action="owner-stop/"+own["receipt"],category="implementation",
                criteria=task.get("criteria",[]),risk="unknown",options=[RESUME,HOLD],evidence=evidence,
                measurement=hashlib.sha256(evidence.encode()).hexdigest())


def question(cfg,store,state,issue,task,own):
    from .alerts import queue_question
    if own.get("verify"):
        from .operational import question as verification
        return verification(cfg,store,state,issue,task,own)
    if own.get("waitsOn"):
        # One Alert for each Question: the Task points at the Question's own Alert instead of raising another.
        from .question_alerts import ask_for
        return ask_for(cfg,store,state,own["waitsOn"])
    return queue_question(cfg,store,state["epoch"],packet(state,issue,task,own),
                          dict(route="owner",reason=f"Task #{issue} is parked: {own['reason']}"))


def stale(state,rec,details):
    """An owner-stop Alert is current only while the Task is parked on the stop it names."""
    if not details["action"].startswith("owner-stop/"):
        return False
    task=state.get("tasks",{}).get(str(rec["issue"])) or {}
    own=task.get("ownerDecision") or {}
    # A Task held on Questions that are all Answered asks the owner nothing while the answer is assessed.
    return (not parked(task) or details["action"]!="owner-stop/"+str(own.get("receipt"))
            or bool(own.get("waitsOn")) and not own.get("ask"))


def resume(state,issue,task,*,grant=5):
    """Return a parked Task to the stage that stopped it, with `grant` more turns in each used-up stage."""
    own=task.pop("ownerDecision")
    turns=dict(task.get("ownerTurns",{}))
    reopened=[]
    for stage in WORK:
        key=f"{issue}/{stage}"
        history=state.get("stages",{}).get(key,[])
        last=state["actions"][history[-1]] if history else {}
        if last.get("disposition") in STOPPED:
            reopened.append(last["id"])
        if last.get("disposition")=="exhausted" or exhausted_stages(state,task,issue,[stage]):
            used=turns_used(state,key)+state.get("nativeReviewCharges",{}).get(key,0)-refunded_turns(state,issue,stage)
            base=task.get("historyBaseline",{}).get("remaining",{}).get(stage,5)
            turns[stage]=max(turns.get(stage,0),used+grant-base)
    if turns:
        task["ownerTurns"]=turns
    # A resumed Task waits for the next free team slot, ahead of any newly selected Task.
    kept=[key for key in task.get("ownerReopened",[]) if key not in reopened] if own.get("resume")=="conformance" else []
    task.update(stage=own.get("resume",own["stage"]),active=None,ownerReopened=[*reopened,*kept],slotWait=int(time.time()),
                slotResumed=True)
    task.pop("exhaustedLaunch",None)
    task.pop("spentStage",None)
    for key in (own["receipt"],own.get("asked")):
        state.get("reviewAssignments",{}).pop(key,None)
    reopen_rejection(state,task)
    recall_team(state,issue)


def closed_rejection(state,task):
    """The review rejection that used its stage's last turn on a Task its owner has since resumed, or None."""
    stop=task.get("reviewStop") or {}
    last=state["actions"].get(stop.get("receipt")) or {}
    if (task.get("active") or stop.get("stage")!=task.get("stage") or last.get("stage") not in ("conformance","qa")
            or last.get("disposition")!="exhausted" or not last.get("finding") or last["id"] not in task.get("ownerReopened",())):
        return None
    return last


def reopen_rejection(state,task):
    """Once its owner resumed the Task, that rejection stands as the ordinary rejection it was: its finding is
    corrected like any other."""
    last=closed_rejection(state,task)
    if last:
        last.update(disposition="revision-required",lastTurn=True)


def recall_team(state,issue):
    """Have the team service replace the released lead through the normal team admission."""
    lead=state["actions"].get(state.get("issueTeams",{}).get(str(issue)))
    if lead and lead["epoch"]==state["epoch"] and lead["status"]=="settled" and lead.get("disposition")=="owner-decision":
        lead["disposition"]="interrupted"


def moved_on(state,issue,task):
    """Another route moved a parked Task on: its park ends and a later stop is described and told afresh."""
    task.pop("ownerDecision",None)
    task.pop("spentStage",None)
    recall_team(state,issue)


def asked_before(state,own):
    """Whether a question already asked for this very stop is over, answered or withdrawn. The Alert of a stop is named by
    its receipt, so a stop that comes back with the same receipt (a Task resumed that met the same gate again) would
    find that question and open nothing."""
    return any(rec.get("action")=="owner-stop/"+str(own.get("receipt")) and rec.get("state") in ("answered","superseded")
               for rec in state.get("questions",{}).values())


def ask_again(state,issue,task):
    """Name the stop anew, so that the question of it is a new one."""
    own=task["ownerDecision"]
    rounds=own.get("asks",0)+1
    own.update(asks=rounds,receipt=hashlib.sha256(canonical([own["receipt"],"asked-again",rounds])).hexdigest())
    own.pop("question",None)
    print(f"Task #{issue} is parked and its earlier Alert is over: its owner is asked again",file=sys.stderr,flush=True)


def apply(state,rec,details,task,answer):
    """Route the owner's answer to a parked Task: resume it, or record that it stays parked."""
    if stale(state,rec,details) or not details["action"].startswith("owner-stop/") or answer not in details["options"]:
        return
    if task["ownerDecision"].get("waitsOn"):
        # The Alert only points at the Question: the recorded answer to the Question is what resumes the Task.
        pass
    elif answer==RESUME:
        spent=task["ownerDecision"].get("governorSpent")
        resume(state,rec["issue"],task)
        if spent:
            # The Governor's turns were spent as well: the owner's answer gives it five more, as it does each stage.
            turns=dict(task.get("ownerTurns") or {})
            task["ownerTurns"]=dict(turns,governor=turns.get("governor",0)+5)
    else:
        task["ownerDecision"]["held"]=True
    rec["applied"]=True


def close_lead(cfg,state,lead,*,run=subprocess.run):
    """Close the released lead's own terminal, found by its launch label, so no session idles. True once none is open."""
    from .herdr import launch_info,worker_launch_parent
    try:
        info=launch_info(lead["id"],worker_launch_parent(state,lead["id"]),cfg["worktree"],run)
    except (OSError,KeyError,ValueError,RuntimeError,subprocess.SubprocessError):
        return False
    if info is None:
        return True
    if lead.get("terminal") not in (None,info["address"]):
        return False
    for verb in ("kill","rm") if info.get("state")!="finished" else ("rm",):
        run(["hc",verb,info["address"]],text=True,capture_output=True,timeout=15)
    return True


def _write(store,snapshot,enabled,key,task,change):
    for _ in range(8):
        tip,state=store.read()
        check_epoch(state,snapshot["epoch"])
        if not enabled() or state["owner"]!=snapshot["owner"] or state.get("tasks",{}).get(key)!=task:
            return False
        change(state,state["tasks"][key])
        try:
            store.append(tip,state)
            return True
        except Conflict:
            continue
    return False


def summarize(cfg,review):
    from .worker_receipts import load_review
    try:
        return finding_summary(load_review(cfg,review))
    except (OSError,KeyError,TypeError,ValueError):
        return None


class OwnerStops:
    """The owner-decision sweep on its own thread and timer, so no other broker work delays a park or its Alert."""

    def __init__(self,cfg,store,enabled,*,clock=time.monotonic,work=None):
        self.cfg,self.store,self.enabled,self.clock=cfg,store,enabled,clock
        self.work=work or self.sweep
        self.due,self.thread=0,None

    def poll(self):
        if self.clock()<self.due or (self.thread and self.thread.is_alive()):
            return
        self.due=self.clock()+15
        self.thread=threading.Thread(target=self.run,name="owner-stops",daemon=True)
        self.thread.start()

    def run(self):
        try:
            self.work()
        except Exception as error:
            print("Owner decision sweep pending",fault(error)," ".join(str(error).split())[:300],file=sys.stderr,flush=True)

    def sweep(self):
        from .config import project_binding
        if not self.enabled():
            return
        _,state=self.store.read()
        if not state or (state.get("owner") or {}).get("machine")!=self.cfg["machine"]:
            return
        binding=project_binding(self.cfg["worktree"])
        if binding["slug"]!=state["project"]:
            raise Refused("owner decisions belong to another registered checkout")
        advance(self.cfg,self.store,binding,state,self.enabled)
        from .review_wait import sweep as review_wait
        review_wait(self.store,self.store.read()[1],self.enabled)
        from .refused_handoff import sweep as refused_handoffs
        refused_handoffs(self.cfg,self.store,self.store.read()[1],self.enabled)
        from .referral import reopen as scope_referrals
        scope_referrals(self.cfg,self.store,self.store.read()[1],self.enabled)
        from .scope_amendment import sweep as scope_drafts
        scope_drafts(self.cfg,self.store,self.store.read()[1],self.enabled)
        from .operational import tell_verified
        tell_verified(self.store,binding,self.store.read()[1],self.enabled)


def advance(cfg,store,binding,snapshot,enabled,*,post=post_notice,ask=question,clock=time.time):
    """Move every Task at owner-decision one step: forward or park it, post its notice, then queue its Alert."""
    from .convergence import owed_ruling,reroute,stop_unchanged,unchanged_loop
    from .stop_kinds import asks_owner_of
    from .workflow import closed_development
    from .stop_rulings import fault_asked,gate_ruling_owed as owed_gate,replace_lead,replaceable,owe_gate_ruling as owe_gate,park_review_loop,review_loop,review_words
    changed=False
    try:
        if credit_unsupplied(cfg,store,snapshot,enabled):
            snapshot=store.read()[1]
            changed=True
    except (OSError,KeyError,TypeError,ValueError,RuntimeError,subprocess.SubprocessError) as error:
        print(f"Process-fault credit pending: {fault(error)}: {error}",file=sys.stderr,flush=True)
    try:
        if check_alerts(store,snapshot,enabled,clock):
            snapshot=store.read()[1]
            changed=True
    except (OSError,KeyError,TypeError,ValueError,RuntimeError,subprocess.SubprocessError) as error:
        print(f"Alert check pending: {fault(error)}: {error}",file=sys.stderr,flush=True)
    for key,task in snapshot.get("tasks",{}).items():
        issue=int(key)
        try:
            if task.get("stage")!="owner-decision":
                if task.get("ownerDecision"):
                    changed|=_write(store,snapshot,enabled,key,task,lambda state,live:moved_on(state,issue,live))
                elif key not in snapshot.get("landedTasks",{}) and closed_development(snapshot,issue,task):
                    # Standing at a development stage the process refuses to dispatch (it is closed): the published head
                    # owes its completion check, not a development turn nobody can give.
                    changed|=_write(store,snapshot,enabled,key,task,
                                    lambda state,live:live.update(stage="verify-task-completion",active=None)
                                    if closed_development(state,issue,live) else None)
                elif key not in snapshot.get("landedTasks",{}) and closed_rejection(snapshot,task):
                    # Resumed before this rule: the correction its lead is told to dispatch is admitted from now on.
                    changed|=_write(store,snapshot,enabled,key,task,lambda state,live:reopen_rejection(state,live))
                elif key not in snapshot.get("landedTasks",{}) and (review:=spent_correction(snapshot,issue,task)):
                    # The correction this Task needs has no development turn left: it goes to its owner now.
                    summary=summarize(cfg,review)
                    changed|=_write(store,snapshot,enabled,key,task,
                                    lambda state,live:route_spent(state,issue,live,int(clock()),summary))
                elif (key not in snapshot.get("landedTasks",{}) and task.get("stage") in ("conformance","qa") and not task.get("active")
                      and unchanged_loop(snapshot,issue,task)):
                    # Left at a review stage by an earlier release with the same head answered twice: the Governor rules.
                    def stop(state,live):
                        found=unchanged_loop(state,issue,live)
                        if found and live.get("stage") in ("conformance","qa") and not live.get("active"):
                            stop_unchanged(state,issue,live,found)
                            forward_or_park(state,issue,live,int(clock()))
                    changed|=_write(store,snapshot,enabled,key,task,stop)
                elif key not in snapshot.get("landedTasks",{}) and (review:=review_loop(snapshot,issue,task)):
                    # QA approved again the unchanged head a delivery review could not verify: no further review of
                    # that head can differ, so the Governor decides and the seat is given up.
                    said,correction=review_words(cfg,review)
                    changed|=_write(store,snapshot,enabled,key,task,
                                    lambda state,live:park_review_loop(state,issue,live,said,correction,int(clock())))
                continue
            if task.get("active") or key in snapshot.get("landedTasks",{}):
                continue
            own=task.get("ownerDecision")
            if own and (faulted:=faulted_park(snapshot,issue,task)):
                # Parked on a review the process left without the issue text it needed: the park is undone, the Alert
                # is withdrawn, and the review runs again with the text attached.
                changed|=_write(store,snapshot,enabled,key,task,
                                lambda state,live:restore_faulted(state,issue,live,state["actions"][faulted["id"]]))
            elif own and fault_asked(own):
                # An earlier release asked the owner about a fault of the process: held for repair, Alert withdrawn.
                changed|=_write(store,snapshot,enabled,key,task,lambda state,live:restore_fault_hold(state,issue,live,int(clock())))
            elif own and credited_stage(snapshot,issue,task):
                changed|=_write(store,snapshot,enabled,key,task,lambda state,live:restore_credited_stage(state,issue,live,int(clock())))
            elif own and governor_credited(snapshot,issue,task):
                # The Governor's turns were counted without those the process lost: the park that asked the owner is
                # withdrawn and the Governor rules.
                changed|=_write(store,snapshot,enabled,key,task,lambda state,live:restore_governor(state,issue,live,int(clock())))
            elif own and refundable(snapshot,issue,task):
                # Parked by a release that counted overturned turns: the park is undone and nothing more is posted.
                changed|=_write(store,snapshot,enabled,key,task,
                                lambda state,live:restore_refunded(state,issue,live,refundable(state,issue,live)))
            elif not own:
                changed|=_write(store,snapshot,enabled,key,task,lambda state,live:forward_or_park(state,issue,live,int(clock())))
            elif owed_ruling(snapshot,issue,task,int(clock())):
                # Parked by a release that asked the owner about a turn budget: the question is withdrawn and the
                # Governor rules on the open finding.
                changed|=_write(store,snapshot,enabled,key,task,lambda state,live:reroute(state,issue,live,int(clock())))
            elif replaceable(task):
                # A lead that left its step undone is replaced: no ruling and no owner are asked for an idle session.
                changed|=_write(store,snapshot,enabled,key,task,lambda state,live:replace_lead(state,issue,live,int(clock())))
            elif owed_gate(task):
                # The owner was sent a held delivery gate the Governor had no turn for: the ruling has its own turn now.
                changed|=_write(store,snapshot,enabled,key,task,lambda state,live:owe_gate(state,issue,live,int(clock())))
            elif not own.get("noticed"):
                if own.get("defect"):
                    print(f"Task #{key} has no admissible next step at {own['resume']}: {own['reason']}. "
                          "This is a defect in the process",file=sys.stderr,flush=True)
                post(binding,issue,notice(own))
                changed|=_write(store,snapshot,enabled,key,task,lambda state,live:live["ownerDecision"].update(noticed=True))
            elif asks_owner_of(own) and (not own.get("question") or asked_before(snapshot,own)):
                fresh=snapshot
                if asked_before(snapshot,own):
                    if not _write(store,snapshot,enabled,key,task,lambda state,live:ask_again(state,issue,live)):
                        continue
                    changed=True
                    fresh=store.read()[1]
                    task=fresh["tasks"][key]
                    own=task["ownerDecision"]
                asked=ask(cfg,store,fresh,issue,task,own)
                if asked:
                    changed|=_write(store,snapshot,enabled,key,task,
                                    lambda state,live:live["ownerDecision"].update(question=asked))
        except (OSError,KeyError,TypeError,ValueError,RuntimeError,subprocess.SubprocessError) as error:
            print(f"Task #{key} owner decision pending: {fault(error)}: {error}",file=sys.stderr,flush=True)
    return changed
