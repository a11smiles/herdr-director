"""Keep one accountable next action for each unfinished Task in a started Director's project."""
import hashlib
import subprocess
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from .authority import canonical
from .admission import LaunchHeld
from .broker import CapacityFull,require_capacity
from .context import stop_guidance
from .directions import dispatch_hold
from .dispatch import Refused
from .director import occupied_issues
from .journal import Conflict
from .reviews import current_assignment


def assignment(state,number,task):
    issue=int(number)
    stage=task["stage"]
    active=task.get("active")
    hold=dispatch_hold(state,issue,stage)
    stop=stop_guidance(state,issue)
    owner="director"
    if active:
        action=state["actions"][active]
        owner=action.get("terminal") or owner
        operation="verify-worker-receipt"
        source=[active,action["status"],action.get("transport")]
    elif hold:
        operation="observe-owner-release"
        source=[hold["id"]]
    elif stop and stop["next"] not in {"dispatch-approved-candidate","dispatch-verified-correction","submit-corrected-plan","recover-development"}:
        operation=stop["next"]
        source=[stop.get("receipt"),stop.get("candidate")]
    elif stage=="recover-development":
        operation="recover-development"
        source=[task["interruptedWorker"]]
    elif stage in {"refinement","plan","development","conformance","qa","completion"}:
        operation="dispatch"
        source=[task.get("candidatePlan"),task.get("approvedPlan"),task.get("artifact"),task.get("correction"),
                {key:rows[-1] for key,rows in state["stages"].items() if rows and key.startswith(number+"/")}]
    else:
        operation="verify-"+stage
        source=[(task.get("publication") or {}).get("head"),task.get("prReceipt"),task.get("qaReceipt")]
    identity=hashlib.sha256(canonical([issue,stage,operation,source])).hexdigest()
    return dict(issue=issue,stage=stage,owner=owner,next=operation,source=identity)


def owned(channel,state):
    return bool(state and channel.enabled() and not state.get("retirement") and
                (state.get("owner") or {}).get("machine")==channel.cfg["machine"] and
                (state.get("directorBootstrap") or {}).get("epoch")==state["epoch"])


def launch_pending(channel,area,owner,epoch,key,row):
    _,live=channel.store.read()
    task=live["tasks"].get(key)
    if (not owned(channel,live) or live["owner"]!=owner or live["epoch"]!=epoch or not task
            or assignment(live,key,task)["source"]!=row["source"]):
        return True
    issue=row["issue"]
    if under_review(live,issue):
        return True
    lead=live["actions"].get(live.get("issueTeams",{}).get(key),{})
    if lead.get("epoch")==epoch and lead["status"] in {"launched","acknowledged"}:
        return False
    try:
        require_capacity(live,channel.broker.capacity,issue)
        if row["next"]=="recover-development":
            return bool(channel.recover_development(area,issue,live,owner["terminal"]))
        nonce=str(uuid.uuid5(uuid.NAMESPACE_URL,row["source"]))
        return bool(channel.dispatch(area,dict(issue=issue,nonce=nonce),live))
    except CapacityFull:
        # A first dispatch can wait for its slot. An interrupted developer
        # already owns an outstanding recovery deadline.
        return row["next"] != "recover-development"
    except LaunchHeld as held:
        record_admission_hold(channel,owner,epoch,key,row,str(held))
        return False
    except (Refused,Conflict,OSError,ValueError,subprocess.SubprocessError):
        return False


def record_admission_hold(channel,owner,epoch,key,row,reason):
    tip,live=channel.store.read()
    record=live.get("taskRecovery",{}).get(key)
    task=live.get("tasks",{}).get(key)
    if (not owned(channel,live) or live["owner"]!=owner or live["epoch"]!=epoch or not record or not task
            or record["source"]!=row["source"] or assignment(live,key,task)["source"]!=row["source"]
            or record.get("admissionHold")==reason):
        return
    record["admissionHold"]=reason
    try:
        channel.store.append(tip,live)
    except Conflict:
        # The next observation measures the current assignment and its admission decision again.
        return


