"""Keep an issue architect and its bounded command mailbox alive across specialist turns."""
import copy
import hashlib
import json
import re
from pathlib import Path
import subprocess
import sys
import time

from .authority import canonical
from .broker import CapacityFull
from .admission import FilesHeld
from .dispatch import NoSeat,Refused,check_epoch
from .journal import Conflict
from .effects import deliver,send_herdr,team_request
from .harness import launch_argv
from .herdr import helper,launch_info,worker_launch_parent
from .hosted_worker import governed_command
from .inference import provision
from .worker import worker_argv
from .worker_receipts import action_area,granted_launch,issue_grant
from .seat_yield import fault


def intake_blocks_member(state,issue):
    if not state.get("taskIntakePaused"):
        return False
    key=state.get("issueTeams",{}).get(str(issue))
    lead=state["actions"].get(key,{})
    return not (key and (team_request.get() or {}).get("lead")==key and
                lead.get("epoch")==state["epoch"] and lead.get("status")=="acknowledged")


def admit_team(channel,state,issue,epoch):
    check_epoch(state,epoch)
    if not channel.enabled() or (state.get("owner") or {}).get("machine")!=channel.cfg["machine"]:
        raise Refused("team assignment lost its project Director")
    task=state.get("tasks",{}).get(str(issue),{})
    prior=state.get("migrationInventory",{}).get(str(issue),{})
    if not task.get("scope_evidence") and prior.get("next")!="resume-existing-pr":
        raise Refused("team assignment requires a selected issue")
    from .owner_park import parked
    if not task and parked(prior):
        if prior["ownerDecision"].get("governor"):
            raise Refused("existing PR waits for the Governor's ruling on its stop: no team is assigned meanwhile")
        raise Refused("existing PR waits for its owner: its turn budget is used up")
    from .owner_stop import parked as task_parked
    if task_parked(task):
        raise Refused("Task waits for its owner: its team was released")
    previous=state["actions"].get(state.get("issueTeams",{}).get(str(issue)),{})
    if (str(issue) in state.get("landedTasks",{}) or task.get("stage")=="done" or
            (task.get("stage")=="complete" and (previous.get("epoch")!=epoch or previous.get("readyReceipt")))):
        raise Refused("issue delivery already finished")
    key=hashlib.sha256(canonical([state["project"],epoch,issue,"issue-team"])).hexdigest()
    if state.get("taskIntakePaused") and (not previous or previous.get("readyReceipt")):
        raise Refused("new team assignment is paused")
    returned=None
    if not previous:
        # A Task sent back to the backlog lost its pointer but not its settled lead: it is selected again under a new key.
        while (state["actions"].get(key) or {}).get("status")=="settled":
            key=hashlib.sha256(canonical([key,"re-registered"])).hexdigest()
    if previous.get("epoch")==epoch:
        key=previous["id"]
        if previous.get("status")=="settled" and previous.get("disposition")=="not-delivered":
            returned=previous.get("trainDrop")
            key=hashlib.sha256(canonical([key,"transport-retry"])).hexdigest()
        if previous.get("status")=="settled" and previous.get("disposition")=="interrupted":
            key=hashlib.sha256(canonical([key,"replace-exited-lead"])).hexdigest()
        if previous.get("status")=="settled" and previous.get("disposition")=="owner-decision":
            # The owner resumed a parked PR: a new team takes the head that ended the park.
            key=hashlib.sha256(canonical([key,"owner-resumed",prior.get("head")])).hexdigest()
        if previous.get("readyReceipt"):
            from .review_repair import rejection_for_assignment
            rejection=rejection_for_assignment(state,dict(prior,issue=issue))
            if rejection:
                returned=hashlib.sha256(canonical(rejection)).hexdigest()
                if returned!=previous.get("trainDrop"):
                    key=hashlib.sha256(canonical([key,returned])).hexdigest()
    from .base_merge import team_key
    key=team_key(task,previous,key)
    existing=state["actions"].get(key)
    if existing is None or (existing["status"]=="reserved" and existing.get("transport")=="not-sent"):
        if channel.broker.capacity:
            from .director import occupied_issues
            limit,observed=channel.broker.capacity()
            from .director import require_slot,seat_held
            occupied=occupied_issues(state,observed)
            if not seat_held(state,issue,observed):
                # Earlier work of this issue is no seat: a lead for it is admitted like any other new team.
                occupied=occupied-{issue}
            from .dispatch_wait import seat_refusal
            held=seat_refusal(channel,state,issue)
            if held:
                raise held
            require_slot(state,occupied,limit,issue)
            from .queue_first import seat_line,say as said_once
            try:
                line=seat_line(state,issue)
            except (KeyError,TypeError,ValueError):
                line=None
            if line:
                said_once(("seat",issue,line),line)
        # The lead being admitted takes the slot the Task waited for.
        for waited in (task,prior):
            waited.pop("slotWait",None)
            waited.pop("slotResumed",None)
        verify_iteration=getattr(channel.broker,"check_iteration",None)
        if verify_iteration:
            verify_iteration(issue)
        from .directions import require_released
        if task.get("stage"):
            require_released(state,issue,task["stage"])
    if existing is None:
        state["actions"][key]=dict(id=key,epoch=epoch,issue=issue,stage="issue-team",
                                   cause="issue-assignment",ordinal=1,status="reserved")
        target=channel.cfg.get("targets",{}).get("refinement",{})
        if target:
            state["actions"][key]["assignedAgent"]={field:target[field] for field in ("harness","model") if field in target}
        if returned:
            state["actions"][key]["trainDrop"]=returned
        if previous.get("disposition")=="interrupted":
            for field in ("reviewVerdict","criterionRejection","qaRecheck","trainDrop"):
                if field in previous:
                    state["actions"][key][field]=previous[field]
        state.setdefault("issueTeams",{})[str(issue)]=key
    return state["actions"][key]


def assign(channel,issue,state):
    cfg=channel.cfg
    def send(action):
        _,live=channel.store.read()
        if not channel.enabled() or live["owner"]!=state["owner"] or live["epoch"]!=action["epoch"]:
            raise Refused("architect launch lost its project owner")
        from .config import project_binding
        from .task_source import prepare_source,materialize_source
        from .workspace import checkout,mount_checkout
        from .pull_review import task_evidence
        prior=live.get("migrationInventory",{}).get(str(issue),{})
        if prior.get("pr"):
            binding=project_binding(cfg["worktree"])
            pin=dict(revision=prior["head"],ref=f"refs/pull/{prior['pr']}/head")
            criteria=[row["text"] for row in task_evidence(binding,issue,prior["pr"],pin["revision"])["criteria"]]
            source=materialize_source(cfg,pin)
        else:
            criteria=live["tasks"][str(issue)]["criteria"]
            if cfg.get("automaticSources"):
                pin=prepare_source(cfg,live,issue,project_binding(cfg["worktree"]))
                source=materialize_source(cfg,pin)
            else:
                from .worker_receipts import source_for
                source=source_for(cfg,live,issue)
        target=checkout(cfg["checkoutRoot"],source["repository"],cfg["project"],action["id"],source["revision"],writable=False)
        area=target.parent
        spec=cfg["targets"]["refinement"]
        if "assignedAgent" in action:
            spec=dict(spec,**action["assignedAgent"])
        brief=(f"You own the delivery team for issue #{issue} until the PR is ready. "
               "Use the workspace tool. Acknowledge with /run/process-grant/process-worker ack. "
               "Run /run/process-kit/bin/process-director resume to read your issue status and available role. "
               "Coordinate each handoff with /run/process-kit/bin/process-director dispatch-role "
               f"{issue} <role>. If the reply contains assignment, perform that stage yourself. Read its "
               "instructions file and use its grant, outbox and checkout for every stage command. "
               "Read returned evidence, route fixes to development and the corrected head "
               "back to independent QA. Nobody answers questions in this terminal. Send every rejection to "
               "development again until the broker itself returns route-owner-decision; never hold for a decision "
               "the broker has not asked for. A product question a worker files stops this Task until the product owner "
               "answers it: never continue on its recommended default. When waiting for a worker, finish this response and stay available "
               "for the broker's resume message. Never declare a result for a specialist.")
        from .seat_yield import brief_note
        brief+=brief_note(live,issue,cfg)
        from .question_hold import answers_for
        for text in answers_for(cfg,live,issue):
            brief+="\nBinding owner instruction: "+text
        if answers_for(cfg,live,issue):
            from .question_hold import scope_note
            brief+="\n"+scope_note(live,issue)
        args=launch_argv(spec["harness"],spec["role"],brief,spec.get("model"))
        image=cfg["workerImage"]
        worker=(provision(area,cfg["project"],action["id"],image,args,spec) if "localInference" in spec
                else worker_argv(image,args,terminal=True))
        worker=mount_checkout(worker,image,target,writable=False)
        worker=issue_grant(cfg,action,worker,criteria=criteria)
        replies=area/"grant"/"team-replies"
        replies.mkdir(mode=0o755,exist_ok=True)
        pos=worker.index(image)
        stage_out=area/"stage-out"
        stage_out.mkdir(mode=0o755,exist_ok=True)
        worker[pos:pos]=["--mount",f"type=bind,source={stage_out},target=/run/team-stage-out",
                         "--env=PROCESS_DIRECTOR_REQUESTS=/run/process-outbox",
                         "--env=PROCESS_ISSUE_TEAM_MAILBOX=1",
                         "--env=PROCESS_DIRECTOR_REPLIES=/run/process-grant/team-replies"]
        worker=governed_command(spec,worker,image,area/"grant")
        from .tab_names import worker_name
        with granted_launch(area,cfg["project"],action["id"]):
            return send_herdr(helper(live["owner"]["terminal"],worker_name(spec["role"],issue,action["id"],"architect-"+action["id"][:20]),
                             cfg["worktree"],action["id"],worker,project=cfg["project"],issue=issue,role=spec["role"]))
    action=deliver(channel.store,issue,"issue-team","issue-assignment",state["epoch"],channel.team_transport or send,
                   admit=lambda current,n,stage,cause,epoch:admit_team(channel,current,n,epoch))
    if isinstance(action,dict) and action.get("status")=="settled":
        from .queue_first import say as said_once
        said_once(("settled-lead",issue,action["id"]),f"Task #{issue} was handed a settled lead ({action.get('disposition')}): no lead was launched for it.")
    return action


