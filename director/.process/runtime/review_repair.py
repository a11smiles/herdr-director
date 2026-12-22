"""Read current-iteration repair evidence and route only already-authorized task work."""
from pathlib import Path
import hashlib
import json
import re
import sys
import time

from .authority import canonical
from .dispatch import Refused, check_epoch
from .jobs import start_slot
from .journal import Conflict
from .migration import linked_pull_inventory
from .plans import read_plan, save_bytes
from .iteration import selected_iteration
from .tracker import query,selection_queue,status_queue
from .seat_yield import fault


# What QA's record says about a criterion's box. A developer sent back to correct a delivered change builds from the
# written criteria; whether QA ticked or recorded a box is settled when QA reviews the corrected head.
TICK_RECORD = re.compile(r"criterion \d+ (isn't ticked|is ticked but QA didn't record it|was ticked by |changed after QA ticked it)")


class RepairCriteriaMissing(Refused):
    """The selected repair lacks an executable Task contract."""


class RepairSuperseded(Refused):
    """The original PR closed or a different commit replaced its repair target."""


def thread_pages(slug, route, read):
    pages = read(["api","--paginate","--slurp",f"repos/{slug}/{route}?per_page=100"])
    if not isinstance(pages,list) or not all(isinstance(page,list) for page in pages):
        raise Refused("review and repair needs complete comment pages")
    comments = [row for page in pages for row in page]
    if len({row["id"] for row in comments}) != len(comments):
        raise Refused("duplicate comment in review and repair inventory")
    return comments


def inventory(binding,today,*,read=query):
    queue = selection_queue(binding,today,read=read,selected=selected_iteration(binding),include_items=True)
    items = []
    for row in queue["issues"]:
        if row["status"] != "Not Ready":
            continue
        issue = row["issue"]
        links = linked_pull_inventory(binding,issue,read=read)
        item = dict(issue=issue, status="Not Ready", item=row["item"], pulls=[],
                    comments=thread_pages(binding["slug"],f"issues/{issue}/comments",read))
        for pr in links["pulls"]:
            if pr["state"] == "OPEN":
                route = f"pulls/{pr['pr']}"
                item["pulls"].append(dict(pr=pr["pr"],head=pr["head"],
                    comments=thread_pages(binding["slug"],route+"/comments",read),
                    reviews=thread_pages(binding["slug"],route+"/reviews",read)))
        items.append(item)
    review = status_queue(binding,"Needs Review",read=read)
    return dict(iteration=queue["iteration"],items=items,needsReview=[row["issue"] for row in review["items"]])


def conflict_for_pull(drops, pull):
    latest = next((drop for drop in reversed(drops)
                   if drop["pr"] == pull["pr"] and drop["head"] == pull["head"]), None)
    return latest if latest and latest["reason"] == "conflict" else None


def rejection_for_assignment(state, observation):
    queue = state.get("repairQueue", {})
    if queue.get("epoch") != state["epoch"] or observation.get("next") != "resume-existing-pr":
        return None
    for route in queue["routes"]:
        rejection = route.get("trainRejection")
        if route["issue"] == observation["issue"] and route["next"] == "verify-existing-pr" and rejection:
            if conflict_for_pull([rejection["drop"]], observation):
                return rejection
    return None


def admit_repair(state, issue, rejection, epoch):
    from .issue_team import intake_blocks_member
    from .dispatch import reserve
    check_epoch(state, epoch)
    observed = state.get("migrationInventory", {}).get(str(issue), {})
    current = rejection_for_assignment(state, dict(observed, issue=issue))
    if (not rejection or intake_blocks_member(state,issue) or str(issue) in state.get("tasks", {})
            or not current or str(issue) in state.get("landedTasks", {})):
        raise Refused("train repair requires the current issue and rejected PR revision")
    history = state["stages"].get(f"{issue}/development", [])
    if history:
        previous = state["actions"][history[-1]]
        if (previous["epoch"] == epoch and previous["status"] != "settled"
                and previous.get("repairPr") == observed["pr"] and previous.get("inputHead") == observed["head"]
                and rejection in (previous["trainRejection"], current)):
            return previous
    if current != rejection:
        raise Refused("train repair requires the current rejection")
    cause = "train-repair/" + hashlib.sha256(canonical([issue, observed["pr"], observed["head"], rejection])).hexdigest()
    action = reserve(state, issue, "development", repair_cause(state,issue,cause), epoch, train_repair=True)
    action.update(trainRejection=rejection, repairPr=observed["pr"], inputHead=observed["head"])
    return action


def repair_cause(state,issue,cause):
    for receipt in state["stages"].get(f"{issue}/development", []):
        previous = state["actions"][receipt]
        if previous["cause"] == cause and previous.get("disposition") in {"interrupted", "revision-required", "not-delivered",
                                                                           "referred-to-owner"}:
            cause = "repair-recovery/" + receipt
    return cause


def conflict_reference(storage, rejection):
    from .task_source import validate_source
    # A drop made when a promotion rebuilt its train is recorded with the promotion's evidence, not the build's.
    storage = Path(storage)
    if not (storage/rejection["record"]).exists():
        storage = storage.with_suffix(".matrix-evidence")
    packet = json.loads(read_plan(storage, rejection["record"]))
    record = packet.get("record", packet)
    if record["train"] != rejection["train"]:
        raise Refused("repair comparison belongs to a different train")
    return validate_source(dict(ref="refs/heads/"+record["train"], revision=record["head"]))


def granted_files(state,number):
    """The files a Governor ruling added to this pull request's repair scope."""
    from .referral import granted
    return granted(state.get("migrationInventory",{}).get(str(number)))


def reserve_repair_files(binding, state, issue, rejection, epoch):
    from .admission import check_files, resource_scope
    history = state["stages"].get(f"{issue}/development", [])
    pending = state["actions"][history[-1]] if history else {}
    source = rejection
    if (pending.get("status") == "reserved" and pending.get("repairPr") == rejection["drop"]["pr"]
            and pending.get("inputHead") == rejection["drop"]["head"]):
        source = pending["trainRejection"]
    paths = resource_scope(dict(files=source["drop"]["files"], sql=False, heavy=False))["files"]
    files, _ = check_files(binding, state, issue, paths)
    action = admit_repair(state, issue, rejection, epoch)
    action.setdefault("repairFiles", files)
    return action


