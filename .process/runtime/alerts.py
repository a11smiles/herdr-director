"""Deliver one correlated Herdr question for an owner-routed implementation decision."""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import time

from .authority import canonical
from .dispatch import Refused, check_epoch
from .herdr import ask, find_launch, launched
from .launch_argv import argv_for
from .journal import Conflict, turns
from .plans import save_bytes, read_plan
from .reviews import candidate, current_assignment


def queue_question(cfg, store, epoch, packet, ruling,*,eligible=None):
    if ruling.get("route") != "owner" or packet["category"] != "implementation":
        return None
    issue = packet["issue"]
    key = hashlib.sha256(canonical([cfg["project"],issue,packet["action"],packet["measurement"]])).hexdigest()
    first_key=key
    root = Path(cfg["witness"]).with_suffix(".alerts")
    details = dict(issue=issue, action=packet["action"], criteria=packet["criteria"], options=packet["options"],
                   evidence=packet["evidence"],
                   reason=ruling.get("reason") or ("implementation risk "+packet["risk"] if packet["risk"] not in {"low","medium"}
                                                   else "the Governor could not decide from the available evidence"))
    digest = save_bytes(root,canonical(details))
    for _ in range(8):
        tip,state = store.read()
        check_epoch(state,epoch)
        if state["project"] != packet["project"] or (state["owner"] or {}).get("machine") != cfg["machine"]:
            raise Refused("Alert belongs to another Director")
        if eligible is not None and not eligible(state):
            return None
        questions = state.setdefault("questions",{})
        key=first_key
        while (key in questions and packet["action"]=="parent-capacity"
               and questions[key].get("placementReadback")):
            key=hashlib.sha256(canonical([key,questions[key]["placementReadback"]])).hexdigest()
        if key in questions:
            if questions[key]["details"] != digest:
                if questions[key].get("state") != "pending":
                    # Already put to its owner (or answered): the question stands as asked. Nothing is refused or rewritten.
                    return key
                # Not yet delivered: its details are what the process knows now, so the question says that.
                questions[key]["details"] = digest
                try:
                    store.append(tip,state)
                    return key
                except Conflict:
                    continue
            return key
        questions[key] = dict(issue=issue,details=digest,state="pending",action=packet["action"])
        try:
            store.append(tip,state)
            return key
        except Conflict:
            continue
    raise Conflict("question referral busy")


def refresh_placement(cfg,store,key,*,measure=None,binding=None):
    """A pending placement referral can end when its actual direct-parent constraint clears."""
    from .config import project_binding
    from .requirement_size import requirement_size
    for _ in range(8):
        tip,state=store.read()
        if state["project"]!=cfg["project"] or (state.get("owner") or {}).get("machine")!=cfg["machine"]:
            raise Refused("placement readback requires current ownership")
        row=state["questions"][key]
        if row["state"]!="pending" or row.get("action","parent-capacity")!="parent-capacity":
            return row
        archive=Path(cfg["witness"]).with_suffix(".alerts")
        details=json.loads(read_plan(archive,row["details"]))
        if details["action"]!="parent-capacity":
            return row
        original=json.loads(details["evidence"])
        parent=row["issue"]
        project=binding or project_binding(cfg["worktree"])
        if project["slug"]!=cfg["project"] or original["placement"]["parent"]!=parent:
            raise Refused("placement readback belongs to another project or Requirement")
        result=(measure or requirement_size)(project,parent,adding="new")
        if (result["requirement"]!=parent or result["placementDecision"] or result["overLimit"]
                or result["otherIteration"] or result["iteration"]!=original["iteration"]):
            return row
        row.update(state="superseded",released=True,placementReadback=save_bytes(archive,canonical(result)))
        try:
            store.append(tip,state)
            return row
        except Conflict:
            continue
    raise Conflict("placement readback changed during recovery")


