"""Dispatch signed requests to preconfigured isolated Herdr targets, or read back an existing action."""
import argparse
from datetime import datetime, timezone
import json
import hashlib
from pathlib import Path
import os
import subprocess
import sys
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
from .promotion import PromotionService
from .assembly_service import AssemblyService
from .scheduled_review import ScheduledReview
from .reviewer_launch import launch_reviewer,launch_principal,run_task_security
from .delivery_publish import publish
from .adjudication import ReviewService
from .alerts import queue_question
from .broker import Broker
from .commission import challenge, enroll
from .dispatch import Refused
from .harness import launch_argv
from .herdr import find_director, find_launch, helper, launched, live_terminals, start_director, verify_director_session,worker_launch_parent
from .director import automation_window, caller_identity, claim, finished_local_launch, open_session
from .director_channel import DirectorChannel, mount_mailbox
from .task_links import link_task
from .task_create import create_task
from .debt_filing import DebtService,open_debt_requirement
from .handoff import package
from .handoff_transport import restore_retirement
from .effects import reconcile_launch,send_herdr,NotDelivered
from .journal import Conflict, Journal, SignedJournal
from .machine_capacity import MachineJournal
from .job_cli import collect_due
from .receipts import ObservedHead
from .worker import worker_argv
from .hosted_worker import governed_command
from .workspace import checkout, mount_checkout
from .worker_receipts import ReceiptCollector, issue_grant, receive, source_for, load_review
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
        brief = (spec["brief"] + "\nAssigned action: " + action["id"] + "\nWritten criteria:\n" +
                 "\n".join(task["criteria"]) + "\nAfter reading the assignment run /run/process-grant/process-worker ack. "
                 "Read /run/process-grant/guidance/herdr.md and worker.md in that directory. "
                 "The installed hc and herdr-app manuals are alongside them for on-demand reference. "
                 "Submit the disposition with /run/process-grant/process-worker settle <disposition>. "
                 "For a plan, conformance, or QA revision use settle revision-required <finding.json>. "
                 "Provide kind=criterion-gap with the exact criterion or kind=extra-step with the corresponding "
                 "entry from /run/process-grant/review-steps.json, "
                 "plus distinct expected and observed results. Incidental findings go to the architect separately.")
        correction = None
        proof_evidence=None
        if action.get("proofEvidence"):
            proof_evidence=read_plan(Path(config["witness"]).with_suffix(".review-evidence"),action["proofEvidence"])
            brief+=" Read proof-evidence.json. Reproduce its observation on the assigned head. Keep any probe deadline separate from product behavior."
        if action.get("proofAssignment"):
            purpose=action["proofAssignment"]["purpose"]
            brief+=f" Read proof-assignment.json. Its purpose is {purpose}. Submit settle approved <proof.json> with the red and green observations described in worker.md."
        qa = None
        lane = None
        prior_handoff = None
        if stage == "development":
            from .scope_intake import delivery_lane
            lane = delivery_lane(config, task)
            if lane:
                brief += (f"\nInclude exactly one Lane: {lane} line in every task commit message, "
                          f"including the failing-test commit. Cite Refs #{action['issue']} in each. "
                          "Verify the entire assigned commit range before settlement.")
        if stage=="refinement":
            brief += ("\nDraft the scoped plan from the written criteria and repository. Quote each criterion in its "
                      "own ## Criterion N section. State its concrete deliverable, actual prerequisites and observable "
                      "pass or fail result. Define shared operations once and cite them from the applicable criteria. "
                      "For generated inventories identify the source pin, generation step and coverage comparison. List each changed path "
                      "as a backticked bullet in ## Scope. Submit settle approved <draft.json> with issue, previous, "
                      f'and text. Use issue {action["issue"]} and previous {json.dumps(action["previousPlan"])}. '
                      "The project's registered independent plan reviewer decides approval.")
            if task.get("resourceAssessment"):
                brief += (" Include resources with the boolean fields sql and heavy, based on the project's "
                          "actual test and implementation requirements. The broker takes file claims from ## Scope.")
        if action.get("plan"):
            brief += "\nRead the assigned plan at /run/process-grant/plan.md."
        if stage=="plan":
            brief+=("\nUse review-input.json to locate the written criterion, proposed work and shared checks in plan.md. "
                    "Review every criterion in one pass. Report all blockers together as "
                    "{kind:plan-findings,findings:[...]} using the scoped finding fields above. "
                    "Identify the plan location, actual counterexample and smallest check that clears each blocker. "
                    "Approve when all written criteria are satisfied within scope.")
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
        if stage=="completion":
            digest = state["actions"][task["qaReceipt"]]["assessment"]
            qa = read_plan(Path(config["witness"]).with_suffix(".qa-evidence"),digest)
            brief += ("\nPrepare the project's PR title and body using the verified QA report at /run/process-grant/qa.json. "
                      "Close only the assigned Task and retain its QA evidence. Follow the project's branch naming and PR template. "
                      "Submit settle approved <pr.json> with fields issue, head, qa, branch, title, body. "
                      f'The head is {action["inputHead"]} and the QA digest is {digest}.')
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
                      "If your assessor entry is missing, use only this registered identity: "+json.dumps(action["metadataArchitect"]))
            if action.get("metadataRefusal"):
                brief+="\nThe prior submission was refused: "+action["metadataRefusal"]
        if "gateEvidence" in action:
            correction=json.loads(read_plan(Path(config["witness"]).with_suffix(".pr-evidence"),action["gateEvidence"]))
            brief += "\nAddress only the measured delivery gate in /run/process-grant/correction.json within the approved scope."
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
        directions=effective(config,state,action["issue"],action["stage"]+"/"+action["id"])
        if directions:
            brief+="\nRead the applicable owner instructions in /run/process-grant/directions.json."
        if action.get("interruptedWork"):
            brief+="\nResume the previous developer's scoped work from /run/process-grant/interrupted-work.tar. Read its manifest and compare the files with the approved plan before committing. Keep the required tests, attribution and review gates."
        command=launch_argv(spec["harness"],spec["role"],brief,spec.get("model"))
        source = source_for(config, state, action["issue"])
        writable = stage == "development"
        target = checkout(config["checkoutRoot"], source["repository"], config["project"],
                          action["id"], source["revision"], writable=writable,
                          verified_history=bool(task.get("artifact")),branch=(task.get("started") or {}).get("branch"))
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
                                 proof_evidence=proof_evidence,cases=cases,qa_commands=commands,lane=lane)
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
                attach_stage(action_area(config,lead["id"]),target.parent,action["id"],brief)
                return lead["terminal"]
            worker=governed_command(spec,worker,config["workerImage"],target.parent/"grant")
            call=helper(worker_launch_parent(state,action["id"]),"task-"+action["id"][:20],config["worktree"],action["id"],worker,
                        project=config["project"],issue=action["issue"],role=spec["role"])
        except Exception:
            release(target.parent, config["project"], action["id"])
            (target.parent/"grant/key").unlink(missing_ok=True)
            raise
        try:
            return send_herdr(call)
        except NotDelivered:
            release(target.parent,config["project"],action["id"])
            (target.parent/"grant/key").unlink(missing_ok=True)
            raise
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
    for _ in range(8):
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


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation",choices=["apply","state","serve","reconcile","import-merge","link-task","create-task","create-debt","create-requirement","create-question","assess-requirement","task-ready","prepare-iteration","record-direction","consume-review-permit","native-review","review-onboarding","review-task-pr","receive-worker","prepare-start","open-director","govern","native-governor","inventory-due","commission-challenge","commission-enroll"])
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
    parser.add_argument("--terminal")
    parser.add_argument("--config",type=Path,required=True)
    args=parser.parse_args(argv)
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
    if (args.job is not None or args.since_ms is not None) and args.operation != "inventory-due":
        parser.error("job selection belongs to inventory-due")
    try:
        cfg=configuration(args.config)
        trust=Authority(cfg["allowedSigners"])
        journal = Journal(cfg["cache"], cfg["remote"])
        witness = ObservedHead(Path(cfg["witness"]))
        store = SignedJournal(journal, cfg["project"], trust, cfg.get("signingKey"), witness)
        machine_home = Path.home() / ".process" / "state" / "admission"
        def project_capacity():
            binding = project_binding(cfg["worktree"])
            if binding["slug"] != cfg["project"]:
                raise Refused("project capacity registration changed")
            from .settings import shared_settings
            cap = binding["project"].get("director",{}).get("settings",{}).get("sessionCap")
            if cap is None:
                cap=shared_settings()["director"]["settings"]["sessionCap"]
            if type(cap) is not int or cap < 1:
                raise Refused("invalid project issue cap")
            _,snapshot=store.read()
            return cap, live_terminals(cfg["project"],state=snapshot)
        if args.operation != "state":
            store = MachineJournal(store, machine_home, cfg["project"], cfg["machine"], project_capacity)
        challenges = Path(cfg["witness"]).with_suffix(".challenges")
        def capacity():
            current = configuration(args.config)
            if current.get("project") != cfg["project"] or current.get("machine") != cfg["machine"]:
                raise Refused("broker registration changed")
            if current.get("dispatchEnabled") is not True:
                raise Refused("project dispatch is paused")
            return project_capacity()
        def archive_plan(text, criteria):
            return save_plan(Path(cfg["witness"]).with_suffix(".plans"), text, criteria)
        def finding(action):
            return load_review(cfg,action)
        measurements = Path(cfg["witness"]).with_suffix(".measurements")
        def admission(state,issue):
            result = project_admission(cfg,state,issue)
            if board_action_enabled(project_binding(cfg["worktree"])["project"], "startTask"):
                result["requiresStart"]=True
            if cfg.get("automaticSources") and str(issue) not in cfg.get("taskSources",{}):
                result["source"] = prepare_source(cfg,state,issue,project_binding(cfg["worktree"]))
            return result
        def ensure_current(issue):
            from .analyst import require_task_review
            binding=project_binding(cfg["worktree"])
            check_iteration(binding,issue)
            require_task_review(cfg,store,binding,issue,lambda:configuration(args.config).get("dispatchEnabled") is True,capacity)
        evidence = dict(project_admission=admission,targets=cfg.get("targets",{}),premise_config=cfg,
                        read_plan_text=lambda digest:read_plan(Path(cfg["witness"]).with_suffix(".plans"),digest).decode(),
                        check_interrupted=lambda state,issue,source,plan:verify_interrupted_work(
                            cfg,source,plan,source_for(cfg,state,issue)["revision"]),
                        check_iteration=ensure_current,
                        check_registration=(lambda issue,observed,criteria:check_registration_target(
                            project_binding(cfg["worktree"]),issue,observed,criteria)) if cfg.get("automaticSources") else None,
                        archive_handoff=lambda state,tip,successor:package(cfg,state,tip,successor),
                        restore_handoff=lambda state,archive:restore_retirement(cfg,state,archive),
                        archive_measurement=lambda data:save_bytes(measurements,data),
                        load_measurement=lambda digest:json.loads(read_plan(measurements,digest)))
        def dispatch_enabled():
            return configuration(args.config).get("dispatchEnabled") is True and bool(automation_window(cfg,store.read()[1]))
        if args.operation == "serve":
            store.recover()
            broker = Broker(cfg["project"], store, trust,
                            {k:destination(cfg,store,k) for k in cfg["targets"]}, machine=cfg["machine"], capacity=capacity, archive_plan=archive_plan, load_finding=finding, review_deadline=cfg.get("acknowledgmentDeadlineSeconds") or 1800, **evidence)
            collector = ReceiptCollector(cfg, store, enabled=dispatch_enabled)
            def train_enabled():
                return configuration(args.config).get("trainEnabled") is True and automation_window(cfg,store.read()[1])
            def workers_enabled():
                current = configuration(args.config)
                return current.get("dispatchEnabled") is True and train_enabled()
            def assess_principal(slot,job,storage,observe):
                return launch_principal(cfg,store,capacity,workers_enabled,slot,job,storage,observe)
            promotions = PromotionService(cfg,store,train_enabled,principal=assess_principal)
            assemblies = AssemblyService(cfg,store,train_enabled)
            from .registration import activate_start_defaults
            director_channel = DirectorChannel(cfg,store,broker,trust,enabled=dispatch_enabled,inventory_capacity=project_capacity,
                on_start=lambda state:activate_start_defaults(args.config,cfg,state))
            def session_timers():
                return configuration(args.config).get("sessionTimersEnabled") is True and bool(automation_window(cfg,store.read()[1]))
            delivery_watch=DeliveryWatch(cfg,store,dispatch_enabled,broker.executor,director=director_channel,
                session_timers=session_timers)
            def assess_task(binding,state,issue,storage,fence):
                return run_task_security(cfg,store,capacity,dispatch_enabled,binding,state,issue,storage,fence)
            publications = TaskPublication(cfg,store,dispatch_enabled,security=assess_task,admission=admission,check_start=ensure_current)
            def session_enabled():
                current=configuration(args.config)
                return current.get("dispatchEnabled") is True and session_timers()
            debts=DebtService(cfg,store,dispatch_enabled,capacity,session_enabled)
            def launch_hourly(slot,row,prepared,cause):
                return launch_reviewer(cfg,store,capacity,workers_enabled,slot,row,prepared,cause)
            def publish_hourly(slot,row,action_id):
                return publish(cfg,store,train_enabled,slot,row,action_id)
            scheduled_reviews = ScheduledReview(cfg,store,train_enabled,launch=launch_hourly,publish=publish_hourly)
            adjudicator = ReviewService(cfg,store,trust,lambda: configuration(args.config).get("dispatchEnabled") is True)
            def poll():
                collector.poll()
                delivery_watch.poll()
                director_channel.poll()
                publications.poll()
                debts.poll()
                adjudicator.poll()
                promotions.poll()
                assemblies.poll()
                scheduled_reviews.poll()
            with AgentChannel(cfg["agentSocket"], broker.apply, poll=poll) as channel:
                try:
                    channel.serve_forever()
                finally:
                    delivery_watch.close()
                    publications.close()
                    debts.close()
                    assemblies.close()
                    director_channel.close()
                    adjudicator.close()
                    promotions.close()
                    scheduled_reviews.close()
            return
        if args.operation=="prepare-iteration":
            from .preparation import preparation_reviews
            enabled=lambda:configuration(args.config).get("dispatchEnabled") is True
            result=preparation_reviews(cfg,store,project_binding(cfg["worktree"]),args.iteration,enabled,capacity,task=args.issue)
            print(json.dumps(result,sort_keys=True))
            return
        if args.operation in {"assess-requirement","task-ready"}:
            from .analyst import assess,task_review
            enabled=lambda:configuration(args.config).get("dispatchEnabled") is True
            operation=assess if args.operation=="assess-requirement" else task_review
            binding=project_binding(cfg["worktree"])
            if args.for_start:
                try:
                    check_iteration(binding,args.issue)
                except Refused as error:
                    print(json.dumps(dict(issue=args.issue,ready=False,next="correct-task-placement",
                                          gaps=[dict(issue=args.issue,reason=str(error))])))
                    return
            result=operation(cfg,store,binding,args.issue,enabled,capacity)
            print(json.dumps(result,sort_keys=True))
            return
        if args.operation in {"review-onboarding","review-task-pr"}:
            from .onboarding_security import review
            result=review(cfg,store,args.pr,args.head,issue=args.issue,expected_base=args.base)
        elif args.operation=="native-review":
            from .native_review_worker import review,result as read_result
            raw=sys.stdin.buffer.read(1048577)
            if len(raw)>1048576:
                raise Refused("native review input too large")
            packet=json.loads(raw)
            if set(packet)=={"root","subject","receipt"}:
                result=read_result(cfg,store,packet["receipt"],packet["subject"])
            elif set(packet)=={"root","subject","plan"}:
                result=review(cfg,store,packet,lambda:configuration(args.config).get("dispatchEnabled") is True,capacity)
            else:
                raise Refused("invalid native review operation")
        elif args.operation=="consume-review-permit":
            from .native_review_permits import consume
            raw=sys.stdin.buffer.read(4097)
            if len(raw)>4096:
                raise Refused("review exception request too large")
            packet=json.loads(raw)
            result=consume(store,cfg["machine"],cfg["project"],packet["subject"],packet["phase"],time.time,
                           lambda:configuration(args.config).get("dispatchEnabled") is True,packet["used"])
        elif args.operation=="record-direction":
            from .directions import record_direction
            raw=sys.stdin.buffer.read(32769)
            if len(raw)>32768:
                raise Refused("owner direction too large")
            result=record_direction(cfg,store,json.loads(raw))
        elif args.operation == "receive-worker":
            result = receive(cfg,store,args.action,enabled=dispatch_enabled)
        elif args.operation == "import-merge":
            result = import_landed_task(store,cfg["machine"],project_binding(cfg["worktree"]),args.issue,args.pr,args.head)
        elif args.operation=="native-governor":
            from .native_governor import decide_native
            raw=sys.stdin.buffer.read(1048577)
            if len(raw)>1048576:
                raise Refused("native Governor request too large")
            result=decide_native(cfg,store,trust,json.loads(raw),lambda:configuration(args.config).get("dispatchEnabled") is True)
        elif args.operation=="link-task":
            result=link_task(cfg,store,project_binding(cfg["worktree"]),args.parent,args.issue,
                             lambda:configuration(args.config).get("dispatchEnabled") is True)
        elif args.operation in {"create-task","create-debt","create-question","create-requirement"}:
            raw = sys.stdin.buffer.read(524289)
            if len(raw) > 524288:
                raise Refused("Task creation input too large")
            payload=json.loads(raw)
            enabled=lambda:configuration(args.config).get("dispatchEnabled") is True
            binding=project_binding(cfg["worktree"])
            if args.operation=="create-requirement":
                from .feature_filing import open_planned_requirement
                result=open_planned_requirement(cfg,store,binding,payload["finding"],payload["proposal"],enabled)
            elif args.operation=="create-debt":
                result=open_debt_requirement(cfg,store,binding,payload["finding"],payload["proposal"],enabled)
            elif args.operation=="create-question":
                result=open_question(cfg,store,binding,payload["question"],payload["proposal"],enabled)
            else:
                result=create_task(cfg,store,binding,args.parent,payload,enabled)
        elif args.operation == "inventory-due":
            since = datetime.fromtimestamp(args.since_ms/1000,timezone.utc) if args.since_ms is not None else None
            result = collect_due(cfg,store,datetime.now(timezone.utc),job_name=args.job,since=since)
        elif args.operation == "open-director":
            result = attach_director(cfg,store,args.terminal) if args.terminal else open_director(cfg, store)
            if result.get("terminal") and result["machine"] == cfg["machine"] and result["state"] == "launched":
                prepare_start(args.config, cfg, store, trust, result["terminal"])
        elif args.operation == "prepare-start":
            result = prepare_start(args.config, cfg, store, trust, args.terminal)
        elif args.operation == "reconcile":
            if not args.action:
                raise Refused("reconciliation requires an action ID")
            result = reconcile_launch(store, args.action, cfg["machine"],
                                      lambda action, owner: find_launch(action, owner, cfg["worktree"]))
        elif args.operation == "commission-challenge":
            result = challenge(challenges, cfg["project"], cfg["machine"])
        elif args.operation=="state":
            revision,state=store.read()
            result={"revision":revision,"state":state}
        else:
            data=sys.stdin.buffer.read(131073)
            if len(data)>131072:raise Refused("request too large")
            packet=json.loads(data)
            if args.operation == "govern":
                request = packet["request"]
                trust.verify(request, packet["signature"], "process-evidence")
                if (set(request) != {"operation","case","epoch","expires"}
                        or request["operation"] != "govern"
                        or type(request["expires"]) is not int or request["expires"] <= time.time()):
                    raise Refused("invalid governor evidence authorization")
                case=request["case"]
                validate_packet(case)
                _,state=store.read()
                directions=effective(cfg,state,case["issue"],case["action"])
                if directions:
                    try:
                        measured=json.loads(case["evidence"])
                    except ValueError:
                        measured=None
                    if not isinstance(measured,dict):
                        measured=dict(measurement=case["evidence"])
                    evidence=json.dumps(dict(measured,ownerDirections=directions),sort_keys=True)
                    case=dict(case,evidence=evidence,measurement=hashlib.sha256(evidence.encode()).hexdigest())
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
                print(json.dumps(result,sort_keys=True))
                return
            if args.operation == "commission-enroll":
                request = packet["challenge"]
                if request["project"] != cfg["project"] or request["machine"] != cfg["machine"]:
                    raise Refused("commissioning challenge belongs to another broker")
                uncommissioned = SignedJournal(journal, cfg["project"], trust)
                enroll(challenges, request, packet["attestation"], packet["signature"],
                      trust, uncommissioned, witness)
                print(json.dumps({"revision": store.read()[0]}, sort_keys=True))
                return
            request = packet["request"]
            if not isinstance(request, dict):
                raise Refused("invalid broker request")
            if request.get("operation") in {"start", "retire"} and request.get("machine") != cfg["machine"]:
                raise Refused("Director ownership operation belongs to another machine")
            broker=Broker(cfg["project"],store,trust,{k:destination(cfg,store,k) for k in cfg["targets"]},
                          machine=cfg["machine"], capacity=capacity, archive_plan=archive_plan, load_finding=finding, review_deadline=cfg.get("acknowledgmentDeadlineSeconds") or 1800, **evidence)
            result=broker.apply(request,packet["signature"])
        print(json.dumps(result,sort_keys=True))
    except (BudgetExhausted,ReviewStopped) as error:
        parser.exit(5,str(error)+"\n")
    except (RuntimeError,ValueError,KeyError,OSError,subprocess.SubprocessError) as error:
        parser.exit(3,str(error)+"\n")
