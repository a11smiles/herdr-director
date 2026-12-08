"""Perform and recover the first operational action of a project Director."""
import subprocess
import time
import uuid

from .broker import CapacityFull,require_capacity
from .admission import LaunchHeld
from .dispatch import BudgetExhausted,Refused
from .journal import Conflict
from .directions import effective
from .context import stop_guidance
from .reviews import ReviewStopped
from .herdr import find_launch


def deliver_handoff(channel,owner,epoch,key,text):
    from .herdr import find_director
    tip,state=channel.store.read()
    entry=state.get("directorHandoffs",{}).get(str(epoch),{}).get(key)
    if (state["owner"]!=owner or state["epoch"]!=epoch or not channel.enabled() or
            entry in ("delivered","already-finished")):
        return
    if find_director(state["directorLaunch"]["id"],channel.cfg["worktree"])!=owner["terminal"]:
        return
    marker=str(uuid.uuid5(uuid.NAMESPACE_URL,f"{epoch}/{key}"))
    observed=False
    if entry:
        if isinstance(entry,dict) and entry["until"]>time.time():
            return
        history=subprocess.run(["hc","read","--lines","10000",owner["terminal"]],capture_output=True,text=True,timeout=15,check=True)
        observed=marker in history.stdout or (entry=="claimed" and text[:70] in history.stdout)
    state.setdefault("directorHandoffs",{}).setdefault(str(epoch),{})[key]=dict(until=int(time.time())+60)
    channel.store.append(tip,state)
    sent=None if observed else subprocess.run(["hc","send",owner["terminal"],text+" [handoff "+marker+"]"],capture_output=True,timeout=15)
    for _ in range(8):
        tip,state=channel.store.read()
        entries=state["directorHandoffs"][str(epoch)]
        if sent and sent.returncode:
            entries.pop(key,None)
        else:
            entries[key]="delivered"
        try:
            channel.store.append(tip,state)
            break
        except Conflict:
            continue


def continue_queue(channel,area,owner,epoch):
    from .config import project_binding
    from .task_completion import task_status
    _,state=channel.store.read()
    # A settled QA terminal can still occupy the final project slot.
    for row in state["actions"].values():
        if row.get("existingPr") and row["stage"]=="qa" and row["status"]=="settled" and row["epoch"]==epoch:
            key=row["id"]
            if state.get("directorHandoffs",{}).get(str(epoch),{}).get(key)=="already-finished":
                continue
            binding=project_binding(channel.cfg["worktree"])
            finished=binding["project"]["tracker"]["completion"]["finished"]
            status=task_status(binding,row["issue"])
            if status in finished:
                tip,live=channel.store.read()
                if live["owner"]==owner and live["epoch"]==epoch and channel.enabled():
                    live.setdefault("directorHandoffs",{}).setdefault(str(epoch),{})[key]="already-finished"
                    channel.store.append(tip,live)
            elif status:
                deliver_handoff(channel,owner,epoch,key,
                    f"QA for #{row['issue']} on PR #{row['existingPr']} settled {row['disposition']} at {row['inputHead']}. "
                    f"Read process-director review-evidence {row['issue']}, release the settled worker slot through the "
                    "session cleanup procedure, and carry this task through the project's delivery gates. "
                    "Delegate independent review. Continue the eligible queue without requesting a task number.")
    cycle=first_action(channel,area,owner,epoch,wake=True)
    action=cycle.get("action",{})
    route=action.get("next")
    if route=="existing-pr-qa" and action["status"] in {"launched","acknowledged"}:
        deliver_handoff(channel,owner,epoch,"launch/"+action["receipt"],
            f"The queue delegated Task #{action['issue']} PR #{action['pr']} to QA at {action['head']}. "
            f"Monitor process-director session {action['receipt']}, continue the task from its signed settlement, "
            "and select the next eligible work. The assigned worker owns QA execution.")
    if route in {"resume-existing-pr","reconcile-existing-task-history","resolve-inconsistent-plan-history"}:
        issues=action.get("issues") or [action.get("issue")]
        key=f"{route}/{issues}/{action.get('head','')}"
        deliver_handoff(channel,owner,epoch,key,
            f"The project queue selected {issues} for {route}. Read process-director resume and the current tracker "
            "state. Continue eligible work under the project's original gates, delegating task work to its assigned "
            "workers. Use the Governor for implementation decisions. Continue without asking the owner which issue to pick.")
    return cycle


def record(store,owner,epoch,change):
    for _ in range(8):
        tip,state=store.read()
        if not state or state["owner"]!=owner or state["epoch"]!=epoch:
            raise Refused("Director bootstrap ownership changed")
        prior=state.get("directorBootstrap")
        if prior is None or prior["epoch"]!=epoch:
            prior=dict(epoch=epoch,cycle=1)
        updated=change(dict(prior))
        if updated==state.get("directorBootstrap"):
            return updated
        state["directorBootstrap"]=updated
        try:
            store.append(tip,state)
            return updated
        except Conflict:
            continue
    raise Conflict("Director bootstrap state changed during verification")