def member_request(channel,area,state,lead,packet):
    issue=lead["issue"]
    if (lead["epoch"]!=state["epoch"] or lead["status"]!="acknowledged" or not channel.enabled()
            or state.get("issueTeams",{}).get(str(issue))!=lead["id"]
            or (state.get("owner") or {}).get("machine")!=channel.cfg["machine"]):
        raise Refused("only the current issue architect can coordinate delivery")
    if packet["operation"]=="resume":
        status=team_status(channel,state,issue)
        status["feedback"]=team_feedback(channel.cfg,[a for a in state["actions"].values() if a.get("issue")==issue])
        return status
    if packet["operation"]=="amend-plan-scope" and packet.get("issue")==issue:
        from .scope_amendment import decide
        return decide(channel,area,state,lead,packet)
    if packet["operation"]!="dispatch-role" or packet.get("issue")!=issue:
        raise Refused("architect mailbox is limited to its own issue")
    context=dict(lead=lead["id"],nonce=packet["nonce"])
    if str(issue) in state.get("tasks",{}):
        status=team_status(channel,state,issue)
        if status["selfStage"]:
            context["selfStage"]=status["stage"]
    token=team_request.set(context)
    try:
        if str(issue) in state.get("tasks",{}) and status["stage"]=="security":
            if packet.get("role")!=status["role"]:
                raise Refused("published security review requires the configured security role")
            result=delegate_security(channel,state,issue)
        else:
            from .lead_calls import record
            try:
                result=channel.dispatch_member(area,packet,state)
            except Refused as refused:
                record(area,packet,error=refused)
                raise
            record(area,packet,result=result)
        if result.get("next") in {"await-existing-pr-ci","await-existing-pr-ci-correction"}:
            from .worker_receipts import publish_grant_reply
            publish_grant_reply(area/"waiting-ci",dict(pr=result["pr"],head=result["head"],nonce=packet["nonce"]))
        elif area is not None:
            (area/"waiting-ci").unlink(missing_ok=True)
        if result.get("architectRequest",{}).get("selfStage"):
            return dict(result,assignment=stage_packet(result["id"]))
        return result
    finally:
        team_request.reset(token)


class AssignmentMoved(Refused):
    """The Task's published head changed while its security review was being dispatched."""


def delegate_security(channel,state,issue):
    from .dispatch import LaunchWaits
    """Dispatch the security review of the head published now. What the process writes to the Task meanwhile (its
    completion check, the review it records, a seat given up) is no change of the assignment; a new published head is:
    the dispatch is then made again for that head, from the Task as it is now."""
    for attempt in range(3):
        try:
            return _delegate_security(channel,state,issue)
        except LaunchWaits as waiting:
            # The last launches of the review failed before a worker started: the same dispatch is made again after
            # the wait (dispatch.launch_wait), which is no refusal of the lead's step and no case for the Governor.
            return dict(issue=issue,stage="security",head=state["tasks"][str(issue)]["publication"]["head"],
                        next="await-security-launch",reason=" ".join(str(waiting).split())[:300])
        except AssignmentMoved:
            _,state=channel.store.read()
            if attempt==2 or str(issue) not in state.get("tasks",{}):
                raise Refused("published security assignment changed")


def _delegate_security(channel,state,issue):
    from .config import project_binding
    from .reviewer_launch import run_task_security
    cfg=channel.cfg
    task=state["tasks"][str(issue)]
    def assignment(record):
        return (record.get("stage"),(record.get("publication") or {}).get("pr"),(record.get("publication") or {}).get("head"))
    def fence():
        _,current=channel.store.read()
        if not channel.enabled() or current["owner"]!=state["owner"] or current["epoch"]!=state["epoch"]:
            raise Refused("published security assignment changed")
        now=current["tasks"].get(str(issue))
        if now is None or assignment(now)[:2]!=assignment(task)[:2]:
            raise Refused("published security assignment changed")
        if assignment(now)!=assignment(task):
            raise AssignmentMoved("published head changed")
    head=task["publication"]["head"]
    before=set(state.get("stages",{}).get(f"{issue}/security",[]))
    run_task_security(cfg,channel.store,channel.broker.capacity,channel.enabled,project_binding(cfg["worktree"]),
                      state,issue,Path(cfg["witness"]).with_suffix(".pr-evidence"),fence)
    result=dict(issue=issue,stage="security",head=head)
    # The review it reserved is named in the answer: the process that sent this dispatch for an idle lead reads the
    # turn from it, and without one it said "answered without a turn" of a review that was out.
    _,current=channel.store.read()
    turns=[key for key in (current or {}).get("stages",{}).get(f"{issue}/security",[])
           if key not in before and (current["actions"].get(key) or {}).get("head")==head]
    if turns:
        result.update(id=turns[-1],sentNow=True)
    return result


def performs_in_lead(targets,stage,lane):
    if stage=="qa":
        return lane=="Trivial"
    # A project that registers no such target runs the stage in its own worker; the lead path never fails on it.
    return stage in {"refinement","completion"} and stage in targets and "refinement" in targets and all(
        targets[stage].get(field)==targets["refinement"].get(field) for field in ("role","harness","model"))


def stage_packet(receipt):
    base="/run/process-grant/team-stages/"+receipt
    return dict(workspace=base+"/checkout",grant=base+"/grant",outbox="/run/team-stage-out/"+receipt,
                instructions=base+"/brief.txt")


def attach_stage(lead_area,stage_area,receipt,brief):
    """The parent mounts grant read-only. Only receipt-specific output is writable by the worker UID."""
    shared=lead_area/"grant/team-stages"/receipt
    shared.mkdir(mode=0o755,parents=True)
    for name in ("grant","checkout"):
        original=stage_area/name
        original.rename(shared/name)
        original.symlink_to(shared/name,target_is_directory=True)
    out=stage_area/"outbox"
    assigned=lead_area/"stage-out"/receipt
    out.rename(assigned)
    out.symlink_to(assigned,target_is_directory=True)
    packet=stage_packet(receipt)
    (shared/"brief.txt").write_text(brief.replace("/run/process-grant",packet["grant"])+
        "\nRun this shell setup before work in this assignment:\nexport PROCESS_WORKER_GRANT="+packet["grant"]+
        " PROCESS_WORKER_OUTBOX="+packet["outbox"]+" GIT_CONFIG_COUNT=2 GIT_CONFIG_KEY_1=safe.directory"+
        " GIT_CONFIG_VALUE_1="+packet["workspace"]+"\ncd "+packet["workspace"]+"\n")
    (stage_area/"attached-in-lead").touch(mode=0o600)
    return packet


def base_conflict(entry):
    """Whether this existing PR's measured head conflicts with the default branch."""
    return (entry.get("next")=="resume-existing-pr" and (entry.get("delivery") or {}).get("mergeable")=="CONFLICTING")


LEDGER_QA=dict(ledger=True,status="settled",disposition="approved")


def adopted_qa(state,issue,prior):
    """The evidence that QA is done on this existing PR head, or None: its approved QA turn, or LEDGER_QA when the
    Task's own ledger verifies every criterion on this exact head and no QA turn judged it (evidence from before the
    journal). It is the rule the QA dispatch applies, read by every place that asks whether QA is still owed."""
    recheck=adopted_qa_recheck(state,issue,prior)
    listed=state.get("stages",{}).get(f"{issue}/qa",[])
    judged=[row for key,row in state.get("actions",{}).items()
            if (key in listed or (row.get("issue")==issue and row.get("stage")=="qa"))
            and (row.get("existingPr"),row.get("inputHead"))==(prior.get("pr"),prior.get("head"))
            and row.get("disposition")!="interrupted"]
    for row in judged:
        if row["status"]=="settled" and row.get("disposition")=="approved" and (not recheck or row.get("recheckVerdict")==recheck):
            return row
    delivery=prior.get("delivery") or {}
    if not judged and not recheck and delivery.get("missingQa")==[] and delivery.get("qaWithoutExactHead")==[]:
        return LEDGER_QA
    return None


def existing_stage(state,issue,prior):
    """(the stage this existing PR head needs next, whether that is answering review comments). One order for the
    lead's status and for the park of a used-up stage: a rejection, a base conflict, a head that does not conform,
    review comments, then QA, security and the completion the process verifies."""
    from .review_repair import merge_referred,owed_threads,rejection_for_assignment,thread_turn_due
    qa=adopted_qa(state,issue,prior)
    if rejection_for_assignment(state,dict(prior,issue=issue)) or rejected_criterion(state,issue,prior):
        return "development",False
    if base_conflict(prior) and not (merge_referred(state,issue,prior) and thread_turn_due(state,issue,prior)):
        # Nothing is reviewed on a head that no longer merges with the default branch. A merge its developer
        # referred to the owner waits for the owner, and the head's review comments are answered meanwhile.
        return "development",False
    if qa and (gate:=prior.get("planGate") or {}).get("approved") and gate.get("scope") and gate.get("conforms") is False:
        return "conformance",False
    if owed_threads(state,issue,prior):
        # Review comments nobody resolved are the developer's to answer at whatever stage the head is in: QA
        # and security then run once, on the head that answers them.
        return "development",True
    from .migration_completion import owed_security
    return ("security" if qa and owed_security(prior) else "await-publication-verification" if qa else "qa"),False