def prepare_repair_checkout(cfg, action):
    from .config import project_binding
    from .iteration import check_iteration
    from .task_source import materialize_source
    from .pull_review import task_evidence
    binding = project_binding(cfg["worktree"])
    check_iteration(binding, action["issue"])
    pulls = [p for p in linked_pull_inventory(binding, action["issue"])["pulls"] if p["state"]=="OPEN"]
    if (binding["slug"] != cfg["project"] or len(pulls)!=1 or pulls[0]["pr"]!=action["repairPr"]
            or pulls[0]["head"]!=action["inputHead"] or pulls[0]["base"]!=binding["branch"]
            or (pulls[0]["headRepository"] or "").casefold()!=cfg["project"].casefold()):
        raise Refused("repair checkout requires the registered task's current PR head")
    criterion_repair = bool(action.get("qaRejection") or action.get("deliveryRejection") or action.get("conformanceRejection")
                            or action.get("securityRejection") or action.get("ciRejection") or action.get("baseMerge")
                            or action.get("threadRejection"))
    task = task_evidence(binding, action["issue"], action["repairPr"], action["inputHead"], require_ticked=not criterion_repair)
    problems = [text for text in task["criterionProblems"] if not (criterion_repair and TICK_RECORD.match(text))]
    if problems or not task["criteria"]:
        raise RepairCriteriaMissing("repair requires the linked Task's written acceptance criteria: "
                                    + ("; ".join(problems) if problems else "none are written"))
    pinned = materialize_source(cfg, dict(ref=f"refs/pull/{action['repairPr']}/head", revision=action["inputHead"]))
    if criterion_repair:
        return dict(root=pinned["repository"],branch=pulls[0]["branch"],criteria=[row["text"] for row in task["criteria"]])
    reference = conflict_reference(Path(cfg["witness"]).with_suffix(".build-evidence"), action["trainRejection"])
    return dict(root=pinned["repository"],branch=pulls[0]["branch"], repairReference=materialize_source(cfg,reference),
                criteria=[row["text"] for row in task["criteria"]])


def delegate_repair(channel, issue, rejection):
    from .dispatch import BudgetExhausted
    _, state = channel.store.read()
    history = state["stages"].get(f"{issue}/development", [])
    if history:
        decision = repair_decision(state["actions"][history[-1]], rejection)
        if decision:
            return decision
    try:
        return deliver_repair(channel, issue, rejection)
    except BudgetExhausted as error:
        return dict(issue=issue, next="route-owner-decision", stage="development", reason=str(error))


def verified_repair_source(cfg,action,*,load=prepare_repair_checkout):
    import subprocess
    from .effects import NotDelivered
    try:
        source=load(cfg,action)
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as error:
        raise NotDelivered("repair checkout preparation failed before developer launch") from error
    if source["criteria"]!=action["criteria"]:
        raise NotDelivered("the rejected criteria changed before developer assignment")
    return source


def delegate_criterion_repair(channel,issue,verdict):
    from .admission import check_files,resource_scope
    from .broker import require_capacity
    from .config import project_binding
    from .dispatch import Unreadable,reserve
    from .effects import deliver
    from .harness import launch_argv
    from .issue_team import rejected_criterion
    from .migration import existing_plan_gate,inspect_plan_records
    from .reviewer_launch import send_reviewer,verify_existing_qa
    cfg,store=channel.cfg,channel.store
    binding=project_binding(cfg["worktree"])
    _,state=store.read()
    pull=state["migrationInventory"][str(issue)]
    delivery=verdict["stage"]=="delivery-review"
    native=verdict["stage"]=="native-review"
    security=verdict["stage"]=="security"
    storage=Path(cfg["witness"]).with_suffix({ "delivery-review":".review-evidence","security":".pr-evidence",
                "native-review":".native-reviews","qa":".qa-evidence"}[verdict["stage"]])
    try:
        report=json.loads(read_plan(storage,verdict["assessment"]))
    except Unreadable:
        raise
    except (OSError,ValueError) as error:
        # A report the process stored and cannot read is named: a crash here would repeat on every pass.
        raise Refused(f"the stored {verdict['stage']} report {str(verdict.get('assessment'))[:12]} of pull request "
                      f"#{pull.get('pr')} cannot be read ({fault(error)}), so its repair cannot be assigned") from error
    if native:
        from .native_review_worker import verify_verdict
        from .native_review_permits import stopped_native
        from .pull_review import task_evidence
        packet=json.loads(read_plan(storage,verdict["evidence"]))
        verify_verdict(packet,verdict,report,"revision-required")
        if (verdict["ordinal"]>=5 or stopped_native(state,f"{issue}/conformance")):
            return dict(next="route-owner-decision",stage="conformance",issue=issue,receipt=verdict["id"],
                        reason="The signed conformance history has reached its review stop.")
        task=task_evidence(binding,issue,pull["pr"],pull["head"])
        if packet["publication"]!=verdict["adoptedConformance"] or task["base"]!=packet["publication"]["base"]:
            raise Refused("conformance correction requires the measured publication and base")
        criteria=[r["text"] for r in task["criteria"]]
    elif security:
        from .pull_review import task_evidence
        from .task_security import verify_security
        verify_security(json.loads(read_plan(storage,verdict["evidence"])),verdict,report,"revision-required")
        criteria=[r["text"] for r in task_evidence(binding,issue,pull["pr"],pull["head"])["criteria"]]
    elif delivery:
        from .delivery_review import verify_assessment
        packet=json.loads(read_plan(storage,verdict["evidence"]))
        verify_assessment(packet,verdict,report,"revision-required")
        criteria=[row["text"] for row in packet["task"]["criteria"]]
    else:
        if verify_existing_qa(verdict,report,"revision-required")=="recheck":
            # Older receipts predate the stored distinction between a failed and an unverified criterion.
            tip,current=store.read()
            prior=current["actions"].get(verdict["id"])
            if (not channel.enabled() or current["epoch"]!=state["epoch"] or current["owner"]!=state["owner"]
                    or prior!=verdict or rejected_criterion(current,issue,current["migrationInventory"][str(issue)])!=verdict):
                raise Refused("QA recheck lost its signed finding or project owner")
            prior["qaFollowup"]="recheck"
            store.append(tip,current)
            return dict(next="dispatch-role",issue=issue,role=cfg["targets"]["qa"]["role"],head=pull["head"])
        criteria=verdict["criteria"]
    live_pulls=[p for p in linked_pull_inventory(binding,issue)["pulls"] if p["state"]=="OPEN"]
    if len(live_pulls)!=1 or (live_pulls[0]["pr"],live_pulls[0]["head"])!=(pull["pr"],pull["head"]):
        raise Refused("QA correction requires the rejected PR head")
    observed=live_pulls[0]
    gate=pull.get("planGate") or {}
    if not (gate.get("approved") and gate.get("files")):
        from .pull_review import task_evidence
        observed["planRecords"]=inspect_plan_records(binding,observed,issue)
        observed["delivery"]={"base":task_evidence(binding,issue,pull["pr"],pull["head"])["base"]}
        gate=existing_plan_gate(binding,issue,observed)
    if gate.get("reason")=="no-record":
        from .migration import correction_scope,pull_files
        files=correction_scope(pull_files(binding,pull["pr"]))
    elif gate.get("approved") and gate.get("files"):
        files=gate["files"]
    else:
        raise Refused("QA correction requires the approved plan's file scope")
    if not files:
        raise Refused("QA correction requires the PR's changed files")
    paths=resource_scope(dict(files=sorted({*files,*granted_files(state,issue)}),sql=False,heavy=False))["files"]
    from .scope_intake import commit_instructions,delivery_lane
    lane=delivery_lane(cfg,pull)
    kind="conformance" if native else "delivery" if delivery else "security" if security else "qa"
    cause=repair_cause(state,issue,kind+"-correction/"+verdict["id"])
    try:
        # Review comments on the same head are answered in this turn: they never cost a turn of their own.
        rider=thread_rider(cfg,binding,state,issue,pull)
    except (Refused,OSError,KeyError,TypeError,ValueError) as error:
        rider=None
        print(f"Existing PR #{pull['pr']} review comments not added to its correction: {fault(error)}: {error}",
              file=sys.stderr,flush=True)
    def admit(live,number,stage,reason,epoch):
        prior=live["migrationInventory"][str(number)]
        if (not channel.enabled() or live["owner"]!=state["owner"] or rejected_criterion(live,number,prior)!=verdict):
            raise Refused("QA correction lost its owning issue or revision")
        require_capacity(live,channel.broker.capacity,number)
        claims,_=check_files(binding,live,number,paths)
        action=reserve(live,number,stage,reason,epoch,qa_repair=True)
        action[kind+"Rejection"]=verdict["id"]
        action.update(repairPr=prior["pr"],inputHead=prior["head"],
                      criteria=criteria,approvedRepairFiles=paths,repairFiles=claims,deliveryLane=lane)
        if rider and prior["head"]==pull["head"]:
            action["threadRejection"]=rider[0]
        return action
    def send(action):
        source=verified_repair_source(cfg,action)
        spec=cfg["targets"]["development"]
        brief=("Acknowledge your assignment with process-worker ack. Read packet.json in the grant. "
               "Correct the failed criteria on the assigned PR branch within the approved file scope. "
               "Run the affected tests and submit the corrected commit with process-worker settle approved. "
               "For pnpm projects use the image's /opt/process-pnpm-store offline cache as shown in "
               "/run/process-kit/scripts/pnpm-offline-check. The worker has no network. Nobody answers questions in "
               "this terminal, so never wait for an answer. A scope entry that names a directory covers every file "
               "in it. When a check cannot run in this worker, deliver the correction and name that check in your "
               "report: hosted CI and independent QA run it. Settle referred-to-owner only when a finding cannot be "
               "corrected inside the file scope at all, with a report that names it and the reason. A check, tool, SDK, service or network "
               "missing from this worker is never that case: deliver what you corrected and settle approved.")
        riding=rider if action.get("threadRejection") else None
        if riding:
            brief+=riding[2]
        from .referral import BRIEF as referral_brief
        brief+=referral_brief
        brief+=commit_instructions(action.get("deliveryLane"),issue)
        command=launch_argv(spec["harness"],spec["role"],brief,spec.get("model"))
        return send_reviewer(cfg,store,channel.enabled,source,action["inputHead"],spec,command,
                             {"packet.json":canonical({"deliveryReview" if delivery else kind:report,
                                                       "files":paths,"plan":gate.get("plan"),
                                                       **({"threads":riding[1]} if riding else {})})},action,writable=True)
    return deliver(store,issue,"development",cause,state["epoch"],send,admit=admit)


