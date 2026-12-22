"""Dispatch signed requests to preconfigured isolated Herdr targets, or read back an existing action."""
import argparse
from datetime import datetime, timezone
import json
import hashlib
from pathlib import Path
import os
import re
import subprocess
import sys
from .launch_argv import argv_for
from . import kit_root
import threading
import tempfile
import time
from .authority import Authority
from .admission import project_admission
from .iteration import check_iteration
from .task_source import prepare_source
from .scope_intake import check_registration_target
from .config import board_action_enabled,broker_config,project_binding,private_configuration as configuration
from .manual_merge import import_landed_task
from .task_publication import TaskPublication
from .context_meter import ContextMeter
from .promotion import PromotionService
from .assembly_service import AssemblyService
from .scheduled_review import ScheduledReview
from .reviewer_launch import launch_reviewer,launch_principal,run_task_security
from .delivery_publish import publish
from .adjudication import ReviewService
from .alerts import queue_question
from .broker import Broker
from .commission import challenge, enroll
from .dispatch import Refused,unstarted
from .harness import launch_argv
from . import broker_launch
from .herdr import find_director, find_launch, helper, launched, live_terminals, start_director, verify_director_session,worker_launch_parent
from .director import automation_window, caller_identity, claim, finished_local_launch, open_session
from .director_channel import DirectorChannel, mount_mailbox
from .task_links import link_task
from .task_create import create_task
from .debt_filing import DebtService,open_debt_requirement
from .handoff import package
from .handoff_transport import restore_retirement
from .effects import reconcile_launch,send_herdr,NotDelivered
from .journal import Conflict, Journal, SignedJournal, turns
from .machine_capacity import MachineJournal
from .job_cli import collect_due, collect_now, slot_rows
from .receipts import ObservedHead
from .worker import worker_argv
from .hosted_worker import describe_conversation, governed_command
from .workspace import checkout, mount_checkout
from .worker_receipts import ReceiptCollector, granted_launch, issue_grant, receive, source_for, load_review
from .inference import provision, release
from .plans import read_plan, save_plan, save_bytes
from .transport import AgentChannel
from .governor import decide_case, governor_target, invoke,validate_packet
from .governor_delivery import deliver_branches
from .product_questions import open_question
from .reviews import ReviewStopped, apply_review_ruling,rejected_sequence,split_reviews
from .dispatch import BudgetExhausted
from .directions import effective
from .monitor import DeliveryWatch
from .refill import legacy_signal
from .interrupted_work import deliver as deliver_interrupted_work,verify as verify_interrupted_work
from .seat_yield import fault
from .review_contents import DRAFT_NOTE as PLAN_DRAFT_NOTE,PLAN_CHECK,PLAN_MARK,PUSH_MARK,PUSH_NOTE,plan_applies,push_brief


# What every developer needs before the first check: the worker's limits and that nobody is watching its terminal.
DEVELOPER_NOTE=(" The worker has no network. For pnpm projects install from the image's /opt/process-pnpm-store offline "
                "cache as shown in /run/process-kit/scripts/pnpm-offline-check. Nobody answers questions in this "
                "terminal, so never wait for an answer or for access. When a check cannot run in this worker, deliver "
                "the work, settle, and name that check in your report: hosted CI and independent QA run it. A missing "
                "tool, SDK, service or network is never a reason to settle referred-to-owner.")
def proof_note(assignment):
    """Show the developer both valid proof shapes for its own assignment: it cannot read the broker's rule."""
    from .probe_evidence import proof_examples
    example=proof_examples(assignment)
    shown=lambda row:json.dumps(row,separators=(",",":"))
    return (" proof.json is one JSON object. assignment is the object in proof-assignment.json, copied unchanged. "
            "command is the reproduction command, as text or as a list of arguments. With red and green: "
            +shown(example["redGreen"])+
            " When this worker cannot run that check at all, a missing tool, service, credential or network, leave "
            "out red and green and give unavailable instead: "+shown(example["unavailable"])+
            " The reviewers receive it and the Task moves on. That shape is accepted whether or not you also "
            "delivered a change.")
UNAVAILABLE_REVIEW=(" When it holds unavailable in place of red and green, the developer's worker could not run the "
                    "check. Run it when this worker can. Otherwise judge the criterion from the delivered change and "
                    "the checks that do run, name the check as not run in your report, and never reject for the "
                    "missing run alone: hosted CI and the release build run it.")


def check_names(rows):
    names=sorted({row["check"] for row in rows if re.fullmatch(r"[A-Za-z0-9._-]{1,80}",str(row.get("check") or ""))})
    return "the check "+", ".join(names) if names else "the check the last review asked for"


def unshown_note(rows):
    """Tell a developer which check an earlier turn could not run here, so it corrects the finding and never refers."""
    return (f" An earlier turn could not run {check_names(rows)} in this worker image, and the reviewers know. Correct "
            "the assigned finding in the code and its tests, do not try to prove that check here, and never settle "
            "referred-to-owner for it.")


# What a conformance verdict is about, on every turn.
CONFORMANCE_NOTE=(" Judge the delivered code at the assigned head against the written criteria by reading and running "
                  "it. In observed cite the file and line, or the command and its output, that shows the gap. The plan "
                  "is context: a gap in the plan's wording is not a finding when the code meets the criterion.")
DISPUTE_CORRECTION=(" If the delivered code already produces the finding's expected result, change nothing. Write why "
                    "to /run/process-outbox/dispute.md (or $PROCESS_WORKER_OUTBOX/dispute.md), citing the file and "
                    "line and the command and output that show it, then settle approved on the unchanged head. The "
                    "same review judges that head once more with your response.")
DISPUTE_REVIEW=(" The developer answered the last finding without changing the code. Read "
                "/run/process-grant/correction.json: it holds that finding and the developer's response. Judge the "
                "delivered code at the assigned head against the acceptance criterion by running and reading it. "
                "Reject only with the file and line, or the failing command and its output, that shows the gap at this "
                "head. A gap in the plan's wording is not a finding. Approve when the code meets the criterion.")
DISPUTE_DISMISSED=(" The Governor dismissed the finding in /run/process-grant/correction.json. That ruling is binding: "
                   "do not raise that finding again. Judge the remaining written criteria on the assigned head and "
                   "approve when nothing else fails.")


def out_of_plan_note(files):
    """What the conformance reviewer is told when a gate correction changed files its plan's scope does not list."""
    return ("\nThis head corrects a failed delivery gate, and it changes files the approved plan's scope does not list: "
            +", ".join(files)+". The process accepted the head so that you rule on them. For each file, decide from "
            "the finding in the developer's report and the diff whether correcting the finding required the change. A "
            "change the finding required conforms: say so in your evidence, naming the file. A change it did not "
            "require is a finding: kind=extra-step, expected result that the file is as it was before the correction. "
            "Do not reject the head only because these files are outside the plan's scope.")


def unverified_note(rows):
    """Tell a reviewer which checks the developer could not show, so the missing run is judged and never re-litigated."""
    named=check_names(rows)
    return (f" The developer's worker could not run {named}. Run it when this "
            "worker can. Otherwise judge the criterion from the delivered change and the checks that do run, name the "
            "check as not run in your report, and never reject for the missing run alone: hosted CI and the release "
            "build run it. When your report has a probes field, give that probe one row holding unavailable, one "
            "sentence naming what this worker lacks: the broker accepts it in place of the observation.")


CONVERSATION_STAGES=frozenset(("development","conformance","qa"))


def earlier_turns(state,action):
    """The settled turns of this action's stage on its issue, oldest first: what a role's fresh start is told when
    its earlier conversation is not resumed."""
    rows=[state["actions"][key] for key in state.get("stages",{}).get(f'{action["issue"]}/{action["stage"]}',[])
          if key in state["actions"]]
    return [dict(ordinal=row.get("ordinal"),head=row.get("inputHead"),disposition=row.get("disposition"))
            for row in sorted(rows,key=lambda row:row.get("ordinal") or 0)
            if row.get("status")=="settled" and row["id"]!=action["id"] and not unstarted(row)]


def assignment_brief(stage_brief, action_id, criteria):
    """The text every worker's brief starts with: its stage instruction, its action, the written criteria and the grant steps."""
    return (stage_brief + "\nAssigned action: " + action_id + "\nWritten criteria:\n" +
            "\n".join(criteria) + "\nAfter reading the assignment run /run/process-grant/process-worker ack. "
            "Read /run/process-grant/guidance/herdr.md and worker.md in that directory. "
            "The installed hc and herdr-app manuals are alongside them for on-demand reference. "
            "Submit the disposition with /run/process-grant/process-worker settle <disposition>. "
            "For a plan, conformance, or QA revision use settle revision-required <finding.json>. "
            "Provide kind=criterion-gap with the exact criterion or kind=extra-step with the corresponding "
            "entry from /run/process-grant/review-steps.json, "
            "plus distinct expected and observed results. Incidental findings go to the architect separately.")


PLAN_REVIEW_NOTE=("\nUse review-input.json to locate the written criterion, proposed work and shared checks in plan.md. "
                  "Review every criterion in one pass. Report all blockers together as "
                  "{kind:plan-findings,findings:[...]} using the scoped finding fields above. "
                  "Identify the plan location, actual counterexample and smallest check that clears each blocker. "
                  "Approve when all written criteria are satisfied within scope.")


