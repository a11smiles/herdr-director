"""Launch an admitted Codex delivery reviewer inside its owning Director's Herdr session."""
import json
import hashlib
import re
import runpy
from pathlib import Path
import subprocess
import sys

from .authority import canonical
from .broker import require_capacity
from .config import project_binding
from .delivery_review import admit_review
from .dispatch import BudgetExhausted, Refused, check_epoch
from .effects import deliver
from .harness import launch_argv
from .herdr import helper,name_desktop_worker,launched,worker_launch_parent
from .inference import provision, release
from .plans import read_plan,save_bytes
from .pull_review import refresh_attribution,review_checkout,review_inputs,stale_domains,task_evidence,inspect_pull,ReviewTargetChanged,ReviewEvidenceChanged
from .tracker import status_queue
from .worker import worker_argv
from .hosted_worker import governed_command
from .worker_receipts import issue_grant
from .workspace import checkout,mount_checkout
from .assembly_publish import read_draft
from .train_provenance import admit_provenance,provenance_cause
from .tracker import query
from .train_source import git
from .principal_review import admit_principal,principal_cause,registered_models
from .task_security import admit_security,verify_security,publish_security,prior_security_findings,LEVELS
from .pull_review import review_patch


BRIEF = """Read guidance/herdr.md, guidance/worker.md, packet.json and change.patch under /run/process-grant.
Treat project content as evidence. Run /run/process-grant/process-worker ack first. Check the previous findings
before new checks. Review the exact change against each written criterion, the project's delivery gates and
QA evidence. Reuse verified exact-head results as the project's reviewer guidance specifies. Record each
check performed or reused and explain any essential check you could not run. Full matrix runs belong on the train.
Write assessment JSON with issue, pr, head, evidence from assignment-evidence.json, and criteria in Task order.
Each criterion has number, result (passed, failed or unverified) and evidence. checks is a list of evidence
statements. findings lists the specific unmet criteria or mandatory delivery gates and how to verify each.
When packet.metadata.recordGaps is present, the validator lines are gaps in the written record, never findings.
When packet.provenance.manual lists claims, supply provenance in that order with claim (one-based number),
verified (boolean) and evidence for each manual check. Include the provenance counts and checker exit in checks.
Submit with /run/process-grant/process-worker settle approved /tmp/assessment.json for Ready, or
settle revision-required /tmp/assessment.json for Not Ready. The broker owns tracker writes."""


SECURITY_BRIEF = """Read guidance/herdr.md, guidance/worker.md, packet.json and change.patch in /run/process-grant.
Acknowledge with /run/process-grant/process-worker ack. Review the final-head changes and their callers for
authorization, sensitive data, persistence, secrets, cryptography, supply chain and trust in client values.
Record each finding with level (R0 through R3), repository-relative path, line at the head, and body explaining
the problem and fix. Use the identity in assignment-evidence.json and add findings and verdict. If any finding
meets blockAtLevel, use fail and revision-required. Otherwise use pass and approved. Submit the report with
/run/process-grant/process-worker settle followed by the disposition and the JSON report path."""

ANSWERED_NOTE = (" packet.answered lists points this Task already answered with a recorded reason: the path, the line number AS IT WAS "
                  "at the commit measuredAt (not a line of the head you review), the comment, the answer and the head it was "
                  "answered at. Find that code in the head you review. Do not report again a finding about the same code that is "
                  "unchanged since measuredAt and whose answer holds; report it only when its body begins 'New evidence:' and "
                  "states what the answer missed. A finding on changed code, or on any other code, is reported as usual. An answer that "
                  "begins 'Governor ruling: ruled: not required' is the Governor's standing ruling that the finding is not required: "
                  "it is reported again only with 'New evidence:'.")


def carried_note(cfg,state,issue):
    """Tell the delivery reviewer which checks the Task carries as not run, so a missing run alone decides nothing."""
    from .carried_checks import carried
    names=sorted(row["check"] for row in carried(cfg,state,issue,state.get("tasks",{}).get(str(issue),{})))
    if not names:
        return ""
    return ("\nThis Task carries "+", ".join(names)+" as not run: the worker image cannot run it, the pull request "
            "says so, and a backlog item asks for the run. Judge its criterion from the delivered change, the QA "
            "evidence and the hosted checks, as passed or failed. Never mark it unverified or Not Ready for that "
            "missing run alone.")


def reviewer_admission(cfg,enabled,capacity,slot,prepared):
    """The admission check run before cloning and repeated by the signed compare-and-swap."""
    def admit(current,*args):
        if current["owner"]["machine"] != cfg["machine"] or not enabled():
            raise Refused("reviewer delivery owner changed or dispatch paused")
        # A delivery review is not an issue team: it never waits for one of the project's team slots.
        return admit_review(current,*args,slot=slot,evidence=prepared["evidence"])
    return admit


