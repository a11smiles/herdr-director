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
from .head_refusal import hold_unlaunched,refuse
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
    """Launch the lead of one Task. A journal that changed under the launch is read again within this pass, a few
    times: a Task owed a seat is never left to the next pass, or to selection, for losing that race."""
    for attempt in range(LAUNCH_TRIES):
        try:
            return _launch_pending(channel,area,owner,epoch,key,row)
        except Conflict:
            if attempt==LAUNCH_TRIES-1:
                return False


LAUNCH_TRIES=3


def _launch_pending(channel,area,owner,epoch,key,row):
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
        sent=channel.dispatch(area,dict(issue=issue,nonce=nonce),live)
        if sent and sent.get("status")=="settled" and sent.get("readyReceipt"):
            # The assignment answered with the lead that ended with its Ready: no lead was launched, and nothing else
            # replaces one for a Task that holds its seat. Its replacement is the team service's, as for a queued Task.
            if not replace_ended_lead(channel,key,sent["id"]):
                # Nothing launched and nothing replaced: this Task takes no seat in this pass, and the one behind it does.
                refuse(live,issue,"its lead ended with its Ready and nothing replaced it")
        elif sent and sent.get("status")=="settled":
            # The admission handed back a lead that ended (stood down for a review the Task was then returned from): no lead
            # was launched. The stranded lead is marked for replacement and the Task behind it takes the seat meanwhile.
            from .review_wait import replace_stranded,stranded_lead
            now=int(time.time())
            words=stranded_lead(live,key,live["tasks"][key]) or f"its last lead ended as {sent.get('disposition')} and nothing replaced it"
            def mark(current):
                task=current["tasks"][key]
                if not stranded_lead(current,key,task):
                    return False
                replace_stranded(current,key,task,now)
            from .journal import settle
            settle(channel.store,mark)
            refuse(live,issue,words)
        return bool(sent)
    except CapacityFull:
        # A first dispatch can wait for its slot. An interrupted developer
        # already owns an outstanding recovery deadline.
        return row["next"] != "recover-development"
    except LaunchHeld as held:
        refuse(live,issue,held)
        record_admission_hold(channel,owner,epoch,key,row,str(held))
        release_stale_reservation(channel,owner,epoch,key,row)
        return False
    except Refused as held:
        refuse(live,issue,held)
        return False
    except Conflict:
        raise
    except (OSError,ValueError,KeyError,TypeError,RuntimeError,subprocess.SubprocessError) as error:
        # Not a refusal of the Task, but its lead was not launched: it is asked again on the next pass, keeps its place in
        # the queue, and does not keep the free seat from the Task behind it meanwhile.
        refuse(live,issue,error)
        return False


def replace_ended_lead(channel,key,lead_id):
    """Mark the lead that ended with its Ready as one the team service replaces, when the Task owes a team step and
    nothing of it is out (review_wait.replace_ended_lead)."""
    from .journal import settle
    def change(current):
        lead=current["actions"].get(lead_id) or {}
        if (current.get("issueTeams",{}).get(key)!=lead_id or lead.get("status")!="settled" or lead.get("disposition")!="approved"
                or not lead.get("readyReceipt") or lead.get("epoch")!=current["epoch"]
                or any(row.get("issue")==int(key) and row.get("epoch")==current["epoch"] and row.get("status")!="settled"
                       for row in current["actions"].values())):
            return False
        lead["disposition"]="interrupted"
    try:
        return settle(channel.store,change) is not None
    except (Conflict,OSError):
        # The next pass asks again.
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
    record["admissionHoldAt"]=int(time.time())
    try:
        channel.store.append(tip,live)
    except Conflict:
        # The next observation measures the current assignment and its admission decision again.
        return


HOLD_BOUND=600


