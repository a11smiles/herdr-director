"""Project entry points for the isolated development runtime."""

import argparse
from datetime import date
import json
from pathlib import Path
import hashlib
import os
import signal
import stat
import subprocess
import sys

from .config import broker_config, project_binding
from .launch_argv import argv_for
from .tracker import selection_queue
from .jobs import MANAGED_JOBS
from .iteration import selected_iteration
from .dispatch import Refused, new_state
from .context import recovery_brief
from .journal import Journal
from .herdr import address
from .transport import submit
from .authority import Authority
from .update import verify_current
from .registration import initialize_project, register
from .migration import inspect_existing_task
from .requirement_size import requirement_size
from .handoff_transport import receive as receive_handoff,transmit as transmit_handoff


def agent_socket(slug):
    # Keep the filesystem address within Darwin's sockaddr_un limit.
    return Path.home() / ".process" / "channels" / broker_config(slug).stem[:24]


def director_packet(slug, operation):
    terminal = os.environ.get("HC_TERMINAL_ID")
    if terminal:
        terminal_id = hashlib.sha256(address(terminal).encode()).hexdigest()
        path = broker_config(slug).with_suffix("." + operation + "s") / (terminal_id + ".json")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise Refused("start authorization must be an owner-private regular file")
            raw = source.read(131073)
    else:
        if sys.stdin.isatty():
            raise Refused("start requires a registered Herdr terminal or signed input")
        raw = sys.stdin.buffer.read(131073)
    if len(raw) > 131072:
        raise Refused("start authorization too large")
    request = json.loads(raw)["request"]
    if request["operation"] != operation or request["project"] != slug:
        raise Refused("Director authorization must match requested operation and project")
    if terminal and request["terminal"] != terminal:
        raise Refused("start authorization belongs to another terminal")
    return raw


