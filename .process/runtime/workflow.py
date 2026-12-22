"""Task-lifetime stage guards. Execute mutations inside a single conditional journal write."""
from .dispatch import Refused, check_epoch, reserve, review_receipts, settle
from .reviews import correction_action

NEXT={"plan":"development","development":"conformance","conformance":"qa","qa":"completion","completion":"publish-task-pr"}


def begin_task(state,issue,criteria):
    from .scope_reconciliation import pending_scope
    if pending_scope(state,issue):
        raise Refused("verify the pending Task scope amendment before registering delivery")
    if str(issue) in state.get("landedTasks",{}):
        raise Refused("task already landed")
    if type(issue) is not int or issue<1 or not isinstance(criteria,list) or not criteria or not all(
        isinstance(c,str) and c.strip() for c in criteria
    ):raise Refused("written criteria required")
    tasks=state.setdefault("tasks",{})
    if str(issue) in tasks:
        if tasks[str(issue)]["criteria"]!=criteria:raise Refused("criteria changed; explicit scope decision required")
        return
    if state.get("taskIntakePaused"):
        raise Refused("new task assignments are paused")
    tasks[str(issue)]={"stage":"plan","criteria":list(criteria),"resolved":[],"active":None,"correction":None}
    note_return(state,issue,tasks[str(issue)])
    restore_inherited_stop(state,issue)


def note_return(state,issue,task):
    """A Task that has turns of this epoch's planning but no row was returned to the backlog (backlog_structure.withdraw)
    and is registered again. Its row carries what it kept (`returnedPlan`) until its next step reads it (`resolve_return`):
    scope intake writes the Task's resources after this, so what the approved plan measured is put back only then."""
    stages=state.get("stages") or {}
    turns=stages.get(f"{issue}/refinement",[])
    if turns and not stages.get(f"{issue}/development"):
        task["returnedPlan"]=dict(count=len(turns),kept=(state.get("withdrawnPlans") or {}).get(str(issue)))
    (state.get("withdrawnPlans") or {}).pop(str(issue),None)


KEPT_WITH_PLAN=("candidatePlan","approvedPlan","reviewContract","probeContracts","resources","resourceAssessment","noRepositoryChange")


def keep_plan(state,key,task):
    """What a Task returned to the backlog with an approved plan keeps, so that registering it again unchanged is no new plan."""
    if task.get("approvedPlan") and not task.get("planReturn"):
        # A plan returned to the architect is owed its return draft: nothing of it is kept for registering again.
        import copy
        state.setdefault("withdrawnPlans",{})[key]=dict(
            epoch=state.get("epoch"),criteria=list(task["criteria"]),declaredFiles=task.get("declaredFiles"),
            task={name:copy.deepcopy(task[name]) for name in KEPT_WITH_PLAN if name in task})


def resolve_return(state,issue,task):
    """The step after a registration that follows a return. A plan the Task kept, still approved and for the same criteria
    and declared files, is the Task's plan again and the Task stands at the stage after plan approval, as finish_stage
    leaves it; anything else is owed a new draft under a cause this Task's history has not used."""
    back=task.pop("returnedPlan")
    if task["stage"]!="plan" or task.get("approvedPlan") or task.get("candidatePlan") or task.get("active"):
        return
    kept=back.get("kept") or {}
    history=state["stages"].get(f"{issue}/plan",[])
    review=state["actions"][history[-1]] if history else {}
    plan=(kept.get("task") or {}).get("approvedPlan")
    if (plan and kept.get("epoch")==state.get("epoch") and kept["criteria"]==task["criteria"]
            and kept.get("declaredFiles")==task.get("declaredFiles")
            and review.get("disposition")=="approved" and review.get("plan")==plan):
        import copy
        task.update({name:copy.deepcopy(value) for name,value in kept["task"].items()})
        task["stage"]=NEXT["plan"]
    else:
        task["replanned"]=f"reregistered/{back['count']}"


def restore_inherited_stop(state,issue):
    task=state["tasks"][str(issue)]
    inherited=state.get("splitReviewStops",{}).get(str(issue))
    if (inherited and task["stage"]==inherited["stage"] and not task.get("reviewStop")
            and task.get("handledSplitReview")!=inherited["receipt"]):
        task["reviewStop"]=inherited


def current(state,issue):
    task=state.get("tasks",{}).get(str(issue))
    if task is None:raise Refused("unregistered task")
    if not task.get("returnedPlan") and delivered_without_plan(state,issue,task):
        # A Task registered again before the kit kept what a return took away: its history says it, its row does not.
        task["returnedPlan"]=dict(count=len(state["stages"][f"{issue}/refinement"]),kept=None)
    if task.get("returnedPlan"):resolve_return(state,issue,task)
    return task