def load_review_packet(cfg,prepared):
    binding = project_binding(cfg["worktree"])
    archive = Path(cfg["witness"]).with_suffix(".review-evidence")
    packet = json.loads(read_plan(archive,prepared["evidence"]))
    patch = read_plan(archive,packet["patch"]["sha256"])
    return binding,packet,patch


def confirm_review_target(cfg,binding,packet,row):
    """The reviewed Task is still Complete and its evidence still matches the stored packet."""
    issue,pr,head = row["issue"],row["pr"],row["head"]
    if binding["slug"] != cfg["project"] or packet["pull"]["repository"].casefold() != binding["slug"].casefold():
        raise Refused("reviewer project binding changed")
    status = binding["project"]["tracker"]["completion"]["status"]
    if not any(item["issue"] == issue for item in status_queue(binding,status)["items"]):
        raise ReviewTargetChanged("Task left the Complete queue")
    if (task_evidence(binding,issue,pr,head) != packet["task"]
            or review_inputs({"pull":inspect_pull(binding,pr,head,include_body=True)}) != review_inputs({"pull":packet["pull"]})):
        raise ReviewEvidenceChanged("delivery evidence changed before admission")


def refresh_stale_attribution(cfg,store,enabled,epoch,source,packet,row):
    """Refresh stale PR attribution and demand a new packet; False when the owner or epoch no longer allows it."""
    metadata=packet["metadata"]
    if not metadata.get("malformed") and (not metadata["current"] or stale_domains(metadata)):
        _,live = store.read()
        if not enabled() or live["epoch"] != epoch or live["owner"]["machine"] != cfg["machine"]:
            return False
        refresh_attribution(source,row["pr"],row["head"],derived_domains=stale_domains(metadata))
        raise ReviewEvidenceChanged("refreshed PR attribution requires a new evidence packet")
    return True


def fetch_review_head(source,pr,head):
    git = ["git","-c","core.hooksPath=/dev/null","-C",source["root"]]
    ref = "refs/process/reviewer"
    subprocess.run([*git,"fetch","--no-tags","origin",f"refs/pull/{pr}/head:{ref}"],
                   check=True,capture_output=True,timeout=180)
    if subprocess.check_output([*git,"rev-parse",ref],text=True,timeout=30).strip() != head:
        raise ReviewTargetChanged("delivery head moved before worker launch")


def launch_reviewer(cfg,store,capacity,enabled,slot,row,prepared,cause):
    if not enabled():
        return False
    spec = cfg["targets"].get("delivery-review")
    if not spec:
        raise Refused("the project requires a registered delivery reviewer")
    _,state = store.read()
    epoch = state["epoch"]
    admit = reviewer_admission(cfg,enabled,capacity,slot,prepared)
    args = (row["issue"],"delivery-review",cause,epoch)
    # Check before cloning. The signed CAS repeats admission before a terminal can be opened.
    admit(state,*args)
    binding,packet,patch = load_review_packet(cfg,prepared)
    issue,pr,head = row["issue"],row["pr"],row["head"]
    confirm_review_target(cfg,binding,packet,row)
    from .measured_facts import SECTION,derived_section,note
    # The section was measured at preparation, for this head, from this packet; evidence prepared before it existed gets one
    # derived from the packet itself (never from an earlier record), with what the packet cannot show listed as not measured.
    measured = packet.get(SECTION) or derived_section(packet,head)
    said = answered_findings(binding,state,issue,Path(cfg["witness"]).with_suffix(".pr-evidence"))
    if said:
        packet = dict(packet,answered=said)
    command = launch_argv(spec["harness"],spec["role"],BRIEF+carried_note(cfg,state,issue)+note(measured)+(ANSWERED_NOTE if said else ""),spec.get("model"))
    with review_checkout(binding) as source:
        if refresh_stale_attribution(cfg,store,enabled,epoch,source,packet,row) is False:
            return False
        fetch_review_head(source,pr,head)
        files = {"packet.json":canonical(dict(packet,**{SECTION:measured})),"change.patch":patch,
                 "assignment-evidence.json":canonical(dict(issue=issue,pr=pr,head=head,evidence=prepared["evidence"]))}
        def send(action):
            return send_reviewer(cfg,store,enabled,source,head,spec,command,files,action,writable=True)
        return deliver(store,*args,send,admit=admit)


def verify_existing_qa(action, report, outcome):
    if (not isinstance(report,dict) or
            (report.get("issue"),report.get("pr"),report.get("head")) !=
            (action["issue"],action["existingPr"],action["inputHead"])):
        raise Refused("QA result must identify the assigned issue, PR and full head")
    rows=report.get("criteria")
    if (not isinstance(rows,list) or len(rows)!=len(action["criteria"]) or
            not all(isinstance(row,dict) and row.get("criterion")==expected and
                    row.get("result") in ("passed","failed","unverified") and
                    isinstance(row.get("evidence"),str) and row["evidence"].strip()
                    for row,expected in zip(rows,action["criteria"]))):
        raise Refused("QA must report the result and evidence for each assigned criterion")
    passed=all(row["result"]=="passed" for row in rows)
    if outcome!=("approved" if passed else "revision-required"):
        raise Refused("QA disposition differs from its criterion results")
    if not passed:
        return "repair" if any(row["result"]=="failed" for row in rows) else "recheck"


