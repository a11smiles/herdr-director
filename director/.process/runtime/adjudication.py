"""Recover pending plan adjudications in the project broker without blocking worker receipts."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import sys
import subprocess
import tempfile
import time

from .dispatch import BudgetExhausted, check_epoch, turns_used
from .governor import decide_case, governor_target, invoke, FAILED as NO_ANSWER
from .governor_delivery import deliver_branches
from .implementation_choice import handle_choices
from .journal import Conflict
from .reviews import apply_review_ruling, candidate, current_assignment, stopped_review_case
from .worker_receipts import action_area, source_for
from .alerts import queue_question, advance_question
from .plans import read_plan
from .directions import applicable,effective
from .authority import canonical
from .seat_yield import fault


def deliver_review_assignment(cfg,store,receipt,*,clock=time.time,send=subprocess.run,locate=None):
    from .herdr import find_director
    tip,state=store.read()
    owner=state.get("owner") or {}
    row=state.get("reviewAssignments",{}).get(receipt) or {}
    launch=state.get("directorLaunch") or {}
    # An accepted assignment is delivered again only after it ran past its deadline unanswered.
    if (not current_assignment(state,receipt) or (row.get("acceptedBy") and not row.get("redeliveries")) or row.get("delivery")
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
    """A review recovery nobody took up by its deadline is delivered to the Director again. No person is asked:
    the assignment ends by itself when the review moves."""
    now=int(clock())
    deadline=cfg.get("acknowledgmentDeadlineSeconds") or 1800
    for _ in range(8):
        tip,state=store.read()
        row=state.get("reviewAssignments",{}).get(receipt) or {}
        issue=str(row.get("issue"))
        if (not row or row["due"]>now or not current_assignment(state,receipt) or row.get("answer")
                or (state.get("owner") or {}).get("machine")!=cfg["machine"]
                or state.get("planLimitHandoffs",{}).get(issue,{}).get("status")=="complete"):
            return
        row.pop("delivery",None)
        row.update(due=now+deadline,redeliveries=row.get("redeliveries",0)+1)
        try:
            store.append(tip,state)
            return
        except Conflict:
            continue
    raise Conflict("overdue review delivery awaits journal reconciliation")


GATE_CASES=3       # Governor cases for one delivery gate before the process takes its own forward default
GATE_RETRY=600     # seconds between them
OUTAGE_LONGEST=3600  # the longest wait between asks of a Governor that cannot be reached
OUTAGE_DEFECT=6      # failures running after which the wait is named a process defect
OUTAGE_SAME=3        # the same unusable answer this many times running will not change by being asked again
UNUSABLE=("invalid-response",)  # the Governor answered and the answer cannot be read; any other failure is an outage
GATE_HELD=("A required stage has spent its turns", "Independent remeasurement confirmed the same PR metadata finding",
           "The Governor kept the delivery hold")


GATE_FOUND_AGAIN="The delivery gate found again what a correction had answered, or a fourth finding after three corrections"
GATE_AGAIN="The delivery gate found again what a correction had answered"
GATE_FOURTH="The delivery gate found a fourth distinct finding after three corrections"


def outage_wait(count):
    """Seconds before a Governor that failed `count` times running is asked again: ten minutes, doubling, at most an hour."""
    return min(GATE_RETRY*2**max(count-1,0),OUTAGE_LONGEST) if count else GATE_RETRY


def failure_text(result):
    """The words of how a case got no ruling, from the process's own record of the failure (never the provider's text)."""
    diagnostic=dict(result.get("diagnostic") or {})
    diagnostic.pop("answers",None)
    return ", ".join(f"{key} {value}" for key,value in sorted(diagnostic.items()))


def same_failure(decision,result):
    """How many times running the Governor answered with the same unreadable text. A command that exits, a timeout and a
    failure of the operating system are outages: they say nothing about the next ask and are never counted."""
    text=failure_text(result)
    kind=(result.get("diagnostic") or {}).get("kind")
    if result.get("reason")!=NO_ANSWER or not text or kind not in UNUSABLE or (result.get("diagnostic") or {}).get("empty"):
        return 0
    return decision.get("sameFailure",0)+1 if decision.get("lastFailure")==text else 1


def stuck(decision,result):
    return result.get("reason")==NO_ANSWER and same_failure(decision,result)>=OUTAGE_SAME


def gate_cause(task,decision):
    """The words for a delivery gate held at its stage limit: the case that fired, never both. A decision an earlier release
    wrote names none, and is read from the Task."""
    cause=decision.get("cause") or ("again" if decision.get("digest") in task.get("resolved",[]) else
                                    "fourth" if len(task.get("gateFindings",[]))>=3 else None)
    return GATE_AGAIN if cause=="again" else GATE_FOURTH if cause=="fourth" else GATE_FOUND_AGAIN


def process_remeasures(decision):
    """Whether the process measures this published-metadata finding again by itself: nothing in it is a choice."""
    return (decision.get("gate")=="metadata" and not decision["exhausted"] and decision["reason"]!="stage limit"
            and not decision.get("ownerAnswer"))


def gate_owed(task,state=None,issue=None):
    """A delivery gate the process acts on itself although an earlier release left it with the owner. A gate the
    process holds is not one: its stop is the Governor's (owner_stop.describe, stop_rulings)."""
    gate=task.get("gateDecision") or {}
    return task.get("stage")=="owner-decision" and bool(gate) and not gate.get("ownerAnswer") and not gate.get("held")


