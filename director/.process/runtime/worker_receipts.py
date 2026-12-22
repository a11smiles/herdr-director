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
from .seat_yield import fault
from .launch_argv import argv_for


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


def source_for(cfg, state, issue, stage=None):
    """Where this Task's turn starts: its delivered head or admitted base, brought up to the default branch by the
    process before a developer is given it (base_refresh), and for a plan's drafting and review to its present head
    (fresh_source)."""
    from .base_refresh import apply
    from .fresh_source import current
    return apply(cfg,state["tasks"][str(issue)],current(cfg,state,issue,plain_source(cfg,state,issue),stage))


def plain_source(cfg, state, issue):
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
    from .base_merge import pending_source
    merged = pending_source(cfg,state["tasks"][str(issue)],head)
    if merged:
        # The default branch moved under this head: the developer's turn starts on the merge the process prepared.
        return merged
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


def dispute_response(cfg, development):
    """The developer's written answer to a finding it left unchanged, read from its outbox as plain text."""
    try:
        fd=os.open(action_area(cfg,development)/"outbox"/"dispute.md",os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    except OSError:
        return "The developer gave no written response. It settled approved without changing the head."
    with os.fdopen(fd,"rb") as file:
        text=file.read(8000).decode("utf-8","replace").strip()
    return text or "The developer gave no written response. It settled approved without changing the head."


def issue_grant(cfg, action, argv, *, base=None, plan=None, criteria=(), correction=None,qa=None,prior_handoff=None,
                review_history=None,proof_evidence=None,cases=None,qa_commands=(),lane=None,risk=None,
                confidence=False):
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
    if risk:
        # The conformance approval of this turn carries a risk verdict; the floor and its sources are its evidence.
        from .metadata_assessment import RISK_FILE
        (grant/RISK_FILE).write_text(json.dumps(risk))
        (grant/RISK_FILE).chmod(0o444)
    if confidence:
        from .metadata_assessment import CONFIDENCE_FILE,confidence_example
        (grant/CONFIDENCE_FILE).write_text(json.dumps(confidence_example()))
        (grant/CONFIDENCE_FILE).chmod(0o444)
    if cases:
        (grant/"case-evidence.json").write_text(json.dumps(cases))
        (grant/"case-evidence.json").chmod(0o444)
    (grant/"assignment.json").chmod(0o444)
    if plan is not None:
        (grant/"plan.md").write_bytes(plan)
        (grant/"plan.md").chmod(0o444)
        if action["stage"] in {"plan","conformance","qa","completion"}:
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
        from .plans import NO_CHANGE
        (grant/"scope-none-format.json").write_text(json.dumps(NO_CHANGE))
        (grant/"scope-none-format.json").chmod(0o444)
    assigned_stage = action.get("reviewStage",action["stage"]) if action["stage"]=="native-review" else action["stage"]
    if assigned_stage=="coaching-qa":
        assigned_stage="qa"
    if assigned_stage in {"coaching-metadata","validator-metadata"}:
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
    from .iteration_limits import ENVIRONMENT,environment_value
    limits = environment_value(cfg)
    if limits:
        role.append("--env="+ENVIRONMENT+"="+limits)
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


def witness_area(cfg, suffix):
    return Path(cfg["witness"]).with_suffix(suffix)


NOTE_HARNESS={"claude":"claude-code"}


def turn_record(cfg, row, delivered, since=None):
    """One developer turn as an attribution record: the head it delivered, who made it (the registered developer
    target, with the harness and model the turn was given) and the turn as its session."""
    import time
    target=dict((cfg.get("targets") or {}).get("development") or {})
    assigned=row.get("assignedAgent") or {}
    harness=assigned.get("harness") or target.get("harness") or "unknown"
    model=assigned.get("model") or (target.get("model") if harness==target.get("harness") else None) or "unknown"
    began=row.get("acknowledgedAt") or row.get("reservedAt")
    return dict(head=delivered,since=since,
                agent=dict(role=row.get("coachingRole") or target.get("role") or "developer",
                           harness=NOTE_HARNESS.get(harness,harness),harnessVersion="unknown",model=model,effort=None),
                session=dict(id="process-turn-"+str(row.get("id"))[:16],activeSecondsAtCommit=None,
                             started=time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime(began)) if began else None))


def task_rounds(cfg, state, issue, start, *, skip=None):
    """The approved developer turns of a Task as the journal records them, oldest first, each from the head the one
    before it delivered (`start` for the first). The commits of a turn carry this as their attribution when no
    note names them."""
    rounds,before=[],start
    earlier=sorted((row for row in state.get("actions",{}).values()
                    if row.get("issue")==issue and row.get("stage")=="development" and row.get("id")!=skip
                    and row.get("status")=="settled" and row.get("disposition")=="approved" and row.get("head")),
                   key=lambda row:row.get("settledAt") or 0)
    for row in earlier if before else ():
        if row["head"]!=before:
            rounds.append(turn_record(cfg,row,row["head"],before))
            before=row["head"]
    return rounds


def developer_rounds(cfg, state, action, head):
    """The developer turns of this Task, oldest first and this one last (task_rounds, turn_record)."""
    task=(state.get("tasks") or {}).get(str(action.get("issue"))) or {}
    before=None if action.get("repairPr") else (task.get("started") or {}).get("head")
    return [*task_rounds(cfg,state,action.get("issue"),before,skip=action.get("id")),turn_record(cfg,action,head)]


