"""Route a compatibility plan or conformance request to its registered isolated stage actor."""
import hashlib
import json
from pathlib import Path
import runpy

from .authority import canonical
from .dispatch import Refused
from .effects import send_reserved
from .harness import launch_argv
from .native_review_permits import consume, identity
from .plan_history import progress
from .plans import read_plan, save_bytes
from .tracker import query
from .train_source import git


def verify_verdict(packet,action,report,outcome):
    if (not isinstance(report,dict) or set(report)!={"subject","evidence","text"}
            or packet["subject"] != action["subject"] or report["subject"] != action["subject"]
            or report["evidence"] != action["evidence"] or not isinstance(report["text"],str)):
        raise Refused("native verdict must identify the assigned material and review receipt")
    lines = [line.rstrip() for line in report["text"].removeprefix("\ufeff").splitlines() if line.strip()]
    outcomes = ({"CONFORMANCE: CONFORMS":"approved","CONFORMANCE: DEVIATES":"revision-required"}
                if action["reviewStage"]=="conformance" else {"VERDICT: APPROVED":"approved","VERDICT: REJECTED":"revision-required"})
    if len(lines)<2 or outcome not in outcomes.values() or outcomes.get(lines[0])!=outcome:
        raise Refused("native verdict needs the matching decision and its evidence")


def measured_packet(cfg,state,request,*,read=query):
    native = runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/plan_review.py"))
    try:
        return _measure(cfg,state,request,read,native)
    except native["Refused"] as error:
        raise Refused(str(error)) from None


def _measure(cfg,state,request,read,native):
    subject = request["subject"]
    identity(subject)
    root = Path(request["root"]).resolve(strict=True)
    registered = cfg["worktree"]
    def common(repo):
        return Path(git(repo,"rev-parse","--path-format=absolute","--git-common-dir")).resolve(strict=True)
    if common(root)!=common(registered) or git(root,"rev-parse","HEAD^{commit}")!=subject["head"]:
        raise Refused("native review requires its registered checkout and commit")
    issue = subject["issue"]
    data = read(["issue","view",str(issue),"--repo",cfg["project"],"--json","number,title,body"])
    if data.get("number")!=issue:
        raise Refused("native review issue readback differs from its assignment")
    criteria = native["parse_criteria"](issue,data["body"])
    plan = request["plan"]
    if not isinstance(plan,str) or not plan.strip():
        raise Refused("native review requires the written plan")
    branch = native["issue_slug"](issue,data["title"],data["body"])
    path = Path(native["record_path"](str(root),issue,data["title"],data["body"]))
    if path.resolve()!=path or not path.is_relative_to(root):
        raise Refused("native plan record escaped the registered checkout")
    record = native["load_valid_record"](str(path),issue,branch)
    stage = "conformance" if subject["operation"]=="conform" else "plan"
    native["check_plan"](issue,plan,data["body"],record)
    used = native["review_count"](record,subject["operation"])
    if stage=="plan":
        if (record or {}).get("approved"):
            raise Refused("existing plan approval requires the recorded successor procedure")
        latest,_,last=native["latest_review"](record)
        if subject["operation"]=="revise":
            native["refuse_unless_rejected"](last)
            native["refuse_unchanged"](latest,plan)
        else:
            native["refuse_decided"](latest,last,plan)
        version = len((record or {}).get("versions",[]))
        material = plan
        from .review_contents import PLAN_CHECK,plan_applies
        prompt = native["build_prompt"](issue,criteria,plan,"\n"+PLAN_CHECK+"\n" if plan_applies(state,issue) else "")
        stopped = native["exhausted"](record)
    else:
        approval = (record or {}).get("approved") or {}
        version = approval.get("version")
        if not version or record["versions"][version-1]["text"] != plan:
            raise Refused("native conformance needs the current approved plan")
        task = state.get("tasks",{}).get(str(issue),{})
        digest = approval["sha256"]
        if task.get("approvedPlan"):
            authorized = task["approvedPlan"] == digest
        else:
            history = progress(state,issue)
            last = history["latest"] or {}
            authorized = (history["completeHistory"] and last.get("result") == "approved"
                          and last.get("candidate") == digest and task.get("candidatePlan",digest) == digest)
        if not authorized or ("criteria" in task and task["criteria"] != [text for _,text in criteria]):
            raise Refused("native conformance requires the current authenticated plan approval")
        native["require_branch"](str(root),record)
        native["require_current_approval"](str(root),issue,record,data["body"],
                                           recovery=state.get("planHistoryDecisions",{}))
        native["require_findings"](issue,record)
        diff = native["task_diff"](str(root),native["record_relative"](str(root),str(path)))
        native["require_scope"](record,diff,str(root))
        material = diff.text()
        prompt = native["CONFORM_PROMPT"] % dict(version=version,plan=plan,
            criteria="\n".join("%d. %s" % pair for pair in criteria),diff=material)
        from .review_contents import push_brief
        prompt += push_brief(cfg,state,task)
        stopped = native["conformance_stopped"](record,version)
    if subject["version"]!=version or hashlib.sha256(material.encode()).hexdigest()!=subject["candidate"]:
        raise Refused("candidate changed before isolated native review")
    ruled = native["check_recorded_disposition"](str(root),issue)
    if stage=="conformance" and ruled and ruled!=version:
        raise Refused("native conformance disposition belongs to another version")
    from .native_review_permits import stopped_native
    task_stop=(state.get("tasks",{}).get(str(issue),{}).get("reviewStop") or {}).get("stage")==stage
    stopped=stopped or task_stop or stopped_native(state,f"{issue}/{stage}")
    return dict(subject=subject,prompt=prompt),used,"launch" if stopped or ruled else "ordinary"


