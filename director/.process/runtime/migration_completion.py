"""Finish a pre-cutover handoff using its original project gates without issuing new stage turns."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

from .authority import canonical
from .dispatch import Refused, check_epoch
from .journal import Conflict
from .plans import read_plan, save_bytes
from .pull_review import inspect_pull, review_checkout, review_packet, task_evidence
from .review_coverage import covered as covered_by_principal, from_evidence, hosted_counts
from .task_completion import DeliveryCheckFailed, failed_completion_gates, task_status, write_status, ready_given_on
from .seat_yield import fault


# What an inventory entry holds about one measured head of its PR.
MEASURED=("planGate","delivery","verifyCompletion","completionCheck","completionSource","completionCheckedAt","verificationRefusal",
          "completionBase")
REFUSALS=3
STALE_DROPS=2


class Waiting(Refused):
    """The pull request is still running its hosted checks or is no longer open: nothing is wrong with the measurement,
    and nothing is counted against the entry. The next pass measures it again."""


class Stale(Refused):
    """The archived measurement is of another revision of an open pull request: the process measures it afresh."""


def note_refusal(store,fence,key,entry,reason,*,log=None):
    """Count a verification that was refused for the same reason. It is said once; after REFUSALS cycles it is the
    lead's step, and it is said once more that it was handed over. Counting stops there."""
    prior=entry.get("verificationRefusal") or {}
    count=prior.get("count",0)+1 if prior.get("reason")==reason else 1
    if count>REFUSALS:
        return count
    say=log or (lambda text:print(text,file=sys.stderr,flush=True))
    try:
        tip,state=fence()
        state["migrationInventory"][key]["verificationRefusal"]=dict(reason=reason,count=count,head=entry.get("head"))
        store.append(tip,state)
    except Conflict:
        return count
    except Refused:
        # The entry moved or its owner changed under the measurement: nothing is counted against the entry.
        say(f"Existing Task #{key} verification pending: {reason}")
        return count
    if count==1:
        say(f"Existing Task #{key} verification pending: {reason}")
    elif count==REFUSALS:
        say(f"Existing Task #{key} verification refused {REFUSALS} times ({reason}): it is now its lead's step")
    return count


def drop_stale(store,fence,key,entry,error,*,log=None):
    """Drop the measurement of an entry whose archive belongs to another revision (the base moved, the Task's criteria
    changed): the pull request is measured and registered afresh, as when its head moved. At most STALE_DROPS times for
    one head; after that the refusal is counted as before. True when it was dropped."""
    seen=entry.get("staleMeasured") or {}
    done=seen.get("count",0) if seen.get("head")==entry.get("head") else 0
    if done>=STALE_DROPS:
        return False
    try:
        tip,state=fence()
        live=state["migrationInventory"][key]
        for name in MEASURED:
            live.pop(name,None)
        live["staleMeasured"]=dict(head=entry.get("head"),count=done+1)
        store.append(tip,state)
    except (Conflict,Refused):
        return True
    (log or (lambda text:print(text,file=sys.stderr,flush=True)))(
        f"Existing Task #{key} was measured on another revision of PR #{entry.get('pr')} ({error}): the old measurement is "
        "dropped and the pull request is measured again")
    return True


def eligible(pull):
    gate, delivery = pull.get("planGate") or {}, pull.get("delivery") or {}
    planned = gate.get("approved") and gate.get("scope") and gate.get("conforms")
    # A PR opened before plan records existed has no plan to conform to. Its QA, review and checks still bind it.
    return ((planned or gate.get("reason")=="no-record")
            and delivery.get("criteria",0)>0 and delivery.get("missingQa")==[]
            and delivery.get("qaWithoutExactHead")==[] and delivery.get("criterionProblems")==[]
            and delivery.get("pendingChecks")==[])
    # Open review threads, a conflict with the default branch and a head the code reviewer has not reviewed do not
    # end the handoff: the completion measures each as a failed gate, and each has an owner (the developer's
    # prepared merge, the security pass that closes advisory threads, the review the process asks for). Leaving
    # them out here left a QA-approved PR with nobody owning its next step: a corrected head waited on a review
    # nobody had requested, and its security review waited on a completion that was never measured.


