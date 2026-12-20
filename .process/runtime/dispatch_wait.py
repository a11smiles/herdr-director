"""A dispatch the process holds is a named wait, never a seat that sits and never a question for the Director.

A hold is a refusal the team cannot lift: a gate outside the Task (the selected iteration, the Requirement review,
files or resources, the project's start gate), a recorded review stop, or a full team cap. When the dispatch of a
seated Task is held, or its replacement lead is refused admission by such a gate, the wait is written on the Task with
its reason. A hold that has stood five minutes with nothing moving frees the seat: the lead is stood down and the Task
takes no seat while the hold stands. The five minutes count from the last time the hold's reason changed, a turn of
the Task moved, or the review of the Requirement the hold names moved; while that review is out the seat is kept.
A hold that has stood an hour is a defect line of `process-broker places`. The process asks the same admission again every pass and, when it admits, drops the wait:
the Task is then seated again through the slot queue. An existing pull request with no registered Task has no
admission of its own: its hold lifts when the gate that refused it is asked again read-only and admits, or when the
pull request's own state changes. A gate that cannot be asked again keeps the hold, named and without a seat, until
then; a new lead is never seated just to be refused the same dispatch.

A refusal that is no hold has no wait: refused_handoff stops the Task in the same pass. A seated Task whose stage has
no turn left, and whose lead has no other step, is stopped for the Governor here without waiting for a refusal."""
import re
import subprocess
import sys
import time

from .admission import FilesHeld, LaunchHeld
from .dispatch import Refused
from .journal import Conflict

# How long a hold may stand under a seated lead before the seat is freed. One hold seen twice this far apart was
# measured twice: the gates keep an answer for as long.
GRACE = 300
# The words of the selected-iteration gate (iteration.py): a hold that says them is asked of that gate again.
ITERATION = re.compile(r"selected iteration|iteration read|iteration field|Project membership|configured Project|"
                       r"tracker did not confirm|on this tracker")
STOPS = ("stage has a recorded stop", "stage is awaiting the Governor's recorded decision")
# How long a hold may stand before `process-broker places` says it as a defect.
OVERDUE = 3600
OPEN = ("reserved", "launched", "acknowledged")
STAMPS = ("reservedAt", "sendClaimedAt", "acknowledgedAt", "settledAt")
REQUIREMENT = re.compile(r"Requirement #(\d+)")


def gate_rows(state, wait):
    """The turns of the work that lifts this hold: the review and correction of the Requirement its reason names."""
    named = REQUIREMENT.search(str(wait.get("reason") or ""))
    if not named:
        return []
    return [row for row in state.get("actions", {}).values()
            if row.get("issue") == int(named.group(1)) and str(row.get("stage") or "").startswith("requirement")]


def moving(state, wait):
    """Whether the work that lifts this hold is out now: its seat is kept, the hold is about to be answered."""
    return any(row.get("status") in OPEN and row.get("epoch") == state.get("epoch") for row in gate_rows(state, wait))


def stood_since(state, issue, wait):
    """Since when this hold has stood with nothing moving: its reason last changed, a turn of the Task last moved, or
    the work that lifts it last moved, whichever is latest."""
    rows = [row for row in state.get("actions", {}).values() if row.get("issue") == issue] + gate_rows(state, wait)
    return max([int(wait.get("since") or 0), *(int(row.get(stamp) or 0) for row in rows for stamp in STAMPS)])


def due(state, issue, wait, now):
    """Whether this hold has outlasted its grace under a seated lead."""
    return not moving(state, wait) and now - stood_since(state, issue, wait) >= GRACE


def overdue(record, now):
    """Whether this hold has stood so long that it is said as a defect."""
    wait = (record or {}).get("dispatchWait")
    return bool(wait) and now - int(wait.get("since") or now) >= OVERDUE


def kind(error):
    """The name of the hold this refusal is, or None for a refusal that is no hold. A file another Task edits is
    queued by the process and a launch delayed after failed launches has that delay: neither is a wait of this kind."""
    from .broker import CapacityFull
    from .reviews import ReviewStopped
    if isinstance(error, FilesHeld):
        return None
    if isinstance(error, LaunchHeld):
        return "gate"
    if isinstance(error, ReviewStopped):
        return "review-stop"
    if isinstance(error, CapacityFull):
        return "capacity"
    return None


