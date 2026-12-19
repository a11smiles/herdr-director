"""A dispatch the process holds is a named wait, never a seat that sits and never a question for the Director.

A hold is a refusal the team cannot lift: a gate outside the Task (the selected iteration, the Requirement review,
files or resources, the project's start gate), a recorded review stop, or a full team cap. When the dispatch of a
seated Task is held, or its replacement lead is refused admission by such a gate, the wait is written on the Task with
its reason. A hold that still stands five minutes later frees the seat: the lead is stood down and the Task takes no
seat while the hold stands. The process asks the same admission again every pass and, when it admits, drops the wait:
the Task is then seated again through the slot queue. An existing pull request with no registered Task has no
admission to ask again, so its held dispatch is tried again by a new lead after thirty minutes.

A refusal that is no hold has no wait: refused_handoff stops the Task in the same pass."""
import subprocess
import sys
import time

from .admission import FilesHeld, LaunchHeld
from .dispatch import Refused
from .journal import Conflict

# How long a hold may stand under a seated lead before the seat is freed. One hold seen twice this far apart was
# measured twice: the gates keep an answer for as long.
GRACE = 300
# How long an existing pull request's held dispatch waits before a new lead tries it again.
RETRY = 1800
OPEN = ("reserved", "launched", "acknowledged")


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


def note(state, issue, held, reason, now, *, at="dispatch", stage=None):
    """Write the wait on the Task. The same hold seen again keeps the time it was first seen."""
    record = record_of(state, issue)
    if not record:
        return False
    reason = " ".join(str(reason).split())[:300]
    before = record.get("dispatchWait") or {}
    if (before.get("kind"), before.get("reason"), before.get("at")) == (held, reason, at):
        return False
    record["dispatchWait"] = dict(kind=held, reason=reason, at=at, since=now, stage=stage or record.get("stage"))
    return True


def place_note(record):
    """What `process-broker places` says for a Task that waits on a hold."""
    wait = (record or {}).get("dispatchWait")
    if not wait:
        return ""
    since = time.strftime("%H:%M:%SZ", time.gmtime(wait.get("since", 0)))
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
    a wait whose admission admits now, "free" the seat of a hold that outlasted its grace."""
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
        if not wait:
            if lead and task and not task.get("active") and idle(channel, state, lead):
                from .director_channel import bound_stage, dispatch_error
                try:
                    error = dispatch_error(channel, state, issue, bound_stage(state, issue, task))
                except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
                    continue
                if kind(error):
                    found.append((issue, "note", (kind(error), str(error))))
            continue
        if not task and wait.get("at") == "dispatch":
            # No admission can be asked again for it: a new lead tries the dispatch after the wait.
            if not lead and now - wait.get("since", 0) >= RETRY:
                found.append((issue, "lift", "a new lead tries its dispatch again"))
            elif lead and now - wait.get("since", 0) >= GRACE and idle(channel, state, lead):
                found.append((issue, "free", wait["reason"]))
            continue
        error = verdict(channel, state, issue, wait)
        if error is None or (isinstance(error, Refused) and not kind(error)):
            # It admits, or what refuses it now is no hold: the lead, or the same-pass stop, has it from here.
            found.append((issue, "lift", "the hold lifted"))
        elif lead and now - wait.get("since", 0) >= GRACE and idle(channel, state, lead):
            found.append((issue, "free", wait["reason"]))
    return sorted(found)


def sweep(channel, *, clock=time.time, out=None, close=None):
    """Note, lift and bound the waits of this project. Returns what was done."""
    if not channel.enabled():
        return []
    say = out or (lambda text: print(text, file=sys.stderr, flush=True))
    now = int(clock())
    tip, state = channel.store.read()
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
        elif what == "lift":
            record.pop("dispatchWait", None)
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
            if at != "dispatch" or not lead or now - standing(state, issue).get("since", now) < GRACE:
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