def team_status(channel,state,issue):
    from .director_channel import correction_for_head
    from .workflow import draft_cause
    from .review_repair import rejection_for_assignment
    task=state.get("tasks",{}).get(str(issue),{})
    prior=state.get("migrationInventory",{}).get(str(issue),{})
    answering=False
    rows=[a for a in state["actions"].values() if a["issue"]==issue and a["stage"]!="issue-team"]
    from .workflow import advance_held
    if task:
        # The stage this Task stands at is the first one with no verdict on its delivered head: read from a copy, so
        # the lead is never named a stage that the dispatch's admission (which advances the same way) would refuse.
        task=copy.deepcopy(task)
        advance_held(state,issue,task)
    stage=task.get("stage")
    if stage=="verify-task-completion" and (task.get("completionCheck") or {}).get("next")=="review-task-security":
        stage="security"
    if task and draft_cause(state,issue):
        stage="refinement"
    elif task and (stage=="recover-development" or (not task.get("active") and correction_for_head(state,issue,task))):
        stage="development"
    elif not task and prior.get("pr"):
        stage,answering=existing_stage(state,issue,prior)
    from .scope_intake import delivery_lane
    lane=delivery_lane(channel.cfg,task) if stage=="qa" and task else None
    local=bool(task and performs_in_lead(channel.cfg["targets"],stage,lane))
    target="refinement" if local else stage
    active=state["actions"].get(task.get("active"),{})
    own=stage_packet(active["id"]) if active.get("architectRequest",{}).get("selfStage") else None
    from .context import stop_guidance
    publication=task.get("publication") or prior
    artifact=state["actions"].get(task.get("artifact"),{})
    role=channel.cfg["targets"].get(target,{}).get("role")
    next_action=stop_guidance(state,issue)
    if not task and stage=="development" and rejected_criterion(state,issue,prior):
        from .dispatch import exhausted_stages
        if exhausted_stages(state,prior.get("registration",{}),issue,["development"]):
            stage,role="owner-decision",None
            next_action=dict(next="route-owner-decision",issue=issue,head=prior["head"],
                             stage="development",reason="development turn budget exhausted")
    if not next_action and not answering and not task and stage=="development" and base_conflict(prior) and not (
            rejection_for_assignment(state,dict(prior,issue=issue)) or rejected_criterion(state,issue,prior)):
        next_action=dict(next="correct-existing-pr-base",issue=issue,pr=prior["pr"],head=prior["head"],role=role,
                         reason=f"PR #{prior['pr']} no longer merges with the default branch. Dispatch development with "
                                f"process-director dispatch-role {issue} {role}: the developer resolves the merge the "
                                "process prepared, and QA, security and delivery review then run on the corrected head.")
    if not next_action and answering:
        next_action=dict(next="correct-existing-pr-threads",issue=issue,pr=prior["pr"],head=prior["head"],role=role,
                         reason=f"PR #{prior['pr']} has review comments nobody resolved. Dispatch development with "
                                f"process-director dispatch-role {issue} {role}: the developer corrects or answers each "
                                "comment in one commit, QA and security then run on that head, and the process "
                                "resolves each corrected comment and posts the reason on each of the others itself.")
    if (not next_action and stage in {"await-publication-verification","security"} and not task
            and prior.get("completionCheck",{}).get("next")=="resolve-existing-pr-gates"):
        next_action=prior["completionCheck"]
        if stage=="security" and role:
            # The lead is told what to send, not only that gates failed: the security review is its step.
            next_action=dict(next_action,reason=(
                f"PR #{prior['pr']} is QA-approved on {str(prior.get('head'))[:12]} and its completion fails "
                f"{', '.join(next_action.get('failed',[]))}. Dispatch the security review of this head now with "
                f"process-director dispatch-role {issue} {role}. The process publishes its verdict and measures the "
                "completion again."))
    refusal=prior.get("verificationRefusal") or {}
    from .migration_completion import REFUSALS
    if (not next_action and not task and stage=="await-publication-verification" and refusal.get("count",0)>=REFUSALS
            and refusal.get("head")==prior.get("head")):
        next_action=dict(next="resolve-existing-pr-verification",issue=issue,pr=prior.get("pr"),head=prior.get("head"),
                         reason=f"The process could not verify PR #{prior.get('pr')} for completion {REFUSALS} times: "
                                f"{refusal['reason']}. Read it, correct what it names on the Task or the PR, or report it "
                                "to the Director as a blocker; the process measures the PR again by itself.")
    returned=None if next_action or task or stage!="await-publication-verification" else returned_review(state,issue,prior)
    if returned:
        spent=returned["spent"]
        next_action=dict(next="await-process-defect-repair" if spent else "await-delivery-review",issue=issue,
                         pr=prior.get("pr"),head=prior.get("head"),review=returned["action"],
                         reason=(f"The delivery review of PR #{prior.get('pr')} at {str(prior.get('head'))[:12]} said Not Ready "
                                 "although every criterion passed: it named a delivery gate, not a correction. "+
                                 ("The process measured the gates again and ran the review again, and it still says Not "
                                  "Ready: that is a defect in the process and is logged as one. " if spent else
                                  "The process measures the gates again and runs the review again by itself at the next "
                                  "hourly review. ")+
                                 "Nothing is owed by you: do not dispatch development or QA for it."))
    from .workflow import carried_review
    carried=carried_review(state,issue,task) if task else None
    if not next_action and carried:
        names=", ".join(sorted(row["check"] for row in carried["checks"] if row.get("check"))) or "the check the last review asked for"
        next_action=dict(next="dispatch-review-of-delivered-head",issue=issue,stage=carried["stage"],head=carried["head"],
                         unverifiedChecks=carried["checks"],
                         reason=f"The developer's worker could not run {names} and it delivered no further change. "
                                f"Dispatch {carried['stage']} on this head now; do not dispatch development. The reviewer "
                                "is told which check was not shown.")
    disputed=task.get("disputedReview") if task else None
    if not next_action and disputed and not task.get("active") and disputed.get("stage")==task.get("stage"):
        next_action=dict(next="dispatch-review-of-delivered-head",issue=issue,stage=disputed["stage"],head=disputed["head"],
                         reason="The developer answered the last finding without a code change. Dispatch "
                                f"{disputed['stage']} on this head now; do not dispatch development. The reviewer "
                                "receives the finding and the developer's response.")
    from .workflow import dispute_pending
    if not next_action and task and not task.get("active") and dispute_pending(task) and task.get("stage")==stage:
        next_action=dict(next="await-dispute-ruling",issue=issue,stage=stage,head=task["disputeCase"].get("head"),
                         reason="The finding was rejected twice on this head and the developer disputes it: the Governor "
                                "rules on it. Nothing is owed by you; do not dispatch development or "+stage+".")
    if not next_action and task and stage=="conformance":
        next_action=risk_step(state,task,issue,role)
    from .base_merge import lead_step
    if not next_action and task and stage=="development":
        next_action=lead_step(task,issue,role)
    if not next_action and task and stage=="development":
        from .gate_findings import lead_step as finding_step
        next_action=finding_step(channel.cfg,task,issue,role)
    if not next_action and stage=="development" and not task.get("active") and (task.get("launchAdmission") or {}).get("requiresStart"):
        next_action=development_handoff(task,issue,role)
    if (next_action and task and stage=="development" and not task.get("active") and next_action.get("next")=="dispatch-role"
            and (next_action.get("gateFinding") or next_action.get("baseMerge")) and admission_wait(channel,state,issue,stage,role)):
        # A gate's or a merge's correction is a step the lead is told to take only when the dispatch is admitted: when
        # it is refused the lead is told what is owed and by whom (the wait below), never a dispatch it would be refused.
        next_action=None
    return dict(issue=issue,stage=stage,role=role,
                nextAction=next_action,wait=admission_wait(channel,state,issue,stage,role) if not next_action else None,
                selfStage=local,assignment=own,reviewVerdict=(state["actions"].get(
                    state.get("issueTeams",{}).get(str(issue)),{})).get("reviewVerdict"),
                pr=publication.get("pr"),head=publication.get("head") or artifact.get("head"),
                criteria=task.get("criteria") or granted_criteria(channel.cfg,state,issue,rows),
                actions=[{k:a[k] for k in ("id","stage","status","disposition","terminal","inputHead","head","finding")
                          if k in a} for a in rows])


def admission_wait(channel,state,issue,stage,role):
    """What the Task waits for when the dispatch this status would name is refused by the dispatch's own admission, or
    None when the dispatch is admitted (or no dispatch is named). The lead is not asked for a step it would be refused:
    it is told what is owed and by whom. The refusal is read from director_channel.dispatch_refusal, which runs
    workflow.authorize_stage, the rule the router's stage was chosen with."""
    task=state.get("tasks",{}).get(str(issue))
    if not task or task.get("active") or not role or stage not in channel.cfg.get("targets",{}):
        return None
    from .director_channel import dispatch_refusal
    refused=dispatch_refusal(channel,state,issue,stage)
    if not refused:
        return None
    if "restore-readiness-evidence" in refused:
        owed_by,owed="the process","it reads the Task's readiness evidence again on its next pass"
    elif "Governor" in refused:
        owed_by,owed="the Governor","its ruling on the disputed finding"
    elif "belongs to another task head" in refused:
        owed_by,owed="the process","to answer the gate correction by the head development delivered, or to measure the gate again"
    elif "review receipt" in refused:
        owed_by,owed="the process","its correction or dispute of the head's rejecting verdict"
    elif (overlap:=re.search(r"write scope overlaps task #(\d+)",refused)):
        # An ordinary wait on the Task that edits the same files: it ends by itself when that Task leaves development.
        return dict(next="await-admission",issue=issue,stage=stage,owedBy=f"Task #{overlap.group(1)}",
                    owed="its work to leave the files this Task writes",refusal=refused,fileHolder=int(overlap.group(1)),
                    reason=f"waits for Task #{overlap.group(1)}, whose work writes the same files. Nothing is owed by you: "
                           f"do not dispatch {stage}.")
    else:
        owed_by,owed="the process","the hold named here to lift"
    return dict(next="await-admission",issue=issue,stage=stage,owedBy=owed_by,owed=owed,refusal=refused,
                reason=f"dispatching {stage} is refused ({refused}); {owed_by} owes {owed}. Nothing is owed by you: do "
                       f"not dispatch {stage}.")


def granted_criteria(cfg,state,issue,rows):
    """The criteria of a Task the process holds no record of, as an adopted pull request's Task: those its lead was
    granted, else those its last delegated worker was given."""
    from .worker_receipts import action_area
    lead=state.get("issueTeams",{}).get(str(issue))
    try:
        found=json.loads((action_area(cfg,lead)/"grant/criteria.json").read_text())
        if isinstance(found,list) and found and all(isinstance(text,str) for text in found):
            return found
    except (OSError,ValueError,KeyError,TypeError,RuntimeError):
        pass
    return next((row["criteria"] for row in reversed(rows) if row.get("criteria")),[])


def development_handoff(task,issue,role):
    plan=task.get("approvedPlan")
    if plan and (task.get("started") or {}).get("plan")==plan:
        return dict(next="dispatch-role",issue=issue,role=role,approvedPlan=plan)
    return dict(next="await-task-start",issue=issue,approvedPlan=plan)


