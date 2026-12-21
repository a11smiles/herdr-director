"""Perform and recover the first operational action of a project Director."""
from concurrent.futures import ThreadPoolExecutor
import subprocess
import sys
import time
import uuid

from .broker import CapacityFull,require_capacity
from .admission import LaunchHeld
from .dispatch import BudgetExhausted,NoSeat,Refused
from .journal import Conflict
from .directions import effective
from .director import next_bootstrap_cycle
from .context import stop_guidance
from .reviews import ReviewStopped
from .herdr import find_launch,terminal_identity
from .owner_stop import parked as task_parked


def deliver_handoff(channel,owner,epoch,key):
    from .herdr import find_director
    from .journal import settle
    _,state=channel.store.read()
    def unclaimed(state):
        entry=state.get("directorHandoffs",{}).get(str(epoch),{}).get(key)
        return not (state["owner"]!=owner or state["epoch"]!=epoch or not channel.enabled() or
                    entry in ("delivered","already-finished") or isinstance(entry,dict) and entry["until"]>time.time())
    if not unclaimed(state):
        return
    if find_director(state["directorLaunch"]["id"],channel.cfg["worktree"])!=owner["terminal"]:
        return
    claim = dict(until=int(time.time())+60)
    def claimed(state):
        if not unclaimed(state):
            return False
        state.setdefault("directorHandoffs",{}).setdefault(str(epoch),{})[key]=claim
    if settle(channel.store,claimed) is None:
        return
    sent=subprocess.run(["hc","send",owner["terminal"],"start"],capture_output=True,timeout=15)
    finish_handoff(channel.store, owner, epoch, key, claim, sent.returncode == 0)


def finish_handoff(store, owner, epoch, key, claim, delivered):
    for _ in range(8):
        tip,state=store.read()
        entries = state.get("directorHandoffs", {}).get(str(epoch), {})
        if state["epoch"] != epoch or state["owner"] != owner or entries.get(key) != claim:
            return
        if not delivered:
            entries.pop(key,None)
        else:
            entries[key]="delivered"
        try:
            store.append(tip,state)
            break
        except Conflict:
            continue


def continue_queue(channel,area,owner,epoch):
    from .director_channel import past_conflicts
    # An unfinished cycle is taken up where it stood, so a pass that lost a journal race is simply run again.
    cycle=past_conflicts(lambda:first_action(channel,area,owner,epoch,wake=True),what="Director cycle")
    action=cycle.get("action",{})
    route=action.get("next")
    if route in {"reconcile-existing-task-history","resolve-inconsistent-plan-history"}:
        issues=action.get("issues") or [action.get("issue")]
        key=f"{route}/{issues}/{action.get('head','')}"
        try:
            deliver_handoff(channel,owner,epoch,key)
        except Conflict:
            # The handoff is claimed again on the next pass; the cycle this pass recorded stands.
            pass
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


def released_hold(cycle,enabled):
    return (cycle.get("action") or {}).get("next")=="observe-project-hold" and enabled()


def initial_worker(state,issue,origin):
    receipt=state.get("issueTeams",{}).get(str(issue))
    action=state["actions"].get(receipt,{})
    if action.get("epoch")==state["epoch"] and action.get("terminal") and action["status"]!="settled":
        return action


def recovery_owns_stage(state,number,task):
    from .task_recovery import assignment
    entry=state.get("taskRecovery",{}).get(number)
    return bool(entry and entry["source"]==assignment(state,number,task)["source"])


def dispatch_start_group(channel,area,state,selected,origin):
    group={int(key):task for key,task in state.get("tasks",{}).items()
           if task.get("startGroup")==origin and task.get("slotEpoch")==state["epoch"]
           and task["stage"]=="plan" and not task.get("active") and not task.get("candidatePlan")}
    # Launch in selection order: the selected Task, then its siblings in the order they were registered.
    members={issue:task["registrationOrigin"] for issue,task in sorted(group.items(),key=lambda row:(row[1].get("groupOrder",0),row[0]))}
    members.pop(selected,None)
    members={selected:origin,**members}
    def launch(issue,nonce):
        _,live=channel.store.read()
        if live["owner"]!=state["owner"] or live["epoch"]!=state["epoch"] or not channel.enabled():
            raise Refused("Director lost its authorization before architect dispatch")
        return initial_worker(live,issue,nonce) or channel.dispatch(area,dict(issue=issue,nonce=nonce),live)
    if len(members)==1:
        return launch(selected,origin)
    # Concurrent on purpose (one slow architect must not delay the others), submitted in selection order.
    with ThreadPoolExecutor(max_workers=len(members)) as pool:
        jobs={issue:pool.submit(launch,issue,nonce) for issue,nonce in members.items()}
        for issue,job in jobs.items():
            if issue!=selected:
                try:
                    job.result()
                except (CapacityFull,LaunchHeld,Conflict,Refused):
                    # The signed reservation remains available to the existing recovery scheduler.
                    continue
        return jobs[selected].result()