def failed_check_logs(binding,pr,*,run=None,limit=20000,every=False):
    """The failed hosted checks of a PR with the end of each failing log, or every finished check with the end of its
    whole log. The worker has no network to read them."""
    import re
    import subprocess
    run = run or (lambda argv: subprocess.run(["gh",*argv],cwd=binding["root"],capture_output=True,text=True,timeout=180))
    listed = run(["pr","checks",str(pr),"--repo",binding["slug"],"--json","name,state,link"])
    try:
        rows = [row for row in json.loads(listed.stdout)
                if row.get("state") in ({"SUCCESS","FAILURE","ERROR","TIMED_OUT","CANCELLED"} if every
                                        else {"FAILURE","ERROR","TIMED_OUT","CANCELLED"})]
    except (TypeError,ValueError):
        raise Refused("failed PR checks could not be read")
    if not rows:
        raise Refused("failed PR checks could not be read")
    report = []
    for row in rows:
        found = re.search(r"/actions/runs/(\d+)",row.get("link") or "")
        log = run(["run","view",found.group(1),"--repo",binding["slug"],"--log" if every else "--log-failed"]).stdout if found else ""
        report.append(dict(name=row["name"],state=row["state"],link=row.get("link"),log=log[-limit:]))
    return report


def outside_ci_failure(channel,binding,issue,pr,head,*,settle=None,clock=None):
    """Settle failed hosted checks that are not the pull request's own before any developer is sent: run a test that
    failed outside the diff again, and once the re-runs are spent hold the PR on the debt Task that owns the test.
    Returns the step for the lead, or None when the failure is the pull request's own."""
    import subprocess,time
    from .gate_findings import outside_failure
    from .journal import Conflict
    from .question_hold import blocker_reason
    _,state=channel.store.read()
    measured=(state.get("migrationInventory",{}).get(str(issue)) or {}).get("ciFailure") or {}
    try:
        outcome=(settle or outside_failure)(binding,pr,head,reran=channel.__dict__.setdefault("ciReruns",set()),
                                           extra=1 if measured.get("landed") and measured.get("head")==head else 0)
    except (Refused,OSError,KeyError,TypeError,ValueError,subprocess.SubprocessError) as error:
        print(f"Existing PR #{pr} failed checks not measured: {fault(error)}: {error}",file=sys.stderr,flush=True)
        return None
    debt=(outcome or {}).get("debt") or []
    now=int((clock or time.time)())
    for _ in range(8):
        tip,live=channel.store.read()
        entry=live.get("migrationInventory",{}).get(str(issue)) or {}
        if (entry.get("pr"),entry.get("head"))!=(pr,head) or live.get("owner")!=state.get("owner"):
            break
        entry["ciFailure"]=dict(head=head,outside=outcome is not None,**({"tests":outcome["tests"]} if "tests" in (outcome or {}) else {}))
        if debt:
            entry["ownerDecision"]=dict(pr=pr,head=head,stage="development",at=now,noticed=True,waitsOnTasks=debt,
                                        reason=blocker_reason(debt))
            lead=live["actions"].get(live.get("issueTeams",{}).get(str(issue)))
            if lead and lead["epoch"]==live["epoch"] and lead["status"]!="settled":
                lead.update(status="settled",disposition="owner-decision")
        try:
            channel.store.append(tip,live)
            break
        except Conflict:
            continue
    if outcome is None:
        return None
    if outcome["next"]=="rerun":
        print(f"Existing PR #{pr} failed {', '.join(outcome['checks'])} outside its diff: the failed jobs are run again",
              file=sys.stderr,flush=True)
        return dict(next="await-existing-pr-ci",issue=issue,pr=pr,head=head,checks="PENDING",draft=False,rerun=outcome["runs"],
                    reason="a test in a file this pull request does not change failed; the process ran the failed jobs "
                           "again. Wait for the checks: do not dispatch development for it.")
    if debt:
        print(f"Existing PR #{pr} is held on Task {', '.join('#'+str(n) for n in debt)}: {', '.join(outcome['tests'])} "
              "fails outside its diff after every re-run",file=sys.stderr,flush=True)
        return dict(next="await-blocking-task",issue=issue,pr=pr,head=head,blockers=debt,tests=outcome["tests"],
                    reason=blocker_reason(debt)+". Your team is released; do not dispatch development for it.")
    return dict(next="report-outside-test-failure",issue=issue,pr=pr,head=head,tests=outcome["tests"],
                reason=f"{', '.join(outcome['tests'])} fails on this pull request although it changes none of it, on every "
                       "re-run, and no open debt Task names that test. Report it with process-worker incidental (title, "
                       "what was observed, the outcome wanted) so a debt Task is filed; this pull request then waits "
                       "on that Task. Do not dispatch development for it.")


