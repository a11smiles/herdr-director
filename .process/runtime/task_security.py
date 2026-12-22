"""Bind an intermediate security review to the task, published commit and configured risk policy."""
import hashlib
import json
from pathlib import PurePosixPath
import subprocess

from .authority import canonical
from .dispatch import Refused, check_epoch, owner_turns, refunded_turns, reserve, turns_used
from .plans import extract_scope,read_plan,save_bytes
from .tracker import query


LEVELS = ("R0","R1","R2","R3")


def security_correction(state,issue,storage,plans):
    task=state["tasks"][str(issue)]
    review=task["securityReview"]
    action=state["actions"][review["action"]]
    head=task["publication"]["head"]
    if (action["stage"]!="security" or action["status"]!="settled" or action["issue"]!=issue
            or action["pr"]!=task["publication"]["pr"] or action["head"]!=head or review["head"]!=head
            or review["verdict"]!="fail" or action["disposition"] not in {"exhausted","revision-required"}
            or state["actions"][task["artifact"]]["head"]!=head):
        raise Refused("security correction requires the published artifact and its settled failing review")
    packet=json.loads(read_plan(storage,action["evidence"]))
    report=json.loads(read_plan(storage,action["assessment"]))
    verify_security(packet,action,report,"revision-required")
    findings=[row for row in report["findings"] if LEVELS.index(row["level"])>=LEVELS.index(packet["blockAtLevel"])]
    scope=extract_scope(read_plan(plans,task["approvedPlan"]).decode(),task["criteria"])
    digest=save_bytes(storage,canonical(dict(gate="security",issue=issue,pr=action["pr"],head=head,
                                            receipt=review["action"],review=review["review"],findings=findings,scope=scope)))
    remaining=task.get("historyBaseline",{}).get("remaining",{})
    # A stage is spent by the count that admits its turns (dispatch.exhausted_stages): the turns its owner or a ruling added
    # and the ones lost to a fault of the process stand in it. Counted bare, a Task whose stages were given turns reads as
    # spent for ever, and the ruling that gives turns can change nothing.
    exhausted=[stage for stage in ("development","conformance","qa","completion","security")
               if turns_used(state,f"{issue}/{stage}")>=remaining.get(stage,5)+owner_turns(state,issue,stage)+refunded_turns(state,issue,stage)]
    if exhausted or action["disposition"]=="exhausted" or any(row["path"] not in scope for row in findings):
        return dict(stage="adjudicate-delivery-gate",gateDecision=dict(gate="security",receipt=review["action"],head=head,digest=digest,
                    reason="stage limit" if exhausted or action["disposition"]=="exhausted" else "blocking finding outside approved paths",
                    exhausted=exhausted))
    if digest in task["resolved"]:
        raise Refused("the same security correction already has a completed handoff")
    return dict(stage="development",gateCorrection=dict(head=head,digest=digest),correction=digest)


def assigned(state,slot,head,base):
    """The security turns of this head on this base, oldest first. A launch that never reached a reviewer left no
    assessment: it is no review of the head, for the launch and for the admission of the next one alike."""
    return [row for row in (state["actions"][key] for key in state.get("stages",{}).get(f"{slot}/security",[]))
            if row.get("head")==head and row.get("reviewBase")==base and row.get("disposition")!="not-delivered"]


def passed_before(state,slot,head,base):
    """The approved security review of this head on an earlier base, when the default branch is all that moved since."""
    rows=[row for row in (state["actions"][key] for key in state.get("stages",{}).get(f"{slot}/security",[]))
          if row.get("head")==head and row.get("status")=="settled" and row.get("disposition")=="approved"
          and row.get("reviewBase") and row["reviewBase"]!=base]
    return dict(review=rows[-1]["id"],base=rows[-1]["reviewBase"]) if rows else None


def standing(state,slot,head):
    """The newest approved security review of this head, whatever base it was made on. It stands for the head when the
    train's principal review covers the PR (review_coverage); it is published as it is and not made again."""
    rows=[row for row in (state["actions"][key] for key in state.get("stages",{}).get(f"{slot}/security",[]))
          if row.get("head")==head and row.get("status")=="settled" and row.get("disposition")=="approved"
          and row.get("assessment")]
    return rows[-1] if rows else None