def destination(config,store,stage):
    spec=config["targets"][stage]
    def send(action):
        _,state=store.read()
        if state["epoch"]!=action["epoch"] or state["actions"][action["id"]]["status"]!="reserved":
            raise Refused("reservation no longer owns delivery")
        if not state.get("owner") or state["owner"]["machine"] != config["machine"]:
            raise Refused("delivery belongs to a different project owner machine")
        # Brief and harness are selected by the privileged project configuration.
        # Request text is not a terminal command and never selects an image or host.
        task = state["tasks"][str(action["issue"])]
        brief = assignment_brief(spec["brief"], action["id"], task["criteria"])
        if stage=="development":
            from .referral import TASK_NOTE
            brief+=DEVELOPER_NOTE+TASK_NOTE
        correction = None
        proof_evidence=None
        if action.get("proofEvidence"):
            proof_evidence=read_plan(Path(config["witness"]).with_suffix(".review-evidence"),action["proofEvidence"])
            brief+=" Read proof-evidence.json. Reproduce its observation on the assigned head. Keep any probe deadline separate from product behavior."
            brief+=UNAVAILABLE_REVIEW
        if stage in {"conformance","qa"} and action.get("unverifiedChecks"):
            brief+=unverified_note(action["unverifiedChecks"])
        beyond=(state["actions"].get(task.get("artifact")) or {}).get("outOfPlan") if stage=="conformance" else None
        if beyond:
            brief+=out_of_plan_note(beyond)
        if stage=="development" and action.get("unverifiedChecks"):
            brief+=unshown_note(action["unverifiedChecks"])
        if stage=="conformance":
            brief+=CONFORMANCE_NOTE
            brief+=push_brief(config,state,task)
        if stage=="development" and action.get(PUSH_MARK):
            brief+=PUSH_NOTE
        if stage in {"conformance","qa"} and action.get("dispute"):
            from .worker_receipts import dispute_response
            disputed=action["dispute"]
            correction=dict(finding=load_review(config,state["actions"][disputed["receipt"]]),
                            developerResponse=dispute_response(config,disputed["development"]))
            if disputed.get("dismissed"):
                correction["governorRuling"]=disputed.get("instruction") or "The Governor dismissed this finding."
            brief+=DISPUTE_DISMISSED if disputed.get("dismissed") else DISPUTE_REVIEW
        if action.get("proofAssignment"):
            purpose=action["proofAssignment"]["purpose"]
            brief+=f" Read proof-assignment.json. Its purpose is {purpose}. Submit settle approved <proof.json> with the red and green observations described in worker.md."
            brief+=proof_note(action["proofAssignment"])
        qa = None
        lane = None
        prior_handoff = None
        if stage == "development":
            from .scope_intake import commit_instructions,delivery_lane
            lane = delivery_lane(config, task)
            brief+=commit_instructions(lane,action["issue"])
        if stage=="refinement":
            brief += ("\nDraft the scoped plan from the written criteria and repository. Quote each criterion in its "
                      "own ## Criterion N section. State its concrete deliverable, actual prerequisites and observable "
                      "pass or fail result. Define shared operations once and cite them from the applicable criteria. "
                      "For generated inventories identify the source pin, generation step and coverage comparison. List each changed path "
                      "as a backticked bullet in ## Scope. Submit settle approved <draft.json> with exactly the fields "
                      +("issue, previous, text and resources" if task.get("resourceAssessment") else "issue, previous and text")
                      +f'. Use issue {action["issue"]} and previous {json.dumps(action["previousPlan"])}. '
                      "The project's registered independent plan reviewer decides approval.")
            from .operational import DRAFT_NOTE
            brief += DRAFT_NOTE
            from .probe_evidence import required_note
            brief += required_note(task.get("probeContracts") or [])
            earlier=[state["actions"][key] for key in state.get("stages",{}).get(f'{action["issue"]}/refinement',[])
                     if key!=action["id"] and (state["actions"].get(key) or {}).get("lastRefusal")]
            if earlier:
                brief += ("\nThe worker of the turn before yours was refused for: "+earlier[-1]["lastRefusal"]
                          +" Your first draft must already do what that names.")
            if action.get(PLAN_MARK):
                brief += PLAN_DRAFT_NOTE
            if task.get("resourceAssessment"):
                brief += (" The resources field holds the boolean fields sql and heavy, based on the project's "
                          "actual test and implementation requirements. The broker takes file claims from ## Scope.")
        if action.get("plan"):
            brief += "\nRead the assigned plan at /run/process-grant/plan.md."
        from .issue_text import NOTE as ISSUE_NOTE,STAGES as ISSUE_STAGES
        if stage in ISSUE_STAGES:
            brief += ISSUE_NOTE
        from .network_facts import NOTE as NETWORK_NOTE,REVIEW_NOTE as NETWORK_REVIEW,STAGES as NETWORK_STAGES
        if stage in NETWORK_STAGES:
            brief += NETWORK_NOTE+(NETWORK_REVIEW if stage!="development" else "")
            refused=((task.get("networkFacts") or {}).get(stage) or {}).get("refused")
            if refused:
                brief += " Your earlier network request was refused: "+"; ".join(str(why)[:120] for why in refused)+"."
        if stage=="plan":
            brief+=PLAN_REVIEW_NOTE
            from .operational import review_brief
            brief+=review_brief(config,task,action)
            if plan_applies(state,action["issue"]):
                brief+="\n"+PLAN_CHECK
        from .choice_ruling import brief as amended
        brief+=amended(task)
        review_history=[]
        if stage in {"refinement","plan"}:
            review_history=rejected_sequence(state,action["issue"],"plan",Path(config["witness"]).with_suffix(".plans"),
                                             lambda prior:load_review(config,prior),current=action["id"])
            stop=(action.get("reviewAuthorization") or {}).get("stop") or task.get("reviewStop") or {}
            if stop.get("sourceIssue") and stop["stage"]=="plan":
                review_history[:0]=split_reviews(stop,lambda key:load_review(config,state["actions"][key]))
            if review_history:
                brief+="\nRead review-history.json in the grant. Check each original counterexample against the current plan."
                if stage=="plan":
                    brief+=(" Compare review-changes.json to the current candidate at every affected caller. A changed line alone "
                            "does not resolve a finding. On rejection classify each origin as its persistent original reference, "
                            "introduced or missed. "
                            f"Approve with settle approved <resolution.json> naming plan {action['plan']} and "
                            "resolutions [{reference,evidence}] for every finding reference in the history. "
                            "Record what you verified for each. Reject if a counterexample still applies.")
        if stage=="plan" and task.get("resourceAssessment")==action.get("plan"):
            brief += "\nThe draft requests these resources for the proposed work: "+json.dumps(task["resources"])+"."
        if stage=="qa":
            brief += ("\nThis is pre-publication task QA. Verify the written criteria and applicable local gates "
                      "on the assigned commit. The architect publishes the PR after this QA receipt. "
                      "Record hosted CI, PR metadata and mergeability as pending publication for the delivery reviewer. "
                      "Their absence at this stage does not require an owner decision. "
                      "For approval use settle approved <qa.json>. Include issue, head, plan, criteria and report. "
                      "The criteria array contains one {criterion,evidence} per written criterion in order. "
                      "The report is the project's QA table and supporting evidence in Markdown. "
                      f'The exact head is {action["inputHead"]} and the plan digest is {action["plan"]}.')
            if task.get("probeContracts"):
                brief+=" Verify the process-probes block in the approved plan and include its observations under probes as described in worker.md."
            if any("caseCheck" in p for p in task.get("probeContracts",[])):
                brief+=" Read case-evidence.json in your grant. Each verified case must be cited in caseEvidence. For an unknown follow its named verification and use its criterion for the handoff."
        if task.get("governorRulings") or stage=="qa":
            from .convergence import brief_lines
            brief+=brief_lines(config,state,task,action)
        if stage=="completion":
            digest = state["actions"][task["qaReceipt"]]["assessment"]
            qa = read_plan(Path(config["witness"]).with_suffix(".qa-evidence"),digest)
            brief += ("\nPrepare the project's PR title and body using the verified QA report at /run/process-grant/qa.json. "
                      "Close only the assigned Task and retain its QA evidence. Follow the project's branch naming and PR template. "
                      "Submit settle approved <pr.json> with fields issue, head, qa, branch, title, body. "
                      f'The head is {action["inputHead"]} and the QA digest is {digest}.')
            if "metadataEvidence" not in action:
                brief += ("\nLeave the pr-metadata block as the generator emits it. The process writes its risk and "
                          "confidence assessments itself, from the risk matrix and the conformance and QA verdicts.")
            if task.get("started"):
                brief += "\nUse the registered task branch "+task["started"]["branch"]+"."
            prior=(task.get("publication") or {}).get("handoff")
            if prior:
                prior_handoff=read_plan(Path(config["witness"]).with_suffix(".pr-evidence"),prior)
                brief += ("\nUpdate the existing PR handoff at /run/process-grant/prior-pr.json with the new "
                          "head and QA evidence. Preserve the original task, branch and unrelated description text.")
        if "metadataEvidence" in action:
            correction=json.loads(read_plan(Path(config["witness"]).with_suffix(".pr-evidence"),action["metadataEvidence"]))
            brief += ("\nUse the hosted body in /run/process-grant/correction.json. Correct only architect-owned "
                      "assessment fields named by the native validator. Keep the branch, title, QA, attribution, "
                      "risk domains, other assessors and all text outside the metadata block exactly as supplied. "
                      "Preserve each field the validator accepts, including an existing unknown confidence or rationale. "
                      "If your assessor entry is missing, use only this registered identity: "+json.dumps(action["metadataArchitect"])
                      +"\nThe validator found:\n"+str(correction.get("validator") or "see correction.json")
                      +"\nAccepted values: a level is one of R0, R1, R2, R3; an assessor is an agents[].id or "
                      "human:@<handle>, here "+action["metadataArchitect"]["id"]+"; a rationale is one sentence. Add your "
                      "identity as the last agents[] entry when it is absent, with sessions [], commits 0, lines "
                      '{"added":0,"removed":0} and wallSeconds, activeSeconds and tokens null.')
            if action.get("metadataRefusal"):
                brief+="\nThe prior submission was refused: "+action["metadataRefusal"]
        if "gateEvidence" in action:
            correction=json.loads(read_plan(Path(config["witness"]).with_suffix(".pr-evidence"),action["gateEvidence"]))
            if correction.get("gate")=="base-moved":
                brief += ("\n"+correction["instruction"]+" The files in conflict are: "+", ".join(correction["files"])
                          +". The same facts are in /run/process-grant/correction.json. Every new commit carries the "
                          "task's usual Refs and Lane lines.")
            elif correction.get("gate") in {"checks","threads","train-conflict"} and correction.get("instruction"):
                brief += ("\n"+correction["instruction"]+" The same facts are in /run/process-grant/correction.json.")
                from .comment_rounds import ruling
                brief += ruling(task,action["gateEvidence"])
            else:
                brief += "\nAddress only the measured delivery gate in /run/process-grant/correction.json within the approved scope."
                from .check_report import ROUTE,names
                if names(correction) is not None:
                    brief += " "+ROUTE
            if action.get("lastRefusal") and action.get("stage")=="development":
                brief += "\nYour earlier handoff of this turn was refused: "+action["lastRefusal"]
        if "reviewReceipt" in action:
            if "measurement" in action:
                correction = json.loads(read_plan(Path(config["witness"]).with_suffix(".measurements"),action["measurement"]))
            else:
                correction = load_review(config,state["actions"][action["reviewReceipt"]])
                stop=task.get("reviewStop") or {}
                if stop.get("sourceIssue") and stop["receipt"]==action["reviewReceipt"]:
                    groups=split_reviews(stop,lambda key:load_review(config,state["actions"][key]))
                    correction=dict(kind="plan-findings",findings=[entry for group in groups for entry in group["finding"]["findings"]])
            brief += "\nAddress the verified finding in /run/process-grant/correction.json."
            if "disputeRuling" in action:
                brief += (" You disputed this finding and the review rejected the same head again. "
                          +(action["disputeRuling"] or "The Governor did not rule, so the finding stands.")
                          +" Change the code so the finding's expected result holds, and commit it.")
            elif "measurement" not in action and "gateEvidence" not in action:
                brief += DISPUTE_CORRECTION
        if action.get("carriedWork"):
            from .scope_amendment import work_brief
            said,correction=work_brief(config,action,correction)
            brief+=said
        if action.get("stage")=="development":
            from .scope_amendment import scope_history
            brief+=scope_history(config,state,action)
            begun=task.get("started") or {}
            if begun.get("remove") and begun.get("plan")==action.get("plan"):
                brief+="\nThe approved plan no longer covers files already in your change. Remove from the change (those still in it): "+", ".join(begun["remove"])+"."
        if action.get("stage") in ("refinement","plan"):
            from .criteria_replan import brief as criteria_brief
            brief+=criteria_brief(task)
        if action.get("planReturn"):
            from .operational import draft_brief
            said,returned=draft_brief(config,action)
            brief+=said
            if returned is not None:
                correction=returned
        if action.get("threadEvidence"):
            from .review_threads import ANSWER_FORMS
            riding=json.loads(read_plan(Path(config["witness"]).with_suffix(".pr-evidence"),action["threadEvidence"]))
            brief += ("\nThe published pull request also has review comments nobody resolved. They are listed under "
                      "threads in /run/process-grant/correction.json with their number, file, line, author and text. "
                      "Answer every one in the same commit as your correction. "+ANSWER_FORMS)
            correction = dict(correction,threads=riding["threads"]) if isinstance(correction,dict) else dict(
                finding=correction,threads=riding["threads"])
        directions=effective(config,state,action["issue"],action["stage"]+"/"+action["id"])
        if directions:
            brief+="\nRead the applicable owner instructions in /run/process-grant/directions.json."
            from .question_hold import SCOPE,scope_note
            if any(isinstance(row.get("scope"),dict) and row["scope"].get("action")==SCOPE for row in directions):
                brief+="\n"+scope_note(state,action["issue"])
        if action.get("interruptedWork"):
            brief+="\nResume the previous developer's scoped work from /run/process-grant/interrupted-work.tar. Read its manifest and compare the files with the approved plan before committing. Keep the required tests, attribution and review gates."
        source = source_for(config, state, action["issue"], stage)
        if stage=="development" and isinstance(source,dict):
            from .base_refresh import brief as refresh_brief,missing_note
            if source.get("refreshedFrom"):
                brief+=refresh_brief(task,source["refreshedFrom"])
            brief+=missing_note(task,source.get("revision"))
        risk = None
        if stage=="conformance" and task.get("artifact") and (task.get("started") or {}).get("head"):
            # The approval records the change's risk: the matrix gives the floor, the reviewer confirms or raises it.
            from .metadata_assessment import matrix_floor,risk_brief
            # The default branch the process merged into this head is not part of the change being rated.
            risk = matrix_floor(source["repository"],task["started"]["head"],source["revision"],
                                known=[(task.get("baseMerge") or {}).get("base"),
                                       *[(task.get(name) or {}).get("base") for name in ("baseRefreshed","baseConflict") if task.get(name)]])
            if risk:
                brief+=risk_brief(risk)
                asked=task.get("riskRecheck") or {}
                if asked.get("digest") and action.get("riskRecheck")==asked["digest"]:
                    from .metadata_assessment import recheck_brief
                    brief+=recheck_brief(asked.get("named") or ["files"])
        confidence = stage=="qa" and not action.get("existingPr")
        if confidence:
            from .metadata_assessment import confidence_brief
            brief+=confidence_brief()
        command=launch_argv(spec["harness"],spec["role"],brief,spec.get("model"))
        writable = stage == "development"
        target = checkout(config["checkoutRoot"], source["repository"], config["project"],
                          action["id"], source["revision"], writable=writable,
                          verified_history=bool(task.get("artifact")) or bool(source.get("verifiedHistory")),
                          branch=(task.get("started") or {}).get("branch"),
                          **({"main":source["main"]} if isinstance(source,dict) and source.get("main") else {}))
        if writable:
            (target.parent/"initial-status.json").write_text(json.dumps(legacy_signal(target.parent)))
        self_stage=action.get("architectRequest",{}).get("selfStage")==stage
        if "localInference" in spec and not self_stage:
            worker = provision(target.parent,config["project"],action["id"],config["workerImage"],command,spec)
        else:
            worker = worker_argv(config["workerImage"],command,terminal=True)
        try:
            from .instruction_sources import protected_files
            worker = mount_checkout(worker, config["workerImage"], target, writable=writable,protected=protected_files(config))
            plan = read_plan(Path(config["witness"]).with_suffix(".plans"), action["plan"]) if action.get("plan") else None
            cases={}
            commands=[]
            if stage=="plan":
                from .case_evidence import decision_cases
                cases=decision_cases(config,state,action["issue"],"approve")
            if stage=="qa" and task.get("probeContracts"):
                from .case_evidence import measure_cases
                cases=measure_cases(config,source,action,task["probeContracts"])
                commands=[p["testCommand"] for p in task["probeContracts"] if "testCommand" in p]
            worker = issue_grant(config, action, worker, base=source["revision"], plan=plan, criteria=task["criteria"],
                                 correction=correction,qa=qa,prior_handoff=prior_handoff,review_history=review_history,
                                 proof_evidence=proof_evidence,cases=cases,qa_commands=commands,lane=lane,
                                 risk=risk,confidence=confidence)
            if stage in ISSUE_STAGES:
                from .issue_text import attach as attach_issues
                attach_issues(target.parent/"grant",config["project"],
                              action["issue"],task["criteria"],plan.decode("utf-8","replace") if plan else "")
            if stage in NETWORK_STAGES:
                try:
                    from .network_facts import attach as attach_network
                    asked=(task.get("networkFacts") or {}).get(stage) or {}
                    attach_network(target.parent/"grant",plan.decode("utf-8","replace") if plan else "",target,
                                   earlier=asked.get("rows") or (),refused=asked.get("refused") or (),cache=config.get("cache"))
                except Exception as error:
                    # Never blocks the dispatch: the worker is told there are no facts.
                    print("Network facts not attached",action["id"],fault(error),file=sys.stderr,flush=True)
            if action.get("interruptedWork"):
                try:
                    deliver_interrupted_work(config,target.parent/"grant",action,source["revision"])
                except (OSError,ValueError) as error:
                    raise NotDelivered("interrupted work could not be verified before worker launch") from error
            if directions:
                file=target.parent/"grant/directions.json"
                file.write_text(json.dumps(directions))
                file.chmod(0o444)
            if self_stage:
                from .issue_team import attach_stage
                from .worker_receipts import action_area
                lead=state["actions"][action["architectRequest"]["lead"]]
                from .seat_yield import stage_note
                brief+=stage_note(config,state,action,target.parent/"grant")
                attach_stage(action_area(config,lead["id"]),target.parent,action["id"],brief)
                return lead["terminal"]
            if stage in CONVERSATION_STAGES and spec.get("hostedWorker") and "localInference" not in spec:
                try:
                    # The role's next turn on this issue resumes its own conversation; a turn that cannot be
                    # described simply starts fresh.
                    describe_conversation(target.parent,Path(config["witness"]).with_suffix(".conversations"),
                                          project=config["project"],issue=action["issue"],stage=stage,role=spec["role"],
                                          harness=spec["harness"],model=spec.get("model"),
                                          head=action.get("inputHead") or source["revision"],
                                          turns=earlier_turns(state,action))
                except (OSError,ValueError,KeyError,TypeError) as error:
                    print("Worker conversation not described",action["id"],fault(error),file=sys.stderr,flush=True)
            worker=governed_command(spec,worker,config["workerImage"],target.parent/"grant")
            from .tab_names import worker_name
            call=helper(worker_launch_parent(state,action["id"]),worker_name(spec["role"],action["issue"],action["id"],"task-"+action["id"][:20]),
                        config["worktree"],action["id"],worker,
                        project=config["project"],issue=action["issue"],role=spec["role"])
        except Exception:
            release(target.parent, config["project"], action["id"])
            (target.parent/"grant/key").unlink(missing_ok=True)
            raise
        with granted_launch(target.parent,config["project"],action["id"]):
            return send_herdr(call)
    return send


