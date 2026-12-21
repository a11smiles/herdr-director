"""A finished Task that only waits for its delivery review holds no team seat.

Its lead has nothing to do until the review speaks, so the lead is stood down and its terminal closed. A Ready
verdict ends the Task as before. A Not Ready that returns it to work puts it in the slot queue ahead of new work,
and the team service seats a replacement lead through the normal admission.
"""
import time

from . import blocked_seat, spend_brake

STOOD_DOWN = "awaits-delivery-review"
# Stages the process itself carries: no lead is called back for them.
PROCESS_STAGES = ("complete", "done", "owner-decision", "verify-task-completion", "publish-task-pr")


def team_lead(state, key):
    return state.get("actions", {}).get(state.get("issueTeams", {}).get(key)) or {}


def waits_for_review(state, key, task):
    """Whether this Task's seated lead has nothing left to do but wait for the delivery review."""
    lead = team_lead(state, key)
    if (task.get("stage") != "complete" or task.get("active") or key in state.get("landedTasks", {})
            or lead.get("epoch") != state.get("epoch") or not (lead.get("status") in ("launched", "acknowledged") or yielded(lead))
            or lead.get("readyReceipt") or not (task.get("publication") or {}).get("pr")):
        return False
    from .task_publication import returned_gate
    if returned_gate(state, key, task):
        # The process is measuring the gates its last Not Ready named: that ends before the lead is stood down.
        return False
    # A turn of its own still out (a recheck, a review the lead asked for) keeps the lead. The delivery review and a
    # backlog filing are not the lead's turns.
    return not any(row.get("issue") == int(key) and row.get("status") != "settled" and row.get("id") != lead.get("id")
                   and row.get("stage") not in ("delivery-review", "backlog-filing")
                   for row in state.get("actions", {}).values())


def yielded(lead):
    """Whether this lead gave up its seat while the process measured the published head (seat_yield): the Task that
    then finishes waits for its review like one whose lead was still seated, and receives the verdict the same way."""
    return lead.get("status") == "settled" and lead.get("disposition") == "interrupted" and bool(lead.get("seatYield"))


def stand_down(state, key):
    lead = team_lead(state, key)
    if yielded(lead):
        # Its place in the seat queue is given back with the seat: a Not Ready that returns it to work queues it again.
        for field in ("slotWait", "slotYielded", "slotResumed"):
            state["tasks"][key].pop(field, None)
    lead.update(status="settled", disposition=STOOD_DOWN)


def process_carried(state, key):
    """Whether this Task waits at a stage the process carries with no lead seated or on its way: its lead was stood down
    or ended with its Ready, and none is called back for such a stage. It needs no lead, so it holds no team seat: only
    a worker of its own that is still out does."""
    task = state.get("tasks", {}).get(key) or {}
    stage = str(task.get("stage") or "")
    lead = team_lead(state, key)
    here = lead.get("epoch") == state.get("epoch")
    # A lead that ended and waits to be replaced is no seat when the step it would be replaced for is the process's
    # own (the admission refuses that lead for the same reason: seat_yield.gates_measured).
    replaced = here and lead.get("status") == "settled" and lead.get("disposition") == "interrupted"
    if replaced:
        from .seat_yield import gates_measured
        replaced = not gates_measured(state, key)
    live = here and lead.get("status") != "settled" or replaced
    return not live and not task.get("active") and (stage in PROCESS_STAGES or stage.startswith("adjudicate"))


# How long a registered Task may hold a seat with no lead and no launch on its way before the seat is given back.
LEADERLESS_AFTER = 180
# When this broker first saw each Task in that state: (project, Task, epoch) -> seconds.
LEADERLESS_SEEN = {}


# How long the team service may take to replace an interrupted lead before the Task gives its seat back: a lead
# whose replacement is refused is no launch on its way.
REPLACE_AFTER = 600


def leaderless(state, key, task, replacing=False):
    """Whether this Task holds a seat by its registration alone: no lead is seated or on its way, no turn of it is
    out, and no stood-down or interrupted lead is left for the team service to call back or replace. With
    `replacing`, a lead that was interrupted and waits for its replacement is the one asked about."""
    stage = str(task.get("stage") or "")
    epoch = state.get("epoch")
    if (task.get("slotEpoch") != epoch or task.get("slotWait") or task.get("active") or key in state.get("landedTasks", {})
            or key in state.get("slotLent", {}) or stage in ("complete", "done", "recover-development", "await-split-delivery", "owner-decision")
            or process_carried(state, key)):
        return False
    lead = team_lead(state, key)
    waiting = lead.get("epoch") == epoch and lead.get("status") == "settled" and lead.get("disposition") == "interrupted"
    if waiting != replacing or (lead.get("epoch") == epoch and lead.get("status") == "settled" and lead.get("disposition") == STOOD_DOWN):
        return False
    return not any(row.get("issue") == int(key) and row.get("epoch") == epoch and row.get("status") != "settled"
                   for row in state.get("actions", {}).values())


