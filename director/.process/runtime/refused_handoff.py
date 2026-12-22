"""End a handoff the process keeps refusing and nobody can correct.

A worker whose receipt is refused three times for one reason becomes its lead's step. When the lead has been told
twice and the worker sits idle, the step is beyond the team: the turn ends without being counted, the Task stops for
a Governor ruling like every other stop (`stop_rulings`), and its seat goes to other work. A plan approval the
process refused for resolutions it should never have asked for is withdrawn instead: the review is dispatched again.

The same holds for a dispatch. When the process names a dispatch as its lead's step and then refuses that very
dispatch, no reminder can move it: the Task stops for a ruling in the same pass."""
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
            and "plan scope" not in str(row["receiptRefusal"].get("reason")) and str(row.get("issue")) in state.get("tasks", {})]


def mistaken(state, action):
    """Whether the process asked this plan reviewer for resolutions that an earlier approval had already recorded."""
    from .reviews import open_rejections
    reason = str(action["receiptRefusal"].get("reason") or "")
    # A request that ran out while that refusal stood says "expired request"; the demand on the action is the same.
    return (action.get("stage") == "plan" and "priorPlanReviews" in action
            and (REVISED in reason or reason == "expired request") and not action.get("inheritedPlanReferences")
            and not open_rejections(state, action["issue"], "plan", current=action["id"]))


def working(action, info):
    """Whether the worker's own terminal is live and its harness has not stopped."""
    return bool(info and info.get("state") == "live" and info.get("address") == action.get("terminal")
                and (info.get("status") or {}).get("state") not in IDLE)


def own_turn(action, lead):
    """Whether this turn is the lead's own assignment, carried out in the lead's session."""
    return bool((action.get("architectRequest") or {}).get("selfStage")) and action.get("terminal") == (lead or {}).get("terminal")


def own_step(action):
    """What a lead is told when the process keeps refusing the handoff of its own assignment. The lead is the
    worker here: nobody else can be told, and a step that only says "settle it" would repeat what was refused."""
    from .issue_team import stage_packet
    refusal, packet = action["receiptRefusal"], stage_packet(action["id"])
    return (f"resolve-refused-handoff: you handed in your own {action['stage']} assignment {action['id'][:12]} and the "
            f"process refused it {refusal['count']} times: {refusal.get('reason')}. Nothing of it was read. Do what that "
            f"names in this session, with the setup lines at the end of {packet['instructions']}, and settle again; no "
            "dispatch of the next stage is accepted before that. If it cannot be corrected, do nothing more: the "
            "process stops this turn for a ruling and frees the seat")


def uncorrectable(cfg, action):
    """Whether this third refusal names nothing the worker or its lead can correct: the correction it answers is readable and
    holds no check and no review comment, so the lead's step only says the process stops."""
    from .check_report import REFUSED
    from .comment_rounds import empty_packet
    refusal = action["receiptRefusal"]
    return str(refusal.get("reason")).startswith(REFUSED) and refusal.get("count", 0) >= 3 and bool(cfg) and empty_packet(cfg, action)


def beyond_team(state, action, now, cfg=None):
    """Whether the lead was told of this refusal as often as a step is repeated and a grace period passed since, or the
    refusal names nothing to correct."""
    if uncorrectable(cfg, action):
        return True
    from .issue_team import LEAD_REMINDERS, refused_receipt_step
    lead = state["actions"].get(state.get("issueTeams", {}).get(str(action["issue"]))) or {}
    if lead.get("status") != "acknowledged" or lead.get("epoch") != state.get("epoch"):
        return True
    record = lead.get("idleReminders") or {}
    step = own_step(action) if own_turn(action, lead) else refused_receipt_step(action)
    key = hashlib.sha256(step.encode()).hexdigest()[:16]
    return record.get("step") == key and record.get("count", 0) >= LEAD_REMINDERS and now - record.get("at", 0) >= GRACE


