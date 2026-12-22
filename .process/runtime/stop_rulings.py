"""Decide by a Governor ruling every stop that once asked the owner to resume or keep a Task parked.

A turn budget that ran out, a worker that referred its work without a change, a session that ended on its last
turn: none of these is a product decision. The Task or the existing pull request gives its team slot up, the
Governor reads what stopped it, and the process carries the ruling out: more turns with a statement of what the
next turn must do, the referred review comment filed as backlog debt and closed with that reason, or a product
Question. Rulings are bounded; after them the work is held without a team as a process defect. Nobody is asked."""
import hashlib
import json
import re
import subprocess
import sys
import time
from pathlib import Path

from .authority import canonical
from .convergence import CASES,GRANT,RETRY,RULINGS,SOURCE,evaluator,ruling_target,short
from .dispatch import BudgetExhausted,Refused,check_epoch
from .journal import Conflict
from .plans import save_bytes
from .seat_yield import fault

STOP="stop"
RESUME_TURNS,DISMISS,PRODUCT,HOLD="resume-with-turns","dismiss-as-debt","ask-product-question","hold-for-process-repair"
GRANT_SCOPE="grant-plan-scope"
RETURN_PLAN="return-plan-operation"
APPROVE_PLAN,APPROVE_CHANGES="approve-plan-as-written","approve-plan-with-named-changes"
STAGES=("refinement","plan","development","conformance","qa","security","completion","delivery-review")
WORDS=("referral.json","dispute.md")
QUESTION=("Work on this %s stopped: %s. Nobody is asked to resume it; choose how it goes on. "
          +RESUME_TURNS+": more turns can finish it; closure states precisely what the next turn must do differently, "
          "and it is given to that worker. "
          +DISMISS+": offered only when the developer referred one review comment as right but outside its file "
          "scope; the comment is filed as backlog debt and closed with closure as its reason, and the work goes on. "
          +PRODUCT+": going on needs a product decision the written criteria do not make; closure is the question "
          "for the product owner, then ' Options: ' and the options you see for the answer in your own words, parted by "
          "' | '. "
          +HOLD+": none of these can move it; closure states what in the process must be repaired. "
          "Quote decidingEvidence from one sentence of the evidence that has no quotation mark or line break in it.")


def rows(record):
    return [row for row in record.get("governorRulings",[]) if row["stage"]==STOP]


def spent(record,stop):
    """Whether the bound on rulings for this stop (`stop/task/<receipt>/` or `stop/pr/<pr>-<head>/`) is reached."""
    done=[row for row in rows(record) if str(row.get("case","")).startswith(stop) and not row.get("outage") and not row.get("retry")]
    return len([row for row in done if row.get("choice") in (RESUME_TURNS,GRANT_SCOPE,DISMISS,PRODUCT,RETURN_PLAN)])>=RULINGS or len(done)>=CASES


OUTAGE="governor invocation failed"
# How long the Governor may be out on an open case before `process-broker places` says it as a defect.
OUT_LONG=3600


def out_since(record):
    """Since when the Governor's provider has not answered the open case of this Task or pull request, or None. An
    answer of any kind ends the outage; so does a stop that is no longer the Governor's to rule on."""
    own=(record or {}).get("ownerDecision") or {}
    if own.get("governor")!=STOP or own.get("defect") or own.get("productQuestion"):
        return None
    failed=[]
    for row in reversed(rows(record)):
        if not row.get("outage"):
            break
        failed.append(row)
    return failed[-1]["at"] if failed else None


def out_long(record,now):
    since=out_since(record)
    return since is not None and now-since>=OUT_LONG


def examined(state,issue):
    """What a defect hold was judged on: the kit release that ran and the state of the Task. When either differs
    later, the hold is looked at again: the repair it waits for can only arrive as one of the two."""
    from .kit_refresh import manifest
    from .seat_yield import mark
    release=manifest(Path(__file__).resolve().parents[1])
    return dict(kit=release[0] if release else None,mark=mark(state,issue))


def kit_release():
    """The digest of the kit release that runs, or None in a checkout that has no release."""
    from .kit_refresh import manifest
    release=manifest(Path(__file__).resolve().parents[1])
    return release[0] if release else None


GATE_MEASURED="its held delivery gate is measured again by the kit release that runs now"


def remeasure_gate(state,issue,task,now,*,release=None):
    """Return a Task whose delivery gate the process holds to its completion check when the gate was held under
    another kit release than the one that runs: the release may measure what the earlier one failed, and that is
    found out by measuring, not by a ruling. Once for each release and held gate; a gate that fails again is held
    under this release and goes to the Governor as before. No Governor turn is spent. Returns what was done, or None."""
    gate,own=task.get("gateDecision") or {},task.get("ownerDecision") or {}
    from .adjudication import GATE_HELD
    if (task.get("stage")!="owner-decision" or not gate.get("held") or gate.get("ownerAnswer") or task.get("active")
            or str(gate["held"]).startswith(GATE_HELD[2]) or own.get("productQuestion") or own.get("ownerChoice")
            or (task.get("publication") or {}).get("head")!=gate.get("head")):
        return None
    kit=(release or kit_release)()
    if not kit or kit in (gate.get("kit"),(task.get("gateRemeasured") or {}).get("kit")):
        return None
    task.pop("gateDecision")
    task.pop("ownerDecision",None)
    task.update(stage="verify-task-completion",gateRemeasured=dict(kit=kit,gate=gate.get("gate"),head=gate.get("head"),at=now))
    return f"{GATE_MEASURED}: the {gate.get('gate') or 'delivery'} gate of {str(gate.get('head'))[:12]} was held under an earlier one, and no Governor turn is spent on it"


def entry_prefix(own):
    """The case prefix of an existing pull request's stop: its head, or the name a re-examination gave it."""
    return f"stop/pr/{own.get('asked') or str(own['pr'])+'-'+str(own['head'])}/"


START_REFUSED="the project's start of the approved plan has been refused"
START_UNMADE="the project's start of the approved plan has not been made"


def refused_step(own):
    """The step the process itself kept being refused at when it wrote this stop (task_publication._stop_start):
    "start", "publish-task-pr" or "verify-task-completion", else None. The stop records it; a start stop written by
    an earlier release is known by its words."""
    if own.get("refused"):
        return own["refused"]
    said=str(own.get("stopped") or own.get("reason") or "")
    if said.startswith((START_REFUSED,START_UNMADE)):
        return "start"
    # A stop of an earlier release that lost the record: the words of task_publication._stop_start name the step.
    step=re.match(r"(publish-task-pr|verify-task-completion) has been refused for \d+ minutes",said)
    return step.group(1) if step else None


NAMED_REFUSED=re.compile(r"the process named dispatching ([a-z-]+) as the lead's step and refused that dispatch")


def named_refused(own):
    """The stage whose dispatch the process named as its lead's step and then refused (refused_handoff.park_dispatch),
    else None."""
    found=NAMED_REFUSED.match(str(own.get("stopped") or own.get("reason") or ""))
    return found[1] if found else None


def held_forward(state,issue,stage):
    """Whether, once this held Task is resumed (on a copy), `stage` is a review whose approving verdict its delivered head
    and plan already hold, so that the process passes it (workflow.advance_held). Nothing is written."""
    import copy
    from .owner_stop import resume
    from .workflow import advance_held,RECHECKED
    scratch=copy.deepcopy(state)
    held=scratch["tasks"].get(str(issue))
    if stage not in (*RECHECKED,"development") or not held or not held.get("ownerDecision"):
        return False
    resume(scratch,issue,held,grant=0)
    return stage in advance_held(scratch,issue,held)


def gate_unmatched(state,issue):
    """Whether, once this held Task is resumed (on a copy), its delivery gate correction belongs to a head no turn answered
    (scope_amendment.unbound_gate says 'close'). Nothing is written."""
    import copy
    from .owner_stop import resume
    from .scope_amendment import unbound_gate
    scratch=copy.deepcopy(state)
    held=scratch["tasks"].get(str(issue))
    if not held or not held.get("ownerDecision"):
        return False
    resume(scratch,issue,held,grant=0)
    return unbound_gate(scratch,held)=="close"


def admitted_again(state,issue,task,stage):
    """Whether the dispatch of `stage` this held Task was refused is owed and admitted once the Task is resumed, by
    the one rule (workflow.draft_turn, workflow.stage_refusal) the step and its refusal both read. The Task is
    resumed on a copy: nothing is written."""
    import copy
    from .owner_stop import resume
    from .dispatch import Refused
    from .workflow import authorize_draft,stage_refusal
    scratch=copy.deepcopy(state)
    held=scratch["tasks"].get(str(issue))
    if not held or not held.get("ownerDecision"):
        return False
    resume(scratch,issue,held,grant=0)
    if stage=="refinement":
        try:
            authorize_draft(scratch,issue,scratch.get("epoch"))
            owed=True
        except Refused:
            owed=False
    else:
        owed=held.get("stage")==stage
    return owed and stage_refusal(scratch,issue,stage) is None


SPENT_STAGE=re.compile(r"dispatching ([a-z-]+) was refused because the stage has no turn left|the ([a-z-]+) turn budget is used up$")


def spent_stage(own):
    """The stage whose spent turns are this stop (refused_handoff.park_dispatch, owner_stop.stop), else None."""
    found=SPENT_STAGE.match(str(own.get("stopped") or own.get("reason") or ""))
    return (found[1] or found[2]) if found else None


