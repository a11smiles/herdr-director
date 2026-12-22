"""Bind a development correction to a specific written criterion/gate and its verified evidence."""

from dataclasses import dataclass
from difflib import unified_diff
import hashlib
import json
import re
import os
import stat
import subprocess
from pathlib import Path
from .plans import read_plan,extract_scope
import tempfile

from .dispatch import Refused, check_epoch, review_receipts
from .journal import Conflict
from .directions import applicable,effective


class ReviewStopped(Refused):
    """The stage needs adjudication before one exact corrected candidate can be reviewed."""


def register_remeasurement(store, machine, request, read_finding, archive):
    """Record an independent, authenticated remeasurement against the exact Governor-returned artifact."""
    issue, head, receipt = request["issue"], request["head"], request["receipt"]
    observed, check = request["observed"], request["check"]
    if not all(isinstance(x,str) and 0 < len(x.strip()) <= 4096 for x in (observed,check)):
        raise Refused("missing current-head measurement")
    for _ in range(8):
        tip, state = store.read()
        if (not state or state["project"] != request["project"] or (state.get("owner") or {}).get("machine") != machine):
            raise Refused("remeasurement requires current project ownership")
        check_epoch(state, request["epoch"])
        task = state.get("tasks",{}).get(str(issue),{})
        stop = task.get("reviewStop") or {}
        if (stop.get("stage") != "conformance" or stop["receipt"] != receipt
                or task.get("stage") != "conformance" or task.get("adjudicatedCandidate") != head
                or task.get("reviewRoute") != "return-for-correction" or candidate(state,issue,"conformance") != head):
            raise Refused("no current Governor return for this head")
        review = state["actions"][receipt]
        finding = read_finding(review)
        if (finding.get("kind") != "criterion-gap" or finding["criterion"] != request["criterion"]
                or finding["criterion"] not in task["criteria"] or finding["expected"].strip() == observed.strip()):
            raise Refused("measurement must demonstrate the original criterion gap")
        measurement = dict(issue=issue,receipt=receipt,head=head,check=check,criterion=finding["criterion"],
                           expected=finding["expected"],observed=observed,kind="criterion-gap")
        data = json.dumps(measurement,sort_keys=True,separators=(",",":")).encode()
        digest = archive(data)
        prior = task.get("currentMeasurement")
        record = dict(head=head,receipt=receipt,digest=digest)
        if prior == record:
            return record
        if prior and prior["head"] == head and prior["receipt"] == receipt:
            raise Refused("measurement already recorded for this return")
        task["currentMeasurement"] = record
        try:
            store.append(tip,state)
            return record
        except Conflict:
            continue
    raise Conflict("measurement journal busy")


def candidate(state, issue, stage):
    task = state["tasks"][str(issue)]
    if stage == "plan":
        return task.get("candidatePlan")
    if stage == "conformance" and task.get("artifact"):
        return state["actions"][task["artifact"]].get("head")
    return None