def delegate_ci_repair(channel,issue,*,logs=failed_check_logs):
    """Send an existing PR whose hosted checks failed back to its developer with the failing logs."""
    from .admission import check_files,resource_scope
    from .broker import require_capacity
    from .config import project_binding
    from .dispatch import reserve
    from .effects import deliver
    from .harness import launch_argv
    from .migration import correction_scope,pull_files
    from .pull_review import inspect_pull,task_evidence
    from .reviewer_launch import send_reviewer
    from .scope_intake import commit_instructions,delivery_lane
    cfg,store=channel.cfg,channel.store
    binding=project_binding(cfg["worktree"])
    _,state=store.read()
    pull=state["migrationInventory"][str(issue)]
    live_pulls=[p for p in linked_pull_inventory(binding,issue)["pulls"] if p["state"]=="OPEN"]
    if len(live_pulls)!=1 or (live_pulls[0]["pr"],live_pulls[0]["head"])!=(pull["pr"],pull["head"]):
        raise Refused("CI correction requires the registered PR head")
    cause=repair_cause(state,issue,"ci-correction/"+pull["head"])
    prior=next((a for a in state["actions"].values() if a["cause"]==cause and a["issue"]==issue),None)
    if prior and prior.get("transport")!="not-sent":
        return dict(next="await-existing-pr-ci-correction",issue=issue,pr=pull["pr"],head=pull["head"],
                    receipt=prior["id"],status=prior["status"],terminal=prior.get("terminal"))
    checks=inspect_pull(binding,pull["pr"],pull["head"])
    if live_pulls[0]["draft"] or checks["pendingChecks"] or checks["checkRollup"] not in {"FAILURE","ERROR"}:
        raise Refused("existing PR evidence is delegated to QA")
    # A test that fails outside the diff is never a developer correction: it is run again or waits on its debt Task.
    settled=outside_ci_failure(channel,binding,issue,pull["pr"],pull["head"])
    if settled:
        return settled
    gate=pull.get("planGate") or {}
    files=gate["files"] if gate.get("approved") and gate.get("files") else correction_scope(pull_files(binding,pull["pr"]))
    paths=resource_scope(dict(files=sorted({*files,*granted_files(state,issue)}),sql=False,heavy=False))["files"]
    criteria=[row["text"] for row in task_evidence(binding,issue,pull["pr"],pull["head"],require_ticked=False)["criteria"]]
    report=dict(issue=issue,pr=pull["pr"],head=pull["head"],checks=logs(binding,pull["pr"]))
    digest=save_bytes(Path(cfg["witness"]).with_suffix(".pr-evidence"),canonical(report))
    lane=delivery_lane(cfg,pull)
    def admit(live,number,stage,reason,epoch):
        current=live["migrationInventory"][str(number)]
        if (not channel.enabled() or live["owner"]!=state["owner"]
                or (current.get("pr"),current.get("head"))!=(pull["pr"],pull["head"])):
            raise Refused("CI correction lost its owning issue or revision")
        require_capacity(live,channel.broker.capacity,number)
        claims,_=check_files(binding,live,number,paths)
        action=reserve(live,number,stage,reason,epoch,qa_repair=True)
        action.update(ciRejection=digest,repairPr=current["pr"],inputHead=current["head"],criteria=criteria,
                      approvedRepairFiles=paths,repairFiles=claims,deliveryLane=lane)
        return action
    def send(action):
        source=verified_repair_source(cfg,action)
        spec=cfg["targets"]["development"]
        brief=("Acknowledge your assignment with process-worker ack. Read packet.json in the grant. The hosted checks "
               "failed on the assigned PR head. packet.json holds each failed check and the end of its log. Correct "
               "the failures on the assigned PR branch within the approved file scope, without weakening a check. "
               "Run the affected checks and submit the corrected commit with process-worker settle approved. "
               "For pnpm projects use the image's /opt/process-pnpm-store offline cache as shown in "
               "/run/process-kit/scripts/pnpm-offline-check. The worker has no network. Nobody answers questions in "
               "this terminal, so never wait for an answer. A scope entry that names a directory covers every file "
               "in it. When a check cannot run in this worker, deliver the correction and name that check in your "
               "report. Settle referred-to-owner only when a failure cannot be corrected inside the file scope at "
               "all, with a report that names it and the reason. A check, tool, SDK, service or network "
               "missing from this worker is never that case: deliver what you corrected and settle approved.")
        from .referral import BRIEF as referral_brief
        brief+=referral_brief
        brief+=commit_instructions(action.get("deliveryLane"),issue)
        command=launch_argv(spec["harness"],spec["role"],brief,spec.get("model"))
        return send_reviewer(cfg,store,channel.enabled,source,action["inputHead"],spec,command,
                             {"packet.json":canonical({"ci":report,"files":paths})},action,writable=True)
    return deliver(store,issue,"development",cause,state["epoch"],send,admit=admit)


THREAD_CAUSE="thread-correction/"


def thread_correction(state,issue,entry):
    """The published correction of review comments that produced this existing PR's head, or None."""
    for receipt in reversed(state.get("stages",{}).get(f"{issue}/development",[])):
        row=state["actions"][receipt]
        if (row.get("threadRejection") and row.get("repairPublication")=="published"
                and (row.get("repairPr"),row.get("head"))==(entry.get("pr"),entry.get("head"))):
            return row
    return None


def owed_threads(state,issue,entry):
    """Whether this existing PR head fails its completion on review comments nobody answered. They are the
    developer's correction. A head that already is that correction waits for the process to resolve them."""
    from .review_threads import recorded
    check=entry.get("completionCheck") or {}
    answered=thread_correction(state,issue,entry)
    if entry.get("next")!="resume-existing-pr" or not entry.get("pr") or not entry.get("head"):
        return False
    measured=(check.get("next")=="resolve-existing-pr-gates" and "threads" in check.get("failed",[])
              and (check.get("pr"),check.get("head"))==(entry.get("pr"),entry.get("head")))
    # The comments the process read on this head are owed whatever stage the PR is in, measured or not.
    # Comments that are still open after the process resolved this head's answers arrived later: they are owed again.
    return bool((measured or recorded(state,entry["pr"],entry["head"]))
                and (answered is None or "threadsResolved" in answered))


