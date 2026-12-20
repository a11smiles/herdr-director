"""A finished Task that only waits for its delivery review holds no team seat.

Its lead has nothing to do until the review speaks, so the lead is stood down and its terminal closed. A Ready
verdict ends the Task as before. A Not Ready that returns it to work puts it in the slot queue ahead of new work,
and the team service seats a replacement lead through the normal admission.
"""
import time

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


def returned_to_work(state, key, task):
    """Whether a Task whose lead was stood down has been sent back to a stage that needs a team."""
    stage = str(task.get("stage") or "")
    return (team_lead(state, key).get("disposition") == STOOD_DOWN and team_lead(state, key).get("epoch") == state.get("epoch")
            and key not in state.get("landedTasks", {}) and stage not in PROCESS_STAGES
            and not stage.startswith("adjudicate") and not task.get("slotWait"))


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
    task.update(slotWait=now, slotResumed=True)
    team_lead(state, key)["disposition"] = "interrupted"


def sweep(store, snapshot, enabled, *, write=None, clock=time.time, out=None):
    """Stand down every lead that only waits for a review, and call back every Task a review returned to work. A seat
    held by registration alone is no longer given back here: seats.holders counts a lead launch for LAUNCH_GRACE
    seconds and no more."""
    import sys
    if write is None:
        from .owner_stop import _write as write
    say = out or (lambda text: print(text, file=sys.stderr, flush=True))
    changed = False
    for key, task in snapshot.get("tasks", {}).items():
        if waits_for_review(snapshot, key, task):
            if write(store, snapshot, enabled, key, task,
                     lambda state, live, key=key: waits_for_review(state, key, live) and stand_down(state, key)):
                say(f"Task #{key} is complete and waits for its delivery review: its lead is stood down and its seat is free")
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
    return changed
