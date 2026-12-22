"""Pure dispatch bookkeeping. The trusted caller persists each transition by CAS before delivery."""

import subprocess
import hashlib
import json
import re
import time


def owner_turns(state,issue,stage):
    """Turns added to a stage of an existing PR each time its owner resumed it after the stage ran out."""
    if str(issue) in state.get("tasks",{}):
        # A registered Task its owner resumed from a park carries its own added turns.
        return state["tasks"][str(issue)].get("ownerTurns",{}).get(stage,0)
    return state.get("migrationInventory",{}).get(str(issue),{}).get("ownerTurns",{}).get(stage,0)


def overturned_reviews(state,issue):
    """Rejections the process itself overturned, and the same-head reviews that overturned them.

    A developer disputed the finding without a change and the same review stage then approved that head, or the
    Governor dismissed the finding. Returns the overturned rejection receipts and the approving dispute reviews."""
    rejected,reviews=set(),set()
    def chain(receipt):
        while receipt and receipt not in rejected:
            rejected.add(receipt)
            receipt=(state["actions"].get(receipt,{}).get("dispute") or {}).get("receipt")
    for stage in ("conformance","qa"):
        for key in state.get("stages",{}).get(f"{issue}/{stage}",[]):
            row=state["actions"][key]
            dispute=row.get("dispute")
            if dispute and (row.get("disposition")=="approved" or dispute.get("dismissed")):
                chain(dispute.get("receipt"))
                if row.get("disposition")=="approved":
                    reviews.add(key)
    case=state.get("tasks",{}).get(str(issue),{}).get("disputeCase") or {}
    if case.get("state")=="dismissed":
        chain(case.get("receipt"))
        chain(case.get("first"))
    return rejected,reviews


def idle_closed(action):
    """Whether this turn was ended undelivered because its worker sat idle or its Task had to wait on a Question: a
    review, completion or development turn, or a stage a lead held itself when its idle seat was given up. The same
    cause then takes a new turn: a turn that ended with no output is not the output, so a dispatch of it is never
    answered with the turn that ended."""
    closed=(action or {}).get("idleClosed")
    return bool(closed and action.get("status")=="settled" and action.get("disposition")=="interrupted"
                and (action.get("stage") in ("plan","conformance","qa","completion","development","question-sweep") or (isinstance(closed,dict) and closed.get("seatYielded"))))


def resumed_past(state,issue,action):
    """Whether the owner or the Governor resumed the Task past this turn, which had stopped it: the turn stays as it
    settled, and the same cause takes a new one. Without this the dispatch of a resumed correction is answered with
    the turn that stopped, nothing is sent, and the step stays owed."""
    task=state.get("tasks",{}).get(str(issue)) or {}
    return bool(action and action.get("status")=="settled" and action.get("disposition") in ("referred-to-owner","exhausted")
                and action.get("id") in task.get("ownerReopened",()))


def outage_turns(state,issue,stage):
    """Turns of this stage that ended undelivered while the worker's workspace tool was failing, or that the process
    ended because the Task had to wait on a Question."""
    closed=[state.get("actions",{}).get(key,{}).get("idleClosed") or {} for key in state.get("stages",{}).get(f"{issue}/{stage}",[])]
    # A turn the process ended because its lead widened the plan it worked to is not counted either.
    # Nor is a turn that was issued without the scope a ruling had granted: it could only refer the same files again.
    return (sum(1 for record in closed if record.get("toolOutage") or record.get("question") or record.get("scopeAmended")
                or record.get("refusedHandoff"))
            +sum(1 for key in state.get("stages",{}).get(f"{issue}/{stage}",[])
                 if state.get("actions",{}).get(key,{}).get("scopeWithheld") or state.get("actions",{}).get(key,{}).get("referralLoop")))


def review_receipts(state,issue,stage):
    """The turns of this stage that left a review receipt, oldest first, as (id, action).

    A turn that ended without a verdict reviewed nothing: a launch that was not delivered, and a turn the process
    ended itself because its worker sat idle or its lead's seat was given up. Every reader that asks whether a plan
    or a head has been reviewed reads this one list, so a turn the process ended never closes what it was given."""
    rows=((key,state["actions"][key]) for key in state["stages"].get(f"{issue}/{stage}",[]))
    return [(key,row) for key,row in rows if row.get("disposition") not in ("not-delivered","interrupted")
            and not unanswered(row)]


