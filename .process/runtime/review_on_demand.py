"""A delivery review requested on demand: the Tasks that have reached Complete and are owed a review now, and the record
that the request was made. The :00/:30 slots stay as the safety net; this only brings the review forward, so what is
reviewed (the head, the inputs, the rerun limit) is decided where it always was (delivery_review, scheduled_review)."""
import hashlib
import json

from .delivery_review import repair_owed, review_cause, review_holder, review_runs, review_step
from .dispatch import check_epoch
from .journal import Conflict, waited


def holders(state):
    """{issue key: (holder, pr, head)} of what the scheduled review judges: each registered Task that is Complete at a
    published head, and each adopted existing pull request whose completion check passed at its head."""
    found = {}
    for key, task in state.get("tasks", {}).items():
        published = task.get("publication") or {}
        if task.get("stage") == "complete" and not task.get("active") and published.get("pr") and published.get("head"):
            found[str(key)] = (task, published["pr"], published["head"])
    for key, entry in state.get("migrationInventory", {}).items():
        result = entry.get("completionCheck") or {}
        if (str(key) not in found and str(key) not in state.get("tasks", {}) and entry.get("verifyCompletion") and not entry.get("active")
                and entry.get("completionSource") == entry.get("evidence") and result.get("next") == "complete"
                and entry.get("pr") and entry.get("head") and (result.get("pr"), result.get("head")) == (entry["pr"], entry["head"])):
            found[str(key)] = (entry, entry["pr"], entry["head"])
    return found


def owed_reviews(state):
    """{issue: mark} of the Tasks (and adopted pull requests) the scheduled review would take at its next slot, whose request has
    not been made, and that the process is not still repairing: Complete at a published head that no review has judged, whose last
    review the process runs again by the same decision (delivery_review.review_step), or that the train left out and returned to
    Complete for its review. The mark names the head, how many reviews it has had and, for a return, the build that left it out,
    so a corrected head and a second return are each a new request."""
    asked = state.get("reviewRequests", {})
    found = {}
    for key, (holder, pr, head) in sorted(holders(state).items()):
        if not key.isdigit() or key in state.get("landedTasks", {}) or repair_owed(state, key):
            continue
        runs = [state["actions"][name] for name in state.get("stages", {}).get(f"{key}/delivery-review", [])
                if state["actions"][name].get("head") == head]
        step = review_step(state, key, runs, "")[0]
        mark = f"{head}/{len(runs)}"
        if step not in ("launch", "again") and key in state.get("tasks", {}):
            from .ready_left_out import RETURNED, build_row
            slot, back = build_row(state, key, holder, RETURNED)
            if not back or step == "held":
                continue
            mark += f"/{slot}"
        elif step not in ("launch", "again"):
            continue
        entry = asked.get(key) or {}
        if not (entry.get("mark") == mark and entry.get("made")):
            found[key] = mark
    return found


TRIES = 3


def entry_for(state, issue, mark, listed):
    """The journal entry of a request just made for this Task: its mark, how many times the queue was read for it, and
    whether it is made. A Task the board does not list yet is asked for again next pass; after TRIES the next slot takes it."""
    before = (state.get("reviewRequests") or {}).get(issue) or {}
    tries = (before.get("tries", 0) if before.get("mark") == mark else 0) + 1
    return dict(mark=mark, tries=tries, made=bool(listed) or tries >= TRIES)


def spent(state):
    """The Tasks whose entry the journal need not keep: they are no longer Complete (merged, closed, back in development)."""
    return [key for key in state.get("reviewRequests", {})
            if (state.get("tasks", {}).get(key) or {}).get("stage") != "complete" or key in state.get("landedTasks", {})]


def forget_requests(store, epoch):
    """Drop the entries of Tasks that left Complete, so the journal holds only what is still owed or just made."""
    for _ in waited():
        tip, state = store.read()
        check_epoch(state, epoch)
        gone = spent(state)
        if not gone:
            return
        for key in gone:
            del state["reviewRequests"][key]
        try:
            store.append(tip, state)
            return
        except Conflict:
            continue
    raise Conflict("the spent review requests could not be dropped: the journal was busy for every try; they are dropped on the next pass")