def unmeasured(entry):
    """Why an existing PR's completion is not being measured, from what its registration recorded."""
    gate,delivery=entry.get("planGate") or {},entry.get("delivery") or {}
    reasons=[]
    if not ((gate.get("approved") and gate.get("scope") and gate.get("conforms")) or gate.get("reason")=="no-record"):
        reasons.append("its plan gate is not approved")
    if delivery.get("missingQa"):
        reasons.append("criteria lack a QA record")
    if delivery.get("qaWithoutExactHead"):
        reasons.append("its QA records are for another head")
    if delivery.get("checks") not in (None,"SUCCESS","FAILURE","ERROR"):
        reasons.append("its hosted checks are still running")
    return "; ".join(reasons) or "the measurement that registered it did not find it verifiable"


def request_code_review(binding,pr,*,run=subprocess.run):
    """Ask the project's configured code reviewer to review the pull request's current head. The reviewer's name."""
    reviewer=(binding["project"].get("review") or {}).get("codeReviewer")
    if not isinstance(reviewer,str) or not reviewer.strip():
        raise Refused("project has no configured code reviewer")
    last=None
    for login in dict.fromkeys((reviewer,reviewer if reviewer.endswith("[bot]") else reviewer+"[bot]")):
        last=run(["gh","api","--method","POST",f"repos/{binding['slug']}/pulls/{pr}/requested_reviewers",
                  "-f","reviewers[]="+login,"--silent"],capture_output=True,text=True,stdin=subprocess.DEVNULL,timeout=90)
        if last.returncode==0:
            return reviewer
    raise Refused("the code review could not be requested: "+" ".join(last.stderr.split())[:200])


def base_head(binding):
    from .base_merge import default_head
    return default_head(binding)


def on_base(recorded,binding,live=base_head):
    """Whether a recorded security review was made on the base the default branch has now. The pull request's
    metadata and its hosted validation count the review of a PR the train's principal review does not cover only on
    that base, so the completion counts it the same way. A receipt written before bases were recorded stands."""
    return not recorded.get("base") or recorded["base"]==live(binding)