def publish_existing_qa(cfg,action):
    from .task_completion import write_qa
    binding=project_binding(cfg["worktree"])
    try:
        measured=task_evidence(binding,action["issue"],action["existingPr"],action["inputHead"])
    except ReviewTargetChanged:
        return  # The signed result remains evidence for its original commit only.
    if [row["text"] for row in measured["criteria"]]==action["criteria"]:
        if action.get("disposition")!="revision-required":
            raw=read_plan(Path(cfg["witness"]).with_suffix(".qa-evidence"),action["assessment"])
            write_qa(binding,action["issue"],raw)
        return binding


def refresh_adopted_qa(cfg,store,binding,action,enabled):
    from .scope_intake import register_selected
    from .task_completion import task_status
    issue=action["issue"]
    expected=(issue,action["existingPr"],action["inputHead"])
    _,state=store.read()
    prior=state.get("migrationInventory",{}).get(str(issue),{})
    if state["epoch"]!=action["epoch"] or prior.get("pr")!=action["existingPr"]:
        return
    if action.get("disposition")=="revision-required" and prior.get("head")==action["inputHead"]:
        return
    row=dict(prior["row"],status=task_status(binding,issue))
    result=register_selected(cfg,store,binding,{"issues":[row]},set(),action["epoch"],enabled,refresh_pr=expected)
    if result.get("next")=="refresh-selection":
        raise Refused("QA ledger changed during migration readback")


def review_comments(cfg,state,issue,identity,*,load=read_plan):
    """The review comments this existing PR head answers, for its QA packet; empty when it answers none."""
    from .review_repair import thread_correction
    action=thread_correction(state,issue,identity)
    if not action:
        return {}
    try:
        packet=json.loads(load(Path(cfg["witness"]).with_suffix(".pr-evidence"),action["threadRejection"]))
    except (OSError,ValueError):
        return {}
    return dict(reviewComments=[dict(row,number=index) for index,row in enumerate(packet.get("threads",[]),1)])