def owner_end(state,issue,task,kept,receipt,asked,stopped,now):
    """LEGACY: only the shape of the park that earlier releases wrote (task_stop and entry_stop no longer produce it; the
    sweep migrates every one found to the Governor, owner_stop.restore_governor). The park of a stop the Governor has no turn left to rule on: its owner is asked, once, with the counts. The
    stage's turns and the Governor's are both spent, counted without the turns lost to a fault of the process, so
    nobody in the process can move it and nothing is a defect: more turns, or none, is the owner's to give."""
    from .dispatch import refunded_turns,turns_used
    counts=[]
    for stage in ("refinement","plan","development","conformance","qa","completion","governor"):
        used=turns_used(state,f"{issue}/{stage}")
        lost=refunded_turns(state,issue,stage)
        if used:
            counts.append(f"{stage} {used-lost}"+(f" ({lost} more lost to a process fault and not counted)" if lost else ""))
    return dict(kept,receipt=receipt,asked=asked,stopped=stopped,at=now,ask=True,governorSpent=True,
                reason=f"{stopped}, and {NO_TURNS}. Turns used: {', '.join(counts) or 'none'}")


def refused_start(own):
    """Whether this stop is the one a project start that stayed refused left."""
    return refused_step(own)=="start"


NO_STEP=re.compile(r"has no admissible next step at ([a-z-]+)")


def lift_held_defect(state,issue,record,now):
    """Lift, whoever was asked, the park of a Task whose stop is a defect of the process (a step the process named and
    then refused, or no admissible next step) at a review its delivered head and plan already hold the approving verdict
    of. The Task is resumed and carried through every held verdict to the first stage without one; its owner's Alert
    ends with the stop (owner_stop.stale) and its Question is marked withdrawn. No Governor turn is spent, and no turn
    was spent by the refused dispatch, which never reserved one. A stop that is not that defect (a product Question, a
    scope decision, a turn budget) is never lifted here. Returns what was done, or None."""
    own=record.get("ownerDecision") or {}
    said=str(own.get("stopped") or own.get("reason") or "")
    found=named_refused(own) or (NO_STEP.search(said) or [None,None])[1]
    if (record.get("stage")!="owner-decision" or "defect in the process" not in said or own.get("productQuestion")
            or not found or not held_forward(state,issue,found)):
        return None
    from .owner_stop import resume
    from .workflow import advance_held
    asked=state.get("questions",{}).get(own.get("question"))
    if asked and asked.get("state") in ("open","pending"):
        asked["withdrawn"]=True
    resume(state,issue,record,grant=0)
    passed=advance_held(state,issue,record)
    record.pop("slotResumed",None)
    record.update(slotWait=now)
    return (f"the {found} step the process named is closed because this head and plan already hold the approving "
            f"{' and '.join(passed)} verdict{'s' if len(passed)>1 else ''}; the Task stands at {record['stage']}, its owner's "
            "Alert is withdrawn and no Governor turn is spent")


def reexamine(state,issue,record,now,*,entry=False,declares=None):
    """Examine a defect hold again (see examine); a Task a release lifts out of its stop is given the spend brake's further half bound."""
    what=examine(state,issue,record,now,entry=entry,declares=declares)
    if what and not entry:
        from .spend_brake import grant
        grant(state,issue,now,record)
    return what


def examine(state,issue,record,now,*,entry=False,declares=None):
    """Open a defect hold again when the kit release or the Task's state changed since it was judged. The stop gets
    a new name, so the Governor is asked afresh within the same bounds. Returns what changed, or None."""
    own=record.get("ownerDecision") or {}
    if not entry:
        from .refreshed_handoff import lift
        from .check_report import lift as lift_checks
        from .answered_correction import lift as lift_answered
        from .blocked_seat import lift as lift_blocked
        lifted=(lift_held_defect(state,issue,record,now) or lift(state,issue,record,now) or lift_checks(state,issue,record,now)
                or lift_answered(state,issue,record,now) or lift_blocked(state,issue,record,now))
        if lifted:
            return lifted
    if not entry:
        measured=remeasure_gate(state,issue,record,now)
        if measured:
            return measured
        if kept_gate(record):
            # A hold the Governor itself kept is not the release's to measure once: it is measured again when the
            # release or the Task's state differs from what the Governor ruled on.
            return remeasure_kept_gate(state,issue,record,now)
    if own.get("governor")!=STOP or not own.get("defect") or (entry and (own.get("pr"),own.get("head"))!=(record.get("pr"),record.get("head"))):
        return None
    seen=examined(state,issue)
    if own.get("examined")==seen:
        return None
    before=own.get("examined") or {}
    what="the kit release changed" if before.get("kit")!=seen["kit"] else "the Task's state changed"
    if not entry and idle_stop(record):
        # A lead's undone step is no case for the Governor again: the release may admit the step it could not take, and
        # one that is not admitted is named by the same rule as the dispatch gate's. A fresh lead is given what the Task
        # is owed now; leads that leave it undone are replaced and then ruled on within their own allowance.
        from .owner_stop import resume
        resume(state,issue,record,grant=0)
        record.pop("slotResumed",None)
        record.update(slotWait=now)
        return what+": its lead's undone step is given to a fresh lead as the Task owes it now, and no Governor turn is spent on it"
    named=None if entry else named_refused(own)
    if named and held_forward(state,issue,named):
        # The stop is a review the process named and then refused because this head and plan already hold its approving
        # verdict (workflow.held_receipt, the rule the refusal read). The Task is resumed and the process moves it through
        # every verdict the head holds, to the first stage without one. No lead step, no Governor turn.
        from .owner_stop import resume
        from .workflow import advance_held
        resume(state,issue,record,grant=0)
        from .workflow import answered_gate
        answered=answered_gate(state,record)
        passed=advance_held(state,issue,record)
        record.pop("slotResumed",None)
        record.update(slotWait=now)
        if answered:
            return what+(f": the head {answered['head'][:12]} development delivered answers the delivery gate correction it was "
                         f"given; the Task stands at {record['stage']} and the gate is measured again on that head, and no "
                         "Governor turn is spent on it")
        return what+(f": the {named} dispatch the process named is closed because this head and plan already hold the approving "
                     f"{' and '.join(passed)} verdict{'s' if len(passed)>1 else ''}; the Task stands at {record['stage']} and no "
                     "Governor turn is spent on it")
    if named=="development" and gate_unmatched(state,issue):
        # The stop is a development dispatch for a delivery gate correction that belongs to a head no turn of the Task
        # answered (scope_amendment.unbound_gate): it is closed and the head published now is measured again.
        from .owner_stop import resume
        from .scope_amendment import close_gate
        resume(state,issue,record,grant=0)
        close_gate(record)
        record.pop("slotResumed",None)
        record.update(slotWait=now)
        return what+": the delivery gate correction the development dispatch was refused for belongs to a head that no turn answered; it is closed and the published head is measured again, and no Governor turn is spent on it"
    if named and admitted_again(state,issue,record,named):
        # The stop is a step the process named and then refused. By the rule as it reads now the step is admitted:
        # whatever refused it (an ended turn, a count, a cause) no longer holds. The Task goes on from where it stood;
        # nothing is asked of the Governor.
        from .owner_stop import resume
        resume(state,issue,record,grant=0)
        record.pop("slotResumed",None)
        record.update(slotWait=now)
        return what+f": the {named} dispatch the process named is admitted by the rule as it reads now, and no Governor turn is spent on it"
    step=None if entry else refused_step(own)
    spent=None if entry or step else spent_stage(own)
    if not entry:
        from .operational import note_unruled
        note_unruled(state,issue,record,declares)
    if spent:
        from .dispatch import exhausted_stages
        if not exhausted_stages(state,record,issue,[spent]):
            # The stop was a stage with no turn left, and by the count as it is made now the stage has one: the turns
            # lost to a fault of the process are not counted. The Task goes on from where it stood; no ruling is needed.
            from .owner_stop import resume
            resume(state,issue,record,grant=0)
            record.pop("slotResumed",None)
            record.update(slotWait=now)
            return what+f": its {spent} stage has a turn again by the count that leaves out turns lost to a process fault, and no Governor turn is spent on it"
    if step:
        # The refusal was of a step the process runs itself (the project's start, the publication or the completion
        # check): the answer to a changed kit or Task is to run that step again, which no ruling can do. The stop and the old refusal are gone and the Task waits for its start; only
        # a refusal that stands for the bound again stops it, under its new log. No Governor turn is spent.
        from .owner_stop import resume
        resume(state,issue,record,grant=0)
        record.pop("slotResumed",None)
        record.update(slotWait=now,publicationError=None)
        return what+": its refused "+("project start" if step=="start" else step)+" is run again, and no Governor turn is spent on it"
    base=own.get("asked") or (f"{own['pr']}-{own['head']}" if entry else own["receipt"])
    again=dict({key:value for key,value in own.items() if key not in ("defect","examined","reason")},
               asked=hashlib.sha256(canonical([base,seen["kit"],seen["mark"]])).hexdigest(),reason=own.get("stopped") or own["reason"])
    record["ownerDecision"]=entry_stop(state,issue,record,again,now) if entry else task_stop(state,issue,record,again,now)
    return what


def kept_gate(task):
    """Whether the Task is parked on a delivery hold the Governor itself kept (owner_stop.describe)."""
    own=task.get("ownerDecision") or {}
    return bool(own.get("gate") and own.get("process") and not own.get("governor")
                and (task.get("gateDecision") or {}).get("held") and not (task.get("gateDecision") or {}).get("ownerAnswer"))