def complete_existing(binding, issue, pull, storage, fence, *, measure=review_packet, inspect=inspect_pull,
                      evidence=task_evidence, status=task_status, write=write_status, checkout=review_checkout, ready=None,
                      live=base_head):
    if not eligible(pull):
        raise Refused("existing handoff needs more verified original evidence")
    head, number = pull["head"], pull["pr"]
    tracker = binding["project"]["tracker"]
    completion = tracker["completion"]
    starting = status(binding,issue)
    if starting not in set(tracker["openStatuses"]) | set(completion["finished"]):
        raise Refused("existing task no longer has an eligible tracker status")
    packet = measure(binding,issue,number,head)
    proof=pull.get("signedQa") or {}
    if (proof.get("head")==head and proof.get("pr")==number and proof.get("issue")==issue
            and packet["metadata"].get("valid") and not packet["metadata"]["current"]):
        from .pull_review import refresh_attribution
        fence()
        refresh_attribution(binding,number,head)
        packet=measure(binding,issue,number,head)
    task, pr = packet["task"], packet["pull"]
    if pr["state"]!="OPEN" or pr["head"]!=head or pr["pr"]!=number or pr["pendingChecks"]:
        # Its hosted checks are running, it merged or closed, or its head moved since: the entry is measured again on a
        # later pass, and none of that is a refusal that becomes anybody's step.
        raise Waiting("existing pull request is not open on the measured head with its checks finished")
    if (pr["base"]!=binding["branch"] or task["issue"]!=issue or task["base"]!=pull["delivery"]["base"]
            or hashlib.sha256(canonical(task)).hexdigest()!=pull["delivery"]["qaSnapshot"]):
        raise Stale("existing delivery measurements belong to another revision")
    failed = failed_completion_gates(packet)
    # A PR opened before the process carries no plan, lanes or authorship notes, so its description cannot be
    # validated after the fact. Its independent QA and security review are the signed actions in the journal.
    planless = (pull.get("planGate") or {}).get("reason")=="no-record"
    if planless and "metadata" in failed:
        failed.remove("metadata")
    # The old workflow's checked criteria and required independent QA matrix are the original handoff.
    # Never synthesize a signed worker receipt from a historical assertion.
    signed=(proof.get("issue")==issue and proof.get("pr")==number and proof.get("head")==head and
            proof.get("receipt") and proof.get("assessment") and proof.get("criteria")==[r["text"] for r in task["criteria"]])
    verified=packet["qaGate"].get("passed") if packet["qaGate"].get("required") else signed
    if (not verified or not task["criteria"]
            or len(task["criteria"])!=pull["delivery"]["criteria"]
            or any(not row["ticked"] or not (task["qaRecords"].get(str(row["number"])) or {}).get("evidence","").startswith(head+" ")
                   for row in task["criteria"])):
        failed.append("original-qa")
    review = packet["metadata"]["evidence"]["risk"]["intermediate"]["verdict"]
    recorded = pull.get("securityReview") or {}
    if planless and review!="not required":
        if (recorded.get("verdict"),recorded.get("head"),recorded.get("issue"))!=("pass",head,issue) or not (
                (from_evidence(packet["metadata"]["evidence"]) and hosted_counts(binding)) or on_base(recorded,binding,live)):
            failed.append("security")
    elif review not in {"passed","not required"}:
        failed.append("security")
    if packet.get("ownerReviewDependencies"):
        failed.append("dependencies")
    receipt = save_bytes(storage,canonical(dict(planGate=pull["planGate"],signedQa=proof,packet=packet)))
    if failed==["draft"]:
        # Every other gate is met and no role can mark a pull request ready: the process does, and measures again.
        from .gate_findings import ready_draft
        result=dict(failed=failed,head=head)
        fence()
        if ready_draft(binding,issue,number,head,result,**({"mark":ready} if ready else {})):
            return dict(next="resolve-existing-pr-gates",pr=number,head=head,failed=failed,evidence=receipt,markedReady=True)
        return dict(next="resolve-existing-pr-gates",pr=number,head=head,failed=failed,evidence=receipt,
                    problems=[result.get("draftRefusal")])
    if failed:
        return dict(next="resolve-existing-pr-gates",pr=number,head=head,failed=failed,evidence=receipt)
    with checkout(binding) as trusted:
        fence()
        if (inspect(trusted,number,head,include_body=True)!=pr or evidence(trusted,issue,number,head)!=task
                or status(trusted,issue)!=starting):
            raise Refused("existing handoff changed before completion")
        # Ready was set by a delivery review of an earlier head: the hourly review lists only Complete, so a head no
        # review approved goes back to Complete to be reviewed, and the train takes it again only with that review.
        if starting not in completion["finished"] or (starting=="Ready" and pull.get("readyGivenOn") is not None):
            try:
                write(trusted,issue,completion["status"],number,head,fence)
            except DeliveryCheckFailed as refusal:
                return dict(next="resolve-existing-pr-gates",pr=number,head=head,failed=["delivery-check"],
                            problems=refusal.gaps,evidence=receipt)
            if pull.get("readyGivenOn") is not None and starting=="Ready":
                from .task_completion import say_returned
                say_returned(number,pull["readyGivenOn"],head)
            starting=completion["status"]
    if status(binding,issue)!=starting or inspect(binding,number,head)["head"]!=head:
        raise Refused("existing completion requires tracker and PR readback")
    return dict(next="complete",pr=number,head=head,status=starting,evidence=receipt)


def remeasure_approved(cfg,store,binding,snapshot,enabled,*,clock=time.time,refresh=None):
    """Measure one QA-approved existing PR again, so a delivery that became verifiable is not left waiting."""
    if refresh is None:
        from .reviewer_launch import refresh_adopted_qa as refresh
    waiting=[]
    for key,entry in snapshot.get("migrationInventory",{}).items():
        if (entry.get("next")!="resume-existing-pr" or entry.get("verifyCompletion") or key in snapshot.get("tasks",{})
                or key in snapshot.get("landedTasks",{}) or clock()-entry.get("observedAt",0)<300):
            continue
        from .issue_team import adopted_qa
        qa=adopted_qa(snapshot,int(key),entry)
        if qa and qa.get("ledger"):
            # QA the Task's own ledger verifies on this head is measured again like an approved QA turn.
            qa=dict(qa,issue=int(key),existingPr=entry.get("pr"),inputHead=entry.get("head"),epoch=snapshot["epoch"])
        if qa and qa.get("epoch")==snapshot["epoch"]:
            waiting.append((entry.get("observedAt",0),key,qa))
    if not waiting:
        return None
    _,key,qa=min(waiting,key=lambda row:row[:2])
    try:
        refresh(cfg,store,binding,qa,enabled)
    except (OSError,KeyError,TypeError,ValueError,RuntimeError,subprocess.SubprocessError) as error:
        print(f"Existing Task #{key} measurement pending: {fault(error)}",file=sys.stderr,flush=True)
    return int(key)


