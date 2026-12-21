"""How much work a Task holds up: the one count the seat order, the queue position and the wait reason read.

A Task is held up by another when it waits for it: a parked Task whose ownerDecision or answerBlockers name the other
(question_hold, dependency_wait), a native blocked-by the selection recorded for it (slotLent), or a development that
waits for the files the other writes (the earlier claimant of overlapping files: claim_edges). The count of a
Task is the number of distinct open Tasks that wait on it, directly or through others; a cycle is walked once."""
import re

DONE = frozenset(("complete", "done"))
NATIVE = re.compile(r"blockers not merged[^:]*:\s*((?:#\d+[,\s]*)+)")


def open_task(state, number):
    task = state.get("tasks", {}).get(str(number))
    return str(number) not in state.get("landedTasks", {}) and (task is None or task.get("stage") not in DONE)


def numbers(found):
    return [n for n in found or [] if type(n) is int]


def started_at(state):
    """{Task: (when its first turn was reserved, number)}: the order in which Tasks claimed their files. A Task with no
    turn yet claims last."""
    first = {}
    for row in (state.get("actions") or {}).values():
        if type(row.get("issue")) is int and row.get("reservedAt"):
            first[row["issue"]] = min(first.get(row["issue"], row["reservedAt"]), row["reservedAt"])
    return {int(key): (first.get(int(key), float("inf")), int(key)) for key in (state.get("tasks") or {}) if str(key).isdigit()}


def past_development(task):
    """Whether this Task will write nothing more unless it is returned to development: its work is published and only
    its checks, review or completion wait (admission.releases says the same: its claim holds nobody back, and a Task
    returned to development claims again first)."""
    from .admission import CARRIED
    return task.get("stage") in CARRIED and not task.get("active")


def claim_edges(state):
    """{waiter: the earlier claimants of its files}: a development that has no turn out waits for every unfinished started
    Task whose recorded claim (launchAdmission) overlaps its own and was taken before it, whether that Task is seated,
    queued, resting or parked. What a Task holds now or releases for a moment is no part of it."""
    from .admission import claimed_files
    claims = {}
    for key, task in (state.get("tasks") or {}).items():
        if isinstance(task, dict) and str(key).isdigit() and open_task(state, key):
            try:
                names = set(claimed_files(task))
            except (TypeError, AttributeError):
                names = set()
            if names:
                claims[int(key)] = names
    order = started_at(state)
    out = {}
    for waiter, names in claims.items():
        task = state["tasks"][str(waiter)]
        if task.get("stage") != "development" or task.get("active") or task.get("ownerDecision"):
            continue
        earlier = {other for other, theirs in claims.items() if other != waiter and names & theirs
                   and not past_development(state["tasks"][str(other)])
                   and order.get(other, (float("inf"), other)) < order.get(waiter, (float("inf"), waiter))}
        if earlier:
            out[waiter] = earlier
    return out


def edges(state):
    """{waiter: the open Tasks it waits on}, from the journal alone."""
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
    parks = {waiter: set(found) for waiter, found in out.items()}
    def reaches(start, target):
        seen, todo = set(), [start]
        while todo:
            for number in parks.get(todo.pop(), ()):
                if number == target:
                    return True
                if number not in seen:
                    seen.add(number)
                    todo.append(number)
        return False
    for waiter, blockers in claim_edges(state).items():
        # An earlier claimant that itself waits (parked) for this Task cannot be waited for: no wait can end by waiting.
        add(waiter, [number for number in blockers if not reaches(number, waiter)])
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
    """Whether this registered Task has a team slot recorded but nothing that works it: development (or an interrupted one
    that waits to be recovered), no turn out, no
    lead alive or reserved for it, and no wait of its own, whose development another Task's file claim blocks. It holds no seat and waits unseated;
    once the claim is released it is registered for its seat again."""
    task = (state.get("tasks") or {}).get(str(key)) or {}
    if (task.get("stage") not in ("development", "recover-development") or task.get("active") or task.get("slotWait")
            or task.get("slotEpoch") != state.get("epoch") or str(key) in (state.get("landedTasks") or {})
            or task.get("ownerDecision") or task.get("dispatchWait")):
        return False
    if any(row.get("issue") == int(key) and row.get("status") in ("reserved", "launched", "acknowledged")
           and row.get("epoch") == state.get("epoch") for row in (state.get("actions") or {}).values()):
        return False
    if task.get("stage") == "recover-development":
        # An interrupted development with no lead waits for its seat in the queue, whatever its files: nothing else holds it.
        return True
    from .admission import overlap_holder
    return bool(overlap_holder(state, int(key)))


def queue_leadless(channel, clock=None):
    """Give every leadless Task that waits for another's files its place in the slot queue (slotWait), in the pass that
    sees it, so that the seat is never counted for it and it never silently takes one when the claim is released: it is
    queued, ranked by what waits on it, and launched when the files are free. Returns the Tasks stamped."""
    import time
    from .journal import Conflict
    for _ in range(4):
        tip, live = channel.store.read()
        now = int((clock or time.time)())
        found = [key for key in (live.get("tasks") or {}) if leadless(live, key)]
        if not found:
            return []
        for key in found:
            live["tasks"][key]["slotWait"] = now
            live["tasks"][key].pop("slotResumed", None)
        try:
            channel.store.append(tip, live)
            return found
        except Conflict:
            continue
    return []


def claim_wait(state, issue, queue):
    """The earlier claimants of this Task's files that move (seated, or standing in the launchable queue) and so keep it
    out of the queue; empty when none does."""
    from .dispatch_wait import seated_lead
    return sorted(n for n in claim_edges(state).get(int(issue), ()) if n in queue or seated_lead(state, n))