def record_stop(state, task, action):
    dispute=action.get("dispute")
    if dispute and not dispute.get("dismissed") and action.get("disposition")=="revision-required":
        # The finding was rejected twice on one head with the developer disputing it: the Governor rules, no third lap.
        task["disputeCase"]=dict(state="pending",receipt=action["id"],first=dispute["receipt"],
                                 development=dispute["development"],head=dispute["head"],stage=action["stage"])
    if action["stage"] not in {"plan","conformance","completion"} or not action.get("finding"):
        return
    history = state["stages"][str(action["issue"])+"/"+action["stage"]]
    if action["stage"]=="plan" and action.get("disposition")=="exhausted" and not action.get("reviewAuthorization"):
        task["reviewStop"]=dict(stage=action["stage"],receipt=action["id"],finding=action["finding"])
        task.pop("reviewPermit",None)
        return
    native=state["stages"].get(f"native/{action['issue']}/{action['stage']}",[])
    recent=sorted((state["actions"][key] for key in [*history,*native]
                   if state["actions"][key].get("disposition") in {"approved","revision-required","exhausted"}),
                  key=lambda row:row.get("ordinal",0))[-2:]
    prior_rejection = action["stage"] in task.get("historyBaseline",{}).get("lastRejected",[])
    if (len(recent) == 2 or prior_rejection) and all(a["disposition"] == "revision-required" for a in recent):
        task["reviewStop"] = {"stage":action["stage"], "receipt":action["id"], "finding":action["finding"]}
        task.pop("reviewPermit",None)
        task.pop("reviewRoute",None)
    if (action.get("reviewAuthorization") or {}).get("forward") and action.get("disposition") in {"revision-required","exhausted"}:
        # The process's own forward default permitted this review. Its rejection returns to the lead for another
        # correction; the stage's turn limit, not a scope adjudication, ends the cycle (the last turn settles as
        # exhausted and the Task is already at owner-decision).
        task["reviewStop"] = {"stage":action["stage"],"receipt":action["id"],"finding":action["finding"]}
        for field in ("reviewPermit","reviewRoute","reviewRouteReason"):
            task.pop(field,None)
        return
    if action.get("reviewAuthorization") and action.get("disposition") in {"revision-required","exhausted"}:
        task["reviewStop"] = {"stage":action["stage"],"receipt":action["id"],"finding":action["finding"]}
        task.update(stage="adjudicate-review-scope",scopeReview=dict(issue=action["issue"],stage=action["stage"],
                    receipt=action["id"],predecessor=action["reviewAuthorization"]["stop"]["receipt"],
                    candidate=action["plan"] if action["stage"]=="plan" else action["inputHead"],owner="director"))
        task.pop("reviewPermit",None)


def assign_review(state,action,deadline,*,observed_at=None):
    receipt=action["id"]
    return state.setdefault("reviewAssignments",{}).setdefault(receipt,dict(issue=action["issue"],stage=action["stage"],
                receipt=receipt,candidate=action.get("plan") if action["stage"]=="plan" else action.get("inputHead"),
                finding=action.get("finding"),owner="director",due=action.get("settledAt",observed_at)+deadline))


def current_assignment(state,receipt):
    row=state.get("reviewAssignments",{}).get(receipt)
    if not row:
        return False
    issue=str(row["issue"])
    task=state.get("tasks",{}).get(issue,{})
    history=state["stages"].get(f"{issue}/{row['stage']}",[])
    if (issue in state.get("landedTasks",{}) or task.get("active") or task.get("reviewPermit")
            or not history or history[-1]!=receipt):
        return False
    return (task.get("stage")=="owner-decision" or
            (task.get("stage") in {row["stage"],"adjudicate-review-scope"}
             and (task.get("reviewStop") or {}).get("receipt")==receipt))


def accept_scope_review(store,owner,epoch,receipt):
    for _ in range(8):
        tip,state=store.read()
        check_epoch(state,epoch)
        action=state["actions"].get(receipt,{})
        task=state.get("tasks",{}).get(str(action.get("issue")),{})
        scoped=task.get("scopeReview",{})
        standard=state.get("reviewAssignments",{}).get(receipt,{})
        assignment=scoped if scoped.get("receipt")==receipt and task.get("stage")=="adjudicate-review-scope" else standard
        active=current_assignment(state,receipt)
        if state["owner"]!=owner or not assignment or not (active or assignment is scoped):
            raise Refused("scope assignment belongs to another review or Director")
        if assignment.get("acceptedBy"):
            return assignment
        assignment["acceptedBy"]=dict(owner,epoch=epoch)
        if standard:
            standard["acceptedBy"]=assignment["acceptedBy"]
        try:
            store.append(tip,state)
            return assignment
        except Conflict:
            continue
    raise Conflict("scope assignment acknowledgment needs reconciliation")


