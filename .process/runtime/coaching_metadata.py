"""Collect the registered architect's assessment for a published coaching PR."""
import hashlib
import json
import sys
import time
from pathlib import Path

from .authority import canonical
from .broker import require_capacity
from .coaching_changes import metadata_rules
from .directions import require_released
from .dispatch import Refused,check_epoch,turns_used
from .metadata_correction import architect_identity,merge_correction,split_block
from .plans import read_plan,save_bytes


def assessed_body(packet,report):
    fields = {"pr","head","risk","confidence","rationale","limitations"}
    if (not isinstance(report,dict) or set(report)!=fields or report["pr"]!=packet["pr"] or report["head"]!=packet["head"]
            or not isinstance(report["rationale"],str) or not report["rationale"].strip()
            or not isinstance(report["limitations"],list)
            or any(not isinstance(line,str) or not line.strip() for line in report["limitations"])):
        raise Refused("architect assessment must identify the published head and its evidence limitations")
    rules = metadata_rules()
    evidence = packet["evidence"]
    levels = rules["LEVELS"]
    ceiling = evidence["confidence"]["ceiling"]
    confidence = report["confidence"]
    if (report["risk"] not in levels or levels.index(report["risk"])<levels.index(evidence["risk"]["floor"])
            or confidence not in (*rules["CEILINGS"],"unknown")
            or confidence!="unknown" and (ceiling=="unknown" or rules["CEILINGS"].index(confidence)>rules["CEILINGS"].index(ceiling))):
        raise Refused("architect assessment exceeds the measured confidence or understates the risk")
    before,raw,after = split_block(packet["body"])
    meta = json.loads(raw)
    actor = packet["actor"]
    matches = [row for row in meta["agents"] if row["id"]==actor["id"]]
    if matches and any(matches[0].get(key)!=value for key,value in actor.items()):
        raise Refused("architect identity conflicts with measured attribution")
    if not matches:
        meta["agents"].append(actor)
    for section in ("risk","confidence"):
        record = meta["assessments"][section]
        if record.get("assessor") not in (None,"unknown",actor["id"]):
            raise Refused("architect cannot overwrite another assessor's recorded judgment")
        record.update(assessor=actor["id"],level=report[section])
    meta["assessments"]["risk"]["rationale"] = report["rationale"]
    limitations = meta["assessments"]["confidence"].setdefault("limitations",[])
    limitations.extend(line for line in report["limitations"] if line not in limitations)
    return before+rules["render"]("pr-metadata:",meta)+after


def has_assessment(body,packet,report):
    meta = json.loads(split_block(body)[1])
    if not any(all(agent.get(k)==v for k,v in packet["actor"].items()) for agent in meta.get("agents",[])):
        return False
    sections = meta.get("assessments",{})
    return (all(sections.get(k,{}).get("assessor")==packet["actor"]["id"] and
                sections[k].get("level")==report[k] for k in ("confidence","risk"))
            and sections["risk"].get("rationale")==report["rationale"]
            and set(report["limitations"])<=set(sections["confidence"].get("limitations",[])))


def verify_metadata(packet,action,report,outcome):
    if (outcome!="approved" or (action["inputHead"],action["pr"],action["cause"])!=
            (packet["head"],packet["pr"],packet["slot"])):
        raise Refused("architect assessment differs from its signed assignment")
    return assessed_body(packet,report)


def delivered_assessment(archive,action):
    """(packet, report) of a settled architect turn that delivered a readable assessment, else None: a turn that was
    interrupted, ended idle, was refused or exhausted settles with a disposition and no assessment."""
    if action.get("disposition")!="approved" or not action.get("evidence") or not action.get("assessment"):
        return None
    try:
        packet = json.loads(read_plan(archive,action["evidence"]))
        report = json.loads(read_plan(archive,action["assessment"]))
    except (ValueError,OSError,Refused):
        return None
    return (packet,report) if isinstance(packet,dict) and isinstance(report,dict) else None


BACKOFF = 60
BACKOFF_LIMIT = 1800