def owed_security(entry):
    """Whether this existing PR head still fails its completion on the security gate."""
    check=entry.get("completionCheck") or {}
    if entry.get("next")!="resume-existing-pr":
        return False
    passed=entry.get("securityReview") or {}
    # A head that corrects earlier security findings is reviewed again before anything else is measured.
    if entry.get("securityFindings") and (passed.get("verdict"),passed.get("head"))!=("pass",entry.get("head")) and (
            passed.get("head")!=entry.get("head")):
        return True
    return (check.get("next")=="resolve-existing-pr-gates"
            and "security" in check.get("failed",[]) and (check.get("pr"),check.get("head"))==(entry.get("pr"),entry.get("head")))


def returned_gate(snapshot,key,entry):
    """The Not Ready verdict that passed every criterion of this completed head and has not been measured again."""
    lead=snapshot["actions"].get(snapshot.get("issueTeams",{}).get(key),{})
    verdict=lead.get("reviewVerdict") or {}
    if ((entry.get("completionCheck") or {}).get("next")=="complete" and verdict.get("status")!="Ready" and verdict.get("action")
            and (verdict.get("pr"),verdict.get("head"))==(entry.get("pr"),entry.get("head"))
            and verdict["action"] not in (lead.get("criterionRejection"),lead.get("qaRecheck"),entry.get("gateRechecked"))):
        return verdict["action"]


def close_advisory(store,binding,snapshot,enabled,key,entry,*,inspect=inspect_pull,advise=None):
    """After a security pass on this head, close the threads that review opened when they are all that fails."""
    passed=entry.get("securityReview") or {}
    check=entry.get("completionCheck") or {}
    if (passed.get("verdict")!="pass" or passed.get("head")!=entry.get("head") or check.get("head")!=entry.get("head")
            or check.get("failed")!=["threads"] or key in snapshot.get("tasks",{})):
        return False
    if advise is None:
        from .security_threads import resolve_advisory as advise
    def fence():
        tip,state=store.read()
        check_epoch(state,snapshot["epoch"])
        if not enabled() or state["owner"]!=snapshot["owner"] or state["migrationInventory"].get(key,{}).get("head")!=entry["head"]:
            raise Refused("existing PR security lost its owner or observed handoff")
        return tip,state
    try:
        if not advise(binding,entry["pr"],entry["head"],passed["review"],inspect(binding,entry["pr"],entry["head"])["unresolved"],fence):
            return False
        for _ in range(8):
            try:
                tip,state=fence()
                state["migrationInventory"][key].pop("completionSource",None)
                store.append(tip,state)
                return True
            except Conflict:
                continue
    except (OSError,KeyError,TypeError,ValueError,RuntimeError,subprocess.SubprocessError) as error:
        print(f"Existing Task #{key} advisory threads pending: {fault(error)}: {error}",file=sys.stderr,flush=True)
    return False