def recovery_capacity(channel, state):
    try:
        cap,terminals=channel.broker.capacity()
    except (Refused, Conflict, OSError, ValueError, subprocess.SubprocessError):
        return 0, set()
    return cap, occupied_issues(state, terminals)


def launch_admitted(channel,area,state,pending):
    candidates=[(key,row) for key,row in pending.items() if row["next"] in {"dispatch","recover-development"}]
    if len(candidates)<2 or channel.broker.capacity is None:
        return {}
    cap,admitted=recovery_capacity(channel,state)
    ready=[(key,row) for key,row in candidates if row["issue"] in admitted]
    if len(ready)<2 or cap<2:
        return {}
    with ThreadPoolExecutor(max_workers=min(cap,len(ready))) as pool:
        jobs={key:pool.submit(launch_pending,channel,area,state["owner"],state["epoch"],key,row) for key,row in ready}
        return {key:job.result() for key,job in jobs.items()}


def under_review(live,issue):
    return any(review["issue"]==issue and current_assignment(live,receipt)
               for receipt,review in live.get("reviewAssignments",{}).items())


def director_area(channel,state,locate=None):
    """The launched Director's mailbox, or None when the recorded terminal is no longer that Director."""
    from .director_channel import mailbox
    from .herdr import find_director
    owner=state["owner"]
    launch=state.get("directorLaunch") or {}
    if (launch.get("state")!="launched" or launch.get("terminal")!=owner["terminal"] or
            (locate or find_director)(launch["id"],channel.cfg["worktree"])!=owner["terminal"]):
        return None
    return mailbox(channel.cfg,launch["id"])


def track_assignments(state,now,deadline):
    """Refresh the journaled recovery entries; return the unfinished Tasks and whether anything changed."""
    owner,epoch=state["owner"],state["epoch"]
    entries=state.setdefault("taskRecovery",{})
    changes=False
    pending={}
    for key,task in state.get("tasks",{}).items():
        if task.get("scope_evidence") and task["stage"] not in {"complete","done"} and key not in state.get("landedTasks",{}):
            current=assignment(state,key,task)
            recorded=entries.get(key,{})
            if current["source"]!=recorded.get("source"):
                team=state["actions"].get(state.get("issueTeams",{}).get(key),{})
                target=team.get("terminal") if team.get("epoch")==epoch and team.get("status")=="acknowledged" else None
                entries[key]=dict(current,due=now+deadline,escalationOwner=target or owner["terminal"])
                changes=True
            pending[key]=entries[key]
    for key in set(entries)-set(pending):
        del entries[key]
        changes=True
    return pending,changes


def qa_deferred(live,task,now):
    if not task.get("active"):
        return False
    progress=live["actions"][task["active"]].get("qaProgress",{})
    return progress.get("state")=="verified-test" and progress["checkAt"]>=now


def escalate_fallback(channel,live,key,row,task,owner,epoch,now,deadline):
    """Once a sent reminder stays unanswered, put the exact unresolved decision before the product owner."""
    issue=row["issue"]
    if (now<row["escalation"]["at"]+deadline or row.get("fallback")
            or any(r.get("issue")==issue and r.get("fallback") for r in live.get("reviewAssignments",{}).values())):
        return
    from .alerts import queue_question
    packet=dict(project=live["project"],issue=issue,action="task-recovery/"+row["source"],
                category="implementation",risk="unknown",criteria=task["criteria"],
                measurement=row["source"],evidence=f"Director recovery for {stage_name(row)} remains unverified after delivery.",
                options=["Have the Director verify the recorded action.",
                         "I will verify the recorded action."])
    def eligible(current):
        current_task=current.get("tasks",{}).get(key)
        return (owned(channel,current) and current["epoch"]==epoch and current["owner"]==owner and current_task
                and assignment(current,key,current_task)["source"]==row["source"])
    question=queue_question(channel.cfg,channel.store,epoch,packet,dict(route="owner",
                          reason="The original recovery owner did not verify the assigned action."),eligible=eligible)
    tip,current=channel.store.read()
    if question and eligible(current):
        current["taskRecovery"][key]["fallback"]=question
        channel.store.append(tip,current)