def remeasure_kept_gate(state,issue,task,now):
    """Lift a delivery hold the Governor kept once the kit release or the Task's state differs from what it ruled on:
    the completion check measures the gates again, and a gate that still fails gets its own case. A hold an earlier
    release wrote recorded nothing and is measured again once. No stage gains a turn. Returns what changed, or None."""
    own=task["ownerDecision"]
    seen=examined(state,issue)
    if own.get("examined")==seen:
        return None
    before=own.get("examined") or {}
    what="the kit release changed" if before.get("kit")!=seen["kit"] else "the Task's state changed"
    from .owner_stop import resume
    task["ownerDecision"]=dict(own,resume="verify-task-completion")
    resume(state,issue,task,grant=0)
    task.pop("gateDecision")
    task.pop("gateFindings",None)
    task.pop("slotResumed",None)
    task.update(slotWait=now)
    return what+": the delivery hold the Governor kept is lifted and its gates are measured again"


def idle_stop(task):
    """Whether the Task's park is the stop of a lead that was told its step and left it undone."""
    own=task.get("ownerDecision") or {}
    stopped=str(own.get("stopped") or "")
    return IDLE in stopped and ("idle minutes" in stopped or "two leads in turn" in stopped)


def replaceable(task):
    """Whether a Task parked for its owner on an idle lead is owed a fresh lead first: replacements are not spent."""
    own=task.get("ownerDecision") or {}
    from .seat_yield import IDLE_REPLACEMENTS
    return bool(task.get("stage")=="owner-decision" and not task.get("active") and own.get("ask") and not own.get("governor")
                and not own.get("held") and idle_stop(task) and own.get("stage")
                and (task.get("idleReplacements") or {}).get(own["stage"],0)<IDLE_REPLACEMENTS)


def replace_lead(state,issue,task,now):
    """Seat a fresh lead on a Task parked on an idle lead, with the step as it stands: the owner's question is withdrawn
    with the park, and no turn of the Governor or the owner is spent."""
    if not replaceable(task):
        return False
    from .owner_stop import resume
    stage=task["ownerDecision"]["stage"]
    task["idleReplacements"]={**(task.get("idleReplacements") or {}),stage:(task.get("idleReplacements") or {}).get(stage,0)+1}
    resume(state,issue,task,grant=0)
    print(f"Task #{issue}: the park on an idle lead is undone; a fresh lead replaces it ({task['idleReplacements'][stage]} of 2 at {stage})",
          file=sys.stderr,flush=True)
    return True


def gate_ruling_owed(task):
    """Whether a Task parked for its owner on a held delivery gate is owed the Governor's ruling: the Governor was closed
    out of the stop by a release that gave a ruling on a held gate no turns of its own."""
    own=task.get("ownerDecision") or {}
    gate=task.get("gateDecision") or {}
    from .adjudication import GATE_HELD
    stuck=(gate.get("held") and not gate.get("ownerAnswer") and not str(gate["held"]).startswith(GATE_HELD[2])) or idle_stop(task)
    return bool(task.get("stage")=="owner-decision" and not task.get("active") and own.get("ask") and own.get("governorSpent")
                and not own.get("governor") and not own.get("held") and own.get("asked") and stuck
                and not replaceable(task) and not closed_case(task,f"stop/task/{own['asked']}/"))


def owe_gate_ruling(state,issue,task,now):
    """Withdraw the owner's question of such a park: its Alert goes stale and the Governor rules."""
    if not gate_ruling_owed(task):
        return False
    own=task["ownerDecision"]
    state.get("reviewAssignments",{}).pop(own.get("receipt"),None)
    # Its receipt is new, so the Alert that asked the owner about the old one is stale.
    task["ownerDecision"]={key:value for key,value in task_stop(state,issue,task,own,now).items() if key!="noticed"}
    task["ownerDecision"]["receipt"]=hashlib.sha256(canonical([own["receipt"],"governor-owed"])).hexdigest()
    return True


def asks_owner(own):
    """Whether this park would ask its owner to resume it: no answer was given and nothing else carries it."""
    return bool(own) and not any(own.get(key) for key in ("governor","held","waitsOn","waitsOnTasks","waitsOnFiling","gate"))


def task_stop(state,issue,task,own,now):
    """The stop of a registered Task that the Governor decides, from the stop that would have asked its owner."""
    asked=own.get("asked") or own["receipt"]
    count=len(rows(task))
    receipt=hashlib.sha256(canonical([state["project"],issue,"governor-stop",asked,count])).hexdigest()
    # `refused` names the step the process itself was refused at: a stop made again from this one keeps it, so that a
    # re-examination runs that step again instead of putting the old refusal to the Governor.
    kept={key:own[key] for key in ("stage","resume","correction","head","scopeHandoff","refused","repeatedGate") if key in own}
    if "scopeHandoff" in own:
        # The scope a refused developer handoff asked for stays with its stop until it is decided.
        kept["scope"]=list(own.get("scope") or [])
    ruled=unmoved(state,issue,task,f"stop/task/{asked}/") or closed_case(task,f"stop/task/{asked}/")
    if not ruled:
        ruled=same_stop(task,own)
        if ruled and reasked_once(task,dict(own,repeatedGate=ruled["repeatedGate"])):
            # More turns were already tried on this head and the plan can still be returned for it: the Governor is asked once more,
            # with the choices that remain, before the stop rests as the process's defect.
            ruled=None
            kept["boundAsked"]=True
    over=spent(task,f"stop/task/{asked}/") or bool(ruled)
    told={} if over or not own.get("noticed") else dict(noticed=True)
    return held(dict(kept,receipt=receipt,asked=asked,stopped=own.get("stopped") or own["reason"],at=now,ask=False,governor=STOP,
                     **told,**stop_reason(own.get("stopped") or own["reason"],over,count,ruled,issue)),state,issue)


def same_stop(record,own):
    """The earlier ruling of more turns on this very stop (the same Task, head and gates named) under the kit release that runs, or
    None: another release is examined again like any held defect. The turns ran and the review
    found the same again on the unchanged head: another ruling of more turns would send the developer for nothing, so the stop is the
    process's defect, held for repair where the under-work report names it a process fix."""
    gate=own.get("repeatedGate")
    done=[row for row in rows(record) if gate and row.get("repeatedGate")==gate and row.get("choice")==RESUME_TURNS
          and row.get("kit")==kit_release()]
    return done[-1] if done else None


def reasked_once(record,own):
    """Whether the bound on a repeated stop is first put to the Governor: the plan can be returned for this head and no case was
    decided for this stop on the bound yet: an outage or an answer the process refused is no decision and leaves it to be asked again
    (under the outage and refused-answer bounds those rows already have)."""
    gate=own.get("repeatedGate")
    return bool(returnable_plan(record,own,False) and own.get("correction")
                and not any(row.get("boundAsked") and row.get("choice") and row.get("repeatedGate")==gate for row in rows(record)))


def ran(state,issue):
    """How many turns of the issue's own work have settled: what tells one state of a stop from the next. A turn
    that is a turn nowhere (dispatch.uncounted: never started, or ended by the process with a yielded seat) is none
    here either."""
    from .dispatch import uncounted
    return sum(1 for row in state.get("actions",{}).values()
               if row.get("issue")==issue and row.get("stage") in STAGES and row.get("status")=="settled" and not uncounted(row))


def unmoved(state,issue,record,stop):
    """The ruling on this stop that gave it a way on after which no turn ran, or None. The same state gets no
    second case: a ruling the process did not carry out is the process's defect, not a new question."""
    done=[row for row in rows(record) if str(row.get("case","")).startswith(stop) and row.get("choice") in (RESUME_TURNS,DISMISS)]
    return done[-1] if done and done[-1].get("ran")==ran(state,issue) else None


NO_TURNS="the Governor's own turns for this Task are used up"


def closed_case(record,stop):
    """The last case on this stop when it ends the matter for the Governor, or None: it held the stop for process
    repair, or it has no turn left to rule with. Asking again in the same state would only repeat that."""
    done=[row for row in rows(record) if str(row.get("case","")).startswith(stop)]
    if done and done[-1].get("credited"):
        # It had no turn left to rule with, and the turns the process lost were credited since: it rules now.
        return None
    if (done and done[-1].get("reason")==NO_TURNS and not done[-1].get("allowance")
            and ((record.get("gateDecision") or {}).get("held") or idle_stop(record))):
        # A held delivery gate, or a lead's undone step, was ruled on by a release that gave its ruling no turns of its
        # own: it is ruled on again.
        return None
    if done and done[-1].get("choice")==HOLD and (record.get("gateDecision") or {}).get("held") and done[-1].get("kit")!=kit_release():
        # A held delivery gate the Governor held for process repair is ruled on again under another kit release.
        return None
    return done[-1] if done and (done[-1].get("choice")==HOLD or done[-1].get("closed")) else None


def held(found,state,issue):
    """A stop that became a defect hold records what it was judged on."""
    return dict(found,examined=examined(state,issue)) if found.get("defect") else found


def stop_reason(stopped,defect,count,ruled=None,issue=None):
    if ruled and ruled.get("choice")==HOLD and ruled.get("refusal"):
        # Held after the settlement refusal of a turn: the words are said where the owner reads the wait.
        if ruled.get("ruledBy")=="process":
            return dict(reason=f"Task #{issue} held for process repair: its {ruled.get('refusalStage')} turn was refused twice with the same words: {ruled['refusal']}",defect=True)
        return dict(reason=f"{stopped}, and the Governor held it for process repair: its {ruled.get('refusalStage')} turn was refused: {ruled['refusal']}",defect=True)
    if ruled and ruled.get("choice")==HOLD:
        return dict(reason=f"{stopped}, and the Governor held it for process repair",defect=True)
    if ruled and ruled.get("repeatedGate") and ruled.get("choice")==RESUME_TURNS:
        return dict(reason=f"{stopped}, and the Governor had ruled {ruled['choice']} for this same finding on the same head: the "
                           "turns ran and the review found it again, so another ruling would send the developer for nothing",defect=True)
    if ruled and not ruled.get("choice"):
        return dict(reason=f"{stopped}, and {ruled['reason'] if ruled.get('closed') else NO_TURNS}",defect=True)
    if ruled:
        return dict(reason=f"{stopped}, and the Governor's ruling {ruled['choice']} produced no turn",defect=True)
    if defect:
        return dict(reason=f"{stopped}, and {count} Governor cases did not move it",defect=True)
    return dict(reason=f"{stopped}, and the Governor decides how it goes on")