def prepare_start(path, cfg, store, authority, terminal):
    verify_director_session(terminal, cfg["worktree"])
    revision, state = store.read()
    if not state:
        raise Refused("commission project before authorizing a Director")
    # Validate the prospective ownership without consuming the reservation.
    claim(state, cfg["machine"], terminal)
    event = dict(schema=1, operation="start", project=cfg["project"], revision=revision,
                 machine=cfg["machine"], terminal=terminal, expires=int(time.time()) + 300)
    recovery = dict(schema=1, operation="resume", project=cfg["project"], epoch=state["epoch"],
                    machine=cfg["machine"], terminal=terminal)
    for grant in (recovery, event):
        write_director_grant(path, cfg, authority, grant)
    return {"terminal": terminal, "revision": revision, "expires": event["expires"]}


def write_director_grant(path, cfg, authority, event):
    signature = authority.sign(event, cfg["directorSigningKey"])
    authority.verify(event, signature, "process-owner")
    directory = path.with_suffix("." + event["operation"] + "s")
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.is_symlink() or directory.stat().st_uid != os.getuid() or directory.stat().st_mode & 0o077:
        raise Refused("Director grant directory must be owner-private")
    name = hashlib.sha256(event["terminal"].encode()).hexdigest() + ".json"
    with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as grant:
        try:
            json.dump({"request": event, "signature": signature}, grant)
            grant.flush()
            os.fsync(grant.fileno())
            os.replace(grant.name, directory / name)
        finally:
            Path(grant.name).unlink(missing_ok=True)