def thread_turn_due(state,issue,entry):
    """Whether this existing PR head has review comments and no developer has been sent them yet. Such a head is
    not parked and takes a seat for that one turn, also when its merge was referred or its budget is used up."""
    return bool(owed_threads(state,issue,entry) and not any(
        row.get("threadRejection") and (row.get("repairPr"),row.get("inputHead"))==(entry["pr"],entry["head"])
        for row in (state["actions"][r] for r in state.get("stages",{}).get(f"{issue}/development",[]))))


def merge_referred(state,issue,entry):
    """Whether the developer referred the merge of this head with the default branch to the owner."""
    history=state.get("stages",{}).get(f"{issue}/development",[])
    last=state["actions"][history[-1]] if history else {}
    return bool(last.get("baseMerge") and last.get("disposition")=="referred-to-owner"
                and (last.get("repairPr"),last.get("inputHead"))==(entry.get("pr"),entry.get("head")))


def thread_rider(cfg,binding,state,issue,pull,*,comments=None,inspect=None):
    """(digest, numbered comments, brief text) that adds this head's review comments to another correction of the
    same head, so one development turn answers both. None when no comment is owed."""
    from .gate_findings import thread_comments
    from .pull_review import inspect_pull
    from .review_threads import ANSWER_FORMS
    if not owed_threads(state,issue,pull):
        return None
    threads=(comments or thread_comments)(binding,with_train_rows(state,pull,(inspect or inspect_pull)(binding,pull["pr"],pull["head"])["unresolved"]))
    if not threads:
        return None
    numbered=[dict(row,number=index) for index,row in enumerate(threads,1)]
    digest=save_bytes(Path(cfg["witness"]).with_suffix(".pr-evidence"),canonical(dict(
        gate="threads",issue=issue,pr=pull["pr"],head=pull["head"],checks=[],threads=threads,numbered=True)))
    return digest,numbered,(" The PR also has review comments nobody resolved. packet.json lists each under threads "
                            "with its number, file, line, author and text. Answer every one in the same commit. "
                            +ANSWER_FORMS)


def with_train_rows(state,pull,unresolved):
    """The PR's own unresolved threads, the draft-train threads recorded as this PR's (review_threads.observe), each train
    thread once: they are answered where they sit, on the train. Also the general comments of a closed train carried here
    (dead_train): no thread of this PR shows them."""
    from .review_threads import recorded
    have={row["thread"] for row in unresolved}
    return [*unresolved,*(row for row in recorded(state,pull["pr"],pull["head"])
                          if (row.get("train") or row.get("general")) and row["thread"] not in have)]


def delegate_thread_repair(channel,issue,*,comments=None):
    """Send the unresolved review comments of an existing PR to its developer as a correction on the PR branch, as
    a registered Task's are sent. None when no comment is owed, so its caller goes on to the next correction."""
    from .admission import check_files,resource_scope
    from .broker import require_capacity
    from .config import project_binding
    from .dispatch import reserve
    from .effects import deliver
    from .gate_findings import finding_files,thread_comments
    from .harness import launch_argv
    from .migration import correction_scope,pull_files
    from .pull_review import inspect_pull,task_evidence
    from .review_threads import ANSWER_FORMS
    from .reviewer_launch import send_reviewer
    from .scope_intake import commit_instructions,delivery_lane
    cfg,store=channel.cfg,channel.store
    _,state=store.read()
    pull=state.get("migrationInventory",{}).get(str(issue),{})
    if not owed_threads(state,issue,pull):
        return None
    binding=project_binding(cfg["worktree"])
    live_pulls=[p for p in linked_pull_inventory(binding,issue)["pulls"] if p["state"]=="OPEN"]
    if len(live_pulls)!=1 or (live_pulls[0]["pr"],live_pulls[0]["head"])!=(pull["pr"],pull["head"]):
        raise Refused("review comment correction requires the registered PR head")
    cause=repair_cause(state,issue,THREAD_CAUSE+pull["head"])
    prior=next((a for a in state["actions"].values() if a["cause"]==cause and a["issue"]==issue),None)
    if prior and prior.get("transport")!="not-sent":
        return dict(next="await-existing-pr-thread-correction",issue=issue,pr=pull["pr"],head=pull["head"],
                    receipt=prior["id"],status=prior["status"],terminal=prior.get("terminal"))
    threads=(comments or thread_comments)(binding,with_train_rows(state,pull,inspect_pull(binding,pull["pr"],pull["head"])["unresolved"]))
    if not threads:
        raise Refused("no unresolved review comment remains on the PR; the process measures it again by itself")
    storage=Path(cfg["witness"]).with_suffix(".pr-evidence")
    report=dict(gate="threads",issue=issue,pr=pull["pr"],head=pull["head"],checks=[],threads=threads,numbered=True)
    digest=save_bytes(storage,canonical(report))
    gate=pull.get("planGate") or {}
    files=gate["files"] if gate.get("approved") and gate.get("files") else correction_scope(pull_files(binding,pull["pr"]))
    # The correction may change the files the comments sit on, whatever the rest of its scope lists.
    paths=resource_scope(dict(files=sorted({*files,*finding_files(storage,digest),*granted_files(state,issue)}),sql=False,heavy=False))["files"]
    criteria=[row["text"] for row in task_evidence(binding,issue,pull["pr"],pull["head"],require_ticked=False)["criteria"]]
    lane=delivery_lane(cfg,pull)
    def admit(live,number,stage,reason,epoch):
        current=live["migrationInventory"][str(number)]
        if (not channel.enabled() or live["owner"]!=state["owner"]
                or (current.get("pr"),current.get("head"))!=(pull["pr"],pull["head"])):
            raise Refused("review comment correction lost its owning issue or revision")
        require_capacity(live,channel.broker.capacity,number)
        claims,_=check_files(binding,live,number,paths)
        action=reserve(live,number,stage,reason,epoch,qa_repair=True)
        action.update(threadRejection=digest,repairPr=current["pr"],inputHead=current["head"],criteria=criteria,
                      approvedRepairFiles=paths,repairFiles=claims,deliveryLane=lane)
        return action
    def send(action):
        source=verified_repair_source(cfg,action)
        spec=cfg["targets"]["development"]
        brief=("Acknowledge your assignment with process-worker ack. Read packet.json in the grant. The assigned PR "
               "has review comments nobody resolved. packet.json lists each under threads with its number, file, "
               "line, author and text. Judge every comment against the code at the assigned head. Where a comment is "
               "right, correct the code on the assigned PR branch within the approved file scope. Where a comment is "
               "already addressed at this head, or is wrong, change nothing for it. Commit once on top of the "
               "assigned head; when no comment needs a change, commit with git commit --allow-empty. "
               +ANSWER_FORMS+" Run the affected checks and submit the commit with process-worker settle approved. "
               "For pnpm projects use the image's /opt/process-pnpm-store offline cache as shown in "
               "/run/process-kit/scripts/pnpm-offline-check. The worker has no network. Nobody answers questions in "
               "this terminal, so never wait for an answer. A scope entry that names a directory covers every file "
               "in it. When a check cannot run in this worker, deliver the commit and name that check in its "
               "message. Settle referred-to-owner only when a comment is right and cannot be corrected inside the "
               "file scope at all, with the comment and the reason. A check, tool, SDK, service or network missing "
               "from this worker is never that case.")
        ruled=pull.get("governorBinding") or {}
        if ruled.get("head")==pull["head"]:
            brief+=" A Governor ruling returned this pull request to work. What this turn must do: "+ruled["statement"]
        from .referral import BRIEF as referral_brief
        brief+=referral_brief
        brief+=commit_instructions(action.get("deliveryLane"),issue)
        command=launch_argv(spec["harness"],spec["role"],brief,spec.get("model"))
        numbered=[dict(row,number=index) for index,row in enumerate(threads,1)]
        return send_reviewer(cfg,store,channel.enabled,source,action["inputHead"],spec,command,
                             {"packet.json":canonical({"threads":numbered,"pr":pull["pr"],"head":pull["head"],"files":paths})},
                             action,writable=True)
    return deliver(store,issue,"development",cause,state["epoch"],send,admit=admit)