def team_feedback(cfg,rows):
    from .plans import read_plan
    from .worker_receipts import load_review
    failures=[row for row in rows if row.get("status")=="settled" and
              row.get("disposition") in {"revision-required","exhausted"}]
    if not failures:
        return None
    latest=max(failures,key=lambda row:(row.get("settledAt",0),row.get("reservedAt",0)))
    if latest.get("finding"):
        return load_review(cfg,latest)
    if latest.get("adoptedConformance") and latest.get("assessment"):
        return json.loads(read_plan(Path(cfg["witness"]).with_suffix(".native-reviews"),latest["assessment"]))
    if latest.get("existingPr") and latest.get("assessment"):
        return json.loads(read_plan(Path(cfg["witness"]).with_suffix(".qa-evidence"),latest["assessment"]))


def adopted_qa_recheck(state,issue,pull):
    history=state["stages"].get(f"{issue}/qa",[])
    if history:
        latest=state["actions"][history[-1]]
        if (latest.get("status")=="settled" and latest.get("qaFollowup")=="recheck" and
                (latest.get("existingPr"),latest.get("inputHead"))==(pull.get("pr"),pull.get("head"))):
            return latest["id"]
    lead=state["actions"].get(state.get("issueTeams",{}).get(str(issue)),{})
    verdict=lead.get("reviewVerdict") or {}
    if (lead.get("qaRecheck") and lead["qaRecheck"]==verdict.get("action") and
            (verdict.get("pr"),verdict.get("head"))==(pull.get("pr"),pull.get("head"))):
        return lead["qaRecheck"]
    if history and (latest.get("existingPr"),latest.get("inputHead"))==(pull.get("pr"),pull.get("head")):
        return latest.get("recheckVerdict")


def rejected_qa(state,issue,pull):
    history=state["stages"].get(f"{issue}/qa",[])
    if history:
        verdict=state["actions"][history[-1]]
        if (verdict.get("existingPr")==pull.get("pr") and verdict.get("inputHead")==pull.get("head")
                and verdict.get("status")=="settled" and verdict.get("disposition")=="revision-required"
                and verdict.get("assessment") and verdict.get("qaFollowup")!="recheck"):
            return verdict


def rejected_criterion(state,issue,pull):
    native_id=state.get("nativeReviewWorkers",{}).get(f"{issue}/conformance")
    native=state["actions"].get(native_id,{})
    pinned=native.get("adoptedConformance") or {}
    gate=pull.get("planGate") or {}
    if (pinned and native.get("epoch")==state["epoch"] and native.get("status")=="settled"
            and native.get("disposition") in {"revision-required","exhausted"} and native.get("assessment")
            and (pinned["pr"],pinned["head"],pinned["plan"],pinned["candidate"])==
                (pull["pr"],pull["head"],gate.get("plan"),gate.get("diff"))):
        return native
    lead=state["actions"].get(state.get("issueTeams",{}).get(str(issue)),{})
    verdict=lead.get("reviewVerdict",{})
    if (lead.get("criterionRejection") and lead["criterionRejection"]==verdict.get("action")
            and (verdict["pr"],verdict["head"])==(pull["pr"],pull["head"])):
        return state["actions"][verdict["action"]]
    return failed_security(state,pull) or rejected_qa(state,issue,pull)


def failed_security(state,pull):
    """The settled security review that found a blocking problem on this existing PR head."""
    review=pull.get("securityReview") or {}
    action=state["actions"].get(review.get("action"),{})
    if (review.get("verdict")=="fail" and review.get("head")==pull.get("head") and action.get("stage")=="security"
            and action.get("status")=="settled" and action.get("assessment") and action.get("head")==pull.get("head")):
        return action


def delegate_adopted_security(channel,state,issue,*,describe=None):
    """Send an existing PR to the configured security reviewer on the architect's request."""
    from .config import project_binding
    if describe is None:
        from .pull_review import refresh_attribution as describe
    from .reviewer_launch import run_task_security
    cfg=channel.cfg
    entry=state["migrationInventory"][str(issue)]
    def fence():
        _,current=channel.store.read()
        if (not channel.enabled() or current["owner"]!=state["owner"] or current["epoch"]!=state["epoch"]
                or any(current["migrationInventory"].get(str(issue),{}).get(name)!=entry.get(name) for name in ("pr","head"))):
            raise Refused("existing PR security assignment changed")
    binding=project_binding(cfg["worktree"])
    fence()
    # The reviewer is chosen against the measured authorship, which a PR opened before the process never recorded.
    describe(binding,entry["pr"],entry["head"])
    run_task_security(cfg,channel.store,channel.broker.capacity,channel.enabled,binding,
                      state,issue,Path(cfg["witness"]).with_suffix(".pr-evidence"),fence,adopted=entry)
    return dict(issue=issue,stage="security",pr=entry["pr"],head=entry["head"])


def record_team_verdict(state,issue,receipt,*,approved):
    team=state.get("issueTeams",{}).get(str(issue))
    lead=state["actions"].get(team)
    from .review_wait import STOOD_DOWN
    # A lead stood down while its finished Task waited for this review still receives the verdict.
    if not lead or lead["epoch"]!=state["epoch"] or (lead["status"]=="settled" and lead.get("disposition")!=STOOD_DOWN):
        return
    lead["reviewVerdict"]=receipt
    if approved:
        lead.update(status="settled",disposition="approved",readyReceipt=receipt["action"])


def ci_wakeup(channel,area):
    from .config import project_binding
    from .pull_review import inspect_pull,ReviewTargetChanged
    from .worker_receipts import publish_grant_reply
    path=area/"waiting-ci"
    if not path.is_file():
        return None
    wait=json.loads(path.read_bytes())
    now=int(time.time())
    if wait.get("checkAt",0)>now:
        return None
    publish_grant_reply(path,dict(wait,checkAt=now+60))
    try:
        pr=inspect_pull(project_binding(channel.cfg["worktree"]),wait["pr"],wait["head"])
    except ReviewTargetChanged:
        return wait["nonce"]
    if pr["checkRollup"] in {"SUCCESS","FAILURE","ERROR"} and not pr["pendingChecks"]:
        return wait["nonce"]


LEAD_REMINDERS=2
PROCESS_HELD=("route-owner-decision",)


def refused_receipt_step(action):
    """What the lead is told about a worker whose handoff the process keeps refusing for the same reason."""
    reason=str(action["receiptRefusal"].get("reason") or "")
    worker=f"the {action['stage']} worker {action['id'][:12]}"
    if "plan scope" in reason:
        issue=action["issue"]
        named=" ".join("--add "+name for name in (action.get("scopeRefusal") or {}).get("files") or []) or "--add <path> [--add <path> ...]"
        return (f"amend-plan-scope: the process refused the handoff of {worker}: {reason}. Decide it now. If the Task "
                f"needs those files, run process-director amend-plan-scope {issue} {named} "
                "--reason \"<why the criteria need them>\". That records the scope decision, ends the refused turn "
                "without counting it and returns the Task to plan: you then draft the successor plan with the same "
                "criteria and those files in its Scope, dispatch its plan review, and development follows. If the Task "
                f"does not need them, run process-director amend-plan-scope {issue} --revert --reason \"<why>\": the "
                "developer is told to revert those changes and settle again. This is your decision, not the owner's")
    return (f"resolve-refused-handoff: the process refused the handoff of {worker} {action['receiptRefusal']['count']} "
            f"times: {reason}. Read it, have the worker correct what it names and settle again. If it "
            "cannot be corrected, do nothing more: the process stops this turn for a ruling and frees the seat")


def owed_step_of(cfg,state,own):
    """The step of a lead whose own assignment is open in its session. A draft refused for files beyond the recorded
    scope decision names the command that admits them: the lead decides that, nobody else is asked."""
    text=(f"your {own['stage']} assignment {own['id'][:12]} is ready in this session: read "
          f"{stage_packet(own['id'])['instructions']}, carry it out and settle it")
    from .scope_amendment import command,draft_gap
    files=draft_gap(cfg,state,own)
    if files:
        text+=(f". Its settle was refused because the draft adds {', '.join(files)} to the recorded scope decision. You "
               f"are the scope authority for this: if the criteria need them, run {command(own['issue'],files)} now and "
               "settle the draft again; the review count is kept")
    elif own.get("receiptRefusal"):
        # Its own handoff keeps being refused: the lead is told why, as it would be told of a worker's.
        from .refused_handoff import own_step
        return own_step(own)
    return text


def owed_step(channel,state,lead):
    """The step this lead owes its Task, in words, or None while a worker or the process holds the next move."""
    issue=lead["issue"]
    rows=[row for row in state["actions"].values() if row.get("issue")==issue and row.get("epoch")==state.get("epoch")
          and row.get("status") in ("reserved","launched","acknowledged")
          and row.get("stage") not in ("issue-team","backlog-filing")]
    own=[row for row in rows if row.get("architectRequest",{}).get("selfStage") and row.get("terminal")==lead["terminal"]]
    if own:
        return owed_step_of(channel.cfg,state,own[0])
    refused=next((row for row in rows if row.get("receiptRefusal")),None)
    if refused:
        return refused_receipt_step(refused)
    if rows or str(issue) not in state.get("tasks",{}) and not state.get("migrationInventory",{}).get(str(issue)):
        return None
    status=team_status(channel,state,issue)
    step=status["nextAction"]
    stuck=unowned_existing(state,issue,status)
    if stuck:
        # Nothing here is the lead's to do: it is not reminded, and the process says once that the Task cannot move.
        no_admissible_step(issue,status["stage"],None,why=stuck)
        return None
    if step and step.get("next")=="dispatch-role" and not step.get("reason"):
        # The project has started the Task: what the lead owes is the development dispatch itself. It is named as
        # every other dispatch is, with its command, so a reminder says what to run and the process can send it
        # for an idle lead.
        step=None
    if step:
        if step.get("next") in PROCESS_HELD or str(step.get("next","")).startswith("await"):
            return None
        from .admission import file_waits
        if any(number==issue for number,_ in file_waits(state)):
            # Its dispatch waits for files another Task is editing: the process sends it, the lead is not asked again.
            return None
        failed=unstarted_run(state,issue)
        if failed and launch_waits(state,issue):
            # The process allows no launch yet: the lead is not asked for a dispatch it would be refused.
            return None
        text=step["next"]+(": "+" ".join(str(step["reason"]).split()) if step.get("reason") else "")
        if failed:
            # Named with what changed, the step is a new one: a lead that stopped after a refusal is told again.
            last=state["actions"][state["stages"][f"{issue}/development"][-1]]
            text+=(f" (an earlier refusal of this step no longer holds: the last {failed} launches failed before the "
                   f"worker started, none is counted as a turn, and a launch is allowed again since "
                   f"{time.strftime('%H:%M:%SZ',time.gmtime(last.get('settledAt',0)+launch_delay(failed)))})")
        return text
    if status["role"] and status["stage"] in channel.cfg.get("targets",{}):
        wait=status.get("wait")
        if wait:
            # A dispatch the broker would refuse is never asked for: the Task waits, and the wait is named. That it cannot
            # move for long is a defect of the process, said once in the log.
            if not wait.get("fileHolder"):
                no_admissible_step(issue,status["stage"],wait["refusal"])
            return None
        step=f"dispatch {status['stage']} with process-director dispatch-role {issue} {status['role']}"
        task=state.get("tasks",{}).get(str(issue)) or {}
        from .workflow import owed_recheck
        head=(state["actions"].get(owed_recheck(state,issue,task,status["stage"])) or {}).get("head")
        if head and not task.get("active"):
            # Named with its head, the step is a new one: a lead already reminded of a refused dispatch is told again.
            step+=f" ({status['stage']} is open for the corrected head {head[:12]}; an earlier refusal no longer holds)"
        return step
    return None