def entry_stop(state,issue,entry,own,now):
    """The same for an existing pull request. A new `at` makes an Alert that asked about the park stale."""
    kept={key:own[key] for key in ("pr","head","stage","rejection","asked") if key in own}
    stopped=own.get("stopped") or own["reason"]
    ruled=unmoved(state,issue,entry,entry_prefix(own)) or closed_case(entry,entry_prefix(own))
    over=spent(entry,entry_prefix(own)) or bool(ruled)
    told={} if over else {key:own[key] for key in ("noticed","quiet") if key in own}
    return held(dict(kept,stopped=stopped,at=now,governor=STOP,**told,**stop_reason(stopped,over,len(rows(entry)),ruled,issue)),state,issue)


def review_loop(state,issue,task):
    """The delivery review that returned Not Ready on the published head for a criterion it could not verify, after
    which QA checked the unchanged head again and approved it. Another review of that head would say the same."""
    published=task.get("publication") or {}
    reviews=state.get("stages",{}).get(f"{issue}/delivery-review",[])
    last=state["actions"][reviews[-1]] if reviews else {}
    if (task.get("stage")!="complete" or task.get("active") or not published.get("head") or last.get("status")!="settled"
            or last.get("disposition")!="revision-required" or last.get("head")!=published["head"] or not last.get("assessment")):
        return None
    again=any(row.get("cause")=="recheck/"+last["id"] and row.get("status")=="settled" and row.get("disposition")=="approved"
              and row.get("inputHead")==published["head"]
              for row in (state["actions"][key] for key in state.get("stages",{}).get(f"{issue}/qa",[])))
    return last if again else None


def review_words(cfg,review,*,read=None):
    """(what the review found, the correction packet for development) from its recorded assessment."""
    from .plans import read_plan
    found=json.loads((read or read_plan)(Path(cfg["witness"]).with_suffix(".review-evidence"),review["assessment"]))
    open_=[row for row in found.get("criteria",[]) if row.get("result")!="passed"]
    said=" ".join(str(line) for line in found.get("findings",[])) or " ".join(str(row.get("evidence")) for row in open_)
    packet=dict(gate="delivery-review",issue=review["issue"],pr=found.get("pr"),head=review["head"],receipt=review["id"],
                assessment=review["assessment"],criteria=open_,findings=found.get("findings",[]))
    return short(said,1500),save_bytes(Path(cfg["witness"]).with_suffix(".pr-evidence"),canonical(packet))


GATE_IDS=re.compile(r"^\s*([A-Z]{1,3}\d+(?:\s*(?:/|,|&|and)\s*[A-Z]{1,3}\d+)*)")


def review_gates(cfg,review,*,read=None):
    """The identifiers of the gates a review's findings name at their start (G12, G3 / G4), sorted: what the stop is, not how a
    reviewer worded it. A review that names none gives an empty list."""
    from .plans import read_plan
    try:
        found=json.loads((read or read_plan)(Path(cfg["witness"]).with_suffix(".review-evidence"),review["assessment"]))
    except (OSError,ValueError,KeyError,TypeError,Refused):
        return []
    names=set()
    for line in found.get("findings",[]) if isinstance(found,dict) else []:
        match=GATE_IDS.match(line) if isinstance(line,str) else None
        names.update(re.findall(r"[A-Z]{1,3}\d+",match.group(1)) if match else [])
    return sorted(names)


def park_review_loop(state,issue,task,said,correction,now):
    """Stop a finished Task whose delivery review and QA disagree about an unchanged head: the Governor decides."""
    review=review_loop(state,issue,task)
    if not review:
        return
    reason=(f"the delivery review returned Not Ready on head {review['head'][:12]} for evidence it could not verify, and QA "
            f"checked the unchanged head again and approved it. The review found: {said}")
    task["stage"]="owner-decision"
    task["ownerDecision"]=dict(task_stop(state,issue,task,dict(stage="delivery-review",resume="development",receipt=review["id"],
                                                               reason=reason,correction=correction,head=review["head"]),now),noticed=True)
    if task["ownerDecision"].get("defect"):
        task["ownerDecision"].pop("noticed")
    from .review_wait import STOOD_DOWN
    lead=state["actions"].get(state.get("issueTeams",{}).get(str(issue)))
    if lead and lead["epoch"]==state["epoch"] and (lead["status"]!="settled" or lead.get("disposition")==STOOD_DOWN):
        # A lead stood down for the review is released like any other: the ruling that resumes the Task recalls a team.
        lead.update(status="settled",disposition="owner-decision")


def notice_lines(own):
    if own.get("defect"):
        return [f"Product owner: no answer is needed. Work here stopped: {own['reason']}. That is a defect in the "
                "process: the work is held without a team until the process is repaired."]
    return [f"Product owner: no answer is needed. Work here stopped: {own['reason']}. The process carries the ruling "
            "out and the team slot went to other work meanwhile."]


def worker_words(cfg,action):
    """What the worker wrote when it stopped, read as plain text."""
    from .worker_receipts import action_area
    for name in WORDS:
        try:
            text=(action_area(cfg,action)/"outbox"/name).read_bytes()[:6000].decode("utf-8","replace").strip()
        except (OSError,Refused):
            continue
        if text:
            return text
    return None


def history(cfg,state,issue,*,words=worker_words,load=None):
    """Every settled turn of the issue in order, with its verdict, heads, finding and the worker's own words."""
    from .worker_receipts import load_review
    load=load or (lambda action:load_review(cfg,action))
    found=[]
    for stage in STAGES:
        for key in state.get("stages",{}).get(f"{issue}/{stage}",[]):
            action=state["actions"][key]
            if action.get("status")!="settled":
                continue
            row=dict(stage=stage,turn=action.get("ordinal"),verdict=action.get("disposition"),settledAt=action.get("settledAt",0),
                     **{name:action[name] for name in ("inputHead","head") if action.get(name)})
            if isinstance(action.get("cause"),str):
                row["cause"]=action["cause"].split("/")[0]
            if action.get("finding"):
                try:
                    row["finding"]=load(action)
                except (OSError,ValueError,KeyError):
                    row["finding"]="the recorded finding could not be read"
            said=words(cfg,key) if action.get("disposition") in ("referred-to-owner","exhausted") else None
            if said:
                row["workerWrote"]=said
            found.append(row)
    return sorted(found,key=lambda row:(row["settledAt"],row["stage"],row["turn"] or 0))


def referred_thread(cfg,state,issue,entry,*,words=worker_words,load=None):
    """(the referring turn, the one review comment it referred, its number in that turn's packet), or None."""
    from .plans import read_plan
    rows_=state.get("stages",{}).get(f"{issue}/development",[])
    last=state["actions"][rows_[-1]] if rows_ else {}
    if (last.get("disposition")!="referred-to-owner" or not last.get("threadRejection")
            or (last.get("repairPr"),last.get("inputHead"))!=(entry.get("pr"),entry.get("head"))):
        return None
    text=words(cfg,last["id"]) or ""
    try:
        said=json.loads(text)
    except ValueError:
        said=None
    if not isinstance(said,dict):
        said=dict(reason=text)
    try:
        packet=json.loads((load or (lambda digest:read_plan(Path(cfg["witness"]).with_suffix(".pr-evidence"),digest)))(last["threadRejection"]))
    except (OSError,ValueError,TypeError,Refused):
        return None
    threads=packet.get("threads") if isinstance(packet,dict) else None
    # The developer names the comment by its number; a turn that was sent one comment can only mean that one.
    number=said.get("thread") if type(said.get("thread")) is int else 1 if isinstance(threads,list) and len(threads)==1 else None
    if number is None or not isinstance(threads,list) or not 1<=number<=len(threads) or not threads[number-1].get("thread"):
        return None
    return last,threads[number-1],said


def last_referral(state,issue,entry):
    history_=state.get("stages",{}).get(f"{issue}/development",[])
    last=state["actions"][history_[-1]] if history_ else {}
    return last if last.get("disposition")=="referred-to-owner" and last.get("inputHead")==entry.get("head") else None


def plan_stop(record,own):
    """Whether this stop is a plan the review did not approve within its turns: a candidate plan stands and none is approved."""
    return bool(record.get("candidatePlan") and not record.get("approvedPlan")
                and (own.get("resume") or own.get("stage"))=="plan")


def approve_plan(state,issue,task,own,row,now):
    """Carry out the Governor's approval of a stopped plan: the candidate becomes the approved plan, named changes are
    recorded as an amendment of it, and the Task goes on to development in the slot queue."""
    from .owner_stop import resume
    resume(state,issue,task,grant=0)
    candidate=task["candidatePlan"]
    task.update(approvedPlan=candidate,stage="development",active=None)
    task.pop("slotResumed",None)
    if row["choice"]==APPROVE_CHANGES:
        task.setdefault("planAmendments",[]).append(dict(case=row["case"],criterion=row["criterion"],choice=row["choice"],
                                                         statement=row["statement"],plan=candidate,at=now))
    task.update(slotWait=now,governorBinding=dict(issue=issue,stage="plan",receipt=own["asked"],case=row["case"],
                criterion=row["criterion"],statement=row["statement"],at=now,kind=STOP))