def close_answered(cfg,store,binding,snapshot,enabled,key,entry,*,answers=None,resolve=None,load=read_plan):
    """Close the review comments a published correction answered. A corrected comment is resolved as soon as the
    correction is the PR head. A comment answered with a reason waits until QA approved that head, and then gets
    the reason as its reply. A comment with no answer stays open and is owed again."""
    from .review_repair import thread_correction
    from .review_threads import forget
    action=thread_correction(snapshot,int(key),entry)
    approved=any((row.get("existingPr"),row.get("inputHead"),row.get("status"),row.get("disposition"))
                 ==(entry["pr"],entry["head"],"settled","approved")
                 for row in (snapshot["actions"][r] for r in snapshot.get("stages",{}).get(f"{key}/qa",[])))
    if (not action or "threadsResolved" in action or key in snapshot.get("tasks",{})
            or action.get("threadsChecked")==approved):
        return False
    if resolve is None:
        from .security_threads import resolve_answered as resolve
    if answers is None:
        from .security_threads import developer_answers as answers
    def fence():
        tip,state=store.read()
        check_epoch(state,snapshot["epoch"])
        if not enabled() or state["owner"]!=snapshot["owner"] or state["migrationInventory"].get(key,{}).get("head")!=entry["head"]:
            raise Refused("existing PR review comments lost their owner or observed handoff")
        return tip,state
    try:
        threads=json.loads(load(Path(cfg["witness"]).with_suffix(".pr-evidence"),action["threadRejection"]))["threads"]
        waiting=[]
        closed=resolve(binding,entry["pr"],entry["head"],threads,answers(binding,action["inputHead"],entry["head"]),fence,
                       confirmed=approved,pending=waiting)
        closed=sorted({*action.get("threadsClosed",[]),*closed})
        for _ in range(8):
            try:
                tip,state=fence()
                saved=state["actions"][action["id"]]
                saved.update(threadsClosed=closed,threadsChecked=approved)
                if not waiting:
                    # Every comment is closed or has no answer: what is still open is owed to the developer again.
                    saved["threadsResolved"]=closed
                forget(state,entry["pr"],closed)
                general={row["thread"] for row in threads if row.get("general")}&set(closed)
                if general:
                    # A general comment carried from a closed draft train has no thread to resolve: its answer is recorded here.
                    entry_now=state["migrationInventory"][key]
                    entry_now["generalSettled"]=sorted({*entry_now.get("generalSettled",[]),*general})
                state["migrationInventory"][key].pop("completionSource",None)
                store.append(tip,state)
                return True
            except Conflict:
                continue
    except (OSError,KeyError,TypeError,ValueError,RuntimeError,subprocess.SubprocessError) as error:
        print(f"Existing Task #{key} review comments pending: {fault(error)}: {error}",file=sys.stderr,flush=True)
    return False