def record_requests(store, epoch, marks):
    """Write the requests that were made or tried (entry_for), so a restart of the broker neither makes them again nor forgets
    how often they were tried."""
    for _ in waited():
        tip, state = store.read()
        check_epoch(state, epoch)
        asked = state.setdefault("reviewRequests", {})
        if all(asked.get(key) == mark for key, mark in marks.items()):
            return
        asked.update(marks)
        try:
            store.append(tip, state)
            return
        except Conflict:
            continue
    raise Conflict("the review request could not be recorded: the journal was busy for every try; it is made again on the next pass")


# What ends a candidate's part of a slot without a verdict (jobs.finish_review_inventory).
FINISHED = {"superseded", "review-limit", "inspect-pr-link"}


REFUSED_FOR = 300   # seconds a candidate whose launch was refused is left alone (scheduled_review's own retry)


def note_refused(store, epoch, slot, issue, now):
    """Record on the slot that a reviewer could not be launched for this candidate just now: it waits, and no other Task's
    request waits for it."""
    for _ in waited():
        tip, state = store.read()
        check_epoch(state, epoch)
        job = (state.get("jobs") or {}).get(slot)
        if job is None or job.get("state") == "complete":
            return
        job.setdefault("launchRefused", {})[str(issue)] = int(now.timestamp())
        try:
            store.append(tip, state)
            return
        except Conflict:
            continue
    raise Conflict("the refused launch could not be recorded: the journal was busy for every try")


def waiting(job, row, step, now):
    """Whether a candidate only waits: for its checks, or after a launch that was refused a moment ago."""
    if step.get("next") == "await-ci":
        return True
    refused = (job.get("launchRefused") or {}).get(str(row["issue"]))
    return step.get("next") != "await-ci" and refused is not None and now.timestamp() - refused < REFUSED_FOR


def remaining(job):
    """The candidates of a slot that still have a part in it: no verdict, and the preparation not ended."""
    return [(row, (job.get("preparations", {}).get(str(row["issue"])) or {})) for row in job.get("candidates", [])
            if str(row["issue"]) not in job.get("verdicts", {})
            and (job.get("preparations", {}).get(str(row["issue"])) or {}).get("next") not in FINISHED]


def stuck_candidates(state, slot):
    """{issue: reason} of the remaining candidates of this slot that cannot progress: the Task is stopped on that review for
    the Governor, whose ruling moves it (a later slot takes it up then), and its last run is settled. A reviewer still out
    has its verdict to publish in this slot, so that candidate is never stuck."""
    from .stop_rulings import STOP
    job = state["jobs"][slot]
    if job.get("state") == "complete" or "inventory" not in job:
        return {}
    found = {}
    for row, step in remaining(job):
        stopped = review_holder(state, row["issue"]).get("ownerDecision") or {}
        runs = review_runs(state, row["issue"], review_cause(step)) if step.get("next") == "review-evidence" else []
        if runs and runs[-1].get("status") == "settled" and stopped.get("governor") == STOP and stopped.get("stage") == "delivery-review":
            found[str(row["issue"])] = "stopped on its delivery review for the Governor: its ruling moves it, a later slot takes it up then"
    return found


def stuck_reasons(state, slot):
    """{issue: reason} when no candidate left in this review slot can progress, else {}."""
    job = state["jobs"][slot]
    found = stuck_candidates(state, slot)
    return found if remaining(job) and len(found) == len(remaining(job)) else {}


def close_stuck(store, epoch, slot):
    """Close a slot none of whose remaining candidates can progress, with the reason per candidate; the reasons, or {}."""
    for _ in waited():
        tip, state = store.read()
        check_epoch(state, epoch)
        reasons = stuck_reasons(state, slot) if slot in state.get("jobs", {}) else {}
        if not reasons:
            return {}
        job = state["jobs"][slot]
        data = json.dumps([job["inventory"], job.get("preparations", {}), job.get("verdicts", {}), reasons],
                          sort_keys=True, separators=(",", ":")).encode()
        job.update(state="complete", receipt=hashlib.sha256(data).hexdigest(), result="no candidate can progress",
                   stuck=reasons)
        try:
            store.append(tip, state)
            return reasons
        except Conflict:
            continue
    raise Conflict("the stuck review slot could not be closed: the journal was busy for every try; it is closed on the next pass")


REVIEW = "completed-work-review"
GRACE = 120   # seconds a worker may hang past its own timeout before its slot is taken as abandoned


def collecting(cfg):
    """Whether a live worker holds the review job's lock (the operating system's, so a worker that died holds nothing):
    True or False, or None when this configuration has no cache to hold it in."""
    from . import job_detach
    from .jobs import building
    if not cfg.get("cache"):
        return None
    with building(job_detach.lock_path(cfg, REVIEW)) as mine:
        return not mine