def unanswered(row):
    """A review turn whose session ended without a verdict: it left no finding and no assessment, so the review it
    was given is still owed and runs again."""
    return bool(row.get("missingVerdict")) and not row.get("finding") and not row.get("assessment")


LAUNCH_WAITS=(0,30,60,120,300,900)
LAUNCH_DEFECT=5


def unstarted(action):
    """A launch that failed before any worker started: no terminal ever carried it, so it is not a turn."""
    return bool(action and action.get("status")=="settled" and action.get("disposition")=="not-delivered"
                and action.get("transport")=="exec-refused" and not action.get("terminal"))


def uncounted(action):
    """A turn that is a turn nowhere: a launch that never started, a Governor case whose provider did not answer, or
    a turn the process ended itself when it gave up an idle seat. None of them uses up a turn of its stage."""
    closed=(action or {}).get("idleClosed")
    if (action or {}).get("baseMove"):
        # A review owed only because the default branch moved under a head that had passed is no attempt of the stage.
        return True
    if action and action.get("voided"):
        # An assessment whose follow-up was later classed a defect follow-up was a turn lost to a process fault.
        return True
    return unstarted(action) or bool(action and action.get("status")=="settled" and (
        (action.get("stage")=="governor" and action.get("failure")=="governor-invocation")
        or (isinstance(closed,dict) and closed.get("seatYielded") and action.get("disposition")=="interrupted")))


def turns_used(state,stage_key):
    """How many turns a stage has had: its recorded actions that reached a worker. This is the one count every
    reader of a stage's budget uses, so a launch that never started is a turn nowhere."""
    actions=state.get("actions",{})
    return sum(1 for key in state.get("stages",{}).get(stage_key,[]) if not uncounted(actions.get(key)))


def launch_wait(state,history,now):
    """Refuse a new launch while the last ones failed before their worker started and the wait since the last has
    not passed. The first retry is immediate, then the waits grow and stay at fifteen minutes; from the fifth
    failure on it is named a process defect."""
    failed=0
    for key in reversed(history):
        if not unstarted(state["actions"][key]):
            break
        failed+=1
    if not failed:
        return
    last=state["actions"][history[-1]]
    left=last.get("settledAt",0)+LAUNCH_WAITS[min(failed,len(LAUNCH_WAITS))-1]-int(now)
    if left>0:
        why=last.get("launchError") or "the worker's workspace could not be prepared"
        defect=("This is a process defect, not a fault of the Task or of your dispatch: report it to the Director "
                "as a blocker. " if failed>=LAUNCH_DEFECT else "")
        raise LaunchWaits(f"the last {failed} launches of this stage failed before the worker started: {why}. None is "
                          f"counted as a turn. {defect}The process allows the next launch in {left} seconds; "
                          "dispatch again then, not sooner")


def refunded_turns(state,issue,stage):
    """Turns of this stage that do not count against its limit: those spent on a finding the process overturned,
    those lost to an outage of the workspace tool and those ended for a Question."""
    return overturned_turns(state,issue,stage)+outage_turns(state,issue,stage)+process_fault_turns(state,issue,stage)


PROCESS_REPAIR="hold-for-process-repair"


def process_fault_turns(state,issue,stage):
    """Turns of this stage lost to a fault of the process, by the journal's own record: the Governor held their stop
    for process repair. For a work stage that is a turn whose worker referred it and whose stop was so held: no turn
    could have moved it. For the Governor it is every such ruling: saying that the process must be repaired is no
    turn spent on the Task, however often a new release had it look again."""
    record=state.get("tasks",{}).get(str(issue)) or state.get("migrationInventory",{}).get(str(issue)) or {}
    held=[str(row.get("case","")) for row in record.get("governorRulings",[]) if row.get("stage")=="stop" and row.get("choice")==PROCESS_REPAIR]
    if stage=="governor":
        # Also each ruling on a round the process itself spoiled (a review that judged without its issue text).
        noted_rounds=record.get("processFaultTurns",[])
        rulings=record.get("governorRulings",[])
        spoiled=[row for row in rulings if row.get("choice")!=PROCESS_REPAIR
                 and any(key in str(row.get("case","")) for key in noted_rounds)]
        return len(held)+len(spoiled)+len([row for row in unmoved_rulings(rulings) if row not in spoiled])
    actions=state.get("actions",{})
    # A rejection of a no-change plan by a review that was not told what such a plan is judged on is recorded on the
    # Task (operational.note_unruled).
    noted=set(record.get("processFaultTurns",[]))
    when=[row.get("at",0) for row in record.get("governorRulings",[]) if row.get("stage")=="stop" and row.get("choice")==PROCESS_REPAIR]
    def lost(key):
        row=actions.get(key) or {}
        # A turn whose worker referred it, or that used its stage's last turn, and whose stop was so held: no turn
        # could have moved it. So is a turn a kit release gave a held Task (its cause is "return/...") when the hold
        # stood again once it ended: the release had not changed what refused the work, and the turn went to that.
        if row.get("disposition") in ("referred-to-owner","exhausted") and any(case.startswith(f"stop/task/{key}/") for case in held):
            return True
        return (str(row.get("cause") or "").startswith("return/") and row.get("status")=="settled" and bool(row.get("settledAt"))
                and any(at>=row["settledAt"] for at in when))
    return sum(1 for key in state.get("stages",{}).get(f"{issue}/{stage}",[])
               if not uncounted(actions.get(key)) and (key in noted or lost(key)))