def delivered_without_plan(state,issue,task):
    """Whether this row is at its first plan step although the architect's draft of this epoch was delivered and reviewed:
    no row of a Task that took that draft lacks its plan, so the row was made again after the Task was returned."""
    stages=state.get("stages") or {}
    turns=stages.get(f"{issue}/refinement",[])
    last=state["actions"][turns[-1]] if turns else {}
    return bool(last and stages.get(f"{issue}/plan") and task["stage"]=="plan" and not task.get("active") and not task.get("candidatePlan")
                and not task.get("approvedPlan") and not task.get("replanned") and not task.get("scopeDecision")
                and not task.get("planReturn") and last.get("epoch")==state.get("epoch")
                and last.get("status")=="settled" and last.get("disposition")=="approved")


def owed_draft_cause(state,issue):
    """The cause of the plan draft this Task is owed, whatever turns that cause already had, or None."""
    task=current(state,issue)
    if task["stage"]!="plan" or task.get("approvedPlan"):
        return None
    plan=task.get("candidatePlan")
    if task.get("planReturn"):
        # Returned to planning by its owner's check or by a kit release: that return is the cause of the next draft.
        return "return/"+task["planReturn"]["receipt"]
    if not plan:
        if task.get("scopeDecision"):return "successor/"+task["scopeDecision"]
        return task.get("replanned") or "initial"
    history=state["stages"].get(f"{issue}/plan",[])
    stop=task.get("reviewStop") or {}
    if stop.get("sourceIssue") and stop["stage"]=="plan" and (
            plan==state["actions"][stop["receipt"]].get("plan") or
            (task.get("reviewRoute")=="return-for-correction" and task.get("adjudicatedCandidate")==plan)):
        return "governor/"+plan
    if history:
        review=state["actions"][history[-1]]
        # A review that used the stage's last turn and that the Task was then resumed past (its owner's answer, or a
        # kit release that gave the stage a turn again) stands as the finding its draft corrects, like any other.
        resumed=review["id"] in task.get("ownerReopened",()) and review.get("disposition")=="exhausted"
        if (review.get("disposition")=="revision-required" or resumed) and review.get("plan")==plan and review.get("finding"):
            return "after/"+review["id"]
        if (task.get("reviewRoute")=="return-for-correction" and task.get("adjudicatedCandidate")==plan
                and task.get("reviewStop")):
            return "governor/"+plan
    return None


def last_draft_turn(state,issue,cause):
    """The newest refinement turn of this Task when it worked on `cause` (its own cause, or the one a retry or a
    resumption of it carries), else None."""
    history=state["stages"].get(f"{issue}/refinement",[])
    last=state["actions"][history[-1]] if history else None
    return last if last and last.get("draftCause",last.get("cause"))==cause else None


def draft_supplied(state,issue,cause):
    """Whether the architect's draft for `cause` was delivered: its turn settled approved. A turn that settled any
    other way (not delivered, ended for a Question or an idle worker) supplied nothing, so the draft is still owed."""
    last=last_draft_turn(state,issue,cause)
    return bool(last and last.get("status")=="settled" and last.get("disposition")=="approved")


def draft_turn(state,issue):
    """(cause, turn cause) of the refinement turn this Task owes, or None. It is the one rule of whether a draft is
    owed: the lead's next step, the dispatch's bound stage and the dispatch's admission all read it, so a step the
    process names is a step it admits. A delivered draft is owed no more; a turn that ended undelivered is resumed
    by a turn of its own."""
    cause=owed_draft_cause(state,issue)
    if not cause or draft_supplied(state,issue,cause):
        return None
    history=state["stages"].get(f"{issue}/refinement",[])
    last=state["actions"][history[-1]] if history else {}
    if last.get("disposition")=="not-delivered":
        return cause,"transport-retry/"+last["id"]
    ended=last_draft_turn(state,issue,cause)
    if not ended and last and last.get("disposition")!="approved" and any(
            cause in (state["actions"][key]["cause"],state["actions"][key].get("draftCause")) for key in history):
        # The cause is back to one this stage already took a turn for (a return that was consumed, say) and the stage's
        # newest turn, of whatever cause, delivered no plan: that turn is the one resumed. A new turn of the cause
        # itself would be the turn it already had, which settled (dispatch.reserve), and be refused as supplied.
        ended=last
    if ended and ended.get("status")!="settled":
        # The turn of this cause is still in flight: asking again is asking for that turn.
        return cause,ended["cause"]
    if ended and ended.get("disposition") in ("referred-to-owner","exhausted"):
        if ended["id"] in state["tasks"][str(issue)].get("ownerReopened",()):
            # Its owner resumed the Task past the turn that stopped it: that turn no longer closes the stage, and the
            # draft is owed by a turn that follows it (dispatch.reopens).
            return cause,"resume-interruption/"+ended["id"]
        # The turn that stopped this Task closes its stage until its owner or a ruling resumes it: no draft is owed.
        return None
    if ended:
        # Any other end of a turn (interrupted, a settlement that delivered no plan) supplied nothing: the draft is
        # owed, by a turn that resumes it.
        return cause,"resume-interruption/"+ended["id"]
    return cause,cause


def draft_cause(state,issue):
    """The cause of the plan draft this Task is owed now, or None."""
    turn=draft_turn(state,issue)
    return turn[0] if turn else None


