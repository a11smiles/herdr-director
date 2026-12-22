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


def unlanded(state, number):
    """Whether this Task has not merged: a Task that is complete, with its pull request open, still has the files."""
    task = (state.get("tasks") or {}).get(str(number))
    return str(number) not in (state.get("landedTasks") or {}) and (task is None or task.get("stage") != "done")


def progress(task):
    """How near a Task is to merging, for the order of seats and of files (smaller first): published work first (its pull
    request is open: complete, ready or on a train, then waiting on its checks or review, then returned to development),
    then an interrupted development, then a development, then anything before it. Published work is finished before new
    work begins."""
    if (task.get("publication") or {}).get("pr"):
        from .director import NEARNESS
        stage = task.get("stage")
        # An interrupted development is nearer than a development that was not: its work was begun.
        return (0, -1 if stage in DONE else len(NEARNESS) - 1.5 if stage == "recover-development" else next((place for place, names in enumerate(NEARNESS) if stage in names), len(NEARNESS)))
    return ({"recover-development": 1, "development": 2}.get(task.get("stage"), 3), 0)


def precedence(state, number):
    """(iteration, progress): the part of the order of two Tasks that overlap that needs no pair (admission.line_key)."""
    from .director import NO_ITERATION
    task = (state.get("tasks") or {}).get(str(number))
    entry = (state.get("migrationInventory") or {}).get(str(number)) or {}
    # An existing pull request that holds no registered Task is published work.
    return (str((task or entry).get("iterationStart") or NO_ITERATION), progress(task) if task else (0, 0))


def blocks(state, first, second, graph=None):
    """Whether Task `first` blocks Task `second`, directly or through others: a tracker blocker, a park on Tasks, a native
    blocked-by. Having dependents is no rank of its own; only the pair counts."""
    return reaches(edges(state, False) if graph is None else graph, int(second), int(first))


def goes_first(state, first, second, graph=None, order=None):
    """(whether `first` claims overlapping files before `second`, whether that was decided before who started first): the
    earliest iteration; then the blocker of the other; then nearness to merge (progress); then who started first."""
    graph = edges(state, False) if graph is None else graph
    one, two = precedence(state, first), precedence(state, second)
    if one[0] != two[0]:
        return one[0] < two[0], True
    if blocks(state, first, second, graph):
        return True, True
    if blocks(state, second, first, graph):
        return False, True
    if one[1] != two[1]:
        return one[1] < two[1], True
    order = started_at(state) if order is None else order
    return order.get(int(first), (float("inf"), int(first))) < order.get(int(second), (float("inf"), int(second))), False


def owner_held(task):
    """Whether this Task is parked for its owner's answer (a Question, a choice): it holds no files from others meanwhile."""
    own = task.get("ownerDecision") if isinstance(task.get("ownerDecision"), dict) else {}
    return task.get("stage") == "owner-decision" and bool(own) and not (own.get("governor") or own.get("process") or own.get("waitsOnTasks")) and bool(
        own.get("waitsOn") or own.get("productQuestion") or own.get("ownerChoice") or own.get("ask"))


def can_hold(state, number, graph=None):
    """Whether this Task holds files against another: it has a head (a published pull request) and does not wait for its
    owner, or it is in work now (a development, not parked, not waiting on an open Task). A Task that cannot itself start
    (parked for its blockers, for its owner, still at its plan) holds nothing until it can."""
    task = (state.get("tasks") or {}).get(str(number)) or {}
    if owner_held(task):
        return False
    if (task.get("publication") or {}).get("pr"):
        return True
    graph = edges(state, False) if graph is None else graph
    return task.get("stage") in ("development", "recover-development") and not task.get("ownerDecision") and not graph.get(int(number))


def answers_comments(state, task):
    """Whether this Task's development is the answer to review comments recorded on its own published pull request (or on
    the draft train that carries it): a correction on its own branch, or a reason. Its files are already on that branch
    and merge through the train, whose conflict handling (a member left out for a conflict returns with the other member's
    side) orders the overlap; waiting for an earlier claimant would hold the comment, and with it the train, behind work that
    may never come to it. It claims its files for the others all the same (can_hold)."""
    published = task.get("publication") or {}
    seen = (state.get("reviewThreads") or {}).get(str(published.get("pr"))) or {}
    return bool(published.get("pr") and not published.get("merged") and task.get("gateCorrection") and seen.get("threads")
                and seen.get("head") == published.get("head"))


