"""A train carries nothing out of compliance: a pull request of a registered Task rides it only while the journal says
that Task is delivered at the pull request's head and nothing is owed on it."""
import sys

CORRECTION_OWED = "correction-owed"
TASK_HELD = "task-held"
NOT_DELIVERED = "not-delivered-in-journal"
UNREADABLE = "journal-unreadable"
SAID = set()
WORDS = {CORRECTION_OWED: "a correction is owed on it in the journal",
         TASK_HELD: "the journal holds it (an owner decision, a review stop or a process step)",
         NOT_DELIVERED: "the journal does not have it delivered at this head",
         UNREADABLE: "the journal could not be read, so nothing is proven delivered"}


def ready_recorded(state, issue, pr, head, check):
    """The delivery review's Ready is recorded for this head: on the Task's own completion record or as a settled,
    approved delivery review of exactly this pull request head."""
    if check.get("status") == "Ready":
        return True
    return any(action.get("issue") == issue and action.get("stage") == "delivery-review"
               and action.get("status") == "settled" and action.get("disposition") == "approved"
               and (action.get("pr"), action.get("head")) == (pr, head)
               for action in (state.get("actions") or {}).values())


def undelivered(state, issue, pr, head):
    """Why the journal does not have this Task's pull request delivered, or None: no registered Task, or delivered
    at this head with nothing owed, stopped or held."""
    if not isinstance(state, dict):
        return UNREADABLE
    task = (state.get("tasks") or {}).get(str(issue))
    if not isinstance(task, dict):
        return None
    if task.get("correction") or task.get("gateCorrection"):
        return CORRECTION_OWED
    if task.get("ownerDecision") or task.get("reviewStop") or task.get("processStep"):
        return TASK_HELD
    check = task.get("completionCheck") or {}
    if (task.get("stage") != "complete" or check.get("next") != "complete" or check.get("head") != head
            or check.get("pr") not in (None, pr) or not ready_recorded(state, issue, pr, head, check)):
        return NOT_DELIVERED
    return None


def failures(state, members):
    """{pull request: failure} for each member of a built train whose Task the journal no longer has delivered; the
    shape the train drops a failed member by."""
    out = {}
    for row in members:
        reason = undelivered(state, row.get("issue"), row.get("pr"), row.get("head"))
        if reason:
            out[str(row.get("pr"))] = dict(pr=row.get("pr"), issue=row.get("issue"), head=row.get("head"),
                                       message=f"Task #{row.get('issue')} is not delivered: {WORDS[reason]} ({reason})")
    return out


def without_undelivered(state, observed):
    """A train inventory without the pull requests whose Task the journal does not have delivered: each is named in
    the exclusions with its reason, said once for its head, and joins a train once the journal has it delivered."""
    if not isinstance(observed, dict) or not observed.get("candidates"):
        return observed
    kept, dropped = [], []
    for row in observed["candidates"]:
        found = [(issue, undelivered(state, issue, row.get("pr"), row.get("head"))) for issue in row.get("issues") or []]
        found = [(issue, reason) for issue, reason in found if reason]
        if not found:
            kept.append(row)
            continue
        dropped.extend(dict(issue=issue, pr=row["pr"], head=row["head"], reason=reason) for issue, reason in found)
        for issue, reason in found:
            if (row["pr"], row["head"], reason) not in SAID:
                SAID.add((row["pr"], row["head"], reason))
                print(f"PR #{row['pr']} is held out of the train at {row['head'][:12]}: Task #{issue}: {WORDS[reason]} "
                      f"({reason}); it joins a train when the journal has it delivered",file=sys.stderr,flush=True)
    return dict(observed, candidates=kept, excluded=[*observed.get("excluded", []), *dropped])