def unmoved_rulings(rulings):
    """The stop rulings (not themselves held) that a later ruling held for process repair names, by its case
    (<receipt first 8>/<n>), as one that did not move the work: the same stop came back because the process, not the
    ruled content, kept it stuck, so the turn that ruled on it was lost to that fault."""
    found=[]
    for at,row in enumerate(rulings):
        if row.get("stage")!="stop" or row.get("choice") in (None,PROCESS_REPAIR):
            continue
        parts=str(row.get("case","")).split("/")
        if len(parts)<4:
            continue
        pattern=re.compile(rf"{re.escape(parts[2][:8])}(?:\.\.\.)?/{re.escape(parts[3])}(?!\d)")
        if any(pattern.search(str(later.get("reason",""))) for later in rulings[at+1:]
               if later.get("stage")=="stop" and later.get("choice")==PROCESS_REPAIR):
            found.append(row)
    return found


def overturned_turns(state,issue,stage):
    """Turns of this stage spent on a finding that was overturned.

    The overturned rejection and the review that overturned it are refunded to their review stage. The development
    turn that answered an overturned finding without a change is refunded to development."""
    if stage not in ("conformance","qa","development") or str(issue) not in state.get("tasks",{}):
        return 0
    rejected,reviews=overturned_reviews(state,issue)
    if not rejected:
        return 0
    history=state.get("stages",{}).get(f"{issue}/{stage}",[])
    if stage=="development":
        return sum(1 for key in history if state["actions"][key].get("reviewReceipt") in rejected
                   and state["actions"][key].get("head") and state["actions"][key].get("head")==state["actions"][key].get("inputHead"))
    return sum(1 for key in history if key in rejected or key in reviews)


def last_turn(state,rec):
    """Whether this action is the last counted turn of its stage: the fifth, after the turns the process gave back
    and the turns it added (an owner's resume, a gate correction, a new finding)."""
    issue=rec.get("issue")
    if unstarted(rec):
        # A launch that never started is no turn, so it is never a stage's last.
        return False
    return rec["ordinal"]-refunded_turns(state,issue,rec["stage"])-owner_turns(state,issue,rec["stage"])==5


EXTENSIONS=2
EXTENDED=("development","conformance","qa","completion")


def extend_for_finding(state,rec):
    """Give a Task one more turn in each stage when the last turn of a review stage rejected something new.

    A stage's limit stops a loop on one finding. A finding this stage has not rejected before, or a rejection of
    work a gate correction of the process produced, is new engineering work: it returns to development uncharged.
    Each extension is recorded on the Task, and a Task gets at most two."""
    task=state.get("tasks",{}).get(str(rec.get("issue")))
    if not task or rec["stage"] not in ("conformance","qa") or not rec.get("finding"):
        return False
    given=task.get("findingExtensions",[])
    if len(given)>=EXTENSIONS:
        return False
    earlier={state["actions"][key].get("finding") for key in state["stages"].get(f"{rec['issue']}/{rec['stage']}",[])
             if key!=rec["id"] and state["actions"][key].get("disposition") in {"revision-required","exhausted"}}
    cause=str(rec.get("cause") or "")
    corrected=state["actions"].get(cause[len("recheck/"):]) if cause.startswith("recheck/") else None
    gate=bool(corrected and corrected.get("gateEvidence"))
    if rec["finding"] in earlier and not gate:
        return False
    turns=dict(task.get("ownerTurns",{}))
    for stage in EXTENDED:
        turns[stage]=turns.get(stage,0)+1
    task["ownerTurns"]=turns
    task["findingExtensions"]=[*given,dict(receipt=rec["id"],stage=rec["stage"],finding=rec["finding"],
                                           reason="gate-correction" if gate else "new-finding")]
    return True