def repairs_base(task):
    """Whether this Task's development is the repair of a conflict between its own published pull request and the moved
    default branch: the process prepared the merge (base_merge.pending) and every file it leaves in conflict is a file the
    Task's recorded claim already carries. Those files are on its own branch; a Task that merely wants them does not come
    before it."""
    from .admission import claimed_files
    from .base_merge import pending
    published = task.get("publication") or {}
    merge = pending(task)
    return bool(merge and merge.get("files") and published.get("pr") and not published.get("merged")
                and task.get("stage") == "development" and set(merge["files"]) <= set(claimed_files(task)))


def edited_now(state, waiter):
    """{Task: its files} for every other Task that has a worker or dispatch of its own out now (admission.turn_out), and the
    files of a repair of a pull request still out: the files someone is editing this moment."""
    from .admission import claimed_files, repair_files, turn_out, written_files
    found = {}
    for key, task in (state.get("tasks") or {}).items():
        if isinstance(task, dict) and key != str(waiter) and str(key).isdigit() and unlanded(state, key) and turn_out(state, key):
            found[int(key)] = set(claimed_files(task) if task.get("launchAdmission") else task.get("declaredFiles") or [])
            found[int(key)].update(written_files(state, task))
    for action in (state.get("actions") or {}).values():
        if (action.get("repairPr") and action.get("status") != "settled" and action.get("issue") != waiter
                and unlanded(state, action.get("issue"))):
            found.setdefault(action["issue"], set()).update(repair_files(action))
    return found


def contested(state, waiter, files):
    """The files of `files` that `waiter` waits for other Tasks' claims over: all of them, except that a Task which answers
    review comments on its own published branch (answers_comments) does not wait over what its claim already carries
    (a new file it writes still waits), and a Task that repairs its own published pull request's conflict with the moved
    base (repairs_base) waits over what its claim carries only while another Task has a writer out on any file its claim carries (edited_now). The
    one place that says whether a Task waits for another's files: the seat order
    (claim_edges), the admission of its dispatch (admission.claim_conflict, admission.check_files) and the wait text and
    queue view built on them all ask it."""
    names = set(files)
    task = (state.get("tasks") or {}).get(str(waiter))
    if isinstance(task, dict) and answers_comments(state, task):
        from .admission import claimed_files
        return names - set(claimed_files(task))
    if isinstance(task, dict) and repairs_base(task):
        from .admission import claimed_files
        busy = set().union(*edited_now(state, waiter).values())
        # The repair turn is accepted against the whole claim: a writer out on any claimed file is a second writer.
        return (names - set(claimed_files(task))) | (names & busy)
    return names


def claim_edges(state, strict=False):
    """{waiter: the Tasks that claim its files before it}: a development that has no turn out waits for every Task that has
    not merged, that can hold files (can_hold), whose recorded claim (launchAdmission) overlaps its own and goes first
    (goes_first), whether that Task is seated, queued, resting, parked for the Governor, or complete with its pull request
    open: a Task never develops on a main that lacks the work of the Task whose files it shares. With `strict` only the
    pairs decided before who started first. Rings the pairwise order can make are broken (resolved)."""
    from .admission import claimed_files
    claims = {}
    for key, task in (state.get("tasks") or {}).items():
        if isinstance(task, dict) and str(key).isdigit() and unlanded(state, key):
            try:
                names = set(claimed_files(task))
            except (TypeError, AttributeError):
                names = set()
            if names:
                claims[int(key)] = names
    graph, order = edges(state, False), started_at(state)
    holders = {number for number in claims if can_hold(state, number, graph)}
    out = {}
    for waiter, names in claims.items():
        task = state["tasks"][str(waiter)]
        if task.get("stage") not in ("development", "recover-development") or task.get("active") or task.get("ownerDecision"):
            continue
        names = contested(state, waiter, names)
        if not names:
            continue
        busy = edited_now(state, waiter) if repairs_base(task) else {}
        busy = {number: held for number, held in busy.items() if held & names}
        earlier = set()
        for other in holders:
            if other != waiter and names & claims[other]:
                first, decided = goes_first(state, other, waiter, graph, order)
                if first and (decided or not strict):
                    earlier.add(other)
        # A Task that repairs its own base conflict comes after whoever is editing its files now, whatever that writer's recorded claim.
        earlier |= set(busy) - {waiter}
        if earlier:
            out[waiter] = earlier
    return resolved(out)[0]