def repair_published(cfg,task):
    """Before a remeasurement, undo what the process itself wrote wrongly into the description. 'repaired' when the
    description was rewritten, False when the repair could not run and is tried again."""
    from .config import project_binding
    from .task_publication import repair_description
    pr=(task.get("publication") or {}).get("pr")
    try:
        if pr and cfg.get("worktree") and repair_description(project_binding(cfg["worktree"]),pr):
            print(f"PR #{pr} description repaired: a second Lane line the process kept below the handoff is removed",
                  file=sys.stderr,flush=True)
            return "repaired"
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as error:
        print(f"PR #{pr} description repair pending: {fault(error)}",file=sys.stderr,flush=True)
        return False
    return True


def forward_gate(task,decision,now):
    """A gate that would end as a hold goes forward instead, once for each published head, to the stage that can clear the
    finding it carries and with the turns that stage needs: a provenance sentence goes back to the architect that owns the
    description (one completion turn), every other finding to one correction turn of the developer within the approved scope
    with the exact finding (every stage has a turn for it). The gate decision was made on a measurement of this very head, so
    measuring the unchanged head again is never the route: it would find the same finding. Only a decision with no finding
    to carry is measured again, once. Returns what was done, or None when the head already went forward: only then is the gate held."""
    from .gate_findings import STAGES
    head=decision.get("head")
    mark=task.get("gateForward") or {}
    turns=dict(task.get("ownerTurns",{}))
    gone=mark.get("head")==head
    if gone and mark.get("step") in ("corrected","returned"):
        return None
    if not decision.get("digest"):
        if gone:
            return None
        task.pop("gateDecision",None)
        task.update(stage="verify-task-completion",gateFindings=[],resolved=[],active=None,gateForward=dict(head=head,step="measured",at=now))
        return "its finding counts are reset and the completion check measures it again on head "+str(head)[:12]
    if decision.get("gate")=="provenance":
        turns["completion"]=turns.get("completion",0)+1
        task.pop("gateDecision",None)
        task.update(stage="completion",active=None,ownerTurns=turns,gateForward=dict(head=head,step="returned",at=now),
                    rechecks=dict(task.get("rechecks",{}),completion=decision["digest"]))
        return "the architect that owns the description gets the failed sentence back in one more completion turn on head "+str(head)[:12]
    for stage in STAGES:
        turns[stage]=turns.get(stage,0)+1
    task.pop("gateDecision",None)
    task.update(stage="development",gateCorrection=dict(head=head,digest=decision["digest"]),correction=decision["digest"],
                ownerTurns=turns,gateForward=dict(head=head,step="corrected",at=now))
    if decision["digest"] not in task.get("gateFindings",[]):
        task["gateFindings"]=[*task.get("gateFindings",[]),decision["digest"]]
    return "one correction turn carries the exact finding on head "+str(head)[:12]