def turn_closes(state,holder,last):
    """Whether this last turn of a stage, recorded as the one that used its budget, still closes the stage.

    It does until turns are given after it (an owner's resume, a Governor ruling, a moved head, a refund) and the
    stage has room for them. The park and the admission of the next turn both read this."""
    if last.get("disposition")!="exhausted":
        return False
    issue,stage=last["issue"],last["stage"]
    given=owner_turns(state,issue,stage)+refunded_turns(state,issue,stage)
    return not given or bool(exhausted_stages(state,holder,issue,[stage]))


def baseline_turns(task,stage):
    """The turns a stage starts with: what its frozen baseline left it, none for a stage the baseline does not
    name, five without a baseline. The dispatch and the test for a spent stage both read it here."""
    return task["historyBaseline"].get("remaining",{}).get(stage,0) if "historyBaseline" in task else 5


def exhausted_stages(state,task,issue,stages):
    closed=[]
    for stage in stages:
        key=f"{issue}/{stage}"
        used=turns_used(state,key)+state.get("nativeReviewCharges",{}).get(key,0)
        start=baseline_turns(task,stage)
        if type(start)!=int or used>=start+owner_turns(state,issue,stage)+refunded_turns(state,issue,stage):
            closed.append(stage)
    return closed

STAGES = frozenset(
    (
        "refinement",
        "plan",
        "development",
        "conformance",
        "qa",
        "completion",
        "governor",
        "security",
        "delivery-review",
        "train-provenance",
        "promotion-provenance",
        "principal-review",
        "backlog-filing",
        "question-sweep",
        "requirement-review",
        "requirement-acceptance",
        "prior-work-review",
        "iteration-conflict-review",
    )
)
TERMINAL = frozenset(("approved", "exhausted", "referred-to-owner"))
PROJECT_STAGES = frozenset(("coaching",))


FORCED={}


def forced(gate,**where):
    """The one place a rehearsal forces a gate to answer as it chooses: FORCED maps a gate's name to a function that
    raises what the gate is to say. The process itself never fills it; an empty table costs one lookup."""
    hook=FORCED.get(gate)
    if hook:
        hook(**where)


class Refused(ValueError):
    pass


class NoSeat(Refused):
    """The pull request or Task has no team step owed: no lead is seated for it, and nothing is wrong."""


class Unreadable(Refused, OSError, subprocess.SubprocessError):
    """A read of the outside world (a terminal listing, a hosted answer, a file) came back unusable. It is the
    transport's fault, never evidence about a Task: whatever caught it retries on a later pass and counts nothing
    against the Task it was reading for. It is also an OSError and a SubprocessError, so every handler written for a
    read that failed in those words still catches it."""


def transient(error):
    """Whether this error is only a read or the transport failing, which says nothing about the Task read for.

    A journal Conflict never is: it is the journal moving under a writer, which its own loops handle. A plain
    RuntimeError is counted as the transport here because the journal's Git operations, the hosts and the process
    listings raise it for a failed read; every caller bounds it (read_faults.hold) and judges it as before once the
    same failure has stood for the bound."""
    import json as _json
    import subprocess as _subprocess
    from .journal import Conflict
    if isinstance(error, Conflict):
        return False
    return isinstance(error, (Unreadable, OSError, RuntimeError, _subprocess.SubprocessError, _json.JSONDecodeError))


class LaunchWaits(Refused):
    """The stage's last launches failed before a worker started; the next one waits."""


class BudgetExhausted(Refused):
    pass


def new_state(project):
    if not isinstance(project, str) or not project.strip():
        raise Refused("missing project identity")
    return {
        "version": 1,
        "project": project,
        "epoch": 0,
        "owner": None,
        "stages": {},
        "actions": {},
    }


def check_epoch(state, epoch):
    if type(epoch) is not int or epoch < 1 or epoch != state["epoch"] or state.get("retirement"):
        raise Refused("invalid owner epoch")


def worker_task(state, issue, receipt):
    task = state.get("tasks", {}).get(str(issue))
    if task:
        return task
    action = state["actions"].get(receipt, {})
    if (action.get("repairPr") and action["issue"] == issue and action["epoch"] == state["epoch"]
            and action["status"] == "acknowledged" and action.get("criteria")):
        return dict(active=receipt, stage="development", criteria=action["criteria"])
    return {}