def verify_worker_head(cfg, area, state, action, head, attribution=None):
    if (area/"grant/attribution-required").exists() and attribution is None:
        raise Refused("developer handoff requires the commit note inventory")
    if action.get("repairPr"):
        if head == action["inputHead"]:
            raise Refused("repair settlement needs a corrected commit")
        source = materialize_source(cfg, dict(ref=f"refs/pull/{action['repairPr']}/head", revision=action["inputHead"]))
        scope = action["approvedRepairFiles"] if "approvedRepairFiles" in action else action["trainRejection"]["drop"]["files"]
        if action.get("baseMerge"):
            # The developer started on the merge the process prepared: the corrected head is compared with that commit.
            from .base_merge import adopted_source
            source = adopted_source(cfg, action["baseMerge"])
    else:
        from .reviews import handoff_scope
        scope = handoff_scope(witness_area(cfg,".plans"),state,action,read=read_plan,extract=extract_scope)
        source = source_for(cfg, state, action["issue"])
        if source.get("main"):
            # Merging the default branch the process carried touches the files left in conflict, whatever the scope names.
            scope = [*scope,*state["tasks"][str(action["issue"])]["baseConflict"]["files"]]
    from .base_merge import pending,unresolved
    merge = action.get("baseMerge") if action.get("repairPr") else pending(state["tasks"][str(action["issue"])])
    if merge and (action.get("repairPr") or action.get("gateEvidence")==merge["digest"]):
        # Resolving the merge touches exactly the files left in conflict, whatever the plan's scope names.
        scope = [*scope,*merge["files"]]
    else:
        merge = None
    from .instruction_sources import protected_files
    beyond = None
    if action.get("gateEvidence") and not action.get("repairPr") and not merge:
        # A correction the process dispatched for a failed delivery gate may reach the files its finding names, whatever
        # the plan's scope says. Anything else it changes is not refused unseen: it is recorded on the turn, and
        # the conformance reviewer rules whether the finding needed it.
        from .gate_findings import finding_files
        scope = [*scope,*finding_files(witness_area(cfg,".pr-evidence"),action["gateEvidence"])]
        beyond = []
    import_head(area, source, head, scope=scope,attribution=attribution,rounds=developer_rounds(cfg,state,action,head),
                protected=protected_files(cfg),**({} if beyond is None else dict(beyond=beyond)))
    if beyond:
        action["outOfPlan"] = sorted(beyond)
    else:
        action.pop("outOfPlan",None)
    if not action.get("repairPr") and not merge and not source.get("main") and action.get("gateEvidence") and action.get("narrowFor")!=head:
        judge_correction(cfg,area,state,action,head)
    if not action.get("repairPr") and source.get("main"):
        merge = dict(files=state["tasks"][str(action["issue"])]["baseConflict"]["files"])
    if merge:
        left = unresolved(area/("verified-"+head+".git"),head,merge["files"])
        if left:
            raise Refused("conflict markers remain in "+", ".join(left)+": resolve them and commit again")


def judge_correction(cfg, area, state, action, head):
    """Decide from the commits whether this correction changes only the lines its review comments pointed at
    (narrow_correction), and record the decision on the turn with one log line. Anything unreadable is not narrow."""
    from . import narrow_correction
    task=state["tasks"][str(action["issue"])]
    packets=[]
    for digest in dict.fromkeys((action.get("gateEvidence"),action.get("threadEvidence"))):
        if digest:
            try:
                packets.append(json.loads(read_plan(witness_area(cfg,".pr-evidence"),digest)))
            except (OSError,ValueError,Refused):
                packets.append(None)
    record,line=narrow_correction.decide(state,action["issue"],task,action,area/("verified-"+head+".git"),packets,head)
    action.pop("narrow",None)
    if record:
        action["narrow"]=record
    action["narrowFor"]=head
    narrow_correction.say(line)


def verify_worker_finding(cfg, area, state, action, digest):
    text = read_plan(witness_area(cfg,".plans"),action["plan"]).decode()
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
    if action["stage"] in ("conformance","qa"):
        from .convergence import check_review_finding
        check_review_finding(cfg,state,action,json.loads((area/("finding-"+digest)).read_bytes()))
    if action["stage"]=="plan":
        from .reviews import finding_rows
        return finding_rows(json.loads((area/"outbox"/(digest+".finding")).read_bytes()))


def verify_worker_coaching(cfg, area, digest):
    from .coaching import verify_events
    raw = assessment_bytes(area,digest,limit=8*1024*1024)
    source = json.loads((area/"grant/coaching-source.json").read_bytes())
    verify_events(raw,source["harness"])
    save_bytes(witness_area(cfg,".coaching-evidence"),raw)
    return source.get("role")


class Assessment:
    """The worker report being settled: where it lives, who sent it and what the broker has recorded."""
    def __init__(self, cfg, area, state, action, digest, outcome):
        self.cfg, self.area, self.state, self.action, self.digest, self.outcome = cfg, area, state, action, digest, outcome

    def receive(self, suffix, validate=None):
        return receive_assessment(self.area,witness_area(self.cfg,suffix),self.action,self.digest,self.outcome,
                                  **({} if validate is None else dict(validate=validate)))


def assess_proof(env):
    action = env.action
    raw=assessment_bytes(env.area,env.digest)
    try:
        report=json.loads(raw)
    except ValueError:
        report=None
    verify_proof(action["proofAssignment"],report,action["inputHead"],action["head"],
                 env.area/("verified-"+action["head"]+".git"),action["id"])
    return save_bytes(witness_area(env.cfg,".review-evidence"),raw)


def assess_prior_work(env):
    from .prior_work import compare_task
    def prior(packet,assigned,report,disposition):
        if (disposition!="approved" or assigned["inputHead"]!=packet["revision"]
                or assigned["contextDigest"]!=packet["digest"] or assigned["issue"]!=packet["task"]):
            raise Refused("prior-work assessment differs from the reserved Task or revision")
        compare_task(env.area/"checkout",packet,report)
    return env.receive(".prior-work-evidence",prior)


def assess_requirement(env):
    if env.action.get("planningSubject")=="feature":
        from .feature_review import verify_feature
        return env.receive(".requirement-evidence",verify_feature)
    if env.action.get("planningSubject")=="description":
        from .description_rewrite import verify_rewrite
        return env.receive(".requirement-evidence",verify_rewrite)
    if env.action.get("planningSubject")=="text":
        from .text_correction import verify_text
        return env.receive(".requirement-evidence",verify_text)
    if env.action.get("planningSubject")=="correction":
        from .requirement_correction import verify_correction
        return env.receive(".requirement-evidence",verify_correction)
    from .requirement_review import evaluate,verify_source
    def validate(packet,assigned,report,disposition):
        if (disposition!="approved" or packet["context"]["requirement"]["number"]!=assigned["issue"]
                or packet["head"]!=assigned["inputHead"] or packet["context"]["digest"]!=assigned["contextDigest"]):
            raise Refused("Requirement review differs from its measured source or assignment")
        evaluate(packet["context"],report,lambda ref:verify_source(env.area/"checkout",packet["head"],ref),
                 split_sources=packet.get("splitSources",[]))
    return env.receive(".requirement-evidence",validate)


def assess_coaching(env):
    from .coaching import verify_report
    return env.receive(".coaching-evidence",lambda packet,assigned,report,result:verify_report(
        packet,assigned,report,result,repository=env.area/"checkout"))


def assess_coaching_qa(env):
    from .coaching import verify_coaching_qa
    return env.receive(".coaching-evidence",lambda packet,assigned,report,result:verify_coaching_qa(
        packet,assigned,report,result,repository=env.area/"checkout"))


def assess_plan(env):
    raw=assessment_bytes(env.area,env.digest)
    verify_plan_resolutions(env.action,json.loads(raw),lambda key:load_review(env.cfg,env.state["actions"][key]))
    return save_bytes(witness_area(env.cfg,".review-evidence"),raw)