def unread(state, slot, job, now, alive):
    """How a review slot without its inventory stands, as ("reading", why) while a live worker is collecting it or
    ("gone", why) when none is: no worker holds the job, or the worker has outlived its own timeout. `alive` is whether a
    worker holds the job (None when unknown, which is taken as yes within the worker's life)."""
    from .job_detach import LIFE, _instant
    when = _instant(slot)
    if when is None:
        return "gone", "its time is not readable"
    age = (now - when).total_seconds()
    if age > LIFE + GRACE:
        return "gone", f"its worker is gone: it should have ended {int(age - LIFE)} s ago"
    if alive is False:
        return "gone", "its worker is gone: no process is collecting the queue"
    return "reading", "its queue is still being read"


SEATS = 3   # reviewers that may be out at once (delivery_review.admit)


def reviewer_out(state, issue):
    """Whether a reviewer is out for this Task: its last delivery review is admitted and not settled."""
    names = state.get("stages", {}).get(f"{issue}/delivery-review", [])
    return bool(names) and state["actions"][names[-1]]["status"] != "settled"


def reviewers_out(state):
    """How many delivery reviewers are out, which is what the three seats count."""
    return sum(a.get("stage") == "delivery-review" and a["status"] != "settled" for a in state.get("actions", {}).values())


def slot_blocks(state, slot, now, alive):
    """Why this review slot stops a request, as (kind, why), or None. ONE answer for the broker that asks and the worker that
    starts the slot: `kind` is "reading" (its worker is collecting), "gone" (no worker is: it blocks nothing and is cleared) or
    "reviewing" (a candidate's reviewer can still be launched, or its verdict published)."""
    job = state["jobs"][slot]
    if job.get("job") != REVIEW or job.get("state") == "complete":
        return None
    if "inventory" not in job:
        return unread(state, slot, job, now, alive() if callable(alive) else alive)
    stuck = stuck_candidates(state, slot)
    live = [row for row, step in remaining(job) if str(row["issue"]) not in stuck and not waiting(job, row, step, now)]
    if live and not (all(reviewer_out(state, row["issue"]) for row in live) and reviewers_out(state) < SEATS):
        # A slot whose every live candidate has its reviewer out has none left to launch: its verdicts are published by that slot
        # whatever else is requested, so a Task delivered meanwhile waits only while all three seats are taken.
        return "reviewing", "a reviewer can still be launched for it, or one is running"
    return None


def blocking_slot(state, now, collecting=None):
    """The open review slot that stops a request, as (slot, why), or None: one whose queue is being read by a live worker, or
    that still has a candidate whose reviewer can be launched or whose verdict can be published. A slot no candidate of which
    can progress, or whose worker is gone, does not. `collecting` is whether a worker holds the job (a value or a call)."""
    memo = []
    def alive():
        if not memo:
            memo.append(collecting() if callable(collecting) else collecting)
        return memo[0]
    for slot in sorted(state.get("jobs", {})):
        found = slot_blocks(state, slot, now, alive)
        if found and found[0] != "gone":
            return slot, found[1]
    return None


def release_gone(store, epoch, state, now, alive, say):
    """Clear the review slots a collecting worker reserved and left without an inventory (`say` is told each, with the reason): the
    slot holds nothing, a new request is made in its place. The slots cleared."""
    from .manual_job import discard
    memo = []
    def known():
        if not memo:
            memo.append(alive() if callable(alive) else alive)
        return memo[0]
    cleared = []
    for slot in sorted(state.get("jobs", {})):
        found = slot_blocks(state, slot, now, known)
        if found and found[0] == "gone":
            discard(store, epoch, slot)
            say(slot, found[1])
            cleared.append(slot)
    return cleared


def request_collection(cfg, store, config):
    """Start the review job's manual slot as the scheduler's own check does, in a worker of its own session: the rows of the
    slot it started (or of the refusal in words). Nothing here touches the time budget, which is one global of the process."""
    import types
    from . import job_detach, kit_root
    from .launch_argv import argv_for
    argv = argv_for(kit_root()/"bin/process-broker", "inventory-due", "--config", str(config), "--job", "completed-work-review",
                    "--now", "--on-demand")
    args = types.SimpleNamespace(job=REVIEW, now=True, on_demand=True, slot=None, since_ms=None)
    return job_detach.answer(types.SimpleNamespace(cfg=cfg, store=store), args, argv)