def end_turn(state, action, now):
    """End the refused turn without counting it."""
    refusal = action.pop("receiptRefusal")
    action.update(status="settled", disposition="interrupted", settledAt=now, refusedHandoff=refusal,
                  idleClosed=dict(terminal=action.get("terminal"), reminders=0, at=now, toolOutage=False, refusedHandoff=True))
    task = state["tasks"][str(action["issue"])]
    from .workflow import restore_recheck
    restore_recheck(state, action)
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
              f"({refusal.get('reason')}) and neither the worker nor its lead could correct it")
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
            if not beyond_team(snapshot, action, now, cfg):
                continue
            try:
                info = (observe or launch_info)(action["id"], worker_launch_parent(snapshot, action["id"]), cfg["worktree"])
            except (OSError, KeyError, ValueError, RuntimeError):
                continue
            if working(action, info) and not uncorrectable(cfg, action):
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
                f"{refusal['count']} times ({refusal.get('reason')}) and its team could "
                "not correct it; its seat is free")
        try:
            (close or close_lead)(cfg, snapshot, action)
        except (OSError, RuntimeError, ValueError):
            pass
    return changed


def stops(error):
    """Whether this refusal of a dispatch stops the Task in the same pass. A plain refusal does, and so does a stage
    with no turn left, which only the Governor can give. A hold is a named wait (dispatch_wait); a launch that was
    not delivered, one the process delays and a review whose target moved are tried again by the process itself."""
    from .dispatch import BudgetExhausted, Refused
    return type(error) is Refused or isinstance(error, BudgetExhausted)


SPENT="stage limit reached"


def spent_refusal(error):
    """Whether this refusal says the stage has no turn left. A review launched by the process itself (a Task's security
    review) says it as a plain Refused, not as BudgetExhausted; it is the same fact and has the same one route."""
    from .dispatch import BudgetExhausted
    return isinstance(error, BudgetExhausted) or " ".join(str(error).split()) == SPENT


def owes_work(task):
    """Whether this Task stands at a stage whose dispatch is a lead's step: a working stage, or the completion check
    that names the security review (its team stage is security, issue_team.team_status)."""
    stage = task.get("stage")
    return stage in WORK or (stage == "verify-task-completion" and (task.get("completionCheck") or {}).get("next") == "review-task-security")


def owed_and_refused(channel, state, lead, packet, error):
    """The stage whose dispatch the process named as this lead's step and then refused, or None. It is the same for a
    registered Task and for an existing pull request that has none."""
    from .dispatch import BudgetExhausted
    from .issue_team import team_status
    issue = lead["issue"]
    task = state.get("tasks", {}).get(str(issue))
    entry = state.get("migrationInventory", {}).get(str(issue)) or {}
    if (not stops(error) or packet.get("operation") != "dispatch-role"
            or (not owes_work(task) if task else entry.get("next") != "resume-existing-pr")
            or state.get("issueTeams", {}).get(str(issue)) != lead["id"]
            or any(row.get("issue") == issue and row.get("status") in OPEN and row.get("stage") not in ("issue-team", "backlog-filing")
                   for row in state["actions"].values())):
        return None
    try:
        status = team_status(channel, state, issue)
    except (KeyError, TypeError, ValueError):
        return None
    step = status.get("nextAction") or {}
    # A step given as a next action names its role: the dispatch of that role is the step the process asked for.
    # A step that is one dispatch whose role is its stage's (the review of an admitted candidate or of a delivered head) names
    # no role of its own: it is the step the process sent, so its refusal is the process's, never the lead's idleness.
    named = (not step or step.get("role") == packet.get("role")
             or (step.get("next") in ("dispatch-approved-candidate", "dispatch-review-of-delivered-head") and not step.get("role")))
    if spent_refusal(error):
        # With no turn left the stage has no step for anyone, whatever the lead was following.
        named = True
    if not named or not status.get("role") or status["role"] != packet.get("role"):
        return None
    return status["stage"]


