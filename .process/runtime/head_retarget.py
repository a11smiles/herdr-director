"""A published pull request whose head moved past the head the Task records is measured again for the head it holds.

The process's own completion step (and the security dispatch it makes for the completion check) asks the host about the
pull request at the head the Task recorded. When a head that answers review comments was put on the pull request ahead
of the handoff (task_publication.push_answer) and the completion worker then referred it without a change, that recorded
head is no longer the pull request's head: every request for it is refused ("PR head differs from the request") and
nothing re-issues it for the head the pull request has. No team step, ruling or turn can clear that.

The Task goes back to completion, the stage whose handoff publishes a head: conformance and QA already approved the head
the pull request holds, so the completion turn is reopened with one more turn and its QA report is the one for that
head. The handoff then records the head, and the completion check (with the security review that head owes) is the
ordinary one. Nothing is skipped, and it is done once for each moved head (RETARGETS) so it cannot loop.
"""
import sys
import time

from .dispatch import Refused

RETARGETS = 2


def pull_head(binding, pr, *, read=None):
    """The head the host holds for this pull request, or None when it cannot be read."""
    if read is None:
        from .tracker import query as read
    try:
        head = (read(["api", f'repos/{binding["slug"]}/pulls/{pr}']).get("head") or {}).get("sha")
    except (OSError, ValueError, RuntimeError, Refused):
        return None
    return head if isinstance(head, str) and len(head) == 40 else None


def approved_qa(state, issue, head):
    """The latest settled, approved QA turn whose input head is `head`, or None."""
    rows = [state["actions"][key] for key in state.get("stages", {}).get(f"{issue}/qa", []) if key in state["actions"]]
    found = [row for row in rows if row.get("status") == "settled" and row.get("disposition") == "approved"
             and row.get("inputHead") == head and row.get("assessment")]
    return found[-1] if found else None


def owed(state, issue, task, live):
    """The QA turn that backs `live` when the Task's recorded head is behind the pull request's head and the head the
    Task delivered, with its conformance and QA approvals, is that head; else None."""
    published = task.get("publication") or {}
    delivered = state["actions"].get(task.get("artifact")) or {}
    if (task.get("stage") != "verify-task-completion" or task.get("active") or not published.get("pr") or published.get("merged")
            or str(issue) in state.get("landedTasks", {}) or not live or live == published.get("head")
            or delivered.get("head") != live or delivered.get("disposition") != "approved"
            or sum(1 for row in task.get("headRetargets") or [] if row.get("to") == live) >= RETARGETS):
        return None
    from .review_threads import confirmed_head
    return approved_qa(state, issue, live) if confirmed_head(state, issue, live) else None


def retarget(state, issue, task, live, now):
    """Return the Task to completion for the head the pull request holds. Returns the log line, or None."""
    qa = owed(state, issue, task, live)
    if not qa:
        return None
    from .dispatch import refunded_turns, turns_used
    from .owner_stop import STOPPED
    history = state.get("stages", {}).get(f"{issue}/completion", [])
    last = state["actions"].get(history[-1]) if history else {}
    reopened = list(task.get("ownerReopened", []))
    if last and last.get("disposition") in STOPPED and last["id"] not in reopened:
        reopened.append(last["id"])
    turns = dict(task.get("ownerTurns", {}))
    used = turns_used(state, f"{issue}/completion") - refunded_turns(state, issue, "completion")
    base = (task.get("historyBaseline") or {}).get("remaining", {}).get("completion", 5)
    turns["completion"] = max(turns.get("completion", 0), used + 1 - base)
    before = (task.get("publication") or {}).get("head")
    task.update(qaReceipt=qa["id"], ownerReopened=reopened, ownerTurns=turns, stage="completion", completionCheck=None,
                publicationError=None, slotWait=int(now), headRetargets=[*(task.get("headRetargets") or []),
                                                                         dict(at=int(now), frm=before, to=live)])
    task.pop("slotResumed", None)
    task.setdefault("rechecks", {})["completion"] = task["artifact"]
    return (f"Task #{issue}: PR #{task['publication']['pr']} holds head {live[:12]}, which conformance and QA approved, and "
            f"the Task records {str(before)[:12]}; the process returns it to completion for the head the pull request holds "
            "(its handoff records it, and the completion check and the security review that head owes follow). No Governor "
            "turn is spent on it")


def retarget_task(store, binding, key, *, read_head=None, clock=time.time, out=None):
    """Write the retarget of Task `key` to the journal when its pull request's head moved. True when it was written."""
    from .journal import Conflict
    say = out or (lambda text: print(text, file=sys.stderr, flush=True))
    for _ in range(8):
        tip, state = store.read()
        task = state.get("tasks", {}).get(str(key)) or {}
        published = task.get("publication") or {}
        if task.get("stage") != "verify-task-completion" or not published.get("pr"):
            return False
        live = (read_head or pull_head)(binding, published["pr"])
        said = retarget(state, key, task, live, clock())
        if not said:
            return False
        try:
            store.append(tip, state)
        except Conflict:
            continue
        say(said)
        return True
    return False