def release_leaderless(task, now):
    """Give the seat back: the Task waits for the next free one ahead of new work, and its lead is seated for it then."""
    task.update(slotWait=now, slotYielded=now, slotResumed=True)


def process_holds_lead(state, key, task):
    """Whether a lead is seated for a Task whose owed step is the process's own (seat_yield.gates_measured): it holds a team
    seat for nothing, as no worker of the Task is out. The seat is given back on the pass that sees it, not after an idle
    wait: the Task is seated again when a stage needs a team (returned_to_work)."""
    lead = team_lead(state, key)
    if (task.get("active") or key in state.get("landedTasks", {}) or lead.get("epoch") != state.get("epoch")
            or lead.get("status") not in ("reserved", "launched", "acknowledged")):
        return False
    from .seat_yield import gates_measured
    if task.get("stage") not in ("verify-task-completion", "publish-task-pr"):
        return False
    # A turn of the Task's own still out (a review the lead asked for, a worker) keeps the lead: only the process is at work.
    if any(row.get("issue") == int(key) and row.get("epoch") == state.get("epoch") and row.get("status") != "settled"
           and row.get("id") != lead.get("id") and row.get("stage") not in ("issue-team", "backlog-filing", "delivery-review")
           for row in state.get("actions", {}).values()):
        return False
    return bool(gates_measured(state, key))


def release_process_lead(state, key):
    """Stand the lead down, and give its place in the seat queue back with the seat."""
    for field in ("slotWait", "slotYielded", "slotResumed"):
        state["tasks"][key].pop(field, None)
    team_lead(state, key).update(status="settled", disposition=STOOD_DOWN)


def returned_to_work(state, key, task):
    """Whether a Task whose lead was stood down has been sent back to a stage that needs a team. A Task that already
    stands in the slot queue (the process queued it itself when it returned it: a head retargeted to the pull request's
    own) is one too when a team step is owed: its stood-down lead is replaced, or nothing ever asks for its seat."""
    stage = str(task.get("stage") or "")
    if not (team_lead(state, key).get("disposition") == STOOD_DOWN and team_lead(state, key).get("epoch") == state.get("epoch")
            and key not in state.get("landedTasks", {}) and stage not in PROCESS_STAGES
            and not stage.startswith("adjudicate") and not task.get("active")):
        return False
    if not task.get("slotWait"):
        return True
    from .seat_yield import no_team_reason
    return not no_team_reason(state, key)


def stranded_lead(state, key, task):
    """Whether this Task stands in the slot queue with a lead that ended and that nothing replaces (the admission would
    hand back that settled lead and launch none): one stood down for a review it was then returned from, or one that ended
    with its Ready. The words say which."""
    lead = team_lead(state, key)
    if returned_to_work(state, key, task):
        return f"its last lead ended as {lead.get('disposition')} when the Task was returned to {task.get('stage')}"
    if ended_lead_owed(state, key, task):
        return f"its last lead ended with its Ready and the Task was returned to {task.get('stage')}"
    return None


def replace_stranded(state, key, task, now):
    """Have the team service replace that lead, the Task keeping its place in the queue."""
    if returned_to_work(state, key, task):
        call_back(state, key, task, now)
    else:
        replace_ended_lead(state, key, task)


def ended_lead_owed(state, key, task):
    """Whether this Task waits for a seat after a lead that ended with its Ready, and is owed a team step again (a
    review comment or a gate finding returned it to work). Nobody replaces such a lead: only an interrupted one is
    watched (issue_team.service), so the Task would sit at the head of the slot queue and never ask for its seat."""
    lead = team_lead(state, key)
    stage = str(task.get("stage") or "")
    if (not task.get("slotWait") or task.get("active") or key in state.get("landedTasks", {})
            or lead.get("epoch") != state.get("epoch") or lead.get("status") != "settled"
            or lead.get("disposition") != "approved" or not lead.get("readyReceipt")
            or stage in PROCESS_STAGES or stage.startswith("adjudicate")):
        return False
    from .seat_yield import no_team_reason
    return not no_team_reason(state, key)


def replace_ended_lead(state, key, task):
    """Have the team service replace the lead that ended with its Ready: the Task keeps its place in the queue."""
    team_lead(state, key)["disposition"] = "interrupted"