def attach_director(cfg,store,terminal):
    from .director_channel import mailbox
    import secrets
    if os.environ.get("HC_TERMINAL_ID") != terminal:
        raise Refused("Director attachment requires the calling Herdr terminal")
    for _ in turns(store, 8):
        revision,state=store.read()
        if not state:
            raise Refused("commission project before starting Director")
        if state["owner"]:
            return dict(state="owned",**state["owner"])
        if state.get("retirement",{}).get("successor",cfg["machine"]) != cfg["machine"]:
            raise Refused("another machine owns the handoff")
        prior=state.get("directorLaunch")
        if prior and prior["machine"]==cfg["machine"] and prior["state"]=="reserved":
            return open_director(cfg,store)
        if prior and prior["state"]!="attaching" and not finished_local_launch(cfg,prior):
            return prior
        info=verify_director_session(terminal,cfg["worktree"])
        identity=caller_identity(info)
        labels=info.get("labels") or {}
        retired=state.get("retirement",{}).get("launch") or {}
        old_label=prior.get("replaced") if prior else None
        if (retired.get("machine"),retired.get("terminal"))==(cfg["machine"],terminal):
            old_label=retired.get("id")
        if (prior and prior["state"]=="attaching" and (prior["terminal"],prior["caller"])!=(terminal,identity)
                and finished_local_launch(cfg,prior)):
            if prior["machine"]==cfg["machine"] and prior["terminal"]==terminal:
                old_label=prior["id"]
            prior=None
        if not identity or labels.get("process.action"):
            raise Refused("start requires a live project agent")
        if prior and prior.get("caller")!=identity and prior.get("terminal")==terminal and prior["state"]=="launched":
            old_label=prior["id"]
        if labels.get("process.director") and labels["process.director"] not in (old_label,(prior or {}).get("id")):
            raise Refused("terminal belongs to another Director")
        if prior and prior["state"]=="attaching":
            if (prior["machine"],prior["terminal"],prior["caller"])!=(cfg["machine"],terminal,identity):
                raise Refused("another Director attachment is pending")
            receipt=prior["id"]
            area=mailbox(cfg,receipt)
            for directory in (area,area/"requests",area/"replies"):
                directory.mkdir(mode=0o700,exist_ok=True)
            subprocess.run(["hc","label",terminal,"process.director="+receipt],check=True,capture_output=True,timeout=10)
            observed=verify_director_session(terminal,cfg["worktree"])
            if caller_identity(observed)!=identity or observed["labels"].get("process.director")!=receipt:
                raise Refused("calling agent changed during Director attachment")
            prior["state"]="launched"
        else:
            state["directorLaunch"]=dict(id=secrets.token_hex(32),machine=cfg["machine"],
                                         state="attaching",terminal=terminal,caller=identity)
            if old_label:
                state["directorLaunch"]["replaced"]=old_label
        try:
            store.append(revision,state)
        except Conflict:
            continue
        if state["directorLaunch"]["state"]=="launched":
            return state["directorLaunch"]
    raise Conflict("Director attachment changed concurrently")


def open_director(cfg, store):
    def launch(receipt):
        spec = cfg["director"]
        cmd = launch_argv(spec["harness"], "director", "start", spec.get("model"))
        worker = worker_argv(cfg["workerImage"], cmd, terminal=True)
        worker = mount_mailbox(cfg, receipt, worker)
        from .director_channel import mailbox
        worker = governed_command(spec,worker,cfg["workerImage"],mailbox(cfg,receipt)/"guidance",director=True)
        args = start_director(cfg["installedHerdr"], cfg["worktree"], spec["name"], worker, receipt=receipt)
        return launched(subprocess.run(args,text=True,capture_output=True,timeout=30,check=True).stdout)
    return open_session(store, cfg["machine"], launch,
                        lambda receipt: find_director(receipt,cfg["worktree"]),
                        finished=lambda record: finished_local_launch(cfg,record))


_PRINTED = object()
OPERATIONS = ["apply","state","places","foresee","under-work","serve","reconcile","import-merge","link-task","create-task","create-debt","create-requirement","create-question","assess-requirement","task-ready","prepare-iteration","record-direction","consume-review-permit","native-review","review-onboarding","review-task-pr","receive-worker","prepare-start","open-director","govern","native-governor","inventory-due","commission-challenge","commission-enroll","rebalance-iterations","ancestor-blockers"]


def _parse(argv):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation",choices=OPERATIONS)
    parser.add_argument("--iteration")
    parser.add_argument("--issue",type=int)
    parser.add_argument("--for-start",action="store_true")
    parser.add_argument("--parent",type=int)
    parser.add_argument("--pr",type=int)
    parser.add_argument("--head")
    parser.add_argument("--base")
    parser.add_argument("--action")
    from .jobs import MANAGED_JOBS
    parser.add_argument("--job", choices=MANAGED_JOBS)
    parser.add_argument("--since-ms",type=int)
    parser.add_argument("--now",action="store_true",help="inventory-due: start this job now, as one manual slot")
    parser.add_argument("--slot",help="inventory-due: read the state of this slot of the job")
    parser.add_argument("--worker",type=Path,help="inventory-due: the worker of a detached check; its answer is written to this file")
    parser.add_argument("--worker-at",help="inventory-due: the instant the detached check was asked at")
    parser.add_argument("--terminal")
    parser.add_argument("--chain",action="append",default=[],help="rebalance-iterations: the iterations to pour into, first to last, comma-separated")
    parser.add_argument("--apply",action="store_true",help="rebalance-iterations: perform the printed plan (the default changes nothing)")
    parser.add_argument("--repair",action="store_true",help="rebalance-iterations: check the Iteration of every Task, Feature and Question against its parent across the board (dry run unless --apply)")
    parser.add_argument("--requirement-cap",type=int,help="rebalance-iterations: use this limit of open Requirements instead of the project's")
    parser.add_argument("--iterations",help="ancestor-blockers: only these iterations, comma-separated (default: every iteration with open Tasks)")
    parser.add_argument("--task-cap",type=int,help="rebalance-iterations: use this limit of open Tasks instead of the project's")
    parser.add_argument("--config",type=Path,required=True)
    args=parser.parse_args(argv)
    _check_arguments(parser,args)
    return parser,args


def _check_arguments(parser,args):
    if args.base is not None and args.operation!="review-task-pr":
        parser.error("--base belongs to review-task-pr")
    if bool(args.iteration)!=(args.operation=="prepare-iteration"):
        parser.error("prepare-iteration requires --iteration")
    if args.for_start and args.operation!="task-ready":
        parser.error("--for-start belongs to task-ready")
    if args.operation == "import-merge":
        if not all((args.issue,args.pr,args.head)):
            parser.error("import-merge requires --issue, --pr and --head")
    elif args.operation=="review-task-pr":
        if not all((args.issue,args.pr,args.head,args.base)):
            parser.error("review-task-pr requires --issue, --pr, --head and --base")
    elif args.operation=="review-onboarding":
        if args.issue is not None or args.parent is not None or not args.pr or not args.head:
            parser.error("review-onboarding requires --pr and --head")
    elif args.operation=="link-task":
        if not args.issue or not args.parent or args.pr or args.head:
            parser.error("link-task requires a parent Requirement and child Task")
    elif args.operation=="prepare-iteration":
        if args.pr or args.head or (args.issue is not None and args.issue<1):
            parser.error("prepare-iteration accepts a positive Task number")
    elif args.operation in {"assess-requirement","task-ready"}:
        if not args.issue or args.issue<1 or args.pr or args.head:
            parser.error(args.operation+" requires a positive --issue")
    elif any(value is not None for value in (args.issue,args.pr,args.head)):
        parser.error("issue, PR and head belong to import-merge")
    if args.parent is not None and args.operation not in {"link-task","create-task"}:
        parser.error("--parent belongs to Task creation or linking")
    if args.operation == "create-task" and not args.parent:
        parser.error("create-task requires a parent Requirement")
    rebalance=args.operation=="rebalance-iterations"
    if rebalance and bool(args.chain)==args.repair:
        parser.error("rebalance-iterations requires --chain, or --repair alone")
    if args.repair and (args.requirement_cap is not None or args.task_cap is not None):
        parser.error("--repair takes no cap")
    if args.iterations and args.operation!="ancestor-blockers":
        parser.error("--iterations belongs to ancestor-blockers")
    if not rebalance and (args.chain or args.apply or args.repair or args.requirement_cap is not None or args.task_cap is not None):
        parser.error("--chain, --apply, --repair and the caps belong to rebalance-iterations")
    if any(cap is not None and cap<1 for cap in (args.requirement_cap,args.task_cap)):
        parser.error("a cap is a whole number of at least 1")
    if (args.job is not None or args.since_ms is not None or args.now or args.slot) and args.operation != "inventory-due":
        parser.error("job selection belongs to inventory-due")
    if args.operation == "inventory-due" and args.now + (args.slot is not None) + (args.since_ms is not None) > 1:
        parser.error("--now, --slot and --since-ms are alternatives")
    if (args.now or args.slot is not None) and not args.job:
        parser.error("--now and --slot name a job")
    if (args.worker is None) != (args.worker_at is None) or (args.worker is not None and not (
            args.operation == "inventory-due" and args.job and (args.now or args.since_ms is not None))):
        parser.error("--worker and --worker-at belong to a detached inventory-due of one job")