def launched_issue(action):
    return action.get("next")=="dispatched" or (action.get("next")=="existing-pr-qa"
        and action.get("status") in {"launched","acknowledged"} and bool(action.get("terminal")))


def still_at_capacity(channel,state,saved):
    action=saved.get("action",{})
    if action.get("next")!="reconcile-existing-action" or not action.get("observed") or not channel.enabled():
        return False
    work=[r for r in state["actions"].values() if r["status"]!="settled" and r["stage"]!="backlog-filing"]
    if not any(r["id"]==action["receipt"] for r in work):
        return False
    from .director import occupied_issues
    limit,live=channel.broker.capacity()
    return (all(r.get("terminal") in live for r in work)
            and len(occupied_issues(state,live))>=limit
            and saved.get("directions")==[r["id"] for r in effective(channel.cfg,state,None,None)])


def seat_is_free(channel,state):
    """Whether the project has a team seat nobody holds."""
    from .director import occupied_issues
    cap,live=channel.broker.capacity()
    return len(occupied_issues(state,live))<cap


def finish_unsent(channel,row):
    """Finish a reserved send that never left, without letting its failure end the pass that fills the free seats."""
    if row["status"]=="reserved" and row.get("transport") in {"not-sent","send-claimed"}:
        try:
            channel.recover_delivery(row)
        except (Refused,RuntimeError,OSError,subprocess.SubprocessError):
            # The recovery scheduler keeps the reservation and finishes it.
            pass


def startable_first(state,waiting):
    """The first registered waiting Task this pass can start by itself, else the first one that waits."""
    return next(((issue,task) for issue,task in waiting
                 if task["stage"] in {"plan","refinement"} and not stop_guidance(state,issue)),waiting[0])


PASS_OVER_LIMIT=20
FAST_AFTER=5      # seconds to the next pass while a free seat has a queue to take it
FAST_PASSES=6     # such passes in a row before the pass goes back to its minute


