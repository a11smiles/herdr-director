"""Publish a settled review through the project's head-checked, idempotent status writer."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from .config import project_binding
from .dispatch import Refused,check_epoch
from .delivery_review import verify_assessment
from .journal import Conflict
from .jobs import finish_review_inventory
from .plans import read_plan,save_bytes
from .process_text import exempt_recorded
from .authority import canonical
from .pull_review import ReviewEvidenceChanged,review_checkout,review_inputs,review_packet
from .launch_argv import argv_for


GATE_ROW=re.compile(r"^\|\s*([A-Z]+\d+)\s*\|\s*(FAIL|FAILED)\s*\|(.*?)\|?\s*$")


def failed_gate_rows(packet):
    """The rows of the pull request's QA table whose recorded result is a failure (a row that waits for publication
    is BLOCKED, not failed): the delivered work itself did not pass them."""
    body=((packet or {}).get("pull") or {}).get("body")
    rows=[]
    for line in (body if isinstance(body,str) else "").splitlines():
        found=GATE_ROW.match(line.strip())
        if found:
            rows.append(dict(row=found.group(1),result=found.group(2),evidence=found.group(3).strip()))
    return rows


# A finding of the delivery review about the pull request's risk rationale carries the gate it was raised under (the PR's
# description, G20) and the field it is about (the metadata block's assessments.risk): the identifiers, not the words.
RISK_FINDING=re.compile(r"^\s*G20\b.*\bassessments\.risk\.(?:rationale|level)\b")
RISK_NAMED="the pull request's risk rationale, as its delivery review found it"


def risk_findings(findings):
    """The findings of a delivery review that are about the risk rationale or level of the pull request's metadata."""
    return [line for line in findings or [] if isinstance(line,str) and RISK_FINDING.search(line) and "securityReview" not in line]


def risk_case(task,*,pr,head,review,findings,published,confirmed,storage):
    """The changes that put the delivery reviewer's finding and the conformance reviewer's position to the Governor as one
    case, once: the head is decided there and no other turn is asked."""
    packet=save_bytes(storage,canonical(dict(gate="risk",pr=pr,head=head,receipt=review,findings=findings,
        deliveryReview="the delivery reviewer finds the risk rationale of the pull request's metadata wrong, in these words",
        published=published,conformance=confirmed,
        conformanceReview="the conformance reviewer, asked again for the risk verdict on this head, gave this rationale and level")))
    return dict(stage="adjudicate-delivery-gate",gateRechecked=review,
                gateDecision=dict(gate="risk",head=head,receipt=review,digest=packet,exhausted=[],
                                  reason=f"the delivery review of PR #{pr} faults the risk rationale and the conformance reviewer, asked "
                                         "again on the same head, confirms it: a developer turn cannot settle which is right"),
                deliveryRisk=dict(task.get("deliveryRisk") or {},head=head,review=review,findings=findings,state="governor"))


def route_risk_finding(state,task,receipt,assessment,storage,packet):
    """Send a Not Ready about the pull request's risk rationale to the risk recheck of its conformance reviewer, once for a
    head and finding; when that reviewer already gave its verdict on this head, to the Governor as one case. True when routed."""
    found=risk_findings(assessment.get("findings"))
    if not found:
        return False
    from .metadata_assessment import block_risk,conformance_risk
    head=receipt["head"]
    digest=hashlib.sha256(canonical(found)).hexdigest()
    held=task.get("deliveryRisk") or {}
    if (held.get("head"),held.get("digest"))==(head,digest):
        return False
    published=block_risk(((packet or {}).get("pull") or {}).get("body"))
    mark=dict(head=head,digest=digest,review=receipt["action"],findings=found,published=published)
    if (task.get("riskRecheck") or {}).get("head")==head:
        task.update(risk_case(dict(deliveryRisk=mark),pr=receipt["pr"],head=head,review=receipt["action"],findings=found,
                              published=published,storage=storage,
                              confirmed=conformance_risk(state,receipt["issue"],head,storage.with_suffix(".review-evidence"))))
        return True
    from .task_publication import risk_recheck
    task.update(risk_recheck(task,dict(pr=receipt["pr"],head=head,named=[RISK_NAMED]),storage),gateRechecked=receipt["action"],
                deliveryRisk=dict(mark,state="asked"))
    return True


