"""Broker-owned action grants and readback from a worker's private outbox."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import time
import tempfile

from .authority import Authority
from .artifacts import import_head
from .admission import resource_scope
from .broker import Broker
from .dispatch import Refused
from .inference import release
from .skills import herdr_guidance
from .plans import read_plan, extract_scope,review_contract,save_plan
from .probe_evidence import probe_contracts,verify_probes,verify_proof
from .reviews import retain_finding,review_steps,revision_evidence,verify_plan_resolutions
from .delivery_review import receive_assessment,assessment_bytes
from .plans import save_bytes
from .train_provenance import verify_provenance_assessment
from .principal_review import verify_principal
from .task_security import verify_security
from .task_source import materialize_source
from .incidental import retain_worker_report
from .update import export_worker_payload


def action_area(cfg, action):
    if not isinstance(action,str) or not re.fullmatch("[a-f0-9]{64}",action):
        raise Refused("invalid worker action")
    project = hashlib.sha256(cfg["project"].encode()).hexdigest()
    return Path(cfg["checkoutRoot"])/(project+"-"+action)


def publish_grant_reply(path,result):
    with tempfile.NamedTemporaryFile("w",dir=path.parent,delete=False) as out:
        json.dump(result,out)
        out.flush()
        os.fchmod(out.fileno(),0o444)
    os.replace(out.name,path)


def source_for(cfg, state, issue):
    artifact = state["tasks"][str(issue)].get("artifact")
    if not artifact:
        source = (state["tasks"][str(issue)].get("launchAdmission") or {}).get("source")
        if source:
            return materialize_source(cfg,source)
        return cfg["taskSources"][str(issue)]
    action = state["actions"][artifact]
    head = action["head"]
    if action["issue"] != issue or action["stage"] != "development" or action["disposition"] != "approved":
        raise Refused("developer artifact does not belong to this task")
    return dict(repository=str(action_area(cfg,artifact)/("verified-"+head+".git")), revision=head,
                verifiedHistory=True)


def load_review(cfg, action):
    digest = action["finding"]
    if not re.fullmatch("[a-f0-9]{64}",digest):
        raise Refused("invalid recorded review finding")
    raw = (action_area(cfg,action["id"])/("finding-"+digest)).read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise Refused("stored finding differs from the signed review")
    return json.loads(raw)


def issue_grant(cfg, action, argv, *, base=None, plan=None, criteria=(), correction=None,qa=None,prior_handoff=None,
                review_history=None,proof_evidence=None,cases=None,qa_commands=(),lane=None):
    area = action_area(cfg,action["id"])
    grant, out = area/"grant", area/"outbox"
    grant.mkdir(mode=0o755)
    out.mkdir()
    out.chmod(0o777)
    key = grant/"key"
    subprocess.run(["ssh-keygen","-q","-t","ed25519","-N","","-f",str(key)],check=True,timeout=15)
    allowed = area/"allowed"
    allowed.write_text("worker-"+action["id"]+" "+key.with_suffix(".pub").read_text())
    key.chmod(0o444)  # Readable by the isolated UID, under an owner-private host parent.
    assignment = {"schema":1,"project":cfg["project"],"epoch":action["epoch"],"issue":action["issue"],
                  "stage":action["stage"],"cause":action["id"]}
    if action["stage"] == "development":
        if lane is not None:
            if lane not in {"Trivial","Standard","High"}:
                raise Refused("invalid Task risk lane")
            (grant/"commit-lane").write_text(lane)
            (grant/"commit-lane").chmod(0o444)
        (grant/"base").write_text(base+"\n")
        (grant/"base").chmod(0o444)
        (grant/"attribution-required").touch(mode=0o444)
    if action.get("existingPr"):
        assignment.update(pr=action["existingPr"],head=action["inputHead"])
    (grant/"assignment.json").write_text(json.dumps(assignment))
    if action["stage"]=="qa":
        (grant/"qa-commands.json").write_text(json.dumps(qa_commands))
        (grant/"qa-commands.json").chmod(0o444)
    if cases:
        (grant/"case-evidence.json").write_text(json.dumps(cases))
        (grant/"case-evidence.json").chmod(0o444)
    (grant/"assignment.json").chmod(0o444)
    if plan is not None:
        (grant/"plan.md").write_bytes(plan)
        (grant/"plan.md").chmod(0o444)
        if action["stage"] in {"plan","conformance","qa"}:
            steps=grant/"review-steps.json"
            steps.write_text(json.dumps(review_steps(plan.decode(),criteria)))
            steps.chmod(0o444)
        if action["stage"]=="plan" and criteria:
            from .plans import review_index
            index=grant/"review-input.json"
            index.write_text(json.dumps(review_index(plan.decode(),criteria)))
            index.chmod(0o444)
    if criteria:
        (grant/"criteria.json").write_text(json.dumps(criteria))
        (grant/"criteria.json").chmod(0o444)
    if correction is not None:
        (grant/"correction.json").write_text(json.dumps(correction))
        (grant/"correction.json").chmod(0o444)
    if action.get("proofAssignment"):
        (grant/"proof-assignment.json").write_text(json.dumps(action["proofAssignment"]))
        (grant/"proof-assignment.json").chmod(0o444)
    if proof_evidence is not None:
        (grant/"proof-evidence.json").write_bytes(proof_evidence)
        (grant/"proof-evidence.json").chmod(0o444)
    if review_history:
        (grant/"review-history.json").write_text(json.dumps(review_history))
        (grant/"review-history.json").chmod(0o444)
        if action["stage"]=="plan" and plan is not None:
            changes=grant/"review-changes.json"
            changes.write_text(json.dumps(revision_evidence(review_history,plan.decode(),criteria)))
            changes.chmod(0o444)
    if qa is not None:
        (grant/"qa.json").write_bytes(qa)
        (grant/"qa.json").chmod(0o444)
    if prior_handoff is not None:
        (grant/"prior-pr.json").write_bytes(prior_handoff)
        (grant/"prior-pr.json").chmod(0o444)
    shutil.copy2(Path(__file__).resolve().parents[1]/"bin/process-worker",grant/"process-worker")
    if action["stage"] == "backlog-filing":
        import runpy
        rules = runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/criteria.py"))
        grammar = dict(heading=rules["HEADING"].pattern, nextHeading=rules["ANY_HEADING"].pattern,
                       criterion=rules["CRITERION"].pattern, conjunction=rules["DEBT_CONJUNCTION"],
                       outcomeStart=rules["OUTCOME_START"])
        (grant/"filing-format.json").write_text(json.dumps(grammar))
        (grant/"filing-format.json").chmod(0o444)
    if action["stage"] == "refinement":
        from .plans import SCOPE_ITEM
        (grant/"scope-format.json").write_text(json.dumps(SCOPE_ITEM))
        (grant/"scope-format.json").chmod(0o444)
    assigned_stage = action.get("reviewStage",action["stage"]) if action["stage"]=="native-review" else action["stage"]
    if assigned_stage=="coaching-qa":
        assigned_stage="qa"
    if assigned_stage=="coaching-metadata":
        assigned_stage="completion"
    if assigned_stage=="issue-team":
        assigned_stage="refinement"
    herdr_guidance(grant/"guidance","worker",assigned_stage)
    from .instruction_sources import write_grant
    write_grant(cfg,grant/"guidance",assigned_stage)
    grant.chmod(0o755)
    pos = argv.index(cfg["workerImage"])
    spec = cfg.get("targets",{}).get(assigned_stage,{})
    role = ["--env=PROCESS_ROLE="+spec["role"]] if spec.get("role") else []
    command = argv[pos+1:pos+2]
    if command and command[0] in {"claude","codex","copilot"}:
        shutil.copy2(Path(__file__).resolve().parents[1]/"scripts/coaching-events.js", grant/"coaching-events.js")
        (grant/"coaching-source.json").write_text(json.dumps({"harness":command[0], "role":spec.get("role")}))
        role.append("--env=PROCESS_COACHING_HOME=/tmp")
    public_kit = export_worker_payload(Path(__file__).resolve().parents[1], area/"worker-kit")
    return [*argv[:pos],"--label","process.worker="+action["id"],"--label","process.worker.project="+cfg["project"],
            "--mount",f"type=bind,source={public_kit},target=/run/process-kit,readonly",
            "--mount",f"type=bind,source={grant},target=/run/process-grant,readonly",
            "--mount",f"type=bind,source={out},target=/run/process-outbox",
            "--env=HC_TERMINAL_ID",*role,*argv[pos:]]


def release_worker_grant(area, project, action_id):
    release(area, project, action_id)
    (area/"grant/key").unlink(missing_ok=True)


@contextmanager
def granted_launch(area, project, action_id):
    from .effects import NotDelivered
    try:
        yield
    except NotDelivered:
        release_worker_grant(area,project,action_id)
        raise


def receive(cfg, store, action_id, *, enabled=None):
    area = action_area(cfg,action_id)
    _, state = store.read()
    action = state["actions"].get(action_id) if state else None
    if not action or (state.get("owner") or {}).get("machine") != cfg["machine"]:
        raise Refused("unknown worker or inactive broker")
    trust = Authority(area/"allowed")
    def verify(state, action, head,attribution=None):
        if (area/"grant/attribution-required").exists() and attribution is None:
            raise Refused("developer handoff requires the commit note inventory")
        if action.get("repairPr"):
            if head == action["inputHead"]:
                raise Refused("repair settlement needs a corrected commit")
            source = materialize_source(cfg, dict(ref=f"refs/pull/{action['repairPr']}/head", revision=action["inputHead"]))
            scope = action["approvedRepairFiles"] if "approvedRepairFiles" in action else action["trainRejection"]["drop"]["files"]
        else:
            text = read_plan(Path(cfg["witness"]).with_suffix(".plans"),action["plan"]).decode()
            scope = extract_scope(text,state["tasks"][str(action["issue"])]["criteria"])
            source = source_for(cfg, state, action["issue"])
        from .instruction_sources import protected_files
        import_head(area, source, head, scope=scope,attribution=attribution,
                    protected=protected_files(cfg))
    def finding(state, action, digest):
        text = read_plan(Path(cfg["witness"]).with_suffix(".plans"),action["plan"]).decode()
        prior={}
        if "priorPlanReviews" in action:
            inherited=set(action.get("inheritedPlanReferences",[]))
            sources=set(action["priorPlanReviews"])|{ref.rsplit("/",1)[0] for ref in inherited}
            for key in sources:
                report=load_review(cfg,state["actions"][key])
                for number,row in enumerate(report.get("findings",[report]),1):
                    ref=f"{key}/{number}"
                    if key in action["priorPlanReviews"] or ref in inherited:
                        prior[ref]=row
        retain_finding(area,digest,state["tasks"][str(action["issue"])]["criteria"],text,stage=action["stage"],prior_findings=prior)
    def assessment(action,digest,outcome):
        if action["stage"]=="development" and action.get("proofAssignment"):
            raw=assessment_bytes(area,digest)
            verify_proof(action["proofAssignment"],json.loads(raw),action["inputHead"],action["head"],
                         area/("verified-"+action["head"]+".git"))
            return save_bytes(Path(cfg["witness"]).with_suffix(".review-evidence"),raw)
        if action["stage"]=="iteration-conflict-review":
            from .iteration_conflicts import verified_conflicts
            return receive_assessment(area,Path(cfg["witness"]).with_suffix(".requirement-evidence"),action,digest,outcome,
                                      validate=verified_conflicts)
        if action["stage"]=="prior-work-review":
            from .prior_work import compare_task
            def prior(packet,assigned,report,disposition):
                if (disposition!="approved" or assigned["inputHead"]!=packet["revision"]
                        or assigned["contextDigest"]!=packet["digest"] or assigned["issue"]!=packet["task"]):
                    raise Refused("prior-work assessment differs from the reserved Task or revision")
                compare_task(area/"checkout",packet,report)
            return receive_assessment(area,Path(cfg["witness"]).with_suffix(".prior-work-evidence"),action,digest,outcome,
                                      validate=prior)
        if action["stage"]=="requirement-review":
            if action.get("planningSubject")=="feature":
                from .feature_review import verify_feature
                return receive_assessment(area,Path(cfg["witness"]).with_suffix(".requirement-evidence"),action,digest,outcome,
                                          validate=verify_feature)
            from .requirement_review import evaluate,verify_source
            def validate(packet,assigned,report,disposition):
                if (disposition!="approved" or packet["context"]["requirement"]["number"]!=assigned["issue"]
                        or packet["head"]!=assigned["inputHead"] or packet["context"]["digest"]!=assigned["contextDigest"]):
                    raise Refused("Requirement review differs from its measured source or assignment")
                evaluate(packet["context"],report,lambda ref:verify_source(area/"checkout",packet["head"],ref),
                         split_sources=packet.get("splitSources",[]))
            return receive_assessment(area,Path(cfg["witness"]).with_suffix(".requirement-evidence"),action,digest,outcome,
                                      validate=validate)
        if action["stage"]=="question-sweep":
            from .question_sweep import verify_answer
            return receive_assessment(area,Path(cfg["witness"]).with_suffix(".question-evidence"),action,digest,outcome,
                                      validate=verify_answer)
        if action["stage"]=="coaching":
            from .coaching import verify_report
            return receive_assessment(area,Path(cfg["witness"]).with_suffix(".coaching-evidence"),action,digest,outcome,
                                      validate=lambda packet,assigned,report,result:verify_report(
                                          packet,assigned,report,result,repository=area/"checkout"))
        if action["stage"]=="coaching-qa":
            from .coaching import verify_coaching_qa
            return receive_assessment(area,Path(cfg["witness"]).with_suffix(".coaching-evidence"),action,digest,outcome,
                                      validate=lambda packet,assigned,report,result:verify_coaching_qa(
                                          packet,assigned,report,result,repository=area/"checkout"))
        if action["stage"]=="coaching-metadata":
            from .coaching_metadata import verify_metadata
            return receive_assessment(area,Path(cfg["witness"]).with_suffix(".coaching-evidence"),action,digest,outcome,
                                      validate=verify_metadata)
        if action["stage"]=="native-review":
            from .native_review_worker import verify_verdict
            return receive_assessment(area,Path(cfg["witness"]).with_suffix(".native-reviews"),action,digest,outcome,
                                      validate=verify_verdict)
        if action["stage"]=="backlog-filing":
            from .debt_filing import verify_filing
            return receive_assessment(area,Path(cfg["witness"]).with_suffix(".incidental-evidence"),action,digest,outcome,
                                      validate=verify_filing)
        if action["stage"]=="plan":
            raw=assessment_bytes(area,digest)
            verify_plan_resolutions(action,json.loads(raw),lambda key:load_review(cfg,state["actions"][key]))
            return save_bytes(Path(cfg["witness"]).with_suffix(".review-evidence"),raw)
        if action["stage"]=="refinement":
            data=json.loads(assessment_bytes(area,digest))
            task=state["tasks"][str(action["issue"])]
            fields={"issue","previous","text"}
            if task.get("resourceAssessment"):
                fields.add("resources")
            if (not isinstance(data,dict) or set(data)!=fields or data["issue"]!=action["issue"]
                    or data["previous"]!=action["previousPlan"]):
                raise Refused("draft must identify the assigned Task and previous candidate")
            plans=Path(cfg["witness"]).with_suffix(".plans")
            contract=review_contract(data["text"],task.get("reviewContract"))
            sha,paths=save_plan(plans,data["text"],task["criteria"])
            prior=[state["actions"][key].get("plan") for key in state["stages"].get(f'{action["issue"]}/plan',[])]
            if sha in prior or sha==action["previousPlan"]:
                raise Refused("draft repeats a previously reviewed candidate")
            resources=resource_scope(dict(files=paths,**data["resources"])) if "resources" in data else None
            if task.get("scopeDecision"):
                approved=task["scopeDecisions"][task["scopeDecision"]]["resources"]
                if paths!=approved["files"] or (resources is not None and resources!=approved):
                    raise Refused("successor resources differ from the recorded scope decision")
            result=dict(plan=sha,resources=resources)
            probes=probe_contracts(data["text"],task["criteria"],task.get("probeContracts",()))
            if probes or "probeContracts" in task:
                result["probeContracts"]=probes
            if contract is not None:
                result["reviewContract"]=contract
            return result
        if action["stage"]=="qa":
            raw = assessment_bytes(area,digest)
            if action.get("existingPr"):
                from .reviewer_launch import verify_existing_qa
                followup=verify_existing_qa(action,json.loads(raw),outcome)
                if followup:
                    action["qaFollowup"]=followup
                return save_bytes(Path(cfg["witness"]).with_suffix(".qa-evidence"),raw)
            case_file=area/"grant/case-evidence.json"
            verify_qa_report(state,action,json.loads(raw),json.loads(case_file.read_bytes()) if case_file.exists() else None)
            return save_bytes(Path(cfg["witness"]).with_suffix(".qa-evidence"),raw)
        if action["stage"]=="completion":
            raw = assessment_bytes(area,digest)
            report = json.loads(raw)
            verify_pr_handoff(state,action,report)
            if action.get("metadataEvidence"):
                from .metadata_correction import verify_correction
                storage=Path(cfg["witness"]).with_suffix(".pr-evidence")
                original=json.loads(read_plan(storage,state["tasks"][str(action["issue"])]["publication"]["handoff"]))
                try:
                    verify_correction(storage,action,original,report)
                except Refused as error:
                    save_bytes(storage,raw)
                    return {"invalidMetadataSubmission":str(error)}
            qa = json.loads(read_plan(Path(cfg["witness"]).with_suffix(".qa-evidence"),report["qa"]))
            if qa["report"] not in report["body"]:
                raise Refused("PR handoff must retain the signed QA report")
            return save_bytes(Path(cfg["witness"]).with_suffix(".pr-evidence"),raw)
        if action["stage"]=="security":
            return receive_assessment(area,Path(cfg["witness"]).with_suffix(".pr-evidence"),action,digest,outcome,
                                      validate=verify_security)
        if action["stage"]=="principal-review":
            return receive_assessment(area,Path(cfg["witness"]).with_suffix(".matrix-evidence"),action,digest,outcome,
                                      validate=verify_principal)
        if action["stage"] in {"train-provenance","promotion-provenance"}:
            suffix = ".build-evidence" if action["stage"]=="train-provenance" else ".matrix-evidence"
            return receive_assessment(area,Path(cfg["witness"]).with_suffix(suffix),action,digest,outcome,
                                      validate=verify_provenance_assessment)
        receive_assessment(area,Path(cfg["witness"]).with_suffix(".review-evidence"),action,digest,outcome)
    def coaching(action,digest):
        from .coaching import verify_events
        raw = assessment_bytes(area,digest,limit=8*1024*1024)
        source = json.loads((area/"grant/coaching-source.json").read_bytes())
        verify_events(raw,source["harness"])
        save_bytes(Path(cfg["witness"]).with_suffix(".coaching-evidence"),raw)
        return source.get("role")
    broker = Broker(cfg["project"],store,trust,{},machine=cfg["machine"],verify_head=verify,verify_finding=finding,verify_coaching=coaching,
                    verify_assessment=assessment,review_deadline=cfg.get("acknowledgmentDeadlineSeconds") or 1800,premise_config=cfg)
    for op in ("ack","settle"):
        if action["status"] == "settled" or (op == "ack" and action["status"] == "acknowledged"):
            continue
        try:
            fd = os.open(area/"outbox"/(op+".json"),os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        except FileNotFoundError:
            break
        with os.fdopen(fd,"rb") as stream:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise Refused("worker receipt must be a regular file")
            raw = stream.read(131073)
        if len(raw)>131072:
            raise Refused("worker receipt too large")
        packet = json.loads(raw)
        request = packet["request"]
        if request["operation"] != op or request["cause"] != action_id:
            raise Refused("worker receipt is outside its grant")
        action = broker.apply(request,packet["signature"])
    if action["status"] == "settled":
        if action.get("repairPr") and action["disposition"]=="approved" and action.get("repairPublication")!="superseded":
            from .config import project_binding
            from .migration import linked_pull_inventory
            from .review_repair import publish_repair, RepairSuperseded
            from .train_source import git
            binding = project_binding(cfg["worktree"])
            def fence():
                _, current = store.read()
                if (enabled is None or not enabled() or current.get("owner") != state.get("owner") or current["epoch"]!=action["epoch"]
                        or current.get("retirement") or binding["slug"]!=cfg["project"]):
                    raise Refused("repair publication lost its project owner")
            repo = area / ("verified-"+action["head"]+".git")
            def push(ref, before, after):
                git(repo,"check-ref-format",ref)
                git(repo,"merge-base","--is-ancestor",before,after)
                fence()
                git(repo,"push","--force-with-lease="+ref+":"+before,"--",cfg["remote"],after+":"+ref)
            publication = "published"
            try:
                publish_repair(binding, action, linked_pull_inventory, push)
            except RepairSuperseded:
                fence()
                publication = "superseded"
            if publication == "published" and git(repo,"ls-remote","--refs",repo,"refs/notes/agent"):
                with tempfile.TemporaryDirectory() as tmp:
                    git(tmp,"init","--quiet","--template=")
                    git(tmp,"remote","add","origin",cfg["remote"])
                    git(tmp,"config","user.name","Process")
                    git(tmp,"config","user.email","process@localhost")
                    git(tmp,"fetch","--no-tags",repo,"refs/notes/agent:refs/notes/agent")
                    fence()
                    helper = Path(__file__).resolve().parents[1]/"scripts/agent-note"
                    shared = subprocess.run([helper,"push-notes","origin"],cwd=tmp,capture_output=True,timeout=110)
                    if shared.returncode or shared.stderr:
                        raise Refused("repair attribution needs confirmed publication")
            from .journal import Conflict
            for _ in range(8):
                tip, current = store.read()
                saved = current["actions"][action_id]
                if saved.get("repairPublication") in {"published","superseded"}:
                    break
                if (current["epoch"] != action["epoch"] or saved.get("head") != action["head"]
                        or current.get("owner")!=state.get("owner") or current.get("retirement")):
                    raise Refused("repair publication lost its confirmed revision")
                saved["repairPublication"] = publication
                prior=current.get("migrationInventory",{}).get(str(saved["issue"]),{})
                if (publication=="published" and
                        (prior.get("pr"),prior.get("head"))==(saved["repairPr"],saved["inputHead"])):
                    prior["head"]=saved["head"]
                    prior.pop("planGate",None)
                    prior.pop("delivery",None)
                try:
                    store.append(tip, current)
                    break
                except Conflict:
                    continue
            else:
                raise Conflict("repair publication awaits journal confirmation")
        if enabled and action.get("adoptedConformance") and action.get("disposition")=="approved":
            from .config import project_binding
            from .reviewer_launch import refresh_adopted_qa
            subject=action["adoptedConformance"]
            refresh_adopted_qa(cfg,store,project_binding(cfg["worktree"]),
                               dict(action,existingPr=subject["pr"],inputHead=subject["head"]),enabled)
        if action.get("existingPr") and action["disposition"] in {"approved","revision-required"}:
            from .reviewer_launch import publish_existing_qa,refresh_adopted_qa
            binding=publish_existing_qa(cfg,action)
            if binding:
                refresh_adopted_qa(cfg,store,binding,action,enabled)
        release_worker_grant(area, cfg["project"], action_id)
    return action


def verify_pr_handoff(state,action,report):
    task = state["tasks"][str(action["issue"])]
    qa = state["actions"][task["qaReceipt"]]
    if (not isinstance(report,dict) or set(report)!={"issue","head","qa","branch","title","body"}
            or (report["issue"],report["head"],report["qa"])!=(action["issue"],action["inputHead"],qa["assessment"])
            or qa["status"]!="settled" or qa["disposition"]!="approved" or qa["inputHead"]!=action["inputHead"]
            or not isinstance(report["branch"],str) or not report["branch"] or report["branch"].startswith(("-","refs/"))
            or not isinstance(report["title"],str) or not re.fullmatch(r"\[[^\[\]\r\n]+\] [^\r\n]+",report["title"])
            or not isinstance(report["body"],str) or not report["body"].strip()):
        raise Refused("architect PR handoff must identify the approved Task, QA evidence, branch, title and body")
    if subprocess.run(["git","check-ref-format","refs/heads/"+report["branch"]],capture_output=True,timeout=15).returncode:
        raise Refused("architect PR handoff has an invalid branch name")


def verify_qa_report(state,action,report,cases=None):
    task = state["tasks"][str(action["issue"])]
    head = state["actions"][task["artifact"]]["head"]
    fields={"issue","head","plan","criteria","report"}
    if task.get("probeContracts"):
        fields.add("probes")
    required={p["id"] for p in task.get("probeContracts",[]) if "caseCheck" in p}
    if required:
        fields.add("caseEvidence")
        if not isinstance(cases,dict) or set(cases)!=required or any(r["head"]!=head for r in cases.values()):
            raise Refused("current QA evidence requires broker observations at the assigned head")
    if (not isinstance(report,dict) or set(report)!=fields
            or (report["issue"],report["head"],report["plan"])!=(action["issue"],head,task["approvedPlan"])
            or (action["inputHead"],action["plan"])!=(head,report["plan"])
            or not isinstance(report["report"],str) or not report["report"].strip()):
        raise Refused("QA report must identify the verified developer head, plan and Task")
    criteria = report["criteria"]
    if (not isinstance(criteria,list) or len(criteria)!=len(task["criteria"]) or not criteria
            or any(not isinstance(row,dict) or set(row)!={"criterion","evidence"} or row["criterion"]!=expected
                   or not isinstance(row["evidence"],str) or not row["evidence"].strip()
                   for row,expected in zip(criteria,task["criteria"]))):
        raise Refused("QA must provide evidence for each written criterion")
    if task.get("probeContracts"):
        verify_probes(task["probeContracts"],report["probes"],head)
    if required:
        from .case_evidence import require_cases
        require_cases(cases,report["caseEvidence"])


class ReceiptCollector:
    """Consume worker outboxes from the existing broker service, including after restart."""

    def __init__(self, cfg, store, clock=time.monotonic, *, enabled=None):
        self.cfg = cfg
        self.enabled = enabled
        self.store = store
        self.clock = clock
        self.next_scan = 0
        self.retry_after = {}
        self.project_prefix = hashlib.sha256(cfg["project"].encode()).hexdigest() + "-"

    def poll(self):
        now = self.clock()
        if now < self.next_scan or "checkoutRoot" not in self.cfg:
            return
        self.next_scan = now + 1
        for area in Path(self.cfg["checkoutRoot"]).glob(self.project_prefix + "*"):
            action_id = area.name[len(self.project_prefix):]
            if not re.fullmatch("[a-f0-9]{64}", action_id) or now < self.retry_after.get(action_id, 0):
                continue
            settled=area/"received-settle"
            if settled.exists() and (area/"received-reports").exists():
                continue
            ack_ready = (area/"outbox/ack.json").is_file() and not (area/"received-ack").exists()
            try:
                if not settled.exists() and (ack_ready or (area/"outbox/settle.json").is_file()):
                    action = receive(self.cfg, self.store, action_id, enabled=self.enabled)
                    for status, marker in (("acknowledged", "ack"), ("settled", "settle")):
                        if action["status"] == status:
                            (area/("received-" + marker)).touch(mode=0o600)
                self.retry_after.pop(action_id, None)
            except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
                # Diagnostics contain no worker-supplied text, signatures or credentials.
                self.retry_after[action_id] = now + 30
                print("Worker receipt pending", action_id, type(error).__name__, file=sys.stderr, flush=True)
            complete=True
            for report in (area/"outbox").glob("*.json"):
                if not re.fullmatch(r"(incidental|product-question|rate-limit)-[a-f0-9]{64}\.json",report.name):
                    continue
                marker=area/("received-"+report.stem)
                if marker.exists():
                    continue
                try:
                    if report.name.startswith("rate-limit-"):
                        from .monitor import retain_rate_hold
                        retain_rate_hold(self.cfg,self.store,area,action_id,report)
                    else:
                        retain_worker_report(self.cfg,self.store,area,action_id,report)
                    marker.touch(mode=0o600)
                except (OSError,RuntimeError,ValueError,KeyError,TypeError,subprocess.SubprocessError) as error:
                    complete=False
                    print("Worker report pending",action_id,type(error).__name__,file=sys.stderr,flush=True)
            if complete and settled.exists():
                (area/"received-reports").touch(mode=0o600)