def supersede_question(store,tip,state,rec,**extra):
    """Retire a question whose reason no longer holds; False means the journal moved and the caller must re-read."""
    rec.update(state="superseded",released=True,**extra)
    try:
        store.append(tip,state)
        return True
    except Conflict:
        return False


def release_answered(cfg,store,tip,state,rec,key,run):
    """Remove the answered question's terminal and journal its release; None means re-read."""
    existing = find_launch(key,rec["parent"],cfg["worktree"],run)
    if existing:
        if existing != rec["terminal"]:
            raise Refused("answered question terminal changed")
        run(["hc","rm",existing],text=True,capture_output=True,timeout=15,check=True)
    rec["released"] = True
    try:
        store.append(tip,state)
        return rec
    except Conflict:
        return None


def reopen_vanished(store,tip,state,rec,key,root):
    """Ask again an Alert whose terminal was removed without a recorded answer; False means the journal moved."""
    log=root/(key+".answer")
    try:
        said=re.fullmatch(r"\d\d:\d\d:\d\d EVENT ANSWER "+key[:20]+r": ([^\r\n]+)\n",log.read_text())
    except OSError:
        said=None
    if said:
        rec.update(state="answered",answer=save_bytes(root,said[1].encode()))
        apply_answer(state,rec,key,json.loads(read_plan(root,rec["details"])),said[1])
    else:
        # Asked again after a wait that doubles from a minute to an hour: an ask that keeps failing raises one Alert in
        # that time, never one a pass.
        rec.update(state="pending",reopened=rec.get("reopened",0)+1,
                   reopenAfter=int(time.time())+min(3600,60*2**min(rec.get("reopened",0),6)))
        rec.pop("terminal",None)
        log.unlink(missing_ok=True)
    try:
        store.append(tip,state)
        return True
    except Conflict:
        return False


def review_question_stale(state,rec,details):
    """A review referral is current only while its answer could still route this exact candidate."""
    if not details["action"].startswith("review/"):
        return False
    task=state.get("tasks",{}).get(str(rec["issue"])) or {}
    stop=task.get("reviewStop")
    if not stop or task.get("stage")!=stop["stage"] or task.get("reviewRoute")!="owner":
        return True
    return details["action"]!=f"review/{stop['stage']}/{stop['receipt']}/{candidate(state,rec['issue'],stop['stage'])}"


# Recoveries the process carries forward by itself. It reminds the accountable session again and never asks a person
# to referee, so a question of these kinds left from an earlier release is withdrawn.
SELF_RECOVERED=("task-recovery/","overdue-review/")


def gate_question_stale(state,rec,details):
    """A delivery-gate question from an earlier release is withdrawn once the process moved or holds that gate itself."""
    if not details["action"].startswith("delivery-gate/"):
        return False
    gate=(state.get("tasks",{}).get(str(rec["issue"])) or {}).get("gateDecision") or {}
    return details["action"]!="delivery-gate/"+str(gate.get("digest")) or bool(gate.get("held"))


def finished_by_owner(state,rec):
    """Whether the owner closed this Alert's Task, which ends every question about it."""
    return (state.get("landedTasks",{}).get(str(rec.get("issue"))) or {}).get("status")=="closed-by-owner"


def question_is_stale(state,rec,details):
    from .owner_stop import stale
    from .owner_park import stale as park_stale
    from .referral import stale as scope_stale
    from .operational import stale as verify_stale
    from .choice_ruling import stale as choice_stale
    from .host_refusal import stale as host_stale
    from .check_never_started import stale as started_stale
    from .requirement_correction import stale as correction_stale
    return (details["action"]=="parent-capacity" or details["action"].startswith("task-description/") or correction_stale(state,rec,details) or bool(rec.get("withdrawn")) or details["action"].startswith(SELF_RECOVERED) or finished_by_owner(state,rec) or review_question_stale(state,rec,details)
            or stale(state,rec,details) or park_stale(state,rec,details) or gate_question_stale(state,rec,details)
            or scope_stale(state,rec,details) or verify_stale(state,rec,details)
            or choice_stale(state,rec,details) or host_stale(state,rec,details) or started_stale(state,rec,details))