def spend_review_permission(state, issue, stage):
    task = state["tasks"][str(issue)]
    stop = task.get("reviewStop")
    if not stop or stop["stage"] != stage:
        return
    expected = {"receipt":stop["receipt"], "candidate":candidate(state,issue,stage)}
    if not expected["candidate"] or task.get("reviewPermit") != expected:
        raise ReviewStopped(f"{stage} stopped after two rejected reviews; adjudication required")
    if stop.get("sourceIssue"):
        task["handledSplitReview"]=stop["receipt"]
    del task["reviewPermit"]
    del task["reviewStop"]


def apply_review_ruling(store, machine, epoch, packet, result,*,direction_ids=None):
    """Consume an already verified Governor ruling only for the review receipt and candidate it names."""
    if result.get("route") != "implement" or result.get("choice") != "review-corrected-candidate":
        return
    for _ in range(8):
        tip, state = store.read()
        if (not state or state["project"] != packet["project"]
                or (state.get("owner") or {}).get("machine") != machine):
            raise Refused("review adjudication belongs to another broker")
        check_epoch(state,epoch)
        issue = packet["issue"]
        if direction_ids is not None and direction_ids!=[row["id"] for row in applicable(state,issue,packet["action"])]:
            return
        task = state.get("tasks",{}).get(str(issue),{})
        ruling_id=packet["action"] if not direction_ids else packet["action"]+"/"+packet["measurement"]
        if ruling_id in task.get("reviewRulings", []):
            return
        stop = task.get("reviewStop")
        if not stop or task["stage"] != stop["stage"]:
            raise Refused("no matching stopped review")
        digest = candidate(state,issue,stop["stage"])
        expected = f"review/{stop['stage']}/{stop['receipt']}/{digest}"
        if (not digest or packet["action"] != expected or result["action"] != expected
                or result["criterion"] not in task["criteria"]):
            raise Refused("ruling does not authorize this candidate")
        if stop.get("sourceIssue"):
            evidence=json.loads(packet.get("evidence") or "{}")
            if (evidence.get("sourceReceipt")!=stop["receipt"] or result["criterion"] not in evidence.get("priorWork",{})
                    or "review-corrected-candidate" not in packet.get("options",[])):
                raise Refused("split review requires changed evidence for the original named finding")
        if stop["stage"]=="conformance":
            evidence=json.loads(packet.get("evidence") or "{}")
            if (evidence.get("correctedHead")!=digest or evidence.get("reviewedHead")!=state["actions"][stop["receipt"]]["inputHead"]
                    or not evidence.get("correctiveDiff") or "review-corrected-candidate" not in packet.get("options",[])):
                raise Refused("conformance review requires a measured correction at this head")
        task["reviewPermit"] = {"receipt":stop["receipt"], "candidate":digest}
        if not stop.get("sourceIssue"):
            # A rejection of the review the Governor permits returns to the lead for another correction, like the
            # process's own forward default: no scope adjudication waits on the Director.
            task["forwardPermit"] = stop["receipt"]
        task.setdefault("reviewRulings",[]).append(ruling_id)
        try:
            store.append(tip,state)
            return
        except Conflict:
            continue
    raise Conflict("review adjudication journal busy")


def measured_diff(repository,base,head,limit,*,alternate=None):
    command=["git","--no-replace-objects","-C",repository,"diff","--no-ext-diff","--no-textconv","--no-renames"]
    env=None
    if alternate:
        objects=subprocess.check_output(["git","-C",alternate,"rev-parse","--path-format=absolute","--git-path","objects"],
                                        text=True,timeout=30).strip()
        if os.pathsep in objects or not Path(objects).is_absolute():
            raise Refused("invalid path to verified predecessor objects")
        env=dict(os.environ,GIT_ALTERNATE_OBJECT_DIRECTORIES=objects)
        if subprocess.run(["git","--no-replace-objects","-C",repository,"cat-file","-e",base+"^{commit}"],
                          env=env,capture_output=True,timeout=30).returncode:
            return None,0,b""
    paths=subprocess.check_output([*command,"--name-only","-z",base,head,"--"],timeout=60,env=env)
    with tempfile.TemporaryFile() as diff:
        subprocess.run([*command,base,head,"--"],stdout=diff,stderr=subprocess.DEVNULL,check=True,timeout=60,env=env)
        size=diff.tell()
        if size>limit:
            return None,size,paths
        diff.seek(0)
        return diff.read().decode(errors="replace"),size,paths