def turn_limit(job,tries):
    """How many assessment turns the job may have used so far: `tries` more with each round that was given up."""
    return tries*(job.get("metadataRounds",0)+1)


def clear_undelivered(record,job,action):
    """A settled turn delivered no assessment: forget it (its disposition is kept for the fault line), so the next pass
    assigns a fresh turn, and zero a failure count an older version of the job left behind for the metadata step."""
    changes = dict(metadataAction=None,undelivered=[*(job.get("undelivered") or []),str(action.get("disposition"))])
    if (job.get("tries") or {}).get("metadata"):
        changes["tries"] = dict(job["tries"],metadata=0)
    record(**changes)


def round_spent(state,slot,job,tries,clock,record,say,label):
    """Whether the turns of this round are all used. If so the round is given up: the fault is recorded on the job (it
    stays until a turn delivers, and is read by the place audit and the wait faults), said once when it is recorded, and
    the next round waits BACKOFF seconds, doubling to BACKOFF_LIMIT."""
    rounds = job.get("metadataRounds",0)
    used = len((state.get("stages") or {}).get(slot+"/metadata",[]))
    if used<tries*(rounds+1):
        return False
    wait = min(BACKOFF_LIMIT,BACKOFF*2**rounds)
    at = int(clock())+wait
    count = used-tries*rounds
    why = ", ".join(job.get("undelivered") or ["unknown"])
    if record(metadataRounds=rounds+1,undelivered=[],retryAt=at,
              metadataFault=dict(label=label,round=rounds+1,count=count,dispositions=why,at=at)):
        say(f"Process fault: {label}: {count} assessment turns ended without an assessment: {why}; "
            f"a new round of turns follows in {wait} s")
    return True


def launch_metadata(director,binding,slot,state,pull,measurement,archive,patch,fence,enabled,*,kind="coaching",limit=5):
    """Assign the architect's assessment of the PR a project job of `kind` published (at most `limit` turns)."""
    from .reviewer_launch import deliver_train_review
    spec = director.cfg["targets"]["completion"]
    packet = dict(slot=slot,pr=pull["pr"],head=pull["head"],body=pull["body"],
                  evidence=measurement["evidence"],actor=architect_identity(spec))
    digest = save_bytes(archive,canonical(packet))
    wanted = {"coaching":"coaching-metadata","validator-update":"validator-metadata"}[kind]
    what = "coaching" if kind=="coaching" else "validator update"
    def admit(current,issue,stage,cause,epoch):
        check_epoch(current,epoch)
        job = current["jobs"][slot]
        if (current["owner"]!=state["owner"] or not enabled() or issue is not None or cause!=slot
                or stage!=wanted or job.get("job",kind)!=kind or job["state"]!="checking-publication"
                or (job["published"]["pr"],job["published"]["head"])!=(packet["pr"],packet["head"])):
            raise Refused("coaching metadata requires the current published PR")
        require_released(current,None,stage)
        if job.get("metadataAction"):
            return current["actions"][job["metadataAction"]]
        require_capacity(current,director.broker.capacity)
        attempts = current["stages"].setdefault(slot+"/metadata",[])
        if len(attempts)>=limit:
            raise Refused("coaching metadata reached its five-turn limit" if kind=="coaching"
                          else f"{kind} metadata reached its {limit}-turn limit")
        receipt = hashlib.sha256(canonical([current["project"],stage,digest,len(attempts)+1])).hexdigest()
        action = dict(id=receipt,epoch=epoch,issue=None,stage=stage,cause=cause,ordinal=len(attempts)+1,
                      status="reserved",evidence=digest,inputHead=packet["head"],pr=packet["pr"])
        attempts.append(receipt)
        current["actions"][receipt] = action
        job["metadataAction"] = receipt
        return action
    brief = """Acknowledge your assignment. Read packet.json, changes.patch and the installed PR metadata rubric.
Assess risk and confidence for the published {what} change at the recorded head. Report JSON with pr, head,
risk (R0 through R3), confidence (C0 through C4 or unknown), rationale, and limitations (an array of strings).
Use the measured risk floor and confidence ceiling. Submit with process-worker settle approved /tmp/assessment.json.""".replace("{what}",what)
    return deliver_train_review(director.cfg,director.store,director.broker.capacity,enabled,binding,
                (None,wanted,slot,state["epoch"]),admit,spec,brief,
                {"packet.json":canonical(packet),"changes.patch":patch.encode()},packet["head"],fence,pr=packet["pr"])