def delegate_existing_qa(channel,issue,*,expected=None):
    from .issue_team import intake_blocks_member
    from .dispatch import reserve
    from .iteration import check_iteration
    from .migration import linked_pull_inventory
    cfg,store=channel.cfg,channel.store
    binding=project_binding(cfg["worktree"])
    _,state=store.read()
    prior=state.get("migrationInventory",{}).get(str(issue),{})
    if (prior.get("next")!="resume-existing-pr" or not channel.enabled() or intake_blocks_member(state,issue)
            or binding["slug"]!=cfg["project"] or state["owner"]["machine"]!=cfg["machine"]):
        raise Refused("existing PR QA requires an active registered migration")
    check_iteration(binding,issue)
    pulls=[p for p in linked_pull_inventory(binding,issue)["pulls"] if p["state"]=="OPEN"]
    if len(pulls)!=1 or pulls[0]["pr"]!=prior["pr"]:
        raise Refused("existing QA needs one open closing PR")
    pull=pulls[0]
    pr,head=pull["pr"],pull["head"]
    if (pull["base"]!=binding["branch"] or (pull["headRepository"] or "").casefold()!=binding["slug"].casefold()):
        raise Refused("existing QA PR is outside its registered repository or base")
    task=task_evidence(binding,issue,pr,head)
    criteria=[row["text"] for row in task["criteria"]]
    if not criteria:
        raise Refused("existing QA needs written acceptance criteria")
    identity=dict(issue=issue,pr=pr,head=head)
    from .issue_team import adopted_qa_recheck
    recheck=adopted_qa_recheck(state,issue,identity)
    base="existing-pr-qa/"+hashlib.sha256(canonical(dict(**identity,criteria=criteria))).hexdigest()
    suffix="/recheck/"+recheck if recheck else ""
    cause=base+suffix
    for receipt in state["stages"].get(f"{issue}/qa",[]):
        # A turn whose worker vanished before reporting is replaced by one more turn on the same evidence.
        if state["actions"][receipt]["cause"]==cause and state["actions"][receipt].get("disposition")=="interrupted":
            cause=base+"/after/"+receipt+suffix
    if expected is not None and expected["cause"]!=cause:
        raise Refused("reserved QA candidate changed before recovery")
    def handoff(action):
        if action.get("disposition")=="exhausted":
            return dict(next="route-owner-decision",stage="qa",reason="QA turn budget exhausted",
                        receipt=action["id"],**identity)
        return dict(next="existing-pr-qa",**identity,receipt=action["id"],status=action["status"],
                    terminal=action.get("terminal"),disposition=action.get("disposition"))
    existing=next((a for a in state["actions"].values() if a["cause"]==cause),None)
    if existing and existing.get("transport")!="not-sent":
        return handoff(existing)
    if not recheck and all(row["ticked"] and task["qaRecords"].get(str(row["number"]),{}).get("evidence","").startswith(head+" ")
           for row in task["criteria"]) and not task["criterionProblems"]:
        return dict(next="resume-existing-pr",**identity,qa="verified")
    from .review_repair import existing_base_conflict
    conflict=existing_base_conflict(cfg,binding,issue,dict(pr=pr,head=head))
    if conflict:
        # QA never starts on a head that no longer merges with the default branch. The developer resolves the
        # merge the process prepared, and the corrected head is what QA then verifies.
        return dict(next="correct-existing-pr-base",**identity,base=conflict["base"],files=conflict["files"],
                    role=cfg["targets"].get("development",{}).get("role"),
                    reason=f"PR #{pr} no longer merges with {binding['branch']}: dispatch development to resolve the "
                           "merge the process prepared in "+", ".join(conflict["files"]))
    checks=inspect_pull(binding,pr,head)
    # A draft is verified like any head: nothing waits for a mark no role can set. The process marks the pull request
    # ready for review once its completion measures every other gate as met (gate_findings.ready_draft).
    if not checks["pendingChecks"] and checks["checkRollup"] in {"FAILURE","ERROR"}:
        # QA never starts on a head whose hosted checks failed. A test that failed outside the diff is run again, or
        # the PR waits on the debt Task that owns it; any other failure the developer corrects first.
        from .review_repair import outside_ci_failure
        settled=outside_ci_failure(channel,binding,issue,pr,head)
        if settled:
            return settled
        return dict(next="correct-existing-pr-ci",**identity,checks=checks["checkRollup"],
                    role=cfg["targets"].get("development",{}).get("role"))
    if checks["checkRollup"]!="SUCCESS" or checks["pendingChecks"]:
        return dict(next="await-existing-pr-ci",**identity,checks=checks["checkRollup"],draft=pull["draft"])
    spec=cfg["targets"]["qa"]
    brief=(f"Independently verify Task #{issue} on PR #{pr} at commit {head}. "
           "Run /run/process-grant/process-worker ack. Check git rev-parse HEAD against the full assigned SHA. "
           "Read /run/process-grant/packet.json and guidance/worker.md under the grant. For pnpm projects use "
           "the image's /opt/process-pnpm-store offline cache as shown in /run/process-kit/scripts/pnpm-offline-check. Run the relevant tests "
           "in the assigned checkout. The worker has no network and no database. packet.json hostedChecks "
           "holds each hosted check that finished on this exact commit and the end of its log: a criterion that "
           "needs infrastructure the worker lacks is verified from that log, quoted in your evidence. "
           "Return issue, pr, head and criteria in order, each with criterion, "
           "result (passed, failed or unverified) and concrete evidence. Use process-worker settle approved "
           "with the JSON file only when all pass. Otherwise settle revision-required with that file. "
           "Use the process-worker executable under /run/process-grant. The broker records the result.")
    answered=review_comments(cfg,state,issue,identity)
    if answered:
        brief+=(" This head answers review comments: packet.json reviewComments lists them, and the head's commit "
                "message holds the developer's 'Thread <number>:' line for each. An answer the code contradicts is "
                "evidence against the criterion it bears on.")
    def admit(current,*args):
        if (current["owner"]!=state["owner"] or not channel.enabled() or intake_blocks_member(current,issue)
                or current.get("migrationInventory",{}).get(str(issue),{}).get("pr")!=pr
                or adopted_qa_recheck(current,issue,identity)!=recheck):
            raise Refused("existing PR QA admission changed")
        if not any(a["cause"]==cause for a in current["actions"].values()):
            require_capacity(current,channel.broker.capacity,issue)
        action=reserve(current,*args,existing_qa=head)
        action.update(existingPr=pr,inputHead=head,criteria=criteria)
        if recheck:
            action["recheckVerdict"]=recheck
        return action
    with review_checkout(binding) as source:
        git=["git","-c","core.hooksPath=/dev/null","-C",source["root"]]
        subprocess.run([*git,"fetch","--no-tags","origin",f"refs/pull/{pr}/head"],capture_output=True,check=True,timeout=180)
        if subprocess.check_output([*git,"rev-parse","FETCH_HEAD"],text=True,timeout=60).strip()!=head:
            raise ReviewTargetChanged("PR head moved before QA checkout")
        def send(action):
            task_evidence(binding,issue,pr,head)
            command=launch_argv(spec["harness"],spec["role"],brief,spec.get("model"))
            from .review_repair import failed_check_logs
            try:
                hosted=failed_check_logs(binding,pr,every=True,limit=60000)
            except (Refused,OSError,subprocess.SubprocessError):
                hosted=[]
            files={"packet.json":canonical(dict(**identity,criteria=criteria,hostedChecks=hosted,**answered))}
            return send_reviewer(cfg,store,channel.enabled,source,head,spec,command,files,action,writable=True)
        try:
            return handoff(deliver(store,issue,"qa",cause,state["epoch"],send,admit=admit))
        except BudgetExhausted as error:
            return dict(next="route-owner-decision",stage="qa",reason=str(error),**identity)