def open_rejections(state,issue,stage,*,approved_plan=None,current=None):
    """The receipts of this stage's rejections that no later approval has answered, oldest first. The history a
    revised plan's reviewer is given and the resolutions its approval owes are both this list, so the gate never
    asks for a reference the grant did not carry. A turn that ended without a verdict hides nothing."""
    found=[]
    for key,prior in reversed(review_receipts(state,issue,stage)):
        if key==current:
            continue
        if (prior.get("disposition") not in {"revision-required","exhausted"} or not prior.get("finding")
                or (stage=="conformance" and prior.get("plan")!=approved_plan)):
            break
        found.append(key)
    return found[::-1]


def rejected_sequence(state,issue,stage,plans,load_finding,*,approved_plan=None,current=None):
    sequence=[]
    for key in open_rejections(state,issue,stage,approved_plan=approved_plan,current=current):
        prior=state["actions"][key]
        entry=dict(receipt=key,finding=load_finding(prior))
        if stage=="plan":
            entry.update(plan=prior["plan"],reviewedPlan=read_plan(plans,prior["plan"]).decode())
            entry["references"]=finding_references(key,entry["finding"])
        else:
            entry["head"]=prior["inputHead"]
        sequence.append(entry)
    return sequence


def finding_references(receipt,finding):
    entries=finding["findings"] if finding.get("kind")=="plan-findings" else [finding]
    return [f"{receipt}/{index}" for index in range(1,len(entries)+1)]


def last_authoritative_review(state,action,load_finding):
    stage=action["stage"]
    issue=action["issue"]
    for receipt in reversed(state["stages"].get(f"{issue}/{stage}",[])):
        prior=state["actions"][receipt]
        if (prior["ordinal"]>=action["ordinal"] or prior.get("disposition") not in
                {"approved","revision-required","exhausted"}):
            continue
        result=dict(receipt=receipt,stage=stage,ordinal=prior["ordinal"],result=prior["disposition"],
                    candidate=prior.get("plan") if stage=="plan" else prior.get("inputHead"))
        if prior.get("finding"):
            result["finding"]=load_finding(prior)
        return result
    if stage=="plan":
        return state.get("planHistory",{}).get(str(issue),{}).get("latest")


def revision_evidence(history, current, criteria):
    """Compare the archived premise and its shared definitions with the actual resubmission."""
    result=[]
    for review in history:
        previous=review.get("reviewedPlan")
        if previous is None:
            continue  # A split grant contains only the parent's assigned findings.
        entries=review["finding"].get("findings",[review["finding"]])
        for reference,entry in zip(review["references"],entries):
            if entry.get("kind")=="criterion-gap":
                criterion=entry["criterion"]
                before=criterion_work(previous,criteria,criterion)
                after=criterion_work(current,criteria,criterion)
            elif entry.get("kind")=="extra-step":
                step=entry["step"]
                before=step if step in review_steps(previous,criteria) else ""
                after=step if step in review_steps(current,criteria) else ""
            else:
                continue
            result.append(dict(reference=reference,previous=review["plan"],changed=before!=after,
                               difference=list(unified_diff(before.splitlines(),after.splitlines(),lineterm=""))))
    return result


def scoped_prior(stop,verdict):
    entries=verdict["findings"] if verdict.get("kind")=="plan-findings" else [verdict]
    indexed=dict(zip(finding_references(stop["receipt"],verdict),entries))
    if any(ref not in indexed for ref in stop["references"]):
        raise Refused("split references differ from the prior authenticated verdict")
    return dict(receipt=stop["receipt"],sourceIssue=stop["sourceIssue"],references=stop["references"],
                finding=dict(kind="plan-findings",findings=[indexed[ref] for ref in stop["references"]]))