def first_action(channel,area,owner,epoch,*,wake=False,clock=None):
    store=channel.store
    clock=clock or time.time
    now=int(clock())
    def begin(prior):
        due=prior.get("wakeAt")
        if wake and "action" in prior and (due is None or due<=now):
            following=dict(epoch=epoch,cycle=prior["cycle"]+1)
            if "pendingIssue" in prior:
                following.update(pendingIssue=prior["pendingIssue"],dispatchOrigin=prior["dispatchOrigin"])
            return following
        return prior
    cycle=record(store,owner,epoch,begin)
    if "action" in cycle:
        return cycle
    origin=cycle.get("dispatchOrigin") or str(uuid.uuid5(uuid.NAMESPACE_URL,f"{channel.cfg['project']}/director-start/{epoch}/{cycle['cycle']}"))
    _,state=store.read()
    directions=[r["id"] for r in effective(channel.cfg,state,None,None)]
    tasks=state.get("tasks",{})
    selected=cycle.get("pendingIssue") or next((int(number) for number,t in tasks.items() if t.get("registrationOrigin")==origin),None)
    ongoing=sorted((r for r in state["actions"].values() if r["status"]!="settled"),
                   key=lambda r:(r.get("transport")!="not-sent",r["id"]))
    waiting=sorted((int(n),t) for n,t in tasks.items() if t.get("scope_evidence") and not t["active"]
                   and t["stage"] not in {"complete","done"} and n not in state.get("landedTasks",{}))
    wait=False
    if channel.enabled() and selected is None and ongoing and all(r.get("terminal") for r in ongoing):
        cap,live=channel.broker.capacity()
        from .director import occupied_issues
        if all(r["terminal"] in live for r in ongoing) and len(occupied_issues(state,live))<cap:
            ongoing=[]
    if not channel.enabled():
        action=dict(next="observe-project-hold")
        wait=True
    elif selected is None and ongoing:
        _,live=channel.broker.capacity()
        row=ongoing[0]
        if row["status"]=="reserved" and row.get("transport") in {"not-sent","send-claimed"}:
            row=channel.recover_delivery(row)
            _,live=channel.broker.capacity()
        measured=find_launch(row["id"],owner["terminal"],channel.cfg["worktree"])
        action=dict(next="reconcile-existing-action",receipt=row["id"],stage=row["stage"],
                    observed=bool(measured and measured in live and row.get("terminal") in (None,measured)))
        wait=True
    else:
        try:
            if selected is None and waiting:
                issue,task=waiting[0]
                guidance=stop_guidance(state,issue)
                if guidance or task["stage"] not in {"plan","refinement"}:
                    def recover(prior):
                        if prior["cycle"]==cycle["cycle"] and "action" not in prior:
                            prior.update(action=guidance or dict(next="reconcile-existing-stage",issue=issue,stage=task["stage"]),
                                         directions=directions,wakeAt=(int(clock())//60+1)*60)
                        return prior
                    return record(store,owner,epoch,recover)
                selected=issue
            if selected is None and state.get("taskIntakePaused"):
                action=dict(next="no-eligible-task",reason="new task assignments are paused")
            elif selected is None:
                require_capacity(state,channel.broker.capacity)
                landed=set(map(int,state.get("landedTasks",{})))
                in_progress={r["issue"] for r in state["actions"].values() if r["status"]!="settled" and r.get("issue")}
                claimed=set(map(int,tasks))|landed|in_progress
                active={int(n) for n,t in tasks.items() if int(n) not in landed and t["stage"] not in {"complete","done"}}
                action=channel.select((),claimed,active|in_progress,epoch,origin=origin)
                if action["next"]=="dispatch":
                    selected=action["issue"]
            if selected is not None:
                _,current=store.read()
                if current["owner"]!=owner or current["epoch"]!=epoch or not channel.enabled():
                    raise Refused("Director bootstrap lost its project authorization")
                if [r["id"] for r in effective(channel.cfg,current,None,None)]!=directions:
                    raise Refused("applicable project instructions changed during Director bootstrap")
                receipt=channel.dispatch(area,dict(issue=selected,nonce=origin),current)
                action=dict(next="dispatched",issue=selected,receipt=receipt["id"],stage=receipt["stage"])
            else:
                wait=action["next"] in {"no-eligible-task","refresh-selection","await-requirement-review","await-existing-pr-ci"}
        except CapacityFull:
            action=dict(next="observe-capacity")
            wait=True
        except LaunchHeld as held:
            action=dict(next="await-project-admission",issue=selected,reason=str(held))
            wait=True
        except (BudgetExhausted,ReviewStopped):
            if selected is None:
                raise
            _,current=store.read()
            action=stop_guidance(current,selected) or dict(next="route-owner-decision",issue=selected)
    def finish(prior):
        if prior["cycle"]!=cycle["cycle"] or "action" in prior:
            return prior
        prior["action"]=action
        prior["directions"]=directions
        prior["wakeAt"]=(int(clock())//60+1)*60
        if wait and selected is not None:
            prior.update(pendingIssue=selected,dispatchOrigin=origin)
        else:
            prior.pop("pendingIssue",None)
            prior.pop("dispatchOrigin",None)
        return prior
    return record(store,owner,epoch,finish)