def authorize_draft(state,issue,epoch):
    task=current(state,issue)
    cause=owed_draft_cause(state,issue)
    if not cause or task.get("active"):
        raise Refused("Task does not need a new plan draft")
    if draft_supplied(state,issue,cause):
        raise Refused("the architect already supplied this draft")
    owed=draft_turn(state,issue)
    if not owed:
        raise Refused("Task does not need a new plan draft")
    base,turn=owed
    if turn.startswith("transport-retry/"):
        cause=turn
    action=reserve(state,issue,"refinement",turn,epoch,approved_correction=turn!="initial")
    if action["status"]=="settled":
        raise Refused("the architect already supplied this draft")
    action.setdefault("draftCause",base)
    action["previousPlan"]=task.get("candidatePlan")
    back=task.get("planReturn")
    if back and cause.startswith("return/"):
        action["planReturn"]=dict(back)
        if action["previousPlan"]:
            action["plan"]=action["previousPlan"]
    if action["previousPlan"] and not (back and back.get("kind")=="owner" and cause.startswith("return/")):
        history=state["stages"].get(f"{issue}/plan",[])
        review=state["actions"][history[-1] if history else task["reviewStop"]["receipt"]]
        action.update(plan=action["previousPlan"],reviewReceipt=review["id"])
    task["active"]=action["id"]
    return action


def bound_gate(state,task):
    """The delivery gate correction a development dispatch works on, bound to the Task as it stands. A scope decision
    that returned the Task to plan cleared its correction and left the gate finding: on the head it was found on, it
    is this dispatch's correction again, so the dispatch the process names is not refused for a finding the process
    itself left behind. One found on a head the Task has since replaced is closed by the scope sweep
    (scope_amendment.settle_gates)."""
    gate=task.get("gateCorrection")
    if gate and task.get("correction") is None and gate.get("head")==(state["actions"].get(task.get("artifact")) or {}).get("head"):
        task["correction"]=gate["digest"]
    return gate


def stage_cause(state,task,stage,history,recheck,gate):
    """The operation identity of the next turn: first, repeated, successor, recheck or gate correction."""
    cause="after/"+history[-1] if history else "initial"
    successor=task.get("scopeDecision")
    if successor and history and state["actions"][history[-1]].get("disposition")=="approved":
        cause="successor/"+successor
    if recheck:
        cause="recheck/"+recheck
        if history and state["actions"][history[-1]].get("rejectedAssessment"):
            cause="resubmit/"+history[-1]
    if gate:
        if gate["head"]!=state["actions"][task["artifact"]]["head"] or gate["digest"]!=task["correction"]:
            raise Refused("delivery gate correction belongs to another task head")
        cause="correction/"+gate["digest"]
    return cause


def failed_turn(state,task,stage,history,cause):
    """The failed prior turn to resume (None when not recovering) and the cause that resumes it."""
    failed=state["actions"][history[-1]] if history else {}
    interrupted=stage=="development" and failed.get("disposition")=="interrupted" and task.get("interruptedWorker")==failed["id"]
    if failed.get("disposition")!="not-delivered" and not interrupted:
        return None,cause
    current_plan=task.get("candidatePlan" if stage=="plan" else "approvedPlan")
    current_head=(state["actions"].get(task.get("artifact")) or {}).get("head")
    if failed.get("plan")!=current_plan or failed.get("inputHead")!=current_head:
        if stage!="plan":
            raise Refused("failed worker requires a new scope decision for the changed head or plan")
        return None,cause
    return failed,("resume-interruption/" if interrupted else "transport-retry/")+failed["id"]


def carry_failed_turn(task,failed,action):
    for name in ("reviewReceipt","measurement","proofAssignment","metadataEvidence","metadataFinding","metadataArchitect",
                 "gateEvidence","inputHead","plan","assignedAgent","interruptedWork"):
        if name in failed:
            action[name]=failed[name]
    if "reviewReceipt" in failed:
        receipt=failed.get("measurement",failed["reviewReceipt"])
        if task.get("correctionReceipts",{}).get(receipt)==failed["id"]:
            task["correctionReceipts"][receipt]=action["id"]


def consume_metadata_correction(state,task,action,recheck):
    repair=task["metadataCorrection"]
    if (repair["digest"]!=recheck or repair["head"]!=state["actions"][task["artifact"]]["head"]
            or any(task["publication"][key]!=repair[key] for key in ("head","pr"))):
        raise Refused("metadata assignment differs from the published handoff")
    action["metadataEvidence"]=repair["digest"]
    action["metadataFinding"]=repair["finding"]
    action["metadataArchitect"]=repair["actor"]
    if repair.get("refusal"):
        action["metadataRefusal"]=repair["refusal"]
    del task["metadataCorrection"]


RECHECKED=("conformance","qa","completion")


def taken_recheck(action):
    """The recheck this turn took from its Task when it was reserved, or None."""
    return (action or {}).get("recheck") or (action or {}).get("qaRecheckAuthorization") or (action or {}).get("riskRecheck")