REOPENING_REVIEWS = frozenset(("security","delivery-review","train-provenance","promotion-provenance","principal-review",
                               "question-sweep","requirement-review","requirement-acceptance","prior-work-review","iteration-conflict-review"))


def check_request(state, issue, stage, cause, backlog):
    if not backlog and stage!="iteration-conflict-review" and str(issue) in state.get("landedTasks",{}):
        raise Refused("task already landed")
    if stage in PROJECT_STAGES:
        raise Refused("coaching requires a scheduled project window")
    if type(issue) is not int or issue < 1 or stage not in STAGES:
        raise Refused("invalid issue or canonical stage")
    if not isinstance(cause, str) or not 0 < len(cause) <= 256:
        raise Refused("invalid operation identity")


def check_native_review(state, stage_key):
    native=state.get("nativeReviewWorkers",{}).get(stage_key)
    if native and state["actions"][native]["status"]!="settled":
        raise Refused("prior native reviewer needs reconciliation")
    if native:
        from .native_review_permits import stopped_native
        if stopped_native(state,stage_key):
            raise Refused("native review stopped and requires the exact corrected candidate authorization")


def backlog_prior(state, stage_key, cause):
    """The finished backlog-filing action for this cause, else the identity fields a retry adds after an interruption."""
    prior = next((key for key in reversed(state["stages"].get(stage_key, []))
                  if state["actions"][key]["cause"] == cause), None)
    if not prior:
        return None, []
    previous = state["actions"][prior]
    withdrawn = prior in (state.get("incidentalFindings", {}).get(cause) or {}).get("resession", [])
    # A session whose decision was withdrawn is followed by a new one, as an interrupted session is.
    if previous.get("disposition") != "interrupted" and not withdrawn:
        return previous, []
    return None, [prior]


def iteration_scope(stage, stage_key, iteration_key, verified_delivery_head):
    """The stage key and identity fields of a project-scope iteration review."""
    if stage!="iteration-conflict-review":
        if iteration_key is not None:
            raise Refused("iteration identity belongs only to iteration conflict review")
        return stage_key, []
    if not verified_delivery_head or not isinstance(iteration_key,str) or len(iteration_key)!=64 or any(c not in "0123456789abcdef" for c in iteration_key):
        raise Refused("iteration review needs its registered project and iteration identity")
    return f"iteration/{iteration_key}/{stage}", [iteration_key]


def adopted_qa_reopens(state, issue, cause, previous, existing_qa):
    """Whether an adopted PR's approved QA reopens for a new head or a new recheck verdict."""
    observed=state.get("migrationInventory",{}).get(str(issue),{})
    from .issue_team import adopted_qa_recheck
    recheck=adopted_qa_recheck(state,issue,observed)
    return bool(observed.get("pr")==previous["existingPr"] and isinstance(existing_qa,str)
                and (previous.get("inputHead")!=existing_qa or (recheck and observed.get("head")==existing_qa
                     and cause.endswith("/recheck/"+recheck) and previous.get("recheckVerdict")!=recheck)))