def adjudicate_gate(cfg,store,state,issue,authority,evaluate,*,repair=repair_published,clock=time.time,binding=None):
    task=state["tasks"][str(issue)]
    decision=task["gateDecision"]
    evidence=read_plan(Path(cfg["witness"]).with_suffix(".pr-evidence"),decision["digest"]).decode()
    directions=effective(cfg,state,issue,"delivery-gate/"+decision["digest"])
    if directions:
        evidence=canonical(dict(gate=evidence,ownerDirections=directions)).decode()
    exhausted=decision["exhausted"] or decision["reason"]=="stage limit"
    options=["retain-delivery-hold"] if exhausted else ["correct-within-approved-scope","retain-delivery-hold"]
    from . import comment_rounds
    comments=comment_rounds.is_case(decision) and not exhausted
    if comments:
        # A round of review comments: the Governor answers them with a reason or sends them to be corrected in code.
        storage=Path(cfg["witness"]).with_suffix(".pr-evidence")
        count=decision.get("round") or comment_rounds.rounds(state,issue,task,storage)
        evidence=comment_rounds.evidence(evidence,decision,count)
        options=[comment_rounds.ANSWER,comment_rounds.CORRECT]
    metadata=decision.get("gate")=="metadata"
    if decision.get("gate")=="provenance":
        options=["retain-delivery-hold"]
    elif metadata and decision["reason"]=="unchanged after remeasurement":
        options=["retain-delivery-hold"]
    elif metadata and not exhausted:
        options=["remeasure-published-metadata","retain-delivery-hold"]
    ended=None
    if comments:
        # A round the Task's limit or an unchanged head has already answered is closed here, with no Governor turn.
        # A finding that stands is ruled by the Governor whatever the limit: the limit closes comments nobody has ruled on.
        ended=None if decision.get("standing") else comment_rounds.ending(
            task,decision,comment_rounds._packet(storage,decision["digest"]).get("threads",[]),decision.get("round") or count+1)
    cases=decision.get("cases",0)
    if cases:
        # A case the Governor returned without a ruling is followed by a new one, never by a question to the owner.
        evidence=canonical(dict(gate=evidence,case=cases+1)).decode()
    packet=dict(project=state["project"],issue=issue,action="delivery-gate/"+decision["digest"],category="implementation",
                criteria=task["criteria"],risk="unknown",options=options,
                nextActors=["application-architect"] if metadata else ["developer","application-architect"],
                evidence=evidence,measurement=hashlib.sha256(evidence.encode()).hexdigest())
    again=defect=None
    if decision.get("held"):
        return
    from .gate_findings import STOOD,measured_before,release
    kit=release()
    if measured_before(task,kit):
        for _ in range(8):
            tip,fresh=store.read()
            check_epoch(fresh,state["epoch"])
            current=fresh["tasks"][str(issue)]
            if fresh["owner"]!=state["owner"] or current!=task:
                return
            current.pop("gateDecision")
            current.update(stage="verify-task-completion",
                           gateRemeasured=dict(kit=kit,gate=decision.get("gate"),head=decision.get("head"),at=int(clock())))
            if str(decision["reason"]).startswith(STOOD[0]) and decision.get("gate") and decision.get("head"):
                # The release measures once more in the next pass. Gates that fail the same way on the same head have
                # stood for as long as the earlier decision recorded: the decision is made at once under this release.
                current["stallSince"]=dict(key=[str(issue),decision["head"],sorted(str(decision["gate"]).split("+"))],at=0)
            try:
                store.append(tip,fresh)
            except Conflict:
                continue
            print(f"Task #{issue} delivery gate is measured again before any decision: {decision['reason'][:200]} was found "
                  "under an earlier kit release, and nobody is asked or sent on that measurement",file=sys.stderr,flush=True)
            return
        raise Conflict("delivery gate adjudication needs reconciliation")
    if ended:
        result=ended
    elif exhausted:
        result=dict(route="hold",reason=GATE_HELD[0] if decision["exhausted"] else gate_cause(task,decision))
    elif process_remeasures(decision):
        # A published-metadata finding the architect's fields cannot correct is the process's own to measure again.
        repaired=repair(cfg,task)
        if repaired is False:
            return
        if decision["reason"]=="unchanged after remeasurement" and repaired!="repaired":
            # Measured again with nothing changed in between: another measurement cannot differ.
            result=dict(route="hold",reason=GATE_HELD[1])
        else:
            result=dict(route="implement",choice="remeasure-published-metadata")
    elif decision.get("gate")=="provenance":
        result=dict(route="hold",reason="The delivery provenance gate failed")
    else:
        if cases and clock()-decision.get("caseAt",0)<outage_wait(decision.get("outages",0)):
            return
        past_limit=bool(decision.get("standing")) and (decision.get("round") or count+1)>comment_rounds.LIMIT
        spent=False
        try:
            # A case already put and failed for want of a provider is put again as the same case, not as a new one.
            result=decide_case(store,cfg["machine"],state["epoch"],packet,authority,cfg["governorEvidence"],evaluate,
                               target=governor_target(cfg),**(dict(retry=True) if cases>=GATE_CASES else {}))
        except BudgetExhausted:
            # A budget that is spent is not refilled by waiting: the route after the kit's cases is taken at once.
            spent=True
            result=dict(route="owner",reason="governor-stage-exhausted")
        if result["route"]=="await-evidence":
            return
        if result.get("choice")=="retain-delivery-hold":
            result=dict(route="hold",reason=GATE_HELD[2]+": "+str(result.get("closure") or "no reason given"))
        elif result["route"]!="implement" and past_limit and not spent and stuck(decision,result):
            # The same unreadable answer three times running will be the same a fourth time.
            result=dict(route="hold",reason=f"{GATE_HELD[0]}: the Governor gave no ruling on a standing review finding "
                                            f"({result.get('reason')} the same way {OUTAGE_SAME} times running: {failure_text(result)})")
        elif result["route"]!="implement" and not spent and (cases+1<GATE_CASES or (past_limit and result.get("reason")==NO_ANSWER)):
            # A Governor that could not be reached has not ruled: a standing finding past the round limit stays open and
            # is put again when the provider is back, and the limit never closes it for want of an answer.
            outages=decision.get("outages",0)+1 if past_limit and result.get("reason")==NO_ANSWER else 0
            again=dict(decision,cases=min(cases+1,GATE_CASES),caseAt=int(clock()),outages=outages,
                       lastFailure=failure_text(result),sameFailure=same_failure(decision,result))
            if outages>=OUTAGE_DEFECT and not decision.get("defect"):
                again["defect"]=True
                defect=(f"Task #{issue} delivery gate process defect: the Governor could not be reached {outages} times running "
                        f"on {', '.join(str(found.get('path')) for found in decision.get('standing') or []) or 'the finding'}; "
                        f"the last failure was {again['lastFailure'] or result.get('reason')}. It is asked again every "
                        f"{outage_wait(outages)} seconds and no comment is closed unread")
        elif result["route"]!="implement" and past_limit:
            # A spent budget or a case settled without a ruling will not change by being put again, and the limit must not
            # close the finding unread: the gate is held as one whose Governor cannot rule is, said once.
            result=dict(route="hold",reason=f"{GATE_HELD[0]}: the Governor gave no ruling on a standing review finding "
                                            f"({result.get('reason') or 'no reason given'})")
        elif result["route"]!="implement":
            # The Governor could not be reached or could not decide: the correction within the approved scope is the
            # forward default, and its own turn budget bounds it.
            result=dict(route="implement",choice="correct-within-approved-scope")
            if comments:
                result=comment_rounds.ending(task,decision,comment_rounds._packet(storage,decision["digest"]).get("threads",[]),
                                             decision.get("round") or count+1,forced=True,cases=GATE_CASES) or result
    closed=None
    if comments and not again and result["route"]=="implement" and result.get("choice")==comment_rounds.ANSWER:
        closed=comment_rounds.answer(cfg,(binding or comment_rounds.binding_of)(cfg),task,decision," ".join(str(result["closure"]).split()),
                                   bound=bool(result.get("bound")))
        if closed is None:
            print(f"Task #{issue} review comments wait: a comment of the round is not on PR head {decision['head'][:12]} "
                  "any more, so the reason is posted once the pull request is read again",file=sys.stderr,flush=True)
            return
    left=comment_rounds.unclosed(cfg,decision,closed) if closed is not None else None
    more=[]
    if left and decision.get("standing"):
        # One ruling is about one finding: another finding of the round that stands is put to the Governor as its own case.
        asked={found["key"] for found in decision["standing"]}
        more=[found for found in comment_rounds.standing(
            comment_rounds.answered_before((binding or comment_rounds.binding_of)(cfg),state,issue,task,storage),
            comment_rounds._packet(storage,left).get("threads",[]),task) if found["key"] not in asked][:1]
    for _ in range(8):
        said=None
        tip,fresh=store.read()
        check_epoch(fresh,state["epoch"])
        current=fresh["tasks"][str(issue)]
        if (fresh["owner"]!=state["owner"] or current!=task or current["publication"]["head"]!=decision["head"]
                or [r["id"] for r in applicable(fresh,issue,packet["action"])]!=[r["id"] for r in directions]):
            return
        if again:
            current["gateDecision"]=again
        elif closed is not None and left and more:
            current["gateDecision"]=dict(gate="threads",head=decision["head"],digest=left,receipt=current.get("prReceipt"),exhausted=[],
                                         reason=comment_rounds.STANDING,round=decision.get("round") or count+1,standing=more,chained=True)
            said=comment_rounds.record(current,decision,result,count,int(clock()),closed=closed,rest=left)
        elif closed is not None and left:
            # The ruling closed only the findings it was asked about: the other comments of the round are open and go the
            # ordinary way, to the developer for a correction or a reason.
            from .gate_findings import STAGES
            current.pop("gateDecision")
            current.update(stage="development",gateCorrection=dict(head=decision["head"],digest=left),correction=left)
            current["gateFindings"]=[*current.get("gateFindings",[]),left]
            current["ownerTurns"]={**current.get("ownerTurns",{}),
                                   **{stage:current.get("ownerTurns",{}).get(stage,0)+1 for stage in STAGES}}
            said=comment_rounds.record(current,decision,result,count,int(clock()),closed=closed,rest=left)
        elif closed is not None:
            # Every comment of the round has its reason and is resolved; the head did not change, so the completion
            # check goes on from where it stood and no review is made again.
            current.pop("gateDecision")
            current.pop("gateCorrection",None)
            current.update(stage="verify-task-completion",correction=None)
            said=comment_rounds.record(current,decision,result,count,int(clock()),closed=closed)
        elif metadata and result["route"]=="implement" and result["choice"]=="remeasure-published-metadata" and not exhausted:
            current.update(stage="verify-task-completion",metadataRemeasured=decision["digest"])
            current.pop("gateDecision")
        elif not metadata and result["route"]=="implement" and result["choice"]=="correct-within-approved-scope" and not exhausted:
            current.update(stage="development",gateCorrection=dict(head=decision["head"],digest=decision["digest"]),
                           correction=decision["digest"])
            current.pop("gateDecision")
            if comments:
                from .gate_findings import STAGES
                said=comment_rounds.record(current,decision,result,count,int(clock()))
                if decision["digest"] not in current.get("gateFindings",[]):
                    current["gateFindings"]=[*current.get("gateFindings",[]),decision["digest"]]
                # The correction and its reviews are turns the round asks for, beyond the Task's own.
                current["ownerTurns"]={**current.get("ownerTurns",{}),
                                       **{stage:current.get("ownerTurns",{}).get(stage,0)+1 for stage in STAGES}}
        else:
            # No route is left that the process can take on this head's first findings: it goes forward before it holds.
            forward=forward_gate(current,decision,int(clock())) if not metadata else None
            if forward:
                try:
                    store.append(tip,fresh)
                    print(f"Task #{issue} delivery gate does not end as a hold: {forward}",file=sys.stderr,flush=True)
                    return
                except Conflict:
                    continue
            # No route is left that the process can take: the Task is held without a team and the Governor rules on
            # the stop (owner_stop.describe gives it a case).
            from .stop_rulings import kit_release
            # The release that held it is recorded: a later release measures the gate again before any ruling.
            current["gateDecision"]=dict(decision,held=result.get("reason") or "no route is left",kit=kit_release())
            current["stage"]="owner-decision"
            # What an earlier release told about this stop asked for a decision: it is described anew.
            current.pop("ownerDecision",None)
            kept=str(current["gateDecision"]["held"]).startswith(GATE_HELD[2])
            print(f"Task #{issue} has no route left at its delivery gate: {current['gateDecision']['held']}. "
                  +("That is the Governor's ruling: nobody else is asked" if kept else "It is stopped for a Governor ruling"),
                  file=sys.stderr,flush=True)
        try:
            store.append(tip,fresh)
            if defect:
                print(defect,file=sys.stderr,flush=True)
            if said:
                comment_rounds.announce(issue,(current.get("publication") or {}).get("pr"),said)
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
    spent = {stage:turns_used(state,stage) for stage in stages}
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
    """Put back in its stage each Task that a rejected process-permitted review sent to scope adjudication."""
    moved = []
    for issue, task in state.get("tasks",{}).items():
        scope = task.get("scopeReview") or {}
        stop = task.get("reviewStop") or {}
        action = state["actions"].get(scope.get("receipt"),{})
        granted = action.get("reviewAuthorization") or {}
        prior = granted.get("stop") or {}
        # A review dispatched before permits were marked is recognised by the Governor ruling that permitted it.
        ruled = (not prior.get("sourceIssue") and prior.get("receipt") and any(
            str(ruling).startswith(f"review/{prior.get('stage')}/{prior['receipt']}/") for ruling in task.get("reviewRulings",[])))
        if (task.get("stage")!="adjudicate-review-scope" or scope.get("acceptedBy") or task.get("splitDelivery")
                or scope.get("owner")!="director" or stop.get("receipt")!=scope.get("receipt") or stop.get("stage")!=scope.get("stage")
                or not (granted.get("forward") or ruled or str(task.get("reviewRouteReason","")).startswith(FORWARD))
                or not granted or action.get("disposition")!="revision-required"):
            continue
        # The lead corrects the cited finding again; the stage's own turn limit ends the cycle.
        task["stage"] = scope["stage"]
        for field in ("scopeReview","reviewRoute","reviewRouteReason","reviewPermit","forwardPermit"):
            task.pop(field,None)
        moved.append(int(issue))
    return moved