def park_dispatch(state, lead, stage, said, now, *, spent=False, held=None):
    """Stop the Task whose owed dispatch the process refuses: the Governor reads the refusal."""
    from .authority import canonical
    from .stop_rulings import entry_stop, task_stop
    issue = lead["issue"]
    reason = (f"the project's start of the approved plan has not been made for {held // 60} minutes ({said}) and no lead is "
              "seated for it; no development turn can be given until it starts" if held is not None else
              f"dispatching {stage} was refused because the stage has no turn left ({said}); only a ruling gives it one"
              if spent else
              f"the process named dispatching {stage} as the lead's step and refused that dispatch ({said}); "
              "no step is left to the team, which is a defect in the process")
    row = state["actions"].get(lead.get("id")) or {}
    # A lead already stood down (an unseated Task) keeps the way its own turn ended.
    seated = row.get("status") == "acknowledged"
    if str(issue) not in state.get("tasks", {}):
        entry = state["migrationInventory"][str(issue)]
        entry["ownerDecision"] = entry_stop(state, issue, entry, dict(pr=entry["pr"], head=entry["head"], reason=reason,
                                                                      quiet=True, stage=stage), now)
        if seated:
            row.update(status="settled", disposition="owner-decision")
        return
    task = state["tasks"][str(issue)]
    receipt = hashlib.sha256(canonical([state["project"], issue, "refused-dispatch", stage, said])).hexdigest()
    own = dict(task_stop(state, issue, task, dict(stage=stage, resume=task["stage"], receipt=receipt, reason=reason), now),
               noticed=True)
    if own.get("defect"):
        own.pop("noticed")
    if held is not None:
        # A ruling that returns the Task to development has the process make this start again (stop_rulings).
        own["refused"] = "start"
    task.update(stage="owner-decision", ownerDecision=own, active=None)
    task.pop("dispatchWait", None)
    if seated:
        row.update(status="settled", disposition="owner-decision")


def stop_refused_dispatch(channel, lead, packet, error, *, clock=time.time, out=None):
    """In the pass that refused a lead's owed dispatch, stop its Task for a ruling and release the team. A hold is
    recorded as the Task's named wait instead: its seat is freed when the hold has stood five minutes."""
    from .journal import Conflict
    from .dispatch_wait import note_refusal
    if packet.get("operation") == "dispatch-role" and note_refusal(channel, lead["issue"], error, clock=clock, out=out):
        return False
    from .pull_review import ReviewTargetChanged
    if isinstance(error, ReviewTargetChanged) and packet.get("operation") == "dispatch-role":
        # The pull request holds another head than the Task records: the process returns the Task to completion for it
        # (head_retarget) instead of stopping it for a ruling that cannot move a head.
        from .config import project_binding
        from .head_retarget import retarget_task
        if retarget_task(channel.store, project_binding(channel.cfg["worktree"]), lead["issue"], clock=clock, out=out):
            return False
    said = " ".join(str(error).split())[:300]
    for _ in range(8):
        tip, state = channel.store.read()
        current = state["actions"].get(lead["id"]) or {}
        if current.get("status") != "acknowledged" or current.get("epoch") != state.get("epoch"):
            return False
        stage = owed_and_refused(channel, state, current, packet, error)
        if not stage:
            return False
        spent = spent_refusal(error)
        if not spent:
            from .issue_team import step_disagreement
            step_disagreement(lead["issue"], stage, said, named_by="refused_handoff.owed_and_refused", refused_by="broker.dispatch")
        park_dispatch(state, current, stage, said, int(clock()), spent=spent)
        try:
            channel.store.append(tip, state)
        except Conflict:
            continue
        (out or (lambda text: print(text, file=sys.stderr, flush=True)))(
            f"Task #{lead['issue']} stopped for a Governor ruling: " +
            (f"its {stage} stage has no turn left ({said}); its seat is free" if spent else
             f"the process refused the {stage} dispatch it asked "
             f"its lead for ({said}); its seat is free. This is a defect in the process"))
        return True
    return False