def returnable_plan(record,own,entry):
    """Whether this stop is a delivery review the process ran to its limit on a Task whose approved plan was not yet returned for
    its published head: the Governor may then return the plan to its architect."""
    gate=own.get("repeatedGate") or {}
    return bool(not entry and gate and record.get("approvedPlan") and own.get("stage")=="delivery-review"
                and (record.get("planOperation") or {}).get("head")!=gate.get("head"))


def case(cfg,state,issue,record,own,*,entry=False,words=worker_words,load=None,thread=referred_thread):
    """The Governor case for one stop, assembled from the journal."""
    told=history(cfg,state,issue,words=words,load=load)
    criteria=list(record.get("criteria") or next((state["actions"][key]["criteria"] for key in
                  reversed(state.get("stages",{}).get(f"{issue}/development",[])) if state["actions"][key].get("criteria")),[])
                  or [f"Deliver the written criteria of Task #{issue}."])
    subject=f"pull request #{own['pr']} of Task #{issue}" if entry else f"Task #{issue}"
    facts=dict(question=QUESTION%(subject,own["stopped"]),writtenCriteria=criteria,stop=dict(stage=own["stage"],reason=own["stopped"]),
               turns=told,priorRulings=[{key:row[key] for key in ("case","choice","statement","reason") if key in row}
                                        for row in rows(record)])
    options=[RESUME_TURNS,PRODUCT,HOLD]
    if plan_stop(record,own) and not entry:
        # A plan the review rejected until its turns ran out: the Governor can approve it, as written or with the changes
        # it names (they amend the approved plan and every later turn is told them). Holding it is no choice here.
        options=[APPROVE_PLAN,APPROVE_CHANGES,RESUME_TURNS,PRODUCT]
        facts["question"]+=(" "+APPROVE_PLAN+": the candidate plan meets the written criteria as it stands; it is approved and the "
                            "Task goes on to development; closure states why. "+APPROVE_CHANGES+": the plan meets them once "
                            "the changes in closure are made; it is approved with those changes, which amend it and which the "
                            "developer is told. Name each change precisely.")
    if returnable_plan(record,own,entry):
        # A delivery review run to its limit that says the same Not Ready: if what it faults is an operation the approved plan
        # prescribed, no change within the Task's scope can pass it, and only the plan's architect can correct it.
        options.insert(1,RETURN_PLAN)
        facts["question"]+=(" "+RETURN_PLAN+": the finding faults an operation the approved plan prescribes, which cannot pass as "
                            "written whatever the code is; the plan goes back to its architect with the review's finding to correct "
                            "that operation (its criteria and files stay as they are), then its review and the verdicts on the "
                            "published head are made again with no developer turn. Offered once for a head. Choose "
                            +RESUME_TURNS+" when the finding is a defect of the code.")
    if own.get("boundAsked") and RESUME_TURNS in options:
        options.remove(RESUME_TURNS)
        facts["question"]+=(f" {RESUME_TURNS} was already tried on this head: the developer's turns ran and the delivery review found the "
                            f"same gates again with no change. The choices that remain are {RETURN_PLAN}, a product Question, or hold.")
    from . import held_gate
    gate=None if entry else held_gate.facts(cfg,record)
    if gate:
        # The stop is a delivery gate the process holds: the Governor reads what the gate measured and why it failed.
        facts["heldGate"]=gate
        facts["question"]+=held_gate.QUESTION
    referred=thread(cfg,state,issue,record) if entry else None
    if referred:
        options.insert(1,DISMISS)
        facts["referredComment"]=dict(path=referred[1].get("path"),line=referred[1].get("line"),
                                      comment=short(referred[1].get("body") or referred[2].get("comment"),3000),
                                      developerReason=short(referred[2].get("reason"),3000))
    if own.get("scope") and not entry:
        # The stop is a successor plan that needs files beyond its scope decision: the Governor can grant them.
        options.insert(0,GRANT_SCOPE)
        facts["scopeRequest"]=dict(files=own["scope"])
        asked=own.get("scopeHandoff")
        if asked:
            # A developer's correction needed them and its lead left the decision unmade: the developer's own words.
            facts["scopeRequest"].update(finding=asked.get("finding") or "",reason=asked.get("reason") or "")
            facts["question"]+=(" "+GRANT_SCOPE+": the written criteria cannot be met without the files in scopeRequest; "
                                "they are added to the plan scope, the Task returns to its plan for a successor with the "
                                "same criteria and development follows; closure states why the criteria need them. "
                                +RESUME_TURNS+": the criteria are met without those files; development goes on within "
                                "the approved plan and closure says what the developer leaves out.")
        else:
            facts["question"]+=(" "+GRANT_SCOPE+": the written criteria cannot be met without the files in scopeRequest; they "
                                "are added to the plan scope decision and the Task resumes; closure states why the criteria "
                                "need them.")
    if entry:
        from . import referral
        asked=referral.scope_referral(cfg,state,issue,record)
        if asked:
            # A referral that names files outside the repair scope is a scope decision: no turn can correct it there.
            options=[GRANT_SCOPE,DISMISS,PRODUCT,HOLD]
            facts["scopeRequest"]=dict(files=asked["files"],finding=asked["finding"],reason=asked["reason"])
            facts["question"]+=referral.question(asked)
    from .referral import product_referral
    wanted=product_referral(cfg,state,issue)
    if wanted and PRODUCT in options:
        # The developer named a decision the written criteria do not make: the Governor reads it in its words.
        facts["referredQuestion"]=dict(question=wanted["question"],developerReason=wanted["reason"])
        facts["question"]+=(" The last development turn referred a product decision, in referredQuestion. "+PRODUCT+
                            " when the written criteria do not make that decision; otherwise rule on what the criteria say.")
    if entry:
        # The comments read on the stopped head, as every other reader takes them: none of another head's.
        from .review_threads import recorded
        facts["pullRequest"]=dict(number=own["pr"],head=own["head"],
                                  openComments=[{key:row.get(key) for key in ("path","line","author")}
                                                for row in recorded(state,own["pr"],own["head"])])
    text=json.dumps(facts,sort_keys=True,ensure_ascii=False)
    asked=own.get("asked") or f"{own['pr']}-{own['head']}"
    return dict(project=cfg["project"],issue=issue,action=f"stop/{'pr' if entry else 'task'}/{asked}/{len(rows(record))}",
                risk="medium",category="implementation",options=options,
                nextActors=["developer","reviewer","architect","product-owner"],criteria=criteria,evidence=text,
                measurement=hashlib.sha256(text.encode()).hexdigest())


def ruling_row(packet,result,now):
    row=dict(stage=STOP,case=packet["action"],at=now)
    from .convergence import unperformable
    if (result.get("route")=="implement" and result.get("choice") in packet["options"] and result["choice"]!=HOLD
            and (steps:=unperformable(result.get("closure")))):
        row.update(choice=HOLD,reason="the ruling rests on "+", ".join(steps)+", a step no role performs: a gap in the process")
    elif result.get("route")=="implement" and result.get("choice") in packet["options"] and result["choice"]!=HOLD:
        row.update(choice=result["choice"],criterion=result["criterion"],statement=" ".join(result["closure"].split()))
    elif result.get("route")=="implement":
        row.update(choice=HOLD,reason=" ".join(str(result.get("closure") or "the Governor held it").split()))
    else:
        row["reason"]=result.get("reason") or "the Governor returned no ruling"
        if result.get("allowance"):
            # The ruling on a held delivery gate had its own turns and they are spent: nothing else decides it.
            row["allowance"]=True
        if result.get("reason")==OUTAGE:
            # The provider did not answer: that is no case, and the stop is asked again when it does.
            row["outage"]=True
        # The provider answered and the process refused the answer: asked once more, then closed.
        from .refused_answer import mark
        mark(row,result)
    return row


def question_row(cfg,state,issue,parent,row,stopped):
    """Queue the Governor's product Question for filing and return its identity."""
    from .product_questions import ruled_question
    question,options=ruled_question(short(row["statement"],3000))
    report=dict(parent=parent,title=short(f"Task #{issue}: {question}",200),
                body=(f"### Question\n{question}\n\n### Why it matters\nWork on Task #{issue} stopped: "
                      f"{short(stopped,1500)}. Going on needs this decision.\n\n### Options\n{options}"))
    digest=save_bytes(Path(cfg["witness"]).with_suffix(".incidental-evidence"),canonical(report))
    identity=hashlib.sha256(canonical([issue,digest])).hexdigest()
    state.setdefault("productQuestions",{}).setdefault(identity,dict(issue=issue,source=SOURCE+row["case"],status="pending",digest=digest))
    return identity


def hold_forward(cfg,state,issue,row,packet,now):
    """A Governor's "this is a process defect" is no end for the Task. What it says needs repair is filed once as backlog
    debt (the kit's incidental filing), and the stop takes the forward route: the ordinary more-turns ruling, which for a
    held delivery gate measures the gates again from the start. The hold is never recorded as a ruling, so it neither
    parks the Task nor gives the Governor a free turn again."""
    said=" ".join(str(row.get("reason") or "the Governor held it").split())
    observed=(f"The Governor ruled on the stop of Task #{issue} ({short(' '.join(str(packet.get('evidence') or '').split()),400)}) "
              f"that something in the process must be repaired: {said}")[:8000]
    report=dict(title=short(f"Process defect the Governor named on Task #{issue}: {said}",200),observed=observed,
                outcome="Repair the process so that this stop no longer arises, and say how it was verified.")
    digest=save_bytes(Path(cfg["witness"]).with_suffix(".incidental-evidence"),canonical(report))
    identity=hashlib.sha256(canonical([issue,digest])).hexdigest()
    state.setdefault("incidentalFindings",{}).setdefault(identity,dict(issue=issue,source=SOURCE+row["case"],status="awaiting-architect",digest=digest))
    criteria=[text for text in (packet.get("criteria") or []) if isinstance(text,str) and text.strip()]
    return dict(stage=STOP,case=row["case"],at=row["at"],choice=RESUME_TURNS,criterion=criteria[0] if criteria else "Deliver the written criteria of the Task.",
                statement=short("Carry the work on within the approved plan and the written criteria. The Governor named a defect in "
                                f"the process here, which is filed as backlog debt and is no reason to stop: {said}",1500),
                heldAsDefect=said,debt=identity)