def release_stale_reservation(channel,owner,epoch,key,row,*,clock=None):
    """A lead reserved and never sent that its admission has refused for HOLD_BOUND seconds gives its seat back: the
    reservation is settled as not delivered and the Task takes its place in the slot queue, where the seat goes to
    the head of the queue. A later admission sends a new lead."""
    for _ in range(4):
        tip,live=channel.store.read()
        record=live.get("taskRecovery",{}).get(key) or {}
        task=live.get("tasks",{}).get(key)
        lead=live.get("actions",{}).get(live.get("issueTeams",{}).get(key),{})
        now=int((clock or time.time)())
        if (not owned(channel,live) or live["owner"]!=owner or live["epoch"]!=epoch or not task
                or record.get("source")!=row["source"] or not record.get("admissionHoldAt")
                or now-record["admissionHoldAt"]<HOLD_BOUND
                or lead.get("status")!="reserved" or lead.get("transport")!="not-sent" or lead.get("epoch")!=epoch):
            return False
        lead.update(status="settled",disposition="not-delivered",transport="exec-refused",settledAt=now,
                    launchError="admission refused for %d seconds: %s"%(HOLD_BOUND,record.get("admissionHold")))
        task.setdefault("slotWait",now)
        record.pop("admissionHold",None)
        record.pop("admissionHoldAt",None)
        try:
            channel.store.append(tip,live)
            return True
        except Conflict:
            continue
    return False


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


def escalate_fallback(channel,live,key,row,task,owner,epoch,now,deadline,send=None):
    """A reminder that stays unanswered is delivered again on the same cadence. No person is asked to referee a
    recovery: the entry ends by itself when the Task's next action moves."""
    if now<row["escalation"]["at"]+deadline:
        return
    send_reminder(channel,key,row,owner,epoch,now,send,again=True)


def send_reminder(channel,key,row,owner,epoch,now,send=None,*,again=False):
    """Claim the reminder in the journal, deliver it to the Director, then record the delivery outcome."""
    from .journal import settle
    claimed={}
    def claim(current):
        record=current.get("taskRecovery",{}).get(key,{})
        if (not owned(channel,current) or current["owner"]!=owner or current["epoch"]!=epoch
                or record.get("source")!=row["source"] or (record.get("escalation") and not again)
                or assignment(current,key,current["tasks"][key])["source"]!=row["source"]):
            return False
        record["escalation"]=dict(state="claimed",at=now)
        record["reminders"]=record.get("reminders",0)+1
        lead=current["actions"].get(current.get("issueTeams",{}).get(key),{})
        record["escalationOwner"]=(lead["terminal"] if lead.get("epoch")==epoch and
                                   lead.get("status")=="acknowledged" else owner["terminal"])
        claimed["target"]=record["escalationOwner"]
    if settle(channel.store,claim) is None:
        return
    try:
        target=claimed["target"]
        delivered=(send or subprocess.run)(["hc","send",target,"start" if target==owner["terminal"] else "resume"],
                                           capture_output=True,timeout=15)
        outcome="sent" if delivered.returncode==0 else "send-failed"
    except (OSError,subprocess.SubprocessError):
        outcome="delivery-unconfirmed"
    if outcome=="sent":
        # The claim already holds the cadence (`at`, `reminders`) and nothing reads the state of a delivered reminder: a
        # second append of the same instant would only say what the claim stands for. Every other outcome is recorded.
        return
    def result(current):
        record=current.get("taskRecovery",{}).get(key,{})
        if current["owner"]!=owner or current["epoch"]!=epoch or record.get("source")!=row["source"]:
            return False
        record["escalation"]=dict(state=outcome,at=now)
    settle(channel.store,result)


def recover_task(channel,area,owner,epoch,key,row,now,deadline,attempted,send=None):
    """Advance one unfinished Task by its next accountable action; False means ownership changed and the pass must stop."""
    tip,live=channel.store.read()
    if not owned(channel,live) or live["epoch"]!=epoch or live["owner"]!=owner:
        return False
    task=live["tasks"].get(key)
    if not task or assignment(live,key,task)["source"]!=row["source"] or under_review(live,row["issue"]):
        return True
    from .dispatch_wait import unseated
    if unseated(live,row["issue"]):
        # The process holds its dispatch and seats it again when the hold lifts: nobody is reminded of it.
        return True
    if not attempted and (row["next"] in {"dispatch","recover-development"} or owes_lead(live,row["issue"])):
        if launch_pending(channel,area,owner,epoch,key,row):
            return True
    if row["next"]=="observe-owner-release" or qa_deferred(live,task,now) or row["due"]>now:
        return True
    if row.get("escalation"):
        # A reminder that got no response is sent again after the same deadline.
        escalate_fallback(channel,live,key,row,task,owner,epoch,now,deadline,send)
    else:
        send_reminder(channel,key,row,owner,epoch,now,send)
    return True