def existing_base_conflict(cfg,binding,issue,pull,*,measure=None):
    """The prepared merge for an existing PR that no longer merges with the default branch, or None. A merge that
    cannot be measured never holds the PR back: its review goes on and a train reports the conflict."""
    import subprocess
    if measure is None:
        from .base_merge import adopted_conflict as measure
    try:
        return measure(cfg,binding,issue,pull["pr"],pull["head"])
    except (OSError,ValueError,KeyError,RuntimeError,subprocess.SubprocessError) as error:
        print(f"Existing PR #{pull['pr']} merge with {binding.get('branch')} not measured: {fault(error)}: {error}",
              file=sys.stderr,flush=True)
        return None


def delegate_base_merge(channel,issue,*,measure=None):
    """Send an existing PR that conflicts with the default branch back to its developer on the merge the process
    prepared, as a registered Task is sent. None when the PR merges, so its caller goes on to the next correction."""
    from .admission import check_files,resource_scope
    from .base_merge import adopted_source
    from .broker import require_capacity
    from .config import project_binding
    from .dispatch import reserve
    from .effects import deliver
    from .harness import launch_argv
    from .migration import correction_scope,pull_files
    from .pull_review import task_evidence
    from .reviewer_launch import send_reviewer
    from .scope_intake import commit_instructions,delivery_lane
    cfg,store=channel.cfg,channel.store
    binding=project_binding(cfg["worktree"])
    _,state=store.read()
    pull=state["migrationInventory"][str(issue)]
    live_pulls=[p for p in linked_pull_inventory(binding,issue)["pulls"] if p["state"]=="OPEN"]
    if len(live_pulls)!=1 or (live_pulls[0]["pr"],live_pulls[0]["head"])!=(pull["pr"],pull["head"]):
        raise Refused("the merge with the default branch requires the registered PR head")
    merge=existing_base_conflict(cfg,binding,issue,pull,measure=measure)
    if not merge:
        return None
    cause=repair_cause(state,issue,f"base-merge/{pull['head']}/{merge['base']}")
    prior=next((a for a in state["actions"].values() if a["cause"]==cause and a["issue"]==issue),None)
    if prior and prior.get("transport")!="not-sent":
        return dict(next="await-existing-pr-base-merge",issue=issue,pr=pull["pr"],head=pull["head"],
                    receipt=prior["id"],status=prior["status"],terminal=prior.get("terminal"))
    gate=pull.get("planGate") or {}
    files=gate["files"] if gate.get("approved") and gate.get("files") else correction_scope(pull_files(binding,pull["pr"]))
    paths=resource_scope(dict(files=sorted({*files,*merge["files"],*granted_files(state,issue)}),sql=False,heavy=False))["files"]
    criteria=[row["text"] for row in task_evidence(binding,issue,pull["pr"],pull["head"],require_ticked=False)["criteria"]]
    lane=delivery_lane(cfg,pull)
    record=dict(base=merge["base"],merge=merge["merge"],files=merge["files"],head=pull["head"])
    def admit(live,number,stage,reason,epoch):
        current=live["migrationInventory"][str(number)]
        if (not channel.enabled() or live["owner"]!=state["owner"]
                or (current.get("pr"),current.get("head"))!=(pull["pr"],pull["head"])):
            raise Refused("the merge with the default branch lost its owning issue or revision")
        require_capacity(live,channel.broker.capacity,number)
        claims,_=check_files(binding,live,number,paths)
        action=reserve(live,number,stage,reason,epoch,qa_repair=True)
        action.update(baseMerge=record,repairPr=current["pr"],inputHead=current["head"],criteria=criteria,
                      approvedRepairFiles=paths,repairFiles=claims,deliveryLane=lane)
        return action
    def send(action):
        source=verified_repair_source(cfg,action)
        start=adopted_source(cfg,action["baseMerge"])
        spec=cfg["targets"]["development"]
        branch=binding["branch"]
        brief=("Acknowledge your assignment with process-worker ack. Read packet.json in the grant. "
               f"{branch} moved and the assigned PR branch no longer merges with it. Your checkout is the merge commit "
               "the process made, with the conflicts left marked in the files packet.json lists. Resolve every "
               f"conflict so the task's delivered behaviour and {branch}'s changes both hold, remove every conflict "
               "marker, run the affected checks, and commit the resolution as a new commit on top. Do not rebase, "
               "amend or reset the merge commit, and change nothing else. Submit the corrected commit with "
               "process-worker settle approved. For pnpm projects use the image's /opt/process-pnpm-store offline "
               "cache as shown in /run/process-kit/scripts/pnpm-offline-check. The worker has no network. Nobody "
               "answers questions in this terminal, so never wait for an answer. Settle referred-to-owner only when "
               "a conflict cannot be resolved without a product decision, with a report that names it.")
        brief+=commit_instructions(action.get("deliveryLane"),issue)
        command=launch_argv(spec["harness"],spec["role"],brief,spec.get("model"))
        packet=dict(gate="base-moved",issue=issue,pr=action["repairPr"],head=action["inputHead"],files=paths,
                    **{key:action["baseMerge"][key] for key in ("base","merge")},conflicts=action["baseMerge"]["files"])
        return send_reviewer(cfg,store,channel.enabled,dict(root=start["repository"],branch=source["branch"]),
                             start["revision"],spec,command,{"packet.json":canonical(packet)},action,writable=True)
    return deliver(store,issue,"development",cause,state["epoch"],send,admit=admit)


def repair_decision(action, rejection):
    if (action.get("disposition") in {"exhausted", "referred-to-owner"} and rejection
            and (action.get("repairPr"), action.get("inputHead")) == (rejection["drop"]["pr"], rejection["drop"]["head"])):
        return dict(next="route-owner-decision", issue=action["issue"], stage="development",
                    receipt=action["id"], reason=action["disposition"])


