"""A seat whose team does nothing is given to the next work, whatever the cause.

A lead that sits idle for fifteen minutes with a step owed, no worker turn out and nothing changed for its Task is
stood down. The Task keeps its stage and every record, and goes to the back of the slot queue with the reason. The
queue and selection have the seat first; the Task is seated again in its turn with a new lead that is told the step.
A Task that yields twice at the same step with nothing changed between goes to the Governor instead of cycling.

A seat is kept while a worker's turn is out, the lead is working, the lead waits on the broker's answer, or the
process holds the next move (an await step, a file another Task edits, a launch the process delays)."""
import hashlib
import re
import subprocess
import sys
import time

from .journal import Conflict

IDLE_AFTER = 900
# How long the lead's terminal must have stood still, so what it just did is recorded before the seat is judged. A
# lead that a reminder wakes and that stops again without changing anything has not acted.
LEAD_STILL = 60
# How long a yielded Task leaves the seat to the queue and to selection before it may take one again.
REST = 300
STAMPS = ("reservedAt", "sendClaimedAt", "acknowledgedAt", "settledAt")


def record_of(state, issue):
    """The Task, else the existing pull request, that this issue's seat belongs to."""
    return state.get("tasks", {}).get(str(issue)) or state.get("migrationInventory", {}).get(str(issue)) or {}


def last_change(state, issue):
    """When a turn of this issue was last reserved, sent, acknowledged or settled."""
    return max((int(row.get(stamp) or 0) for row in state.get("actions", {}).values() if row.get("issue") == issue
                for stamp in STAMPS), default=0)


def own_turns(state, lead):
    """The stage turns the lead carries itself in its own terminal and has not settled."""
    return [row for row in state.get("actions", {}).values()
            if row.get("issue") == lead["issue"] and row.get("epoch") == state.get("epoch") and row.get("id") != lead["id"]
            and row.get("status") in ("reserved", "launched", "acknowledged")
            and (row.get("architectRequest") or {}).get("selfStage") and row.get("terminal") == lead.get("terminal")]


def mark(state, issue):
    """What tells one state of the Task from the next: where it stands and every turn of its work that delivered.
    A turn that was ended with a yielded seat, and the turn that follows it, change nothing."""
    record = record_of(state, issue)
    turns = sorted((row.get("id"), row.get("disposition")) for row in state.get("actions", {}).values()
                   if row.get("issue") == issue and row.get("stage") not in ("issue-team", "backlog-filing")
                   and row.get("status") == "settled" and not (isinstance(row.get("idleClosed"), dict) and row["idleClosed"].get("seatYielded")))
    where = [record.get(key) for key in ("stage", "correction", "head", "next")]
    return hashlib.sha256(repr((where, turns)).encode()).hexdigest()[:16]


def held_elsewhere(state, lead):
    """Whether something other than the lead holds the next move: a worker's turn that is out or a review that is
    running. A stage the lead carries itself is the lead's own move."""
    own = {row["id"] for row in own_turns(state, lead)}
    out = any(row.get("issue") == lead["issue"] and row.get("epoch") == state.get("epoch") and row.get("id") != lead["id"]
              and row.get("id") not in own and row.get("status") in ("reserved", "launched", "acknowledged")
              and row.get("stage") != "backlog-filing" and not row.get("receiptRefusal")
              for row in state.get("actions", {}).values())
    return out or any(review.get("running") and review.get("issue") == lead["issue"]
                      for review in state.get("taskPRReviewAttempts", {}).values())


def end_own_turns(state, lead, now):
    """End the stage turns the lead carried itself as not delivered, so the next lead is given the stage again."""
    task = state.get("tasks", {}).get(str(lead["issue"])) or {}
    for row in own_turns(state, lead):
        row.update(status="settled", disposition="interrupted", settledAt=now,
                   idleClosed=dict(terminal=row.get("terminal"), reminders=0, at=now, toolOutage=False, seatYielded=True))
        if task.get("active") == row["id"]:
            task["active"] = None


def idle_step(channel, state, lead):
    """The step nobody is taking for this seat, in words, or None while the process holds the next move."""
    from .issue_team import owed_step, team_status, unowned_existing
    try:
        step = owed_step(channel, state, lead)
        if step or held_elsewhere(state, lead):
            return step
        # A Task that has no step for anyone holds its seat for nothing as well.
        return unowned_existing(state, lead["issue"], team_status(channel, state, lead["issue"]))
    except (KeyError, TypeError, ValueError):
        # What the Task owes could not be read: the seat is not judged on a guess.
        return None


def still_since(lead, info):
    """When the lead's terminal last stopped, or None while it works or is not the lead's own."""
    from .idle_worker import IDLE
    if (not info or info.get("state") != "live" or info.get("address") != lead.get("terminal")
            or (info.get("status") or {}).get("state") not in IDLE):
        return None
    return int(info.get("status_ms") or 0) // 1000


def due(state, lead, step, since, now, changed=0):
    """Whether this seat yields now. `changed` is when the broker last saw the Task's state differ."""
    if not step or since is None or now - since < LEAD_STILL or held_elsewhere(state, lead):
        return False
    if any("releasedAt" not in hold for hold in lead.get("rateHolds", {}).values()):
        return False
    return now - max(last_change(state, lead["issue"]), changed) >= IDLE_AFTER


def step_key(step):
    """The step without the receipts it names: the same step given again as a new turn is the same step."""
    return hashlib.sha256(re.sub(r"[0-9a-f]{12,}", "#", " ".join(str(step).split())).encode()).hexdigest()[:16]


def reason(step):
    return f"yielded its seat after {IDLE_AFTER // 60} idle minutes: {' '.join(str(step).split())[:300]}"


