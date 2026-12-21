"""A development referral that names an open Task as its prerequisite is a dependency wait, not a stop.

A developer whose approved plan makes another Task a hard prerequisite writes referral.json with `waitingOn` (the
Task numbers) and settles referred-to-owner: no change can be delivered until that Task is. That ends no work that a
Governor, an owner or a repair of the process could move. The Task is recorded as blocked by the open Tasks it names
exactly as a Task blocked for an owner's answer is (question_hold.hold_on_tasks): the tracker records the blocked-by
relationship, the Task is parked with who "Task #N", its team is released, and the Question hold sweep releases it by
itself when the last of them is delivered. The referred turn is credited as a turn lost to the process (nothing could
have moved it), and a Task already parked on such a referral by an earlier release converts the same way."""
import hashlib
import json
import re
import sys

from .authority import canonical
from .dispatch import Refused

NUMBER = re.compile(r"#?(\d{1,9})\Z")
OTHER_STOPS = ("waitsOn", "waitsOnTasks", "waitsOnFiling", "held", "gate", "verify", "scope", "scopeHandoff", "productQuestion",
               "ownerChoice", "ownerGrant")


def named(said):
    """The Task numbers a development referral says it waits on, in order; none when it names no prerequisite."""
    if not isinstance(said, dict) or (said.get("class") != "dependency" and "waitingOn" not in said):
        return []
    listed = said.get("waitingOn")
    found = []
    for item in listed if isinstance(listed, list) else [listed]:
        match = NUMBER.match(str(item).strip()) if isinstance(item, (int, str)) and not isinstance(item, bool) else None
        if match and int(match.group(1)) not in found:
            found.append(int(match.group(1)))
    return found[:10]


def referred(state, issue, task):
    """The settled development turn whose referral stopped this Task, or None when the Task is not stopped on one."""
    own = task.get("ownerDecision") or {}
    history = state.get("stages", {}).get(f"{issue}/development", [])
    last = state["actions"].get(history[-1]) if history else None
    if (task.get("stage") != "owner-decision" or task.get("active") or task.get("gateDecision") or task.get("spentStage")
            or str(issue) in state.get("landedTasks", {}) or any(own.get(key) for key in OTHER_STOPS)
            or not last or last.get("status") != "settled" or last.get("disposition") != "referred-to-owner"
            or last.get("scopeAsked") or last.get("missingVerdict")):
        return None
    return last


def note_waiting(cfg, store, state, action, request, *, read=None):
    """Keep the Tasks a development referral waits on on the turn itself as it settles, while its outbox exists: a
    cleaned worker area can no longer lose the dependency wait."""
    from .journal import Conflict
    from .referral import written
    if (action.get("stage") != "development" or request.get("target") != "referred-to-owner"
            or action.get("status") != "acknowledged" or action.get("waitingOn")):
        return
    try:
        numbers = [n for n in named((read or written)(cfg, action["id"])) if n != action.get("issue")]
    except (KeyError, TypeError, ValueError, OSError):
        return
    if not numbers:
        return
    for _ in range(8):
        tip, live = store.read()
        turn = live.get("actions", {}).get(action["id"]) or {}
        if turn.get("status") != "acknowledged":
            return
        turn["waitingOn"] = numbers
        try:
            store.append(tip, live)
            return
        except Conflict:
            continue


def owed(cfg, state, issue, task, is_open, *, read=None):
    """(turn, open Tasks) when this Task is stopped on a referral that waits on open Tasks of the project, else None."""
    from .referral import written
    last = referred(state, issue, task)
    if not last:
        return None
    try:
        said = (read or written)(cfg, last["id"])
    except (KeyError, TypeError):
        # A project record that cannot name its worker's area has no referral to read: the stop is what it was.
        said = None
    # The turn carries what its referral named when it settled: a cleaned outbox reads as nothing.
    numbers = [number for number in (named(said) or last.get("waitingOn") or []) if number != issue]
    found = []
    for number in numbers:
        other = state.get("tasks", {}).get(str(number)) or {}
        if str(number) in state.get("landedTasks", {}) or issue in ((other.get("ownerDecision") or {}).get("waitsOnTasks") or []):
            # Delivered already, or waiting on this Task itself: no wait can end by waiting.
            continue
        if is_open(number):
            found.append(number)
    return (last, sorted(found)) if found else None


def convert(state, issue, task, last, blockers, now):
    """Park the Task as blocked by those Tasks, in the record the Question holds release from."""
    from .question_hold import blocker_reason, park
    receipt = hashlib.sha256(canonical([state["project"], issue, "blocker-hold", blockers])).hexdigest()
    task["ownerDecision"] = dict(stage="development", resume="development", receipt=receipt, ask=False, at=now,
                                 waitsOnTasks=blockers, reason=blocker_reason(blockers))
    task["answerBlockers"] = [*task.get("answerBlockers", []), *(n for n in blockers if n not in task.get("answerBlockers", []))]
    task["dependencyWait"] = dict(turn=last["id"], waitingOn=blockers, at=now)
    if last["id"] not in task.get("processFaultTurns", []):
        task["processFaultTurns"] = [*task.get("processFaultTurns", []), last["id"]]
    for key in (receipt, (task.get("ownerDecision") or {}).get("asked")):
        state.get("reviewAssignments", {}).pop(key, None)
    return park(state, issue, task)


def sweep_one(binding, store, snapshot, enabled, key, task, found, now, *, link=None):
    """Record the blocked-by relationship on the tracker, then convert the Task. True when the journal changed."""
    from .owner_stop import _write
    from .question_hold import edit
    last, blockers = found
    for number in blockers:
        try:
            (link or edit)(binding, "blocked-by", int(key), number, answer=True)
        except Refused as error:
            # The Task's own record is what holds it; the tracker's edge is the visible copy.
            print(f"Task #{key} dependency on Task #{number}: the tracker did not record it: {' '.join(str(error).split())[:200]}",
                  file=sys.stderr, flush=True)
    done = _write(store, snapshot, enabled, key, task, lambda state, live: convert(state, int(key), live, last, blockers, now))
    if done:
        print(f"Task #{key} waits for " + " and ".join(f"Task #{n}" for n in blockers) + ": its development worker referred it "
              "until its prerequisite is delivered. It is a dependency wait, not a stop: no Governor or owner is asked",
              file=sys.stderr, flush=True)
    return done