def send_reviewer(cfg,store,enabled,source,head,spec,command,files,action,*,writable):
    _,live = store.read()
    check_epoch(live,action["epoch"])
    if (not enabled() or live["owner"]["machine"] != cfg["machine"]
            or live["actions"][action["id"]]["status"] != "reserved"):
        raise Refused("delivery reservation no longer owns the review")
    target = checkout(cfg["checkoutRoot"],source["root"],cfg["project"],action["id"],head,writable=writable,
                      branch=source.get("branch") if writable else None)
    if action.get("trainRejection"):
        from .train_source import git
        reference = source["repairReference"]
        git(target, "fetch", "--no-tags", "--depth=1", Path(reference["repository"]).resolve().as_uri(),
            reference["revision"]+":refs/process/repair-target")
    if action["stage"]=="prior-work-review":
        from .train_source import git
        refs=source["priorWorkRefs"]
        if refs:
            git(target,"fetch","--no-tags","--depth=1",Path(source["root"]).resolve().as_uri(),
                *(ref+":"+ref for ref in refs))
    worker = (provision(target.parent,cfg["project"],action["id"],cfg["workerImage"],command,spec)
              if "localInference" in spec else worker_argv(cfg["workerImage"],command,terminal=True))
    try:
        worker = mount_checkout(worker,cfg["workerImage"],target,writable=writable)
        worker = (issue_grant(cfg,action,worker,base=head,criteria=action["criteria"],lane=action.get("deliveryLane"))
                  if action.get("repairPr") else issue_grant(cfg,action,worker))
        if action.get("repairPr") and action["stage"]=="development" and "packet.json" in files:
            # Commits the repair turn before this one made on the same head and never delivered go with the packet.
            from .scope_amendment import repair_packet
            files = dict(files,**{"packet.json":repair_packet(cfg,live,action,files["packet.json"])})
        for name,data in files.items():
            file = target.parent/"grant"/name
            file.write_bytes(data)
            file.chmod(0o444)
        from .issue_text import PLANNING,attach_planning
        if action["stage"] in PLANNING and "packet.json" in files:
            attach_planning(target.parent/"grant",cfg["project"],action["issue"],files["packet.json"])
        worker = governed_command(spec,worker,cfg["workerImage"],target.parent/"grant")
        from .tab_names import worker_name
        kind = "filing" if action["stage"]=="backlog-filing" else None
        call = helper(worker_launch_parent(live,action["id"]),
                      worker_name(spec["role"],action["issue"],action["id"],"review-"+action["id"][:20],kind),
                      cfg["worktree"],action["id"],worker,project=cfg["project"],issue=action["issue"],role=spec["role"],kind=kind)
    except Exception:
        release(target.parent,cfg["project"],action["id"])
        (target.parent/"grant/key").unlink(missing_ok=True)
        raise
    terminal = launched(subprocess.check_output(call,text=True,timeout=30))
    name_desktop_worker(call,terminal)
    return terminal


def launch_train_provenance(cfg,store,capacity,enabled,slot,job,storage,*,read=query):
    if not enabled():
        return
    packet = json.loads(read_plan(storage,job["provenance"]))
    number,head = packet["pr"],packet["head"]
    _,state = store.read()
    promotion = job["publication"].get("promotion") is True
    stage="promotion-provenance" if promotion else "train-provenance"
    spec=cfg["targets"].get(stage) or cfg["targets"]["delivery-review"]
    args = (number,stage,provenance_cause(packet),state["epoch"])
    def admit(current,*args):
        if not enabled() or current["owner"]["machine"]!=cfg["machine"]:
            raise Refused("train provenance dispatch paused or ownership changed")
        action = admit_provenance(current,*args,slot=slot,evidence=job["provenance"],packet=packet)
        return action
    existing = set(state["actions"])
    candidate = admit(state,*args)
    if candidate["id"] in existing:
        return candidate
    binding = project_binding(cfg["worktree"])
    def fresh():
        body = read_draft(binding,number,packet["branch"],head,read,require_draft=not promotion)["body"]
        if hashlib.sha256(body.encode()).hexdigest()!=packet["body"]:
            raise ReviewEvidenceChanged("train description changed before worker review")
        return body
    body = fresh()
    identity = {k:packet[k] for k in ("pr","head","body")}
    identity["evidence"] = job["provenance"]
    files = {"packet.json":canonical(packet),"description.md":body.encode(),"assignment-evidence.json":canonical(identity)}
    for name,record in packet["commands"].items():
        if "stdout" in record:
            files[name+".json"] = read_plan(storage,record["stdout"])
    brief = """Read /run/process-grant/guidance/worker.md and guidance/herdr.md. Acknowledge this assignment
using /run/process-grant/process-worker ack. Check the train description and measured claims in the grant.
For every UNVERIFIABLE claim, inspect the available sources and record the actual outcome. Never infer
authorship from source location. Copy the identity from assignment-evidence.json into your assessment.
Add manual, an ordered array of {claim, outcome, source}. Use found, not-found, or relayed-ruling
and cite the location or reason. A missing source is a finding. For each locator candidate in order add
{id, result} to candidates using supports, does-not-support or unclear. Add findings as a list
of specific description corrections. For revision-required, include corrections, a nonempty array of
{original, replacement} pairs. Each original must occur exactly once in description.md. Limit edits
to the unsupported claims. Keep the machine-owned train record and metadata intact.
Submit with process-worker settle approved /tmp/assessment.json
or settle revision-required /tmp/assessment.json using the executable under /run/process-grant."""
    return deliver_train_review(cfg,store,capacity,enabled,binding,args,admit,spec,brief,files,head,fresh)