def record_security(cfg,store,binding,snapshot,enabled,*,review=None,resolve=None,inspect=inspect_pull,advise=None,
                    answered=close_answered,live=base_head):
    """Publish each settled security verdict of an existing PR and let its completion be measured again."""
    if review is None:
        from .reviewer_launch import run_task_security as review
    if resolve is None:
        from .security_threads import resolve_verified as resolve
    storage=Path(cfg["witness"]).with_suffix(".pr-evidence")
    changed=False
    seen={}
    for key,entry in snapshot.get("migrationInventory",{}).items():
        issue=int(key)
        settled=[snapshot["actions"][r] for r in snapshot.get("stages",{}).get(f"{key}/security",[])
                 if snapshot["actions"][r].get("head")==entry.get("head") and snapshot["actions"][r]["status"]=="settled"]
        changed=close_advisory(store,binding,snapshot,enabled,key,entry,inspect=inspect,advise=advise) or changed
        changed=answered(cfg,store,binding,snapshot,enabled,key,entry) or changed
        passed=entry.get("securityReview") or {}
        if owed_security(entry) and key not in snapshot.get("tasks",{}) and passed.get("base") and passed.get("verdict")=="pass":
            # The pass was made on an earlier base: its review on the current one is sent by the process when no lead
            # is seated or on its way to send it (and is out already when one was sent).
            try:
                if "base" not in seen:
                    seen["base"]=live(binding)
                if passed["base"]!=seen["base"]:
                    def guard():
                        tip,state=store.read()
                        check_epoch(state,snapshot["epoch"])
                        if not enabled() or state["owner"]!=snapshot["owner"] or state["migrationInventory"].get(key)!=entry:
                            raise Refused("existing PR security lost its owner or observed handoff")
                        return tip,state
                    review(cfg,store,None,enabled,binding,snapshot,issue,storage,guard,adopted=entry)
            except (Refused,OSError,KeyError,TypeError,ValueError,RuntimeError,subprocess.SubprocessError) as error:
                print(f"Existing Task #{key} security on the current base pending: {fault(error)}: {str(error)[:200]}",
                      file=sys.stderr,flush=True)
        if (not owed_security(entry) or key in snapshot.get("tasks",{}) or not settled
                or ((entry.get("securityReview") or {}).get("action")==settled[-1]["id"]
                    and (entry["securityReview"].get("verdict")!="fail" or entry.get("securityFindings")))):
            continue
        def fence():
            tip,state=store.read()
            check_epoch(state,snapshot["epoch"])
            if not enabled() or state["owner"]!=snapshot["owner"] or state["migrationInventory"].get(key)!=entry:
                raise Refused("existing PR security lost its owner or observed handoff")
            return tip,state
        try:
            result=review(cfg,store,None,enabled,binding,snapshot,issue,storage,fence,adopted=entry).get("securityReview")
            if not result:
                continue
            action=snapshot["actions"][result["action"]]
            packet=json.loads(read_plan(storage,action["evidence"]))
            report=json.loads(read_plan(storage,action["assessment"]))
            found=[dict(id=action["id"]+"/"+str(index),review=result["review"],head=entry["head"],finding=row)
                   for index,row in enumerate(report["findings"])]
            if result["verdict"]=="pass" and packet.get("rechecks"):
                resolve(binding,action,packet,report,inspect(binding,entry["pr"],entry["head"])["unresolved"],fence)
            for _ in range(8):
                try:
                    tip,state=fence()
                    state["migrationInventory"][key]["securityReview"]=result
                    if found:
                        state["migrationInventory"][key]["securityFindings"]=[*entry.get("securityFindings",[]),*found]
                    state["migrationInventory"][key].pop("completionSource",None)
                    store.append(tip,state)
                    changed=True
                    break
                except Conflict:
                    continue
        except (OSError,KeyError,TypeError,ValueError,RuntimeError,subprocess.SubprocessError) as error:
            print(f"Existing Task #{key} security publication pending: {fault(error)}: {error}",file=sys.stderr,flush=True)
    return changed


MOVED={}
COVERED={}
OPEN={}


def pull_open(binding,pr,head,read=None):
    """Whether the pull request is open at this head on the host."""
    if read is None:
        from .tracker import query as read
    found=read(["pr","view",str(pr),"--repo",binding["slug"],"--json","state,headRefOid"])
    return found.get("state")=="OPEN" and found.get("headRefOid")==head


def measure_afresh(cfg,store,binding,action,enabled):
    from .reviewer_launch import refresh_adopted_qa
    return refresh_adopted_qa(cfg,store,binding,action,enabled)