def split_reviews(stop,load):
    """Preserve each finding's original receipt even when a later verdict names another criterion."""
    groups={}
    for reference in stop["references"]:
        key=reference.rsplit("/",1)[0]
        groups.setdefault(key,[]).append(reference)
    return [scoped_prior(dict(stop,receipt=key,references=refs),load(key)) for key,refs in groups.items()]


def criterion_work(plan,criteria,criterion):
    number=criteria.index(criterion)+1
    match=re.search(rf"^#{{1,2}}\s+Criterion\s+{number}\b[^\n]*\n(.*?)(?=^#{{1,2}}\s|\Z)",plan,re.M|re.S|re.I)
    if not match:
        raise Refused("the reviewed plan lacks the finding's named criterion")
    lines=re.sub(r"^\s*>+ ?", "",match.group(1),flags=re.M)
    work=" ".join(lines.replace(criterion,"",1).split())
    # Shared operations may be defined once and referenced from a criterion.
    for section in re.finditer(r"^#{1,2}\s+([^\n]+)\n(.*?)(?=^#{1,2}\s|\Z)",plan,re.M|re.S):
        title=section.group(1).strip()
        if title.casefold()=="scope" or re.match(r"criterion\s+\d",title,re.I):
            continue
        anchor="#"+re.sub(r"[^\w-]","",title.lower().replace(" ","-"))
        if title.casefold() in work.casefold() or anchor in work:
            work+=" "+" ".join(section.group(2).split())
    return work


def inherited_history(state,stop,affected,load_finding):
    result=[]
    visited=set()
    while stop and stop.get("sourceIssue"):
        issue=stop["sourceIssue"]
        stage=stop["stage"]
        if issue in visited:
            raise Refused("review history contains a split cycle")
        visited.add(issue)
        rows=[]
        for key in state["stages"].get(f"{issue}/{stage}",[]):
            action=state["actions"][key]
            if action.get("finding"):
                verdict=load_finding(action)
                entries=verdict["findings"] if verdict.get("kind")=="plan-findings" else [verdict]
                for ref,entry in zip(finding_references(key,verdict),entries):
                    if entry.get("criterion") in affected:
                        rows.append(dict(reference=ref,issue=issue,ordinal=action.get("ordinal"),finding=entry))
            if key==stop["receipt"]:
                break
        result=rows+result
        stop=state.get("splitReviewStops",{}).get(str(issue))
    return result


def verify_plan_resolutions(action,report,prior_finding):
    expected={ref for key in action["priorPlanReviews"] for ref in finding_references(key,prior_finding(key))}
    expected.update(action.get("inheritedPlanReferences",[]))
    if not isinstance(report,dict) or set(report)!={"plan","resolutions"} or report["plan"]!=action["plan"]:
        raise Refused("resolution evidence belongs to a different plan")
    rows=report["resolutions"]
    if not isinstance(rows,list) or len(rows)!=len(expected):
        raise Refused("resolve every prior finding on the current plan")
    for row in rows:
        if (not isinstance(row,dict) or set(row)!={"reference","evidence"} or not isinstance(row["reference"],str)
                or row["reference"] not in expected or not isinstance(row["evidence"],str) or not row["evidence"].strip()):
            raise Refused("each resolution requires its original reference and observed proof")
        expected.remove(row["reference"])


def handoff_scope(plans, state, action, *, read=read_plan, extract=extract_scope):
    """The files a developer's turn may change by its plan: the scope of the plan the turn was reserved under. The
    receipt admits a head by it, and a stopped review judges the corrective diff of that head by it."""
    return extract(read(plans, action["plan"]).decode(), state["tasks"][str(action["issue"])]["criteria"])


