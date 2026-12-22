"""No acknowledged worker sits idle at its prompt with its assignment unsettled.

A hosted worker whose harness has stopped without settling is reminded through its own terminal, twice at most. A
worker that still does not settle has its turn ended, so the next turn of the stage can start. A turn lost to an
outage of the workspace tool is not counted against its stage."""
import subprocess
import time

from .dispatch import Refused,check_epoch,last_turn
from .herdr import launch_info,terminal_identity
from .journal import Conflict

REMIND_AFTER=300
ATTEMPTS=2
# A harness that waits on a dialog ("blocked") or has failed ("error") has stopped as surely as one at its prompt: nothing
# in the worker moves until it is told, and no one else is looking at it.
IDLE=frozenset(("idle","done","blocked","error"))
OWN_RECOVERY=frozenset(("issue-team","backlog-filing"))
REVIEWS=frozenset(("plan","conformance","qa"))
# Every review whose turn the process ends when its worker stops without a verdict: the stage is then free for its
# next turn. A security or delivery review that never settled held its stage, and three of them every review.
# A Requirement's review and its correction are one stage: its Tasks wait behind it, so its idle turn is ended like a review's
# and the next worker takes the turn; the stage's turn count bounds it and its exhausted turn goes the way of any other.
ENDED=REVIEWS|{"security","delivery-review","requirement-review"}
OUTAGE="tool-outage.json"


def reminder(action,outage,refused):
    text=(f"Your {action['stage']} assignment for #{action['issue']} is acknowledged but not settled, and this session "
          "has stopped. ")
    if outage:
        text+=("The workspace tool failed for a while because your worker was at its process limit or a command ran "
               "past five minutes. It answers again once your earlier commands have ended. ")
    else:
        text+="If a workspace call failed earlier, call it again: such a failure is temporary. "
    text+=("Run one command at a time and keep long ones in the background with their output in a file. Finish the "
           "assignment in /run/process-grant/hosted-brief.txt and run /run/process-grant/process-worker settle with "
           "your disposition and report. A check that cannot run in this worker is reported as not run, as the "
           "brief describes; it is not a reason to stop without settling.")
    if refused:
        text+=" Your last settle was refused: /run/process-grant/settle-refused.json says what to correct."
    return text


def waiting(state,cfg,action_id,area):
    """The acknowledged hosted action that owes a settle, else None."""
    action=(state or {}).get("actions",{}).get(action_id)
    owner=(state or {}).get("owner") or {}
    if (not action or action.get("status")!="acknowledged" or action.get("epoch")!=state.get("epoch")
            or owner.get("machine")!=cfg.get("machine") or state.get("retirement")
            or action.get("stage") in OWN_RECOVERY or action.get("architectRequest",{}).get("selfStage")
            or not action.get("terminal") or action["terminal"]==owner.get("terminal")
            or any("releasedAt" not in hold for hold in action.get("rateHolds",{}).values())
            or not (area/"grant/hosted-interactive").is_file() or (area/"outbox/settle.json").exists()
            or (area/"received-settle").exists()):
        return None
    return action


def idle_since(action,info):
    """When the worker's harness last stopped, or None while it works or its terminal is not the action's own."""
    if (not info or info.get("state")!="live" or info.get("address")!=action["terminal"]
            or (info.get("status") or {}).get("state") not in IDLE):
        return None
    record=action.get("idleReminders") or {}
    return max(int(info.get("status_ms") or 0)//1000,int(action.get("acknowledgedAt") or 0),int(record.get("at") or 0))


def update(cfg,store,area,action_id,change):
    """Apply one change to the waiting action, or return None once it no longer waits."""
    for _ in range(8):
        tip,state=store.read()
        action=waiting(state,cfg,action_id,area)
        if not action:
            return None
        change(state,action)
        try:
            store.append(tip,state)
            return action
        except Conflict:
            continue
    raise Conflict("idle worker record changed")


def end_turn(state,action,now,outage):
    """Close the turn as not delivered. A review stage is free for its next turn; a developer's goes to its refill."""
    record=dict(terminal=action["terminal"],reminders=(action.get("idleReminders") or {}).get("count",0),at=now,toolOutage=outage)
    action["idleClosed"]=record
    if action["stage"] not in ENDED:
        return
    # A Requirement's own review or correction turn that no receipt reached is never the stage's last in this sense: it is
    # sent again after a wait (undelivered), and no Task of the stage is parked for it.
    from .undelivered import parks
    spent=last_turn(state,action) and not outage and parks(action)
    action.update(status="settled",disposition="exhausted" if spent else "interrupted",settledAt=now)
    task=state.get("tasks",{}).get(str(action["issue"]))
    from .workflow import restore_recheck
    # A recheck the turn took at its reservation was not answered: it is the stage's again.
    restore_recheck(state,action)
    if task and task.get("active")==action["id"]:
        task["active"]=None
        if spent:
            task["stage"]="owner-decision"


def attend(cfg,store,area,action_id,*,enabled=None,clock=time.time,read=launch_info,send=None,run=subprocess.run):
    """Remind an idle acknowledged worker, or end its turn after the last reminder. Returns what was done."""
    _,state=store.read()
    action=waiting(state,cfg,action_id,area)
    if not action or (enabled and not enabled()):
        return None
    since=idle_since(action,read(*terminal_identity(state,action_id),cfg["worktree"]))
    now=int(clock())
    if since is None or now-since<REMIND_AFTER:
        return None
    outage=(area/OUTAGE).is_file()
    count=(action.get("idleReminders") or {}).get("count",0)
    terminal=action["terminal"]
    if count<ATTEMPTS:
        # The reminder is claimed in the journal first, so a restart never sends a third.
        if not update(cfg,store,area,action_id,lambda state,live:live.update(idleReminders=dict(count=count+1,at=now))):
            return None
        if send is None:
            from .worker_receipts import notify_worker as send
        send(terminal,reminder(action,outage,(area/"grant/settle-refused.json").is_file()))
        return "reminded"
    if action["stage"] not in ENDED|{"development"}:
        return None
    if action.get("idleClosed"):
        # The journal already closed this turn and its session still answers: closing the session failed. It is
        # closed again each pass until it is gone, so the developer's refill can see the exit.
        run(["hc","kill",terminal],text=True,capture_output=True,timeout=15)
        return "closed"
    if not update(cfg,store,area,action_id,lambda state,live:end_turn(state,live,now,outage)):
        return None
    # The session is closed after the journal says so: a late settle from it is no longer accepted.
    run(["hc","kill",terminal],text=True,capture_output=True,timeout=15)
    if action["stage"] in ENDED:
        from .worker_receipts import release_worker_grant
        release_worker_grant(area,cfg["project"],action_id)
    return "ended"