def broker_request(slug, operation, raw=b"", *, flags=(), timeout=60):
    config = broker_config(slug)
    from . import kit_root
    program = kit_root() / "bin/process-broker"  # never the caller's private snapshot: the broker's worker outlives it
    reply = subprocess.run(
        argv_for(program, operation, "--config", config, *flags), input=raw, capture_output=True, timeout=timeout
    )
    if reply.returncode:
        raise Refused(reply.stderr.decode(errors="replace").strip() or "broker refused request")
    return json.loads(reply.stdout)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="process")
    commands = parser.add_subparsers(dest="operation", required=True)
    commands.add_parser("verify")
    doctor = commands.add_parser("doctor", help="say in plain words whether typing start will work for this project on this machine")
    doctor.add_argument("--project", type=Path, default=Path("."))
    doctor.add_argument("--json", action="store_true")
    initialize = commands.add_parser("init-project", help="install project.json and the hosted train validator in a checkout")
    initialize.add_argument("--project", type=Path, required=True)
    initialize.add_argument("--repo", required=True)
    public_entries={
        "director-state":"scripts/director-state","director-state.py":"scripts/director-state.py",
    }
    entry=commands.add_parser("entry",help="run an installed project compatibility entry")
    entry.add_argument("name",choices=public_entries)
    entry.add_argument("arguments",nargs=argparse.REMAINDER)
    native=commands.add_parser("native-governor",help="decide or resume an authenticated Director fact packet")
    native.add_argument("command",choices=["decide","measure","outcome"])
    native.add_argument("issue",type=int)
    native.add_argument("case")
    native.add_argument("packet",type=Path,nargs="?")
    native.add_argument("--reopen")
    native.add_argument("--revision",type=int)
    native.add_argument("--project",type=Path,default=Path.cwd())
    direction=commands.add_parser("record-direction",help="record a sourced instruction from the owning host")
    direction.add_argument("--project",type=Path,required=True)
    recovery=commands.add_parser("plan-recovery",help="read the authenticated decision for one measured plan history")
    recovery.add_argument("--project",type=Path,required=True)
    recovery.add_argument("--issue",type=int,required=True)
    recovery.add_argument("--history",required=True)
    permit=commands.add_parser("consume-review-permit",help="admit an exact native review through its protected exception")
    permit.add_argument("--project",type=Path,required=True)
    native_review=commands.add_parser("native-review",help="deliver or read a scoped review through its configured stage actor")
    native_review.add_argument("--project",type=Path,required=True)
    for name in ("handoff-send","handoff-receive"):
        transfer=commands.add_parser(name,help="transfer a private project retirement archive")
        transfer.add_argument("--project-id",required=True)
        transfer.add_argument("--sha256",required=True)
        if name=="handoff-receive":
            transfer.add_argument("--size",type=int,required=True)
    registration = commands.add_parser("register",help="bind this project using existing machine authorities")
    registration.add_argument("--project",type=Path,required=True)
    registration.add_argument("--worker-image", help="bind this project's worker to an immutable sha256 image ID")
    registration.add_argument("--enable-on-start",action="store_true",
                              help="migrate a legacy all-paused installation to activation on its next Director start")
    registration.add_argument("--profile",type=Path,help="owner-private broker profile (default: ~/.process/broker-profile.json)")
    inspect = commands.add_parser("inspect")
    inspect.add_argument("--project", type=Path, required=True)
    inventory=commands.add_parser("audit-planned",help="reconcile a search against the full Planned iteration inventory")
    inventory.add_argument("--project",type=Path,required=True)
    inventory.add_argument("--iteration-id",required=True)
    inventory.add_argument("--search-ids",type=Path,required=True,help="JSON array of observed issue numbers")
    migration=commands.add_parser("migration",help="inspect a pre-cutover Task and its closing PRs without dispatch")
    migration.add_argument("--project",type=Path,required=True)
    migration.add_argument("--issue",type=int,required=True)
    sizing=commands.add_parser("requirement-size",help="measure a Requirement's Tasks before selection, creation or linking")
    context=commands.add_parser("requirement-context",help="read a Requirement's written criteria, Tasks and Question evidence")
    iteration_context=commands.add_parser("iteration-context",help="inventory one tracker iteration and its native parent chain")
    iteration_context.add_argument("--project",type=Path,required=True)
    iteration_context.add_argument("--iteration",required=True,help="registered iteration ID or exact title")
    item=iteration_context.add_mutually_exclusive_group()
    item.add_argument("--task",type=int,help="inspect one selected Task's criteria, default branch revision and linked PRs")
    item.add_argument("--feature",type=int,help="inspect a selected Feature's written outcomes and all native Requirement criteria")
    iteration_context.add_argument("--assessment",type=Path,help="verify a prior-work assessment for the selected Task")
    preparation=commands.add_parser("prepare-iteration",help="advance the selected iteration's signed scope and prior-work reviews")
    preparation.add_argument("--project",type=Path,required=True)
    preparation.add_argument("--iteration",required=True)
    preparation.add_argument("--task",type=int,help="advance the selected Task and its Requirement")
    context.add_argument("--project",type=Path,required=True)
    context.add_argument("--requirement",type=int,required=True)
    review=commands.add_parser("assess-requirement",help="obtain the signed Business Analyst assessment for current scope")
    review.add_argument("--project",type=Path,required=True)
    review.add_argument("--requirement",type=int,required=True)
    review.add_argument("--check",action="store_true",help="return nonzero until coverage is verified")
    task_gate=commands.add_parser("task-ready",help="verify current Requirement coverage and the Task's readiness before starting")
    task_gate.add_argument("--project",type=Path,required=True)
    task_gate.add_argument("--issue",type=int,required=True)
    task_gate.add_argument("--for-start",action="store_true",help="also verify the selected iteration before In Progress")
    sizing.add_argument("--project",type=Path,required=True)
    sizing.add_argument("--requirement",type=int,required=True)
    sizing.add_argument("--adding",help="existing Task number or new")
    sizing.add_argument("--check",choices=["ready","link"],help="exit nonzero when the selected operation would violate sizing")
    blockers=commands.add_parser("blockers",help="read the tracker's recorded incoming dependency relationships")
    blockers.add_argument("--project",type=Path,required=True)
    blockers.add_argument("--issue",type=int,required=True)
    link=commands.add_parser("link-task",help="attach a Task through its owning broker after verifying Requirement size")
    link.add_argument("--project",type=Path,required=True)
    link.add_argument("--requirement",type=int,required=True)
    link.add_argument("--task",type=int,required=True)
    create = commands.add_parser("create-task", help="create a Task under a Requirement with a reserved slot")
    create.add_argument("--project", type=Path, required=True)
    create.add_argument("--requirement", type=int, required=True)
    debt=commands.add_parser("create-debt",help="reconcile the signed architect's Requirement through its native issue writer")
    debt.add_argument("--project",type=Path,required=True)
    requirement=commands.add_parser("create-requirement",help="file a signed missing Feature outcome through the project writer")
    requirement.add_argument("--project",type=Path,required=True)
    question=commands.add_parser("create-question",help="reconcile an authenticated Question through the project issue writer")
    question.add_argument("--project",type=Path,required=True)
    candidates = commands.add_parser("candidates",help="read the current iteration's ordered task queue")
    candidates.add_argument("--project",type=Path,required=True)
    candidates.add_argument("--stream", action="append", default=[])
    onboarding = commands.add_parser("review-onboarding",help="review an onboarding PR's exact commit without starting the Director")
    onboarding.add_argument("--project",type=Path,required=True)
    onboarding.add_argument("--pr",type=int,required=True)
    onboarding.add_argument("--head",required=True)
    ordinary = commands.add_parser("review-task-pr",help="independently assess an existing Task PR at its exact head and base")
    ordinary.add_argument("--project",type=Path,required=True)
    ordinary.add_argument("--issue",type=int,required=True)
    ordinary.add_argument("--pr",type=int,required=True)
    ordinary.add_argument("--head",required=True)
    ordinary.add_argument("--base",required=True)
    automation = commands.add_parser("automation-status", help="inspect the owning Director's live automation window")
    automation.add_argument("--project", type=Path, required=True)
    tick = commands.add_parser("job-tick")
    tick.add_argument("--project",type=Path,required=True)
    tick.add_argument("--job",choices=MANAGED_JOBS,required=True)
    when=tick.add_mutually_exclusive_group(required=True)
    when.add_argument("--since-ms",type=int)
    when.add_argument("--now",action="store_true",help="start the job now as one manual slot")
    when.add_argument("--slot",help="read the state of one slot of the job")
    start = commands.add_parser("start")
    start.add_argument("--project", type=Path, required=True)
    resume = commands.add_parser("resume")
    resume.add_argument("--project", type=Path, required=True)
    request = commands.add_parser("request")
    request.add_argument("--project", type=Path, default=Path.cwd())
    request.add_argument("--input", type=Path, required=True)
    status = commands.add_parser("status")
    status.add_argument("--project", type=Path, required=True)
    status.add_argument("--remote")
    status.add_argument("--cache", type=Path)
    bisect=commands.add_parser("train-bisect",help="estimate or run measured failing rows on train prefixes")
    bisect.add_argument("--project",type=Path,default=Path.cwd())
    bisect.add_argument("--record",type=Path,required=True)
    bisect.add_argument("--rows",required=True,help="comma-separated NEW or TRAIN-ONLY row IDs")
    bisect.add_argument("--evidence",type=Path,help="measured train evidence.md when the record has no matrix timings")
    bisect.add_argument("--dry-run",action="store_true",help="print the cost estimate and exit before opening a worker")
    args = parser.parse_args(argv)
    try:
        if args.operation=="train-bisect":
            from .train_bisect import registered_search,run_with_estimate
            run_with_estimate(args.record,args.rows.split(","),args.dry_run,
                              lambda record,rows:registered_search(args.project,record,rows),evidence=args.evidence,project=args.project)
            return 0
        if args.operation=="entry":
            release=Path(__file__).resolve().parents[1]
            target=release/public_entries[args.name]
            if target.resolve(strict=True)!=target or not target.is_file():
                raise Refused("invalid installed entry")
            program=[sys.executable,"-IB",str(target)] if target.suffix==".py" else [str(target)]
            with subprocess.Popen([*program,*args.arguments]) as child:
                previous = {}
                try:
                    for sig in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT):
                        previous[sig] = signal.signal(sig, lambda number, frame: child.send_signal(number))
                    code = child.wait()
                finally:
                    for sig, handler in previous.items():
                        signal.signal(sig, handler)
            return code if code >= 0 else 128 - code
        if args.operation=="handoff-send":
            transmit_handoff(Path.home()/".process",args.project_id,args.sha256,sys.stdout.buffer)
            return 0
        if args.operation=="handoff-receive":
            receive_handoff(Path.home()/".process",args.project_id,args.sha256,args.size,sys.stdin.buffer)
            return 0
        if args.operation == "doctor":
            from .doctor import check, report
            rows = check(args.project)
            print(json.dumps(rows) if args.json else report(rows))
            return 0 if all(row["ok"] for row in rows) else 1
        if args.operation == "verify":
            print(json.dumps(verify_current(Path.home()/".process",Authority),sort_keys=True))
            return 0
        if args.operation == "init-project":
            print(json.dumps(initialize_project(args.project, args.repo)))
            return 0
        binding = project_binding(args.project)
        if args.operation=="register":
            result = register(binding,Path.home()/".process",args.profile,enable_on_start=args.enable_on_start,
                              worker_image=args.worker_image)
        elif args.operation=="review-onboarding":
            result=broker_request(binding["slug"],args.operation,flags=["--pr",str(args.pr),"--head",args.head],timeout=2400)
        elif args.operation=="review-task-pr":
            result=broker_request(binding["slug"],args.operation,flags=["--issue",str(args.issue),"--pr",str(args.pr),
                "--head",args.head,"--base",args.base],timeout=2400)
        elif args.operation=="native-review":
            raw=sys.stdin.buffer.read(1048577)
            if len(raw)>1048576:
                raise Refused("native review input too large")
            request=json.loads(raw)
            if set(request) not in ({"subject","plan"},{"subject","receipt"}):
                raise Refused("invalid native review operation")
            request["root"]=binding["root"]
            result=broker_request(binding["slug"],args.operation,json.dumps(request).encode(),timeout=300)
        elif args.operation in {"record-direction","consume-review-permit"}:
            raw=sys.stdin.buffer.read(32769)
            if len(raw)>32768:
                raise Refused("owner direction too large")
            result=broker_request(binding["slug"],args.operation,raw)
        elif args.operation=="plan-recovery":
            state=broker_request(binding["slug"],"state")["state"]
            result=state.get("planHistoryDecisions",{}).get(args.history,{})
            if result.get("issue")!=args.issue or result.get("history")!=args.history:
                raise Refused("no recorded recovery decision for this issue and history")
        elif args.operation=="audit-planned":
            from .planned_inventory import inspect_planned
            result=inspect_planned(binding,args.iteration_id,json.loads(args.search_ids.read_bytes()))
            if not result["complete"]:
                print(json.dumps(result,sort_keys=True))
                return 1
        elif args.operation == "inspect":
            result = {key: binding[key] for key in ("root", "slug", "branch")}
        elif args.operation=="migration":
            result=inspect_existing_task(binding,args.issue)
        elif args.operation=="blockers":
            from .blockers import blocker_report
            result=blocker_report(binding,args.issue)
        elif args.operation=="task-ready":
            flags=["--issue",str(args.issue)]
            if args.for_start:
                flags.append("--for-start")
            result=broker_request(binding["slug"],"task-ready",flags=flags,timeout=600)
            if not result["ready"]:
                print(json.dumps(result,sort_keys=True))
                return 1
        elif args.operation=="assess-requirement":
            result=broker_request(binding["slug"],"assess-requirement",flags=["--issue",str(args.requirement)],timeout=600)
            if args.check and not result["ready"]:
                print(json.dumps(result,sort_keys=True))
                return 1
        elif args.operation=="requirement-context":
            from .requirement_context import requirement_context
            result=requirement_context(binding,args.requirement)
        elif args.operation=="prepare-iteration":
            flags=["--iteration",args.iteration]
            if args.task is not None:
                flags.extend(["--issue",str(args.task)])
            result=broker_request(binding["slug"],"prepare-iteration",flags=flags,timeout=3600)
        elif args.operation=="iteration-context":
            from .preparation import iteration_scope,preparation_task
            if args.assessment and args.task is None:
                raise Refused("prior-work assessment requires a selected Task")
            result=iteration_scope(binding,args.iteration)
            if args.feature is not None:
                from .feature_review import feature_packet
                from .preparation import open_work
                from .tracker import query
                if args.feature not in result["features"]:
                    known=next((r for r in result["items"] if r["issue"]==args.feature),None)
                    if known:
                        raise Refused(f"#{args.feature} has native type {known['kind']}; Feature coverage requires a Feature")
                    raise Refused("Feature is outside the selected iteration")
                head,_=open_work(binding,query)
                result=feature_packet(binding,args.feature,head)
            if args.task is not None:
                result=preparation_task(binding,result,args.task)
                if args.assessment:
                    from .pull_review import review_checkout
                    from .prior_work import compare_task,prime_sources
                    from .source_owners import landed_source_owners
                    report=json.loads(args.assessment.read_bytes())
                    with review_checkout(binding) as source:
                        prime_sources(source["root"],result)
                        checked=compare_task(source["root"],result,report)
                        checked["landedSources"]=list(landed_source_owners(binding,source["root"],result,report))
                        result=checked
        elif args.operation=="requirement-size":
            adding=int(args.adding) if args.adding not in (None,"new") else args.adding
            result=requirement_size(binding,args.requirement,adding=adding)
            if (args.check=="ready" and result["ready"] and binding["project"].get("tracker",{}).get("requirementCoverage")):
                assessment=broker_request(binding["slug"],"assess-requirement",flags=["--issue",str(args.requirement)],timeout=600)
                if assessment.get("requirement")!=args.requirement or type(assessment.get("ready"))!=bool:
                    raise Refused("missing the current Requirement assessment")
                result=dict(result,ready=assessment["ready"],assessment=assessment)
            if args.check and (result["overLimit"] or result["otherIteration"] or result["placementDecision"]
                               or (args.check=="ready" and not result["ready"])):
                print(json.dumps(result,sort_keys=True))
                return 1
        elif args.operation=="native-governor":
            from .native_governor import local_decision
            result=local_decision(binding,args,broker_request)
        elif args.operation=="link-task":
            result=broker_request(binding["slug"],"link-task",flags=["--parent",str(args.requirement),"--issue",str(args.task)],timeout=360)
        elif args.operation in {"create-task","create-debt","create-question","create-requirement"}:
            raw = sys.stdin.buffer.read(524289)
            if len(raw) > 524288:
                raise Refused("Task creation input too large")
            flags=["--parent",str(args.requirement)] if args.operation=="create-task" else []
            result = broker_request(binding["slug"],args.operation,raw,flags=flags,timeout=360)
        elif args.operation == "candidates":
            result = selection_queue(binding,date.today(),streams=args.stream,selected=selected_iteration(binding))
        elif args.operation == "automation-status":
            from .config import private_configuration
            from .director import automation_window
            cfg = private_configuration(broker_config(binding["slug"]))
            result = automation_window(cfg, broker_request(binding["slug"], "state")["state"])
        elif args.operation == "job-tick":
            if args.since_ms is not None and args.since_ms < 0:
                raise Refused("invalid scheduler checkpoint")
            when = ["--since-ms",str(args.since_ms)] if args.since_ms is not None else ["--now"] if args.now else ["--slot",args.slot]
            result = broker_request(binding["slug"],"inventory-due",flags=["--job",args.job,*when],timeout=360)
        elif args.operation in {"start", "resume"}:
            raw = director_packet(binding["slug"], args.operation)
            if os.environ.get("HC_TERMINAL_ID"):
                result = submit(agent_socket(binding["slug"]), json.loads(raw))
            else:
                result = broker_request(binding["slug"], "apply", raw)
        elif args.operation == "request":
            with args.input.open("rb") as source:
                raw = source.read(131073)
            if len(raw) > 131072:
                raise Refused("request too large")
            packet = json.loads(raw)
            if packet["request"]["project"] != binding["slug"]:
                raise Refused("request belongs to another project")
            result = submit(agent_socket(binding["slug"]), packet)
        elif args.remote is None and args.cache is None:
            state = broker_request(binding["slug"], "state")["state"]
            if not state or state.get("project") != binding["slug"]:
                raise Refused("no verified state for selected project")
            result = recovery_brief(state)
        else:
            if not args.remote or not args.cache:
                raise Refused("explicit journal inspection requires both remote and cache")
            _, state = Journal(args.cache, args.remote).read()
            if state is not None and state["project"] != binding["slug"]:
                raise Refused("journal belongs to a different project")
            result = recovery_brief(state or new_state(binding["slug"]))
        print(json.dumps(result, sort_keys=True))
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as error:
        parser.exit(3, str(error) + "\n")
    return 0
