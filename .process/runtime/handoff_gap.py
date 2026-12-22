"""One plain line for every hand-off whose wait between a turn that settled and the next turn's acknowledgement is long.

A Task's turns follow one another: a worker settles, its lead sends the next turn, the next worker acknowledges. When that
takes more than BOUND seconds the broker says, once, how long each part took and what the Task waited on in the longest, from
the record alone, so a slow Task needs no digging through the journal to name its wait."""
import sys
import time

BOUND = 300

KINDS = {
    "owed": "its lead left a step undone and the Task queued for a seat again",
    "held": "the process held the next move and the lead's seat was given up",
    "process": "the next move was the process's own and the lead's seat was given up",
    "files": "the dispatch waited for files another Task edits",
    "refused": "the process had refused a dispatch and the lead's seat was given up",
}


def _clock(stamp):
    return time.strftime("%H:%M:%SZ", time.gmtime(int(stamp)))


def _name(row):
    return f"{row.get('coachingRole') or 'process'} {row.get('stage') or 'turn'}"


# The steps the process itself takes between a settled turn and the next turn it reserves, by (earlier stage, next stage):
# no lead is owed any of them, and each is served in turn by the process lane that serves every Task.
PROCESS_STEPS = {
    ("completion", "security"): ("publish-task-pr (the process opens the pull request)",
                                 "verify-task-completion (the process measures the published head)"),
    ("completion", "delivery-review"): ("publish-task-pr (the process opens the pull request)",
                                        "verify-task-completion (the process measures the published head)"),
    ("security", "delivery-review"): ("verify-task-completion (the process reads and publishes the verdict, then measures again)",),
}


def _logged(task, settled, reserved):
    """The steps the process lane recorded on the Task's row inside this window, in words, or None."""
    rows = [row for row in task.get("processLog") or [] if isinstance(row, dict) and settled <= int(row.get("begun") or 0) <= reserved]
    if not rows:
        return None
    parts, held = [], 0
    for row in rows:
        took = int(row["ended"]) - int(row["begun"])
        held += took
        waited = int(row.get("waited") or 0)
        parts.append(f"{row.get('stage')} {took / 60:.1f} min" + (f" ({waited} s of it waiting for the pull request's lock)" if waited else ""))
    longest = max(rows, key=lambda row: int(row["ended"]) - int(row["begun"]))
    between = max(reserved - settled - held, 0)
    return ("the process owned the steps between the two turns, and the lead's seat was given up: " + ", then ".join(parts)
            + f"; the longest of them {longest.get('stage')}; {between / 60:.1f} min went between the steps, for each step's turn in the process lane")


def _owned(prior, action, task=None):
    logged = _logged(task or {}, int(prior.get("settledAt") or 0), int(action.get("reservedAt") or action.get("acknowledgedAt") or 0))
    if logged:
        return logged
    steps = PROCESS_STEPS.get((prior.get("stage"), action.get("stage")))
    if not steps:
        return None
    return ("the process owned the steps between the two turns, and the lead's seat was given up: " + ", then ".join(steps)
            + "; each waited for its turn in the process lane, which serves one Task's step at a time")


def _before(state, action, settled, prior=None):
    """What the Task waited on between the earlier turn's settle and this turn's reservation, in words."""
    task = (state.get("tasks") or {}).get(str(action.get("issue"))) or {}
    yielded = [row for row in task.get("seatYields") or [] if isinstance(row, dict) and settled - 5 <= int(row.get("at") or 0)
               <= int(action.get("reservedAt") or action.get("acknowledgedAt") or 0)]
    if yielded:
        last = yielded[-1]
        return (f"the lead yielded its seat at {_clock(last['at'])}: {KINDS.get(last.get('kind'), 'the seat was given up')}; "
                f"{' '.join(str(last.get('reason') or '').split())[:160]}")
    owned = _owned(prior or {}, action, task)
    if owned:
        return owned
    return "its lead was seated: the lead read the result and sent the next turn"


def gap_line(state, action, *, bound=BOUND):
    """The line for this acknowledged turn, or None when the hand-off took no longer than `bound` seconds."""
    try:
        acked = int(action.get("acknowledgedAt") or 0)
        reserved = int(action.get("reservedAt") or acked)
        sent = int(action.get("sendClaimedAt") or reserved)
        issue = action.get("issue")
        earlier = [row for row in (state.get("actions") or {}).values()
                   if row.get("issue") == issue and row.get("id") != action.get("id") and 0 < int(row.get("settledAt") or 0) <= reserved]
        if not acked or not earlier:
            return None
        prior = max(earlier, key=lambda row: int(row["settledAt"]))
        settled = int(prior["settledAt"])
        total = acked - settled
        if total <= bound:
            return None
        parts = (("before the turn was reserved", max(reserved - settled, 0)), ("to launch it", max(sent - reserved, 0)),
                 ("to its acknowledgement", max(acked - sent, 0)))
        longest = max(parts, key=lambda part: part[1])
        why = _before(state, action, settled, prior) if longest is parts[0] else (
            "the process started the worker's session" if longest is parts[1] else "the worker's session took up its turn")
        return (f"Hand-off gap of #{issue}: {total / 60:.1f} min from the {_name(prior)} turn settled to the {_name(action)} turn "
                f"acknowledged ({'; '.join(f'{seconds / 60:.1f} min {label}' for label, seconds in parts)}); the longest wait, "
                f"{longest[1] / 60:.1f} min {longest[0]}: {why}")
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


def say(store, action_id, *, out=None):
    """Print the line for this turn when its hand-off was long. Never raises: it measures, it changes nothing."""
    try:
        _, state = store.read()
        line = gap_line(state, state["actions"][action_id])
        if line:
            print(line, file=out or sys.stderr, flush=True)
        return line
    except Exception:
        return None