def risk_step(state,task,issue,role):
    """What the lead is told while its conformance reviewer owes the risk verdict the process asked for, or None."""
    from .workflow import risk_recheck_owed
    delivered=(state["actions"].get(task.get("artifact")) or {}).get("head")
    if task.get("active") or not risk_recheck_owed(task,delivered):
        return None
    named=", ".join(task["riskRecheck"].get("named") or ["files outside the change"])
    return dict(next="dispatch-role",issue=issue,role=role,head=delivered,
                reason=f"the published risk rationale named {named}, which the pull request does not change. Dispatch "
                       f"conformance now for a fresh risk verdict on the same head {str(delivered)[:12]}: this dispatch is "
                       "admitted although the head already has an approved review, an earlier refusal of it no longer "
                       "holds, and it is not charged. Do not dispatch development. The completion check takes the "
                       "verdict and the pull request is reviewed again.")


def unstarted_run(state,issue,stage="development"):
    """How many launches in a row, up to the stage's last, failed before their worker started."""
    from .dispatch import unstarted
    failed=0
    for key in reversed(state.get("stages",{}).get(f"{issue}/{stage}",[])):
        if not unstarted(state["actions"][key]):
            break
        failed+=1
    return failed


def launch_delay(failed):
    from .dispatch import LAUNCH_WAITS
    return LAUNCH_WAITS[min(failed,len(LAUNCH_WAITS))-1]


def launch_waits(state,issue,stage="development",*,clock=None):
    """Whether the stage's next launch still waits after launches that never started."""
    from .dispatch import LaunchWaits,launch_wait
    try:
        launch_wait(state,state.get("stages",{}).get(f"{issue}/{stage}",[]),(clock or time.time)())
    except LaunchWaits:
        return True
    return False


def retry_unstarted_launch(channel,state,lead,*,clock=time.time,merge=None):
    """Launch again, for the lead that asked for it, the developer of a prepared merge whose launch failed before the
    worker started. The lead already decided the dispatch and the failure was the process's: nothing is asked of the
    lead. True when a launch was tried."""
    from .dispatch import unstarted
    from .effects import NotDelivered,team_request
    issue=lead["issue"]
    history=state.get("stages",{}).get(f"{issue}/development",[])
    last=state["actions"].get(history[-1]) if history else None
    asked=(last or {}).get("architectRequest") or {}
    if (not channel.enabled() or lead["status"]!="acknowledged" or not unstarted(last) or not last.get("baseMerge")
            or asked.get("lead")!=lead["id"] or asked.get("selfStage") or last.get("epoch")!=state.get("epoch")
            or state.get("issueTeams",{}).get(str(issue))!=lead["id"] or launch_waits(state,issue,clock=clock)
            or any(row.get("issue")==issue and row.get("status")!="settled" and row.get("stage") not in ("issue-team","backlog-filing")
                   for row in state["actions"].values())):
        return False
    if merge is None:
        from .review_repair import delegate_base_merge as merge
    token=team_request.set(dict(lead=lead["id"],nonce=asked["nonce"]))
    try:
        result=merge(channel,issue)
    except NotDelivered:
        # Recorded with its reason by the delivery itself; the next try waits longer.
        return True
    except Refused as error:
        print(f"Launch for #{issue} not tried again: {' '.join(str(error).split())[:300]}",file=sys.stderr,flush=True)
        return False
    finally:
        team_request.reset(token)
    if result:
        print(f"Launch for #{issue} tried again by the process after {unstarted_run(state,issue)} that never started: "
              f"{str(result.get('id') or result.get('receipt'))[:12]} {result.get('status')}",file=sys.stderr,flush=True)
    return bool(result)


STUCK={}
STUCK_AFTER=300


DISAGREED=set()


def step_disagreement(issue,stage,refused,*,named_by="issue_team.owed_step",refused_by="director_channel.dispatch_error",out=None):
    """Log, at once and once for each reason, that the process named a step and refused that same step, with the
    site that named it and the site that refused it. The two read one rule (workflow.draft_turn names a refinement
    and workflow.authorize_draft admits it; workflow.stage_refusal does the same for every other stage), so this line
    is only ever written for a defect of that rule, and names where to look."""
    key=(issue,stage,refused)
    if key in DISAGREED:
        return False
    DISAGREED.add(key)
    rule="workflow.draft_turn/workflow.authorize_draft" if stage=="refinement" else "workflow.authorize_stage"
    print(f"Step disagreement on Task #{issue}: {named_by} named dispatching {stage} and {refused_by} refused that same "
          f"step ({' '.join(str(refused).split())[:300]}); both read {rule}",file=out or sys.stderr,flush=True)
    return True


def no_admissible_step(issue,stage,refused,*,clock=time.monotonic,out=None,why=None):
    """Log once, after it has stood five minutes, that a Task has no step its lead could take."""
    key=(issue,stage,refused or why)
    first=STUCK.setdefault(key,[clock(),False])
    if first[1] or clock()-first[0]<STUCK_AFTER:
        return False
    first[1]=True
    why=why or (f"dispatching {stage} is refused ({refused}); every other stage is refused because {stage} is the "
                "registered next stage")
    print(f"Task #{issue} has no admissible next step at {stage}: {why}",file=out or sys.stderr,flush=True)
    return True


def returned_review(state,issue,entry):
    """The Not Ready delivery review of this completed existing PR head that failed no criterion, with whether the
    process has used up its own re-runs of it; None when there is none."""
    actions=state.get("actions",{})
    lead=actions.get(state.get("issueTeams",{}).get(str(issue)),{})
    verdict=lead.get("reviewVerdict") or {}
    if ((entry.get("completionCheck") or {}).get("next")!="complete" or verdict.get("status")=="Ready" or not verdict.get("action")
            or (verdict.get("pr"),verdict.get("head"))!=(entry.get("pr"),entry.get("head"))
            or verdict["action"] in (lead.get("criterionRejection"),lead.get("qaRecheck"))):
        return None
    from .delivery_review import RERUNS
    history=state.get("stages",{}).get(f"{issue}/delivery-review",[])
    last=actions.get(history[-1],{}) if history else {}
    spent=(len(entry.get("reviewExtensions",[]))>=RERUNS and last.get("disposition")=="exhausted"
           and last.get("id") not in entry.get("reviewExtensions",[]) and last.get("head")==entry.get("head"))
    return dict(action=verdict["action"],spent=spent)


def unowned_existing(state,issue,status):
    """Why an existing PR that waits on publication verification has no step for anyone, or None while the process
    is measuring it or a gate it failed has an owner."""
    entry=state.get("migrationInventory",{}).get(str(issue)) or {}
    if status.get("stage")!="await-publication-verification" or str(issue) in state.get("tasks",{}) or not entry.get("pr"):
        return None
    check=entry.get("completionCheck") or {}
    if not entry.get("verifyCompletion"):
        from .migration_completion import unmeasured
        return f"PR #{entry['pr']} is QA-approved and its completion is not measured: {unmeasured(entry)}"
    returned=returned_review(state,issue,entry)
    if returned and returned["spent"]:
        return (f"the delivery review of PR #{entry['pr']} at {str(entry.get('head'))[:12]} still says Not Ready for a "
                "delivery gate after the process measured the gates and ran the review again")
    if check.get("next")=="resolve-existing-pr-gates" and check.get("head")==entry.get("head"):
        return (f"PR #{entry['pr']}'s completion fails {', '.join(check.get('failed',[]))} on {str(entry.get('head'))[:12]} "
                "and no role has a step for it")
    return None


def unanswered_request(area):
    """Whether the lead still waits on the broker for a request it sent."""
    return any(not (area/"grant/team-replies"/path.name[len("request-"):]).exists()
               for path in (area/"outbox").glob("request-*"))


LATER_EVERY=1800
LATER_DEFECT=4


def reminder_due(count,last,now):
    """Whether an idle lead is told its owed step again. The first reminders come as soon as it idles; after them
    it is told once every half hour for as long as the step is owed, so a seat is never held in silence."""
    return count<LEAD_REMINDERS or now-last>=LATER_EVERY