def give_up(state, lead, step, now):
    """Stand the lead down and queue its Task behind the rest, or stop it for the Governor on the second yield at the
    same step with nothing changed. Returns "yielded" or "stopped"."""
    issue = lead["issue"]
    record = record_of(state, issue)
    key = step_key(step)
    marked = mark(state, issue)
    before = record.get("seatYields") or []
    again = bool(before) and (before[-1].get("step"), before[-1].get("mark")) == (key, marked)
    end_own_turns(state, lead, now)
    record["seatYields"] = [*before[-4:], dict(at=now, step=key, mark=marked, lead=lead["id"], reason=reason(step))]
    if again:
        stop(state, issue, record, step, now)
        lead.update(status="settled", disposition="owner-decision", settledAt=now)
        return "stopped"
    record.update(slotWait=now, slotYielded=now)
    record.pop("slotResumed", None)
    # An interrupted lead is the one the team service replaces through the normal admission.
    lead.update(status="settled", disposition="interrupted", settledAt=now, seatYield=dict(step=key, at=now))
    return "yielded"


def stop(state, issue, record, step, now):
    """The Governor stop of a Task whose seat yielded twice at one step."""
    from .stop_rulings import entry_stop, task_stop
    why = f"two leads in turn left the same step undone with nothing changed between: {' '.join(str(step).split())[:300]}"
    if str(issue) in state.get("tasks", {}):
        stage = record.get("stage")
        receipt = hashlib.sha256(repr((state.get("project"), issue, "seat-yield", record["seatYields"][-1]["step"],
                                       record["seatYields"][-1]["mark"])).encode()).hexdigest()
        record["ownerDecision"] = task_stop(state, issue, record, dict(stage=stage, resume=stage, receipt=receipt, reason=why), now)
        record.update(stage="owner-decision", active=None)
        return
    from .owner_park import needed_stage
    record["ownerDecision"] = entry_stop(state, issue, record, dict(pr=record["pr"], head=record["head"], reason=why, quiet=True,
                                                                    stage=needed_stage(state, issue, record) or "development"), now)


def resting(state, issue, now):
    """Whether this Task yielded its seat a moment ago: the queue and selection have the seat first."""
    since = record_of(state, issue).get("slotYielded")
    return bool(since) and record_of(state, issue).get("slotWait") == since and now - since < REST


def yields(record):
    return len((record or {}).get("seatYields") or [])


def place_note(record):
    """What `process-broker places` adds for a Task that waits because its seat yielded."""
    rows = (record or {}).get("seatYields") or []
    if not rows or not record.get("slotYielded") or record.get("slotWait") != record["slotYielded"]:
        return ""
    return f"; {rows[-1]['reason']} (yielded {len(rows)} time{'s' if len(rows) != 1 else ''})"


def brief_note(state, issue):
    """What a new lead is told when the lead before it yielded the seat."""
    rows = record_of(state, issue).get("seatYields") or []
    if not rows:
        return ""
    return ("\nThe lead before you was stood down because it left this Task's owed step undone for "
            f"{IDLE_AFTER // 60} minutes. The step was: {rows[-1]['reason'].split(': ', 1)[-1]}. Run process-director resume "
            "and take the step it names now. If the same step is left undone again, the Task goes to the Governor.")


def yield_idle_seat(channel, area, state, lead, *, clock=time.time, observe=None, close=None, waiting=None, out=None):
    """Give up the seat of a lead that has left its owed step undone. True when the seat was given up."""
    if not channel.enabled() or lead.get("status") != "acknowledged":
        return False
    if waiting is None:
        from .issue_team import unanswered_request as waiting
    if waiting(area):
        return False
    step = idle_step(channel, state, lead)
    if not step:
        return False
    if observe is None:
        from .herdr import launch_info as observe
    from .herdr import worker_launch_parent
    now = int(clock())
    # The broker notes when it sees the Task's state differ, so a change no turn records still counts as activity.
    seen = channel.__dict__.setdefault("seatWatch", {})
    marked = mark(state, lead["issue"])
    if lead["id"] in seen and seen[lead["id"]][0] != marked:
        seen[lead["id"]] = (marked, now)
    seen.setdefault(lead["id"], (marked, 0))
    since = still_since(lead, observe(lead["id"], worker_launch_parent(state, lead["id"]), channel.cfg["worktree"]))
    if not due(state, lead, step, since, now, seen[lead["id"]][1]):
        return False
    tip, live = channel.store.read()
    current = live["actions"].get(lead["id"], {})
    if (live["epoch"] != state["epoch"] or live.get("owner") != state.get("owner") or current.get("status") != "acknowledged"
            or live.get("issueTeams", {}).get(str(lead["issue"])) != lead["id"]
            or not due(live, current, step, since, now, seen[lead["id"]][1])):
        return False
    done = give_up(live, current, step, now)
    try:
        channel.store.append(tip, live)
    except Conflict:
        return False
    seen.pop(lead["id"], None)
    say = out or (lambda text: print(text, file=sys.stderr, flush=True))
    if done == "stopped":
        say(f"Task #{lead['issue']} yielded its seat twice at the same step with nothing changed: the Governor rules on it "
            f"and its seat is free. The step: {' '.join(str(step).split())[:200]}")
    else:
        say(f"Task #{lead['issue']} {reason(step)[:260]}. Its lead {lead['id'][:12]} is stood down, the Task keeps its "
            "stage and waits at the back of the slot queue")
    try:
        if close is None:
            from .owner_stop import close_lead as close
        close(channel.cfg, live, current)
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError):
        pass
    return True