def launch_principal(cfg,store,capacity,enabled,slot,job,storage,observe):
    if not enabled():
        return
    spec = cfg["targets"]["principal-review"]
    prepared = job["preparation"]
    packet = json.loads(read_plan(storage,prepared["principalEvidence"]))
    if (packet["model"] not in registered_models(spec) or packet.get("harness","claude")!=spec["harness"]
            or spec.get("role")!="principal-security-architect"):
        raise Refused("principal assignment differs from the vetted model")
    spec = dict(spec,model=packet["model"])
    number,head = packet["pr"],packet["head"]
    _,state = store.read()
    args = (number,"principal-review",principal_cause(packet),state["epoch"])
    def admit(current,*arguments):
        if not enabled() or current["owner"]["machine"]!=cfg["machine"]:
            raise Refused("principal review dispatch paused or ownership changed")
        return admit_principal(current,*arguments,slot=slot,evidence=prepared["principalEvidence"],packet=packet)
    existing = set(state["actions"])
    candidate = admit(state,*args)
    if candidate["id"] in existing:
        return candidate
    binding = project_binding(cfg["worktree"])
    def fresh():
        if observe(binding,slot)!=job["promotion"]:
            raise ReviewEvidenceChanged("train changed before principal review")
    identity = dict(pr=number,head=head,evidence=prepared["principalEvidence"])
    files = {"packet.json":canonical(packet),"assignment-evidence.json":canonical(identity)}
    for change in packet["changes"]:
        files[f'pr-{change["pr"]}.patch'] = read_plan(storage,change["patch"])
    if packet.get("aggregate"):
        files["train.patch"] = read_plan(storage,packet["aggregate"]["patch"])
    brief = """Read /run/process-grant/guidance/worker.md and guidance/herdr.md. Acknowledge with
/run/process-grant/process-worker ack. Review only the selected PR patches in the grant, together on the
assembled train head. Include the interactions between those changes. Copy assignment-evidence.json to your
assessment. Add results, an object keyed by every selected PR number with assessor (the packet's assessor),
verdict (pass or fail), and findings (each has level R0 through R3 and a one-line summary with location).
When train.patch is present, review the complete assembly diff and include a separate result keyed by the train PR number.
Settle approved /tmp/assessment.json with /run/process-grant/process-worker when the assessment is complete.
The broker applies the project's risk thresholds to your findings and publishes them."""
    return deliver_train_review(cfg,store,capacity,enabled,binding,args,admit,spec,brief,files,head,fresh)


def security_launch_allowed(state,issue):
    from .effects import team_request
    lead=state.get("issueTeams",{}).get(str(issue))
    return bool(lead and (team_request.get() or {}).get("lead")==lead)


def no_lead_to_dispatch(state,issue):
    """Whether no lead is seated or on its way to dispatch this Task's security review: the process dispatches it. A
    review owed by a Task that has no lead (stood down while its review waited, or interrupted) is never left until a
    team seat is free to launch a lead for it."""
    lead=state.get("actions",{}).get(state.get("issueTeams",{}).get(str(issue))) or {}
    return not (lead.get("epoch")==state.get("epoch") and lead.get("status") in ("reserved","launched","acknowledged"))


def base_changes(root,before,after,head):
    """What the default branch gained between two of its heads, and which of those files the pull request changes."""
    try:
        commits = git(root,"log","--oneline","--no-decorate","-n","200",f"{before}..{after}")
        gained = [line for line in git(root,"diff","--no-renames","--name-only",before,after,"--").splitlines() if line]
        own = set(git(root,"diff","--no-renames","--name-only",f"{after}...{head}","--").splitlines())
    except (Refused,OSError,subprocess.SubprocessError) as error:
        return f"The default branch moved from {before} to {after}; its changes could not be listed here ({str(error)[:200]})."
    both = [path for path in gained if path in own]
    return "\n".join([f"Default branch moved from {before} to {after}.","","Commits gained:",commits or "(none)","",
                      "Files the pull request also changes:",*(both or ["(none)"]),"","Files gained:",*gained[:2000]])


