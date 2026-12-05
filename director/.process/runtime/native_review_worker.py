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
    lines = report["text"].strip().splitlines()
    outcomes = ({"CONFORMANCE: CONFORMS":"approved","CONFORMANCE: DEVIATES":"revision-required"}
                if action["reviewStage"]=="conformance" else {"VERDICT: APPROVED":"approved","VERDICT: REJECTED":"revision-required"})
    if (not lines or outcomes.get(lines[0].rstrip())!=outcome or outcome not in outcomes.values()
            or not any(line.strip() for line in lines[1:])):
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
        prompt = native["build_prompt"](issue,criteria,plan)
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


def review(cfg,store,request,enabled,capacity,*,measure=measured_packet,clock=None):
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
                progress(current, issue), recovery)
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
                       worker=worker,capacity=capacity,verify_assignment=verify_assignment)
    def send(action):
        return send_reviewer(cfg,store,enabled,dict(root=cfg["worktree"]),subject["head"],spec,command,
                             {"packet.json":data,"assignment-evidence.json":canonical({"evidence":evidence})},
                             action,writable=False)
    action = send_reserved(store,admitted["action"],state["epoch"],send)
    return result(cfg,store,action["id"],subject)


def result(cfg,store,receipt,subject):
    from .worker_receipts import receive
    _,state = store.read()
    action = state["actions"].get(receipt,{})
    if (state["project"]!=cfg["project"] or (state.get("owner") or {}).get("machine")!=cfg["machine"]
            or action.get("stage")!="native-review" or action["subject"]!=subject):
        raise Refused("unknown native review receipt")
    if action["status"] in {"launched","acknowledged"}:
        action = receive(cfg,store,receipt)
    result = dict(receipt=receipt,subject=subject,actor=action["assignedAgent"],state=action["status"])
    if action["status"]=="settled" and action.get("assessment"):
        report = json.loads(read_plan(Path(cfg["witness"]).with_suffix(".native-reviews"),action["assessment"]))
        result["text"] = report["text"]
    return result