def kept_recheck(state,issue,task,stage):
    """The recheck recorded for this stage, or None. A turn takes it from the Task at its reservation. When that
    turn ended without a verdict (dispatch.review_receipts) nobody answered the recheck: it is still the stage's,
    whoever ended the turn and whether or not it was written back."""
    recorded=task.get("rechecks",{}).get(stage)
    if recorded or stage not in RECHECKED:
        return recorded
    history=state["stages"].get(f"{issue}/{stage}",[])
    last=state["actions"][history[-1]] if history else {}
    if last.get("status")!="settled" or last["id"] in {key for key,_ in review_receipts(state,issue,stage)}:
        return None
    return taken_recheck(last)


def restore_recheck(state,action):
    """Write back to its Task the recheck a turn took and ended without a verdict on, so every reader of the Task
    alone sees it owed again."""
    task=state.get("tasks",{}).get(str(action.get("issue")))
    taken=taken_recheck(action)
    if task is not None and taken and action.get("stage") in RECHECKED:
        task.setdefault("rechecks",{}).setdefault(action["stage"],taken)


def owed_recheck(state,issue,task,stage):
    """The development turn whose delivered head this review stage still owes a verdict on, or None.

    A correction records the stages that judge its head again. A stage is also owed whenever its last turn approved an
    earlier head than the one now delivered: whatever moved the head since, that approval says nothing about it, so
    the stage is open for the new head. The lead's next step and the dispatch's admission both read this one rule."""
    recorded=kept_recheck(state,issue,task,stage)
    if recorded or stage not in RECHECKED:
        return recorded
    history=state["stages"].get(f"{issue}/{stage}",[])
    last=state["actions"][history[-1]] if history else {}
    delivered=state["actions"].get(task.get("artifact")) or {}
    from .narrow_correction import reviewed_heads
    if (last.get("status")=="settled" and last.get("disposition")=="approved" and last.get("inputHead")
            and delivered.get("disposition")=="approved" and delivered.get("head")
            and delivered["head"]!=last["inputHead"]
            and not (stage in ("conformance","qa") and last["inputHead"] in reviewed_heads(state,issue,task,delivered["head"]))):
        return delivered["id"]
    return None


def authorize_stage(state,issue,stage,epoch):
    check_epoch(state,epoch)
    task=current(state,issue)
    if task["stage"]!=stage:
        # A stage the Task stands at is judged as it stands (its head's verdict closes it); a later stage is admitted
        # once the verdicts before it are passed, which is the stage the lead's next step names.
        advance_held(state,issue,task)
    if task["stage"]!=stage or stage not in NEXT:
        raise Refused("stage is not eligible")
    if task["active"]:
        return state["actions"][task["active"]]
    history=state["stages"].get(f"{issue}/{stage}",[])
    recheck = owed_recheck(state,issue,task,stage)
    gate=bound_gate(state,task) if stage=="development" else None
    cause=stage_cause(state,task,stage,history,recheck,gate)
    failed,cause=failed_turn(state,task,stage,history,cause)
    action=reserve(state,issue,stage,cause,epoch,approved_correction=bool(recheck or gate),owed_again=True)
    if failed is not None:
        carry_failed_turn(task,failed,action)
    if gate:
        action["gateEvidence"]=gate["digest"]
    if stage=="development" and task.get("threadRider"):
        # The published head's review comments ride this correction: its commit answers both.
        action["threadEvidence"]=task.pop("threadRider")
    finding=task.get("completionCheck") or {}
    if stage=="qa" and finding.get("next")=="correct-provenance-report" and recheck==finding["digest"]:
        action["gateEvidence"]=recheck
    if stage=="completion" and task.get("metadataCorrection"):
        consume_metadata_correction(state,task,action,recheck)
    if recheck:
        action["recheck"]=recheck
        if stage=="qa":
            action["qaRecheckAuthorization"]=recheck
        if stage=="conformance" and recheck==(task.get("riskRecheck") or {}).get("digest"):
            action["riskRecheck"]=recheck
        task.get("rechecks",{}).pop(stage,None)
    if stage in RECHECKED and task.get("textDigest"):
        # The digest of the issue texts this review judges (text_correction): the same head and plan are judged again once
        # those texts changed, and never otherwise.
        action["texts"]=task["textDigest"]
    task["active"]=action["id"]
    return action


def risk_recheck_owed(task,head,recorded=None):
    """Whether this Task's conformance reviewer still owes the risk verdict the process asked for on `head`.
    `recorded` is the stage's recheck when the caller read it with kept_recheck."""
    asked=task.get("riskRecheck") or {}
    return bool(asked.get("digest") and asked.get("head")==head
                and (recorded or task.get("rechecks",{}).get("conformance"))==asked["digest"])


def dispute_pending(task):
    """Whether the finding the developer disputed awaits the Governor's ruling: its head was judged twice, the review
    that disputed it is spent, and nothing is owed by anyone until the ruling. The lead's next step and the stage's
    admission both read this."""
    return (task.get("disputeCase") or {}).get("state")=="pending" and not task.get("disputedReview")