def security_evidence(state,slot,review,storage):
    from .task_security import verify_security
    action = state["actions"][review["action"]]
    publication = state["jobs"][slot]["published"]
    if (action["stage"]!="security" or action["slot"]!=slot or action["status"]!="settled"
            or (action["pr"],action["head"])!=(publication["pr"],publication["head"])
            or review["head"]!=action["head"]):
        raise Refused("coaching security evidence differs from its published assignment")
    packet = json.loads(read_plan(storage,action["evidence"]))
    report = json.loads(read_plan(storage,action["assessment"]))
    if packet["slot"]!=slot or review["verdict"]!=report["verdict"]:
        raise Refused("published security review differs from its signed assessment")
    verdict = action["disposition"]
    verify_security(packet,action,report,"revision-required" if verdict=="exhausted" else verdict)
    return action,packet,report


def correction_from_security(state,slot,review,storage,archive):
    from .task_security import LEVELS
    job = state["jobs"][slot]
    action,packet,report = security_evidence(state,slot,review,storage)
    if report["verdict"]!="fail":
        raise Refused("a coaching correction needs a blocking finding")
    findings = [row for row in report["findings"] if LEVELS.index(row["level"])>=LEVELS.index(packet["blockAtLevel"])]
    digest = save_bytes(archive,canonical(dict(slot=slot,pr=action["pr"],head=action["head"],review=review,
                                               findings=findings,scope=job["publishedFiles"])))
    exhausted = [stage for stage in (slot,slot+"/qa",slot+"/security",slot+"/metadata")
                 if turns_used(state,stage)>=5]
    if exhausted or any(row["path"] not in job["publishedFiles"] for row in findings):
        return dict(state="adjudicate-coaching",stopEvidence=digest,securityReview=review)
    checks = [dict(id=digest+"/"+str(i),review=review["review"],head=action["head"],finding=row)
              for i,row in enumerate(findings)]
    return dict(state="correction-required",correctionEvidence=digest,securityReview=None,
                securityRechecks=[*job.get("securityRechecks",[]),*checks],publicationIntent=None,
                correctedTree=None,metadataAction=None,appliedMetadata=None,metadataFault=None,metadataRounds=0,
                undelivered=[],retryAt=0)