def call_back(state, key, task, now):
    """Queue the Task for the next free seat ahead of new work and have the team service replace its lead."""
    task.update(slotWait=task.get("slotWait") or now, slotResumed=True)
    team_lead(state, key)["disposition"] = "interrupted"


def sweep(store, snapshot, enabled, *, write=None, clock=time.time, out=None, seen=None, monotonic=time.monotonic):
    """Stand down every lead that only waits for a review, call back every Task a review returned to work, and give
    back the seat of every Task that holds one with no lead and no launch on its way for LEADERLESS_AFTER seconds."""
    import sys
    seen = LEADERLESS_SEEN if seen is None else seen
    if write is None:
        from .owner_stop import _write as write
    say = out or (lambda text: print(text, file=sys.stderr, flush=True))
    changed = False
    blocked_seat.said_rings(snapshot, say)
    for key, task in snapshot.get("tasks", {}).items():
        if waits_for_review(snapshot, key, task):
            if write(store, snapshot, enabled, key, task,
                     lambda state, live, key=key: waits_for_review(state, key, live) and stand_down(state, key)):
                say(f"Task #{key} is complete and waits for its delivery review: its lead is stood down and its seat is free")
                changed = True
        elif process_holds_lead(snapshot, key, task):
            if write(store, snapshot, enabled, key, task,
                     lambda state, live, key=key: process_holds_lead(state, key, live) and release_process_lead(state, key)):
                say(f"Task #{key} waits at {task['stage']} for a step the process runs itself: its lead is stood down and its seat "
                    "is free")
                changed = True
        elif spend_brake.holds(snapshot, key, task):
            said = []
            def brake(state, live, key=key):
                if spend_brake.holds(state, key, live):
                    from .review_wait import team_lead
                    lead = team_lead(state, key)
                    if lead.get("status") in ("reserved", "launched", "acknowledged"):
                        lead.update(status="settled", disposition="owner-decision")
                    said.append(spend_brake.apply(state, key, int(clock())))
            if write(store, snapshot, enabled, key, task, brake) and said:
                say(said[-1] + ": it is parked with its cause for the process's repair; no owner is asked and no Governor turn is spent")
                changed = True
        elif blocked_seat.holds_seat(snapshot, key, task):
            if write(store, snapshot, enabled, key, task,
                     lambda state, live, key=key: blocked_seat.holds_seat(state, key, live) and blocked_seat.release(state, key) is None):
                say(f"Task #{key} waits for Task #{', #'.join(map(str, blocked_seat.blockers(snapshot, key)))}, which must be delivered "
                    "first: its lead is stood down and its seat is free; it goes on by itself when they are delivered")
                changed = True
        elif returned_to_work(snapshot, key, task):
            if write(store, snapshot, enabled, key, task,
                     lambda state, live, key=key: returned_to_work(state, key, live) and call_back(state, key, live, int(clock()))):
                say(f"Task #{key} was returned to {task['stage']} by its review: it takes the next free seat ahead of new work")
                changed = True
        elif ended_lead_owed(snapshot, key, task):
            if write(store, snapshot, enabled, key, task,
                     lambda state, live, key=key: ended_lead_owed(state, key, live) and replace_ended_lead(state, key, live)):
                say(f"Task #{key} was returned to {task['stage']} after its lead ended with its Ready: its lead is replaced and "
                    "it keeps its place in the queue")
                changed = True
        elif leaderless(snapshot, key, task) or leaderless(snapshot, key, task, True):
            replacing = leaderless(snapshot, key, task, True)
            first = seen.setdefault((snapshot.get("project"), key, snapshot.get("epoch")), monotonic())
            if monotonic() - first >= (REPLACE_AFTER if replacing else LEADERLESS_AFTER) and write(
                    store, snapshot, enabled, key, task,
                    lambda state, live, key=key: leaderless(state, key, live, replacing) and release_leaderless(live, int(clock()))):
                seen.pop((snapshot.get("project"), key, snapshot.get("epoch")), None)
                say(f"Task #{key} held a seat at {task.get('stage')} with no lead and no launch on its way for "
                    f"{(REPLACE_AFTER if replacing else LEADERLESS_AFTER) // 60} minutes: the seat is given back and the Task takes the next free one ahead of new work")
                changed = True
    for mark in [mark for mark in seen if mark[0] == snapshot.get("project") and not any(
            leaderless(snapshot, mark[1], snapshot.get("tasks", {}).get(mark[1]) or {}, replacing) for replacing in (False, True))]:
        seen.pop(mark)
    return changed
