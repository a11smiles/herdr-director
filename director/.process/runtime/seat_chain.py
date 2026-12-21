"""How much work a Task holds up: the one count the seat order, the queue position and the wait reason read.

A Task is held up by another when it waits for it: a parked Task whose ownerDecision or answerBlockers name the other
(question_hold, dependency_wait), a native blocked-by the selection recorded for it (slotLent), or a development that
waits for the files the other writes (admission.overlap_holder, or the files its last seat yield named). The count of a
Task is the number of distinct open Tasks that wait on it, directly or through others; a cycle is walked once."""
import re

DONE = frozenset(("complete", "done"))
NATIVE = re.compile(r"blockers not merged[^:]*:\s*((?:#\d+[,\s]*)+)")


def open_task(state, number):
    task = state.get("tasks", {}).get(str(number))
    return str(number) not in state.get("landedTasks", {}) and (task is None or task.get("stage") not in DONE)


def numbers(found):
    return [n for n in found or [] if type(n) is int]


def edges(state):
    """{waiter: the open Tasks it waits on}, from the journal alone."""
    from .admission import overlap_holder
    from .seat_yield import holds_files
    out = {}
    def add(waiter, blockers):
        waiter = int(waiter)
        for number in blockers:
            if number != waiter and open_task(state, number) and open_task(state, waiter):
                out.setdefault(waiter, set()).add(number)
    for key, entry in (state.get("migrationInventory") or {}).items():
        if key not in state.get("tasks", {}) and isinstance(entry, dict) and str(key).isdigit():
            add(key, numbers((entry.get("ownerDecision") or {}).get("waitsOnTasks")))
    for key, task in (state.get("tasks") or {}).items():
        if not isinstance(task, dict) or not str(key).isdigit():
            continue
        own = task.get("ownerDecision") if isinstance(task.get("ownerDecision"), dict) else {}
        if own.get("waitsOnTasks") or (own and task.get("stage") == "owner-decision"):
            add(key, numbers(own.get("waitsOnTasks")) + numbers(task.get("answerBlockers")))
        if task.get("stage") == "development" and not task.get("active") and not own:
            try:
                holder = overlap_holder(state, int(key))
            except Exception:
                holder = None
            if holder:
                add(key, [holder])
            last = (task.get("seatYields") or [{}])[-1]
            if isinstance(last, dict) and last.get("kind") == "files":
                add(key, [n for n in numbers(last.get("blockers")) if holds_files(state, n)])
    for key, lent in (state.get("slotLent") or {}).items():
        found = NATIVE.search(str((lent or {}).get("reason") if isinstance(lent, dict) else ""))
        if found and str(key).isdigit():
            add(key, [int(n) for n in re.findall(r"#(\d+)", found.group(1))])
    return out


def held_up(state):
    """{Task: how many open Tasks wait on it, transitively}; a Task nothing waits on is absent."""
    waiting = {}
    for waiter, blockers in edges(state).items():
        for number in blockers:
            waiting.setdefault(number, set()).add(waiter)
    counts = {}
    for start in waiting:
        seen, todo = set(), [start]
        while todo:
            for waiter in waiting.get(todo.pop(), ()):
                if waiter not in seen and waiter != start:
                    seen.add(waiter)
                    todo.append(waiter)
        if seen:
            counts[start] = len(seen)
    return counts


def count(state, issue, held=None):
    return (held_up(state) if held is None else held).get(int(issue), 0)


def said(number):
    return "%d Task%s wait%s on it" % (number, "" if number == 1 else "s", "s" if number == 1 else "")


def leadless(state, key):
    """Whether this registered Task has a team slot recorded but nothing that works it: development, no turn out, no
    lead alive or reserved for it, and no wait of its own, whose development another Task's file claim blocks. It holds no seat and waits unseated;
    once the claim is released it is registered for its seat again."""
    task = (state.get("tasks") or {}).get(str(key)) or {}
    if (task.get("stage") != "development" or task.get("active") or task.get("slotWait")
            or task.get("slotEpoch") != state.get("epoch") or str(key) in (state.get("landedTasks") or {})
            or task.get("ownerDecision") or task.get("dispatchWait")):
        return False
    if any(row.get("issue") == int(key) and row.get("status") in ("reserved", "launched", "acknowledged")
           and row.get("epoch") == state.get("epoch") for row in (state.get("actions") or {}).values()):
        return False
    from .admission import overlap_holder
    return bool(overlap_holder(state, int(key)))