def advance_migrations(cfg,store,binding,snapshot,enabled,*,complete=complete_existing,secure=record_security,
                       request=request_code_review,live=base_head,opened=pull_open,refresh=measure_afresh,
                       covers=covered_by_principal):
    archive=Path(cfg["witness"]).with_suffix(".scope-evidence")
    if remeasure_approved(cfg,store,binding,snapshot,enabled) is not None:
        _,snapshot=store.read()
    if secure(cfg,store,binding,snapshot,enabled):
        _,snapshot=store.read()
    seen={}
    def current(passed):
        # Read once in a pass and only when an entry has a review to compare; unreadable counts as unmoved.
        if "base" not in seen:
            try:
                seen["base"]=live(binding)
            except (OSError,ValueError,RuntimeError,subprocess.SubprocessError):
                seen["base"]=None
        return not passed.get("base") or seen["base"] is None or passed["base"]==seen["base"]
    for key,entry in snapshot.get("migrationInventory",{}).items():
        if not entry.get("verifyCompletion") or key in snapshot.get("tasks",{}) or key in snapshot.get("landedTasks",{}):
            continue
        passed=entry.get("securityReview") or {}
        reviewed=(passed.get("verdict"),passed.get("head"))==("pass",entry.get("head"))
        # A PR the train's principal review covers keeps its pass for the head whatever the base. What cannot be read is
        # not covered. Read once for a head, and only when a review made on an earlier base is in question.
        def standing():
            mark=(entry.get("pr"),entry.get("head"))
            if mark not in COVERED:
                try:
                    COVERED[mark]=covers(binding,*mark)
                except (Refused,OSError,KeyError,TypeError,ValueError,RuntimeError,subprocess.SubprocessError):
                    return False
            return COVERED[mark]
        stale=owed_security(entry) and reviewed and (current(passed) or standing())
        # The default branch moved past the base this head's security review was made on: the pull request's
        # metadata no longer counts that review, so a completion that rests on it is measured again.
        check=entry.get("completionCheck") or {}
        # Once for a base: the measurement records the base it was made on. One that could not be made (the pull
        # request merged meanwhile, the host did not answer) is tried again after ten minutes, not every pass.
        moved=(reviewed and (check.get("next"),check.get("head"))==("complete",entry.get("head")) and not current(passed)
               and entry.get("completionBase")!=seen["base"] and not standing())
        tried=MOVED.get(key) or (None,None,0)
        if moved and tried[:2]==(entry.get("head"),seen["base"]) and time.time()-tried[2]<600:
            moved=False
        if moved:
            first=tried[:2]!=(entry.get("head"),seen["base"])
            MOVED[key]=(entry.get("head"),seen["base"],time.time())
            # A pull request that merged or closed has no review to make again: its entry is only waiting to land.
            mark=(entry.get("pr"),entry.get("head"))
            try:
                if mark not in OPEN:
                    OPEN[mark]=opened(binding,*mark)
            except (Refused,OSError,KeyError,TypeError,ValueError,RuntimeError,subprocess.SubprocessError):
                continue
            if not OPEN[mark]:
                continue
            if first:
                print(f"Existing Task #{key}: the security review of PR #{entry.get('pr')} at {str(entry.get('head'))[:12]} was made on "
                      f"base {passed['base'][:12]} and the default branch is now {seen['base'][:12]}; its delivery is measured "
                      "again on that base, and it owes a security review there when its risk needs one",file=sys.stderr,flush=True)
            # The archived measurement of the delivery is of the earlier base, and a completion is only measured
            # against the measurement of its own base. The pull request is registered afresh, as when its QA is
            # approved; the completion is then measured from that, and the base is recorded so this happens once.
            try:
                refresh(cfg,store,binding,dict(issue=int(key),existingPr=entry["pr"],inputHead=entry["head"],epoch=snapshot["epoch"]),enabled)
                for _ in range(8):
                    tip,state=store.read()
                    fresh=state.get("migrationInventory",{}).get(key) or {}
                    if (not enabled() or state.get("epoch")!=snapshot["epoch"] or (fresh.get("pr"),fresh.get("head"))!=mark
                            or fresh.get("evidence")==entry["evidence"]):
                        break
                    fresh["completionBase"]=seen["base"]
                    try:
                        store.append(tip,state)
                        break
                    except Conflict:
                        continue
            except (Refused,OSError,KeyError,TypeError,ValueError,RuntimeError,subprocess.SubprocessError) as error:
                print(f"Existing Task #{key} measurement on the moved base pending: {fault(error)}: {str(error)[:200]}",
                      file=sys.stderr,flush=True)
            continue
        # A delivery that failed a gate is measured again every ten minutes: checks finish, threads resolve, rules change.
        failing=(entry.get("completionCheck") or {}).get("next")=="resolve-existing-pr-gates"
        retry=failing and time.time()-entry.get("completionCheckedAt",0)>=600
        # A review that passed every criterion and still said Not Ready named a delivery gate. The completion is
        # measured and written once more, so the next review sees the gates as they now stand.
        returned=returned_gate(snapshot,key,entry)
        # Ready was given to an earlier head: the hourly review lists only Complete, so it is measured and returned.
        unreviewed=(check.get("next"),check.get("head"),check.get("status"))==("complete",entry.get("head"),"Ready") and (
            ready_given_on(snapshot,key,entry["head"]) is not None)
        if entry.get("completionSource")==entry["evidence"] and not stale and not retry and not returned and not unreviewed:
            continue
        def fence():
            tip,state=store.read()
            check_epoch(state,snapshot["epoch"])
            if (not enabled() or state["owner"]!=snapshot["owner"] or state["project"]!=binding["slug"]
                    or state["migrationInventory"].get(key)!=entry or key in state.get("tasks",{}) or key in state.get("landedTasks",{})):
                raise Refused("existing Task verification lost its owner or observed handoff")
            return tip,state
        try:
            fence()
            saved=json.loads(read_plan(archive,entry["evidence"]))
            pull=next((p for p in saved["inventory"]["pulls"] if p["state"]=="OPEN"),None)
            if pull is None:
                continue
            if (saved["inventory"]["issue"],pull["pr"])==(int(key),entry["pr"]) and pull["head"]!=entry["head"]:
                # The registered head moved after this measurement was archived (a published correction, a push).
                # The old measurement is dropped, and the new head is reviewed and registered from its own.
                tip,state=fence()
                for name in MEASURED:
                    state["migrationInventory"][key].pop(name,None)
                try:
                    store.append(tip,state)
                except Conflict:
                    continue
                print(f"Existing Task #{key} was measured on {pull['head'][:12]} and its PR is at {str(entry['head'])[:12]}: "
                      "the old measurement is dropped and the new head is measured again",file=sys.stderr,flush=True)
                continue
            if (saved["inventory"]["issue"],pull["pr"])!=(int(key),entry["pr"]):
                raise Refused("migration archive differs from registered task")
            from .issue_team import adopted_qa_recheck
            recheck=adopted_qa_recheck(snapshot,int(key),entry)
            for receipt in reversed(snapshot.get("stages",{}).get(f"{key}/qa",[])):
                qa=snapshot["actions"][receipt]
                if (qa.get("existingPr"),qa.get("inputHead"))!=(pull["pr"],pull["head"]):
                    continue
                if (qa.get("status")=="settled" and qa.get("disposition")=="approved" and qa.get("assessment")
                        and (not recheck or qa.get("recheckVerdict")==recheck)):
                    pull["signedQa"]=dict(issue=int(key),pr=pull["pr"],head=pull["head"],criteria=qa["criteria"],
                                          receipt=receipt,assessment=qa["assessment"])
                break
            if entry.get("securityReview"):
                pull["securityReview"]=entry["securityReview"]
            pull["readyGivenOn"]=ready_given_on(snapshot,key,entry["head"])
            outcome=complete(binding,int(key),pull,archive,fence)
            asked=None
            if outcome.get("next")=="resolve-existing-pr-gates" and "reviewed" in outcome.get("failed",[]):
                # Nobody owns a head its code reviewer has not reviewed: the process asks for that review, asks once
                # more when it has not come, and then says so. Ready stays held until the review is there.
                from .review_threads import ask_review
                fence()
                before=entry.get("reviewAsked") or (dict(head=entry["head"],count=1,at=entry.get("completionCheckedAt",0),
                                                         first=entry.get("completionCheckedAt",0))
                                                    if entry.get("reviewRequested")==entry["head"] else None)
                after=ask_review(before,entry["head"],time.time(),lambda:request(binding,entry["pr"]),
                                 lambda text:print(text,file=sys.stderr,flush=True),f"Existing Task #{key}: PR #{entry['pr']}")
                asked=after if after!=before else None
        except Waiting:
            continue
        except Stale as error:
            if not drop_stale(store,fence,key,entry,error):
                note_refusal(store,fence,key,entry,f"{fault(error)}: {error}")
            continue
        except (OSError,KeyError,TypeError,ValueError,RuntimeError,subprocess.SubprocessError) as error:
            # Recovery must retry an interrupted status write even if the issue and PR timestamps did not change.
            note_refusal(store,fence,key,entry,f"{fault(error)}: {error}")
            continue
        for _ in range(8):
            try:
                tip,state=fence()
                state["migrationInventory"][key].update(completionCheck=outcome,completionSource=entry["evidence"],
                                                        completionCheckedAt=int(time.time()))
                state["migrationInventory"][key].pop("verificationRefusal",None)
                if asked is not None:
                    state["migrationInventory"][key].update(reviewRequested=entry["head"],reviewAsked=asked)
                if returned:
                    state["migrationInventory"][key]["gateRechecked"]=returned
                store.append(tip,state)
                break
            except Conflict:
                continue
            except Refused:
                break