def assess_refinement(env):
    cfg,state,action = env.cfg,env.state,env.action
    data=json.loads(assessment_bytes(env.area,env.digest))
    task=state["tasks"][str(action["issue"])]
    fields={"issue","previous","text"}
    if task.get("resourceAssessment"):
        fields.add("resources")
    if not isinstance(data,dict) or set(data)!=fields:
        # The fields are named, so a draft that names the Task and the candidate rightly is not told that it did not.
        given=set(data) if isinstance(data,dict) else set()
        raise Refused("draft must hold exactly the fields "+", ".join(sorted(fields))
                      +("; it lacks "+", ".join(sorted(fields-given)) if fields-given else "")
                      +("; it adds "+", ".join(sorted(str(name) for name in given-fields)) if given-fields else ""))
    if data["issue"]!=action["issue"] or data["previous"]!=action["previousPlan"]:
        raise Refused("draft must identify the assigned Task and previous candidate")
    plans=witness_area(cfg,".plans")
    contract=review_contract(data["text"],task.get("reviewContract"))
    sha,paths=save_plan(plans,data["text"],task["criteria"])
    prior=[state["actions"][key].get("plan") for key in state["stages"].get(f'{action["issue"]}/plan',[])]
    from .operational import resubmits
    again=resubmits(action,sha,data["text"])
    if (sha in prior or sha==action["previousPlan"]) and not again:
        raise Refused("draft repeats a previously reviewed candidate")
    if (action.get("planReturn") or {}).get("kind")=="operation":
        held_files=(task.get("planOperation") or {}).get("files")
        if held_files is None:
            raise Refused("the plan's files were not recorded when it was returned, so no correction of its operation can be checked against them")
        if set(paths)!=set(held_files):
            # The architect corrects an operation of the plan: the Task's files are the Governor's and the scope decision's, not its own.
            raise Refused(f"the correction of a plan operation must keep the plan's files exactly as they are ({', '.join(held_files)}); "
                          f"this draft names {', '.join(paths) or 'none'}")
    resources=resource_scope(dict(files=paths,**data["resources"])) if "resources" in data else None
    if task.get("scopeDecision"):
        approved=task["scopeDecisions"][task["scopeDecision"]]["resources"]
        from .scope_amendment import narrows
        narrowed=narrows(approved,paths,resources)
        if not narrowed and (paths!=approved["files"] or (resources is not None and resources!=approved)):
            from .scope_amendment import draft_refusal
            raise Refused(draft_refusal(action["issue"],sorted(set(paths)-set(approved["files"])),
                                        missing=sorted(set(approved["files"])-set(paths)),decided=approved["files"],given=paths,
                                        resources=(approved,resources) if resources is not None else None))
    result=dict(plan=sha,resources=resources)
    if task.get("scopeDecision") and narrowed:
        result["narrow"]=paths
    probes=probe_contracts(data["text"],task["criteria"],task.get("probeContracts",()))
    from .operational import require_probe
    from .plans import no_change
    result["noChange"]=no_change(data["text"])
    if again:
        result["resubmitted"]=action["planReturn"]["answer"]
    require_probe(result["noChange"],probes)
    if probes or "probeContracts" in task:
        result["probeContracts"]=probes
    if contract is not None:
        result["reviewContract"]=contract
    return result


def assess_qa(env):
    cfg,state,action = env.cfg,env.state,env.action
    raw = assessment_bytes(env.area,env.digest)
    if action.get("existingPr"):
        from .reviewer_launch import verify_existing_qa
        followup=verify_existing_qa(action,json.loads(raw),env.outcome)
        if followup:
            action["qaFollowup"]=followup
        return save_bytes(witness_area(cfg,".qa-evidence"),raw)
    case_file=env.area/"grant/case-evidence.json"
    from .carried_checks import carried
    task=state["tasks"][str(action["issue"])]
    from .metadata_assessment import CONFIDENCE_FILE
    from .carried_checks import unrunnable
    report=json.loads(raw)
    known={row["check"] for row in carried(cfg,state,action["issue"],task)}
    fresh=unrunnable(task,report,known)
    verify_qa_report(state,action,report,json.loads(case_file.read_bytes()) if case_file.exists() else None,
                     known|{row["check"] for row in fresh},
                     confidence=(env.area/"grant"/CONFIDENCE_FILE).exists())
    if fresh:
        # Recorded with the report that is accepted, so every later reviewer is told and the delivery says it.
        head=state["actions"][task["artifact"]]["head"]
        task.setdefault("unavailableProbes",[]).extend(dict(row,receipt=action["id"],head=head) for row in fresh)
        print(f"Task #{action['issue']} carries "+", ".join(row["check"] for row in fresh)+" as not run: its QA reviewer "
              f"{action['id'][:12]} cannot run it ("+"; ".join(str(row["reason"])[:200] for row in fresh)+"). The pull request "
              "says so, a backlog item asks for the run and the delivery review decides the criterion",file=sys.stderr,flush=True)
    return save_bytes(witness_area(cfg,".qa-evidence"),raw)


def assess_conformance(env):
    """A conformance approval carries the reviewer's risk verdict when its assignment asked for one."""
    from .metadata_assessment import RISK_FILE,verify_risk
    asked=env.area/"grant"/RISK_FILE
    if env.outcome!="approved" or not asked.exists():
        # A turn assigned before the risk verdict existed approves as it always did; the matrix floor stands in.
        if env.digest is None:
            return None
        return save_bytes(witness_area(env.cfg,".review-evidence"),assessment_bytes(env.area,env.digest))
    evidence=json.loads(asked.read_bytes())
    if env.digest is None:
        verify_risk(evidence,None)
    raw=assessment_bytes(env.area,env.digest)
    try:
        report=json.loads(raw)
    except ValueError:
        report=None
    verify_risk(evidence,report)
    return save_bytes(witness_area(env.cfg,".review-evidence"),raw)


def assess_completion(env):
    cfg,state,action = env.cfg,env.state,env.action
    raw = assessment_bytes(env.area,env.digest)
    report = json.loads(raw)
    verify_pr_handoff(state,action,report)
    if action.get("metadataEvidence"):
        from .metadata_correction import verify_correction
        storage=witness_area(cfg,".pr-evidence")
        original=json.loads(read_plan(storage,state["tasks"][str(action["issue"])]["publication"]["handoff"]))
        try:
            verify_correction(storage,action,original,report)
        except Refused as error:
            save_bytes(storage,raw)
            return {"invalidMetadataSubmission":str(error)}
    qa = json.loads(read_plan(witness_area(cfg,".qa-evidence"),report["qa"]))
    if qa["report"] not in report["body"]:
        raise Refused("PR handoff must retain the signed QA report")
    return save_bytes(witness_area(cfg,".pr-evidence"),raw)