def next_wake(channel,state,prior,at):
    """When the next pass is due and whether it is an early one. A pass that seats nothing waits for the next minute,
    unless a seat is free and a Task waits for it: then the next pass is a few seconds off, or at the moment a Task that
    yielded its seat stops resting, for a few passes in a row. Nothing that is free and nobody waits for runs early."""
    minute=(at//60+1)*60
    try:
        if not channel.enabled() or not seat_is_free(channel,state) or prior.get("fast",0)>=FAST_PASSES:
            return minute,False
        from .director import slot_queue
        if slot_queue(state,at):
            return min(minute,at+FAST_AFTER),True
        from .seat_yield import REST
        ends=[task["slotYielded"]+REST for task in state.get("tasks",{}).values()
              if task.get("slotYielded") and task.get("slotWait")==task["slotYielded"]
              and (task.get("seatYields") or [{}])[-1].get("kind") not in ("files","held","process")]
        ends=[end for end in ends if end>=at]
        if ends:
            return min(minute,min(ends)+1),True
    except (Refused,RuntimeError,OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError):
        pass
    return minute,False
_PASSED_OVER=set()


def note_passed_over(issue,held):
    """Say once for each Task and reason that a pick which could not start was passed over."""
    reason=" ".join(str(held).split())[:200]
    if (issue,reason) not in _PASSED_OVER:
        _PASSED_OVER.add((issue,reason))
        print(f"Task #{issue} passed over in selection, the next candidate is tried: {reason}",file=sys.stderr,flush=True)


def first_action(channel,area,owner,epoch,*,wake=False,clock=None):
    store=channel.store
    clock=clock or time.time
    now=int(clock())
    def begin(prior):
        due=prior.get("wakeAt")
        if released_hold(prior,channel.enabled) or (wake and "action" in prior and (due is None or due<=now)):
            return next_bootstrap_cycle(prior)
        return prior
    cycle=record(store,owner,epoch,begin)
    if "action" in cycle:
        return cycle
    origin=cycle.get("dispatchOrigin") or str(uuid.uuid5(uuid.NAMESPACE_URL,f"{channel.cfg['project']}/director-start/{epoch}/{cycle['cycle']}"))
    _,state=store.read()
    queue=state.get("repairQueue")
    from .review_repair import current_inventory
    if queue and not current_inventory(state) and channel.enabled():
        from .config import project_binding
        from .review_repair import refresh_after_start
        refresh_after_start(channel,project_binding(channel.cfg["worktree"]))
        _,state=store.read()
        if state["owner"]!=owner or state["epoch"]!=epoch or not current_inventory(state):
            raise Refused("Director cannot select work before the current repair inventory is ready")
    if channel.enabled():
        # A seat kept for the blocker of a held Task is taken by that blocker in this pass, whatever else is pending.
        from .kept_seat import finish_kept
        if finish_kept(channel):
            _,state=store.read()
    directions=[r["id"] for r in effective(channel.cfg,state,None,None)]
    tasks=state.get("tasks",{})
    selected=cycle.get("pendingIssue") or next((int(number) for number,t in tasks.items() if t.get("registrationOrigin")==origin),None)
    if selected is not None:
        from .seat_yield import no_team_reason
        none=no_team_reason(state,selected,asking=True)
        if none:
            # A pick that takes no seat is dropped, never tried again: the pass goes on to its next action.
            note_passed_over(selected,"the pull request takes no seat: "+none)
            selected=None
    from .dispatch_wait import unseated
    if selected is not None and unseated(state,selected):
        # A pick the process holds takes no seat: it never keeps the registered queue, or selection, from this pass.
        selected=None
    delivery=[r for r in state["actions"].values() if r["status"]!="settled" and r["stage"]!="backlog-filing"]
    ongoing=sorted(delivery,
                   key=lambda r:(r.get("transport")!="not-sent",r["id"]))
    # A Task whose lead is already launched waits for nothing from this pass: handing it out again would only
    # rewrite the journal until the recovery pass tracked it, and keep every other writer losing meanwhile.
    from .seat_yield import no_team_reason
    waiting=sorted((int(n),t) for n,t in tasks.items() if t.get("scope_evidence") and not t["active"]
                   and t["stage"] not in {"complete","done"} and n not in state.get("landedTasks",{})
                   and not recovery_owns_stage(state,n,t) and not task_parked(t)
                   and not initial_worker(state,int(n),None) and not no_team_reason(state,int(n),asking=True))
    def choose(current,passed):
        """What selection answers now, with the picks passed over in this pass left out."""
        if current.get("taskIntakePaused"):
            return dict(next="no-eligible-task",reason="new task assignments are paused")
        require_capacity(current,channel.broker.capacity)
        landed=set(map(int,current.get("landedTasks",{})))
        in_progress={r["issue"] for r in current["actions"].values()
                     if r["status"]!="settled" and r["stage"]!="backlog-filing" and r.get("issue")}
        claimed=set(map(int,current.get("tasks",{})))|landed|in_progress|set(passed)
        active={int(n) for n,t in current.get("tasks",{}).items() if int(n) not in landed and t["stage"] not in {"complete","done"}}
        return channel.select((),claimed,active|in_progress,epoch,origin=origin,start_group=True)
    wait=False
    free=False
    passed=set()
    if channel.enabled() and selected is None:
        free=seat_is_free(channel,state)
        if free and ongoing:
            # A free team slot is never left to wait on work that is already out, whether that turn is open, still
            # being launched or due for recovery: this pass seats the next Task, a blocker first, then the queue,
            # then the backlog (require_slot keeps that order). A send that never left is still finished first.
            finish_unsent(channel,ongoing[0])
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
        measured=find_launch(*terminal_identity(state,row["id"]),channel.cfg["worktree"])
        action=dict(next="reconcile-existing-action",receipt=row["id"],stage=row["stage"],
                    observed=bool(measured and measured in live and row.get("terminal") in (None,measured)))
        wait=True
    else:
        try:
            if selected is None and waiting:
                issue,task=startable_first(state,waiting) if free else waiting[0]
                guidance=stop_guidance(state,issue)
                if free and (guidance or task["stage"] not in {"plan","refinement"}):
                    # Every registered Task that waits is past its plan and holds its own seat: the free seat is
                    # offered to the slot queue and the backlog in this same pass.
                    issue=None
                elif guidance or task["stage"] not in {"plan","refinement"}:
                    def recover(prior):
                        if prior["cycle"]==cycle["cycle"] and "action" not in prior:
                            prior.update(action=guidance or dict(next="reconcile-existing-stage",issue=issue,stage=task["stage"]),
                                         directions=directions,wakeAt=(int(clock())//60+1)*60)
                        return prior
                    return record(store,owner,epoch,recover)
                if issue is not None:
                    selected=issue
            if selected is None:
                action=choose(state,frozenset())
                if action["next"]=="dispatch":
                    selected=action["issue"]
            while selected is not None:
                _,current=store.read()
                if current["owner"]!=owner or current["epoch"]!=epoch or not channel.enabled():
                    raise Refused("Director bootstrap lost its project authorization")
                if [r["id"] for r in effective(channel.cfg,current,None,None)]!=directions:
                    raise Refused("applicable project instructions changed during Director bootstrap")
                try:
                    receipt=initial_worker(current,selected,origin)
                    if receipt is None:
                        receipt=dispatch_start_group(channel,area,current,selected,origin)
                except (CapacityFull,BudgetExhausted,ReviewStopped):
                    raise
                except NoSeat:
                    # A pick that takes no seat is passed over without a word and without counting against the limit.
                    passed.add(selected)
                    action=choose(store.read()[1],passed)
                    selected=action["issue"] if action["next"]=="dispatch" else None
                    continue
                except Refused as held:
                    # A pick that cannot start (its machine admission or its dispatch is refused) is passed over in this
                    # pass and the next candidate is tried: it never keeps selection, or the slot queue behind it, waiting.
                    if len(passed)>=PASS_OVER_LIMIT:
                        raise
                    passed.add(selected)
                    note_passed_over(selected,held)
                    action=choose(store.read()[1],passed)
                    selected=action["issue"] if action["next"]=="dispatch" else None
                    continue
                action=dict(next="dispatched",issue=selected,receipt=receipt["id"],stage=receipt["stage"])
                break
            if selected is None:
                wait=action["next"] in {"no-eligible-task","refresh-selection","await-requirement-review","correct-task-readiness","await-existing-pr-ci"}
        except CapacityFull:
            action=dict(next="observe-capacity")
            wait=True
            if selected in passed:
                # The pick that was passed over is not the work that waits for a seat: it is not kept for the next pass.
                selected=None
        except LaunchHeld as held:
            action=dict(next="await-project-admission",issue=selected,reason=str(held))
            wait=True
        except (BudgetExhausted,ReviewStopped):
            if selected is None:
                raise
            _,current=store.read()
            action=stop_guidance(current,selected) or dict(next="route-owner-decision",issue=selected)
    woken=[]
    def finish(prior):
        if prior["cycle"]!=cycle["cycle"] or "action" in prior:
            return prior
        prior["action"]=action
        prior["directions"]=directions
        finished_at=int(clock())
        if launched_issue(action):
            prior["wakeAt"]=finished_at
            prior.pop("fast",None)
        else:
            # Asked once: the question reads the seats, and a slow answer inside the journal's retry loop is what lost the race.
            if not woken:
                woken.append(next_wake(channel,store.read()[1],prior,finished_at))
            prior["wakeAt"],early=woken[0]
            if early:
                prior["fast"]=prior.get("fast",0)+1
            else:
                prior.pop("fast",None)
        if wait and selected is not None:
            prior.update(pendingIssue=selected,dispatchOrigin=origin)
        else:
            prior.pop("pendingIssue",None)
            prior.pop("dispatchOrigin",None)
        return prior
    return record(store,owner,epoch,finish)