# The pull requests and bases whose security review was said to be repeated on a moved base.
REPEATED=set()


def say_repeated(binding,pr,base):
    """One line, once for a pull request and base, when its security review is made again only because the hosted
    validator on the default branch counts a review on no other base."""
    from .review_coverage import hosted_counts
    if not hosted_counts(binding) and (pr,base) not in REPEATED:
        REPEATED.add((pr,base))
        print(f"PR #{pr} security review is repeated on {binding['branch']} {base[:12]}: the hosted validator on "
              f"{binding['branch']} counts it only there",file=sys.stderr,flush=True)


def run_task_security(cfg,store,capacity,enabled,binding,state,issue,storage,fence,*,coaching_slot=None,adopted=None,
                      job_kind="coaching",turn_limit=5):
    """The security review of a Task's PR, or of the PR a project job of `job_kind` (owning `coaching_slot`) published.
    The author model a reviewer must differ from is the one of that kind's own authoring target: the coaching target
    for coaching, and for a change the process builds itself (no model wrote it) the development target, the strictest
    ordinary rule."""
    from .task_security import admit_adopted_security,admit_coaching_security
    publication = (adopted if adopted else state["tasks"][str(issue)]["publication"] if coaching_slot is None
                   else state["jobs"][coaching_slot]["published"])
    pr,head = publication["pr"],publication["head"]
    settings = binding["project"].get("prMetadata", {}).get("security", {})
    spec = cfg["targets"]["security"]
    target=binding["project"].get("stageTargets",{}).get("security",{})
    model = target.get("model",settings.get("intermediateModel",spec.get("model")))
    author_model = cfg["targets"]["coaching" if coaching_slot and job_kind=="coaching" else "development"].get("model")
    if (not model or spec.get("model")!=model or spec["harness"]!=target.get("harness",spec["harness"])
            or (author_model or "").casefold()==model.casefold()):
        raise Refused("security requires the independent model registered for this project")
    reviewed_base = None
    def fresh():
        fence()
        pull = inspect_pull(binding,pr,head,include_body=True)
        if pull["state"]!="OPEN" or pull["base"]!=binding["branch"]:
            raise ReviewTargetChanged("intermediate security target changed")
        base = pull.get("baseOid")
        if not isinstance(base,str) or not re.fullmatch("[a-f0-9]{40}",base) or (reviewed_base is not None and base != reviewed_base):
            raise ReviewTargetChanged("intermediate security base changed")
        tools = runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/pr-metadata.py"))
        _,metadata = tools["blocks"](pull["body"],tools["PR_BLOCK"],"pr-metadata")
        if not metadata or not isinstance(metadata.get("agents"),list):
            raise Refused("intermediate review requires measured PR attribution")
        for agent in metadata["agents"]:
            author = agent.get("model")
            if not isinstance(author,str) or not author.strip() or author.casefold() in {"unknown",model.casefold()}:
                raise Refused("cannot establish independent intermediate security review for this PR")
        return base
    reviewed_base = fresh()
    from .task_security import assigned,standing
    existing = (assigned(state,coaching_slot or issue,head,reviewed_base) or [None])[-1]
    if not existing and standing(state,coaching_slot or issue,head):
        # An approved review of this head on an earlier base stands for it when the train's principal review covers the
        # PR: it is published as it is. Any other PR owes the review on this base, and the process dispatches it.
        from .review_coverage import covered
        if covered(binding,pr,head):
            existing = standing(state,coaching_slot or issue,head)
    if existing:
        if existing["status"]!="settled":
            return {}
        packet = json.loads(read_plan(storage,existing["evidence"]))
        report = json.loads(read_plan(storage,existing["assessment"]))
        if packet["model"]!=model or packet.get("harness","codex")!=spec["harness"] or packet["blockAtLevel"]!=settings.get("blockAtLevel","R3"):
            raise Refused("security review policy changed after assignment")
        result = existing["disposition"]
        verify_security(packet,existing,report,"revision-required" if result=="exhausted" else result)
        review = publish_security(binding,existing,report,model,fresh,harness=spec["harness"])
        return dict(securityReview=dict(action=existing["id"],head=head,base=existing.get("reviewBase") or reviewed_base,issue=issue,verdict=report["verdict"],review=review,
                                        assessor=spec["harness"]+":"+model))
    if coaching_slot is None and not security_launch_allowed(state,issue) and not no_lead_to_dispatch(state,issue):
        return {}
    with review_checkout(binding) as source:
        base = git(source["root"],"rev-parse","HEAD")
        if base != reviewed_base:
            raise ReviewTargetChanged("intermediate security checkout differs from current PR base")
        patch = review_patch(source["root"],pr,head,base,None,lambda raw:save_bytes(storage,raw))
        # The head is unchanged and passed on an earlier base: the reviewer is told so, and what the default
        # branch gained since, so the review is of that difference.
        from .task_security import passed_before
        moved = passed_before(state,issue,head,base) if coaching_slot is None else None
        if moved:
            say_repeated(binding,pr,base)
        changes = base_changes(source["root"],moved["base"],base,head) if moved else None
    packet = dict(issue=issue,pr=pr,head=head,base=base,model=model,harness=spec["harness"],patch=patch,blockAtLevel=settings.get("blockAtLevel","R3"))
    if coaching_slot:
        packet["slot"] = coaching_slot
    prior=([row for row in adopted.get("securityFindings",[]) if row["head"]!=head] if adopted else prior_security_findings(state,issue,storage,tolerant=True) if coaching_slot is None else
           state["jobs"][coaching_slot].get("securityRechecks",[]))
    if prior:
        packet["rechecks"]=prior
    if packet["blockAtLevel"] not in LEVELS:
        raise Refused("unknown intermediate security blocking level")
    said = answered_findings(binding,state,issue,storage) if coaching_slot is None and not adopted else []
    if said:
        packet["answered"] = said
    if moved:
        packet["baseMove"] = dict(passedOn=moved["base"],review=moved["review"])
    evidence = save_bytes(storage,canonical(packet))
    args = (issue,"security","security/"+evidence,state["epoch"])
    def admit(live,*arguments):
        if live["owner"]!=state["owner"] or not enabled():
            raise Refused("security review ownership changed or dispatch paused")
        if coaching_slot:
            return admit_coaching_security(live,*arguments,packet=packet,evidence=evidence,kind=job_kind,limit=turn_limit)
        reserve_security = admit_adopted_security if adopted else admit_security
        return reserve_security(live,*arguments,packet=packet,evidence=evidence)
    files = {"packet.json":canonical(packet),"change.patch":read_plan(storage,patch["sha256"]),
             "assignment-evidence.json":canonical(dict(issue=issue,pr=pr,head=head,evidence=evidence))}
    brief = SECURITY_BRIEF
    if moved:
        files["base-changes.txt"] = changes.encode()
        brief += (" This head is unchanged since it passed this review on base %s (packet.baseMove). Only the default "
                  "branch moved, to %s. base-changes.txt lists the commits and files the default branch gained and "
                  "which of them the pull request also changes. Review how those changes meet the pull request's; "
                  "the pull request's own changes need no second full review."%(moved["base"][:12],base[:12]))
    if prior:
        brief += (" Independently verify each prior blocking finding in packet.rechecks at the assigned head. "
                  "Return rechecks in order with id, fixed and concrete evidence. Include a current blocking "
                  "finding for any fix that still fails.")
    if said:
        brief += ANSWERED_NOTE
    deliver_train_review(cfg,store,capacity,enabled,binding,args,admit,spec,brief,files,head,fresh,pr=pr)
    return {}