def stopped_review_case(cfg, state, issue, finding_file, artifact_source,*,inspect=False):
    task = state["tasks"][str(issue)]
    stop = task.get("reviewStop")
    scope_inspection=inspect and task["stage"] in {"adjudicate-review-scope","await-split-delivery","owner-decision"}
    if not stop or (task["stage"]!=stop["stage"] and not scope_inspection) or task.get("reviewPermit") and not inspect:
        return None
    action = state["actions"][stop["receipt"]]
    stage = stop["stage"]
    review = action["plan"] if stage == "plan" else action["inputHead"]
    corrected = candidate(state,issue,stage)
    if not corrected or corrected == review and not inspect:
        return None
    operation=f"review/{stage}/{stop['receipt']}/{corrected}"
    direction_ids=[item["id"] for item in applicable(state,issue,operation)]
    if not inspect and task.get("adjudicatedCandidate")==corrected and task.get("reviewDirectionIds",[])==direction_ids:
        return None
    plans = Path(cfg["witness"]).with_suffix(".plans")
    report = finding_file(action).read_bytes()
    if hashlib.sha256(report).hexdigest() != stop["finding"]:
        raise Refused("adjudication review evidence changed")
    facts = {"finding":json.loads(report),"reviewedPlan":read_plan(plans,action["plan"]).decode()}
    if direction_ids:
        facts["ownerDirections"]=effective(cfg,state,issue,operation)
    risk = cfg.get("taskSources",{}).get(str(issue),{}).get("implementationRisk","unknown")
    options=["review-corrected-candidate","return-for-correction"]
    def load_finding(prior):
        data=finding_file(prior).read_bytes()
        if hashlib.sha256(data).hexdigest()!=prior["finding"]:
            raise Refused("prior review finding differs from its receipt")
        return json.loads(data)
    facts["sequence"]=rejected_sequence(state,issue,stage,plans,load_finding,approved_plan=action["plan"])
    if stage == "plan":
        facts["correctedPlan"] = read_plan(plans,corrected).decode()
    else:
        repo = artifact_source(cfg,state,issue)["repository"]
        facts.update(reviewedHead=review,correctedHead=corrected)
        # Git runs only in the broker-verified artifact, never a worker-writable checkout.
        alternate=artifact_source(cfg,state,stop["sourceIssue"])["repository"] if stop.get("sourceIssue") else None
        patch,size,names=measured_diff(repo,review,corrected,100000,alternate=alternate)
        made=state["actions"].get(task.get("artifact") or "") or {}
        if stop.get("sourceIssue"):
            scope=extract_scope(read_plan(plans,task["approvedPlan"]).decode(),task["criteria"])
        elif made.get("head")==corrected and made.get("plan"):
            # The corrected head was received under the plan of its own turn. A scope widened after the review
            # stopped is the scope of this correction: the reviewed plan's list would refuse what the receipt admitted.
            scope=[*handoff_scope(plans,state,made),*(made.get("outOfPlan") or [])]
        else:
            scope=extract_scope(facts["reviewedPlan"],task["criteria"])
        scope={p.encode() for p in scope}
        if patch is None:
            facts["evidenceLimit"]=("Verified predecessor commit is unavailable for comparison." if alternate and not size
                                    else "Corrective diff exceeds the Governor packet limit.")
            risk="insufficient-evidence"
            options=["return-for-correction"]
        else:
            facts["correctiveDiff"]=patch
            if not names or set(names.rstrip(b"\0").split(b"\0"))-scope:
                options=["return-for-correction"]
        budget=max(0,100000-size)
        for before,after in zip(facts["sequence"],facts["sequence"][1:]):
            change,length,_=measured_diff(repo,before["head"],after["head"],budget)
            after["attemptedCorrection"]=change
            if change is None:
                facts["evidenceLimit"]="Earlier correction exceeds the Governor packet limit."
                risk="insufficient-evidence"
                options=["return-for-correction"]
            budget=max(0,budget-length)
    if stop.get("sourceIssue"):
        groups=split_reviews(stop,lambda key:load_finding(state["actions"][key]))
        source=state["tasks"][str(stop["sourceIssue"])]
        entries=[entry for group in groups for entry in group["finding"]["findings"]]
        affected={entry["criterion"] for entry in entries}
        if not affected.issubset(task["criteria"]):
            raise Refused("split would introduce an unrelated review finding")
        original=facts.pop("reviewedPlan")
        facts["sourceReceipt"]=stop["receipt"]
        facts["sourceHistory"]=inherited_history(state,stop,affected,load_finding)
        facts["finding"]=dict(kind="plan-findings",findings=entries)
        facts["sequence"][:0]=groups
        facts["priorWork"]={criterion:criterion_work(original,source["criteria"],criterion) for criterion in sorted(affected)}
        if stage=="plan":
            facts["changedPremises"]={criterion:criterion_work(facts["correctedPlan"],task["criteria"],criterion)
                                      for criterion in sorted(affected)}
            premises={}
            for group in groups:
                prior_action=state["actions"][group["receipt"]]
                prior_plan=read_plan(plans,prior_action["plan"]).decode()
                prior_criteria=state["tasks"][str(prior_action["issue"])]["criteria"]
                for reference,entry in zip(group["references"],group["finding"]["findings"]):
                    criterion=entry["criterion"]
                    premises[reference]=criterion_work(prior_plan,prior_criteria,criterion)
                    if premises[reference]==facts["changedPremises"][criterion]:
                        options=["return-for-correction"]
            facts["originalPremises"]=premises
    facts = json.dumps(facts,sort_keys=True,ensure_ascii=False)
    return dict(project=cfg["project"],issue=issue,action=operation,
        risk=risk, category="implementation",
        options=options,nextActors=["reviewer","architect"],
        criteria=sorted(affected) if stop.get("sourceIssue") else task["criteria"],
        evidence=facts,measurement=hashlib.sha256(facts.encode()).hexdigest())


