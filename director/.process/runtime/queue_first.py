"""One ordered queue: started work first, a net new Task only when no queue entry is ready.

The queue holds only Tasks that were started and wait for something outside their team (Copilot review, CI on a pushed pull
request, a comment owed, a free seat). It is read from the journal alone, with no model turn:

  * a Task that publishes and must wait gives its seat up and stands at the END of the queue (its place is the time it
    entered the wait); the one exception is a Task that owes the comments of a draft train, which goes FIRST;
  * an entry is ready when its wait ended with work owed (comments, red CI) or it only needs a seat: it takes the next free
    seat in queue order; a wait that ended with nothing owed goes on to Ready and never takes a seat;
  * a net new Task is selected only when no queue entry is ready, and not at all while the queue is longer than
    GUARD times the seat cap (entries that wait for a process fix do not count);
  * a Task that an undelivered Task blocks (its own blocker, a claim on its files), a Task that waits for the owner's answer
    to a Question, and a Task that waits for a process fix are in no queue: each is its own class, reported apart."""
import sys
import time

GUARD = 3
READY = ("queued",)   # the slot queue is the one place a Task waits for a seat (director.slot_queue)
WAITING = ("resting", "process")
SAID = set()


def say(key, text, out=None):
    if key not in SAID:
        SAID.add(key)
        print(text, file=out or sys.stderr, flush=True)


def kind_of(row, record):
    """Which class a waiting row belongs to: seated, queue, blocked, owner or fix."""
    place, own = row.get("place"), record.get("ownerDecision") or {}
    if place == "seated":
        return "seated"
    if place == "claimant-wait":
        return "blocked"
    if place == "held":
        return "fix"
    if place == "parked":
        if own.get("waitsOnTasks"):
            return "blocked"
        if own.get("governor") or own.get("process") or own.get("defect") or own.get("waitsOnFiling") or (
                own.get("waitsOn") and own.get("answering")):
            return "fix"
        return "owner"
    return "queue"


# What the process records as the thing a published Task waits for, by `completionCheck.next` (task_completion, gate_findings,
# review_repair): the hosted checks of its pull request, or the security review of its head.
CHECKS = ("await-task-checks", "await-existing-pr-ci", "await-existing-pr-ci-correction")
SECURITY = "review-task-security"


def waits_for(state, issue, record, row):
    """What a queue entry waits for, from the journal's own facts, in the order the process knows them:
      draft train comment owed      queue_rank 0 (a recorded train review thread on its pull request)
      a review comment owed         seat_yield.comments_since: unresolved comments recorded after its seat was given up
      a failed delivery gate        a recorded gateCorrection (its development owes the correction)
      hosted checks (CI)            completionCheck.next in CHECKS
      the security review           completionCheck.next == review-task-security
      the hourly delivery review    stage complete with a published pull request and no delivery review of its head
      a free seat                   a ready entry with none of the above
    and otherwise the reason the process recorded for the wait, verbatim (the last yielded seat's reason, else the row's)."""
    from .director import queue_rank
    pr = (record.get("publication") or {}).get("pr")
    where = f" of PR #{pr}" if pr else ""
    if queue_rank(state, issue) == 0:
        return "a comment owed on the draft train"
    last = (record.get("seatYields") or [{}])[-1]
    if row.get("place") in READY:
        from .seat_yield import comments_since
        if comments_since(state, issue, record, last):
            return "a review comment owed" + where
        if record.get("gateCorrection"):
            return "a failed delivery gate to correct" + where
        return "a free seat"
    nxt = (record.get("completionCheck") or {}).get("next")
    if nxt in CHECKS:
        return "hosted checks (CI)" + where
    if nxt == SECURITY:
        return "the security review" + where
    if record.get("stage") == "complete" and pr:
        return "the hourly delivery review" + where
    return " ".join(str(last.get("reason") or row.get("reason") or "its wait").split())[:160]


def classify(state, rows, now=None):
    """{seated, queue, blocked, owner, fix} for the waiting rows (foresee.waiting). The queue is in the order seats are given:
    the Task that owes the comments of a draft train first, then strictly by the time each entered its wait."""
    from .director import queue_rank
    now = int(time.time() if now is None else now)
    out = dict(seated=[], queue=[], blocked=[], owner=[], fix=[])
    for row in rows:
        record = (state.get("tasks") or {}).get(str(row.get("issue"))) or (state.get("migrationInventory") or {}).get(str(row.get("issue"))) or {}
        kind = kind_of(row, record)
        if kind == "queue":
            row = dict(row, ready=row.get("place") in READY, waitsFor=waits_for(state, row["issue"], record, row))
        elif kind in ("blocked", "owner", "fix"):
            own = record.get("ownerDecision") or {}
            row = dict(row, **({"blockedBy": sorted(own["waitsOnTasks"])} if own.get("waitsOnTasks") else {}))
        out[kind].append(row)
    out["queue"].sort(key=lambda row: (queue_rank(state, row["issue"]), row.get("since") or now, row["issue"]))
    for place, row in enumerate(out["queue"], 1):
        row["position"] = place
    return out