def record_of(state, issue):
    return state.get("tasks", {}).get(str(issue)) or state.get("migrationInventory", {}).get(str(issue)) or {}


def standing(state, issue):
    """The wait this issue's dispatch stands in, or None."""
    return record_of(state, issue).get("dispatchWait") or None


def seated_lead(state, issue):
    lead = state.get("actions", {}).get(state.get("issueTeams", {}).get(str(issue))) or {}
    return lead if lead.get("status") == "acknowledged" and lead.get("epoch") == state.get("epoch") else None


def unseated(state, issue):
    """Whether this issue stands in a wait with no lead seated: it takes no seat and nobody is reminded of it."""
    return bool(standing(state, issue)) and not seated_lead(state, issue)


START_GATE = "awaiting the project's task-start gate"


def starts(wait):
    """Whether this wait is the project's start of the approved plan: a step the process takes itself
    (task_publication), which no lead performs and no seat is needed for."""
    return str((wait or {}).get("reason") or "").startswith(START_GATE)


def release(state, issue, now=None):
    """Drop the wait of this issue. A Task that held no seat while it stood (no lead was seated) takes its place in
    the slot queue instead of a seat it was never given, so a hold that lifts never puts the project over its cap."""
    record = record_of(state, issue)
    was = unseated(state, issue)
    record.pop("dispatchWait", None)
    task = state.get("tasks", {}).get(str(issue))
    if (was and task and task.get("slotEpoch") == state.get("epoch") and not task.get("slotWait")
            and task.get("stage") not in ("complete", "done", "owner-decision", "recover-development", "await-split-delivery")
            and str(issue) not in state.get("landedTasks", {})):
        task["slotWait"] = int(time.time() if now is None else now)
        task.pop("slotResumed", None)


def note(state, issue, held, reason, now, *, at="dispatch", stage=None):
    """Write the wait on the Task. The same hold seen again keeps the time it was first seen."""
    record = record_of(state, issue)
    if not record:
        return False
    reason = " ".join(str(reason).split())[:300]
    before = record.get("dispatchWait") or {}
    if (before.get("kind"), before.get("reason"), before.get("at")) == (held, reason, at):
        return False
    if stage is None and str(issue) in state.get("tasks", {}):
        try:
            # The stage the refused dispatch was bound to: a successor draft is refinement while the Task is at plan.
            from .director_channel import bound_stage
            stage = bound_stage(state, issue, record)
        except (KeyError, TypeError, ValueError):
            stage = None
    from .seat_yield import mark
    record["dispatchWait"] = dict(kind=held, reason=reason, at=at, since=now, stage=stage or record.get("stage"),
                                  mark=mark(state, issue))
    return True