def review(cfg,store,request,enabled,capacity,*,measure=measured_packet,clock=None,adopted=None,source=None):
    from time import time
    from .reviewer_launch import send_reviewer
    clock = clock or time
    _,state = store.read()
    if not enabled() or (state.get("owner") or {}).get("machine")!=cfg["machine"] or state["project"]!=cfg["project"]:
        raise Refused("native reviewer requires the owning enabled broker")
    packet,used,phase = measure(cfg,state,request)
    subject = packet["subject"]
    stage = "conformance" if subject["operation"]=="conform" else "plan"
    def authority(current):
        issue = subject["issue"]
        task = current.get("tasks", {}).get(str(issue), {})
        recovery = {key:value for key,value in current.get("planHistoryDecisions", {}).items()
                    if value.get("issue") == issue}
        return (current["epoch"], task.get("criteria"), task.get("candidatePlan"), task.get("approvedPlan"),
                progress(current, issue), recovery,
                current.get("migrationInventory",{}).get(str(issue)) if adopted else None)
    measured_authority = authority(state)
    def verify_assignment(current):
        if authority(current) != measured_authority:
            raise Refused("review authorization changed during measurement; refresh the assignment")
    spec = cfg["targets"][stage]
    folder = Path(cfg["witness"]).with_suffix(".native-reviews")
    data = canonical(packet)
    evidence = save_bytes(folder,data)
    worker = dict(evidence=evidence,harness=spec["harness"],model=spec.get("model"))
    brief = """Read /run/process-grant/packet.json and assignment-evidence.json. Run
/run/process-grant/process-worker ack. Follow the packet's scoped review instructions. Write a JSON
object with subject copied from packet.json, evidence from assignment-evidence.json, and text
containing your exact verdict line and reasons. Run /run/process-grant/process-worker settle
approved /tmp/review.json for approval or revision-required /tmp/review.json for a rejection."""
    command = launch_argv(spec["harness"],spec["role"],brief,spec.get("model"))
    admitted = consume(store,cfg["machine"],cfg["project"],subject,phase,clock,enabled,used,
                       worker=worker,capacity=capacity,verify_assignment=verify_assignment,adopted=adopted)
    def send(action):
        return send_reviewer(cfg,store,enabled,source or dict(root=cfg["worktree"]),subject["head"],spec,command,
                             {"packet.json":data,"assignment-evidence.json":canonical({"evidence":evidence})},
                             action,writable=False)
    action = send_reserved(store,admitted["action"],state["epoch"],send)
    return result(cfg,store,action["id"],subject,enabled=enabled)


