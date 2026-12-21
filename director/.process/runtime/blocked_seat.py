"""A Task that waits on another open Task never holds a team seat, and is never parked for the Governor for it.

Which Task waits on which is seat_chain.waiting: a tracker blocker, a park on Tasks, or the Task whose claim on the same
files goes first (the one other Tasks wait on, else the earlier claimant). A Task whose blocker is undelivered cannot
work, so it is not launched, not queued and not dispatched (director.slot_queue, director.require_slot, admission);
this module covers the ways such a Task got a seat or a park anyway:

  holds_seat / release   a Task whose lead is seated at development with no turn out while its blocker is undelivered
                         gives the seat back at once (the lead is stood down as for any wait the process owns);
  lift                   a Task parked for the Governor because its development worker "referred it without delivering a
                         change" while a Task that must deliver first held its files is returned to development, once;
  seated_faults          a seat held by a Task that cannot work, for the monitor (wait_faults);
  said_rings             the waits broken to end a ring, said once each."""

REFERRAL = "referred it without delivering a change"
SAID = set()


def blockers(state, key):
    """The open Tasks this Task waits for, sorted."""
    from .seat_chain import waiting
    return sorted(waiting(state).get(int(key), ()))


def holds_seat(state, key, task):
    """Whether this Task's lead is seated at development, no turn of the Task is out, and a Task it waits on is undelivered."""
    from .review_wait import team_lead
    lead = team_lead(state, key)
    if (task.get("stage") not in ("development", "recover-development") or task.get("active") or key in (state.get("landedTasks") or {})
            or lead.get("epoch") != state.get("epoch") or lead.get("status") not in ("reserved", "launched", "acknowledged")):
        return False
    from .admission import turn_out
    return not turn_out(state, key) and bool(blockers(state, key))


def release(state, key):
    """Stand the seated lead down (its terminal closes with it); review_wait.returned_to_work then queues the Task, which the
    queue holds back until its blocker is delivered."""
    from .review_wait import STOOD_DOWN, team_lead
    for field in ("slotWait", "slotYielded", "slotResumed"):
        state["tasks"][key].pop(field, None)
    (state.get("fileWaits") or {}).pop(key, None)
    team_lead(state, key).update(status="settled", disposition=STOOD_DOWN)


def lift(state, issue, record, now):
    """Return a Task parked for the Governor on its development worker's referral to development, once for each park, when a Task
    that must deliver first holds the files that development writes: the worker had nothing it could deliver. The Task
    waits for that Task like any other; no Governor turn is spent and nobody is asked. Returns what was done, or None."""
    own = record.get("ownerDecision") or {}
    if (record.get("stage") != "owner-decision" or REFERRAL not in str(own.get("stopped") or own.get("reason") or "")
            or own.get("resume") != "development" or own.get("productQuestion") or own.get("ownerChoice")
            or own.get("waitsOn") or own.get("scope") or record.get("blockedLift") == own.get("receipt")
            or str(issue) in state.get("landedTasks", {})):
        return None
    probe = dict(state, tasks=dict(state["tasks"], **{str(issue): dict(record, stage="development", ownerDecision=None, active=None)}))
    found = blockers(probe, issue)
    if not found:
        return None
    from .owner_stop import resume
    asked = state.get("questions", {}).get(own.get("question"))
    if asked and asked.get("state") in ("open", "pending"):
        asked["withdrawn"] = True
    receipt = own.get("receipt")
    resume(state, issue, record, grant=1)
    record.pop("slotResumed", None)
    record.update(slotWait=now, blockedLift=receipt)
    return ("its development worker had nothing to deliver while Task %s must deliver first and writes the same files: the Task waits "
            "for %s and goes on by itself when it is delivered; no Governor turn is spent and nobody is asked"
            % (", ".join("#%d" % n for n in found), "it" if len(found) == 1 else "them"))


def seated_faults(state):
    """The Tasks that hold a seat though they cannot work: [(Task, its blockers)]."""
    return [(int(key), blockers(state, key)) for key, task in sorted((state.get("tasks") or {}).items(), key=lambda row: int(row[0]))
            if str(key).isdigit() and holds_seat(state, key, task)]


def said_rings(state, say):
    """Say once each wait dropped to break a ring of waits (seat_chain.resolved), in a fixed order (lowest waiter first)."""
    from .seat_chain import edges, resolved
    for waiter, blocker in resolved(edges(state))[1]:
        line = "Tasks #%d and #%d waited on each other: #%d goes first and #%d waits for it" % (waiter, blocker, waiter, blocker)
        if line not in SAID:
            SAID.add(line)
            say(line)