def _stdin_json(limit,message):
    raw=sys.stdin.buffer.read(limit+1)
    if len(raw)>limit:
        raise Refused(message)
    return json.loads(raw)


class BrokerRuntime:
    """The configured journal, authority and project callbacks shared by every operation."""

    def __init__(self, args):
        self.config=args.config
        self.cfg=cfg=configuration(args.config)
        self.hand_down_iteration_limits(cfg)
        self.trust=Authority(cfg["allowedSigners"])
        self.journal = Journal(cfg["cache"], cfg["remote"])
        self.witness = ObservedHead(Path(cfg["witness"]))
        self.store = SignedJournal(self.journal, cfg["project"], self.trust, cfg.get("signingKey"), self.witness)
        self.machine_home = Path.home() / ".process" / "state" / "admission"
        if args.operation not in ("state","foresee","under-work","rebalance-iterations","ancestor-blockers"):
            self.store = MachineJournal(self.store, self.machine_home, cfg["project"], cfg["machine"], self.project_capacity)
        from .worker_identity import bind
        bind(cfg,self.store)
        # Every process that reads the train inventory holds out the same pull requests: the hourly build is collected by
        # `inventory-due`, a separate broker process, and the promotion by the serving broker. Both read the journal.
        from . import hosted_validator
        hosted_validator.JOURNAL = self.store
        self.challenges = Path(cfg["witness"]).with_suffix(".challenges")
        self.measurements = Path(cfg["witness"]).with_suffix(".measurements")
        self.evidence = dict(project_admission=self.admission,targets=cfg.get("targets",{}),premise_config=cfg,
                        read_plan_text=lambda digest:read_plan(Path(cfg["witness"]).with_suffix(".plans"),digest).decode(),
                        check_interrupted=lambda state,issue,source,plan:verify_interrupted_work(
                            cfg,source,plan,source_for(cfg,state,issue)["revision"]),
                        check_iteration=self.ensure_current,
                        check_registration=(lambda issue,observed,criteria:check_registration_target(
                            project_binding(cfg["worktree"]),issue,observed,criteria)) if cfg.get("automaticSources") else None,
                        archive_handoff=lambda state,tip,successor:package(cfg,state,tip,successor),
                        restore_handoff=lambda state,archive:restore_retirement(cfg,state,archive),
                        archive_measurement=lambda data:save_bytes(self.measurements,data),
                        load_measurement=lambda digest:json.loads(read_plan(self.measurements,digest)))

    @staticmethod
    def hand_down_iteration_limits(cfg):
        """Everything this broker starts places new work by the owner's iteration limits of this project (the
        `tracker` section of its configuration, runtime/iteration_limits): they travel in the environment, so a helper
        that cannot read the configuration file sees the same numbers."""
        from .iteration_limits import ENVIRONMENT,environment_value
        value=environment_value(cfg)
        if value is None:
            os.environ.pop(ENVIRONMENT,None)
        else:
            os.environ[ENVIRONMENT]=value

    def project_capacity(self):
        cfg=self.cfg
        binding = project_binding(cfg["worktree"])
        if binding["slug"] != cfg["project"]:
            raise Refused("project capacity registration changed")
        from .settings import shared_settings
        cap = binding["project"].get("director",{}).get("settings",{}).get("sessionCap")
        if cap is None:
            cap=shared_settings()["director"]["settings"]["sessionCap"]
        if type(cap) is not int or cap < 1:
            raise Refused("invalid project issue cap")
        _,snapshot=self.store.read()
        return cap, live_terminals(cfg["project"],state=snapshot)

    def dispatch_on(self):
        return configuration(self.config).get("dispatchEnabled") is True

    def capacity(self):
        current = configuration(self.config)
        if current.get("project") != self.cfg["project"] or current.get("machine") != self.cfg["machine"]:
            raise Refused("broker registration changed")
        if current.get("dispatchEnabled") is not True:
            raise Refused("project dispatch is paused")
        return self.project_capacity()

    def archive_plan(self, text, criteria):
        return save_plan(Path(self.cfg["witness"]).with_suffix(".plans"), text, criteria)

    def finding(self, action):
        return load_review(self.cfg,action)

    def admission(self, state, issue):
        cfg=self.cfg
        result = project_admission(cfg,state,issue)
        if board_action_enabled(project_binding(cfg["worktree"])["project"], "startTask"):
            result["requiresStart"]=True
        if cfg.get("automaticSources") and str(issue) not in cfg.get("taskSources",{}):
            result["source"] = prepare_source(cfg,state,issue,project_binding(cfg["worktree"]))
        return result

    def ensure_current(self, issue):
        from .analyst import require_task_review
        binding=project_binding(self.cfg["worktree"])
        check_iteration(binding,issue)
        require_task_review(self.cfg,self.store,binding,issue,self.dispatch_on,self.capacity)

    def dispatch_enabled(self):
        return configuration(self.config).get("dispatchEnabled") is True and bool(automation_window(self.cfg,self.store.read()[1]))

    def broker(self):
        cfg=self.cfg
        return Broker(cfg["project"], self.store, self.trust,
                      {k:destination(cfg,self.store,k) for k in cfg["targets"]}, machine=cfg["machine"], capacity=self.capacity, archive_plan=self.archive_plan, load_finding=self.finding, review_deadline=cfg.get("acknowledgmentDeadlineSeconds") or 1800, **self.evidence)


RELEASE_RELOAD_EXIT = 75


def installed_manifest(loaded):
    """The manifest a new release replaces: the installed one when this process runs from its startup snapshot."""
    from . import _snapshot
    return Path.home()/".process"/"release-manifest.json" if _snapshot is not None else loaded


class ReleaseWatch:
    """End a long-running broker once a new process release is installed under it.

    The broker imports its runtime lazily and keeps modules loaded for days, so an installed fix would
    otherwise never take effect. A non-zero exit makes the launch agent start the broker again on the
    new release."""

    def __init__(self, manifest=None, clock=time.monotonic, interval=5):
        loaded = Path(__file__).resolve().parents[1]/"release-manifest.json"
        self.manifest = Path(manifest) if manifest else installed_manifest(loaded)
        self.clock, self.interval = clock, interval
        # The release this process runs is the one it loaded, which for an installed broker is a private snapshot.
        self.baseline = self.digest(self.manifest if manifest else loaded)
        self.next_check = clock() + interval
        # What the restart must not cut off, in words, or None (set by the serving loop). While there is such a step
        # the broker serves on and restarts the moment it ends.
        self.defer, self.deferred, self.since, self.said_at = None, False, None, None

    def digest(self, path=None):
        try:
            return hashlib.sha256((path or self.manifest).read_bytes()).hexdigest()
        except OSError:
            return None

    def poll(self):
        if self.baseline is None or self.clock() < self.next_check:
            return
        self.next_check = self.clock() + self.interval
        current = self.digest()
        if current is not None and current != self.baseline:
            now = self.clock()
            self.since = now if self.since is None else self.since
            waits = self.defer() if self.defer else None
            if waits and now - self.since < UNCUT_WAIT:
                # Leaving now would stop every service for as long as that step runs. The broker serves on instead.
                self.deferred = True
                if self.said_at is None or now - self.said_at >= 60:
                    self.said_at = now
                    print(f"Process release changed: the restart on the new release waits for {waits}, "
                          f"{int(now - self.since)//60} minute(s) so far. Receipts, selection, dispatch and seats go on as "
                          "usual; no new Task publication or train step is started. The broker restarts the moment that "
                          f"step ends, and after {int(UNCUT_WAIT)//60} minutes at most", file=sys.stderr, flush=True)
                return
            print("Process release changed; restarting the broker on the new release", file=sys.stderr, flush=True)
            raise SystemExit(RELEASE_RELOAD_EXIT)


