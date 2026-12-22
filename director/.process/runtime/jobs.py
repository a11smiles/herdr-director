"""Persistent schedule-slot claim and completion; reconcile ambiguous delivery from recorded operation IDs."""
from .dispatch import Refused,check_epoch
from .journal import Conflict,waited
import hashlib
import json
import os
from pathlib import Path
import sys


MANAGED_JOBS = ("completed-work-review", "train-build", "train-promotion", "question-sweep", "progress",
                "stall-watchdog", "review-repair", "coaching", "validator-update")


def report_bytes(report):
    return json.dumps(report,sort_keys=True,separators=(",",":")).encode()


def with_report(record, evidence):
    """The job record as the Director reads it: a completed progress report kept apart from the journal is read back
    through its digest (the record's receipt). A record that still holds its report, or a journal with no archive, is
    returned as it is."""
    if (evidence is None or record.get("job") != "progress" or record.get("state") != "complete"
            or "report" in record):
        return record
    from .plans import read_plan
    try:
        report = json.loads(read_plan(evidence, record["receipt"]))
    except (OSError, ValueError, KeyError, Refused):
        report = dict(unavailable=record.get("receipt"))
    return dict(record, report=report)


def compact_reports(store, epoch, evidence):
    """Move the report of every completed progress job from the journal to the archive, in one append. A job whose
    receipt is not its report's digest keeps the report. The journal is written only when a report is left to move."""
    from .journal import settle
    from .plans import save_bytes
    def moved(state):
        check_epoch(state, epoch)
        done = False
        for record in state.get("jobs",{}).values():
            if (record.get("job") == "progress" and record.get("state") == "complete" and isinstance(record.get("report"),dict)
                    and hashlib.sha256(report_bytes(record["report"])).hexdigest() == record.get("receipt")):
                save_bytes(evidence, report_bytes(record.pop("report")))
                done = True
        return None if done else False
    settle(store, moved)


def collect_progress(store, machine, epoch, slot, observed_at, inventory, evidence=None):
    """Record one private report per hour; a tracker read failure leaves the same slot retryable. With an `evidence`
    archive the report is kept there under its digest and the journal keeps the record without it; the record returned
    always carries the report."""
    _, current = store.read()
    check_epoch(current,epoch)
    if (current.get("owner") or {}).get("machine") != machine:
        raise Refused("progress report requires current project ownership")
    if evidence is not None:
        try:
            compact_reports(store, epoch, evidence)
        except Conflict:
            # Nothing depends on the move: the next report moves what is left.
            pass
    _, prior = start_slot(store, epoch, "progress", slot, {"progress"})
    if prior["state"] == "complete":
        return with_report(prior, evidence)
    snapshot = inventory()
    for _ in waited():
        tip, state = store.read()
        check_epoch(state, epoch)
        if (state.get("owner") or {}).get("machine") != machine:
            raise Refused("progress report requires current project ownership")
        record = state["jobs"][slot]
        if record["state"] == "complete":
            return with_report(record, evidence)
        work = []
        for receipt, action in sorted(state["actions"].items()):
            # Include open work and settlements during the reporting hour.
            end = action.get("settledAt")
            if action["status"] == "settled" and (end is None or end <= observed_at - 3600):
                continue
            reserved, ack = action.get("reservedAt"), action.get("acknowledgedAt")
            until = min(end if end is not None else observed_at, observed_at)
            def span(start, stop):
                return None if start is None or stop is None else max(0, stop - max(start, observed_at - 3600))
            waiting = span(reserved, min(ack,until)) if ack is not None else (
                span(reserved, until) if action["status"] in {"reserved","launched"} else None)
            acknowledged = span(ack,until)
            tracker_wait = 0
            if ack is not None:
                end_of_previous = max(ack,observed_at-3600)
                for hold in sorted(action.get("rateHolds",{}).values(),key=lambda row:row["observedAt"]):
                    start = max(end_of_previous,hold["observedAt"])
                    stop = min(until,hold.get("releasedAt",until))
                    tracker_wait += max(0,stop-start)
                    end_of_previous = max(end_of_previous,stop)
            work.append(dict(receipt=receipt, issue=action["issue"], stage=action["stage"], status=action["status"],
                             waitingForAcknowledgmentSeconds=waiting, acknowledgedSeconds=acknowledged,
                             trackerWaitSeconds=tracker_wait,
                             acknowledgedOutsideTrackerHoldSeconds=None if acknowledged is None else acknowledged-tracker_wait))
        from .context import recovery_brief
        watch = state.get("stallWatch",{})
        current_watch = watch if watch.get("epoch") == epoch else {}
        report = dict(observedAt=observed_at, tracker=snapshot, work=work, director=recovery_brief(state),
                      stallObservations=current_watch.get("workers",{}))
        digest = hashlib.sha256(report_bytes(report)).hexdigest()
        record.update(state="complete", receipt=digest)
        if evidence is None:
            record["report"] = report
        else:
            from .plans import save_bytes
            save_bytes(evidence, report_bytes(report))
        try:
            store.append(tip,state)
            return dict(record, report=report)
        except Conflict:
            continue
    raise Conflict("progress journal changed during reporting")