def question_text(rec,details,root):
    title = (f"Implementation decision for #{rec['issue']}" if rec["issue"] is not None
             else "Project coaching review requires a decision")
    from .operational import PREFIX,alert_text
    from .question_alerts import PREFIX as ASKED
    from .host_refusal import PREFIX as HOST,alert_text as host_text
    from .check_never_started import PREFIX as STARTED,alert_text as started_text
    if str(details.get("action")).startswith(STARTED):
        return started_text(details)
    if str(details.get("action")).startswith(HOST):
        # The one Alert of the project when GitHub does not start hosted jobs.
        return host_text(details)
    if str(details.get("action")).startswith(ASKED):
        # A product Question waiting for the owner: its title, and its text with its options.
        return " ".join(details["reason"].split())," ".join(details["evidence"].split())
    if str(details.get("action")).startswith(PREFIX):
        # A Task its owner verifies by hand carries everything in the Alert itself.
        return alert_text(details)
    question = f"{details['reason']}. Which route satisfies the written criteria? " + " ".join(details["criteria"])
    if str(details.get("action")).startswith(("owner-stop/","owner-park/")):
        # A parked Task asks one plain thing: whether to resume it.
        if details["options"]==["noted"]:
            # A Task held on a Question asks nothing here: the Alert points at the Question to answer.
            from .question_hold import alert_text
            return alert_text(rec["issue"],details)
        return f"Task #{rec['issue']} is parked and waits for you"," ".join(f"{details['reason']}. {details['evidence']}".split())
    if len(details["evidence"]) <= 1200:
        question += " Evidence: " + details["evidence"]
    else:
        question += " Full evidence and options are in " + str(root/rec["details"])
    # Herdr drops a question whose text spans lines, and it then never shows in the Alerts view.
    return title," ".join(question.split())


def apply_coaching_stop(state,rec,key,details):
    if details["action"].startswith("coaching-stop/") and rec["issue"] is None:
        for job in state.get("jobs",{}).values():
            if (job.get("question")==key and job["state"]=="owner-decision"
                    and details["action"]=="coaching-stop/"+job["stopEvidence"]):
                job.update(ownerAnswer=rec["answer"],responsible="product-owner")
                rec["applied"]=True


def apply_task_recovery(state,rec,details,task,answer,key):
    if details["action"].startswith("task-recovery/") and task:
        from .task_recovery import assignment
        number=str(rec["issue"])
        row=state.get("taskRecovery",{}).get(number)
        if (row and row["source"]==assignment(state,number,task)["source"]
                and details["action"]=="task-recovery/"+row["source"]
                and answer in details["options"] and task["stage"] not in {"complete","done"}
                and number not in state.get("landedTasks",{})):
            row.update(answer=rec["answer"],fallback=key)
            if answer==details["options"][0]:
                row.pop("escalation",None)
            else:
                row["owner"]="product-owner"
            rec["applied"]=True


def apply_overdue_review(state,rec,details,task,answer):
    if not details["action"].startswith("overdue-review/"):
        return
    receipt=details["action"].removeprefix("overdue-review/")
    if not current_assignment(state,receipt):
        return
    stop=task.get("reviewStop")
    assigned=state["reviewAssignments"][receipt]
    assigned.update(answer=rec["answer"],owner="director")
    if stop and stop["receipt"]==receipt and answer in details["options"]:
        action=state["actions"][receipt]
        if (answer==details["options"][1] or action["ordinal"]>=5
                or task["stage"]=="adjudicate-review-scope"):
            task.setdefault("scopeReview",dict(issue=rec["issue"],stage=stop["stage"],receipt=receipt,
                            predecessor=receipt,candidate=assigned["candidate"],owner="director"))
            task["stage"]="adjudicate-review-scope"
        else:
            task.update(stage=stop["stage"],reviewRoute="return-for-correction",
                        adjudicatedCandidate=candidate(state,rec["issue"],stop["stage"]))
    rec["applied"]=True