def held_receipt(state,issue,stage,task):
    """The review turn whose verdict this delivered head and plan already hold at `stage`, or None. This is the one
    reading of "the head is already judged": the dispatch's admission refuses a stage that holds one, and the lead's
    next step skips past an approving one and routes a rejecting one to its correction.

    A head is judged once more when its developer disputed the finding, when a check it could not show is named, when
    the owner reopened the turn (and whenever the stage's newest turn is the reopened one: the owner's decision
    reopens the head over the verdicts before it), and when the process asks for the risk verdict again."""
    if stage not in RECHECKED or not task.get("artifact") or (stage=="qa" and kept_recheck(state,issue,task,"qa")):
        return None
    if stage=="completion" and (kept_recheck(state,issue,task,"completion") or task.get("metadataCorrection")):
        return None
    artifact=state["actions"][task["artifact"]]
    head=artifact["head"]
    if stage=="conformance" and risk_recheck_owed(task,head,kept_recheck(state,issue,task,"conformance")):
        return None
    plan=task.get("approvedPlan")
    proof=artifact.get("assessment") if artifact.get("proofAssignment") else None
    unshown=[dict(row) for row in task.get("unverifiedChecks",[]) if row.get("head")==head]
    disputed=task.get("disputedReview") or {}
    receipts=review_receipts(state,issue,stage)
    if receipts and receipts[-1][0] in task.get("ownerReopened",()) and receipts[-1][1].get("inputHead")==head:
        return None
    held=None
    from .narrow_correction import reviewed_heads
    # A narrow correction (narrow_correction) keeps the approvals of the head it corrected.
    heads=reviewed_heads(state,issue,task,head) if stage in ("conformance","qa") else {head}
    for prior,reviewed in receipts:
        if disputed.get("stage")==stage and disputed.get("head")==head:
            # The developer disputed the last finding without a change: this head is judged once more.
            return None
        if prior in task.get("ownerReopened",()):
            # A turn the owner resumed never closes its head to review.
            continue
        if reviewed.get("inputHead") in heads and reviewed.get("plan") == plan and reviewed.get("texts") == task.get("textDigest"):
            # A check the developer could not show sends the same head to review once more, with the check named.
            if ((not proof or reviewed.get("proofEvidence")==proof)
                    and reviewed.get("unverifiedChecks",[])==unshown):
                held=reviewed
    return held


def reviewed_head(state,issue,stage,task):
    """The reason a conformance or QA dispatch is refused because this delivered head and plan already have that
    stage's verdict, or None (see held_receipt for when a head is judged once more)."""
    if stage not in ("conformance","qa") or not task.get("artifact") or (stage=="qa" and kept_recheck(state,issue,task,"qa")):
        return None
    if dispute_pending(task):
        return "this finding was disputed and awaits the Governor's ruling"
    return "this head and plan already have a review receipt" if held_receipt(state,issue,stage,task) else None


def void_recheck(state,task,stage):
    """Whether the recheck recorded for this stage asks for nothing: it came from a development turn that handed back
    the head it was given, with no gate evidence the developer could change, so no reviewer has a new head to judge."""
    recorded=task.get("rechecks",{}).get(stage)
    turn=state["actions"].get(recorded) or {}
    return bool(recorded and turn.get("stage")=="development" and turn.get("disposition")=="approved"
                and turn.get("head") and turn.get("head")==turn.get("inputHead") and not task.get("metadataCorrection"))


def close_correction(task,action_id,narrow=None):
    """Record that development turn `action_id` answered the Task's correction: it is resolved, and the stages that
    judge its head again (the completion check too when a gate or a publication stands behind it) are owed. A narrow
    correction (narrow_correction.accept) leaves conformance and QA with the approvals of the head it corrected: only the
    completion check, and what follows it, judge the new head."""
    task["resolved"].append(task["correction"])
    task["rechecks"]={} if narrow else {stage:action_id for stage in ("conformance","qa")}
    if narrow:
        task["narrow"]=narrow
    if task.pop("gateCorrection",None) or task.get("publication"):
        task["rechecks"]["completion"]=action_id


def gate_heads(task,gate):
    """The heads a turn given this delivery gate correction may have started on: the head the finding was found on, and the
    head the process made of it by merging the default branch before the turn was sent (base_refresh records both). A turn
    started on that merge answers the finding as much as one started on the head itself."""
    refreshed=task.get("baseRefreshed") or {}
    return {gate.get("head"),*([refreshed["merge"]] if refreshed.get("merge") and refreshed.get("head")==gate.get("head") else [])}


def answered_gate(state,task):
    """The development turn that answered this Task's delivery gate correction with a new head, or None. Its head is the
    Task's delivered one, it was given the head the finding was found on and the finding itself, and it settled approved:
    the correction is answered by that head whether or not the settlement that should have recorded it did (a turn that
    also asked for network facts settles as a retry, and the correction stayed bound to the head it was given)."""
    gate=task.get("gateCorrection") or {}
    last=state.get("actions",{}).get(task.get("artifact")) or {}
    if (not gate.get("digest") or task.get("stage")!="development" or task.get("active") or last.get("stage")!="development"
            or last.get("status")!="settled" or last.get("disposition")!="approved" or not last.get("head")
            or last.get("gateEvidence")!=gate["digest"] or last.get("inputHead") not in gate_heads(task,gate)
            or last["head"]==gate.get("head") or task.get("correction") not in (None,gate["digest"])):
        return None
    return last