def reconcile_repair_outcome(state, action):
    for route in state.get("repairQueue", {}).get("routes", []):
        if route["issue"] == action["issue"]:
            update_repair_route(route, action)


def update_repair_route(route, action):
    decision = repair_decision(action, route.get("trainRejection"))
    if decision:
        route["selection"] = decision
    elif (action.get("repairPr") and (route.get("selection") or {}).get("receipt") == action["id"]
          and action.get("disposition") == "revision-required"):
        route.pop("selection", None)
        route.pop("checkedSlot", None)


def deliver_repair(channel, issue, rejection):
    from .broker import require_capacity
    from .effects import deliver
    from .harness import launch_argv
    from .reviewer_launch import send_reviewer
    cfg, store = channel.cfg, channel.store
    _, state = store.read()
    owner = state["owner"]
    def admit(current, number, stage, cause, epoch):
        if not channel.enabled() or current["owner"] != owner or owner["machine"] != cfg["machine"]:
            raise Refused("train repair ownership changed")
        require_capacity(current, channel.broker.capacity, number)
        return reserve_repair_files(dict(root=cfg["worktree"]), current, number, rejection, epoch)
    prior = set(state["actions"])
    action = admit(state, issue, "development", None, state["epoch"])
    def handoff(receipt):
        return dict(next="existing-pr-repair", issue=issue, stage="development", receipt=receipt["id"],
                    status=receipt["status"], terminal=receipt.get("terminal"))
    if action["id"] in prior and action.get("transport")!="not-sent":
        return handoff(action)
    source = prepare_repair_checkout(cfg, action)
    spec = cfg["targets"]["development"]
    def send(assigned):
        for _ in range(8):
            tip, live = store.read()
            check_epoch(live, assigned["epoch"])
            if not channel.enabled() or live["owner"] != owner:
                raise Refused("repair assignment lost its project owner")
            assigned = live["actions"][assigned["id"]]
            if assigned.get("criteria"):
                break
            assigned["criteria"] = source["criteria"]
            try:
                store.append(tip, live)
                break
            except Conflict:
                continue
        else:
            raise Conflict("repair criteria await journal confirmation")
        brief = ("Read packet.json in /run/process-grant. Acknowledge with process-worker ack. "
                 "Compare the conflicted files with refs/process/repair-target in your checkout. "
                 "Repair only the recorded train conflict in the assigned PR checkout. "
                 "Run the affected tests and submit the corrected commit using process-worker settle approved.")
        command = launch_argv(spec["harness"], spec["role"], brief, spec.get("model"))
        packet = dict(issue=issue, pr=assigned["repairPr"], head=assigned["inputHead"],
                      rejection=assigned["trainRejection"],criteria=assigned["criteria"])
        return send_reviewer(cfg, store, channel.enabled, source, assigned["inputHead"], spec, command,
                             {"packet.json":canonical(packet)}, assigned, writable=True)
    receipt = deliver(store, issue, "development", action["cause"], state["epoch"], send, admit=admit)
    return handoff(receipt)


# How often, and how far apart in seconds, the pull request is read again after the push before its head counts as
# not read back: the host reports the new head a moment after it accepts the push.
READBACKS,READBACK_WAIT=5,3


def publish_repair(binding, action, observe, push, *, wait=time.sleep):
    def pull():
        observed = observe(binding, action["issue"])["pulls"]
        if any(p["pr"]==action["repairPr"] and p["state"] in {"CLOSED","MERGED"} for p in observed):
            raise RepairSuperseded("the original repair PR closed")
        rows = [p for p in observed if p["state"]=="OPEN"]
        if len(rows)!=1 or rows[0]["pr"]!=action["repairPr"]:
            raise Refused("repair no longer has its original open PR")
        row = rows[0]
        slug = binding["slug"].casefold()
        if (any((row[k] or "").casefold()!=slug for k in ("headRepository","baseRepository"))
                or row["base"]!=binding["branch"] or row["branch"]==binding["branch"]
                or row["branch"].startswith(binding["project"].get("train", {}).get("branchPrefix","train/"))):
            raise Refused("repair publication target is outside the issue branch")
        return row
    prior = pull()
    if prior["head"] == action["head"]:
        return
    if prior["head"] != action["inputHead"]:
        raise RepairSuperseded("another writer advanced the issue branch before repair")
    push("refs/heads/"+prior["branch"], prior["head"], action["head"])
    for attempt in range(READBACKS):
        current = pull()
        if (current["branch"], current["head"]) == (prior["branch"], action["head"]):
            return
        if current["head"] != prior["head"] or attempt == READBACKS-1:
            # Another head, or still the old one after every read: the next pass reads it again before any push.
            raise Refused("repair requires readback of the corrected PR head")
        wait(READBACK_WAIT)


def repair_record(storage, job):
    publication = job.get("publication")
    if publication:
        digest = publication["record"]
        record = json.loads(read_plan(storage, digest))
        if (record["train"], record["head"]) != (publication["branch"], publication["head"]):
            raise Refused("train repair record differs from its publication")
        return digest, record
    if job.get("result") == "empty-train" and job.get("assembly"):
        digest = job["receipt"]
        packet = json.loads(read_plan(storage, digest))
        if "result" in packet and "record" in packet:
            from .assembly_publish import verify_drop_receipts
            result, record = packet["result"], packet["record"]
            if result["exit"] or result["pr"] or result["pushed"] or result["problems"] or record["included"]:
                raise Refused("unexpected empty train publication")
            run = json.loads(read_plan(storage, job["assembly"]))["run"]
            verify_drop_receipts(record, run, result, job)
            return digest, dict(record, dropped=[r for r in record["dropped"]
                                                 if r["run"] == run and r["reason"] in {"conflict","build"}])


def train_records(state):
    """The jobs that hold the published record of a train, newest slot first, each with the evidence folder its
    record lies in: every finished build, and every promotion that rebuilt or finished its train. A promotion that
    rebuilds its train on a moved default branch assembles it again and can leave a member out for a conflict, like
    a build."""
    rows = []
    for slot, job in state.get("jobs", {}).items():
        if job["job"] == "train-build" and job["state"] == "complete":
            rows.append((slot.rsplit("/", 1)[-1], slot, ".build-evidence", job))
        elif job["job"] == "train-promotion" and (job.get("publication") or {}).get("promotion"):
            rows.append((slot.rsplit("/", 1)[-1], slot, ".matrix-evidence", job))
    return [(suffix, job) for _, _, suffix, job in sorted(rows, key=lambda row: row[:2], reverse=True)]


def published_conflicts(cfg, state, pulls):
    candidates = {(pull["pr"], pull["head"]): pull for pull in pulls}
    found = {}
    for suffix, job in train_records(state):
        if not candidates:
            break
        observed = repair_record(Path(cfg["witness"]).with_suffix(suffix), job)
        if not observed:
            continue
        digest, record = observed
        for member in record["included"]:
            candidates.pop((member["pr"], member["head"]), None)
        rejected = {(row["pr"], row["head"]) for row in record["dropped"]}
        for key in rejected & candidates.keys():
            pull = candidates.pop(key)
            drop = conflict_for_pull(record["dropped"], pull)
            if drop:
                found[key] = dict(record=digest, train=record["train"], drop=drop)
    return found