def entry_admits(channel, state, issue, wait):
    """Whether the hold on an existing pull request's dispatch has lifted, and why: its own state changed since the
    hold was seen, or the gate that refused it, asked again without doing anything, admits now. None while the hold
    stands, which includes a gate that cannot be asked again and one that cannot be read."""
    from .dispatch import forced
    from .seat_yield import mark
    try:
        forced("lead-request", issue=issue, role=None)
        if wait.get("mark") and wait["mark"] != mark(state, issue):
            return "the pull request's state changed since"
        held, reason = wait.get("kind"), str(wait.get("reason") or "")
        record = record_of(state, issue)
        asked = dict(state, migrationInventory=dict(state.get("migrationInventory", {}),
                                                    **{str(issue): {k: v for k, v in record.items() if k != "dispatchWait"}}))
        if held == "capacity" and getattr(channel.broker, "capacity", None):
            from .broker import require_capacity
            require_capacity(asked, channel.broker.capacity, issue)
        elif held == "gate" and ITERATION.search(reason):
            gate = getattr(channel.broker, "gate", None)
            check = gate("iteration", fresh=False) if gate else getattr(channel.broker, "check_iteration", None)
            if not check:
                return None
            check(issue)
        elif held == "review-stop" and reason in STOPS:
            from .context import stop_guidance
            guidance = stop_guidance(asked, issue)
            if guidance and guidance["next"] not in {"dispatch-approved-candidate", "dispatch-verified-correction", "recover-development"}:
                return None
        else:
            return None
        return "the gate that held it admits now"
    except (Refused, KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
        return None


def place_note(record):
    """What `process-broker places` says for a Task that waits on a hold."""
    wait = (record or {}).get("dispatchWait")
    if not wait:
        return ""
    since = time.strftime("%Y-%m-%d %H:%M:%SZ", time.gmtime(wait.get("since", 0)))
    return (f"its {wait.get('stage') or 'next'} dispatch is held by the process since {since}: {wait.get('reason')}; "
            "it is seated again by itself when the hold lifts")


def verdict(channel, state, issue, wait):
    """The refusal this wait still stands on, or None once the same admission admits. A hold that cannot be read
    still stands."""
    task = state.get("tasks", {}).get(str(issue))
    try:
        if wait.get("at") == "admission" or not task:
            gate = getattr(channel.broker, "gate", None)
            check = gate("iteration", fresh=False) if gate else getattr(channel.broker, "check_iteration", None)
            if check:
                check(issue)
            return None
        from .director_channel import bound_stage, dispatch_error
        # The admission is asked as if the wait were not there: the wait itself keeps the Task from a seat.
        asked = dict(state, tasks=dict(state["tasks"], **{str(issue): {k: v for k, v in task.items() if k != "dispatchWait"}}))
        return dispatch_error(channel, asked, issue, bound_stage(asked, issue, asked["tasks"][str(issue)]), strict=True)
    except Refused as error:
        return error
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as error:
        return error


def seat_refusal(channel, state, issue):
    """Why this issue takes no seat now, or None. The wait is not what refuses: the hold is asked again here, so a
    hold that lifted since seats the Task at once and one that changed is refused in its present words. A wait from
    the lead's own admission is dropped, because that admission asks its gates again right after this."""
    from .broker import CapacityFull
    wait = standing(state, issue)
    if not wait or seated_lead(state, issue):
        return None
    record = record_of(state, issue)
    if wait.get("at") == "dispatch" and str(issue) not in state.get("tasks", {}):
        # An existing pull request has no admission of its own to ask: its hold stands until the gate that refused
        # admits or its own state changes (entry_admits), so it is not seated to be refused the same dispatch.
        if not entry_admits(channel, state, issue, wait):
            return CapacityFull("the Task takes no seat while the process holds its dispatch: "
                                + " ".join(str(wait.get("reason")).split())[:300])
    elif wait.get("at") != "admission":
        error = verdict(channel, state, issue, wait)
        if error is not None and not (isinstance(error, Refused) and not kind(error)):
            return CapacityFull("the Task takes no seat while the process holds its dispatch: " + " ".join(str(error).split())[:300])
    release(state, issue)
    return None


def stand_down(state, lead, now):
    """Free the seat of a Task whose hold outlasted its grace. The Task keeps its stage and every record."""
    from .seat_yield import end_turns
    record = record_of(state, lead["issue"])
    end_turns(state, lead, now)
    record.update(slotWait=now)
    record.pop("slotResumed", None)
    lead.update(status="settled", disposition="interrupted", settledAt=now, dispatchWait=record["dispatchWait"]["reason"])


def idle(channel, state, lead):
    """Whether nothing is out for this lead's Task and no step is its to take."""
    from .issue_team import owed_step
    issue = lead["issue"]
    if any(row.get("issue") == issue and row.get("status") in OPEN and row.get("id") != lead["id"]
           and row.get("stage") not in ("issue-team", "backlog-filing") for row in state["actions"].values()):
        return False
    try:
        return owed_step(channel, state, lead) is None
    except (KeyError, TypeError, ValueError):
        return False


def changes(channel, state, now):
    """What this pass does to each wait, as (issue, what, text): "note" a hold first seen under a seated lead, "lift"
    a wait whose admission admits now, "free" the seat of a hold that outlasted its grace, "stop" a seated Task whose
    stage has no turn left."""
    found = []
    for key in {*state.get("tasks", {}), *state.get("migrationInventory", {})}:
        issue = int(key)
        record = record_of(state, issue)
        task = state.get("tasks", {}).get(key)
        if not record or key in state.get("landedTasks", {}) or (task or {}).get("stage") in ("complete", "done", "owner-decision"):
            if record.get("dispatchWait"):
                found.append((issue, "lift", "the Task moved on"))
            continue
        wait = record.get("dispatchWait")
        lead = seated_lead(state, issue)
        if wait and any(row.get("issue") == issue and row.get("stage") != "issue-team" and row.get("epoch") == state.get("epoch")
                        and int(row.get("reservedAt") or 0) > int(wait.get("since") or 0) for row in state["actions"].values()):
            # A turn of its work was reserved after the hold was seen: a dispatch was admitted since.
            found.append((issue, "lift", "a dispatch was admitted since"))
            continue
        if (wait and task and not lead and starts(wait) and now - int(wait.get("since") or now) >= OVERDUE
                and not moving(state, wait)):
            # Nobody seated waits for this start and the process has not made it for an hour: it is no silent wait.
            found.append((issue, "escalate", wait["reason"]))
            continue
        if not wait:
            if lead and task and not task.get("active") and idle(channel, state, lead):
                from .director_channel import bound_stage, dispatch_error
                try:
                    error = dispatch_error(channel, state, issue, bound_stage(state, issue, task))
                except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
                    continue
                from .dispatch import BudgetExhausted
                from .refused_handoff import WORK
                if kind(error):
                    found.append((issue, "note", (kind(error), str(error))))
                elif isinstance(error, BudgetExhausted) and task.get("stage") in WORK:
                    # No turn is left for the stage and the lead has no other step: only a ruling gives one.
                    found.append((issue, "stop", (bound_stage(state, issue, task), " ".join(str(error).split())[:300])))
            continue
        if not task and wait.get("at") == "dispatch":
            # It has no admission of its own: the hold lifts when the gate that refused admits, never by the clock.
            lifted = None if lead else entry_admits(channel, state, issue, wait)
            if lifted:
                found.append((issue, "lift", lifted + ": a new lead tries its dispatch"))
            elif lead and due(state, issue, wait, now) and idle(channel, state, lead):
                found.append((issue, "free", wait["reason"]))
            continue
        error = verdict(channel, state, issue, wait)
        if error is None or (isinstance(error, Refused) and not kind(error)):
            # It admits, or what refuses it now is no hold: the lead, or the same-pass stop, has it from here.
            found.append((issue, "lift", "the hold lifted"))
        elif lead and due(state, issue, wait, now) and idle(channel, state, lead):
            found.append((issue, "free", wait["reason"]))
        elif (not lead and wait.get("kind") == "review-stop" and state.get("issueTeams", {}).get(key) in state.get("actions", {})
              and now - int(wait.get("since") or now) >= GRACE):
            # A stop no dispatch answers, and nobody seated to take the step that would: nothing lifts it by itself.
            found.append((issue, "park", (wait.get("stage") or task.get("stage"), " ".join(str(error).split())[:300])))
    return sorted(found)


def closed_by_owner(state, issue):
    """Whether the owner closed this Task's issue on the tracker. An issue that cannot be read is not closed."""
    from .tracker import query
    try:
        return str(query(["api", f"repos/{state['project']}/issues/{issue}"]).get("state")).lower() == "closed"
    except (Refused, KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
        return False


def finish(state, issue, now):
    """Close a held Task its owner finished: the hold, its seat and the files it claims are let go, and it is done in
    the process with the owner's closing as the record. Returns the lead whose terminal is to be closed, or None."""
    from .admission import claimed_files, release_claims
    task = state["tasks"][str(issue)]
    lead = seated_lead(state, issue)
    if lead:
        stand_down(state, lead, now)
    task.pop("dispatchWait", None)
    task.pop("ownerDecision", None)
    task.update(stage="done", active=None)
    state.setdefault("landedTasks", {})[str(issue)] = dict(record=dict(closedByOwner=now), status="closed-by-owner")
    files = claimed_files(task)
    if files:
        try:
            release_claims(task, files, "abandoned", f"closed-by-owner/{issue}")
        except Refused:
            pass
    return dict(lead) if lead else None


def sweep(channel, *, clock=time.time, out=None, close=None, closed=None):
    """Note, lift and bound the waits of this project. Returns what was done. A held Task whose issue its owner has
    closed is finished instead: one line says so."""
    if not channel.enabled():
        return []
    say = out or (lambda text: print(text, file=sys.stderr, flush=True))
    now = int(clock())
    tip, state = channel.store.read()
    ended = [int(key) for key, task in state.get("tasks", {}).items()
             if task.get("dispatchWait") and key not in state.get("landedTasks", {}) and task.get("stage") not in ("complete", "done")
             and (closed or closed_by_owner)(state, int(key))]
    if ended:
        gone = [finish(state, issue, now) for issue in ended]
        try:
            channel.store.append(tip, state)
        except Conflict:
            return []
        for issue in ended:
            say(f"Task #{issue} was finished by its owner (its issue is closed): its hold, its seat and its claimed files are let go")
        for lead in filter(None, gone):
            try:
                if close is None:
                    from .owner_stop import close_lead as close
                close(channel.cfg, state, lead)
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                pass
        return [(issue, "finished") for issue in ended]
    planned = changes(channel, state, now)
    if not planned:
        return []
    done, freed = [], []
    for issue, what, text in planned:
        record = record_of(state, issue)
        if what == "note":
            if note(state, issue, text[0], text[1], now):
                done.append((issue, what, f"Task #{issue} dispatch is held by the process ({text[1][:200]}): the wait is "
                             f"recorded, and its seat is freed if the hold still stands in {GRACE // 60} minutes"))
        elif what == "stop":
            from .refused_handoff import park_dispatch
            park_dispatch(state, seated_lead(state, issue), text[0], text[1], now, spent=True)
            done.append((issue, what, f"Task #{issue} stopped for a Governor ruling: its {text[0]} stage has no turn left "
                         f"({text[1][:200]}) and its lead has no other step; its seat is free"))
        elif what == "escalate":
            from .refused_handoff import park_dispatch
            park_dispatch(state, dict(issue=issue), "development", text, now, held=int(now - record["dispatchWait"]["since"]))
            done.append((issue, what, f"Task #{issue} stopped for a Governor ruling: the project's start of its approved plan "
                         f"has not been made for {OVERDUE // 3600} hour and no lead is seated for it; it holds no seat"))
        elif what == "park":
            from .refused_handoff import park_dispatch
            park_dispatch(state, state["actions"][state["issueTeams"][str(issue)]], text[0], text[1], now)
            done.append((issue, what, f"Task #{issue} stopped for a Governor ruling: its {text[0]} dispatch is held by a "
                         f"recorded stop that no step answers ({text[1][:200]}) and no lead is seated to take one"))
        elif what == "lift":
            release(state, issue, now)
            done.append((issue, what, f"Task #{issue} no longer waits on a held dispatch: {text}"))
        else:
            lead = seated_lead(state, issue)
            stand_down(state, lead, now)
            freed.append(dict(lead))
            done.append((issue, what, f"Task #{issue} freed its seat: its dispatch has been held for {GRACE // 60} minutes "
                         f"({text[:200]}). It takes no seat while the hold stands and is seated again when it lifts"))
    try:
        channel.store.append(tip, state)
    except Conflict:
        return []
    for _, _, text in done:
        say(text)
    for lead in freed:
        try:
            if close is None:
                from .owner_stop import close_lead as close
            close(channel.cfg, state, lead)
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
            pass
    return [(issue, what) for issue, what, _ in done]


def note_refusal(channel, issue, error, *, at="dispatch", clock=time.time, out=None):
    """Record the hold that refused this issue's dispatch or its lead's admission. True when the error is a hold."""
    held = kind(error)
    if not held or (at == "admission" and held != "gate"):
        return bool(held)
    say = out or (lambda text: print(text, file=sys.stderr, flush=True))
    for _ in range(4):
        tip, state = channel.store.read()
        now = int(clock())
        if not note(state, issue, held, error, now, at=at):
            # The same hold refused the dispatch again. Once it has stood its grace the seat is freed in this pass.
            lead = seated_lead(state, issue)
            if at != "dispatch" or not lead or not due(state, issue, standing(state, issue), now):
                return True
            stand_down(state, lead, now)
            try:
                channel.store.append(tip, state)
            except Conflict:
                continue
            say(f"Task #{issue} freed its seat: its dispatch was refused again after {GRACE // 60} minutes on the same "
                f"hold ({' '.join(str(error).split())[:200]}). It takes no seat while the hold stands")
            try:
                from .owner_stop import close_lead
                close_lead(channel.cfg, state, lead)
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                pass
            return True
        try:
            channel.store.append(tip, state)
        except Conflict:
            continue
        (out or (lambda text: print(text, file=sys.stderr, flush=True)))(
            f"Task #{issue} {'lead admission' if at == 'admission' else 'dispatch'} is held by the process "
            f"({' '.join(str(error).split())[:200]}): the wait is recorded and nobody is asked to act on it")
        return True
    return True