def apply_delivery_gate(rec,details,task,answer):
    decision=task.get("gateDecision")
    if not (decision and task.get("stage") in {"owner-decision","adjudicate-delivery-gate"}
            and details["action"]=="delivery-gate/"+decision["digest"]
            and task["publication"]["head"]==decision["head"] and answer in details["options"]):
        return
    if decision.get("gate")=="metadata" and answer=="remeasure-published-metadata" and not decision["exhausted"]:
        task.update(stage="verify-task-completion",metadataRemeasured=decision["digest"])
        task.pop("gateDecision")
        rec["applied"]=True
    elif decision.get("gate")!="metadata" and answer=="correct-within-approved-scope" and not decision["exhausted"] and decision["reason"]!="stage limit":
        task.update(stage="development",gateCorrection=dict(head=decision["head"],digest=decision["digest"]),
                    correction=decision["digest"])
        task.pop("gateDecision")
        rec["applied"]=True
    elif answer=="retain-delivery-hold":
        task.update(stage="owner-decision",gateDecision=dict(decision,ownerAnswer=rec["answer"]))
        rec["applied"]=True


def apply_review_route(state,rec,details,task,answer):
    stop=task.get("reviewStop")
    if stop and answer in details["options"] and task.get("stage") == stop["stage"]:
        current = candidate(state,rec["issue"],stop["stage"])
        expected = f"review/{stop['stage']}/{stop['receipt']}/{current}"
        if current and details["action"] == expected and task.get("reviewRoute") == "owner":
            if answer in {"review-corrected-candidate","return-for-correction"}:
                task.update(adjudicatedCandidate=current,reviewRoute=answer)
                task.pop("reviewRouteReason",None)
                if answer == "review-corrected-candidate":
                    task["reviewPermit"] = {"candidate":current,"receipt":stop["receipt"]}
                rec["applied"] = True


def apply_owner_stop(state,rec,details,task,answer):
    """A parked Task resumes, or stays parked, by its owner's answer."""
    from .owner_stop import apply
    apply(state,rec,details,task,answer)


def apply_owner_park(state,rec,details,answer):
    """A parked existing PR resumes, or stays parked, by its owner's answer."""
    from .owner_park import apply
    apply(state,rec,details,answer)
    from .referral import apply as apply_scope
    apply_scope(state,rec,details,answer)


def apply_verification(state,rec,key,details,task,answer):
    """A Task its owner verifies by hand is closed in the process, or returns to planning, by the owner's answer."""
    from .operational import apply
    if task:
        apply(state,rec,key,details,task,answer)


def apply_answer(state,rec,key,details,answer):
    """Route a correlated owner answer to the workflow state that asked for it."""
    task = state.get("tasks",{}).get(str(rec["issue"]),{})
    apply_coaching_stop(state,rec,key,details)
    apply_task_recovery(state,rec,details,task,answer,key)
    apply_overdue_review(state,rec,details,task,answer)
    apply_delivery_gate(rec,details,task,answer)
    apply_review_route(state,rec,details,task,answer)
    apply_owner_stop(state,rec,details,task,answer)
    apply_owner_park(state,rec,details,answer)
    apply_verification(state,rec,key,details,task,answer)
    from .host_refusal import apply as apply_host
    apply_host(state,details,answer)


