"""Deliver only after successful durable reservation. Recovery may inspect but never resend uncertainty."""

import sys
import time
import subprocess
from contextvars import ContextVar
from .dispatch import Refused, check_epoch,last_turn,record_launch, reserve
from .journal import Conflict, turns
from .herdr import launched,name_desktop_worker,worker_launch_parent

team_request=ContextVar("team_request",default=None)


class NotDelivered(Refused):
    """The operating system refused to start the launch executable."""


def send_herdr(argv):
    try:
        reply=subprocess.run(argv,text=True,capture_output=True,timeout=30,check=True)
    except (FileNotFoundError,PermissionError) as error:
        raise NotDelivered("host could not start the Herdr launch executable") from error
    terminal = launched(reply.stdout)
    name_desktop_worker(argv,terminal)
    return terminal


def bind_architect(state,action):
    request=team_request.get()
    if request:
        lead=state["actions"].get(request["lead"],{})
        if (lead.get("issue")!=action["issue"] or lead.get("epoch")!=action["epoch"] or lead.get("status")!="acknowledged"
                or state.get("issueTeams",{}).get(str(action["issue"]))!=lead["id"]):
            raise Refused("issue architect assignment changed before dispatch")
        action["architectRequest"]=request
        if request.get("selfStage"):
            if "assignedAgent" in lead:
                action["assignedAgent"]=dict(lead["assignedAgent"])
            else:
                action.pop("assignedAgent",None)
        if request.get("selfStage")=="qa":
            action["verificationKind"]="architect-self-check"
        state.setdefault("workerLaunchParents",{})[action["id"]]=lead["terminal"]


def deliver(store, issue, stage, cause, epoch, send, *, admit=reserve,before_admit=None):
    # send is a privileged destination that must enforce epoch fencing at its boundary.
    def attempt():
        revision, state = store.read()
        if state is None:
            raise Refused("project not initialized")
        if before_admit:
            refusal=before_admit(state,issue,stage,cause,epoch)
            if refusal:
                try:
                    store.append(revision,state)
                except Conflict:
                    return None
                raise Refused(refusal)
        existing_ids = set(state["actions"])
        action = admit(state, issue, stage, cause, epoch)
        if action["id"] in existing_ids:
            return action
        bind_architect(state,action)
        action.update(transport="not-sent",reservedAt=int(time.time()))
        try:
            store.append(revision, state)
        except Conflict:
            return None
        return action
    hold = getattr(store, "hold", None)
    for turn in range(8):
        # An admission that measures for longer than other writers take between their writes never lands on its
        # own. After one lost turn it keeps the other writers of this host waiting while it measures and writes.
        if turn and hold:
            with hold():
                action = attempt()
        else:
            action = attempt()
        if action is not None:
            break
    else:
        raise Conflict("project journal busy")
    return send_reserved(store,action["id"],epoch,send)


# The sends this process is inside right now: one that is still preparing its worker is not a lost launch.
SENDING=set()


def fail_launch(state,failed,reason):
    """Settle a launch that never started a worker: no turn is counted, the Task is free for the next try, and a
    launch that fails again and again is said as a process defect."""
    failed.update(status="settled",disposition="not-delivered",transport="exec-refused",settledAt=int(time.time()),
                  launchError=reason)
    from .dispatch import LAUNCH_DEFECT,unstarted
    run=0
    for key in reversed(state.get("stages",{}).get(f"{failed['issue']}/{failed['stage']}",[])):
        if not unstarted(state["actions"][key]):
            break
        run+=1
    if run>=LAUNCH_DEFECT:
        print(f"Process defect: {failed['stage']} for #{failed['issue']} could not be launched {run} times in a row: "
              f"{reason}. No turn is counted; the launch is tried again every fifteen minutes",file=sys.stderr,flush=True)
    task=state.get("tasks",{}).get(str(failed["issue"]),{})
    if task.get("active")==failed["id"]:
        task["active"]=None
        from .workflow import restore_recheck
        restore_recheck(state,failed)
        if "dispute" in failed:
            task["disputedReview"]=failed["dispute"]
        if "reviewAuthorization" in failed:
            authorization=failed["reviewAuthorization"]
            task.update(reviewStop=authorization["stop"],reviewPermit=authorization["permit"])
            if authorization.get("forward"):
                task["forwardPermit"]=authorization["stop"]["receipt"]
        if last_turn(state,failed):
            task["stage"]="owner-decision"
            task["exhaustedLaunch"]=failed["id"]
            from .reviews import assign_review
            assign_review(state,failed,1800)


def send_reserved(store,action_id,epoch,send):
    """Acquire the only send right. A missing historical marker provides no right to retry."""
    from .dispatch import transient
    for attempt in range(8):
        try:
            revision,state=store.read()
            check_epoch(state,epoch)
            action=state["actions"][action_id]
            if action["epoch"]!=epoch:
                raise Refused("delivery belongs to another owner epoch")
            if action["status"]!="reserved" or action.get("transport")!="not-sent":
                return action
            from .directions import require_released
            require_released(state,action["issue"],action.get("reviewStage",action["stage"]))
            action.update(transport="send-claimed",sendClaimedAt=int(time.time()))
            store.append(revision,state)
            break
        except Conflict:
            continue
        except Exception as error:
            # The claim is not recorded, so nothing was sent: a read or a write of the journal that failed is made again.
            if not transient(error) or attempt==7:
                raise
    else:
        raise Conflict("delivery send claim needs reconciliation")
    SENDING.add(action_id)
    try:
        terminal = send(action)
    except NotDelivered as error:
        SENDING.discard(action_id)
        reason=" ".join(": ".join(str(part) for part in (error,error.__cause__) if part and str(part)).split())[:400]
        print(f"Launch of {action['stage']} for #{action['issue']} failed before the worker started ({action_id[:12]}): {reason}",
              file=sys.stderr,flush=True)
        for _ in range(8):
            revision,state=store.read()
            check_epoch(state,epoch)
            failed=state["actions"][action_id]
            if failed["status"]!="reserved" or failed.get("transport")!="send-claimed" or failed.get("terminal"):
                raise Refused("failed launch conflicts with the recorded worker identity")
            fail_launch(state,failed,reason)
            try:
                store.append(revision,state)
                break
            except Conflict:
                continue
        else:
            raise Conflict("verified failed send needs admission reconciliation")
        raise
    finally:
        SENDING.discard(action_id)
    for _ in turns(store, 8):
        revision, state = store.read()
        record_launch(state, action["id"], epoch, terminal)
        try:
            store.append(revision, state)
        except Conflict:
            continue
        return state["actions"][action["id"]]
    raise Conflict("delivery occurred; receipt needs reconciliation")


def reconcile_launch(store, action_id, machine, observe):
    """An observation may recover a lost launch receipt. It can never initiate a send or worker ack."""
    for _ in turns(store, 8):
        revision, state = store.read()
        owner = (state or {}).get("owner")
        if not owner or owner["machine"] != machine:
            raise Refused("launch reconciliation belongs to the active owner machine")
        action = state["actions"].get(action_id)
        if action is None:
            raise Refused("unknown reservation")
        if action["status"] != "reserved":
            return action
        terminal = observe(action_id, worker_launch_parent(state,action_id))
        if terminal is None:
            return action
        record_launch(state, action_id, state["epoch"], terminal)
        try:
            store.append(revision, state)
        except Conflict:
            continue
        return action
    raise Conflict("project journal busy")