def settle_answered_gate(state,task):
    """Settle the delivery gate correction answered by the Task's delivered head as the turn's own settlement would have,
    and say whether it was. The Task then stands at the review of that head, and the gate is measured again on it."""
    last=answered_gate(state,task)
    if not last:
        return False
    task["correction"]=task["gateCorrection"]["digest"]
    from .narrow_correction import accept
    close_correction(task,last["id"],accept(state,last["issue"],task,last))
    task.update(stage=NEXT["development"],correction=None)
    return True


def advance_held(state,issue,task):
    """Move `task` along its pipeline past every review stage whose approving verdict this delivered head and plan
    already hold, and return the stages it passed. It stops at the first stage whose receipt is missing, at a stage
    whose newest receipt rejects the head (that routes to its correction or its dispute as ever), and at a stage with
    a recheck that asks for something. Only `task` is changed: a caller that reads passes a copy.

    The lead's next step, the dispatch's admission and the settlement of a development turn all call this, so the
    stage the process names is the stage its admission accepts."""
    passed=[]
    if settle_answered_gate(state,task):
        # The head development delivered for the gate's finding answers it: the process publishes and measures that head, it
        # does not hand the lead a dispatch of development for a finding bound to the head it replaced.
        passed.append("development")
    history=state["stages"].get(f"{issue}/development",[])
    last=state["actions"].get(history[-1]) if history else None
    if (task.get("stage")=="development" and not task.get("active") and not task.get("correction")
            and not task.get("gateCorrection") and last and last["id"]==task.get("artifact")
            and last.get("status")=="settled" and last.get("disposition")=="approved" and last.get("head")):
        # Development already delivered this head and nothing is owed to it: its turn is done and the Task stands at the
        # review after it, whatever put the Task back at development (a resumed stop).
        passed.append("development")
        task["stage"]=NEXT["development"]
    while (task.get("stage") in RECHECKED and not task.get("active") and task.get("artifact")
           and not dispute_pending(task) and not task.get("disputedReview")):
        stage=task["stage"]
        void=void_recheck(state,task,stage)
        held=held_receipt(state,issue,stage,dict(task,rechecks={key:value for key,value in task.get("rechecks",{}).items()
                                                               if key!=stage}) if void else task)
        if not held or held.get("disposition")!="approved":
            break
        if void:
            task["rechecks"].pop(stage)
        passed.append(stage)
        task["stage"]=NEXT[stage]
    return passed


def carry_held_verdicts(store,machine):
    """Move every Task of this machine that stands before verdicts its delivered head already holds to the stage
    after them, in the journal, and return {issue: stages passed}. A Task that reached such a stage before the
    settlement of its development turn did (state recorded earlier, a hold released since) is carried by this."""
    from .journal import Conflict
    for _ in range(8):
        tip,state=store.read()
        if not state or (state.get("owner") or {}).get("machine")!=machine:
            return {}
        moved={}
        for key,task in state.get("tasks",{}).items():
            if task.get("stage") in (*RECHECKED,"development") and not task.get("active"):
                passed=advance_held(state,int(key),task)
                if passed:
                    moved[key]=passed
        if not moved:
            return {}
        try:
            store.append(tip,state)
            return moved
        except Conflict:
            continue
    return {}


def held_stage(state,issue,task):
    """The stage a read of this Task names: its own, or the first one past the verdicts its head already holds."""
    import copy
    if task.get("stage") not in (*RECHECKED,"development") or task.get("active"):
        return task.get("stage")
    moved=copy.deepcopy(task)
    advance_held(state,issue,moved)
    return moved["stage"]


def stage_refusal(state,issue,stage):
    """Why the stage's own rules refuse a dispatch of this Task's stage now, or None: its authorization, run on a
    scratch copy, and the rule that closes a head its stage already judged.

    This reads the journal state alone. What a lead is told to dispatch is decided by
    director_channel.dispatch_refusal, which starts here and adds every gate the broker's admission applies."""
    import copy
    task=state.get("tasks",{}).get(str(issue))
    if not task or task.get("active"):
        return None
    # The stage the Task stands at is the first one with no verdict on its head: the stage admission would authorize.
    task=copy.deepcopy(task)
    if task.get("stage")!=stage:
        advance_held(state,issue,task)
    if stage=="refinement" and task.get("stage")!="plan":
        return None
    if stage!="refinement" and (stage not in NEXT or task.get("stage")!=stage):
        return None
    scratch=dict(state,actions=dict(state["actions"]),stages={key:list(rows) for key,rows in state["stages"].items()},
                 tasks=dict(state["tasks"],**{str(issue):copy.deepcopy(state["tasks"][str(issue)])}))
    try:
        authorize_draft(scratch,issue,state["epoch"]) if stage=="refinement" else authorize_stage(scratch,issue,stage,state["epoch"])
    except Refused as error:
        return str(error)
    if stage=="refinement":
        return None
    return reviewed_head(state,issue,stage,task) if task.get("approvedPlan") else None