def assess_provenance(env):
    suffix = ".build-evidence" if env.action["stage"]=="train-provenance" else ".matrix-evidence"
    return env.receive(suffix,verify_provenance_assessment)


# Stages whose report is validated by one function and stored under one evidence suffix: (suffix, module, function).
VALIDATED_STAGES = {
    "iteration-conflict-review":(".requirement-evidence",".iteration_conflicts","verified_conflicts"),
    "question-sweep":(".question-evidence",".question_sweep","verify_answer"),
    "requirement-acceptance":(".acceptance-evidence",".requirement_acceptance","verify_acceptance"),
    "coaching-metadata":(".coaching-evidence",".coaching_metadata","verify_metadata"),
    "validator-metadata":(".coaching-evidence",".coaching_metadata","verify_metadata"),
    "native-review":(".native-reviews",".native_review_worker","verify_verdict"),
    "backlog-filing":(".incidental-evidence",".debt_filing","verify_filing")}


def assess_validated(env):
    import importlib
    suffix,module,name = VALIDATED_STAGES[env.action["stage"]]
    return env.receive(suffix,getattr(importlib.import_module(module,__package__),name))


def assess_security(env):
    return env.receive(".pr-evidence",verify_security)


def assess_principal(env):
    return env.receive(".matrix-evidence",verify_principal)


ASSESSORS = {"prior-work-review":assess_prior_work,"requirement-review":assess_requirement,
             "coaching":assess_coaching,"coaching-qa":assess_coaching_qa,"plan":assess_plan,
             "refinement":assess_refinement,"qa":assess_qa,"completion":assess_completion,
             "conformance":assess_conformance,
             "security":assess_security,"principal-review":assess_principal,
             "train-provenance":assess_provenance,"promotion-provenance":assess_provenance,
             **{stage:assess_validated for stage in VALIDATED_STAGES}}


def assess_report(cfg, area, state, action, digest, outcome):
    """Validate one worker report by its stage and store the evidence; unnamed stages keep the review evidence."""
    env = Assessment(cfg,area,state,action,digest,outcome)
    if action["stage"]=="development" and action.get("proofAssignment"):
        return assess_proof(env)
    handler = ASSESSORS.get(action["stage"])
    if handler:
        return handler(env)
    if action["stage"]=="delivery-review":
        from .carried_checks import carried,decided
        from .delivery_review import verify_assessment
        rows=carried(cfg,state,action["issue"],state.get("tasks",{}).get(str(action["issue"]),{}))
        def validate(packet,assigned,report,result):
            verified=verify_assessment(packet,assigned,report,result)
            decided(rows,packet["task"]["criteria"],report["criteria"])
            return verified
        return env.receive(".review-evidence",validate)
    env.receive(".review-evidence")