def admit_security(state,issue,stage,cause,epoch,*,packet,evidence):
    task = state["tasks"][str(issue)]
    pr,head = packet["pr"],packet["head"]
    if (task["stage"]!="verify-task-completion" or task.get("active") or
            (task.get("completionCheck") or {}).get("next")!="review-task-security" or
            task["publication"]["pr"]!=pr or task["publication"]["head"]!=head or packet["issue"]!=issue
            or stage!="security" or cause!="security/"+evidence):
        raise Refused("security assignment differs from the published Task")
    if any(record["cause"]!=cause for record in assigned(state,issue,head,packet["base"])):
        raise Refused("the published head already has a security assignment")
    action = reserve(state,issue,stage,cause,epoch,verified_delivery_head=True,relaunch=True,
                     base_move=passed_before(state,issue,head,packet["base"]))
    if "evidence" not in action:
        action.update(pr=pr,head=head,evidence=evidence,reviewBase=packet["base"])
    return action


def admit_adopted_security(state,issue,stage,cause,epoch,*,packet,evidence):
    """Reserve the security review an existing PR still owes before its completion can be verified."""
    entry = state.get("migrationInventory",{}).get(str(issue),{})
    from .migration_completion import owed_security
    pr,head = packet["pr"],packet["head"]
    if (str(issue) in state.get("tasks",{}) or not owed_security(entry)
            or (entry.get("pr"),entry.get("head"))!=(pr,head) or packet["issue"]!=issue
            or stage!="security" or cause!="security/"+evidence):
        raise Refused("security assignment differs from the registered existing PR")
    if any(record["cause"]!=cause for record in assigned(state,issue,head,packet["base"])):
        raise Refused("the existing PR head already has a security assignment")
    action = reserve(state,issue,stage,cause,epoch,verified_delivery_head=True,existing_security=True,
                     base_move=passed_before(state,issue,head,packet["base"]))
    if "evidence" not in action:
        action.update(pr=pr,head=head,evidence=evidence,reviewBase=packet["base"])
    return action


def admit_coaching_security(state,issue,stage,cause,epoch,*,packet,evidence,kind="coaching",limit=5):
    """Reserve the security review of a published pull request owned by a project job of `kind`, at most `limit` turns."""
    from .directions import require_released
    check_epoch(state,epoch)
    slot = packet["slot"]
    job = state.get("jobs",{}).get(slot,{})
    publication = job.get("published",{})
    if (job.get("job")!=kind or job.get("state")!="checking-publication" or issue is not None
            or packet["issue"] is not None or stage!="security" or cause!="security/"+evidence
            or (publication.get("pr"),publication.get("head"))!=(packet["pr"],packet["head"])):
        raise Refused("coaching security requires the published coaching PR and exact head" if kind=="coaching"
                      else f"{kind} security requires the published PR and exact head")
    require_released(state,None,stage)
    attempts = state["stages"].setdefault(slot+"/security",[])
    for prior in assigned(state,slot,packet["head"],packet["base"]):
        if prior["evidence"]!=evidence:
            raise Refused("the coaching head already has a different security assignment")
        return prior
    if len(attempts)>=limit:
        raise Refused("coaching security reached its five-turn limit" if kind=="coaching"
                      else f"{kind} security reached its {limit}-turn limit")
    receipt = hashlib.sha256(canonical([state["project"],slot,stage,evidence])).hexdigest()
    action = dict(id=receipt,epoch=epoch,issue=None,stage=stage,cause=cause,ordinal=len(attempts)+1,
                  status="reserved",evidence=evidence,head=packet["head"],pr=packet["pr"],slot=slot,reviewBase=packet["base"])
    if packet.get("patch"):
        action["patch"] = packet["patch"]["sha256"]
    attempts.append(receipt)
    state["actions"][receipt] = action
    return action


def verify_security(packet,action,report,outcome):
    identity = ("issue","pr","head","evidence")
    required={*identity,"verdict","findings"}
    if packet.get("rechecks"):
        required.add("rechecks")
    if (not isinstance(report,dict) or set(report)!=required
            or any(report[k]!=action[k] for k in identity)
            or any(report[k]!=packet[k] for k in ("issue","pr","head"))):
        raise Refused("security assessment must identify its assigned Task, PR, head and evidence")
    findings = report["findings"]
    if not isinstance(findings,list):
        raise Refused("security findings must be a list")
    for row in findings:
        if (not isinstance(row,dict) or set(row)!={"level","path","line","body"} or row["level"] not in LEVELS
                or not isinstance(row["path"],str) or not row["path"] or PurePosixPath(row["path"]).is_absolute()
                or ".." in PurePosixPath(row["path"]).parts or type(row["line"])!=int or row["line"]<1
                or not isinstance(row["body"],str) or not row["body"].strip()):
            raise Refused("each security finding needs its risk level, relative path, head line and explanation")
    blocked = any(LEVELS.index(row["level"])>=LEVELS.index(packet["blockAtLevel"]) for row in findings)
    if packet.get("rechecks"):
        results=report["rechecks"]
        if (not isinstance(results,list) or len(results)!=len(packet["rechecks"])
                or any(not isinstance(row,dict) or set(row)!={"id","fixed","evidence"} or row["id"]!=prior["id"]
                       or type(row["fixed"])!=bool or not isinstance(row["evidence"],str) or not row["evidence"].strip()
                       for row,prior in zip(results,packet["rechecks"]))):
            raise Refused("each prior blocking security finding requires its exact recheck and evidence")
        if any(not row["fixed"] for row in results) and not blocked:
            raise Refused("an unresolved blocking finding requires a current blocking finding")
    if (outcome,report["verdict"])!=(("revision-required","fail") if blocked else ("approved","pass")):
        raise Refused("security verdict differs from the configured blocking risk level")