def return_plan(cfg,state,issue,task,own,row,now):
    """Carry out the Governor's return of the approved plan to its architect to correct an operation of it: the plan is
    withdrawn, the review's finding goes to the architect in the draft brief, and the Task's criteria, files, start and
    published head stay as they are. The corrected plan is reviewed like any plan and the held verdicts are measured again."""
    from .owner_stop import resume
    from .plans import extract_scope,read_plan
    gate=own["repeatedGate"]
    named=hashlib.sha256(canonical(gate.get("gates") or [])).hexdigest()
    packet=json.loads(read_plan(Path(cfg["witness"]).with_suffix(".pr-evidence"),own["correction"]))
    findings=[line for line in packet.get("findings") or [] if isinstance(line,str)]
    plan=task["approvedPlan"]
    try:
        files=extract_scope(read_plan(Path(cfg["witness"]).with_suffix(".plans"),plan).decode("utf-8"),task.get("criteria") or [])
    except (OSError,ValueError,Refused):
        files=None
    brief=dict(gate="delivery-review",issue=issue,pr=packet.get("pr"),head=gate["head"],receipt=own["receipt"],findings=findings,
               statement=row["statement"],plan=plan)
    answer=save_bytes(Path(cfg["witness"]).with_suffix(".pr-evidence"),canonical(brief))
    resume(state,issue,task,grant=1)
    approval=(state.get("stages",{}).get(f"{issue}/plan") or [None])[-1]
    if approval:
        # The review that approved this plan no longer closes the plan stage: the corrected plan is reviewed like any other.
        task["ownerReopened"]=[*task.get("ownerReopened",[]),approval]
    task.update(stage="plan",active=None,correction=None,
                planReturn=dict(kind="operation",answer=answer,
                                receipt=hashlib.sha256(canonical([issue,"plan-operation",gate["head"],named])).hexdigest()),
                planOperation=dict(head=gate["head"],digest=named,plan=plan,files=files,case=row["case"],at=now))
    task.pop("slotResumed",None)
    for name in ("approvedPlan","reviewPermit","reviewStop","adjudicatedCandidate","reviewRoute"):
        task.pop(name,None)


def apply_task(cfg,store,epoch,issue,packet,result,now,*,parent=None):
    """Carry one ruling out for a registered Task, once, while its case is still the open one."""
    from .owner_stop import resume
    for _ in range(8):
        tip,state=store.read()
        check_epoch(state,epoch)
        task=state.get("tasks",{}).get(str(issue)) or {}
        own=task.get("ownerDecision") or {}
        if (task.get("stage")!="owner-decision" or own.get("governor")!=STOP or own.get("defect") or own.get("productQuestion")
                or packet["action"]!=f"stop/task/{own['asked']}/{len(rows(task))}"):
            return None
        row=dict(ruling_row(packet,result,now),ran=ran(state,issue),kit=kit_release())
        if own.get("repeatedGate"):
            # What the ruling was given for: the same finding on the same head ruled again is no new stop.
            row["repeatedGate"]=own["repeatedGate"]
        if own.get("boundAsked"):
            row["boundAsked"]=True
        from .repeated_refusal import latest
        refused=latest(state,issue,task)
        if row.get("choice")==HOLD and refused:
            # A hold after a settlement refusal is the process's defect and is kept: more turns would be refused again.
            row.update(refusalTurn=result.get("refusalTurn") or refused["id"],refusalStage=refused["stage"],refusal=refused["lastRefusal"],
                       ruledBy="process" if result.get("ruledBy")=="process" else "governor")
        elif row.get("choice")==HOLD:
            row=dict(hold_forward(cfg,state,issue,row,packet,now),ran=row["ran"],kit=row["kit"],
                     **{key:row[key] for key in ("repeatedGate","boundAsked") if row.get(key)})
        if row.get("choice")==PRODUCT and parent is None:
            row=dict(stage=STOP,case=packet["action"],at=now,reason="the Task's parent could not be read to file the product Question")
        if own.get("scope") and row.get("choice"):
            # These files had their scope decision: the same ones asked again get no second case.
            row.update(scopeCase=own.get("asked") or "task",scopeFiles=sorted(own["scope"]))
        task.setdefault("governorRulings",[]).append(row)
        if row.get("choice") and gate_name(packet):
            task["allowanceRuled"]=[*task.get("allowanceRuled",[]),gate_name(packet)]
        if row.get("choice")==GRANT_SCOPE:
            from .scope_amendment import grant_handoff,widen_successor
            task.update(stage=own.get("resume","plan"))
            try:
                if own.get("scopeHandoff"):
                    # The decision its lead left unmade: recorded as the lead's own command would have recorded it.
                    grant_handoff(cfg,state,issue,own,row["statement"],f"Governor ruling {row['case']}",now,governor=row["case"])
                    own["resume"]="plan"
                else:
                    widen_successor(state,issue,own["scope"],row["statement"],f"Governor ruling {row['case']}",now,governor=row["case"])
            except (Refused,OSError,RuntimeError,ValueError,KeyError) as error:
                # The files cannot be added to the plan: the ruling is the ordinary one, more turns within the approved scope,
                # and those files are declined so the same referral is let through instead of put to a lead again.
                row=dict(stage=STOP,case=packet["action"],at=now,choice=RESUME_TURNS,criterion=row["criterion"],
                         statement=row["statement"]+f" (The files could not be added to the plan scope: {str(error)[:200]}. "
                                                     "Complete the work within the approved scope.)",scopeFallback=str(error)[:300])
                task["governorRulings"][-1]=row
                task["scopeDeclined"]=sorted({*task.get("scopeDeclined",[]),*own.get("scope",[])})
            task.update(stage="owner-decision")
        if own.get("scopeHandoff") and row.get("choice")==RESUME_TURNS:
            # Decided without the files: a referral that names them again is let through, not sent to a lead again.
            task["scopeDeclined"]=sorted({*task.get("scopeDeclined",[]),*own["scope"]})
        if row.get("choice") in (APPROVE_PLAN,APPROVE_CHANGES):
            if plan_stop(task,own):
                approve_plan(state,issue,task,own,row,now)
            else:
                # No candidate plan stands to approve: the ruling is the ordinary one, more turns with its statement.
                row.update(choice=RESUME_TURNS,fallbackFrom=row["choice"])
        if row.get("choice")==RETURN_PLAN and not (returnable_plan(task,own,False) and own.get("correction")):
            # Nothing to return: the ruling is the ordinary one, more turns with its statement.
            row.update(choice=RESUME_TURNS,fallbackFrom=RETURN_PLAN)
        if row.get("choice")==RETURN_PLAN:
            return_plan(cfg,state,issue,task,own,row,now)
        elif row.get("choice") in (APPROVE_PLAN,APPROVE_CHANGES):
            pass
        elif row.get("choice") in (RESUME_TURNS,GRANT_SCOPE):
            stage=own.get("resume",own["stage"])
            process_step=refused_step(own) in ("verify-task-completion","publish-task-pr")
            # A held delivery gate is sent back for one correction: one turn in each stage it needs, not the loop's grant.
            resume(state,issue,task,grant=1 if (task.get("gateDecision") or {}).get("held") else GRANT)
            if (task.get("gateDecision") or {}).get("held"):
                # The stop was a held delivery gate: the gates are measured again from the start, with a fresh count
                # of findings as the stages have fresh turns.
                task.pop("gateDecision")
                task.pop("gateFindings",None)
                # The ruling is another attempt for the head: the process goes forward on it once more.
                task.pop("gateForward",None)
            # A ruling is no owner's answer: the Task joins the slot queue in the order of its wait.
            task.pop("slotResumed",None)
            # The step the stop named is the process's own: no lead is called for it and no seat is held for it.
            if process_step:
                task.pop("slotWait",None)
                task["processStep"]=dict(step=refused_step(own),head=(task.get("publication") or {}).get("head"),at=now)
            task.update(**({} if process_step else dict(slotWait=now)),governorBinding=dict(issue=issue,stage=stage,receipt=own["asked"],case=row["case"],
                        criterion=row["criterion"],statement=row["statement"],at=now,kind=STOP))
            if own.get("correction"):
                # The stop was a delivery review's finding: it goes to development as the correction of that head.
                task.update(correction=own["correction"],gateCorrection=dict(head=own["head"],digest=own["correction"]))
        elif row.get("choice")==PRODUCT:
            own.update(productQuestion=question_row(cfg,state,issue,parent,row,own["stopped"]),
                       reason="the Governor raised a product Question that is being filed")
        else:
            task["ownerDecision"]=task_stop(state,issue,task,own,now)
        try:
            store.append(tip,state)
            return row
        except Conflict:
            continue
    raise Conflict("Governor ruling needs journal reconciliation")


def release_entry(state,issue,entry,row,now):
    """Return an existing pull request to delivery with the granted turns, in the slot queue by its wait."""
    from .owner_park import resume_turns
    head=entry["head"]
    referral=last_referral(state,issue,entry)
    resume_turns(state,issue,entry,grant=GRANT)
    entry.update(slotWait=now)
    entry.pop("slotResumed",None)
    if referral:
        # The referral is decided: it no longer closes the head, and its correction is sent again.
        entry["ruledReferral"]=referral["id"]
    if row.get("statement"):
        entry["governorBinding"]=dict(case=row["case"],statement=row["statement"],head=head,at=now)
    entry["row"]=dict(entry.get("row") or {},resumedHead=head,resumedBy=row["case"])