def remind_idle_lead(channel,area,state,lead,*,clock=time.time,observe=launch_info,send=None):
    """Tell a lead that sits idle what its Task waits on: twice for each step, then once every half hour while the
    step is still owed. A step is first told in the check where its lead is idle with it, whether the lead was
    seated with it or it appeared later: the lead's time for the step counts from there. A lead is never closed
    here."""
    from .idle_worker import REMIND_AFTER,idle_since
    if not channel.enabled() or lead["status"]!="acknowledged" or unanswered_request(area):
        return False
    if any("releasedAt" not in hold for hold in lead.get("rateHolds",{}).values()):
        return False
    try:
        step=owed_step(channel,state,lead)
    except (KeyError,TypeError,ValueError):
        return False
    if not step:
        return False
    key=hashlib.sha256(step.encode()).hexdigest()[:16]
    record=lead.get("idleReminders") or {}
    count=record.get("count",0) if record.get("step")==key else 0
    now=int(clock())
    if not reminder_due(count,record.get("at",0),now):
        return False
    since=idle_since(lead,observe(lead["id"],worker_launch_parent(state,lead["id"]),channel.cfg["worktree"]))
    # The first delivery of a step does not wait for the idle interval; the reminders after it do.
    if since is None or (count and now-since<REMIND_AFTER):
        return False
    tip,live=channel.store.read()
    current=live["actions"].get(lead["id"],{})
    if (live["epoch"]!=state["epoch"] or live.get("owner")!=state.get("owner") or current.get("status")!="acknowledged"
            or live.get("issueTeams",{}).get(str(lead["issue"]))!=lead["id"]
            or (current.get("idleReminders") or {})!=record):
        return False
    # The reminder is claimed in the journal first, so a restart never repeats it.
    # `first` is when this step was first delivered to this lead: its idle time for the step counts from there
    # (seat_yield.delivered).
    current["idleReminders"]=dict(step=key,count=count+1,at=now,first=record.get("first",record.get("at",now)) if count else now)
    try:
        channel.store.append(tip,live)
    except Conflict:
        return False
    if count+1==LEAD_REMINDERS+LATER_DEFECT:
        print(f"Task #{lead['issue']} lead {lead['id'][:12]} has not acted on its owed step after {count+1} reminders: "
              f"{step[:200]}. This is a defect in the process",file=sys.stderr,flush=True)
    lifted=lifted_refusal(area,step)
    if lifted:
        step+=lifted
    text=(f"resume. Task #{lead['issue']} waits on you: {step}. A request that timed out earlier has been answered "
          "since; run process-director resume for the current state and act on it now.")
    (send or (lambda terminal,text:subprocess.run(["hc","send",terminal,text],check=True,capture_output=True,timeout=15)))(lead["terminal"],text)
    return True


def wake_architect(channel,area,state,lead):
    from .herdr import find_launch,worker_launch_parent
    from .worker_receipts import publish_grant_reply
    receipts=sorted((row["id"],row["status"],row.get("repairPublication")) for row in state["actions"].values()
                    if row.get("architectRequest",{}).get("lead")==lead["id"] and
                    (row["status"]=="settled" or (row["status"]=="launched" and
                     row["architectRequest"].get("selfStage") and row.get("terminal")==lead["terminal"])))
    ci=ci_wakeup(channel,area) if (area/"waiting-ci").is_file() and channel.enabled() else None
    if not receipts and not ci and not lead.get("reviewVerdict"):
        return
    task=state.get("tasks",{}).get(str(lead["issue"]),{})
    started=task.get("started") or {}
    wake=[receipts,lead.get("reviewVerdict"),started,task.get("stage"),(task.get("completionCheck") or {}).get("next")]
    if task.get("reviewRoute") or task.get("reviewPermit"):
        # A ruling on a stopped review, or a permit to review the corrected candidate, is the lead's cue to dispatch.
        wake.append([task.get("reviewRoute"),task.get("reviewPermit")])
    from .workflow import carried_review
    carried=carried_review(state,lead["issue"],task) if task else None
    if carried:
        # A referral carried forward is the lead's cue to dispatch the review of the delivered head.
        wake.append(["carried-review",carried["stage"],carried["receipt"]])
    elif task.get("unverifiedChecks") and not task.get("active"):
        from .director_channel import correction_for_head
        owed=correction_for_head(state,lead["issue"],task)
        if owed:
            # The carried head was rejected after all: the correction is the lead's cue to dispatch development.
            wake.append(["correct-after-carried-review",owed])
    if task.get("disputedReview") or task.get("disputeCase"):
        # A disputed finding's same-head review, and then the Governor's ruling on it, are each the lead's cue.
        wake.append(["dispute",task.get("disputedReview"),task.get("disputeCase")])
    if task.get("baseMerge"):
        # The default branch moved under the delivered head: the merge to resolve is the lead's cue to dispatch.
        wake.append(["base-merge",task["baseMerge"]["digest"],bool(task.get("gateCorrection"))])
    if task.get("trainConflict"):
        # A train left the delivered head out for a conflict with another member: the repair is the lead's cue.
        wake.append(["train-conflict",task["trainConflict"]["digest"],bool(task.get("gateCorrection"))])
    adopted=state.get("migrationInventory",{}).get(str(lead["issue"]),{})
    gate=adopted.get("planGate")
    if gate:
        wake.append(gate)
    if adopted.get("completionCheck"):
        # The gates an existing PR still fails are the architect's next work.
        wake.append(adopted["completionCheck"])
    if adopted.get("pr"):
        # A recorded security verdict opens the lead's next route even when the corrected head has no completion check.
        from .migration_completion import owed_security
        if owed_security(adopted):
            wake.append("security")
        if adopted.get("securityReview"):
            wake.append(adopted["securityReview"])
    if ci:
        wake.append(ci)
    try:
        owed=owed_step(channel,state,lead)
    except (KeyError,TypeError,ValueError):
        # A Task whose next step cannot be read is still woken by the keys above.
        owed=None
    if owed:
        # Whatever the lead owes next is its cue, including a step no key above names.
        wake.append(["owed",owed])
    path=area/("wake-"+hashlib.sha256(canonical(wake)).hexdigest())
    if path.exists() or not channel.enabled():
        return
    _,live=channel.store.read()
    if (live["epoch"]!=state["epoch"] or live["owner"]!=state["owner"] or
            live.get("issueTeams",{}).get(str(lead["issue"]))!=lead["id"] or
            live["actions"][lead["id"]]["status"]!="acknowledged"):
        return
    terminal=find_launch(lead["id"],worker_launch_parent(live,lead["id"]),channel.cfg["worktree"])
    if terminal==lead["terminal"]:
        subprocess.run(["hc","send",terminal,"resume"],check=True,capture_output=True,timeout=15)
        publish_grant_reply(path,receipts)
        if ci:
            (area/"waiting-ci").unlink(missing_ok=True)


def service(channel):
    _,state=channel.store.read()
    for key,job in list(channel.mailbox_jobs.items()):
        if job.done():
            # The same outcome of the same lead is said once, not on every pass.
            said=channel.__dict__.setdefault("mailboxSaid",{})
            if job.exception():
                failed=job.exception()
                # A refusal is worded by the process; any other error is named with what it missed and where.
                text=(fault(failed),str(failed)) if isinstance(failed,(Refused,Conflict)) else (fault(failed),"")
                if said.get(key)!=text:
                    said[key]=text
                    print("Issue architect mailbox",key,*text,file=sys.stderr,flush=True)
            else:
                said.pop(key,None)
            del channel.mailbox_jobs[key]
    for key in (state or {}).get("issueTeams",{}).values():
        lead=state["actions"][key]
        from .review_wait import STOOD_DOWN
        if (lead.get("readyReceipt") or lead.get("disposition") in ("owner-decision",STOOD_DOWN)) and lead["status"]=="settled":
            area=action_area(channel.cfg,key)
            if area.is_dir() and not (area/"received-settle").exists():
                if lead.get("disposition") in ("owner-decision",STOOD_DOWN):
                    # A parked Task leaves no session open: its lead's terminal closes before the grant is released.
                    from .owner_stop import close_lead
                    if not close_lead(channel.cfg,state,lead):
                        continue
                from .worker_receipts import release_worker_grant
                release_worker_grant(area,channel.cfg["project"],key)
                (area/"received-settle").touch(mode=0o600)
            continue
        watching=(lead["status"] in {"launched","acknowledged"} or lead.get("disposition")=="interrupted")
        if lead["epoch"]==state["epoch"] and watching and key not in channel.mailbox_jobs:
            channel.mailbox_jobs[key]=channel.mailboxes.submit(service_lead,channel,state,lead)


def service_lead(channel,state,lead):
    """One lead's minute. Each step is isolated: a read that fails ends only that step, is retried on the next pass and
    counts nothing against the Task for five minutes (read_faults.hold); the same failure past that is said as a
    process defect. No error of one lead stops the leads after it."""
    from .dispatch import transient
    from .read_faults import clear,hold
    issue=lead.get("issue")
    try:
        if reconcile_lead_exit(channel,state,lead) or lead["status"]!="acknowledged":
            return
        area=action_area(channel.cfg,lead["id"])
        for label,step in (("service_request",service_request),("wake_architect",wake_architect)):
            try:
                step(channel,area,state,lead)
                clear(channel,f"Lead {label}",issue)
            except Exception as error:
                if not transient(error):
                    raise
                hold(channel,f"Lead {label}",error,issue=issue)
        _idle_check(channel,area,state,lead)
    except NoSeat:
        # The pull request takes no seat (its review and its train are the process's own): that is the answer, not a fault.
        clear(channel,"Lead service",issue)
    except Exception as error:
        from .seat_yield import fault
        if transient(error):
            hold(channel,"Lead service",error,issue=issue)
            return
        said=channel.__dict__.setdefault("leadFaultSaid",{})
        words=fault(error)
        if isinstance(error,Refused):
            # A refusal is worded where it is raised: its words are said with it, never its class alone. One raised with no
            # words is named by the place that raised it, so the line always carries a reason.
            text=" ".join(str(error).split())[:300]
            if not text:
                import traceback
                frames=[frame for frame in traceback.extract_tb(error.__traceback__) if "/runtime/" in frame.filename]
                text=("raised with no words at %s:%d in %s"%(Path(frames[-1].filename).name,frames[-1].lineno,frames[-1].name)
                      if frames else "raised with no words")
            words+=": "+text
        if said.get(lead["id"])!=words:
            said[lead["id"]]=words
            print(f"Lead service of #{issue} pending: {words}; it is tried again on the next pass",file=sys.stderr,flush=True)
    else:
        clear(channel,"Lead service",issue)