def open_stalled_disputes(state):
    """Grant the same-head review to each Task left idle after its developer answered a finding with no change."""
    from .workflow import open_dispute
    moved = []
    for issue, task in state.get("tasks",{}).items():
        action = state["actions"].get(task.get("artifact"),{})
        if task.get("stage") in ("conformance","qa") and open_dispute(state,int(issue),action):
            moved.append(int(issue))
    return moved


def dispute_packet(cfg,state,issue,case):
    from .worker_receipts import dispute_response,load_review
    task = state["tasks"][str(issue)]
    facts = dict(head=case["head"],stage=case["stage"],
                 question=("The review rejected this head, the developer answered without changing it, and the review "
                           "rejected it again. Decide from the evidence whether the delivered code at this head meets "
                           "the cited acceptance criterion. Choose developer-changes-code when the finding holds, and "
                           "state in closure what must change. Choose dismiss-finding when the code already meets the "
                           "criterion or the finding only faults the plan's wording."),
                 firstFinding=load_review(cfg,state["actions"][case["first"]]),
                 developerResponse=dispute_response(cfg,case["development"]),
                 secondFinding=load_review(cfg,state["actions"][case["receipt"]]))
    evidence = json.dumps(facts,sort_keys=True,ensure_ascii=False)
    risk = cfg.get("taskSources",{}).get(str(issue),{}).get("implementationRisk","medium")
    return dict(project=cfg["project"],issue=issue,action=f"dispute/{case['stage']}/{case['receipt']}/{case['head']}",
                risk="medium" if risk=="unknown" else risk,category="implementation",
                options=["developer-changes-code","dismiss-finding"],nextActors=["developer","reviewer"],
                criteria=task["criteria"],evidence=evidence,measurement=hashlib.sha256(evidence.encode()).hexdigest())