def stage_admitted(state,issue,stage):
    return stage_refusal(state,issue,stage) is None


def authorize_correction(state,issue,correction,head,authorized,epoch):
    check_epoch(state,epoch)
    task=current(state,issue)
    cause=correction_action(correction,active_head=head,allowed_criteria=task["criteria"],
                            authorized_ids=authorized,resolved_ids=task["resolved"])
    if task["stage"]=="development" and task["correction"]==cause and task["active"]:
        return state["actions"][task["active"]]
    if task["stage"] not in ("qa","conformance","completion") or task["active"]:
        raise Refused("finish the active review before correction")
    if (task.get("disputeCase") or {}).get("state")=="pending" or task.get("disputedReview"):
        raise Refused("this finding is disputed: its head is reviewed or ruled on before another correction")
    action=reserve(state,issue,"development","correction/"+cause,epoch,approved_correction=True)
    task.update(stage="development",active=action["id"],correction=cause)
    case=task.get("disputeCase") or {}
    if case.get("state")=="change":
        # The developer receives the ruling on the finding it disputed.
        action["disputeRuling"]=case.get("instruction") or ""
        task.pop("disputeCase")
    return action


def forward_referral(state,issue,action):
    """Carry a development referral on to review when delivered work exists.

    The developer changed nothing and could not show a check. The delivered head is reviewed again with that check
    named, instead of the Task stopping for its owner. A first turn that delivered nothing, and a delivery-gate
    correction, have no work to carry and return False."""
    task=state["tasks"][str(issue)]
    head=(state["actions"].get(task.get("artifact")) or {}).get("head")
    if (action["stage"]!="development" or action.get("disposition")!="referred-to-owner" or not head
            or action.get("inputHead") not in (None,head) or task.get("gateCorrection")
            or any(row["receipt"]==action["id"] for row in task.get("unverifiedChecks",[]))):
        return False
    if action.get("scopeAsked"):
        # A correction that needs files outside the plan is a scope decision: no review of the unchanged head decides it.
        return False
    before=[state["actions"][key] for key in state["stages"].get(f"{issue}/development",[]) if key!=action["id"]]
    if (before and before[-1].get("disposition")=="referred-to-owner" and before[-1].get("inputHead")==action.get("inputHead")
            and any(row["receipt"]==before[-1]["id"] for row in task.get("unverifiedChecks",[]))):
        # The turn before referred this same head, it was reviewed again and nothing changed: a third turn and another
        # review of it would be a loop. This turn is the loop's and is not counted; the stop goes to its decider.
        action["referralLoop"]=before[-1]["id"]
        return False
    proof=action.get("proofAssignment") or {}
    row=dict(receipt=action["id"],head=head,**{name:proof[name] for name in ("check","criterion") if proof.get(name)})
    task.setdefault("unverifiedChecks",[]).append(row)
    if task.get("correction"):
        task.setdefault("resolved",[]).append(task["correction"])
    task["rechecks"]={stage:action["id"] for stage in ("conformance","qa")}
    if task.get("publication"):
        task["rechecks"]["completion"]=action["id"]
    task.update(stage=NEXT["development"],correction=None,active=None)
    stop=task.get("reviewStop")
    if stop and stop["stage"]==task["stage"]:
        # The stopped review takes this same head once more, by the process's own forward default.
        task.update(reviewPermit={"receipt":stop["receipt"],"candidate":head},forwardPermit=stop["receipt"])
    restore_inherited_stop(state,issue)
    state.get("reviewAssignments",{}).pop(action["id"],None)
    return True


def open_dispute(state,issue,action):
    """Send a rejected head back to the review that rejected it when the developer answered with no change.

    A correction turn that settles approved on the head it was given disputes the finding. The same review stage
    judges that head once more with the developer's response. One finding gets one such review; True when granted."""
    task=state["tasks"][str(issue)]
    review=state["actions"].get(action.get("reviewReceipt"),{})
    head=action.get("head")
    stage=review.get("stage")
    history=state["stages"].get(f"{issue}/{stage}",[])
    if (action.get("stage")!="development" or action.get("disposition")!="approved" or not head
            or action.get("inputHead")!=head or "measurement" in action or action.get("gateEvidence")
            or stage not in ("conformance","qa") or review.get("disposition")!="revision-required"
            or review.get("inputHead")!=head or review.get("dispute") or not history or history[-1]!=review["id"]
            or task.get("active") or task.get("artifact")!=action["id"] or task.get("disputedReview")
            or task.get("disputeCase") or review["id"] in task.get("disputed",[])):
        return False
    task.setdefault("disputed",[]).append(review["id"])
    task["disputedReview"]=dict(receipt=review["id"],development=action["id"],head=head,stage=stage)
    task["stage"]=stage
    if stage=="qa":
        task.get("rechecks",{}).pop("conformance",None)
    permit_dispute(task,head)
    return True


def permit_dispute(task,head):
    stop=task.get("reviewStop")
    if stop and stop["stage"]==task["stage"]:
        # The stopped review takes this same head once more, by the process's own forward default.
        task.update(reviewPermit={"receipt":stop["receipt"],"candidate":head},forwardPermit=stop["receipt"])


