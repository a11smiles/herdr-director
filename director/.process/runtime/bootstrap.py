"""Perform and recover the first operational action of a project Director."""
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
        if wake and due is not None and due<=now:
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
                                         directions=directions)
                        return prior
                    return record(store,owner,epoch,recover)
                selected=issue
            if selected is None:
                require_capacity(state,channel.broker.capacity)
                landed=set(map(int,state.get("landedTasks",{})))
                claimed=set(map(int,tasks))|landed
                active={int(n) for n,t in tasks.items() if int(n) not in landed and t["stage"] not in {"complete","done"}}
                action=channel.select((),claimed,active,epoch,origin=origin)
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
        if wait:
            prior["wakeAt"]=(int(clock())//60+1)*60
            if selected is not None:
                prior.update(pendingIssue=selected,dispatchOrigin=origin)
        return prior
    return record(store,owner,epoch,finish)