def owes_lead(state,issue):
    """Whether this Task stands in the slot queue: a team step is owed to it (seat_yield.no_team_reason) and a lead must be
    launched for it, whatever stage its recovery row is at. Its next step is not the dispatch of an unstarted Task, and
    nothing else launches or replaces a lead whose Task is queued at a stage the process verifies."""
    from .director import slot_queue
    return issue in slot_queue(state)


def row_issue(item):
    return item[1]["issue"]


def launch_rank(queue,item):
    """Where a Task stands in a recovery pass: work that already holds a seat first, then the slot queue in its own order
    (earliest iteration, longest wait), then the rest by due time. The head of the queue is never launched after a Task
    that waits behind it."""
    key,row=item
    place=queue.index(row["issue"]) if row["issue"] in queue else -1
    return (place>=0,place,row["due"],int(key))


def reconcile_task_actions(channel,*,clock=None,locate=None,send=None):
    tip,state=channel.store.read()
    if not owned(channel,state):
        return
    now=int((clock or time.time)())
    from .seat_chain import queue_leadless
    if queue_leadless(channel,clock):
        tip,state=channel.store.read()
    owner=state["owner"]
    epoch=state["epoch"]
    area=director_area(channel,state,locate)
    if area is None:
        return
    deadline=channel.cfg.get("acknowledgmentDeadlineSeconds") or 1800
    for turn in range(4):
        pending,changes=track_assignments(state,now,deadline)
        if not changes:
            break
        try:
            channel.store.append(tip,state)
            break
        except Conflict:
            # Another writer moved the journal while the Director's place was looked up. The assignments are
            # tracked again from the journal as it now reads; a Task left untracked is never handed on.
            if turn==3:
                # The journal never held still long enough to record the assignments: the Tasks are launched from
                # what was measured, and the pass after this one records them. No launch waits for that write.
                break
            tip,state=channel.store.read()
            if not owned(channel,state) or state["owner"]!=owner or state["epoch"]!=epoch:
                return
    launched=launch_admitted(channel,area,state,pending)
    from .director import slot_queue
    queue=slot_queue(state,now)
    from .director import queue_rank
    # A Task that owes the review comments of a draft train comes first: the train merges at its slot.
    for key,row in sorted(pending.items(),key=lambda item:(queue_rank(state,row_issue(item)),launch_rank(queue,item))):
        if launched.get(key):
            continue
        if not recover_task(channel,area,owner,epoch,key,row,now,deadline,key in launched,send):
            return
    serve_behind_refused(channel,area,owner,epoch,pending,now)


def serve_behind_refused(channel,area,owner,epoch,pending,now):
    """A Task that stands at a free seat and got no lead in this pass, for any reason, is held back from it, and the next
    Tasks in the queue are launched now: a free seat is never left for the next pass because the head could not use it."""
    held_back=set()
    for _ in range(len(pending)+1):
        tip,state=channel.store.read()
        if not owned(channel,state) or state["owner"]!=owner or state["epoch"]!=epoch:
            return
        held=hold_unlaunched(channel,state,now,{row["issue"] for row in pending.values()})
        held_back.update(held)
        from .director import launchable_queue
        # Those behind the Task just held back: asked once more, in queue order, for the seats now free to them.
        behind=[(key,row) for key,row in pending.items() if row["issue"] in launchable_queue(state,None,now)
                and row["issue"] not in held_back and row["next"] in {"dispatch","recover-development"}]
        if not held or not behind:
            return
        for key,row in sorted(behind,key=lambda item:launchable_queue(state,None,now).index(item[1]["issue"])):
            launch_pending(channel,area,owner,epoch,key,row)


def stage_name(row):
    return f"Task #{row['issue']} ({row['stage']}, {row['next']}, receipt {row['source']})"
