"""A managed job started on demand (the panel's Run now): one manual slot, taken through the same collection as a
schedule slot. These are only the parts that do not read the tracker: the slot's name, what is already in flight, the
words that tell the owner what happened, and the manual marker in the job record."""
import datetime
from .dispatch import check_epoch
from .journal import Conflict, waited

WORDS = {
    "empty-train": "nothing is eligible for a train: no Ready pull request passes its gates",
    "no-answered-questions": "no answered Question is waiting for the sweep",
    "deferred-for-promotion": "the build was deferred for the promotion",
    "scheduled": "the check ran and found nothing to repair",
    "observed": "the check observed the running workers",
    "restored": "the check restored its deadline",
}


def manual_slot(project, job, now):
    """The slot of a job started now: the schedule's own form with the second of the request, never :00, so that it
    cannot be the instant of a schedule slot (those are whole minutes)."""
    at = now.astimezone(datetime.timezone.utc).replace(microsecond=0)
    if at.second == 0:
        at += datetime.timedelta(seconds=1)
    return f"{project}/{job}/{at.isoformat()}"


def clock(slot):
    """The HH:MM of a slot's instant, as the owner reads it."""
    return str(slot).rsplit("/", 1)[-1][11:16]


def in_flight(state, job):
    """The latest slot of this job that has not finished, as (slot, record), or None."""
    open_ = [(slot, row) for slot, row in sorted((state.get("jobs") or {}).items())
             if row.get("job") == job and row.get("state") != "complete"]
    return open_[-1] if open_ else None


def refusal(job, slot, state, why):
    """The receipt row of a request that started nothing."""
    return dict(job=job, slot=slot, state=state, manual=True, started=False, reason=why)


def said(record):
    """What a finished slot did, in words."""
    if record.get("state") != "complete":
        return "started: the job is running"
    result = record.get("result")
    words = WORDS.get(result) or (str(result) if result else "finished")
    return f"{words} ({record['reason']})" if record.get("reason") else words


def receipt(job, slot, record):
    """The receipt row of a slot this request took: the job's own record, marked manual unless the process asked for it."""
    return dict(record, job=job, slot=slot, manual=record.get("onDemand") is not True, started=True, summary=said(record))


def mark(store, epoch, slot, field="manual"):
    """Record in the journal who asked for the slot: `manual` (a person) or `onDemand` (the process itself). A slot that is
    gone, or already marked, is left."""
    for _ in waited():
        tip, state = store.read()
        check_epoch(state, epoch)
        row = (state.get("jobs") or {}).get(slot)
        if row is None or row.get(field) is True:
            return
        row[field] = True
        try:
            store.append(tip, state)
        except Conflict:
            continue
        return


def discard(store, epoch, slot):
    """Leave no trace of a slot this request reserved and could not read the queue of: it has no inventory and no result, so
    nothing waits on it, and the next request starts afresh."""
    for _ in waited():
        tip, state = store.read()
        check_epoch(state, epoch)
        row = (state.get("jobs") or {}).get(slot)
        if row is None or row.get("state") != "reserved" or "inventory" in row:
            return
        del state["jobs"][slot]
        try:
            store.append(tip, state)
        except Conflict:
            continue
        return


def slot_row(state, job, slot):
    """What the journal holds of one slot, for the run list: its job, state and the words of its result."""
    row = (state.get("jobs") or {}).get(slot)
    if not row or row.get("job") != job:
        return None
    return dict(job=job, slot=slot, state=row.get("state"), manual=row.get("manual") is True, summary=said(row))