def start_slot(store,epoch,job,slot,known_jobs):
    if job not in known_jobs:raise Refused("job is not registered")
    for _ in waited():
        base,state=store.read()
        check_epoch(state,epoch)
        if not slot.startswith(state["project"]+"/"+job+"/"):
            raise Refused("job slot belongs to another project or job")
        jobs=state.setdefault("jobs",{})
        if slot in jobs:return False,jobs[slot]
        rec={"job":job,"slot":slot,"state":"reserved","epoch":epoch}
        jobs[slot]=rec
        try:store.append(base,state)
        except Conflict:continue
        return True,rec
    raise Conflict("the schedule record could not be written: the journal was busy for every try; the slot stays due and is taken on the next tick")


def finish_slot(store,epoch,slot,receipt):
    if not receipt:raise Refused("job receipt required")
    for _ in waited():
        base,state=store.read()
        check_epoch(state,epoch)
        rec=state.get("jobs",{}).get(slot)
        if rec is None:raise Refused("unknown slot")
        if rec["state"]=="complete":
            if rec["receipt"]!=receipt:raise Refused("conflicting job receipt")
            return
        rec.update(state="complete",receipt=receipt)
        try:store.append(base,state)
        except Conflict:continue
        return
    raise Conflict("the schedule record could not be written: the journal was busy for every try; the slot stays due and is taken on the next tick")


def finish_review_inventory(job):
    """A slot owns its capped inventory. Items beyond the cap stay eligible for the next hour."""
    verdicts = job.get("verdicts",{})
    prepared = job.get("preparations",{})
    if all(str(row["issue"]) in verdicts or prepared.get(str(row["issue"]),{}).get("next") in {"superseded","review-limit","inspect-pr-link"}
           for row in job["candidates"]):
        data = json.dumps([job["inventory"],prepared,verdicts],sort_keys=True,separators=(",",":")).encode()
        job.update(state="complete",receipt=hashlib.sha256(data).hexdigest())


def building(path):
    """Context manager: True while this process alone holds the build lock at `path`; False at once when another live
    process holds it. The lock is the operating system's, so a build that died holds nothing."""
    import contextlib
    import fcntl

    @contextlib.contextmanager
    def hold():
        try:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        except OSError:
            yield True  # a lock that cannot be made never stops a build
            return
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
            yield True
        finally:
            os.close(fd)
    return hold()


def collect_delivery_queue(store, machine, epoch, job, slot, load, lock=None):
    """Persist a complete inventory before any hourly reviewer or train builder acts. With a `lock` path, a second
    call while another process is reading the inventory returns the slot's record at once, marked running."""
    if job not in {"completed-work-review","train-build","question-sweep"}:
        raise Refused("this job does not consume an issue status queue")
    _, state = store.read()
    if not state or (state["owner"] or {}).get("machine") != machine:
        raise Refused("schedule collection belongs to the active Director machine")
    _, record = start_slot(store,epoch,job,slot,{job})
    if "inventory" in record:
        return record
    # Repeating an interrupted inventory fetch is safe. No external writes occur here.
    if lock:
        with building(lock) as mine:
            if not mine:
                print(f"Train build {slot.rsplit('/',1)[-1]}: another build of this train is running; this call returns at once",
                      file=sys.stderr,flush=True)
                return dict(record,running=True)
            observed = load()
    else:
        observed = load()
    if job == "completed-work-review":
        # A Task the process is still repairing after its last review is left for the next hour's queue.
        from .delivery_review import repair_owed
        observed = dict(observed,items=[row for row in observed["items"] if not repair_owed(state,row["issue"])])
    items = [item["issue"] for item in observed["items"]]
    if len(items) != len(set(items)) or not all(type(i) is int and i>0 for i in items):
        raise Refused("invalid delivery inventory")
    digest = hashlib.sha256(json.dumps(observed,sort_keys=True,separators=(",",":")).encode()).hexdigest()
    for _ in waited():
        tip, state = store.read()
        check_epoch(state,epoch)
        if (state["owner"] or {}).get("machine") != machine:
            raise Refused("schedule ownership changed")
        record = state["jobs"][slot]
        if "inventory" in record:
            return record
        record.update(inventory=digest,scanned=observed["scanned"],issues=items)
        if job == "completed-work-review":
            record.update(candidates=observed["items"], left=observed.get("left",0))
            if slot > state.get("reviewLinkInventory",""):
                missing = state.get("missingReviewLinks",{}).copy() if record["left"] else {}
                for row in record["candidates"]:
                    key = str(row["issue"])
                    if row.get("pr") is None and "reason" in row:
                        missing[key] = dict(issue=row["issue"],reason=row["reason"],next="inspect-pr-link")
                    else:
                        missing.pop(key,None)
                state.update(reviewLinkInventory=slot,missingReviewLinks=missing)
            if not items:
                record.update(state="complete",receipt=digest)
        elif job=="question-sweep":
            record["decisions"]={}
            record["repairs"]={str(item["issue"]):item["repair"] for item in observed["items"] if item.get("repair")}
            if not items:
                record.update(state="complete",receipt=digest,result="no-answered-questions")
        else:
            if "candidates" in observed:
                record.update(candidates=observed["candidates"],excluded=observed["excluded"])
            if observed.get("deferred"):
                record.update(state="complete",receipt=digest,result="deferred-for-promotion",reason=observed["deferred"])
            elif not items or observed.get("candidates") == []:
                record.update(state="complete",receipt=digest,result="empty-train")
        try:
            store.append(tip,state)
            return record
        except Conflict:
            continue
    raise Conflict(f"the {job} queue for this hour could not be recorded: the journal was busy for every try; the queue is recorded on the next tick")
