"""End a handoff the process keeps refusing and nobody can correct.

A worker whose receipt is refused three times for one reason becomes its lead's step. When the lead has been told
twice and the worker sits idle, the step is beyond the team: the turn ends without being counted, the Task stops for
a Governor ruling like every other stop (`stop_rulings`), and its seat goes to other work. A plan approval the
process refused for resolutions it should never have asked for is withdrawn instead: the review is dispatched again."""
import hashlib
import sys
import time

from .idle_worker import IDLE
from .owner_stop import WORK

GRACE = 600
OPEN = ("reserved", "launched", "acknowledged")
REVISED = "revised plan approval requires a resolution for each prior finding"


def refused(state):
    """Every open turn of a registered Task whose refusal is recorded and is no plan scope decision of its lead."""
    return [row for row in state.get("actions", {}).values()
            if row.get("receiptRefusal") and not row.get("scopeRefusal") and row.get("status") in OPEN
            and row.get("epoch") == state.get("epoch") and row.get("stage") in WORK
            and "plan scope" not in row["receiptRefusal"]["reason"] and str(row.get("issue")) in state.get("tasks", {})]


def mistaken(state, action):
    """Whether the process asked this plan reviewer for resolutions that an earlier approval had already recorded."""
    from .reviews import open_rejections
    reason = action["receiptRefusal"]["reason"]
    # A request that ran out while that refusal stood says "expired request"; the demand on the action is the same.
    return (action.get("stage") == "plan" and "priorPlanReviews" in action
            and (REVISED in reason or reason == "expired request") and not action.get("inheritedPlanReferences")
            and not open_rejections(state, action["issue"], "plan", current=action["id"]))


def working(action, info):
    """Whether the worker's own terminal is live and its harness has not stopped."""
    return bool(info and info.get("state") == "live" and info.get("address") == action.get("terminal")
                and (info.get("status") or {}).get("state") not in IDLE)


def beyond_team(state, action, now):
    """Whether the lead was told of this refusal as often as a step is repeated and a grace period passed since."""
    from .issue_team import LEAD_REMINDERS, refused_receipt_step
    lead = state["actions"].get(state.get("issueTeams", {}).get(str(action["issue"]))) or {}
    if lead.get("status") != "acknowledged" or lead.get("epoch") != state.get("epoch"):
        return True
    record = lead.get("idleReminders") or {}
    key = hashlib.sha256(refused_receipt_step(action).encode()).hexdigest()[:16]
    return record.get("step") == key and record.get("count", 0) >= LEAD_REMINDERS and now - record.get("at", 0) >= GRACE


def end_turn(state, action, now):
    """End the refused turn without counting it."""
    refusal = action.pop("receiptRefusal")
    action.update(status="settled", disposition="interrupted", settledAt=now, refusedHandoff=refusal,
                  idleClosed=dict(terminal=action.get("terminal"), reminders=0, at=now, toolOutage=False, refusedHandoff=True))
    task = state["tasks"][str(action["issue"])]
    if task.get("active") == action["id"]:
        task["active"] = None
    state.get("reviewAssignments", {}).pop(action["id"], None)
    return refusal


def park(state, action, now):
    """Stop the Task for a Governor ruling and release its team: the refusal is the reason the Governor reads."""
    from .stop_rulings import task_stop
    refusal = end_turn(state, action, now)
    issue, stage = action["issue"], action["stage"]
    task = state["tasks"][str(issue)]
    reason = (f"the process refused the handoff of the {stage} worker {action['id'][:12]} {refusal['count']} times "
              f"({refusal['reason']}) and neither the worker nor its lead could correct it")
    own = dict(task_stop(state, issue, task, dict(stage=stage, resume=stage, receipt=action["id"], reason=reason), now),
               noticed=True)
    if own.get("defect"):
        own.pop("noticed")
    task.update(stage="owner-decision", ownerDecision=own)
    lead = state["actions"].get(state.get("issueTeams", {}).get(str(issue)))
    if lead and lead["epoch"] == state["epoch"] and lead["status"] != "settled":
        lead.update(status="settled", disposition="owner-decision")
    return True


def sweep(cfg, store, snapshot, enabled, *, write=None, clock=time.time, observe=None, close=None, out=None):
    """Withdraw every refusal the process made by mistake and stop every refused handoff that is beyond its team."""
    from .herdr import launch_info, worker_launch_parent
    from .owner_stop import _write, close_lead
    say = out or (lambda text: print(text, file=sys.stderr, flush=True))
    changed = False
    for action in refused(snapshot):
        key, now = str(action["issue"]), int(clock())
        task = snapshot["tasks"][key]
        if task.get("stage") == "owner-decision":
            continue
        wrong = mistaken(snapshot, action)
        if not wrong:
            if not beyond_team(snapshot, action, now):
                continue
            try:
                info = (observe or launch_info)(action["id"], worker_launch_parent(snapshot, action["id"]), cfg["worktree"])
            except (OSError, KeyError, ValueError, RuntimeError):
                continue
            if working(action, info):
                continue

        refusal = dict(action["receiptRefusal"])

        def change(state, live, wrong=wrong, action=action, now=now, refusal=refusal):
            row = state["actions"][action["id"]]
            if row.get("receiptRefusal") != refusal or row.get("status") not in OPEN:
                return
            end_turn(state, row, now) if wrong else park(state, row, now)

        if not (write or _write)(store, snapshot, enabled, key, task, change):
            continue
        after = store.read()[1]["actions"][action["id"]]
        if after.get("status") != "settled":
            continue
        changed = True
        worker = f"{action['stage']} worker {action['id'][:12]}"
        if wrong:
            say(f"Task #{key} {worker} ended without counting: the process refused its approval for resolutions an "
                "earlier approval had already recorded; its lead dispatches the plan review again")
        else:
            say(f"Task #{key} stopped for a Governor ruling: the handoff of its {worker} was refused "
                f"{refusal['count']} times ({refusal['reason']}) and its team could "
                "not correct it; its seat is free")
        try:
            (close or close_lead)(cfg, snapshot, action)
        except (OSError, RuntimeError, ValueError):
            pass
    return changed