def reopens(state, issue, stage, cause, previous, *, backlog, approved_correction, new_governor_measurement,
            verified_delivery_head, existing_qa, train_repair, qa_repair=False):
    """Whether a closed stage may take one more reservation for this cause."""
    approved = previous["disposition"] == "approved"
    reopen = (
        approved_correction is True
        and ((stage == "development" and cause.startswith("correction/"))
             or (stage=="refinement" and cause.startswith(("after/","governor/","return/","reregistered/")))
             or (stage in {"conformance", "qa", "completion"} and cause.startswith("recheck/")))
        and approved
    )
    if (stage == "governor" and new_governor_measurement is True and
            previous["disposition"] in {"approved", "referred-to-owner"}):
        reopen = True
    if backlog and approved:
        reopen=True
    if existing_qa and stage=="qa" and previous.get("existingPr") and approved:
        reopen = adopted_qa_reopens(state, issue, cause, previous, existing_qa)
    if qa_repair and stage=="development" and previous.get("repairPr") and previous["disposition"]=="referred-to-owner":
        # A referred correction is sent again on the same head once its obstacle is removed. The turn budget bounds it.
        # Review comments are another finding: their correction is not closed by the referral of an earlier one.
        reopen = cause=="repair-recovery/"+previous["id"] or (
            cause.startswith("thread-correction/") and not previous.get("threadRejection"))
    if (train_repair or qa_repair) and stage=="development" and previous.get("repairPr") and approved:
        observed = state.get("migrationInventory", {}).get(str(issue), {})
        reopen = (previous["repairPr"] == observed.get("pr") and previous.get("head") == observed.get("head")
                  and previous["inputHead"] != observed.get("head"))
    task=state.get("tasks",{}).get(str(issue),{})
    decision=task.get("scopeDecision")
    if (decision and decision in task.get("scopeDecisions",{}) and cause=="successor/"+decision
            and stage in {"refinement","plan","development","conformance","qa","completion"}
            and approved):
        reopen=True
    if (stage=="plan" and approved and task.get("replanned") and not task.get("approvedPlan")
            and task.get("candidatePlan") and task["candidatePlan"]!=previous.get("plan")):
        # A Task registered again after a return with a changed scope: the new draft is reviewed as any plan.
        reopen=True
    if stage in REOPENING_REVIEWS and verified_delivery_head and approved:
        reopen = True
    if stage=="delivery-review" and verified_delivery_head:
        # The process extended the review past this turn: it gave no verdict, judged an earlier head, or named
        # gates that were measured again since.
        own=state.get("tasks",{}).get(str(issue)) or state.get("migrationInventory",{}).get(str(issue)) or {}
        if previous.get("id") in own.get("reviewExtensions",()):
            reopen = True
    if (approved_correction is True and stage=="development" and cause.startswith("correction/")
            and previous["disposition"]=="referred-to-owner"
            and any(row["receipt"]==previous.get("id") for row in task.get("unverifiedChecks",()))):
        # The referral was carried to review. A later rejection is corrected like any other.
        reopen = True
    if previous.get("id") in task.get("ownerReopened",()):
        # The owner resumed this parked Task: the turn that stopped it no longer closes its stage.
        reopen = True
    return reopen


def reservation_task(state, issue, stage, *, backlog, project_scope, existing_qa, train_repair, repair_worker, qa_repair=False,
                     existing_security=False, process_case=False):
    """The registered task whose frozen history bounds this reservation."""
    task = {} if backlog or project_scope else state.get("tasks", {}).get(str(issue), {})
    migrated=state.get("migrationInventory",{}).get(str(issue))
    if not backlog and not project_scope and not task and migrated:
        task=migrated.get("registration",{})
        repair_choice = stage == "governor" and repair_worker and worker_task(state, issue, repair_worker).get("active") == repair_worker
        standalone = ((existing_qa and stage=="qa") or ((train_repair or qa_repair) and stage=="development") or repair_choice
                      or (existing_security and stage=="security") or (process_case and stage=="governor"))
        if not standalone and stage!="delivery-review":
            raise Refused("existing PR requires its original delivery history")
    return task


def stage_turns(state, stage, stage_key, task, *, existing_qa, train_repair, repair_worker):
    """Turns still available in the stage: the frozen baseline, one for an unfrozen existing PR, else five."""
    if task.get("scope_evidence") and "historyBaseline" not in task:
        raise BudgetExhausted("historical stage evidence required")
    available = baseline_turns(task,stage)
    if (train_repair or repair_worker) and "historyBaseline" not in task:
        available = 1
    if type(available)==int:
        available-=state.get("nativeReviewCharges",{}).get(stage_key,0)
    return available


def same_written(first,second):
    """Whether two Requirement review causes ("requirement/<digest of the written state>[/after/<review>]") name one
    written state."""
    first,second=str(first).split("/"),str(second).split("/")
    # A cause that names no written state is counted with every other turn of the stage.
    return first[0]!="requirement" or second[0]!="requirement" or first[:2]==second[:2]