class SnapshotWatch:
    """End a broker whose own code no longer verifies, so that it starts again on a complete copy.

    A broker loads most of its runtime only when a step first needs it, from the snapshot it made at its start. A
    snapshot that lost files serves on with whatever it had loaded and fails at every step it had not. Each check
    looks for every file the release names and hashes a few of them in turn."""

    def __init__(self, kit=None, clock=time.monotonic, interval=5, hashed=8):
        if kit is None:
            from . import _snapshot
            kit = Path(_snapshot.name)/"kit" if _snapshot is not None else None
        self.kit = None if kit is None else Path(kit)
        self.clock, self.interval, self.hashed, self.turn = clock, interval, hashed, 0
        self.files = None
        if self.kit is not None:
            try:
                from .update import public_name
                # Names the snapshot never carries (a file outside the public set) are not its to verify.
                self.files = {name: row for name, row in
                              json.loads((self.kit/"release-manifest.json").read_bytes())["files"].items()
                              if public_name(name)}
            except (OSError, ValueError, KeyError, TypeError):
                self.kit = None  # a checkout or a release without a manifest has nothing to verify against
        self.next_check = clock() + interval

    def fault(self):
        """What no longer verifies, in words, or None."""
        names = sorted(self.files)
        gone = [name for name in names if not (self.kit/name).is_file()]
        if gone:
            return f"{len(gone)} of its {len(names)} files are gone, {gone[0]} among them"
        for _ in range(min(self.hashed, len(names))):
            name = names[self.turn % len(names)]
            self.turn += 1
            try:
                same = hashlib.sha256((self.kit/name).read_bytes()).hexdigest() == self.files[name].get("sha256")
            except (OSError, AttributeError):
                same = False
            if not same:
                return f"{name} is no longer the file the release names"
        return None

    def poll(self):
        if self.kit is None or self.clock() < self.next_check:
            return
        self.next_check = self.clock() + self.interval
        reason = self.fault()
        if reason:
            print(f"Process snapshot {self.kit.parent.name} no longer verifies: {reason}; restarting the broker on a "
                  "fresh snapshot", file=sys.stderr, flush=True)
            raise SystemExit(RELEASE_RELOAD_EXIT)


class ServeServices:
    """Every poller the serving broker runs, polled and closed in a fixed order."""

    def __init__(self, rt, broker):
        cfg,store,config=rt.cfg,rt.store,rt.config
        self.collector = ReceiptCollector(cfg, store, enabled=rt.dispatch_enabled)
        def train_enabled():
            return configuration(config).get("trainEnabled") is True and automation_window(cfg,store.read()[1])
        def workers_enabled():
            current = configuration(config)
            return current.get("dispatchEnabled") is True and train_enabled()
        def assess_principal(slot,job,storage,observe):
            return launch_principal(cfg,store,rt.capacity,workers_enabled,slot,job,storage,observe)
        self.promotions = PromotionService(cfg,store,train_enabled,principal=assess_principal)
        self.assemblies = AssemblyService(cfg,store,train_enabled)
        from .registration import activate_start_defaults
        self.director_channel = DirectorChannel(cfg,store,broker,rt.trust,enabled=rt.dispatch_enabled,inventory_capacity=rt.project_capacity,
            on_start=lambda state:activate_start_defaults(config,cfg,state))
        def session_timers():
            return configuration(config).get("sessionTimersEnabled") is True and bool(automation_window(cfg,store.read()[1]))
        self.delivery_watch=DeliveryWatch(cfg,store,rt.dispatch_enabled,broker.executor,director=self.director_channel,
            session_timers=session_timers)
        def assess_task(binding,state,issue,storage,fence):
            return run_task_security(cfg,store,rt.capacity,rt.dispatch_enabled,binding,state,issue,storage,fence)
        from .metadata_assessment import MetadataSweep
        self.publications = TaskPublication(cfg,store,rt.dispatch_enabled,security=assess_task,admission=rt.admission,check_start=rt.ensure_current,
                                            metadata=MetadataSweep(cfg,store,rt.dispatch_enabled),lane="main")
        # The steps the process takes itself with no team, and the start of an approved plan, run in their own lanes
        # (task_publication.lane_of): a start that waits on the host never delays a step nearer the merge.
        self.process_steps = TaskPublication(cfg,store,rt.dispatch_enabled,security=assess_task,admission=rt.admission,
                                             check_start=rt.ensure_current,lane="steps")
        self.process_starts = TaskPublication(cfg,store,rt.dispatch_enabled,security=assess_task,admission=rt.admission,
                                              check_start=rt.ensure_current,lane="starts")
        for lane in (self.publications,self.process_steps,self.process_starts):
            lane.restarting = lambda:self.release.deferred is True
        for lane in (self.process_steps,self.process_starts):
            lane.threads_at = self.publications.threads_at
            lane.draft_threads = self.publications.draft_threads
        def session_enabled():
            current=configuration(config)
            return current.get("dispatchEnabled") is True and session_timers()
        self.debts=DebtService(cfg,store,rt.dispatch_enabled,rt.capacity,session_enabled)
        def launch_hourly(slot,row,prepared,cause):
            return launch_reviewer(cfg,store,rt.capacity,workers_enabled,slot,row,prepared,cause)
        def publish_hourly(slot,row,action_id):
            return publish(cfg,store,train_enabled,slot,row,action_id)
        self.scheduled_reviews = ScheduledReview(cfg,store,train_enabled,launch=launch_hourly,publish=publish_hourly)
        self.adjudicator = ReviewService(cfg,store,rt.trust,rt.dispatch_on)
        self.release = ReleaseWatch()
        self.watch_release(store)
        self.snapshot = SnapshotWatch()
        from .worker_tools import WorkerImageWatch
        self.worker_image = WorkerImageWatch(cfg,config,reload_exit=RELEASE_RELOAD_EXIT)
        self.context = ContextMeter()
        from .owner_stop import OwnerStops
        self.owner_stops = OwnerStops(cfg,store,rt.dispatch_enabled)
        from .question_hold import QuestionHolds
        self.question_holds = QuestionHolds(cfg,store,rt.dispatch_enabled)
        from .backlog_structure import Structure
        self.structure = Structure(cfg,store,rt.dispatch_enabled)
        from .question_alerts import QuestionAlerts
        self.question_alerts = QuestionAlerts(cfg,store,rt.dispatch_enabled)
        from .tab_names import TabNames
        self.tab_names = TabNames(cfg)
        from .places import PlaceAudit
        self.places = PlaceAudit(cfg,store,rt.dispatch_enabled,rt.capacity)
        from .wait_faults import WaitFaults
        self.wait_faults = WaitFaults(cfg,store,rt.dispatch_enabled)
        # The train inventory holds out what the hosted validator on the default branch cannot verify; it needs the journal.
        from . import hosted_validator
        hosted_validator.JOURNAL = store
        from .temp_cleanup import Sweeper
        self.cleanup = Sweeper(cfg,store)

    def watch_release(self, store):
        """A new release restarts the broker at once unless a Task publication or a train step that runs a container
        is in flight: then the restart waits for that step while every other service is served as usual."""
        self.release.defer = lambda: uncut_now(self, lambda: train_steps(store))

    def guarded(self, name, run):
        """One service's poll. A fault in it is said once per kind and the services after it are still served: no
        single Task, receipt or remote answer stops the broker or the steps behind it."""
        try:
            run()
        except Exception as error:
            from .seat_yield import fault
            words = fault(error)
            if self.__dict__.setdefault("poll_faults", {}).get(name) != words:
                self.poll_faults[name] = words
                print(f"{name} poll failed:", words, " ".join(str(error).split())[:300], file=sys.stderr, flush=True)
        else:
            self.__dict__.setdefault("poll_faults", {}).pop(name, None)

    def poll(self):
        self.snapshot.poll()
        self.release.poll()
        # A restart that waits for a publication or a train step starts no new one: it leaves when that one ends.
        waiting = self.release.deferred is True
        steps = [("worker image", self.worker_image), ("receipts", self.collector), ("delivery watch", self.delivery_watch),
                 ("director channel", self.director_channel)]
        if not waiting:
            steps.append(("task publication", self.publications))
            steps.append(("process steps", self.process_steps))
            steps.append(("task starts", self.process_starts))
        steps += [("owner stops", self.owner_stops), ("question holds", self.question_holds),
                  ("question alerts", self.question_alerts), ("backlog structure", self.structure), ("backlog", self.debts), ("adjudication", self.adjudicator)]
        if not waiting:
            steps += [("train promotion", self.promotions), ("train build", self.assemblies)]
        steps += [("scheduled reviews", self.scheduled_reviews), ("context meter", self.context),
                  ("tab names", self.tab_names), ("places", self.places), ("wait faults", self.wait_faults),
                  ("temp cleanup", self.cleanup)]
        for name, service in steps:
            self.guarded(name, service.poll)

    def close(self):
        self.delivery_watch.close()
        self.publications.close()
        self.process_steps.close()
        self.process_starts.close()
        self.debts.close()
        self.assemblies.close()
        self.director_channel.close()
        self.adjudicator.close()
        self.promotions.close()
        self.scheduled_reviews.close()
        self.cleanup.close()
        self.worker_image.close()


RELOAD_WAIT = 30
# The train services and the job each one advances. A restart leaves their steps like any other after RELOAD_WAIT:
# a broker that takes up the journal where a publication, a rebuild's publication on a moved base, the principal
# findings, the final description, mark-ready, the hosted validation wait, the merge or its reconciliation was cut
# off ends where an uninterrupted run ends, with no hosted write made twice (test_train_kill_rehearsal).
TRAIN_SERVICES = {"assemblies": "train-build", "promotions": "train-promotion"}
# The steps that run a container: an assembly, a build or a matrix. Its run outlives a broker that leaves and does
# not hold the slot lock, so the next broker would start a second one beside it: two matrices at once fall below the
# memory floor, and two builds race on the train branch. A restart waits for such a step like a Task publication.
HEAVY_STEPS = {"screen-train", "assemble-train", "verify-build", "identify-build-failure", "assemble-promotion",
               "check-promotion-build", "isolate-promotion-build", "verify-train-matrix", "compare-matrix-baseline",
               "resolve-matrix-failures"}