def apply_entry(cfg,store,epoch,issue,packet,result,now,*,debt=None):
    """Carry one ruling out for an existing pull request. `debt` is the filed observation of a dismissed comment."""
    for _ in range(8):
        tip,state=store.read()
        check_epoch(state,epoch)
        entry=state.get("migrationInventory",{}).get(str(issue)) or {}
        own=entry.get("ownerDecision") or {}
        if (own.get("governor")!=STOP or own.get("defect") or own.get("productQuestion") or str(issue) in state.get("tasks",{})
                or (own.get("pr"),own.get("head"))!=(entry.get("pr"),entry.get("head"))
                or packet["action"]!=f"{entry_prefix(own)}{len(rows(entry))}"):
            return None
        row=dict(ruling_row(packet,result,now),ran=ran(state,issue))
        if row.get("choice")==HOLD:
            row=dict(hold_forward(cfg,state,issue,row,packet,now),ran=row["ran"])
        if GRANT_SCOPE in packet["options"]:
            # These files had their scope case: a hold that asks for the same ones is not reopened as one again.
            row["scopeCase"]=own["head"]
            row["scopeFiles"]=sorted((json.loads(packet["evidence"]).get("scopeRequest") or {}).get("files") or [])
        parent=(entry.get("row") or {}).get("parent")
        if row.get("choice")==PRODUCT and type(parent) is not int:
            row=dict(stage=STOP,case=packet["action"],at=now,reason="the Task has no recorded parent to file the product Question under")
        if row.get("choice")==DISMISS and debt is None:
            row=dict(stage=STOP,case=packet["action"],at=now,reason="the referred comment could not be closed")
        entry.setdefault("governorRulings",[]).append(row)
        if row.get("choice")==DISMISS:
            findings=state.setdefault("incidentalFindings",{})
            digest=save_bytes(Path(cfg["witness"]).with_suffix(".incidental-evidence"),canonical(debt))
            row["debt"]=hashlib.sha256(canonical([issue,digest])).hexdigest()
            findings.setdefault(row["debt"],dict(issue=issue,source=SOURCE+row["case"],status="awaiting-architect",digest=digest))
        if row.get("choice")==GRANT_SCOPE:
            from . import referral
            try:
                row["files"]=list(json.loads(packet["evidence"])["scopeRequest"]["files"])
                referral.grant(entry,row["files"],row["case"],now)
            except (Refused,KeyError,ValueError) as error:
                row=dict(stage=STOP,case=packet["action"],at=now,scopeCase=own["head"],reason=f"the scope could not be granted: {error}")
                entry["governorRulings"][-1]=row
        if row.get("choice") in (RESUME_TURNS,DISMISS,GRANT_SCOPE):
            release_entry(state,issue,entry,row,now)
        elif row.get("choice")==PRODUCT:
            own.update(productQuestion=question_row(cfg,state,issue,parent,row,own["stopped"]),
                       reason="the Governor raised a product Question that is being filed")
        else:
            entry["ownerDecision"]=entry_stop(state,issue,entry,own,now)
        try:
            store.append(tip,state)
            return row
        except Conflict:
            continue
    raise Conflict("Governor ruling needs journal reconciliation")


def debt_report(issue,pr,comment,statement):
    return dict(title=short(f"Review comment on PR #{pr} outside the developer's file scope: {comment.get('comment')}",200),
                observed=(f"A review comment on PR #{pr} of Task #{issue} at {comment.get('path')}:{comment.get('line')} says: "
                          f"{short(comment.get('comment'),3000)} The developer answered: {short(comment.get('developerReason'),3000)}"),
                outcome="Decide this as its own backlog work: "+short(statement,2000))


def close_comment(binding,pr,head,thread,text,fence=lambda:None,*,read=None,body=None):
    """Reply to one review comment with the ruling and resolve it. False when it left this open pull request head.
    A head of None is a comment of a draft train: it is checked against the train's open pull request only."""
    from .security_threads import RESOLVE,TAIL
    from .tracker import query
    read=read or query
    reply=read(["api","graphql","-f","query="+TAIL,"-f","id="+thread])
    node=(reply.get("data") or {}).get("node") or {}
    pull=node.get("pullRequest") or {}
    opened=((node.get("first") or {}).get("nodes") or [{}])[0]
    latest=((node.get("last") or {}).get("nodes") or [{}])[0]
    if (reply.get("errors") or node.get("id")!=thread or pull.get("number")!=pr or pull.get("state")!="OPEN"
            or (head is not None and pull.get("headRefOid")!=head) or not opened.get("fullDatabaseId")):
        return False
    if not node["isResolved"]:
        fence()
        body=body or f"Governor ruling for this pull request at {head[:12]}: {text} The comment is filed as backlog debt."
        if latest.get("body")!=body:
            read(["api","--method","POST",f'repos/{binding["slug"]}/pulls/{pr}/comments/{opened["fullDatabaseId"]}/replies',
                  "-f","body="+body])
        if read(["api","graphql","-f","query="+RESOLVE,"-f","id="+thread]).get("errors"):
            raise Refused("a ruled review comment could not be resolved")
    return True


def question_closed(binding,number,*,read=None):
    from .tracker import query
    return (read or query)(["api",f"repos/{binding['slug']}/issues/{number}"]).get("state")=="closed"


def waits(record,clock):
    """Whether the next case must wait: the Governor returned the last one without a ruling a moment ago."""
    done=rows(record)
    return bool(done) and not done[-1].get("choice") and clock()-done[-1]["at"]<RETRY


def reopen(store,epoch,key,now,entry,declares=None):
    """Journal the re-examination of one defect hold and say it."""
    for _ in range(8):
        tip,state=store.read()
        check_epoch(state,epoch)
        record=state.get("migrationInventory" if entry else "tasks",{}).get(key)
        what=record and reexamine(state,int(key),record,now,entry=entry,declares=declares)
        if not what:
            return False
        try:
            store.append(tip,state)
        except Conflict:
            continue
        print(f"Task #{key} was stopped at its delivery gate: {what}" if what.startswith(GATE_MEASURED) else
              f"{'Existing Task' if entry else 'Task'} #{key} was held as a process defect and is examined again: {what}",
              file=sys.stderr,flush=True)
        return True
    return False


def kind(packet):
    """The kind of decision a stop case asks for when it is a real choice of its own, or None for a plain stop: a
    file scope to grant, a product question a developer raised, a review comment outside the file scope."""
    try:
        facts=json.loads(packet["evidence"])
    except (KeyError,TypeError,ValueError):
        return None
    name=next((name for name,key in (("scope","scopeRequest"),("product","referredQuestion"),("comment","referredComment"))
               if facts.get(key)),None)
    files=(facts.get("scopeRequest") or {}).get("files") if name=="scope" else None
    # One scope decision for each set of files: a set never put to the Governor has its turn, the same set has none.
    return name+":"+hashlib.sha256(canonical(sorted(files))).hexdigest()[:12] if files else name


def grant_kind(store,epoch,issue,name):
    """Give the Governor one turn beyond its spent budget for a kind of decision this Task never had that turn for.
    Recorded on the Task, so it is one turn for each kind and no more. True when the turn was given."""
    for _ in range(8):
        tip,state=store.read()
        check_epoch(state,epoch)
        record=state.get("tasks",{}).get(str(issue)) or state.get("migrationInventory",{}).get(str(issue))
        if not name or not record or name in record.get("kindTurns",[]):
            return False
        from .referral import CASES
        if name.startswith("scope") and len([given for given in record.get("kindTurns",[]) if given.startswith("scope")])>=CASES:
            # Three sets of files had their turn: a fourth scope decision is the owner's.
            return False
        for prefix in ("gate:","idle:"):
            if name.startswith(prefix) and len([given for given in record.get("kindTurns",[]) if given.startswith(prefix)])>=GATE_RULINGS:
                # Three had their ruling: a fourth is the owner's.
                return False
        record["kindTurns"]=[*record.get("kindTurns",[]),name]
        record["ownerTurns"]=dict(record.get("ownerTurns") or {},governor=(record.get("ownerTurns") or {}).get("governor",0)+1)
        try:
            store.append(tip,state)
        except Conflict:
            continue
        print(f"Task #{issue}: the Governor's ruling on {'a held delivery gate of '+name[5:] if name.startswith('gate:') else 'a lead that left its '+name[5:]+' step undone'} has a turn of its own, whatever the turns spent on other stops"
              if name.startswith(("gate:","idle:")) else
              f"Task #{issue}: the Governor's turns are used up and this is its first {name.split(':')[0]} decision"+(" on these files" if ":" in name else "")+": one turn is given for it",
              file=sys.stderr,flush=True)
        return True
    return False


IDLE=" undone"
GATE_RULINGS=3     # rulings on held delivery gates for one Task, one for each pull request head


def gate_name(packet):
    """The allowance a Governor case draws on instead of the Task's general turns, or None for any other case: one turn
    for each head under each kit release for a held delivery gate, one for each stage for a lead that left its step
    undone."""
    try:
        facts=json.loads(packet["evidence"])
        head=(facts.get("heldGate") or {}).get("head")
        stop=facts.get("stop") or {}
    except (KeyError,TypeError,ValueError,AttributeError):
        return None
    if head:
        # A hold the Governor kept for process repair is ruled on again by a repair.
        return f"gate:{str(head)[:12]}:{str(kit_release())[:8]}"
    return f"idle:{stop.get('stage')}" if IDLE in str(stop.get("reason")) and stop.get("stage") else None


