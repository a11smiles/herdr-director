"""Observe stopped implementation workers and refill their capacity through normal selection."""
import hashlib
import errno
import json
import os
import stat
import subprocess
import time
import uuid

from .admission import LaunchHeld
from .broker import CapacityFull,require_capacity
from .dispatch import Refused,check_epoch,refunded_turns
from .herdr import launch_info,worker_launch_parent
from .journal import Conflict, turns
from .worker_receipts import action_area
from .interrupted_work import capture
from .blockers import dependency_graph
from .config import project_binding
from .authority import canonical
from .seat_yield import fault


def legacy_signal(area):
    try:
        directory=os.open(area,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    try:
        for name in ("checkout",".plans","director"):
            child=os.open(name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=directory)
            os.close(directory)
            directory=child
        fd=os.open("status.md",os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=directory)
    except OSError as error:
        if error.errno in {errno.ENOENT,errno.ENOTDIR,errno.ELOOP}:
            return None
        raise
    finally:
        os.close(directory)
    with os.fdopen(fd,"rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        line=stream.readline(4096)
    token=line.split(b":",1)[0].split(maxsplit=1)
    if not token or token[0] not in {b"WAITING",b"BLOCKED"}:
        return None
    return dict(kind=token[0].decode(),digest=hashlib.sha256(line).hexdigest())


def needs_exit_observation(action):
    return action["stage"] == "development" and (
        action["status"] == "acknowledged" or (action["status"] == "launched" and bool(action.get("repairPr"))))


def observe_release(cfg,store,receipt,enabled,*,read=None):
    read=read or launch_info
    _,state=store.read()
    owner=(state or {}).get("owner")
    if not enabled() or not owner or owner["machine"]!=cfg["machine"]:
        return
    prior=state["actions"][receipt]
    issue=prior["issue"]
    task=state.get("tasks",{}).get(str(issue),{})
    if (not needs_exit_observation(prior) or prior["epoch"]!=state["epoch"]
            or (not prior.get("repairPr") and task.get("active")!=receipt)):
        return
    area=action_area(cfg,receipt)
    if (area/"outbox/settle.json").exists():
        return
    info=read(receipt,worker_launch_parent(state,receipt),cfg["worktree"])
    missing=info is None
    if not missing and (info.get("address")!=prior["terminal"] or info.get("state") not in {"live","finished"}):
        return
    finished=not missing and info["state"]=="finished"
    if prior.get("repairPr"):
        if finished or (missing and prior["status"] == "acknowledged"):
            return release_repair(store, receipt, owner, prior, area, enabled)
        return
    signal=legacy_signal(area)
    baseline=area/"initial-status.json"
    if signal and (not baseline.is_file() or signal==json.loads(baseline.read_bytes())):
        signal=None
    if not missing and not finished and signal is None and not state.get("workerRefills",{}).get(receipt,{}).get("missingWorker"):
        return
    evidence=None
    if finished:
        try:
            evidence=capture(cfg,area,prior,task)
        except (OSError,ValueError,KeyError):
            pass
    for _ in range(8):
        tip,state=store.read()
        check_epoch(state,prior["epoch"])
        action=state["actions"][receipt]
        task=state["tasks"][str(issue)]
        if (not enabled() or state["owner"]!=owner or task["active"]!=receipt
                or action["status"]!="acknowledged" or (area/"outbox/settle.json").exists()):
            return
        refills=state.setdefault("workerRefills",{})
        existing=refills.get(receipt)
        if (existing and not finished and existing.get("missingWorker",False)==missing
                and (not signal or existing.get("signal")==signal)):
            return
        row=refills.setdefault(receipt,dict(issue=issue,source=receipt,next="select-replacement",owner="director"))
        if missing:
            row["missingWorker"]=True
        else:
            row.pop("missingWorker",None)
            if existing and not finished and not (signal or row.get("signal")):
                row.pop("dependencies",None)
                row["next"]="worker-present"
        if (signal or finished or missing) and row["next"]=="worker-present":
            row["next"]="select-replacement"
        if signal:
            row["signal"]=signal
        if finished:
            row["finished"]=True
            action.update(status="settled",disposition="interrupted")
            if evidence:
                action["interruptedEvidence"]=evidence
            row["evidenceState"]="captured" if evidence else "await-source-readback"
            next_stage="recover-development" if action["ordinal"]-refunded_turns(state,action["issue"],"development")<5 else "owner-decision"
            task.update(stage=next_stage,active=None,interruptedWorker=receipt)
            if next_stage=="owner-decision":
                action["disposition"]="exhausted"
                from .reviews import assign_review
                assign_review(state,action,cfg.get("acknowledgmentDeadlineSeconds") or 1800,observed_at=int(time.time()))
        try:
            store.append(tip,state)
            return row
        except Conflict:
            continue
    raise Conflict("worker release observation changed")


def release_gone(state, action, now):
    """Settle a developer turn whose worker container no longer exists, as an observed exit settles it: the turn is
    interrupted and not counted, and a registered Task it was the active turn of goes to recover-development, where
    its next developer starts from what this one left in its checkout."""
    receipt = action["id"]
    closed = dict(action.get("idleClosed") or dict(terminal=action.get("terminal"), reminders=0, at=now), toolOutage=True,
                  containerGone=True)
    action.update(status="settled", disposition="interrupted", settledAt=now, idleClosed=closed)
    for route in state.get("repairQueue", {}).get("routes", []):
        if route["issue"] == action["issue"] and (route.get("selection") or {}).get("receipt") == receipt:
            route.pop("selection")
            route.pop("checkedSlot", None)
    task = state.get("tasks", {}).get(str(action["issue"]))
    if action.get("repairPr") or not task or task.get("active") != receipt:
        return
    row = state.setdefault("workerRefills", {}).setdefault(receipt, dict(issue=action["issue"], source=receipt,
                                                                          next="select-replacement", owner="director"))
    row.pop("missingWorker", None)
    row.update(finished=True, evidenceState="await-source-readback")
    task.update(stage="recover-development", active=None, interruptedWorker=receipt)


def release_repair(store, receipt, owner, observed, area, enabled):
    for _ in range(8):
        tip, state = store.read()
        check_epoch(state, observed["epoch"])
        action = state["actions"][receipt]
        if (not enabled() or state["owner"] != owner or action["status"] != observed["status"]
                or action.get("terminal") != observed.get("terminal")
                or (action["status"] == "launched" and (area/"outbox/ack.json").exists())
                or (area/"outbox/settle.json").exists()):
            return
        action.update(status="settled", disposition="interrupted", settledAt=int(time.time()))
        for route in state.get("repairQueue", {}).get("routes", []):
            if route["issue"] == action["issue"] and route.get("selection", {}).get("receipt") == receipt:
                route.pop("selection")
                route.pop("checkedSlot", None)
        try:
            store.append(tip, state)
            return action
        except Conflict:
            continue
    raise Conflict("repair worker exit changed during reconciliation")


def recover_evidence(cfg,store,receipt,terminal,enabled):
    for _ in turns(store, 8):
        tip,state=store.read()
        if (not enabled() or state["owner"]!=dict(machine=cfg["machine"],terminal=terminal)
                or not state.get("workerRefills",{}).get(receipt,{}).get("finished")):
            raise Refused("recovery requires the owning Director and confirmed worker exit")
        action=state["actions"][receipt]
        if action.get("interruptedEvidence"):
            return
        task=state["tasks"][str(action["issue"])]
        if task.get("interruptedWorker")!=receipt or task["stage"] not in {"recover-development","owner-decision"}:
            raise Refused("recovery no longer belongs to this Task")
        try:
            action["interruptedEvidence"]=capture(cfg,action_area(cfg,receipt),action,task)
            state["workerRefills"][receipt]["evidenceState"]="captured"
        except (ValueError,KeyError,OSError) as error:
            raise LaunchHeld("original developer files or approved scope could not be verified") from error
        try:
            store.append(tip,state)
            return
        except Conflict:
            continue
    raise Conflict("interrupted work changed during recovery")


def refresh_dependencies(channel,receipt,owner,epoch,*,clock=time.time,observe=None,force=False):
    """Record native release evidence independently of the original worker's prose."""
    now=int(clock())
    tip,state=channel.store.read()
    check_epoch(state,epoch)
    if state["owner"]!=owner or not channel.enabled():
        return
    refill=state["workerRefills"][receipt]
    if not (refill.get("signal") or refill.get("missingWorker")):
        return
    prior=refill.get("dependencies",{})
    missing=bool(refill.get("missingWorker"))
    if not force and prior.get("checkAt",0)>now and prior.get("missingWorker")==missing:
        return prior
    binding=project_binding(channel.cfg["worktree"])
    if binding["slug"]!=state["project"]:
        raise Refused("dependency check belongs to another project")
    try:
        graph=(observe or dependency_graph)(binding,refill["issue"])
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as error:
        graph=dict(issue=refill["issue"],unknown=fault(error),leaves=[],cycles=[],edges={})
    evidence=hashlib.sha256(canonical(graph)).hexdigest()
    interval=channel.cfg.get("acknowledgmentDeadlineSeconds") or 1800
    unchanged=prior.get("evidence")==evidence and prior.get("missingWorker")==missing
    deadline=prior["due"] if unchanged else now if missing else now+interval
    result=dict(evidence=evidence,owner=owner,missingWorker=missing,checkAt=now+min(60,interval),due=deadline,
                leaves=graph["leaves"],cycles=graph["cycles"],release=graph["edges"])
    root=str(refill["issue"])
    result["observedPrerequisites"]=bool(prior.get("observedPrerequisites") or graph["edges"].get(root))
    if root in graph["edges"]:
        previous={r["number"] for r in prior.get("release",{}).get(root,[]) if r["repository"].casefold()==binding["slug"].casefold()}
        current={r["number"] for r in graph["edges"][root] if r["repository"].casefold()==binding["slug"].casefold()}
        removed=previous-current-set(graph.get("closed",{}).get(root,[]))
        result["removedEdges"]=prior.get("removedEdges",[]) if unchanged else sorted(removed)
    if unchanged and "delivery" in prior:
        result["delivery"]=prior["delivery"]
    if "unknown" in graph:
        result["unknown"]=graph["unknown"]
    if prior!=result:
        refill["dependencies"]=result
        channel.store.append(tip,state)
    return result


def resume_released_dependency(channel,receipt,owner,epoch):
    from .tracker import ready_in_checkout
    from .director_channel import mailbox
    from .herdr import find_director
    _,state=channel.store.read()
    if state["owner"]!=owner or state["epoch"]!=epoch or not channel.enabled():
        return
    row=state["workerRefills"][receipt]
    issue=row["issue"]
    task=state["tasks"][str(issue)]
    dep=row.get("dependencies",{})
    if (not dep.get("observedPrerequisites") or issue not in dep["leaves"]
            or task.get("interruptedWorker")!=receipt or task["stage"]!="recover-development"):
        return
    launch=state["directorLaunch"]
    if find_director(launch["id"],channel.cfg["worktree"])!=owner["terminal"]:
        return
    try:
        require_capacity(state,channel.broker.capacity,issue)
        if ready_in_checkout(channel.cfg["worktree"],issue):
            return channel.recover_development(mailbox(channel.cfg,launch["id"]),issue,state,owner["terminal"])
    except (CapacityFull,LaunchHeld):
        return


def dependency_delivery(channel,receipt,owner,epoch,*,clock=time.time,run=subprocess.run):
    """Claim one Director notification per observed graph and retain the transport result."""
    tip,state=channel.store.read()
    if not channel.enabled() or state["owner"]!=owner or state["epoch"]!=epoch:
        return
    refill=state["workerRefills"][receipt]
    dep=refill.get("dependencies")
    now=int(clock())
    task=state["tasks"].get(str(refill["issue"]),{})
    if (refill.get("finished") and task.get("stage")!="recover-development" or not dep or dep.get("delivery")
            or (not dep["cycles"] and dep["due"]>now)):
        return
    from .herdr import address,find_director
    launch=state.get("directorLaunch") or {}
    terminal=address(owner["terminal"])
    try:
        verified=launch.get("id") and find_director(launch["id"],channel.cfg["worktree"])==terminal
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError):
        verified=False
    if not verified:
        dep["delivery"]=dict(state="delivery-failed",at=now,reason="registered Director terminal unavailable")
        channel.store.append(tip,state)
        return
    dep["delivery"]=dict(state="claimed",at=now)
    channel.store.append(tip,state)
    try:
        sent=run(["hc","send",terminal,"start"],capture_output=True,timeout=10)
        outcome="sent" if sent.returncode==0 else "delivery-failed"
    except (OSError,subprocess.TimeoutExpired):
        outcome="delivery-unconfirmed"
    for _ in range(8):
        tip,live=channel.store.read()
        if live["owner"]!=owner or live["epoch"]!=epoch:
            return
        current=live["workerRefills"][receipt]["dependencies"]
        if current["evidence"]!=dep["evidence"] or current.get("delivery",{}).get("state")!="claimed":
            return
        current["delivery"]=dict(state=outcome,at=now)
        try:
            channel.store.append(tip,live)
            return
        except Conflict:
            continue
    raise Conflict("dependency notification awaits readback")


def acknowledge_dependencies(store,owner,epoch,graph,*,clock=time.time):
    evidence=hashlib.sha256(canonical(graph)).hexdigest()
    for _ in range(8):
        tip,state=store.read()
        if state["epoch"]!=epoch or state["owner"]!=owner:
            raise Refused("dependency acknowledgment belongs to the current Director")
        changed=False
        for record in state.get("workerRefills",{}).values():
            dep=record.get("dependencies",{})
            delivery=dep.get("delivery",{})
            if (record["issue"]==graph["issue"] and dep.get("evidence")==evidence
                    and delivery.get("state") in {"claimed","sent","delivery-unconfirmed","delivery-failed"}):
                dep["delivery"]=dict(delivery,state="acknowledged",acknowledgedAt=int(clock()))
                changed=True
        if not changed:
            return
        try:
            store.append(tip,state)
            return
        except Conflict:
            continue
    raise Conflict("dependency acknowledgment changed")


def dependency_waits(state):
    for key,row in state.get("workerRefills",{}).items():
        task=state["tasks"].get(str(row["issue"]),{})
        if ((row.get("signal") or row.get("missingWorker")) and task.get("stage") not in {"complete","done"}
                and (task.get("active")==key or task.get("stage") in {"recover-development","owner-decision"}
                     and task.get("interruptedWorker")==key)):
            yield key


def check_dependency_wait(channel,key,owner,epoch,*,force=False):
    refresh_dependencies(channel,key,owner,epoch,force=force)
    resume_released_dependency(channel,key,owner,epoch)
    dispatch_dependency_leaf(channel,key,owner,epoch)
    dependency_delivery(channel,key,owner,epoch)


def dispatch_dependency_leaf(channel,receipt,owner,epoch):
    """Fill a later opening from the verified graph after the first replacement was delivered."""
    from .director_channel import mailbox
    from .herdr import find_director
    _,state=channel.store.read()
    row=state["workerRefills"][receipt]
    if not channel.enabled() or state["owner"]!=owner or state["epoch"]!=epoch or row["next"]!="replacement-dispatched":
        return
    dependency=row.get("dependencies",{})
    leaves=set(dependency.get("leaves",()))-{row["issue"],row["replacement"]}-set(map(int,state.get("landedTasks",{})))
    if not leaves:
        return
    try:
        require_capacity(state,channel.broker.capacity)
        launch=state["directorLaunch"]
        if find_director(launch["id"],channel.cfg["worktree"])!=owner["terminal"]:
            return
        tasks=state["tasks"]
        active={int(n) for n,t in tasks.items() if t["stage"] not in {"complete","done"}}
        for issue in sorted(leaves):
            origin=str(uuid.uuid5(uuid.NAMESPACE_URL,channel.cfg["project"]+"/dependency/"+receipt+"/"+str(issue)))
            task=tasks.get(str(issue))
            if task and (task.get("registrationOrigin")!=origin or task.get("active") or task["stage"]!="plan"):
                continue
            if not task:
                choice=channel.select((),set(map(int,tasks)),active,epoch,origin=origin,eligible={issue})
                if choice["next"]!="dispatch":
                    continue
            _,current=channel.store.read()
            if current["owner"]!=owner or current["epoch"]!=epoch or not channel.enabled():
                return
            return channel.dispatch(mailbox(channel.cfg,launch["id"]),dict(issue=issue,nonce=origin),current)
    except (CapacityFull,LaunchHeld):
        return


def refill(channel,area,receipt,owner,epoch):
    origin=str(uuid.uuid5(uuid.NAMESPACE_URL,channel.cfg["project"]+"/refill/"+receipt))
    _,state=channel.store.read()
    row=state["workerRefills"][receipt]
    if row["next"]!="select-replacement" or not channel.enabled() or state["owner"]!=owner:
        return
    check_epoch(state,epoch)
    tasks=state["tasks"]
    issue=row.get("selectedIssue") or next((int(n) for n,t in tasks.items() if t.get("registrationOrigin")==origin),None)
    try:
        if issue is None:
            if state.get("taskIntakePaused"):
                return
            require_capacity(state,channel.broker.capacity)
            for task in tasks.values():
                split=task.get("splitDelivery")
                if not split or task.get("stage")!="await-split-delivery":
                    continue
                candidate=channel.split_task(dict(id=split["receipt"],targets=split["targets"]),owner,epoch)
                if candidate["next"]=="dispatch":
                    issue=candidate["issue"]
                    break
        if issue is None:
            landed=set(map(int,state.get("landedTasks",{})))
            claimed=set(map(int,tasks))|landed
            active={int(n) for n,t in tasks.items() if int(n) not in landed and t["stage"] not in {"complete","done"}}
            dependency=row.get("dependencies") or {}
            leaves=set(dependency.get("leaves",()))-{row["issue"]}
            choice=channel.select((),claimed,active,epoch,origin=origin,eligible=leaves) if leaves else None
            if not choice or choice["next"] in {"no-eligible-task","correct-task-readiness"}:
                choice=channel.select((),claimed,active,epoch,origin=origin)
            if choice["next"]!="dispatch":
                return
            issue=choice["issue"]
        tip,current=channel.store.read()
        check_epoch(current,epoch)
        if current["owner"]!=owner or not channel.enabled():
            return
        pending=current["workerRefills"][receipt]
        if pending["next"]!="select-replacement":
            return
        if "selectedIssue" not in pending:
            pending["selectedIssue"]=issue
            try:
                channel.store.append(tip,current)
            except Conflict:
                return
        else:
            issue=pending["selectedIssue"]
        action=channel.dispatch(area,dict(nonce=origin,issue=issue),current)
    except (CapacityFull,LaunchHeld):
        return
    if action.get("status")=="reserved":
        return  # Keep observing the original receipt until delivery is confirmed.
    for _ in range(8):
        tip,state=channel.store.read()
        check_epoch(state,epoch)
        if state["owner"]!=owner:
            raise Refused("refill owner changed")
        row=state["workerRefills"][receipt]
        if row["next"]!="select-replacement":
            return
        row.update(next="replacement-dispatched",replacement=issue,replacementReceipt=action["id"])
        try:
            channel.store.append(tip,state)
            return
        except Conflict:
            continue
    raise Conflict("replacement receipt awaits reconciliation")
