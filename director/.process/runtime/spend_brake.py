"""A spend brake: a Task whose work keeps repeating stops taking new turns and says why, once.

One live Task ran 76 worker turns, 20 Governor rulings and 20 lead restarts on one page (the live Tasks'
median is 20 / 1 / 4, the 90th percentile of a whole life 76 / 12 / 20). Counted since the Task's last approved turn (a
turn that delivered a head the review approved: the Task converges, so its count starts again) a Task is braked past
TURNS worker turns, RULINGS Governor rulings or LEADS lead restarts. It is then parked as a defect of the process with the
words of what repeats, on the process-fault route (the log, then the wait-fault line); no owner is asked and no Governor
case is opened for it. The kit release or a change of the Task examines it again (stop_rulings.reexamine, owner_stop.resume, the
release repairs), and grant() then records what it has spent so far under that release: it is not braked again until it
has spent a further half bound, once for each release."""
import hashlib
import sys

TURNS, RULINGS, LEADS = 40, 12, 15
SKIP = ("issue-team", "backlog-filing")


def since(state, key):
    """When this Task last had a turn approved: the count of what repeats starts there."""
    times = [int(row.get("settledAt") or 0) for row in state["actions"].values() if row.get("issue") == int(key)
             and row.get("stage") not in SKIP and row.get("disposition") == "approved"]
    return max(times + [0])


def spent(state, key):
    """{"turns", "rulings", "leads"} since the Task's last approved turn."""
    start = since(state, key)
    task = state["tasks"][key]
    rows = [row for row in state["actions"].values() if row.get("issue") == int(key) and int(row.get("reservedAt") or 0) > start]
    rulings = [row for row in task.get("governorRulings") or [] if isinstance(row, dict) and not row.get("outage") and not row.get("retry")
               and int(row.get("at") or 0) > start]
    return dict(turns=sum(1 for row in rows if row.get("stage") not in SKIP), rulings=len(rulings),
                leads=sum(1 for row in rows if row.get("stage") == "issue-team"))


def kit_release():
    """The digest of the kit release that runs, or None in a checkout that has no release."""
    from .stop_rulings import kit_release as release
    return release()


def grant(state, key, now, task=None):
    """A release (or a change of the Task) has lifted a process-held stop: the Task is given a further half bound under the
    release that runs. Its baseline is what it has spent so far; within one release the allowance is granted once."""
    task, release = task if task is not None else state["tasks"].get(str(key)), kit_release()
    if task is None or not release or (task.get("spendBrake") or {}).get("release") == release:
        return False
    task["spendBrake"] = dict(at=now, release=release, granted=True, **spent(state, str(key)))
    return True


def cause(state, key):
    """The words of what repeats on this Task, or None while it is within its bounds. A turn out is never counted against it."""
    task = state["tasks"].get(key) or {}
    if task.get("stage") in ("complete", "done", "owner-decision") or key in (state.get("landedTasks") or {}):
        return None
    now, last = spent(state, key), task.get("spendBrake") or {}
    if last and int(last.get("at") or 0) >= since(state, key):
        margin, share = {name: int(last.get(name) or 0) for name in now}, 2
    else:
        margin, share = dict(turns=0, rulings=0, leads=0), 1
    granted = bool(last.get("granted"))  # an allowance only ever gives more room: never under the full bound
    for name, bound, what in (("turns", TURNS, "worker turns"), ("rulings", RULINGS, "Governor rulings"), ("leads", LEADS, "lead restarts")):
        if now[name] - margin[name] >= bound // share and (not granted or now[name] >= bound):
            head = (task.get("publication") or {}).get("head") or task.get("artifact") or "no head"
            return ("%d %s since its last approved turn at %s on head %s; the process takes no further turn of that kind until a "
                    "release or a change of the Task examines it again" % (now[name], what, task.get("stage"), str(head)[:12]))
    return None


def holds(state, key, task):
    """Whether this Task is to be braked now: over a bound and with no turn of its own out."""
    from .admission import turn_out
    return bool(cause(state, key)) and not turn_out(state, key)


def apply(state, key, now):
    """Park the Task as a defect of the process with the cause in words. Returns the line to say."""
    task, said = state["tasks"][key], cause(state, key)
    receipt = hashlib.sha256(("%s|%s|%s" % (state.get("project"), key, now)).encode()).hexdigest()
    task["spendBrake"] = dict(at=now, release=kit_release(), **spent(state, key))
    task.update(ownerDecision=dict(stage=task.get("stage"), resume=task.get("stage"), receipt=receipt, at=now, ask=False, process=True,
                                   defect=True, governor="stop", reason="process defect: " + said, stopped="defect in the process: " + said),
                stage="owner-decision", active=None)
    for field in ("slotWait", "slotYielded", "slotResumed"):
        task.pop(field, None)
    return "Task #%s is braked as a defect of the process: %s" % (key, said)