def stalled_claims(state, now, after=1800):
    """[(waiter, claimant, minutes)]: a Task that waits for the files of a claimant that has not moved (no turn reserved, sent or
    settled) for `after` seconds, is not carried by a draft train and does not stand in the slot queue (which owns its wait)."""
    from .seat_yield import last_change
    from .director import queue_rank, slot_queue
    queued = set(slot_queue(state, now))
    found = []
    for waiter, claimants in sorted(claim_edges(state).items()):
        for claimant in sorted(claimants):
            changed = last_change(state, claimant)
            if changed and now - changed >= after and claimant not in queued and queue_rank(state, claimant) != 0 and not (
                    state["tasks"].get(str(claimant)) or {}).get("active"):
                found.append((waiter, claimant, int((now - changed) // 60)))
    return found


def edges(state, claims=True):
    """{waiter: the open Tasks it waits on}, from the journal alone; without `claims`, the waits that are no file claim."""
    out = {}
    def add(waiter, blockers, still=open_task):
        waiter = int(waiter)
        for number in blockers:
            if number != waiter and still(state, number) and open_task(state, waiter):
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
    for waiter, blockers in (claim_edges(state).items() if claims else ()):
        # An earlier claimant that itself waits (parked) for this Task cannot be waited for: no wait can end by waiting.
        add(waiter, [number for number in blockers if not reaches(number, waiter)], unlanded)
    for key, lent in (state.get("slotLent") or {}).items():
        found = NATIVE.search(str((lent or {}).get("reason") if isinstance(lent, dict) else ""))
        if found and str(key).isdigit():
            add(key, [int(n) for n in re.findall(r"#(\d+)", found.group(1))])
    return out


def held_up(state, claims=True):
    """{Task: how many open Tasks wait on it, transitively}; a Task nothing waits on is absent."""
    return counted(edges(state, claims))


def dependency_counts(state):
    """held_up by the waits that are no file claim: what decides which of two Tasks that write the same files goes first."""
    return held_up(state, False)


def counted(graph):
    waiting = {}
    for waiter, blockers in graph.items():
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


def reaches(graph, start, target):
    seen, todo = set(), [start]
    while todo:
        for number in graph.get(todo.pop(), ()):
            if number == target:
                return True
            if number not in seen:
                seen.add(number)
                todo.append(number)
    return False


def resolved(graph):
    """(the waits with every ring broken, the waits dropped to break one): edges are taken in Task order and one that
    would close a ring through the waits already kept is dropped, so that some Task of every ring is launchable."""
    kept, dropped = {}, []
    for waiter in sorted(graph):
        for number in sorted(graph[waiter]):
            if reaches(kept, number, waiter):
                dropped.append((waiter, number))
            else:
                kept.setdefault(waiter, set()).add(number)
    return kept, dropped


def waiting(state):
    """{Task: the open Tasks that must be delivered before it can work}, rings broken (resolved): a tracker blocker, a
    recorded park on Tasks, or the Task whose claim on the same files goes first (claim_order)."""
    return resolved(edges(state))[0]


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


def claim_wait(state, issue, queue=None):
    """The open Tasks this Task waits on: the Task that claimed its files before it (claim_order), a blocker, a park on
    Tasks. Where they stand (seated, queued, parked) is no matter: the Task is launchable only once they are delivered."""
    return sorted(waiting(state).get(int(issue), ()))