def rule_disputes(cfg,store,authority,evaluate):
    """Have the Governor rule on each finding rejected twice on one head; without a ruling the code must change."""
    from .workflow import permit_dispute
    _, state = store.read()
    if not state or (state.get("owner") or {}).get("machine") != cfg["machine"]:
        return
    for issue, task in state.get("tasks",{}).items():
        case = task.get("disputeCase") or {}
        if case.get("state")!="pending" or task.get("stage")!=case["stage"] or task.get("active"):
            continue
        try:
            packet = dispute_packet(cfg,state,int(issue),case)
            result = decide_case(store,cfg["machine"],state["epoch"],packet,authority,cfg["governorEvidence"],evaluate,
                                 target=governor_target(cfg))
        except Conflict:
            raise
        except (RuntimeError,ValueError,OSError,KeyError,subprocess.SubprocessError):
            # No ruling: the finding stands and the stage's turn limit ends the cycle.
            result = dict(route="owner")
        if result["route"]=="await-evidence":
            continue
        dismissed = result["route"]=="implement" and result.get("choice")=="dismiss-finding"
        ruled = result["route"]=="implement"
        for _ in range(8):
            tip, fresh = store.read()
            check_epoch(fresh,state["epoch"])
            current = fresh["tasks"][issue]
            if current.get("disputeCase")!=case or current.get("stage")!=case["stage"] or current.get("active"):
                break
            instruction = ("The Governor ruled: "+str(result.get("closure") or "").strip()) if ruled else None
            if dismissed:
                current["disputeCase"] = dict(case,state="dismissed")
                current["disputedReview"] = dict(receipt=case["receipt"],development=case["development"],head=case["head"],
                                                 stage=case["stage"],dismissed=True,instruction=instruction)
                permit_dispute(current,case["head"])
            else:
                current["disputeCase"] = dict(case,state="change",instruction=instruction)
            try:
                store.append(tip,fresh)
                break
            except Conflict:
                continue
        else:
            raise Conflict("dispute ruling needs reconciliation")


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
        moved = return_forwarded_scope(state)+open_stalled_disputes(state)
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