def reserve(state, issue, stage, cause, epoch, *, approved_correction=False, new_governor_measurement=False,
            verified_delivery_head=False,iteration_key=None,existing_qa=False,train_repair=False,repair_worker=None,qa_repair=False,
            existing_security=False,process_case=False,base_move=None,owed_again=False,reassessment=False,relaunch=False):
    check_epoch(state, epoch)
    finding=state.get("incidentalFindings",{}).get(cause) if stage=="backlog-filing" and isinstance(cause,str) else None
    backlog=bool(finding and finding["issue"]==issue and finding["status"]=="awaiting-architect")
    check_request(state, issue, stage, cause, backlog)
    stage_key=f"{issue}/{stage}"
    check_native_review(state, stage_key)
    identity_fields=[state["project"],issue,stage,cause]
    if backlog:
        previous, extra = backlog_prior(state, stage_key, cause)
        if previous:
            return previous
        identity_fields += extra
    stage_key, extra = iteration_scope(stage, stage_key, iteration_key, verified_delivery_head)
    identity_fields += extra
    identity=json.dumps(identity_fields,separators=(",",":"))
    action_id = hashlib.sha256(identity.encode()).hexdigest()
    while True:
        # A turn ended because its worker sat idle, or one the Task was resumed past, is followed by a new turn for
        # the same cause. A turn that was followed once stays followed, whatever the Task records later.
        follower=hashlib.sha256(json.dumps([*identity_fields,action_id],separators=(",",":")).encode()).hexdigest()
        held=state["actions"].get(action_id)
        # A stage the Task owes now (`owed_again`: its dispatch is the step the process named) is not answered with a turn
        # of the same cause that already settled: that turn did its work and the Task still owes the stage, so the step
        # is a new turn, whatever the turn ended with (a ruling that asks for the correction in code, an interruption
        # nothing recorded). The count of the stage's turns bounds it.
        settled_again=bool(owed_again and held and held.get("status")=="settled" and not unstarted(held))
        # A launch that never started a worker is no turn (`unstarted`). A caller that owes the same request again
        # (`relaunch`: the security review of one head and base, whose cause is fixed by its evidence) is given a new
        # launch after the wait of launch_wait, not the failed one back for ever.
        dead=bool(relaunch and held and unstarted(held))
        if not (idle_closed(held) or resumed_past(state,issue,held) or settled_again or dead or (held and follower in state["actions"])):
            break
        identity_fields.append(action_id)
        action_id=follower
    if action_id in state["actions"]:
        return state["actions"][action_id]
    from .directions import require_released
    require_released(state,issue,stage)
    history = state["stages"].get(stage_key, [])
    if history:
        previous = require_reconciled(state, history)
        # Five turns bound the review of one written state of a Requirement. A review of an earlier state is no
        # attempt at this one: the process's own filing, correction and notes each write a state that needs a review.
        earlier=stage=="requirement-review" and not same_written(previous["cause"],cause)
        if (previous["disposition"] == "exhausted" and not earlier and not base_move and not reassessment
                and not owner_turns(state,issue,stage)+refunded_turns(state,issue,stage)):
            raise BudgetExhausted("stage limit reached")
        reopen = reopens(state, issue, stage, cause, previous, backlog=backlog, approved_correction=approved_correction,
                         new_governor_measurement=new_governor_measurement, verified_delivery_head=verified_delivery_head,
                         existing_qa=existing_qa, train_repair=train_repair, qa_repair=qa_repair)
        if (previous["disposition"]=="exhausted" and earlier) or base_move:
            reopen=True
        if previous["disposition"]=="exhausted" and not reopen:
            # The count that parks the work is the count that admits its next turn.
            holder=state.get("tasks",{}).get(str(issue)) or state.get("migrationInventory",{}).get(str(issue),{}).get("registration") or {}
            reopen=not turn_closes(state,holder,previous)
        if previous["disposition"] in TERMINAL and not reopen:
            raise Refused("stage is closed")
    task = reservation_task(state, issue, stage, backlog=backlog, project_scope=stage=="iteration-conflict-review",
                            existing_qa=existing_qa, train_repair=train_repair, repair_worker=repair_worker, qa_repair=qa_repair,
                            existing_security=existing_security, process_case=process_case)
    available = stage_turns(state, stage, stage_key, task, existing_qa=existing_qa, train_repair=train_repair,
                            repair_worker=repair_worker)
    # Each incidental finding has its own turns: a Task that reports many findings never closes filing for the rest.
    used=[key for key in history if state["actions"][key]["cause"]==cause] if backlog else history
    if stage=="requirement-review":
        used=[key for key in history if same_written(state["actions"][key]["cause"],cause)]
    # A launch that failed before its worker started is not a turn: it is tried again after a growing wait.
    used=[key for key in used if not uncounted(state["actions"][key])]
    launch_wait(state,history,time.time())
    # A turn spent on a finding the process later overturned is given back.
    granted = 0 if backlog else owner_turns(state,issue,stage)+refunded_turns(state,issue,stage)
    if type(available)!=int or not 0<=available<=5 or (len(used)>=available+granted and not base_move and not reassessment):
        raise BudgetExhausted("stage limit reached")
    action = {
        "id": action_id,
        "epoch": epoch,
        "issue": issue,
        "stage": stage,
        "cause": cause,
        "ordinal": 5 - available + len(used) + 1,
        "status": "reserved",
    }
    if base_move:
        # One review for each base the default branch moves to under a head that passed: the caller admits one
        # assignment for a head and base, and this turn is counted against no stage.
        action["baseMove"] = base_move
    from .review_contents import mark
    mark(action)
    state["actions"][action_id] = action
    state["stages"].setdefault(stage_key, []).append(action_id)
    return action