# A finding of the delivery review that faults a required operation of the approved plan names the plan's operation (O<n>) and the
# gate it was recorded under (G<n>): the identifiers, not the words.
PLAN_OPERATION=re.compile(r"(?:[Pp]lan[\s-]+(?:[Oo]peration\s+)?|[Rr]equired\s+)(O\d+)\b")
GATE_NAME=re.compile(r"\bG\d+\b")


def plan_operation(findings,rows):
    """{operation, findings} when the review's findings fault a plan operation and the failed QA rows (`rows`) are all gates those
    findings name, else None. Such a fault is in the plan, which only its architect corrects: no change inside the Task's scope
    can make the operation pass."""
    named=[line for line in findings or [] if isinstance(line,str) and PLAN_OPERATION.search(line)]
    if not named or any(not any(row["row"] in GATE_NAME.findall(line) for line in named) for row in rows):
        return None
    return dict(operation=PLAN_OPERATION.search(named[0]).group(1),findings=named)


def route_plan_operation(task,receipt,found,storage,packet):
    """Return the approved plan to its architect to correct the operation the review faulted, once for a head and operation,
    through the plan return a draft turn takes (operational.draft_brief); the plan review judges the corrected plan and QA
    measures the head again. When the plan was already corrected for this operation on this head, put it to the Governor as
    one case."""
    head=receipt["head"]
    digest=hashlib.sha256(canonical(found["findings"])).hexdigest()
    held=task.get("planOperation") or {}
    named={name for line in found["findings"] for name in GATE_NAME.findall(line)}
    brief=dict(gate="delivery-review",issue=receipt["issue"],pr=receipt["pr"],head=head,receipt=receipt["action"],
               operation=found["operation"],findings=found["findings"],plan=task.get("approvedPlan"),
               gateRows=[row for row in failed_gate_rows(packet) if row["row"] in named])
    if (held.get("head"),held.get("operation"))==(head,found["operation"]):
        task.update(stage="adjudicate-delivery-gate",gateDecision=dict(
            gate="delivery-review",head=head,receipt=receipt["action"],digest=save_bytes(storage,canonical(brief)),exhausted=[],
            reason=f"the delivery review of PR #{receipt['pr']} faults plan operation {found['operation']} on head {str(head)[:12]} "
                   "again after its architect corrected the plan: a developer turn cannot settle it"),
            planOperation=dict(held,state="governor"))
        return
    task.update(stage="plan",active=None,correction=None,
                planReturn=dict(kind="operation",operation=found["operation"],answer=save_bytes(storage,canonical(brief)),
                                receipt=hashlib.sha256(canonical([receipt["issue"],"plan-operation",head,digest])).hexdigest()),
                planOperation=dict(head=head,digest=digest,operation=found["operation"],plan=task.get("approvedPlan"),
                                   review=receipt["action"],state="asked"),
                rechecks=dict(task.get("rechecks",{}),qa=receipt["action"],completion=receipt["action"]),gateRechecked=receipt["action"])
    for name in ("approvedPlan","started","reviewPermit","reviewStop","adjudicatedCandidate","reviewRoute"):
        task.pop(name,None)