FAILED=(OSError,KeyError,TypeError,ValueError,RuntimeError,subprocess.SubprocessError)
# How long a stopped review waits for the Governor's ruling before it goes on without one.
NO_RULING=1800
SAID={}


def no_ruling(store,epoch,issue,receipt,clock=time.time):
    """Record that this Task has had no ruling on `receipt` (a stopped review, or its stage when it has none) yet.
    Returns since when, or None when the journal moved."""
    for _ in range(8):
        tip,state=store.read()
        check_epoch(state,epoch)
        task=state.get("tasks",{}).get(issue)
        if not task:
            return None
        wait=task.get("governorWait") or {}
        if wait.get("receipt")==receipt:
            return wait["since"]
        task["governorWait"]=dict(receipt=receipt,since=int(clock()))
        try:
            store.append(tip,state)
            return task["governorWait"]["since"]
        except Conflict:
            continue
    return None


def unruled(cfg,store,state,issue,task,error,clock=time.time):
    """A Task whose ruling failed in this pass: said once for each reason, waited for within the bound, and then
    stopped for the Governor's own stop case, which needs no review packet. True when the Task was stopped."""
    words=f"{fault(error)}: {' '.join(str(error).split())[:300]}"
    if SAID.get(issue)!=words:
        SAID[issue]=words
        print(f"Task #{issue} ruling pending: {words}; the other Tasks are ruled on meanwhile",file=sys.stderr,flush=True)
    stop=task.get("reviewStop") or {}
    receipt=stop.get("receipt") or task.get("stage")
    since=no_ruling(store,state["epoch"],issue,receipt,clock)
    if since is None or clock()-since<NO_RULING:
        return False
    from .stop_rulings import task_stop
    reason=(f"no ruling could be made on this Task for {NO_RULING//60} minutes ({words}); the process tries it itself and "
            "no step is left to the team")
    for _ in range(8):
        tip,live=store.read()
        check_epoch(live,state["epoch"])
        current=live.get("tasks",{}).get(issue)
        if not current or current.get("stage")!=task.get("stage") or current.get("stage")=="owner-decision":
            return False
        now=int(clock())
        stage=stop.get("stage") or current["stage"]
        mark=hashlib.sha256(canonical([live["project"],int(issue),"no-ruling",receipt])).hexdigest()
        own=task_stop(live,int(issue),current,dict(stage=stage,resume=stage,receipt=mark,reason=reason),now)
        current.pop("governorWait",None)
        current.update(stage="owner-decision",ownerDecision=own,active=None)
        try:
            store.append(tip,live)
            print(f"Task #{issue} stopped for a Governor ruling: {reason}",file=sys.stderr,flush=True)
            return True
        except Conflict:
            continue
    return False