def check_publication(director,slot,enabled):
    from .config import project_binding
    from .journal import Conflict
    from .pull_review import _read_metadata,inspect_pull,refresh_attribution,review_checkout,stale_domains
    from .reviewer_launch import run_task_security
    from .task_publication import update_description
    cfg,store = director.cfg,director.store
    tip,state = store.read()
    job = state["jobs"][slot]
    owner = state["owner"]
    if (owner["machine"]!=cfg["machine"] or state["project"]!=cfg["project"] or job["state"]!="checking-publication"
            or not enabled() or job.get("retryAt",0)>time.time()):
        return
    say = lambda text: print(text,file=sys.stderr,flush=True)
    published = job["published"]
    pr,head = published["pr"],published["head"]
    def fence():
        _,live = store.read()
        if (not enabled() or live["epoch"]!=state["epoch"] or live["owner"]!=owner
                or live["jobs"][slot]!=job):
            raise Refused("published coaching checks lost their assignment")
    def record(**changes):
        fence()
        job.update(changes)
        try:
            store.append(tip,state)
        except Conflict:
            return False
        return True
    binding = project_binding(cfg["worktree"])
    if binding["slug"]!=cfg["project"]:
        raise Refused("published coaching checks require the registered repository")
    def read_pull():
        pull = inspect_pull(binding,pr,head,include_body=True)
        if pull["state"] not in {"OPEN","MERGED"} or pull["base"]!=binding["branch"]:
            raise Refused("published coaching PR changed destination or closed without merging")
        return pull
    with review_checkout(binding) as source:
        pull = read_pull()
        measure = lambda: _read_metadata(source,pr,head)
        observed = measure()
        if observed.get("malformed"):
            raise Refused("the hosted coaching PR metadata block is malformed")
        if not observed["current"] or stale_domains(observed):
            fence()
            refresh_attribution(source,pr,head,derived_domains=stale_domains(observed))
            observed = measure()
            if not observed["current"]:
                raise Refused("coaching PR lacks current Git note attribution")
            pull = read_pull()
        intermediate = observed["evidence"]["risk"]["intermediate"]
        requires_security = job["lane"]=="High" or intermediate["verdict"]!="not required"
        security = job.get("securityReview")
        archive = Path(cfg["witness"]).with_suffix(".coaching-evidence")
        storage = Path(cfg["witness"]).with_suffix(".pr-evidence")
        from .review_coverage import from_evidence
        stands = bool(security) and security.get("verdict")=="pass" and from_evidence(observed["evidence"])
        if requires_security and (not security or security.get("head")!=head
                                  or (not stands and (not security.get("base") or security["base"]!=pull.get("baseOid")))):
            result = run_task_security(cfg,store,director.broker.capacity,enabled,binding,state,None,storage,fence,
                                       coaching_slot=slot)
            if result:
                review = result["securityReview"]
                if review["verdict"]=="fail":
                    record(**correction_from_security(state,slot,review,storage,archive))
                else:
                    record(securityReview=review)
            return
        if requires_security and (security["head"]!=head or security["verdict"]!="pass" or intermediate["verdict"]!="passed"):
            raise Refused("published coaching requires an independent security pass at its reviewed head")
        if requires_security and observed["evidence"]["risk"].get("securityReview")=="completed":
            def security_record(body):
                return json.loads(split_block(body)[1])["assessments"]["risk"].get("securityReview")
            if security_record(pull["body"])!="completed":
                fence()
                refresh_attribution(source,pr,head,derived_security=True)
                observed = measure()
                pull = read_pull()
                if security_record(pull["body"])!="completed" or not observed["current"]:
                    raise Refused("published coaching metadata did not record the verified security review")
        if requires_security and job.get("securityRechecks") and pull["unresolved"]:
            from .security_threads import resolve_verified
            action,packet,report = security_evidence(state,slot,security,storage)
            if packet["rechecks"]!=job["securityRechecks"]:
                raise Refused("security recheck must cover the window's previous blocking findings")
            resolve_verified(binding,action,packet,report,pull["unresolved"],fence)
            pull = read_pull()
        receipt = job.get("metadataAction")
        if not receipt:
            if round_spent(state,slot,job,5,time.time,record,say,f"coaching PR #{pr}"):
                return
            report = json.loads(read_plan(archive,job["assessment"]))
            launch_metadata(director,binding,slot,state,pull,observed,archive,report["delivery"]["patch"],fence,enabled,
                            limit=turn_limit(job,5))
            return
        action = state["actions"][receipt]
        if action["status"]!="settled":
            return
        delivered = delivered_assessment(archive,action)
        if delivered is None:
            clear_undelivered(record,job,action)
            return
        packet,report = delivered
        if job.get("metadataFault"):
            record(metadataFault=None,undelivered=[])
            return
        proposed = verify_metadata(packet,action,report,action["disposition"])
        if not job.get("appliedMetadata"):
            current = read_pull()
            revised = merge_correction(current["body"],packet["body"],proposed)
            if revised!=current["body"]:
                fence()
                update_description(binding,pr,revised)
            if read_pull()["body"]!=revised:
                raise Refused("coaching PR metadata differs after publication")
            record(appliedMetadata=action["assessment"])
            return
        signed = has_assessment(pull["body"],packet,report)
        if not signed or not observed["valid"] or not observed["current"] or pull["unresolved"]:
            pending = dict(validation=observed["validationReport"],threads=pull["unresolved"],signedAssessment=signed)
            if job.get("pendingChecks")!=pending:
                record(pendingChecks=pending)
            return
        record(state="assessed",metadataHead=head,pendingChecks={})