def route_rejected_delivery(state,receipt,assessment,storage,packet=None):
    task=state.get("tasks",{}).get(str(receipt["issue"]),{})
    if not task:
        lead=state.get("actions",{}).get(state.get("issueTeams",{}).get(str(receipt["issue"])))
        if lead and lead.get("reviewVerdict")==receipt:
            results={row["result"] for row in assessment["criteria"]}
            if "failed" in results:
                lead["criterionRejection"]=receipt["action"]
            elif "unverified" in results:
                lead["qaRecheck"]=receipt["action"]
        return
    published=task.get("publication") or {}
    if (task.get("stage")=="complete" and not task.get("active") and published.get("pr")==receipt["pr"]
            and published.get("head")!=receipt["head"] and not task.get("gateDecision")):
        if any(row.get("issue")==receipt["issue"] and row.get("head")==receipt["head"] and row.get("stage")!="delivery-review"
               for row in state.get("actions",{}).values()):
            # A late verdict on a head an earlier turn of this Task delivered: the published head has its own review.
            return
        # The review judged the pull request's head as it is now, and that is not the head the process published
        # nor one any turn of this Task delivered: another writer moved the branch. No stage of the Task owns that
        # head and its finding is nobody's to correct, so it is decided: the Task does not stay finished under a
        # Not Ready nobody acts on.
        digest=save_bytes(storage,canonical(dict(gate="delivery-review",receipt=receipt,assessment=assessment,
                                                 published=published.get("head"))))
        task.update(stage="adjudicate-delivery-gate",gateDecision=dict(
            gate="delivery-review",head=receipt["head"],receipt=receipt["action"],digest=digest,exhausted=[],
            reason=f"the delivery review said Not Ready on head {str(receipt['head'])[:12]} of PR #{receipt['pr']}, which "
                   f"is not the head {str(published.get('head'))[:12]} the process published: the branch was moved by "
                   "another writer"))
        return
    if (task.get("stage")!="complete" or task.get("active") or
            (published.get("pr"),published.get("head"))!=(receipt["pr"],receipt["head"]) or
            state["actions"].get(task.get("artifact"),{}).get("head")!=receipt["head"]):
        return
    failed=[row for row in assessment["criteria"] if row["result"]=="failed"]
    unverified=any(row["result"]=="unverified" for row in assessment["criteria"])
    gates=[] if failed or unverified else failed_gate_rows(packet)
    operation=None if failed or unverified else plan_operation(assessment.get("findings"),gates)
    if operation:
        gates=[]
    if gates and (task.get("gateCorrection") or {}).get("head")==receipt["head"]:
        # This finding is already with a developer: a second brief on it would be a second turn for nothing.
        return
    if failed or unverified or gates:
        stages=["development","conformance","qa","completion"] if failed or gates else ["qa","completion"]
        if (failed or gates) and task.get("securityReview"):
            stages.append("security")
        stages.append("delivery-review")
        from .dispatch import exhausted_stages
        closed=exhausted_stages(state,task,receipt["issue"],stages)
        if closed:
            digest=save_bytes(storage,canonical(dict(gate="delivery-review",receipt=receipt,assessment=assessment)))
            task.update(stage="adjudicate-delivery-gate",gateDecision=dict(gate="delivery-review",head=receipt["head"],
                        receipt=receipt["action"],digest=digest,reason="stage limit",exhausted=closed))
            return
    if operation:
        route_plan_operation(task,receipt,operation,storage,packet)
        return
    if not failed and not unverified and not gates and route_risk_finding(state,task,receipt,assessment,storage,packet):
        return
    if failed or gates:
        brief=dict(gate="delivery-review",issue=receipt["issue"],pr=receipt["pr"],head=receipt["head"],
                   receipt=receipt["action"],assessment=receipt["assessment"],criteria=failed)
        if gates:
            brief.update(gateRows=gates,findings=assessment.get("findings",[]))
        digest=save_bytes(storage,canonical(brief))
        task.update(stage="development",correction=digest,gateCorrection=dict(head=receipt["head"],digest=digest))
    elif unverified:
        task.update(stage="qa",rechecks=dict(task.get("rechecks",{}),qa=receipt["action"],completion=receipt["action"]))
    else:
        # Every criterion passed: the finding is a delivery gate, and the completion check measures the gates again.
        task.update(stage="verify-task-completion",gateRechecked=receipt["action"])


def verdict_name(binding,approved):
    project = binding["project"]
    reviewer = project["codex"]["reviewer"]
    statuses = [s["name"] for s in project["tracker"]["statuses"] if reviewer in s["setBy"]]
    negative = project["review"]["queue"]["notReadyStatus"]
    if not statuses or negative not in statuses[1:] or statuses[0] != project["train"]["readyStatus"]:
        raise Refused("project status ownership does not identify both reviewer verdicts")
    return statuses[0] if approved else negative


def write_verdict(binding,action,answer,verdict,approved):
    command = Path(__file__).resolve().parents[1]/"adapters/codex/scripts/set-verdict"
    with review_checkout(binding) as source, tempfile.TemporaryDirectory(prefix="delivery-verdict-") as tmp:
        if verdict_name(source,approved) != verdict:
            raise Refused("default-branch reviewer status ownership changed")
        args = [*argv_for(command),str(action["issue"]),verdict,"--head",action["head"],"--expected-pr",str(action["pr"]),"--json"]
        if not approved:
            comment = Path(tmp)/"findings.md"
            comment.write_text("\n".join(answer["findings"]+[""]+answer["checks"])+"\n")
            args.extend(["--comment-file",comment])
        result = subprocess.run(args,cwd=source["root"],env=dict(os.environ,PROCESS_PROJECT_ROOT=source["root"],
                                TMPDIR=tmp),capture_output=True,text=True,stdin=subprocess.DEVNULL,timeout=300)
    if result.returncode:
        raise Refused(f"review verdict was not confirmed (exit {result.returncode})")
    record = json.loads(result.stdout)
    if ((record["issue"],record["verdict"],record["head"])!=(action["issue"],verdict,action["head"])
            or record["pr"]!=[dict(number=action["pr"],head=action["head"])]
            or not ((record["result"]=="done" and record.get("read_back")==verdict) or
                    (record["result"]=="already set" and record.get("status_before")==verdict))):
        raise Refused("tracker readback does not match the signed review")
    return dict(status=verdict,head=action["head"],pr=action["pr"],issue=action["issue"])