def _idle_check(channel,area,state,lead):
    from .dispatch import transient
    from .read_faults import clear,hold
    checks=channel.__dict__.setdefault("leadIdleChecks",{})
    # A Task that moved (a turn settled, a stage or head changed) is checked in this pass, not up to a minute later: the step
    # it now owes is sent or told to the idle lead at once. The minute is only the pace for a Task that has not moved.
    from .seat_yield import mark
    seen=channel.__dict__.setdefault("leadIdleMarks",{})
    here=mark(state,lead["issue"])
    if seen.get(lead["id"])!=here or time.monotonic()>=checks.get(lead["id"],0):
        seen[lead["id"]]=here
        checks[lead["id"]]=time.monotonic()+60
        from .seat_yield import fault,yield_idle_seat
        said=channel.__dict__.setdefault("leadCheckSaid",{})
        failure=None
        try:
            from .kit_refresh import replace_stale_lead
            if replace_stale_lead(channel,area,state,lead):
                return
            if retry_unstarted_launch(channel,state,lead) or send_waiting_dispatch(channel,area,state,lead):
                return
            if send_owed_dispatch(channel,area,state,lead):
                return
            clear(channel,"Lead minute check",lead["issue"])
        except Exception as error:
            if transient(error) and hold(channel,"Lead minute check",error,issue=lead["issue"]):
                # A read that failed is not a fault of the Task: the seat is not judged on it, the check runs again.
                checks[lead["id"]]=0
                raise
            # An error here must not switch off the idle seat rule for this lead: the seat is judged all the same,
            # and so is a read that has failed the same way for the whole bound.
            failure=fault(error)
        try:
            if yield_idle_seat(channel,area,state,lead,failure=failure):
                said.pop(lead["id"],None)
                return
            if failure is None and remind_idle_lead(channel,area,state,lead):
                print("Idle lead",lead["id"],"reminded",file=sys.stderr,flush=True)
        except Exception as error:
            if transient(error) and hold(channel,"Lead seat check",error,issue=lead["issue"]):
                checks[lead["id"]]=0
                raise
            failure=failure or fault(error)
        if said.get(lead["id"])!=failure:
            # Said once per lead until it changes, with its place.
            if failure:
                print(f"Idle lead check of #{lead['issue']} pending: {failure}. The seat is judged by the idle rule "
                      f"all the same. This is a defect in the process (lead {lead['id'][:12]})",file=sys.stderr,flush=True)
            said[lead["id"]]=failure


def reconcile_lead_exit(channel,state,lead,*,observe=launch_info):
    issue=lead["issue"]
    if not channel.enabled():
        return True
    if lead.get("disposition")=="interrupted":
        assign_or_hold(channel,issue,state)
        return True
    if state.get("tasks",{}).get(str(issue),{}).get("active"):
        return False
    terminal=observe(lead["id"],worker_launch_parent(state,lead["id"]),channel.cfg["worktree"])
    if terminal is not None and (terminal.get("address")!=lead["terminal"] or terminal.get("state")!="finished"):
        return False
    tip,live=channel.store.read()
    if (live.get("owner")!=state["owner"] or live["epoch"]!=lead["epoch"] or not channel.enabled()
            or live.get("issueTeams",{}).get(str(issue))!=lead["id"] or live["actions"][lead["id"]]!=lead
            or live.get("tasks",{}).get(str(issue),{}).get("active")):
        return True
    live["actions"][lead["id"]].update(status="settled",disposition="interrupted")
    channel.store.append(tip,live)
    assign_or_hold(channel,issue,live)
    return True


def assign_or_hold(channel,issue,state):
    """Assign the Task's lead. A lead that cannot be launched (a refusal, a hold, a stop, a read that failed) is said with its
    words and holds the Task back from the free seat: the Task behind it takes the seat in the same pass, and this Task
    keeps its place and is tried again on the next. A seat that is full is no refusal of the Task."""
    from .broker import CapacityFull
    try:
        return channel.assign_team(issue,state)
    except (NoSeat,CapacityFull,Conflict):
        raise
    except (Refused,OSError,ValueError,KeyError,TypeError,RuntimeError,subprocess.SubprocessError) as error:
        from .head_refusal import refuse
        refuse(state,issue,error)
        raise


def change_file_waits(channel,change):
    from .journal import Conflict
    for _ in range(8):
        tip,live=channel.store.read()
        before=json.dumps(live.get("fileWaits",{}),sort_keys=True)
        change(live.setdefault("fileWaits",{}),live)
        if not live["fileWaits"]:
            live.pop("fileWaits")
        if json.dumps(live.get("fileWaits",{}),sort_keys=True)==before:
            return False
        try:
            channel.store.append(tip,live)
            return True
        except Conflict:
            continue
    return False


def queue_file_wait(channel,lead,packet,held,*,clock=time.time):
    """Record a dispatch refused because another Task edits its files. The wait is said once; a repeated refusal
    keeps its place in the order."""
    key=str(lead["issue"])
    def change(waits,live):
        prior=waits.get(key) or {}
        if prior.get("lead")!=lead["id"] or prior.get("role")!=packet.get("role"):
            prior=dict(since=int(clock()))
        waits[key]=dict(prior,lead=lead["id"],role=packet.get("role"),files=held.files,reason=str(held))
    _,before=channel.store.read()
    known=(before.get("fileWaits",{}).get(key) or {})
    change_file_waits(channel,change)
    if (known.get("lead"),known.get("reason"))!=(lead["id"],str(held)):
        print(f"Dispatch for #{key} ({packet.get('role')}) waits for files: {held}. The process sends it when they are free",
              file=sys.stderr,flush=True)


def end_file_wait(channel,issue):
    _,live=channel.store.read()
    if str(issue) in live.get("fileWaits",{}):
        change_file_waits(channel,lambda waits,_:waits.pop(str(issue),None))


HELD_WORDS=("write scope overlaps","write scope reserved","hot-file claim held")


def adopt_refused_wait(channel,area,state,lead,*,clock=time.time):
    """Queue the developer dispatch a lead was last refused for files before refusals were queued, so that the
    process sends it. The developer is the only member whose dispatch claims files. True when one was queued."""
    issue=lead["issue"]
    if area is None or str(issue) in state.get("fileWaits",{}) or lead["status"]!="acknowledged":
        return False
    replies=sorted((path for path in (area/"grant/team-replies").glob("*") if path.is_file()),
                   key=lambda path:path.stat().st_mtime)
    try:
        last=json.loads(replies[-1].read_bytes()) if replies else {}
    except (OSError,ValueError):
        return False
    reason=str((last.get("stop") or {}).get("reason") or "") if isinstance(last,dict) else ""
    marker=area/"file-wait-adopted"
    if (last.get("accepted") is not False or not reason.startswith(HELD_WORDS)
            or (marker.is_file() and marker.read_text()==replies[-1].name)):
        return False
    # One refusal is adopted once: after its dispatch was sent the same reply queues nothing again.
    marker.write_text(replies[-1].name)
    role=channel.cfg["targets"]["development"]["role"]
    queue_file_wait(channel,lead,dict(role=role),FilesHeld(reason,[]),clock=clock)
    return True


OWED_DISPATCH=re.compile(r"dispatch (\S+) with (process-director dispatch-role (\d+) (\S+))$")


def lifted_refusal(area,step):
    """Words for a lead whose last request was refused and whose owed step is a dispatch the process admits now. A
    lead that saw a refusal does not try again on a bare reminder: it is told the refusal no longer applies."""
    found=OWED_DISPATCH.match(step)
    if not found or area is None:
        return ""
    try:
        replies=sorted((path for path in (area/"grant/team-replies").glob("*") if path.is_file()),
                       key=lambda path:path.stat().st_mtime,reverse=True)
    except OSError:
        return ""
    reason=""
    for path in replies[:12]:
        try:
            last=json.loads(path.read_bytes())
        except (OSError,ValueError):
            continue
        if not isinstance(last,dict) or last.get("accepted") and "nextAction" in (last.get("result") or {}):
            # A resume the lead read since changes nothing: the refusal is still the last answer to a dispatch.
            continue
        if last.get("accepted") is False:
            reason=" ".join(str((last.get("stop") or {}).get("reason") or "").split())
        break
    if not reason:
        return ""
    return f". The refusal '{reason[:300]}' no longer applies: run {found.group(2)} now"


# Steps that are one dispatch with its role known: nothing in them is the lead's to decide.
ROLE_NAMED=("dispatch-role","correct-existing-pr-base","correct-existing-pr-threads")


def sent_role(status,step):
    """The role the process dispatches for this step, or None when the step is not one dispatch with a known role.
    Besides the steps that carry their role: the security review an existing pull request's completion waits for,
    and the review of a delivered head (a check its developer could not run, a finding answered without a change),
    whose role is its stage's."""
    named=status.get("nextAction") or {}
    kind=str(named.get("next") or "")
    if not kind or not step.startswith(kind):
        return None
    if kind in ROLE_NAMED:
        return named.get("role")
    if kind=="resolve-existing-pr-gates" and status.get("stage")=="security":
        return status.get("role")
    if kind=="dispatch-review-of-delivered-head" and named.get("stage")==status.get("stage"):
        return status.get("role")
    if kind=="dispatch-approved-candidate" and named.get("stage")==status.get("stage"):
        # The review of a corrected candidate that the adjudication admitted: its stage's own reviewer, nothing to decide.
        return status.get("role")
    if kind=="dispatch-verified-correction" and status.get("stage")=="development":
        # A rejected head whose correction is owed stands at development: the developer's own turn, nothing to decide. A lead
        # that was left to type it sat idle for the whole idle bound, was replaced, and the Task queued for a seat again.
        return status.get("role")
    return None