def advance_question(cfg,store,key,run=subprocess.run):
    """One reservation precedes launch. An ambiguous send is recovered only from its Herdr label."""
    root = Path(cfg["witness"]).with_suffix(".alerts")
    for _ in turns(store, 8):
        tip,state = store.read()
        owner = (state or {}).get("owner") or {}
        if owner.get("machine") != cfg["machine"] or state["project"] != cfg["project"]:
            raise Refused("question requires current ownership")
        epoch = state["epoch"]
        check_epoch(state,epoch)
        rec = state["questions"][key]
        if rec["state"]=="superseded":
            return rec
        if rec["state"] == "answered":
            if rec.get("released") or rec["machine"] != cfg["machine"]:
                return rec
            released=release_answered(cfg,store,tip,state,rec,key,run)
            if released:
                return released
            continue
        if rec["state"] == "pending" and time.time() < rec.get("reopenAfter",0):
            return rec
        if rec["state"] == "pending":
            details = json.loads(read_plan(root,rec["details"]))
            if details["action"]=="parent-capacity":
                updated=refresh_placement(cfg,store,key)
                if updated["state"]!="pending":
                    return updated
            if question_is_stale(state,rec,details):
                if supersede_question(store,tip,state,rec):
                    return rec
                continue
            title,question = question_text(rec,details,root)
            cmd = ask(cfg["installedHerdr"],owner["terminal"],key[:20],title,question,details["options"],
                      receipt=key,cwd=cfg["worktree"],log=root/(key+".answer"))
            check = run(argv_for(str(Path(cfg["installedHerdr"])/"director/bin/director-ask"),"--check-disposition",
                         key[:20],title,question,*details["options"]),cwd=cfg["worktree"],
                        text=True,capture_output=True,timeout=15)
            if check.returncode == 5:
                rec.update(state="superseded",released=True,reason="recorded project disposition")
            else:
                check.check_returncode()
                rec.update(state="reserved",parent=owner["terminal"],machine=cfg["machine"])
            try:
                store.append(tip,state)
            except Conflict:
                continue
            if rec["state"]=="superseded":
                return rec
            launched(run(cmd,text=True,capture_output=True,timeout=30,check=True).stdout)
            continue
        terminal = find_launch(key,rec["parent"],cfg["worktree"],run)
        settled = question_is_stale(state,rec,json.loads(read_plan(root,rec["details"])))
        if not terminal:
            if settled and supersede_question(store,tip,state,rec,reason="the process moved forward without an answer"):
                return rec
            if settled:
                continue
            if rec["state"]=="open" and rec.get("terminal"):
                # An Alert that was open and is gone, with no answer in its log, is still owed: it is asked again.
                if reopen_vanished(store,tip,state,rec,key,root):
                    return rec
                continue
            return rec
        if rec.get("terminal") and rec["terminal"] != terminal:
            raise Refused("question terminal changed")
        info = json.loads(run(["hc","get","--json",terminal],text=True,capture_output=True,timeout=15,check=True).stdout)
        if info.get("state") == "live" and settled:
            # The process already took the forward route, so its own unanswered Alert is withdrawn.
            for verb in ("kill","rm"):
                run(["hc",verb,terminal],text=True,capture_output=True,timeout=15)
            if supersede_question(store,tip,state,rec,terminal=terminal,reason="the process moved forward without an answer"):
                return rec
            continue
        if info.get("state") == "live":
            if rec.get("terminal"):
                return rec
            rec.update(state="open",terminal=terminal)
        else:
            log=root/(key+".answer")
            match=None
            if info.get("exit_code") == 0:
                try:
                    match = re.fullmatch(r"\d\d:\d\d:\d\d EVENT ANSWER "+key[:20]+r": ([^\r\n]+)\n",log.read_text())
                except OSError:
                    match = None
            if not match:
                # The Alert ended without a reply it can read (it failed, was closed, or its log is not an answer): the
                # question is still owed, so its terminal is removed and it is asked again, never refused on every pass.
                for verb in ("kill","rm"):
                    run(["hc",verb,terminal],text=True,capture_output=True,timeout=15)
                if reopen_vanished(store,tip,state,rec,key,root):
                    return rec
                continue
            answer = match[1]
            rec.update(state="answered",terminal=terminal,answer=save_bytes(root,answer.encode()))
            apply_answer(state,rec,key,json.loads(read_plan(root,rec["details"])),answer)
        try:
            store.append(tip,state)
            return rec
        except Conflict:
            continue
    raise Conflict("Alert readback busy")