def adopted_identity(pull):
    gate=pull["planGate"]
    return dict(pr=pull["pr"],base=pull["delivery"]["base"],head=pull["head"],
                version=gate["version"],plan=gate["plan"],candidate=gate["diff"])


def apply_adopted_verdict(state,issue,pull):
    key=state.get("nativeReviewWorkers",{}).get(f"{issue}/conformance")
    action=state.get("actions",{}).get(key,{})
    gate=pull.get("planGate") or {}
    if (key and action.get("issue")==issue and 0 < action.get("epoch",0) <= state["epoch"]
            and action.get("stage")=="native-review" and action.get("reviewStage")=="conformance"
            and action.get("architectRequest",{}).get("lead") and action.get("assessment")
            and action.get("status")=="settled" and action.get("disposition")=="approved"
            and gate.get("approved") and gate.get("scope") and gate.get("conforms") is False
            and action.get("adoptedConformance")==adopted_identity(pull)):
        gate.update(conforms=True,receipt=key)


def delegate_adopted(channel,state,issue):
    from .config import project_binding
    from .effects import team_request
    from .migration import existing_plan_gate,inspect_plan_records,linked_pull_inventory
    from .pull_review import task_evidence
    from .task_source import materialize_source
    from .issue_team import team_status
    cfg=channel.cfg
    lead=(team_request.get() or {}).get("lead")
    if not lead or state.get("issueTeams",{}).get(str(issue))!=lead:
        raise Refused("existing PR conformance requires its assigned architect")
    binding=project_binding(cfg["worktree"])
    pulls=[p for p in linked_pull_inventory(binding,issue)["pulls"] if p["state"]=="OPEN"]
    prior=state["migrationInventory"][str(issue)]
    if (len(pulls)!=1 or (pulls[0]["pr"],pulls[0]["head"])!=(prior["pr"],prior["head"])
            or team_status(channel,state,issue)["stage"]!="conformance"):
        raise Refused("existing PR conformance assignment changed")
    pull=pulls[0]
    pull["delivery"]=task_evidence(binding,issue,pull["pr"],pull["head"])
    pull["planRecords"]=inspect_plan_records(binding,pull,issue)
    gate=existing_plan_gate(binding,issue,pull,review=True)
    if not (gate.get("approved") and gate.get("scope") and not gate.get("conforms") and gate.get("prompt")):
        raise Refused("existing PR needs a measured approved plan and scoped diff")
    pinned=adopted_identity(dict(pull,planGate=gate))
    if any(prior["planGate"].get(k)!=gate[k] for k in ("plan","version","diff")):
        raise Refused("registered plan or candidate changed before conformance")
    subject=dict(operation="conform",issue=issue,head=pull["head"],version=gate["version"],candidate=gate["diff"])
    packet=dict(subject=subject,prompt=gate["prompt"],publication=pinned)
    source=materialize_source(cfg,dict(ref=f'refs/pull/{pull["pr"]}/head',revision=pull["head"]))
    def measure(cfg,current,request):
        if current["epoch"]!=state["epoch"] or current["migrationInventory"][str(issue)]!=prior:
            raise Refused("existing PR changed while preparing conformance")
        return packet,gate["turns"],"launch" if gate["stopped"] else "ordinary"
    return review(cfg,channel.store,{},channel.enabled,channel.broker.capacity,measure=measure,
                  adopted=pinned,source=dict(root=source["repository"]))


def result(cfg,store,receipt,subject,*,enabled=None):
    from .worker_receipts import receive
    _,state = store.read()
    action = state["actions"].get(receipt,{})
    if (state["project"]!=cfg["project"] or (state.get("owner") or {}).get("machine")!=cfg["machine"]
            or action.get("stage")!="native-review" or action["subject"]!=subject):
        raise Refused("unknown native review receipt")
    if action["status"] in {"launched","acknowledged"}:
        action = receive(cfg,store,receipt,enabled=enabled)
    result = dict(receipt=receipt,subject=subject,actor=action["assignedAgent"],state=action["status"])
    if action["status"]=="settled" and action.get("assessment"):
        report = json.loads(read_plan(Path(cfg["witness"]).with_suffix(".native-reviews"),action["assessment"]))
        result["text"] = report["text"]
    return result