def send_owed_dispatch(channel,area,state,lead,*,clock=time.time,observe=launch_info):
    """Send the dispatch a lead owes as soon as the lead is idle: a dispatch with its role named needs no judgement,
    so the process admits it in the check where it appears and no seat is held waiting for a lead to type it. The
    step is either the stage's own dispatch or one of the steps sent_role knows (a gate correction, a base merge, a
    risk verdict, an existing pull request's base, comments or security review, the review of a delivered head). A
    stage the lead performs in its own session is left to it. True when the dispatch
    reserved a turn or its refusal stopped the Task. An answer that names no turn, or a turn that has already
    settled, changed nothing: it is said once and not asked for again while the step is the same."""
    from .idle_worker import idle_since
    issue=lead["issue"]
    if not channel.enabled() or lead["status"]!="acknowledged" or area is None or unanswered_request(area):
        return False
    try:
        step=owed_step(channel,state,lead)
    except (KeyError,TypeError,ValueError):
        step=None
    if not step:
        return False
    found=OWED_DISPATCH.match(step)
    status=team_status(channel,state,issue)
    named=status.get("nextAction") or {}
    role=found.group(4) if found and int(found.group(3))==issue else sent_role(status,step)
    if not role or status.get("selfStage"):
        return False
    if idle_since(lead,observe(lead["id"],worker_launch_parent(state,lead["id"]),channel.cfg["worktree"])) is None:
        return False
    key=hashlib.sha256(step.encode()).hexdigest()[:16]
    record=lead.get("idleReminders") or {}
    unmoved=channel.__dict__.setdefault("owedUnmoved",{})
    if unmoved.get(lead["id"])==key:
        return False
    packet=dict(operation="dispatch-role",issue=issue,role=role,
                nonce=hashlib.sha256(canonical([lead["id"],"owed-dispatch",key,
                                                record.get("at",0) if record.get("step")==key else 0])).hexdigest()[:32])
    try:
        result=member_request(channel,area,state,lead,packet)
    except FilesHeld as held:
        queue_file_wait(channel,lead,packet,held)
        return False
    except Refused as error:
        from .refused_handoff import stop_refused_dispatch
        print(f"Dispatch for #{issue} ({role}) that its lead owed was refused when the process sent it: "
              f"{' '.join(str(error).split())[:300]}",file=sys.stderr,flush=True)
        return stop_refused_dispatch(channel,lead,packet,error)
    turn=result.get("id") or result.get("receipt")
    other=result.get("role")
    if not turn and other and other!=role and str(result.get("next") or "").startswith("correct-"):
        # The answer names the role whose turn the head needs first (a failed hosted check, a merge to resolve): the
        # process sends that dispatch as well, instead of asking again for the one that cannot start.
        first=result["next"]
        packet=dict(packet,role=other,nonce=hashlib.sha256(canonical([packet["nonce"],"named-role",other])).hexdigest()[:32])
        try:
            result=member_request(channel,area,state,lead,packet)
        except FilesHeld as held:
            queue_file_wait(channel,lead,packet,held)
            return False
        except Refused as error:
            from .refused_handoff import stop_refused_dispatch
            print(f"Dispatch for #{issue} ({other}) that {role}'s dispatch named ({first}) was refused when the process "
                  f"sent it: {' '.join(str(error).split())[:300]}",file=sys.stderr,flush=True)
            unmoved[lead["id"]]=key
            return stop_refused_dispatch(channel,lead,packet,error)
        print(f"Dispatch for #{issue} ({role}) was answered with {first}: the process sent {other} instead",
              file=sys.stderr,flush=True)
        role=other
        turn=result.get("id") or result.get("receipt")
    if not turn:
        unmoved[lead["id"]]=key
        print(f"Dispatch for #{issue} ({role}) sent by the process was answered without a turn "
              f"({' '.join(str(result.get('next') or 'no next step').split())[:120]}): nothing changed, and its seat is "
              "judged by the idle rule",file=sys.stderr,flush=True)
        return False
    from .dispatch import unstarted
    store=getattr(channel,"store",None)
    sent=(store.read()[1]["actions"].get(turn) if store else None) or result
    if sent.get("status")=="settled" and not unstarted(sent) and not result.get("sentNow"):
        # The answer is a turn that ended before this request: no worker was sent for it.
        unmoved[lead["id"]]=key
        print(f"Dispatch for #{issue} ({role}) sent by the process was answered with the turn {str(turn)[:12]}, which "
              f"settled {sent.get('disposition')} earlier: no worker was sent and nothing changed. This is a defect in "
              "the process, and its seat is judged by the idle rule",file=sys.stderr,flush=True)
        return False
    if unstarted(sent):
        # The launch failed before any worker started: no turn is out, and the same request would only be answered
        # with that failed launch again. Nothing changed, so the seat is judged by the idle rule.
        unmoved[lead["id"]]=key
        print(f"Dispatch for #{issue} ({role}) that the process sent for its idle lead was not launched "
              f"({' '.join(str(sent.get('launchError') or 'the launch failed before the worker started').split())[:200]}): "
              "no turn is out, and its seat is judged by the idle rule",file=sys.stderr,flush=True)
        return False
    unmoved.pop(lead["id"],None)
    print(f"Dispatch for #{issue} ({role}) sent by the process for its idle lead: {str(turn)[:12]}",file=sys.stderr,flush=True)
    return True


RINGS=set()


def note_wait_rings(state,out=None):
    """Say, once for each ring, that Tasks wait for files on each other and which of them goes first. The wait is
    broken by admission.ring_yielders in the same pass: the others give their claims up until that Task's turn ends."""
    from .admission import line_key,wait_cycles
    said=False
    for ring in wait_cycles(state):
        key=tuple(ring)
        if key in RINGS:
            continue
        RINGS.add(key)
        first=min(ring,key=lambda number:line_key(state,number))
        print("File wait ring: "+", ".join(f"#{number}" for number in ring)+f" each wait for another's files; #{first} goes first "
              "and the others wait for its turn to end (admission.wait_cycles, admission.ring_yielders)",
              file=out or sys.stderr,flush=True)
        said=True
    return said


def send_waiting_dispatch(channel,area,state,lead):
    """Send, for the lead that asked, the dispatch that waited for files, once they are free and no Task that waited
    longer wants them. True when it was sent."""
    from .admission import file_waits
    issue=lead["issue"]
    if adopt_refused_wait(channel,area,state,lead):
        _,state=channel.store.read()
    note_wait_rings(state)
    wait=next((row for number,row in file_waits(state) if number==issue),None)
    if (not wait or wait.get("lead")!=lead["id"] or lead["status"]!="acknowledged" or not channel.enabled()
            or any(row.get("issue")==issue and row.get("status")!="settled" and row.get("stage") not in ("issue-team","backlog-filing")
                   for row in state["actions"].values())):
        return False
    packet=dict(operation="dispatch-role",issue=issue,role=wait["role"],
                nonce=hashlib.sha256(canonical([lead["id"],"file-wait",wait["since"]])).hexdigest()[:32])
    try:
        result=member_request(channel,area,state,lead,packet)
    except FilesHeld as held:
        queue_file_wait(channel,lead,packet,held)
        return False
    except Refused as error:
        # The step changed while it waited: the lead is told its step afresh by the usual reminder.
        end_file_wait(channel,issue)
        print(f"Dispatch for #{issue} that waited for files is no longer sent: {' '.join(str(error).split())[:300]}",
              file=sys.stderr,flush=True)
        return False
    end_file_wait(channel,issue)
    print(f"Dispatch for #{issue} ({wait['role']}) sent by the process once its files were free: "
          f"{str(result.get('id') or result.get('receipt') or result.get('next'))[:12]}",file=sys.stderr,flush=True)
    return True


TRANSIENT_TRIES=3


def failed_request(channel,lead,packet,error):
    """Answer a lead request the process itself failed on. Unanswered, it would stay first in the lead's queue and
    switch off the reminder, the owed dispatch and the idle seat rule for that lead. An error that may pass (the
    journal moved, a command or the network failed) is tried again on the next passes before it is answered."""
    import traceback
    from .refused_handoff import stop_refused_dispatch
    name=fault(error)
    tries=channel.__dict__.setdefault("requestFailures",{})
    key=(lead["id"],packet["nonce"])
    tries[key]=tries.get(key,0)+1
    if isinstance(error,(Conflict,OSError,subprocess.SubprocessError)) and tries[key]<TRANSIENT_TRIES:
        raise error
    tries.pop(key,None)
    said=f"the process failed on this request with {name}"
    print(f"Lead request of #{lead['issue']} ({packet.get('operation')} {packet.get('role') or ''}) answered as refused: {said}: "
          f"{' '.join(str(error).split())[:200]}. This is a defect in the process",file=sys.stderr,flush=True)
    try:
        stop_refused_dispatch(channel,lead,packet,Refused(said))
    except (OSError,KeyError,TypeError,ValueError,RuntimeError):
        pass
    return dict(nonce=packet["nonce"],accepted=False,
                stop=dict(issue=lead["issue"],reason=f"{said}. Nothing in your request is wrong and sending it again changes "
                          "nothing: the process stops the Task for a ruling or gives up the seat by itself."))


def service_request(channel,area,state,lead):
    from .director_channel import request_at
    from .worker_receipts import publish_grant_reply
    from .context import stop_guidance
    inbox=area/"outbox"
    for request in [*sorted(inbox.glob("request-*")),inbox/"request"]:
        try:
            packet=request_at(request)
        except FileNotFoundError:
            continue
        if request.name not in {"request","request-"+packet["nonce"]}:
            continue
        path=area/"grant/team-replies"/packet["nonce"]
        if not path.exists():
            break
    else:
        return
    try:
        result=member_request(channel,area,state,lead,packet)
        reply=dict(nonce=packet["nonce"],accepted=True,result=result)
        if packet.get("operation")=="dispatch-role" and str(packet.get("issue")) in state.get("fileWaits",{}):
            end_file_wait(channel,packet["issue"])
    except FilesHeld as held:
        queue_file_wait(channel,lead,packet,held)
        # This refusal is queued here: it is never taken for one from before refusals were queued.
        (area/"file-wait-adopted").write_text(packet["nonce"])
        reply=dict(nonce=packet["nonce"],accepted=False,
                   stop=dict(issue=lead["issue"],next="await-project-admission",
                             reason=f"{held}. Only one Task edits a file at a time. Your dispatch is queued: the process "
                                    "sends it by itself as soon as the files are free, in the order Tasks asked. Do "
                                    "not dispatch it again."))
    except Refused as error:
        from .refused_handoff import stop_refused_dispatch
        stop_refused_dispatch(channel,lead,packet,error)
        _,live=channel.store.read()
        reply=dict(nonce=packet["nonce"],accepted=False,
                   stop=stop_guidance(live,lead["issue"]) or dict(reason=str(error)))
    except Exception as error:
        reply=failed_request(channel,lead,packet,error)
    publish_grant_reply(path,reply)
    if request.name!="request":
        request.unlink(missing_ok=True)