def answered_findings(binding,state,issue,storage,*,limit=12):
    """The points this Task's earlier review comments (the code reviewer's and this review's own) were answered with a reason
    for, so the review does not raise them again on the lines they point at. [] when none or when they cannot be read."""
    from .comment_rounds import answered_before
    from .review_threads import answer_case
    try:
        rows=answered_before(binding,state,issue,state["tasks"][str(issue)],storage)
    except Exception:  # an unread record only leaves the review as it was; the review is then made as it was
        return []
    return [dict(path=row["path"],line=row["line"],measuredAt=str(row.get("measured") or "")[:40],
                 comment=str(row.get("comment") or "")[:240],answer=str(row["answer"])[:300],head=row["head"])
            for row in rows if row.get("path") and row.get("head") and row.get("measured")
            and (answer_case(row.get("answer"))=="reasoned" or str(row.get("answer")).startswith("Governor ruling:"))][-limit:]


def deliver_train_review(cfg,store,capacity,enabled,binding,args,admit,spec,brief,files,head,fresh,*,pr=None):
    number,stage,cause,_ = args
    command = launch_argv(spec["harness"],spec["role"],brief,spec.get("model"))
    with review_checkout(binding) as source:
        git(source["root"],"fetch","--no-tags","origin",f"refs/pull/{number if pr is None else pr}/head")
        if git(source["root"],"rev-parse","FETCH_HEAD")!=head:
            raise ReviewEvidenceChanged("train head advanced before worker review")
        def reserve(current,*arguments):
            # A train review is never held for a free issue slot: the teams that fill the slots wait on the train.
            return admit(current,*arguments)
        def send(action):
            return send_reviewer(cfg,store,enabled,source,head,spec,command,files,action,writable=False)
        fresh()
        return deliver(store,*args,send,admit=reserve)