def send_reminder(channel,key,row,owner,epoch,now,send=None):
    """Claim the reminder in the journal, deliver it to the Director, then record the delivery outcome."""
    tip,current=channel.store.read()
    record=current.get("taskRecovery",{}).get(key,{})
    if (not owned(channel,current) or current["owner"]!=owner or current["epoch"]!=epoch
            or record.get("source")!=row["source"] or record.get("escalation")
            or assignment(current,key,current["tasks"][key])["source"]!=row["source"]):
        return
    record["escalation"]=dict(state="claimed",at=now)
    lead=current["actions"].get(current.get("issueTeams",{}).get(key),{})
    record["escalationOwner"]=(lead["terminal"] if lead.get("epoch")==epoch and
                               lead.get("status")=="acknowledged" else owner["terminal"])
    channel.store.append(tip,current)
    try:
        target=record["escalationOwner"]
        delivered=(send or subprocess.run)(["hc","send",target,"start" if target==owner["terminal"] else "resume"],
                                           capture_output=True,timeout=15)
        outcome="sent" if delivered.returncode==0 else "send-failed"
    except (OSError,subprocess.SubprocessError):
        outcome="delivery-unconfirmed"
    tip,current=channel.store.read()
    record=current.get("taskRecovery",{}).get(key,{})
    if current["owner"]==owner and current["epoch"]==epoch and record.get("source")==row["source"]:
        record["escalation"]=dict(state=outcome,at=now)
        channel.store.append(tip,current)


def recover_task(channel,area,owner,epoch,key,row,now,deadline,attempted,send=None):
    """Advance one unfinished Task by its next accountable action; False means ownership changed and the pass must stop."""
    tip,live=channel.store.read()
    if not owned(channel,live) or live["epoch"]!=epoch or live["owner"]!=owner:
        return False
    task=live["tasks"].get(key)
    if not task or assignment(live,key,task)["source"]!=row["source"] or under_review(live,row["issue"]):
        return True
    if not attempted and row["next"] in {"dispatch","recover-development"}:
        if launch_pending(channel,area,owner,epoch,key,row):
            return True
    if row["next"]=="observe-owner-release" or qa_deferred(live,task,now) or row["due"]>now:
        return True
    if row.get("escalation"):
        # A sent reminder keeps its original deadline. If the accountable
        # Director never responds, the owner sees the exact unresolved decision.
        escalate_fallback(channel,live,key,row,task,owner,epoch,now,deadline)
    else:
        send_reminder(channel,key,row,owner,epoch,now,send)
    return True


def reconcile_task_actions(channel,*,clock=None,locate=None,send=None):
    tip,state=channel.store.read()
    if not owned(channel,state):
        return
    now=int((clock or time.time)())
    owner=state["owner"]
    epoch=state["epoch"]
    area=director_area(channel,state,locate)
    if area is None:
        return
    deadline=channel.cfg.get("acknowledgmentDeadlineSeconds") or 1800
    pending,changes=track_assignments(state,now,deadline)
    if changes:
        channel.store.append(tip,state)
    launched=launch_admitted(channel,area,state,pending)
    for key,row in sorted(pending.items(),key=lambda item:(item[1]["due"],int(item[0]))):
        if launched.get(key):
            continue
        if not recover_task(channel,area,owner,epoch,key,row,now,deadline,key in launched,send):
            return


def stage_name(row):
    return f"Task #{row['issue']} ({row['stage']}, {row['next']}, receipt {row['source']})"