def adjudicate_task(cfg,store,state,issue_string,task,authority,evaluate,finding,clock=time.time):
    """One Task's part of a pass. True when a ruling was applied or the journal moved under it: the pass ends."""
    if task["stage"]=="adjudicate-delivery-gate":
        adjudicate_gate(cfg,store,state,int(issue_string),authority,evaluate)
        return False
    if gate_owed(task,state,int(issue_string)):
        # Left with the owner by an earlier release: taken back, and a failure here holds up no other Task.
        try:
            adjudicate_gate(cfg,store,state,int(issue_string),authority,evaluate)
        except (OSError,KeyError,TypeError,ValueError,RuntimeError,subprocess.SubprocessError) as error:
            print(f"Task #{issue_string} delivery gate pending: {fault(error)}: {' '.join(str(error).split())[:300]}",
                  file=sys.stderr,flush=True)
        return False
    if not task.get("reviewStop"):
        return False
    issue = int(issue_string)
    packet = stopped_review_case(cfg,state,issue,finding,source_for)
    if packet is None:
        return False
    direction_ids=[row["id"] for row in applicable(state,issue,packet["action"])]
    if packet["options"]==["return-for-correction"]:
        result=dict(route="return-for-correction",reason="the evidence does not establish a changed in-scope correction")
    else:
        try:
            result = decide_case(store,cfg["machine"],state["epoch"],packet,authority,cfg["governorEvidence"],evaluate,
                                 target=governor_target(cfg))
        except BudgetExhausted:
            result = {"route":"owner","reason":"governor-stage-exhausted"}
        except FAILED as error:
            # The Governor's own failure is waited for like a missing answer, and bounded like one.
            result = dict(route="await-evidence",error=f"{fault(error)}: {' '.join(str(error).split())[:200]}")
    if result["route"] == "await-evidence":
        since = no_ruling(store,state["epoch"],issue_string,task["reviewStop"]["receipt"],clock)
        if since is None or clock()-since < NO_RULING:
            return False
        # No ruling within the bound: the finding goes the way a Governor with no turns left sends it.
        result = dict(route="owner",reason=f"the Governor gave no ruling on this finding for {NO_RULING//60} minutes"+
                      (f" ({result['error']})" if result.get("error") else ""))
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
            return True
        if direction_ids!=[row["id"] for row in applicable(fresh,issue,packet["action"])]:
            return True
        if current.get("adjudicatedCandidate") == corrected and current.get("reviewDirectionIds",[])==direction_ids:
            return True
        if forward:
            if current.get("reviewStop")!=task["reviewStop"] or current["stage"]!=task["reviewStop"]["stage"]:
                return True
            current["reviewPermit"] = {"candidate":corrected,"receipt":task["reviewStop"]["receipt"]}
            current["forwardPermit"] = task["reviewStop"]["receipt"]
        current.pop("governorWait",None)
        current.update(adjudicatedCandidate=corrected,
                       reviewDirectionIds=direction_ids,
                       reviewRoute=result.get("choice") if result["route"]=="implement" else result["route"])
        if result.get("reason"):
            current["reviewRouteReason"] = result["reason"]
        else:
            current.pop("reviewRouteReason",None)
        try:
            store.append(tip,fresh)
            return True
        except Conflict:
            continue
    raise Conflict("review route needs reconciliation")


def adjudicate_one(cfg, store, authority, evaluate, clock=time.time):
    forward_owner_routes(cfg,store)
    rule_disputes(cfg,store,authority,evaluate)
    _, state = store.read()
    if not state or (state.get("owner") or {}).get("machine") != cfg["machine"]:
        return
    for slot,job in state.get("jobs",{}).items():
        if job.get("job")=="coaching" and job["state"]=="adjudicate-coaching":
            refer_stopped_coaching(cfg,store,state,slot)
    def finding(action):
        return action_area(cfg,action["id"])/("finding-"+action["finding"])
    for issue_string, task in list(state.get("tasks",{}).items()):
        # One Task whose case cannot be built or ruled holds up no other Task's ruling.
        try:
            if adjudicate_task(cfg,store,state,issue_string,task,authority,evaluate,finding,clock):
                return
        except FAILED as error:
            if unruled(cfg,store,state,issue_string,task,error,clock):
                return