def require_reconciled(state, history):
    """The newest delivery of a stage is settled before another is reserved or tried again; returns it."""
    previous = state["actions"][history[-1]]
    if previous["status"] != "settled":
        raise Refused("prior delivery needs reconciliation")
    return previous


def reopen(state, action_id, epoch, *, repair_worker=None, process_case=False):
    """A Governor try again of a case whose provider did not answer is the one action put back as a reservation: the same
    checks and fields as `reserve` gives a new one (the current epoch, the stage's budget, the ordinal), and no turn is
    spent when a check refuses."""
    check_epoch(state, epoch)
    row = state["actions"][action_id]
    issue, stage = row["issue"], row["stage"]
    check_request(state, issue, stage, row["cause"], False)
    stage_key = f"{issue}/{stage}"
    check_native_review(state, stage_key)
    from .directions import require_released
    require_released(state, issue, stage)
    # Put again, the case is the newest of its stage as a reservation is: whatever settled meanwhile came before it.
    later = [key for key in state["stages"].get(stage_key, []) if key != action_id]
    if later:
        require_reconciled(state, later)
    task = reservation_task(state, issue, stage, backlog=False, project_scope=False, existing_qa=False, train_repair=False,
                            repair_worker=repair_worker, process_case=process_case)
    available = stage_turns(state, stage, stage_key, task, existing_qa=False, train_repair=False, repair_worker=repair_worker)
    used = [key for key in state["stages"].get(stage_key, []) if key != action_id and not uncounted(state["actions"][key])]
    granted = owner_turns(state, issue, stage) + refunded_turns(state, issue, stage)
    if type(available) != int or not 0 <= available <= 5 or len(used) >= available + granted:
        raise BudgetExhausted("stage limit reached")
    row.update(epoch=epoch, status="reserved", ordinal=5 - available + len(used) + 1)
    for field in ("disposition", "failure", "diagnostic", "settledAt", "terminal"):
        row.pop(field, None)
    state["stages"][stage_key] = [*later, action_id]
    return row


def record_launch(state, action_id, epoch, terminal):
    """The terminal exists. Only an independent worker response may acknowledge the task."""
    check_epoch(state, epoch)
    rec = state["actions"][action_id]
    if rec["epoch"] != epoch or not isinstance(terminal, str) or not terminal.strip():
        raise Refused("invalid launch receipt")
    if rec["status"] != "reserved":
        if rec.get("terminal") == terminal:
            return
        if rec["status"] == "settled" and not rec.get("terminal") and rec.get("disposition") == "owner-decision":
            # Its work stopped for a ruling while the launch was under way: the terminal is recorded on the
            # released assignment so the process closes it, and the launch is not refused.
            rec["terminal"] = terminal
            return
        raise Refused("conflicting launch receipt")
    rec.update(status="launched", terminal=terminal)


def acknowledge(state, action_id, epoch, terminal):
    check_epoch(state, epoch)
    rec = state["actions"][action_id]
    if rec["epoch"] != epoch or not isinstance(terminal, str) or not terminal.strip():
        raise Refused("invalid acknowledgment")
    if rec["status"] == "launched" and rec["terminal"] != terminal:
        raise Refused("worker terminal differs from launch receipt")
    if rec["status"] not in {"reserved", "launched"}:
        if rec.get("terminal") == terminal:
            return
        raise Refused("conflicting delivery receipt")
    rec.update(status="acknowledged", terminal=terminal)


def settle(state, action_id, epoch, disposition):
    check_epoch(state, epoch)
    rec = state["actions"][action_id]
    if disposition not in TERMINAL | {"revision-required"}:
        raise Refused("invalid disposition")
    if disposition == "revision-required" and last_turn(state,rec) and not extend_for_finding(state,rec):
        disposition = "exhausted"
    if rec["status"] == "settled" and rec["disposition"] == disposition:
        return
    if rec["status"] != "acknowledged":
        raise Refused("missing acknowledgment or conflicting outcome")
    rec.update(status="settled", disposition=disposition)