def guard(state, queue, cap):
    """(entries that count, the limit): the queue's entries but those that wait for a process fix, and GUARD times the cap."""
    return len(queue), (GUARD * cap if type(cap) is int and cap >= 1 else None)


def over_guard(state, queue, cap):
    count, limit = guard(state, queue, cap)
    return limit is not None and count > limit


def snapshot(state, cap=None, now=None):
    """The classes of a journal state, read the way the under-work view reads it."""
    from .foresee import waiting
    now = int(time.time() if now is None else now)
    return classify(state, waiting(state, now, cap), now)


def listing(queue, size=6):
    return ", ".join(f"#{row['issue']} ({row['waitsFor']})" for row in queue[:size]) + (", ..." if len(queue) > size else "")


def refusal(state, cap, now=None):
    """Why selection of a net new Task is refused, or None: a queue entry is ready, or the queue is over its guard."""
    classes = snapshot(state, cap, now)
    queue = classes["queue"]
    ready = [row for row in queue if row["ready"]]
    if ready:
        return f"Net new refused: queue entry #{ready[0]['issue']} is ready"
    if over_guard(state, queue, cap):
        count, limit = guard(state, queue, cap)
        return (f"Net new refused: the queue holds {count} entries, over {GUARD} times the seat cap ({limit}); it takes no net new "
                f"Task until it shrinks: {listing(queue)}")
    return None


def guard_refusal(state, cap, now=None):
    """Why a net new Task is not started because the queue is over its guard, or None."""
    queue = snapshot(state, cap, now)["queue"]
    if over_guard(state, queue, cap):
        count, limit = guard(state, queue, cap)
        return (f"Net new refused: the queue holds {count} entries, over {GUARD} times the seat cap ({limit}); it takes no net new "
                f"Task until it shrinks: {listing(queue)}")
    return None


def started_line(state, issue, cap=None, now=None):
    """The line for a net new Task that took a seat with nothing ready in the queue."""
    queue = snapshot(state, cap, now)["queue"]
    return f"Net new #{issue} started: no queue entry is ready ({len(queue)} waiting" + (": " + listing(queue) if queue else "") + ")"


def seat_line(state, issue, now=None):
    """The line for a queue entry that was given a seat, or None when the Task was not in the queue."""
    classes = snapshot(state, None, now)
    for row in classes["queue"]:
        if row["issue"] == int(issue):
            return f"Seat given to #{issue} from the queue (position {row['position']}, waited for {row['waitsFor']})"
    return None


def faults(state, rows, now, cap=None, seated=None):
    """The queue's own faults, as wait faults: a ready entry that waited while a seat was free, and a queue over its guard. A
    fault is followed by its correction in the pass after it: the seat goes to the entry (director.require_slot serves the queue
    first) and no net new Task starts (scope_intake refuses it) until the queue is back inside the guard."""
    classes = classify(state, rows, now)
    queue, found = classes["queue"], []
    taken = len(classes["seated"])
    if type(cap) is int and cap >= 1 and taken < cap:
        for row in queue:
            since = row.get("since")
            if row["ready"] and since is not None and (now - since) // 60 >= 10:
                text = (f"queue entry #{row['issue']} (position {row['position']}, waits for {row['waitsFor']}) has been ready "
                        f"{(now - since) // 60} min while a seat is free: it is seated first on the next pass")
                found.append(dict(key="%d|queue-ready-unseated" % row["issue"], issue=row["issue"], kind="queue-ready-unseated",
                                  place=row["place"], stage=row.get("stage"), minutes=(now - since) // 60, bound=10, reason=text,
                                  text="Wait fault: " + text, cleared="Wait fault cleared: " + text))
                break
    if over_guard(state, queue, cap):
        count, limit = guard(state, queue, cap)
        text = f"the queue holds {count} entries, over {GUARD} times the seat cap ({limit}): {listing(queue, 30)}; no net new Task starts until it shrinks"
        found.append(dict(key="queue-over-guard", issue=queue[0]["issue"], kind="queue-over-guard", place="queued", stage=None,
                          minutes=0, bound=0, reason=text, text="Wait fault: " + text, cleared="Wait fault cleared: " + text))
    return found