# A Task publication step has no rehearsal of its own: it is never left in the middle either.
UNCUT_SERVICES = ("publications","process_steps","process_starts")
UNCUT_WAIT = 7200


def in_flight(services):
    """The services that have a step running on their own thread, by name."""
    names = []
    for name, service in sorted(vars(services).items()):
        future = getattr(service, "future", None)
        if future is not None and hasattr(future, "done") and not future.done():
            names.append(name)
    return names


def train_steps(store):
    """{service: the step its open job is at} for the train services, read from the journal, or None when the
    journal cannot be read. With several open jobs, a step that runs a container is the one named."""
    try:
        _, state = store.read()
        jobs = [job for job in (state or {}).get("jobs", {}).values() if job.get("state") != "complete"]
    except Exception:
        return None
    found = {}
    for name, kind in TRAIN_SERVICES.items():
        steps = [(job.get("preparation") or {}).get("next") or job.get("next") or ("screen-train" if kind == "train-build" else None)
                 for job in jobs if job.get("job") == kind and (kind != "train-build" or job.get("candidates"))]
        steps = [step for step in steps if step]
        if steps:
            found[name] = next((step for step in steps if step in HEAVY_STEPS), steps[0])
    return found


def uncut(still, at, unknown=False):
    """The services among `still` whose step in flight a restart never cuts off: a Task publication, and a train
    step that runs a container (or one the journal does not name)."""
    return [name for name in still if name in UNCUT_SERVICES
            or (name in TRAIN_SERVICES and (unknown or (at or {}).get(name) in HEAVY_STEPS))]


def uncut_now(services, steps):
    """Those steps in words, each train service with the step it is at, or None when a restart cuts nothing off."""
    still = [name for name in in_flight(services) if name in UNCUT_SERVICES or name in TRAIN_SERVICES]
    if not still:
        return None
    at = steps() if any(name in TRAIN_SERVICES for name in still) else {}
    held = uncut(still, at, at is None)
    return ", ".join(f"{name} at {at[name]}" if (at or {}).get(name) else name for name in held) or None


def restart_on_release(services, *, wait=RELOAD_WAIT, uncut_wait=UNCUT_WAIT, steps=None, out=None, leave=os._exit,
                       clock=time.monotonic):
    """Close the services for a restart on a new release. Every close waits for the step its service has in flight,
    and a Governor case or a review can take many minutes: the broker would dispatch nothing for that long on every
    install. The steps in flight are named and waited for `wait` seconds. After that they are left, a train step
    named with the step it is at: each is fenced by the journal and the new broker takes it up again. Two kinds are
    never left in the middle: a Task publication, and a train step that runs a container (HEAVY_STEPS; a train step
    the journal does not name counts as one). Those are waited for, said once with how long they have run, for at
    most `uncut_wait` seconds."""
    say = out or (lambda text: print(text, file=sys.stderr, flush=True))
    began = clock()
    busy = in_flight(services)
    if busy:
        say(f"Restart on the new release waits up to {int(wait)} seconds for the steps in flight: {', '.join(busy)}")
    closing = threading.Thread(target=services.close, name="release-close", daemon=True)
    closing.start()
    closing.join(wait)
    if not closing.is_alive():
        return
    still = in_flight(services) or busy
    at = steps() if steps and any(name in TRAIN_SERVICES for name in still) else {}
    unknown, at = at is None, at or {}
    label = lambda name: f"{name} at {at[name]}" if at.get(name) else name
    held = uncut(still, at, unknown)
    if held:
        say(f"Restart on the new release waits for {', '.join(label(name) for name in held)}, {int(clock()-began)} seconds so "
            "far: a Task publication is not cut off, and a build or matrix run would go on beside the one the new broker "
            f"starts. It is waited for at most {int(uncut_wait)//60} minutes")
        deadline = began + uncut_wait
        while closing.is_alive() and clock() < deadline and any(name in held for name in in_flight(services)):
            closing.join(min(1, max(0.01, deadline - clock())))
        if not closing.is_alive():
            return
        still = in_flight(services) or [name for name in still if name not in held]
    say(f"Restart on the new release goes ahead after {int(clock()-began)} seconds with "
        f"{', '.join(label(name) for name in still) or 'a service'} still at work: each step is fenced by the journal and "
        "the new broker takes it up again")
    leave(RELEASE_RELOAD_EXIT)


def uncut_left(release, clock=time.monotonic):
    """The seconds an uncut step may still be waited for. The release watch served on while it waited and has used
    part of UNCUT_WAIT already; the restart that follows, which serves nothing, gets only what is left."""
    since = getattr(release, "since", None)
    return UNCUT_WAIT if since is None else max(0, UNCUT_WAIT-(clock()-since))


class Stamped:
    """A text stream that starts every line with its UTC time, so a log line can be placed against the journal."""

    def __init__(self, stream, clock=time.time):
        self.stream, self.clock, self.fresh, self.lock = stream, clock, True, threading.Lock()

    def write(self, text):
        with self.lock:
            out = []
            for piece in text.splitlines(keepends=True):
                if self.fresh:
                    out.append(time.strftime("%H:%M:%SZ ", time.gmtime(self.clock())))
                out.append(piece)
                self.fresh = piece.endswith("\n")
            self.stream.write("".join(out))
            return len(text)

    def __getattr__(self, name):
        return getattr(self.stream, name)


def _serve(rt, args):
    """Serve with every line of the broker's log stamped with its UTC time."""
    plain = sys.stderr
    sys.stderr = plain if isinstance(plain, Stamped) else Stamped(plain)
    try:
        return _serve_stamped(rt, args)
    finally:
        sys.stderr = plain


def _serve_stamped(rt, args):
    # A broker launchd started by exec'ing a `#!` file is corrected and restarted before it serves anything.
    broker_launch.ensure()
    # The serving loop's services read the journal every second each; they share one remote read.
    for signed in (rt.store,getattr(rt.store,"store",None)):
        if hasattr(type(signed),"share_reads"):
            signed.share_reads = 2
    rt.store.recover()
    broker = rt.broker()
    services = ServeServices(rt, broker)
    with AgentChannel(rt.cfg["agentSocket"], broker.apply, poll=services.poll) as channel:
        try:
            channel.serve_forever()
        except SystemExit as stop:
            if stop.code != RELEASE_RELOAD_EXIT:
                services.close()
                raise
            restart_on_release(services,steps=lambda:train_steps(rt.store),uncut_wait=uncut_left(services.release))
            raise
        except BaseException:
            services.close()
            raise
        else:
            services.close()
    return _PRINTED


def _prepare_iteration(rt, args):
    from .preparation import preparation_reviews
    return preparation_reviews(rt.cfg,rt.store,project_binding(rt.cfg["worktree"]),args.iteration,rt.dispatch_on,rt.capacity,task=args.issue)


def _assess_task(rt, args):
    from .analyst import assess,task_review
    operation=assess if args.operation=="assess-requirement" else task_review
    binding=project_binding(rt.cfg["worktree"])
    if args.for_start:
        try:
            check_iteration(binding,args.issue)
        except Refused as error:
            print(json.dumps(dict(issue=args.issue,ready=False,next="correct-task-placement",
                                  gaps=[dict(issue=args.issue,reason=str(error))])))
            return _PRINTED
    receipt=operation(rt.cfg,rt.store,binding,args.issue,rt.dispatch_on,rt.capacity)
    if args.for_start and isinstance(receipt,dict):
        # The start asks this broker, whose journal it is, whether the Task was returned to development after its
        # delivery: the one Task whose board Ready a start may leave. The caller's environment is never consulted.
        from .journal import look
        from .task_start import returned
        state=look(rt.store)[1] or {}
        task=(state.get("tasks") or {}).get(str(args.issue))
        receipt=dict(receipt,returned=bool(task and task.get("stage")=="development"
                                           and str(args.issue) not in (state.get("landedTasks") or {}) and returned(task)))
    return receipt


def _review_pull_request(rt, args):
    from .onboarding_security import review
    return review(rt.cfg,rt.store,args.pr,args.head,issue=args.issue,expected_base=args.base)


def _native_review(rt, args):
    from .native_review_worker import review,result as read_result
    packet=_stdin_json(1048576,"native review input too large")
    if set(packet)=={"root","subject","receipt"}:
        return read_result(rt.cfg,rt.store,packet["receipt"],packet["subject"])
    if set(packet)=={"root","subject","plan"}:
        return review(rt.cfg,rt.store,packet,rt.dispatch_on,rt.capacity)
    raise Refused("invalid native review operation")


def _consume_review_permit(rt, args):
    from .native_review_permits import consume
    packet=_stdin_json(4096,"review exception request too large")
    return consume(rt.store,rt.cfg["machine"],rt.cfg["project"],packet["subject"],packet["phase"],time.time,
                   rt.dispatch_on,packet["used"])


def _record_direction(rt, args):
    from .directions import record_direction
    return record_direction(rt.cfg,rt.store,_stdin_json(32768,"owner direction too large"))


def _receive_worker(rt, args):
    return receive(rt.cfg,rt.store,args.action,enabled=rt.dispatch_enabled)


def _import_merge(rt, args):
    return import_landed_task(rt.store,rt.cfg["machine"],project_binding(rt.cfg["worktree"]),args.issue,args.pr,args.head)


def _native_governor(rt, args):
    from .native_governor import decide_native
    return decide_native(rt.cfg,rt.store,rt.trust,_stdin_json(1048576,"native Governor request too large"),rt.dispatch_on)


def _link_task(rt, args):
    return link_task(rt.cfg,rt.store,project_binding(rt.cfg["worktree"]),args.parent,args.issue,rt.dispatch_on)