def prior_security_findings(state,issue,storage,*,tolerant=False):
    """The blocking findings of earlier heads that the next security review rechecks. Evidence that belongs to another Task,
    pull request or development head is refused. A caller that runs every pass (`tolerant`) must not repeat that refusal
    with nobody acting: evidence of another Task or pull request is left out, and a development that started from a later
    head than the one its security review judged (its base was merged in first) answered the same findings, which are
    rechecked on the head they were made on."""
    task=state["tasks"][str(issue)]
    publication=task["publication"]
    result=[]
    for key in state.get("stages",{}).get(f"{issue}/development",[]):
        dev=state["actions"][key]
        if not dev.get("gateEvidence") or dev.get("disposition")!="approved":
            continue
        correction=json.loads(read_plan(storage,dev["gateEvidence"]))
        if correction["gate"]!="security" or correction["head"]==publication["head"]:
            continue
        if correction["issue"]!=issue or correction["pr"]!=publication["pr"]:
            if tolerant:
                continue
            raise Refused("security thread evidence belongs to another correction")
        if correction["head"]!=dev["inputHead"] and not tolerant:
            raise Refused("security thread evidence belongs to another correction")
        for index,row in enumerate(correction["findings"]):
            result.append(dict(id=dev["gateEvidence"]+"/"+str(index),review=correction["review"],
                               head=correction["head"],finding=row))
    return result


def publish_security(binding,action,report,model,fence,*,harness="codex",read=query,run=subprocess.run):
    endpoint = f'repos/{binding["slug"]}/pulls/{action["pr"]}'
    marker = dict(level="intermediate",assessor=harness+":"+model,verdict=report["verdict"])
    body = "<!-- security-review: "+json.dumps(marker)+" -->\n<!-- process-assessment: "+action["assessment"]+" -->"
    caller = read(["api","user"])["login"]
    if not isinstance(caller,str) or not caller:
        raise Refused("security publication needs the registered GitHub writer")
    def existing():
        pages = read(["api","--paginate","--slurp",endpoint+"/reviews?per_page=100"])
        found = [row for page in pages for row in page if row.get("body")==body and row["user"]["login"]==caller
                 and row["commit_id"]==action["head"] and row["state"]=="COMMENTED"]
        if len(found)>1:
            raise Refused("multiple reviews claim this signed assessment")
        return found[0]["id"] if found else None
    comments = [dict(path=f["path"],line=f["line"],side="RIGHT",body=f'[{f["level"]}] {f["body"]}') for f in report["findings"]]
    review = existing()
    if review is None:
        payload = dict(commit_id=action["head"],event="COMMENT",body=body,comments=comments)
        fence()
        from .pr_locks import pr_write
        # One poster at a time per pull request, and the question asked again under the lock: a worker given up as hung may be
        # posting, and its replacement must find that review and never post a second one.
        with pr_write(action["pr"]):
            review = existing()
            if review is None:
                if read(["api",endpoint])["head"]["sha"]!=action["head"]:
                    raise Refused("security PR advanced before publication")
                reply = run(["gh","api","--method","POST",endpoint+"/reviews","--input","-"],input=json.dumps(payload),
                            text=True,capture_output=True,timeout=120)
                review = existing()
                if review is None:
                    raise Refused(f"security review publication needs readback (exit {reply.returncode})")
    pages = read(["api","--paginate","--slurp",endpoint+"/comments?per_page=100"])
    fields = ("path","line","side","body")
    found = [tuple(row[k] for k in fields) for page in pages for row in page if row["pull_request_review_id"]==review
             and row["original_commit_id"]==action["head"] and not row.get("in_reply_to_id")]
    if sorted(found,key=repr)!=sorted((tuple(row[k] for k in fields) for row in comments),key=repr):
        raise Refused("inline security findings differ from the signed assessment")
    return review