@dataclass(frozen=True)
class Correction:
    criterion: str
    head: str
    evidence: str
    expected: str
    observed: str

    def identity(self):
        # Independent of the reviewer's label, terminal, clock and PR head.
        return hashlib.sha256(
            json.dumps([self.criterion, self.evidence], separators=(",", ":")).encode()
        ).hexdigest()


def correction_action(
    correction, *, active_head, allowed_criteria, authorized_ids, resolved_ids
):
    if correction.head != active_head or not re.fullmatch(
        r"[0-9a-f]{40}|[0-9a-f]{64}", active_head
    ):
        raise Refused("correction does not match the verified head")
    if correction.criterion not in allowed_criteria:
        raise Refused("finding outside written criteria or delivery gates")
    if not re.fullmatch(r"[0-9a-f]{64}", correction.evidence):
        raise Refused("missing evidence digest")
    if (
        not correction.expected.strip()
        or not correction.observed.strip()
        or correction.expected == correction.observed
    ):
        raise Refused("a demonstrated discrepancy is required")
    action = correction.identity()
    if action in resolved_ids or action not in authorized_ids:
        raise Refused("correction resolved or lacks authority")
    return action


def review_steps(plan,criteria):
    """Return quotable plan entries for both the worker grant and broker receipt check."""
    text=plan
    for criterion in criteria:
        text=text.replace(criterion,"")
    entries=set()
    for line in text.splitlines():
        line=line.strip()
        if not line or re.match(r"^(?:>|#{1,6}\s+(?:Criterion\s+\d+\b|Scope\s*$))",line,re.I):
            continue
        entry=re.sub(r"^(?:#{1,6}|[-*+]|\d+[.)])\s+","",line)
        for part in [line,entry,*re.split(r"(?<=[.!?;])\s+",entry)]:
            if part.strip("` .!?;"):
                entries.update((part,part.strip("`"),part.rstrip(".!?;")))
    return sorted(entries)


FINDING_ROWS,FINDING_TEXT=20,300


def finding_rows(finding):
    """What the journal keeps of a review's findings with its settlement: each one's number (its id is
    `<review>/<number>`), kind and its criterion and observation, cut to a bounded length. A rule that judges an
    earlier review reads these; the whole finding stays in the evidence store."""
    entries=finding.get("findings") if isinstance(finding,dict) and finding.get("kind")=="plan-findings" else [finding]
    cut=lambda value:str(value)[:FINDING_TEXT]
    return [dict(number=number,kind=cut(entry.get("kind","")),**{name:cut(entry[name]) for name in ("criterion","observed") if entry.get(name)})
            for number,entry in enumerate(entries[:FINDING_ROWS],1) if isinstance(entry,dict)]