def _create_filing(rt, args):
    payload=_stdin_json(524288,"Task creation input too large")
    cfg,store,enabled=rt.cfg,rt.store,rt.dispatch_on
    binding=project_binding(cfg["worktree"])
    if args.operation=="create-requirement":
        from .feature_filing import open_planned_requirement
        return open_planned_requirement(cfg,store,binding,payload["finding"],payload["proposal"],enabled)
    if args.operation=="create-debt":
        return open_debt_requirement(cfg,store,binding,payload["finding"],payload["proposal"],enabled)
    if args.operation=="create-question":
        return open_question(cfg,store,binding,payload["question"],payload["proposal"],enabled)
    return create_task(cfg,store,binding,args.parent,payload,enabled)


def _rebalance_iterations(rt, args):
    """The one-off rebalance of overfull iterations (runtime/iteration_rebalance): a dry run unless --apply."""
    from .iteration_limits import REQUIREMENTS,TASKS,LimitError,for_project
    from .iteration_rebalance import claimed_issues,rebalance
    binding=project_binding(rt.cfg["worktree"])
    if args.repair:
        from .iteration_rebalance import repair
        from .tracker import query
        return repair(binding,query,apply=args.apply)
    try:
        caps=for_project(binding)
    except LimitError as error:
        raise Refused(error.reason) from None
    if args.requirement_cap is not None:
        caps[REQUIREMENTS]=args.requirement_cap
    if args.task_cap is not None:
        caps[TASKS]=args.task_cap
    _,state=rt.store.read()
    from .tracker import query
    return rebalance(binding,args.chain,caps,claimed_issues(state),query,apply=args.apply)


def _ancestor_blockers(rt, args):
    """Read-only: which open Tasks of the current and next iteration their Requirement or Feature blockers would hold."""
    from .ancestor_blockers import report
    named=[title.strip() for title in args.iterations.split(",") if title.strip()] if args.iterations else None
    return report(project_binding(rt.cfg["worktree"]),iterations=named)


def _inventory_due(rt, args):
    from . import job_detach
    if args.worker is not None:
        # The detached worker of a check: runs the collection and writes its answer where the caller reads it.
        at = datetime.fromisoformat(args.worker_at)
        job_detach.work(rt,args,lambda failed:_collect_inline(rt,args,at,failed,resume=True))
        return _PRINTED
    if job_detach.applies(args):
        return job_detach.answer(rt,args,argv_for(kit_root()/"bin/process-broker","inventory-due",
                                 "--config",args.config,"--job",args.job,*(["--now"] if args.now else ["--since-ms",str(args.since_ms)])))
    return _collect_inline(rt,args,datetime.now(timezone.utc))


def _collect_inline(rt, args, now, on_fault=None, resume=False):
    if args.now:
        return collect_now(rt.cfg,rt.store,now,args.job,on_fault=on_fault) if on_fault else collect_now(rt.cfg,rt.store,now,args.job)
    if args.slot is not None:
        return slot_rows(rt.cfg,rt.store,args.job,args.slot)
    since = datetime.fromtimestamp(args.since_ms/1000,timezone.utc) if args.since_ms is not None else None
    if on_fault:
        return collect_due(rt.cfg,rt.store,now,job_name=args.job,since=since,on_fault=on_fault,resume=resume)
    return collect_due(rt.cfg,rt.store,now,job_name=args.job,since=since)


def _open_director(rt, args):
    cfg=rt.cfg
    result = attach_director(cfg,rt.store,args.terminal) if args.terminal else open_director(cfg, rt.store)
    if result.get("terminal") and result["machine"] == cfg["machine"] and result["state"] == "launched":
        prepare_start(args.config, cfg, rt.store, rt.trust, result["terminal"])
    return result


def _prepare_start(rt, args):
    return prepare_start(args.config, rt.cfg, rt.store, rt.trust, args.terminal)


def _reconcile(rt, args):
    if not args.action:
        raise Refused("reconciliation requires an action ID")
    return reconcile_launch(rt.store, args.action, rt.cfg["machine"],
                            lambda action, owner: find_launch(action, owner, rt.cfg["worktree"]))


def _commission_challenge(rt, args):
    return challenge(rt.challenges, rt.cfg["project"], rt.cfg["machine"])


def _state(rt, args):
    revision,state=rt.store.read()
    return {"revision":revision,"state":state}


def _places(rt, args):
    """Read-only: every open pull request with its Task and its place, one line each, then the same as JSON."""
    from .places import report
    found=report(rt.cfg,rt.store,getattr(rt,"capacity",None))
    for text in found["lines"]:
        print(text,file=sys.stderr)
    return found


def _under_work(rt, args):
    """Read-only: every Task under work with who it waits on and since when, from the journal alone."""
    from .foresee import under_work
    return under_work(rt.store, cfg=rt.cfg)


def _foresee(rt, args):
    """Read-only: for every Task and pull request in delivery, the gates it faces next and who owns the outcome."""
    from .foresee import report
    found=report(rt.cfg,rt.store,rt.project_capacity)
    for text in found["lines"]:
        print(text,file=sys.stderr)
    return found


def _governed_case(rt, request):
    """The signed case, carrying any owner directions as measured evidence."""
    case=request["case"]
    validate_packet(case)
    _,state=rt.store.read()
    directions=effective(rt.cfg,state,case["issue"],case["action"])
    if directions:
        try:
            measured=json.loads(case["evidence"])
        except ValueError:
            measured=None
        if not isinstance(measured,dict):
            measured=dict(measurement=case["evidence"])
        evidence=json.dumps(dict(measured,ownerDirections=directions),sort_keys=True)
        case=dict(case,evidence=evidence,measurement=hashlib.sha256(evidence.encode()).hexdigest())
    return case,directions


def _govern(rt, args):
    cfg,store,trust=rt.cfg,rt.store,rt.trust
    packet=_stdin_json(131072,"request too large")
    request = packet["request"]
    trust.verify(request, packet["signature"], "process-evidence")
    if (set(request) != {"operation","case","epoch","expires"}
            or request["operation"] != "govern"
            or type(request["expires"]) is not int or request["expires"] <= time.time()):
        raise Refused("invalid governor evidence authorization")
    case,directions=_governed_case(rt,request)
    with tempfile.TemporaryDirectory(dir=cfg["governorScratch"]) as workspace:
        target=governor_target(cfg)
        result = decide_case(store, cfg["machine"], request["epoch"], case, trust,
            cfg["governorEvidence"], lambda case: invoke(case,workspace,trust,cfg["governorSigningKey"],target=target),
            target=target)
    if case["action"].startswith("review/"):
        apply_review_ruling(store,cfg["machine"],request["epoch"],case,result,
                           direction_ids=[r["id"] for r in directions])
    if result.get("outcome"):
        _,current=store.read()
        deliver_branches(cfg,current,trust)
    queue_question(cfg,store,request["epoch"],case,result)
    return result


def _commission_enroll(rt, args):
    cfg=rt.cfg
    packet=_stdin_json(131072,"request too large")
    request = packet["challenge"]
    if request["project"] != cfg["project"] or request["machine"] != cfg["machine"]:
        raise Refused("commissioning challenge belongs to another broker")
    uncommissioned = SignedJournal(rt.journal, cfg["project"], rt.trust)
    enroll(rt.challenges, request, packet["attestation"], packet["signature"],
          rt.trust, uncommissioned, rt.witness)
    return {"revision": rt.store.read()[0]}


def _apply(rt, args):
    packet=_stdin_json(131072,"request too large")
    request = packet["request"]
    if not isinstance(request, dict):
        raise Refused("invalid broker request")
    if request.get("operation") in {"start", "retire"} and request.get("machine") != rt.cfg["machine"]:
        raise Refused("Director ownership operation belongs to another machine")
    return rt.broker().apply(request,packet["signature"])


HANDLERS = {"serve":_serve,"prepare-iteration":_prepare_iteration,"assess-requirement":_assess_task,"task-ready":_assess_task,
            "review-onboarding":_review_pull_request,"review-task-pr":_review_pull_request,"native-review":_native_review,
            "consume-review-permit":_consume_review_permit,"record-direction":_record_direction,"receive-worker":_receive_worker,
            "import-merge":_import_merge,"native-governor":_native_governor,"link-task":_link_task,
            "create-task":_create_filing,"create-debt":_create_filing,"create-question":_create_filing,"create-requirement":_create_filing,
            "inventory-due":_inventory_due,"rebalance-iterations":_rebalance_iterations,"ancestor-blockers":_ancestor_blockers,"open-director":_open_director,"prepare-start":_prepare_start,"reconcile":_reconcile,
            "commission-challenge":_commission_challenge,"state":_state,"places":_places,"foresee":_foresee,"under-work":_under_work,"govern":_govern,"commission-enroll":_commission_enroll,
            "apply":_apply}


# Seconds a serving broker waits before it starts again after the journal's remote gave no answer.
REMOTE_WAIT = 30


def _run_operation(args, *, sleep=time.sleep):
    """Run the operation. A serving broker whose remote cannot be reached waits and starts again: exiting hands the
    same failure to the service manager, which restarts it at once and asks the remote even more often."""
    from .journal import RemoteUnavailable
    while True:
        try:
            return HANDLERS[args.operation](BrokerRuntime(args),args)
        except RemoteUnavailable as error:
            if args.operation != "serve":
                raise
            print(f"Broker start waits {REMOTE_WAIT} s: {error}",file=sys.stderr,flush=True)
            sleep(REMOTE_WAIT)


def main(argv=None):
    parser,args=_parse(argv)
    try:
        result=_run_operation(args)
        if result is not _PRINTED:
            print(json.dumps(result,sort_keys=True))
    except (BudgetExhausted,ReviewStopped) as error:
        parser.exit(5,str(error)+"\n")
    except (RuntimeError,ValueError,KeyError,OSError,subprocess.SubprocessError) as error:
        parser.exit(3,str(error)+"\n")