def collect(cfg,store,epoch,slot,binding,today,*,read_inventory=inventory):
    _, current = store.read()
    if (current.get("owner") or {}).get("machine") != cfg["machine"] or current["project"] != binding["slug"]:
        raise Refused("repair inventory requires the owning project and machine")
    _, existing = start_slot(store,epoch,"review-repair",slot,{"review-repair"})
    if existing["state"] == "complete":
        return existing
    packet = read_inventory(binding,today)
    return save_inventory(cfg,store,epoch,slot,packet)


def current_inventory(state):
    queue = state.get("repairQueue") or {}
    return (queue.get("epoch") == state["epoch"]
            and queue.get("directorLaunch") == (state.get("directorLaunch") or {}).get("id"))


def refresh_after_start(director,binding,read_inventory=inventory):
    from datetime import date
    _,state = director.store.read()
    epoch = state["epoch"]
    queue = state.get("repairQueue") or {}
    owner = state.get("owner") or {}
    launch = (state.get("directorLaunch") or {}).get("id")
    def authorized(live):
        return (director.enabled() and live.get("owner")==owner and owner.get("machine")==director.cfg["machine"]
                and (live.get("directorLaunch") or {}).get("id")==launch
                and binding["slug"]==director.cfg["project"]==live["project"] and not live.get("retirement"))
    if not authorized(state) or current_inventory(state) or not queue:
        return
    packet = read_inventory(binding,date.today())
    return save_inventory(director.cfg,director.store,epoch,queue["slot"],packet,on_restart=authorized)


def save_inventory(cfg,store,epoch,slot,packet,*,on_restart=None):
    evidence = save_bytes(Path(cfg["witness"]).with_suffix(".repair-evidence"),canonical(packet))
    for _ in range(8):
        tip,state = store.read()
        check_epoch(state,epoch)
        if (state.get("owner") or {}).get("machine") != cfg["machine"]:
            raise Refused("repair inventory lost ownership")
        if on_restart:
            if not on_restart(state) or current_inventory(state):
                return
            record = {}
        else:
            record = state["jobs"][slot]
            if record["state"] == "complete":
                return record
        routes = []
        previous = state.get("repairQueue",{})
        prior_routes = {r["issue"]:r for r in previous.get("routes",[])} if previous.get("epoch")==epoch else {}
        conflicts = published_conflicts(cfg, state, (pull for item in packet["items"] for pull in item["pulls"]))
        for item in packet["items"]:
            issue = item["issue"]
            task = state.get("tasks",{}).get(str(issue))
            if str(issue) in state.get("landedTasks",{}):
                continue
            material = hashlib.sha256(canonical(item)).hexdigest()
            route = dict(issue=issue, evidence=evidence, material=material)
            for pull in item["pulls"]:
                conflict = conflicts.get((pull["pr"], pull["head"]))
                if conflict:
                    route["trainRejection"] = conflict
                    break
            if task and task.get("active"):
                route.update(next="observe-current-action",receipt=task["active"])
            elif task and task.get("scope_evidence") and task["stage"] not in {"done","complete"}:
                from .task_recovery import assignment
                route.update(next="reconcile-existing-assignment",assignment=assignment(state,str(issue),task))
            else:
                route.update(next="verify-existing-pr",pulls=[dict(pr=p["pr"],head=p["head"]) for p in item["pulls"]])
                prior = prior_routes.get(issue,{})
                if (prior.get("material")==material and prior.get("trainRejection")==route.get("trainRejection")
                        and (prior.get("selection") or {}).get("receipt")):
                    route["selection"] = prior["selection"]
                history = state["stages"].get(f"{issue}/development", [])
                if history:
                    update_repair_route(route, state["actions"][history[-1]])
            routes.append(route)
        record.update(state="complete",receipt=evidence,iteration=packet["iteration"],routes=routes,
                      needsReview=packet["needsReview"])
        state["repairQueue"] = dict(slot=slot,epoch=epoch,routes=routes,evidence=evidence)
        if (state.get("directorLaunch") or {}).get("id"):
            state["repairQueue"]["directorLaunch"] = state["directorLaunch"]["id"]
        try:
            store.append(tip,state)
            return record
        except Conflict:
            continue
    raise Conflict("review and repair ownership changed during inventory")


def route_existing(director):
    """Adopt a verified Not Ready item through the normal limited selection path."""
    if not director.enabled() or not director.cfg.get("automaticSources"):
        return
    _,state = director.store.read()
    queue = state.get("repairQueue",{})
    epoch = state["epoch"]
    if queue and not current_inventory(state):
        from .config import project_binding
        refresh_after_start(director,project_binding(director.cfg["worktree"]))
        _,state = director.store.read()
        queue = state.get("repairQueue",{})
    if (state["epoch"] != epoch or not current_inventory(state) or (state.get("owner") or {}).get("machine") != director.cfg["machine"]
            or state.get("retirement")):
        return
    for route in queue["routes"]:
        issue = route["issue"]
        selection = route.get("selection") or {}
        if (route["next"] != "verify-existing-pr" or not route["pulls"] or str(issue) in state.get("tasks",{})
                or str(issue) in state.get("landedTasks",{}) or selection.get("receipt")
                or route.get("checkedSlot")==queue["slot"]):
            continue
        from .broker import CapacityFull,require_capacity
        from .admission import LaunchHeld
        try:
            require_capacity(state,director.broker.capacity,issue)
            result = director.select((),list(map(int,state.get("tasks",{}))),(),epoch,eligible={issue},required_status="Not Ready")
        except (CapacityFull, LaunchHeld):
            continue
        except RepairCriteriaMissing as error:
            result = dict(issue=issue, next="route-owner-decision", stage="development", reason=str(error))
        # Other routes and receipts may have progressed while the tracker was read.
        for _ in range(8):
            tip,live = director.store.read()
            check_epoch(live,epoch)
            current = live.get("repairQueue",{})
            if (current.get("slot") != queue["slot"] or current.get("evidence") != queue["evidence"]
                    or not director.enabled() or live["owner"]["machine"] != director.cfg["machine"]):
                return
            row = next(r for r in current["routes"] if r["issue"] == issue)
            if row.get("selection")!=route.get("selection") or row.get("checkedSlot")==queue["slot"]:
                return
            row["selection"] = result
            row["checkedSlot"] = queue["slot"]
            selected_action = live["actions"].get(result.get("receipt"))
            if selected_action and selected_action.get("repairPr"):
                update_repair_route(row, selected_action)
            try:
                director.store.append(tip,live)
                if result.get("next") == "route-owner-decision" and not result.get("receipt"):
                    break
                return
            except Conflict:
                continue
        else:
            raise Conflict("repair selection needs reconciliation")