def read_outbox(area, op, action_id):
    """The signed request the worker left for one operation, or None when it has not written it."""
    try:
        fd = os.open(area/"outbox"/(op+".json"),os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    except FileNotFoundError:
        return None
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
    return packet


def repair_fence(cfg, store, state, action, binding, enabled):
    def fence():
        _, current = store.read()
        if (enabled is None or not enabled() or current.get("owner") != state.get("owner") or current["epoch"]!=action["epoch"]
                or current.get("retirement") or binding["slug"]!=cfg["project"]):
            raise Refused("repair publication lost its project owner")
    return fence


def share_agent_notes(cfg, repo, fence):
    """Push the worker's attribution notes to the shared remote; true only when the push confirms silently."""
    from .train_source import git
    with tempfile.TemporaryDirectory() as tmp:
        git(tmp,"init","--quiet","--template=")
        git(tmp,"remote","add","origin",cfg["remote"])
        git(tmp,"config","user.name","Process")
        git(tmp,"config","user.email","process@localhost")
        git(tmp,"fetch","--no-tags",repo,"refs/notes/agent:refs/notes/agent")
        fence()
        helper = Path(__file__).resolve().parents[1]/"scripts/agent-note"
        shared = subprocess.run([*argv_for(helper),"push-notes","origin"],cwd=tmp,capture_output=True,timeout=110)
        if shared.returncode or shared.stderr:
            raise Refused("repair attribution needs confirmed publication")


def record_repair_publication(store, state, action, action_id, publication):
    from .journal import Conflict
    for _ in range(8):
        tip, current = store.read()
        saved = current["actions"][action_id]
        if saved.get("repairPublication") in {"published","superseded"}:
            return
        if (current["epoch"] != action["epoch"] or saved.get("head") != action["head"]
                or current.get("owner")!=state.get("owner") or current.get("retirement")):
            raise Refused("repair publication lost its confirmed revision")
        saved["repairPublication"] = publication
        prior=current.get("migrationInventory",{}).get(str(saved.get("issue")),{})
        if (publication=="published" and prior and
                (prior.get("pr"),prior.get("head"))==(saved.get("repairPr"),saved.get("inputHead"))):
            prior["head"]=saved["head"]
            # The process moved the head itself: everything measured on the old head goes with it, so the new head
            # is reviewed and its completion measured from a new registration, never checked against the old archive.
            from .migration_completion import MEASURED
            for name in MEASURED:
                prior.pop(name,None)
        try:
            store.append(tip, current)
            return
        except Conflict:
            continue
    raise Conflict("repair publication awaits journal confirmation")


def publish_repair_receipt(cfg, store, state, action, action_id, area, enabled):
    """Push an approved repair to its pull request once and record whether it was published or superseded."""
    from .config import project_binding
    from .migration import linked_pull_inventory
    from .review_repair import publish_repair, RepairSuperseded
    from .train_source import git
    binding = project_binding(cfg["worktree"])
    fence = repair_fence(cfg,store,state,action,binding,enabled)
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
        share_agent_notes(cfg,repo,fence)
    record_repair_publication(store,state,action,action_id,publication)


@contextmanager
def granted_launch(area, project, action_id):
    from .effects import NotDelivered
    try:
        yield
    except NotDelivered:
        release_worker_grant(area,project,action_id)
        raise


class SettlementRefused(Refused):
    """The broker read a worker's settlement and its content failed validation; the worker must correct it."""


def checked_assessment(cfg, area, state, action, digest, outcome):
    try:
        return assess_report(cfg,area,state,action,digest,outcome)
    except SettlementRefused:
        raise
    except Refused as error:
        refusal=SettlementRefused(str(error))
        # A refused proof carries a valid submission for this action, for the worker that cannot see the rule.
        refusal.example=getattr(error,"example",None)
        raise refusal from error
    except (TypeError,AttributeError,KeyError,ValueError) as error:
        # A field of the wrong type or a missing one (a string where a number was expected) is no fault the worker can see:
        # it is told, and corrects it, instead of the receipt being retried unanswered every thirty seconds.
        raise SettlementRefused("a field of your submission is missing or of the wrong type or shape ("+fault(error)+
                                "): write every field exactly as the accepted shape in your brief shows it, with numbers as "
                                "numbers and lists as lists, and settle again") from error


def refusal_text(reason,example):
    """The message typed to a worker whose settlement was refused: the failed field, and where the example is."""
    text="The broker refused your settlement: "+" ".join(reason.split())[:1400]
    if example:
        text+=" settle-refused.json under your process grant holds this reason and an example field with a valid submission of each shape for this action."
    return text+" Read settle-refused.json under your process grant, correct the submission and run process-worker settle again."


def tell_worker(cfg, state, action_id, text, *, send=None, observe=None):
    """Type the text into the action's own live terminal. True when it was sent."""
    from .herdr import launch_info,terminal_identity
    action=state["actions"][action_id]
    try:
        info=(observe or launch_info)(*terminal_identity(state,action_id),cfg["worktree"])
    except (OSError,ValueError,KeyError,subprocess.SubprocessError):
        return False
    if not (info and info.get("state")=="live" and info.get("address")==action.get("terminal")):
        return False
    (send or notify_worker)(action["terminal"],text)
    return True


def reconsider_refused_proof(cfg, store, area, action_id, *, clock=time.time, send=None, observe=None):
    """Take up once more a proof refused under an earlier rule, so its waiting worker moves without anyone typing.

    The signed submission is still on disk. While its request is valid it goes back to the outbox and is judged by
    the current rule. Once it has expired, the worker is sent the refusal again with a valid example to resubmit."""
    note=area/"grant/settle-refused.json"
    outbox=area/"outbox"
    if not note.is_file() or (outbox/"settle.json").exists() or (area/"received-settle").exists():
        return None
    try:
        refused=json.loads(note.read_text())
    except (OSError,ValueError):
        return None
    digest=str(refused.get("settlement"))
    reason=str(refused.get("reason"))
    probe="is inconclusive for criterion" in reason
    if (refused.get("receipt")!=action_id or ("example" in refused and not probe) or not ("proof" in reason or probe)
            or not re.fullmatch("[0-9a-f]{64}",digest) or (area/("reconsidered-"+digest)).exists()):
        return None
    _,state=store.read()
    action=(state or {}).get("actions",{}).get(action_id) or {}
    if action.get("status")!="acknowledged" or action.get("epoch")!=state.get("epoch"):
        return None
    if not (action.get("stage")=="qa" if probe else action.get("proofAssignment")):
        return None
    (area/("reconsidered-"+digest)).touch(mode=0o600)
    source=outbox/("refused-settle-"+digest+".json")
    try:
        raw=source.read_bytes()
        expires=json.loads(raw)["request"]["expires"]
    except (OSError,ValueError,KeyError,TypeError):
        raw,expires=None,0
    if raw and type(expires) is int and expires>clock()+120 and hashlib.sha256(raw).hexdigest()==digest:
        (outbox/"settle.json").write_bytes(raw)
        return "resubmitted"
    from .probe_evidence import probe_examples,proof_examples
    if probe:
        from .carried_checks import carried
        task=state.get("tasks",{}).get(str(action["issue"]),{})
        named=reason.split("probe ",1)[-1].split(" is inconclusive",1)[0]
        example={row["id"]:probe_examples(row,action.get("inputHead"),True)["unavailable"]
                 for row in task.get("probeContracts",[]) if row["id"]==named}
        if not example:
            return None
        reason=("The QA report was refused under a rule that has since been relaxed. A probe this worker cannot run "
                "is accepted with the field unavailable, one sentence naming what this worker lacks, in place of its "
                "observation; the Task then carries the check. Accepted in the probes field: "
                +json.dumps(example,separators=(",",":")))
    else:
        example=proof_examples(action["proofAssignment"],action.get("head"))
        reason=("proof.json was refused under a rule that has since been relaxed. assignment may be the object in "
                "proof-assignment.json, command may be text or a list of arguments, and extra fields are ignored. "
                "A valid proof for this action when the check cannot run here: "+json.dumps(example["unavailable"],separators=(",",":")))
    publish_grant_reply(note,dict(refused,reason=reason,example=example))
    return "told" if tell_worker(cfg,state,action_id,refusal_text(reason,example),send=send,observe=observe) else "recorded"


RECEIPT_REFUSALS = 3
RETELL = 600
EARLY_ACK = "acknowledgment lacks matching launch receipt"
LAUNCH_RECORD_SECONDS = 300


UNACKNOWLEDGED=("the assignment was settled before it was acknowledged, so the result was not read: run process-worker ack "
                "for this assignment with its grant and outbox, then settle again")


def own_assignment(area, action):
    """Whether its lead carries this assignment out itself, with the grant and the outbox the process put inside the
    lead's session and nowhere else (issue_team.attach_stage)."""
    return bool((action.get("architectRequest") or {}).get("selfStage")) and (Path(area)/"attached-in-lead").is_file()


def own_session(area, action):
    """Whether this assignment was launched into its lead's own session and is not acknowledged yet."""
    return own_assignment(area,action) and action.get("status")=="launched" and bool(action.get("terminal"))


def settle_again(area, action, request):
    """The exact command that hands the same result in again from the lead's session. The file is the one in the
    assignment's outbox folder that holds the signed result, when the lead wrote it there."""
    from .issue_team import stage_packet
    packet=stage_packet(action["id"])
    file=""
    if request.get("assessment"):
        held=next((path.name for path in sorted((Path(area)/"outbox").glob("*.json"))
                   if path.is_file() and not path.is_symlink() and path.stat().st_size<=131072
                   and hashlib.sha256(path.read_bytes()).hexdigest()==request["assessment"]),None)
        file=" "+(packet["outbox"]+"/"+held if held else "<the file you settled with>")
    return (f"PROCESS_WORKER_GRANT={packet['grant']} PROCESS_WORKER_OUTBOX={packet['outbox']} "
            f"{packet['grant']}/process-worker settle {request['target']}{file}")


def expired_own(area, action, request, now):
    """Why a signed result of an own-session assignment is handed back, or None: its request ran out before it was
    read. A signed request lasts one hour, and the same result handed in again is never read while the old request
    lies in the outbox, so the process frees the slot and names the command."""
    if not own_assignment(area,action) or type(request.get("expires")) is not int or request["expires"]>now:
        return None
    return ("the signed request of this result ran out before the process read it (a signed request lasts one hour). "
            "Nothing in the result was judged and nothing in it needs to change. The old request is set aside; run "
            "this now in your session to hand the same result in again: "+settle_again(area,action,request))


def acknowledge_with_result(store, trust, area, action, *, clock=time.time, out=None):
    """Record the acknowledgment of an own-session assignment with its result, and return the action, or None.

    An acknowledgment proves that the holder of the assignment's grant sits in the terminal the process launched it
    into, and it starts the turn's clock. A result signed with that grant, lying in the outbox the process mounted
    into the same session only, proves the same holder in the same place; the clock no longer matters for a turn that
    has ended. So the result is read, and said once. A signature that does not verify leaves the refusal standing."""
    from .contracts import event_principal
    from .dispatch import acknowledge
    from .journal import Conflict
    packet=read_outbox(area,"settle",action["id"])
    if packet is None:
        return None
    request=packet["request"]
    trust.verify(request,packet["signature"],event_principal(request))
    if (request.get("cause"),request.get("epoch"),request.get("issue"))!=(action["id"],action["epoch"],action["issue"]):
        return None
    for _ in range(8):
        tip,state=store.read()
        row=state["actions"][action["id"]]
        if row["status"]!="launched":
            return row
        acknowledge(state,row["id"],row["epoch"],row["terminal"])
        row.update(acknowledgedAt=int(clock()),acknowledgedWith="result")
        row.pop("receiptRefusal",None)
        try:
            store.append(tip,state)
        except Conflict:
            continue
        (out or (lambda text:print(text,file=sys.stderr,flush=True)))(
            f"Worker receipt {action['id']} acknowledged with its result: its lead carried the {row['stage']} assignment "
            "out in its own session and settled without acknowledging; the result is signed with the assignment's grant "
            "and is read")
        return row
    return None


def unread_settle(area, action):
    """Whether a result was handed in for an assignment nobody acknowledged. Such a result was never read, in
    silence; the worker is told, and after the usual cycles it becomes its lead's step."""
    return (action.get("status") in ("reserved","launched") and (Path(area)/"outbox/settle.json").is_file()
            and not (Path(area)/"outbox/ack.json").is_file())


def launch_unrecorded(store, action_id, error, *, clock=time.time):
    """Whether an acknowledgment was refused only because its worker answered before the launch was recorded: the
    action is still reserved with its send claimed and no terminal yet. That is a worker that started quickly, not a
    refusal: the acknowledgment is taken up again a moment later and nothing is logged."""
    if store is None or not isinstance(error, Refused) or str(error) != EARLY_ACK:
        return False
    action = ((store.read()[1] or {}).get("actions") or {}).get(action_id) or {}
    return (action.get("status") == "reserved" and action.get("transport") == "send-claimed" and not action.get("terminal")
            and clock() - action.get("sendClaimedAt", 0) < LAUNCH_RECORD_SECONDS)


SCOPE_MARK = "developer changes exceed the approved plan scope: "


def remeasured_scope(cfg,state,action):
    """The plan scope refusal of the handoff this worker left, measured again from its signed receipt, or None.

    A receipt refused for hours expires, and the expiry is then the only refusal the process reports. What the
    handoff changed outside the plan is still the lead's decision, so it is read from the handoff itself."""
    try:
        area = action_area(cfg,action["id"])
        packet = read_outbox(area,"settle",action["id"])
        if packet is None or not packet["request"].get("head"):
            return None
        verify_worker_head(cfg,area,state,dict(action),packet["request"]["head"],packet["request"].get("attribution"))
    except Refused as refusal:
        return str(refusal) if SCOPE_MARK in str(refusal) else None
    except (OSError,KeyError,TypeError,ValueError,subprocess.SubprocessError):
        return None
    return None


def record_refusal(action,reason,count,remeasure):
    """Record a repeated refusal on its turn. A plan scope refusal names the files its lead decides on: it is kept
    with its file list, and a later refusal of the same handoff for another reason never replaces it."""
    if SCOPE_MARK not in reason and action.get("stage")=="development" and not action.get("scopeRefusal") and reason=="expired request":
        found = remeasure()
        if found:
            action["scopeRefusal"] = dict(reason=found,files=scope_files(found))
    if SCOPE_MARK in reason:
        action["scopeRefusal"] = dict(reason=reason,files=scope_files(reason))
    kept = action.get("scopeRefusal")
    if kept and SCOPE_MARK not in reason:
        action["receiptRefusal"] = dict(reason=kept["reason"],count=count,also=reason)
    elif reason=="expired request" and (action.get("receiptRefusal") or {}).get("reason") not in (None,reason):
        # The request of a refused handoff ran out while it waited: what the process refused it for stays the reason.
        action["receiptRefusal"] = dict(action["receiptRefusal"],count=count,also=reason)
    else:
        action["receiptRefusal"] = dict(reason=reason,count=count)


def scope_files(reason):
    return [name.strip() for name in reason[reason.index(SCOPE_MARK)+len(SCOPE_MARK):].split(", ") if name.strip()]


def refusal_reset(cfg,action_id):
    """Take the mark the lead's decision left for this action. True once, when there was one."""
    try:
        (action_area(cfg,action_id)/"refusal-reset").unlink()
        return True
    except (OSError,KeyError,Refused):
        return False


def note_receipt_refusal(cfg, store, seen, action_id, text, *, send=None, observe=None):
    """Count a worker receipt refused for the same reason and return the lines to log. The refusal is said once and
    its worker is told once while its terminal lives. After RECEIPT_REFUSALS cycles it is recorded on the action,
    where it becomes its lead's step, and that is said once. Nothing is said after that."""
    from .journal import Conflict
    prior = seen.get(action_id)
    if prior and refusal_reset(cfg,action_id):
        # The lead answered this refusal: the same handoff coming back is counted, said and recorded afresh.
        prior = None
    count = prior[1]+1 if prior and prior[0]==text else 1
    seen[action_id] = (text,count)
    if store is None:
        # A collector with no journal still says the refusal once; it has no worker to tell and nowhere to record.
        return [f"Worker receipt pending {action_id} {text}"] if count==1 else []
    told_at = seen.get(("told",action_id),0)
    # The worker is told what to correct when the refusal first appears and again every RETELL seconds while the same
    # refusal stands, for as long as its terminal lives: a worker that missed or lost the one message is not left
    # to be refused in silence until its lead's step ends the turn.
    if count==1 or (text.startswith("Refused ") and time.time()-told_at>=RETELL):
        try:
            _,state = store.read()
            action = (state or {}).get("actions",{}).get(action_id) or {}
            if action.get("terminal") and text.startswith("Refused ") and action.get("status")!="settled":
                from .herdr import launch_info,worker_launch_parent
                # An assignment its lead carries out itself has no terminal of its own: the one to tell is the lead's.
                seat = (action.get("architectRequest") or {}).get("lead") if (action.get("architectRequest") or {}).get("selfStage") else None
                launched = seat if seat in state.get("actions",{}) else action_id
                info = (observe or launch_info)(launched,worker_launch_parent(state,launched),cfg.get("worktree"))
                if info and info.get("state")=="live" and info.get("address")==action["terminal"]:
                    (send or notify_worker)(action["terminal"],"The process refused your handoff: "+text[len("Refused "):]
                                            +". Correct it and settle again, or say in your report why it must stand.")
                    seen[("told",action_id)] = time.time()
        except (OSError,RuntimeError,ValueError,KeyError,TypeError,subprocess.SubprocessError):
            pass
        if count==1:
            return [f"Worker receipt pending {action_id} {text}"]
    if count!=RECEIPT_REFUSALS or not text.startswith("Refused "):
        return []
    found = []
    for _ in range(8):
        tip,state = store.read()
        action = (state or {}).get("actions",{}).get(action_id)
        if not action or action["status"]=="settled":
            return []
        def measured(state=state,action=action):
            # Measured once: the journal write below is retried, the handoff is not read again for each try.
            if not found:
                found.append(remeasured_scope(cfg,state,action))
            return found[0]
        record_refusal(action,text[len("Refused "):],count,measured)
        action["receiptRefusal"]["at"]=int(time.time())
        try:
            store.append(tip,state)
            return [f"Worker receipt {action_id} refused {count} times ({text}): it is now its lead's step"]
        except Conflict:
            continue
    return []


def remember_refusal(store, action_id, reason):
    """Keep what a Requirement review or correction was last refused for, so that the next turn's brief names it."""
    for _ in range(4):
        tip, state = store.read()
        action = (state or {}).get("actions", {}).get(action_id)
        if not action or (action.get("stage") not in ("requirement-review","refinement") and not action.get("planningSubject")
                          and not (action.get("stage") == "development" and action.get("gateEvidence"))):
            return
        action["lastRefusal"] = " ".join(reason.split())[:600]
        # What the process refused is compared whole (repeated_refusal), not as the brief's cut text.
        from .repeated_refusal import digest
        action["refusalDigests"] = [*[one for one in action.get("refusalDigests") or [] if one != digest(reason)], digest(reason)][-10:]
        try:
            store.append(tip, state)
            return
        except Exception:  # a moved journal or a closed store: the refusal text is only advice for the next turn
            continue


def return_settlement(cfg, store, area, action_id, reason, *, send=None, observe=None, example=None):
    """Hand a refused settlement back: record the reason in the grant, free the outbox slot and tell the worker.

    A reviewer whose terminal has ended cannot resubmit, so its Requirement review is closed as not delivered and
    the next assessment assigns a fresh one."""
    from .herdr import launch_info,terminal_identity
    from .journal import Conflict
    outbox=area/"outbox"
    packet=read_outbox(area,"settle",action_id)
    if packet is None:
        return
    raw=(outbox/"settle.json").read_bytes()
    digest=hashlib.sha256(raw).hexdigest()
    publish_grant_reply(area/"grant/settle-refused.json",dict(receipt=action_id,settlement=digest,
                        assessment=packet["request"].get("assessment"),reason=reason,
                        **({"example":example} if example else {})))
    os.replace(outbox/"settle.json",outbox/("refused-settle-"+digest+".json"))
    _,state=store.read()
    action=state["actions"][action_id]
    try:
        info=(observe or launch_info)(*terminal_identity(state,action_id),cfg["worktree"])
    except (OSError,ValueError,KeyError,subprocess.SubprocessError):
        return
    if info and info.get("state")=="live" and info.get("address")==action.get("terminal"):
        (send or notify_worker)(action["terminal"],refusal_text(reason,example))
        return
    if action["stage"]!="requirement-review" or (info and info.get("state")!="finished"):
        return
    for _ in range(8):
        tip,state=store.read()
        action=state["actions"][action_id]
        if action["status"]!="acknowledged" or (outbox/"settle.json").exists():
            return
        action.update(status="settled",disposition="not-delivered",refusedSettlement=digest)
        try:
            store.append(tip,state)
        except Conflict:
            continue
        (area/"grant/key").unlink(missing_ok=True)
        return


def notify_worker(terminal, text):
    subprocess.run(["hc","send",terminal,text],stdin=subprocess.DEVNULL,capture_output=True,timeout=15,check=True)


def receive(cfg, store, action_id, *, enabled=None):
    area = action_area(cfg,action_id)
    # A receipt answers a launch another process recorded a moment ago, which a read this process is sharing may
    # not hold yet. The journal is observed now, and the reads that follow share that observation.
    _, state = getattr(store, "read_fresh", store.read)()
    action = state["actions"].get(action_id) if state else None
    if not action or (state.get("owner") or {}).get("machine") != cfg["machine"]:
        raise Refused("unknown worker or inactive broker")
    trust = Authority(area/"allowed")
    broker = Broker(cfg["project"],store,trust,{},machine=cfg["machine"],
                    verify_head=lambda state,action,head,attribution=None:verify_worker_head(
                        cfg,area,state,action,head,attribution),
                    verify_finding=lambda state,action,digest:verify_worker_finding(cfg,area,state,action,digest),
                    verify_coaching=lambda action,digest:verify_worker_coaching(cfg,area,digest),
                    verify_assessment=lambda action,digest,outcome:checked_assessment(cfg,area,state,action,digest,outcome),
                    review_deadline=cfg.get("acknowledgmentDeadlineSeconds") or 1800,premise_config=cfg)
    for op in ("ack","settle"):
        if action["status"] == "settled" or (op == "ack" and action["status"] == "acknowledged"):
            continue
        packet = read_outbox(area,op,action_id)
        if packet is None:
            if op=="ack" and unread_settle(area,action):
                taken=acknowledge_with_result(store,trust,area,action) if own_session(area,action) else None
                if not taken:
                    raise Refused(UNACKNOWLEDGED)
                action=taken
                continue
            break
        if op == "settle":
            late=expired_own(area,action,packet["request"],time.time())
            if late:
                # Handed back in this pass with the command, as a refused settlement is: the outbox slot is freed.
                raise SettlementRefused(late)
            # A referral for files outside the plan is the lead's plan scope decision, not a stop for the owner.
            from .referral import already_decided,lead_decides,note_scope
            lead_decides(cfg,state,action,packet["request"])
            # A referral that names the pull request's description and no file is no scope matter at all.
            from .referral import note_body
            note_body(cfg,store,state,action,packet["request"])
            already_decided(cfg,state,action,packet["request"])
            note_scope(cfg,store,state,action,packet["request"])
            # A turn that answers every review comment with a reason settles on its unchanged head.
            from .comment_rounds import note_answers
            note_answers(cfg,store,state,action,packet["request"])
            # A turn opened by failed hosted checks that need no code change reports them and settles on its unchanged head.
            from .check_report import note_report
            note_report(cfg,store,state,action,packet["request"])
            # A turn that asks for network facts it cannot fetch is dispatched again with the answers.
            from .network_facts import note_requests
            note_requests(cfg,store,state,action)
            # A development referral that waits on open Tasks keeps their numbers on the turn.
            from .dependency_wait import note_waiting
            note_waiting(cfg,store,state,action,packet["request"])
        action = broker.apply(packet["request"],packet["signature"])
    if action["status"] == "settled":
        if action.get("repairPr") and action["disposition"]=="approved" and action.get("repairPublication")!="superseded":
            publish_repair_receipt(cfg,store,state,action,action_id,area,enabled)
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
    from . import narrow_correction
    task = state["tasks"][str(action["issue"])]
    qa = state["actions"][task["qaReceipt"]]
    if (not isinstance(report,dict) or set(report)!={"issue","head","qa","branch","title","body"}
            or (report["issue"],report["head"],report["qa"])!=(action["issue"],action["inputHead"],qa["assessment"])
            or qa["status"]!="settled" or qa["disposition"]!="approved"
            or not narrow_correction.stands(state,action["issue"],task,qa["inputHead"],action["inputHead"])
            or not isinstance(report["branch"],str) or not report["branch"] or report["branch"].startswith(("-","refs/"))
            or not isinstance(report["title"],str) or not re.fullmatch(r"\[[^\[\]\r\n]+\] [^\r\n]+",report["title"])
            or not isinstance(report["body"],str) or not report["body"].strip()):
        raise Refused("architect PR handoff must identify the approved Task, QA evidence, branch, title and body")
    if subprocess.run(["git","check-ref-format","refs/heads/"+report["branch"]],capture_output=True,timeout=15).returncode:
        raise Refused("architect PR handoff has an invalid branch name")


def verify_qa_report(state,action,report,cases=None,carried=(),confidence=False):
    task = state["tasks"][str(action["issue"])]
    head = state["actions"][task["artifact"]]["head"]
    fields={"issue","head","plan","criteria","report"}
    if confidence or (isinstance(report,dict) and "confidence" in report):
        # The approval records the analyst's confidence; a turn assigned before that field existed omits it.
        from .metadata_assessment import verify_confidence
        verify_confidence(report)
        fields.add("confidence")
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
        verify_probes(task["probeContracts"],report["probes"],head,carried)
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
        self.idle_check = {}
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
                if not settled.exists() and (area/"grant/settle-refused.json").is_file():
                    moved=reconsider_refused_proof(self.cfg,self.store,area,action_id)
                    if moved:
                        print("Refused proof taken up again",action_id,moved,file=sys.stderr,flush=True)
                if not settled.exists() and (ack_ready or (area/"outbox/settle.json").is_file()):
                    action = receive(self.cfg, self.store, action_id, enabled=self.enabled)
                    for status, marker in (("acknowledged", "ack"), ("settled", "settle")):
                        if action["status"] == status:
                            first = marker == "ack" or not (area/"received-ack").exists()
                            (area/("received-" + marker)).touch(mode=0o600)
                            if first:
                                # The turn is taken up for the first time: a long hand-off to it is said once, with its wait.
                                from .handoff_gap import say
                                say(self.store, action_id)
                self.retry_after.pop(action_id, None)
            except SettlementRefused as refusal:
                self.retry_after[action_id] = now + 30
                # The refusal is worded by the process itself and tells the worker what to correct.
                print("Worker settlement refused", action_id, str(refusal)[:400], file=sys.stderr, flush=True)
                remember_refusal(self.store, action_id, str(refusal))
                # The same refusal again and again is no silent repeat: it is counted as every other refused receipt is, and at the
                # third it is recorded on the turn, where the existing steps of its lead, a fresh worker and the Governor take it.
                try:
                    for line in note_receipt_refusal(self.cfg, self.store, self.__dict__.setdefault("refused", {}), action_id,
                                                     "Refused "+" ".join(str(refusal).split())[:400],send=lambda *_:None):
                        print(line, file=sys.stderr, flush=True)
                except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
                    print("Worker refusal count pending", action_id, fault(error), file=sys.stderr, flush=True)
                try:
                    return_settlement(self.cfg, self.store, area, action_id, str(refusal),
                                      example=getattr(refusal,"example",None))
                except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
                    print("Worker refusal pending", action_id, fault(error), file=sys.stderr, flush=True)
            except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
                # Diagnostics contain no worker-supplied text, signatures or credentials.
                try:
                    early = launch_unrecorded(self.store, action_id, error)
                except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
                    early = False
                if early:
                    self.retry_after[action_id] = now + 2
                    continue
                self.retry_after[action_id] = now + 30
                # A refusal is worded by the process itself and names the cause.
                # One write, so nothing else printed at the same moment lands inside the line.
                # A plan scope refusal is read back for its files: it is not cut inside a path.
                # Any other error is a fault of the process: it is named with what it missed and where, so the
                # line is never an exception's bare name.
                text = (" ".join([fault(error), str(error)[:4000 if SCOPE_MARK in str(error) else 400]])
                        if isinstance(error, Refused) else fault(error))
                for line in note_receipt_refusal(self.cfg, self.store, self.__dict__.setdefault("refused", {}), action_id, text):
                    print(line, file=sys.stderr, flush=True)
            if self.store is not None and not settled.exists() and now >= self.idle_check.get(action_id, 0):
                self.idle_check[action_id] = now + 60
                try:
                    from .idle_worker import attend
                    moved = attend(self.cfg, self.store, area, action_id, enabled=self.enabled)
                    if moved:
                        print("Idle worker", action_id, moved, file=sys.stderr, flush=True)
                except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
                    print("Idle worker check pending", action_id, fault(error), file=sys.stderr, flush=True)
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
                    print("Worker report pending",action_id,fault(error),file=sys.stderr,flush=True)
            if complete and settled.exists():
                (area/"received-reports").touch(mode=0o600)