def gate_allowed(store,epoch,issue,name):
    """Whether the ruling on this held gate has its turn: given once for each head, at most GATE_RULINGS for a Task. The
    turns the Governor spent on other stops neither bar it nor are spent by it."""
    _,state=store.read()
    check_epoch(state,epoch)
    record=state.get("tasks",{}).get(str(issue)) or state.get("migrationInventory",{}).get(str(issue)) or {}
    if name in record.get("allowanceRuled",[]):
        # Its ruling was made: a stop that comes back to the same kind of case is not ruled on a second time.
        return False
    return name in record.get("kindTurns",[]) or grant_kind(store,epoch,issue,name)


def decide(cfg,store,state,authority,evaluate,target,packet):
    from .governor import decide_case
    run=lambda:decide_case(store,cfg["machine"],state["epoch"],packet,authority,cfg["governorEvidence"],evaluate,target=target)
    from .repeated_refusal import hold as repeated_hold
    # Only a Task is held for this: an existing-PR entry that is held is forwarded as a defect, so it goes to the Governor.
    held_result=repeated_hold(state,packet["issue"],state["tasks"][str(packet["issue"])]) if str(packet["issue"]) in state.get("tasks",{}) else None
    if held_result:
        # The worker was refused for the same words twice: another turn is refused again, so the Task is held as a defect.
        return held_result
    name=gate_name(packet)
    if name and not gate_allowed(store,state["epoch"],packet["issue"],name):
        from .governor_continue import default
        return default(packet,RESUME_TURNS)
    try:
        return run()
    except BudgetExhausted:
        # The spent turns ruled on other questions. A decision of a kind never put to the Governor gets its one turn.
        if grant_kind(store,state["epoch"],packet["issue"],kind(packet)):
            try:
                return run()
            except BudgetExhausted:
                pass
        # The Governor's turns are used up: it is given a bounded further allowance (once per head and per day), and when
        # that is spent the process takes the forward default. The owner is not asked about a budget.
        from .governor_continue import default,extend
        if extend(store,state["epoch"],packet["issue"]):
            try:
                return run()
            except BudgetExhausted:
                pass
        return default(packet,RESUME_TURNS)


def said(key,row):
    if row.get("ruledBy")=="process" and row.get("refusal"):
        sys.stderr.write(f"{key} held for process repair: its {row.get('refusalStage')} turn was refused twice with the same words: {row['refusal']}\n")
        sys.stderr.flush()
        return
    print(f"{key} Governor ruling on its stop: "+(row.get("choice") or (HOLD+" by default" if row.get("closed") else "none"))+(", "+row["reason"] if row.get("reason") else ""),
          file=sys.stderr,flush=True)


def rule(cfg,store,authority,*,evaluate=None,clock=time.time,parent=None,binding=None,build=case,close=close_comment,
         closed=question_closed,thread=referred_thread):
    """Open and carry out the Governor case of every stop that has no open review finding."""
    from .convergence import default_parent
    from .refused_answer import bound as bounded
    _,state=store.read()
    if not state or (state.get("owner") or {}).get("machine")!=cfg["machine"]:
        return
    target=ruling_target(cfg)
    evaluate=evaluate or evaluator(cfg,authority,target)
    from .operational import stored_declaration
    declares=stored_declaration(cfg)
    try:
        # Turns the process spoiled (a review that judged without its issue text) are credited before any are counted.
        from .owner_stop import credit_unsupplied
        if credit_unsupplied(cfg,store,state,lambda:True):
            _,state=store.read()
    except (OSError,KeyError,TypeError,ValueError,RuntimeError,subprocess.SubprocessError) as error:
        print("Process-fault credit pending",fault(error),file=sys.stderr,flush=True)
    try:
        # First what the release itself takes back (a scope amendment that names no file, a gate correction bound to
        # no head): a hold it ends is not examined again and costs no Governor turn. A hold never keeps it waiting.
        from .scope_amendment import release_repairs
        if release_repairs(cfg,store,state,lambda:True,clock=clock):
            _,state=store.read()
    except Exception as error:
        print("Release repair pending",fault(error),file=sys.stderr,flush=True)
        _,state=store.read()
    for key,held_record,entry in ([(key,task,False) for key,task in state.get("tasks",{}).items() if task.get("stage")=="owner-decision"]+
                                  [(key,item,True) for key,item in state.get("migrationInventory",{}).items()
                                   if key not in state.get("tasks",{})]):
        # A defect hold waits for a repair: it is looked at again once the kit or the Task's state has changed.
        if key not in state.get("landedTasks",{}) and reexamine(state,int(key),dict(held_record),int(clock()),entry=entry,declares=declares):
            reopen(store,state["epoch"],key,int(clock()),entry,declares)
    _,state=store.read()
    for key,task in state.get("tasks",{}).items():
        own=task.get("ownerDecision") or {}
        if (task.get("stage")!="owner-decision" or own.get("governor")!=STOP or own.get("defect") or own.get("productQuestion")
                or key in state.get("landedTasks",{}) or waits(task,clock) or own.get("ownerChoice")):
            continue
        issue=int(key)
        try:
            packet=build(cfg,state,issue,task,own)
            from . import referral
            if own.get("scope") and referral.bound_reached(task):
                # Three scope decisions were made for this Task: a fourth is the owner's, not a ratchet.
                result=dict(route="owner",reason=f"{referral.CASES} scope decisions were already made for this Task")
            else:
                result=bounded(task,packet,decide(cfg,store,state,authority,evaluate,target,packet))
            if result["route"]=="await-evidence":
                continue
            from .referral import ask_owner
            if ask_owner(cfg,store,state,issue,packet,result):
                # A scope the Governor could not decide is a real choice: the owner is asked, nothing is held in silence.
                continue
            above=None
            if result.get("choice")==PRODUCT:
                try:
                    above=(parent or default_parent(cfg))(issue)
                except (OSError,ValueError,KeyError,RuntimeError,subprocess.SubprocessError):
                    above=None
            row=apply_task(cfg,store,state["epoch"],issue,packet,result,int(clock()),parent=above)
            if row:
                said(f"Task #{key}",row)
        except (OSError,KeyError,TypeError,ValueError,RuntimeError,subprocess.SubprocessError) as error:
            print(f"Task #{key} Governor ruling pending: {fault(error)}: {' '.join(str(error).split())[:300]}",
                  file=sys.stderr,flush=True)
    for key,entry in state.get("migrationInventory",{}).items():
        own=entry.get("ownerDecision") or {}
        if (own.get("governor")!=STOP or own.get("defect") or key in state.get("tasks",{}) or key in state.get("landedTasks",{})
                or (own.get("pr"),own.get("head"))!=(entry.get("pr"),entry.get("head"))):
            continue
        issue=int(key)
        try:
            bound=binding or _binding(cfg)
            if own.get("productQuestion"):
                asked=state.get("productQuestions",{}).get(own["productQuestion"]) or {}
                if asked.get("status")=="filed" and asked.get("number") and clock()-own.get("checkedAt",0)>=300:
                    answered=closed(bound,asked["number"])
                    _answered(store,state["epoch"],key,int(clock()),answered)
                continue
            if waits(entry,clock) or own.get("ownerChoice"):
                continue
            packet=build(cfg,state,issue,entry,own,entry=True,thread=thread)
            from . import referral
            if json.loads(packet["evidence"]).get("scopeRequest") and referral.bound_reached(entry):
                # Three scope decisions were made for this pull request: a fourth is the owner's, not a ratchet.
                result=dict(route="owner",reason=f"{referral.CASES} scope decisions were already made for this pull request")
            else:
                result=bounded(entry,packet,decide(cfg,store,state,authority,evaluate,target,packet))
            if result["route"]=="await-evidence":
                continue
            from .referral import ask_owner
            if ask_owner(cfg,store,state,issue,packet,result):
                # A scope the Governor could not decide is a real choice: the owner is asked, nothing is held in silence.
                continue
            debt=None
            scope=json.loads(packet["evidence"]).get("scopeRequest")
            if result.get("route")=="implement" and result.get("choice")==DISMISS and scope:
                from . import referral
                debt=referral.debt_report(issue,own["pr"],scope," ".join(result["closure"].split()))
            elif result.get("route")=="implement" and result.get("choice")==DISMISS:
                comment=json.loads(packet["evidence"])["referredComment"]
                found=thread(cfg,state,issue,entry)
                if found and close(bound,own["pr"],own["head"],found[1]["thread"]," ".join(result["closure"].split())):
                    debt=debt_report(issue,own["pr"],comment,result["closure"])
            row=apply_entry(cfg,store,state["epoch"],issue,packet,result,int(clock()),debt=debt)
            if row:
                said(f"Existing PR #{own['pr']} (Task #{key})",row)
        except (OSError,KeyError,TypeError,ValueError,RuntimeError,subprocess.SubprocessError) as error:
            print(f"Existing Task #{key} Governor ruling pending: {fault(error)}: {' '.join(str(error).split())[:300]}",
                  file=sys.stderr,flush=True)


def _binding(cfg):
    from .config import project_binding
    return project_binding(cfg["worktree"])


def _answered(store,epoch,key,now,answered):
    """Once the owner closed the Governor's Question, the existing pull request goes on; until then it is checked again."""
    for _ in range(8):
        tip,state=store.read()
        check_epoch(state,epoch)
        entry=state.get("migrationInventory",{}).get(key) or {}
        own=entry.get("ownerDecision") or {}
        if not own.get("productQuestion"):
            return
        if answered:
            release_entry(state,int(key),entry,dict(case=own["productQuestion"]),now)
        else:
            own["checkedAt"]=now
        try:
            store.append(tip,state)
            return
        except Conflict:
            continue
