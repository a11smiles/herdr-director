"""A delivery review requested on demand: the Tasks that have reached Complete and are owed a review now, and the record
that the request was made. The :00/:30 slots stay as the safety net; this only brings the review forward, so what is
reviewed (the head, the inputs, the rerun limit) is decided where it always was (delivery_review, scheduled_review)."""
from .delivery_review import RERUNS, repair_owed, rerun_owed
from .dispatch import check_epoch
from .journal import Conflict, waited


def owed_reviews(state):
    """{issue: mark} of the registered Tasks that are Complete at a published head no delivery review has judged (or
    whose last review the process runs again by itself), whose request has not been made, and that the process is not
    still repairing. The mark names the head and how many reviews it has had, so a corrected head is a new request."""
    asked = state.get("reviewRequests", {})
    found = {}
    for key, task in sorted(state.get("tasks", {}).items()):
        published = task.get("publication") or {}
        head = published.get("head")
        if (not str(key).isdigit() or task.get("stage") != "complete" or task.get("active") or not published.get("pr")
                or not head or key in state.get("landedTasks", {}) or repair_owed(state, key)):
            continue
        runs = [state["actions"][name] for name in state.get("stages", {}).get(f"{key}/delivery-review", [])
                if state["actions"][name].get("head") == head]
        if runs and not (len(runs) <= RERUNS and rerun_owed(state, key, runs[-1], "")):
            continue
        mark = f"{head}/{len(runs)}"
        if asked.get(key) != mark:
            found[key] = mark
    return found


def record_requests(store, epoch, marks):
    """Write the requests that were made, so a restart of the broker does not make them again."""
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
