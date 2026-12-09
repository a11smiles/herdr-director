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
from .herdr import find_director, find_launch, helper, launched, live_terminals, start_director, verify_director_session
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
        brief = "start"
        cmd = launch_argv(spec["harness"], "director", brief, spec.get("model"))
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
        if args.operation == "serve":
            store.recover()
            broker = Broker(cfg["project"], store, trust,
                            {k:destination(cfg,store,k) for k in cfg["targets"]}, machine=cfg["machine"], capacity=capacity, archive_plan=archive_plan, load_finding=finding, review_deadline=cfg.get("acknowledgmentDeadlineSeconds") or 1800, **evidence)
            collector = ReceiptCollector(cfg, store)
            def train_enabled():
                return configuration(args.config).get("trainEnabled") is True and automation_window(cfg,store.read()[1])
            def workers_enabled():
                current = configuration(args.config)
                return current.get("dispatchEnabled") is True and train_enabled()
            def assess_principal(slot,job,storage,observe):
                return launch_principal(cfg,store,capacity,workers_enabled,slot,job,storage,observe)
            promotions = PromotionService(cfg,store,train_enabled,principal=assess_principal)
            assemblies = AssemblyService(cfg,store,train_enabled)
            def dispatch_enabled():
                return configuration(args.config).get("dispatchEnabled") is True and bool(automation_window(cfg,store.read()[1]))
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
            result = receive(cfg,store,args.action)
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