def retain_finding(area, digest, criteria, plan,*,stage=None,prior_findings=None):
    if not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}",digest):
        raise Refused("invalid review evidence identity")
    fd = os.open(area/"outbox"/(digest+".finding"),os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as file:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Refused("review evidence must be a regular file")
        data = file.read(32769)
    if len(data) > 32768 or hashlib.sha256(data).hexdigest() != digest:
        raise Refused("review evidence differs from the signed decision")
    finding = json.loads(data)
    if isinstance(finding,dict) and finding.get("kind")=="plan-findings":
        entries=finding.get("findings")
        fields={"kind","findings","origins"} if prior_findings else {"kind","findings"}
        if prior_findings and "resolutions" in finding:
            fields.add("resolutions")
        if stage!="plan" or set(finding)!=fields or not isinstance(entries,list) or not entries:
            raise Refused("multiple findings require a plan review")
    else:
        entries=[finding]
    for entry in entries:
        if isinstance(entry,dict) and "proof" in entry and stage not in {"qa","conformance"}:
            raise Refused("a proof request applies to an implementation under an approved plan")
        validate_finding(entry,criteria,plan)
    if prior_findings:
        origins=finding.get("origins")
        if not isinstance(origins,list) or len(origins)!=len(entries):
            raise Refused("classify each revised finding")
        for entry,origin in zip(entries,origins):
            if not isinstance(origin,str):
                raise Refused("invalid revised finding origin")
            field="criterion" if entry["kind"]=="criterion-gap" else "step"
            prior=prior_findings.get(origin,{})
            if origin in ("introduced","missed") and entry in prior_findings.values():
                raise Refused("a repeated finding must keep its original reference")
            if origin not in ("introduced","missed") and (prior.get("kind")!=entry["kind"] or prior.get(field)!=entry[field]):
                raise Refused("use the matching original finding reference, introduced or missed")
        resolutions=finding.get("resolutions",[])
        if not isinstance(resolutions,list):
            raise Refused("partial resolutions must be a list")
        available=set(prior_findings)-set(origins)
        for row in resolutions:
            if (not isinstance(row,dict) or set(row)!={"reference","evidence"} or not isinstance(row["reference"],str)
                    or row["reference"] not in available or not isinstance(row["evidence"],str) or not row["evidence"].strip()):
                raise Refused("a cleared finding needs its distinct original reference and measured correction")
            available.remove(row["reference"])
    if len({json.dumps(entry,sort_keys=True) for entry in entries})!=len(entries):
        raise Refused("duplicate finding in the same plan verdict")
    with tempfile.NamedTemporaryFile(dir=area,delete=False) as record:
        temp = Path(record.name)
        try:
            record.write(data)
            record.flush()
            os.fsync(record.fileno())
            os.replace(temp,area/("finding-"+digest))
        finally:
            temp.unlink(missing_ok=True)


def validate_finding(finding,criteria,plan):
    if not isinstance(finding,dict):
        raise Refused("invalid review evidence")
    kind = finding.get("kind")
    name = "criterion" if kind == "criterion-gap" else "step"
    fields={"kind",name,"expected","observed"}
    if kind=="criterion-gap" and "proof" in finding:
        fields.add("proof")
    if (set(finding) != fields
            or not all(isinstance(v,str) and v.strip() for v in finding.values())
            or finding["expected"].strip() == finding["observed"].strip()):
        raise Refused("review finding needs distinct expected and observed results")
    if kind == "criterion-gap":
        if finding[name] not in criteria:
            raise Refused("finding exceeds written criteria")
    elif kind != "extra-step" or finding[name] not in review_steps(plan,criteria):
        raise Refused("finding must name the exact extra step to remove")