def carried_review(state,issue,task):
    """The checks a development referral carried to the review this Task's stage still owes on its delivered head."""
    stage=task.get("stage")
    receipt=task.get("rechecks",{}).get(stage) if stage in ("conformance","qa") else None
    head=(state["actions"].get(task.get("artifact")) or {}).get("head")
    rows=[row for row in task.get("unverifiedChecks",[]) if row["receipt"]==receipt and row.get("head")==head]
    return dict(stage=stage,head=head,receipt=receipt,checks=rows) if rows and not task.get("active") else None


def referred_route(state,issue,task):
    """Where a Task goes instead of back to completion when its last completion turn referred the delivered head without a
    change. Completion judges and publishes a head the reviews approved: while conformance or QA holds no settled, approved
    turn whose input head is this head, completion has nothing it can deliver, and that review is the stage owed. When both
    approved it, the referral was about the published pull request, which the process measures again and returns to
    completion only once, as the same stage and head are never sent the same referral twice. None when the last completion
    turn is no referral of this head (or there is no delivered head), so every other route stays as it is."""
    head=(state["actions"].get(task.get("artifact")) or {}).get("head")
    history=state.get("stages",{}).get(f"{issue}/completion",[])
    last=state["actions"].get(history[-1]) if history else None
    if (not head or not last or last.get("status")!="settled" or last.get("disposition")!="referred-to-owner"
            or last.get("inputHead")!=head):
        return None
    from .narrow_correction import reviewed_heads
    heads=reviewed_heads(state,issue,task,head)
    for stage in ("conformance","qa"):
        if not any(row.get("inputHead") in heads and row.get("disposition")=="approved" for _,row in review_receipts(state,issue,stage)):
            return stage
    return "verify-task-completion" if (task.get("publication") or {}).get("pr") else None


def route_referred(state,issue,task):
    """Register the stage referred_route names for a Task about to go back to completion, with the rechecks of the review
    stages that judge the delivered head again (as close_correction records them), and return it; None changes nothing."""
    stage=referred_route(state,issue,task)
    if not stage:
        return None
    if stage in ("conformance","qa"):
        owed=("qa",) if stage=="qa" else ("conformance","qa")
        owed+=("completion",) if task.get("publication") else ()
        task["rechecks"]={**task.get("rechecks",{}),**{name:task["artifact"] for name in owed}}
    task["stage"]=stage
    return stage


def finish_stage(state,issue,action_id,epoch,outcome):
    task=current(state,issue)
    if task["active"]!=action_id:raise Refused("action is not the current stage")
    settle(state,action_id,epoch,outcome)
    action=state["actions"][action_id]
    task["active"]=None
    from . import check_report,comment_rounds
    if comment_rounds.confirm(task,action) or check_report.confirm(task,action):
        # Every review comment was answered with a reason, or every failed hosted check was reported as needing no code
        # change, and no code changed: the Governor confirms the reasons, or the process measures the checks and acts, and
        # no review of the unchanged head is made again.
        pass
    elif action["disposition"]=="approved":
        if task["correction"]:
            from .narrow_correction import accept
            close_correction(task,action_id,accept(state,issue,task,action) if action["stage"]=="development" else None)
        task.update(stage=NEXT[action["stage"]],correction=None)
        if action["stage"]=="plan":task.pop("replanned",None)
        if action["stage"]=="development":
            from .convergence import stop_unchanged,unchanged_loop
            review=unchanged_loop(state,issue,task)
            if review:
                # The same head came back a second time: no stage that already has its receipt is registered again.
                stop_unchanged(state,issue,task,review)
            else:
                # The head came back as it was: every stage that already approved it is passed, so the Task stands at the
                # first stage with no verdict on this head.
                advance_held(state,issue,task)
        asked=task.get("riskRecheck") or {}
        if (action["stage"]=="conformance" and asked.get("head") and action.get("riskRecheck")==asked.get("digest")
                and action.get("inputHead")==asked["head"]==(task.get("publication") or {}).get("head")):
            # The reviewer was asked only for a risk verdict on the published head: the completion check takes it.
            task["stage"]="verify-task-completion"
        restore_inherited_stop(state,issue)
        open_dispute(state,issue,action)
    elif (action["disposition"]=="referred-to-owner" and action.get("bodyReferral") and action["stage"]=="development"
            and (task.get("publication") or {}).get("pr")):
        # The developer found the fault in the pull request's description, which no file of its checkout holds. The
        # completion check measures the published head again; a line it still faults goes back to the architect who
        # wrote the description (gate_findings.description_returned). No stop, no scope decision.
        if task.get("correction"):
            task["resolved"].append(task["correction"])
        task.pop("gateCorrection",None)
        task.update(stage="verify-task-completion",correction=None,
                    bodyReferred=dict(receipt=action_id,head=task["publication"].get("head"),named=action["bodyReferral"].get("named")))
        restore_inherited_stop(state,issue)
    elif action["disposition"] in ("exhausted","referred-to-owner") and not forward_referral(state,issue,action):
        task["stage"]="owner-decision"