def publish(cfg,store,enabled,slot,row,action_id,*,measure=review_packet,write=write_verdict):
    lock_path = Path(cfg["witness"]).with_suffix(".verdict-lock")
    with lock_path.open("a+b") as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return publish_locked(cfg,store,enabled,slot,row,action_id,measure,write)


def publish_locked(cfg,store,enabled,slot,row,action_id,measure,write):
    _,state = store.read()
    epoch = state["epoch"]
    if not enabled() or state["owner"]["machine"] != cfg["machine"]:
        return False
    job = state["jobs"][slot]
    key = str(row["issue"])
    prepared = job["preparations"][key]
    if key in job.get("verdicts",{}):
        return False
    action = state["actions"][action_id]
    if (action["epoch"]>epoch or action["stage"]!="delivery-review" or action["status"]!="settled"
            or prepared["next"]!="review-evidence" or (prepared["pr"],prepared["head"])!=(row["pr"],row["head"])
            or (action["issue"],action["pr"],action["head"]) != (row["issue"],row["pr"],row["head"])):
        raise Refused("only a settled review of this candidate can publish")
    storage = Path(cfg["witness"]).with_suffix(".review-evidence")
    prior = json.loads(read_plan(storage,action["evidence"]))
    answer = json.loads(read_plan(storage,action["assessment"]))
    approved = action["disposition"] == "approved"
    if not approved and action["disposition"] not in {"exhausted","revision-required"}:
        raise Refused("review does not authorize a tracker verdict")
    disposition = "approved" if approved else "revision-required"
    verify_assessment(prior,action,answer,disposition)
    binding = project_binding(cfg["worktree"])
    if binding["slug"]!=cfg["project"]:
        raise Refused("review publisher belongs to another project")
    from .narrow_correction import measuring
    current = exempt_recorded(measuring(state,action["issue"],action["head"],measure)(binding,action["issue"],action["pr"],action["head"],prior["previousHead"]),
                              state,action["issue"],action["head"],cfg)
    if current["ownerReviewDependencies"] or current["trunk"].get("exit")==4:
        return False
    if review_inputs(prior) != review_inputs(current):
        raise ReviewEvidenceChanged("delivery evidence changed since the signed verdict")
    verify_assessment(current,action,answer,disposition)
    verdict = verdict_name(binding,approved)
    _,live = store.read()
    check_epoch(live,epoch)
    if not enabled() or live["owner"]["machine"]!=cfg["machine"] or live["actions"][action_id]!=action:
        return False
    receipt = write(binding,action,answer,verdict,approved)
    receipt = dict(receipt,action=action_id,assessment=action["assessment"])
    for _ in range(8):
        revision,state = store.read()
        check_epoch(state,epoch)
        job = state["jobs"][slot]
        if state["owner"]["machine"]!=cfg["machine"] or job["preparations"][key]!=prepared:
            raise Refused("review ownership or source changed after tracker readback")
        verdicts = job.setdefault("verdicts",{})
        if key in verdicts:
            if verdicts[key]!=receipt:
                raise Refused("conflicting review verdict receipt")
            return True
        verdicts[key] = receipt
        from .issue_team import record_team_verdict
        record_team_verdict(state,action["issue"],receipt,approved=approved)
        if not approved:
            route_rejected_delivery(state,receipt,answer,Path(cfg["witness"]).with_suffix(".pr-evidence"),prior)
        state.get("deliveryReviewStops",{}).pop(key,None)
        finish_review_inventory(job)
        try:
            store.append(revision,state)
            return True
        except Conflict:
            continue
    raise Conflict("review verdict readback needs journal reconciliation")