STEP_SAID={}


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
        def step(name,work):
            # Each step fails by itself: a failure is said once for each reason and the steps after it still run,
            # so one bad review assignment or case never keeps the Governor from the stops that wait for it.
            try:
                work()
                STEP_SAID.pop(name,None)
            except Exception as error:
                words=f"{fault(error)}: {' '.join(str(error).split())[:300]}"
                if STEP_SAID.get(name)!=words:
                    STEP_SAID[name]=words
                    print(f"Review service step {name} pending: {words}; the other steps go on",file=sys.stderr,flush=True)
        try:
            _,latest=self.store.read()
            if latest and (latest.get("owner") or {}).get("machine")==self.cfg["machine"]:
                for receipt in list(latest.get("reviewAssignments",{})):
                    step("review assignment "+receipt[:12],lambda:(deliver_review_assignment(self.cfg,self.store,receipt),
                                                                    overdue_review(self.cfg,self.store,receipt)))
            step("implementation choices",lambda:handle_choices(self.cfg,self.store,self.authority,evaluate))
            def branches():
                _,state=self.store.read()
                if state:
                    deliver_branches(self.cfg,state,self.authority)
            step("Governor branches",branches)
            def held_verdicts():
                from .workflow import carry_held_verdicts
                for key,passed in carry_held_verdicts(self.store,self.cfg["machine"]).items():
                    print(f"Task #{key} already holds the approving {' and '.join(passed)} verdict"+("s" if len(passed)>1 else "")+
                          " on its delivered head and plan: it stands at the stage after them",file=sys.stderr,flush=True)
            step("held verdicts",held_verdicts)
            step("review rulings",lambda:adjudicate_one(self.cfg,self.store,self.authority,evaluate))
            def converge():
                from .convergence import rule
                rule(self.cfg,self.store,self.authority)
            step("convergence rulings",converge)
            def returns():
                # A hold a new kit release can end by a new draft gets that draft before the Governor is asked again.
                from .operational import return_holds
                return_holds(self.cfg,self.store)
            step("release returns",returns)
            def stops():
                from .stop_rulings import rule as rule_stops
                rule_stops(self.cfg,self.store,self.authority)
            step("stop rulings",stops)
            if self.cfg.get("worktree"):
                from .config import project_binding
                from .plan_limit import owed,publish_limit
                _,state=self.store.read()
                if state and (state.get("owner") or {}).get("machine")==self.cfg["machine"]:
                    items=state.get("tasks",{}).keys() | state.get("planHistory",{}).keys()
                    from .plan_limit import liftable,lift_limit
                    from .scope_amendment import in_progress
                    for key in sorted(items,key=int):
                        if liftable(state,int(key)):
                            # Named pass "plan hand-off lift": a hand-off to the owner that no longer stands is taken back.
                            try:
                                if lift_limit(self.cfg,self.store,project_binding(self.cfg["worktree"]),int(key),self.enabled,
                                                  working=in_progress(self.cfg)):
                                    print(f"Task #{key} plan hand-off lifted: its plan review has a turn again or the Task is held "
                                          "as a defect of the process; its board status is set back and no answer is needed",
                                          file=sys.stderr,flush=True)
                            except (ValueError,OSError,RuntimeError,subprocess.SubprocessError) as error:
                                print("Plan hand-off lift pending",key,fault(error),file=sys.stderr,flush=True)
                            continue
                        try:
                            if (state.get("planLimitHandoffs",{}).get(key,{}).get("status")=="complete" or
                                    not owed(state,int(key))):
                                continue
                        except (KeyError,TypeError,ValueError,AttributeError) as error:
                            print("Plan review handoff check pending",key,fault(error),file=sys.stderr,flush=True)
                            continue
                        try:
                            binding=project_binding(self.cfg["worktree"])
                            publish_limit(self.cfg,self.store,binding,int(key),self.enabled)
                        except (ValueError,OSError,RuntimeError,subprocess.SubprocessError) as error:
                            print("Plan review handoff pending",key,fault(error),file=sys.stderr,flush=True)
        finally:
            if self.cfg.get("installedHerdr"):
                _, state = self.store.read()
                questions = sorted((state or {}).get("questions",{}).items(),key=lambda pair:pair[1]["state"]=="pending")
                for key, record in questions:
                    if not record.get("released"):
                        try:
                            advance_question(self.cfg,self.store,key)
                        except (ValueError,OSError,RuntimeError,subprocess.SubprocessError) as error:
                            print("Owner Alert pending",key,fault(error),file=sys.stderr,flush=True)

    def poll(self):
        if "governorSigningKey" not in self.cfg or time.monotonic() < self.next_at:
            return
        if self.future is not None:
            if not self.future.done():
                return
            try:
                self.future.result()
            except Exception as error:
                print("Review adjudication pending",fault(error),file=sys.stderr,flush=True)
        self.next_at = time.monotonic()+15
        self.future = self.pool.submit(self.run)

    def close(self):
        self.pool.shutdown(wait=True)
