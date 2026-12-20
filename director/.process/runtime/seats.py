"""A seat is work, never a place that is held: the one definition of who holds a team seat.

`holders(state, terminals, now)` is the only reading of the project's seats. Selection's "every team seat is taken"
line, the slot queue's capacity checks (director.require_slot, director.occupied_issues), the under-work reading and
the control panel all call it. A Task holds a seat only while it has WORK IN HAND:

  a) a worker turn that is out (dispatched and not settled), or a review that is running;
  b) a live lead session (its terminal exists) with a next step admissible now: the admission the dispatch gate asks
     (workflow.stage_refusal and the broker's gates, read by `admission_wait`) names no wait for it; or
  c) a lead launch in flight for at most LAUNCH_GRACE seconds, after which "recorded but not running" counts for
     nothing and the launch is retried through the queue.

Everything else holds no seat at once, with no idle bound: a wait of any kind (a hold, a park, a file wait, a stage
the process carries, a refused dispatch, a recorded `await` step), a lead that ended with nothing owed. The Task keeps
its stage and its records and stands in the slot queue at its priority; it is seated again when its state changes
(`waiting` answers None), and while it cannot work it blocks no free seat.

`fill` is the pass that keeps the seats working: it releases the holders that have no work in hand, seats the first
Task of the queue that has work admissible now (a Task refused at seating is skipped in the same pass), says the
result once per change, and records a seat fault, never silently, when a seat stays empty beside workable work."""
import copy
import sys
import time

from .dispatch import Refused

LAUNCH_GRACE = 60
# How long a free seat may stand beside a workable Task, or a holder without work, before it is a seat fault.
FAULT_AFTER = 180
FAULTS_KEPT = 20
OPEN = ("reserved", "launched", "acknowledged")
# How often the pass reads the admission of every seated Task, in seconds.
FILL_EVERY = 15
# A terminal missing from one listing is not gone: it must be absent again at least this many seconds later, and a listing
# that is empty changes nothing.
GONE_AFTER = 20
# The same wait verdict must be read again this many seconds later before a lead is stood down for it.
VERDICT_AFTER = 10
WORKLESS = ("complete", "done", "owner-decision", "await-split-delivery")
CAUSES = ("parked", "held", "process", "files", "refused", "finished")


def record_of(state, issue):
    return state.get("tasks", {}).get(str(issue)) or state.get("migrationInventory", {}).get(str(issue)) or {}


def lead_of(state, issue):
    return state.get("actions", {}).get(state.get("issueTeams", {}).get(str(issue))) or {}


def stamp(row):
    """When this turn was reserved, sent or acknowledged, or 0 for a record that carries no time."""
    return max(int(row.get(key) or 0) for key in ("reservedAt", "sendClaimedAt", "acknowledgedAt"))


def observed(state, terminals):
    """The terminals the seats are read against: the ones given, else the ones the last pass of the broker saw (the
    journal readers have no Herdr), else None when nothing is known and a recorded lead is taken as running."""
    if terminals is not None:
        return terminals
    seen = state.get("seatObserved")
    return set(seen["terminals"]) if seen and "terminals" in seen else None


def waiting(state, issue, now=None):
    """(cause, why) this issue has no step a team can take now, or None while it has one. The same answer decides
    whether it holds a seat, stands in the slot queue and is seated for. A recorded admission verdict counts only
    for the state it was read against (`seatWait`), so a change of the Task's state ends the wait."""
    from .dispatch_wait import standing
    from .owner_park import parked as entry_parked
    from .owner_stop import parked as task_parked
    from .review_wait import process_carried
    from .seat_yield import mark, needs_no_team, no_team_reason
    now = time.time() if now is None else now
    key = str(issue)
    task = state.get("tasks", {}).get(key)
    entry = state.get("migrationInventory", {}).get(key) or {}
    if key in state.get("landedTasks", {}):
        return "finished", "its delivery is recorded"
    if not task:
        if entry and entry_parked(entry):
            return "parked", "it waits for its owner or the Governor"
        why = needs_no_team(state, issue)
        if why:
            return "process", why
        wait = standing(state, issue)
        return ("held", " ".join(str(wait.get("reason")).split())[:200]) if wait else None
    stage = str(task.get("stage") or "")
    if stage in WORKLESS or task_parked(task):
        return "parked", f"the Task is at {stage}, which no team works"
    if stage.startswith("adjudicate"):
        # A case the Governor rules on: no team step is owed whatever turn is out.
        return "process", f"the Governor rules at {stage}, which needs no team"
    if task.get("active"):
        return None
    from .admission import awaits_start
    if awaits_start(task):
        return "held", "it waits for the project's start of its approved plan, which needs no team"
    why = no_team_reason(state, issue, now)
    if why:
        return ("files" if "files" in why else "held" if "holds its dispatch" in why else "process"), why
    if process_carried(state, key) or stage == "publish-task-pr" or (
            stage == "verify-task-completion" and (task.get("completionCheck") or {}).get("next") != "review-task-security"):
        return "process", f"the process carries {stage}, which needs no team"
    wait = task.get("seatWait")
    if wait and wait.get("mark") == mark(state, issue):
        return wait.get("cause") or "refused", wait.get("reason") or "its next step is refused"
    return None


def admission_wait(channel, state, issue):
    """The wait this Task stands in by the admission the dispatch gate asks, as dict(cause, reason[, queue]), or None
    while its next step is admissible. A recorded `await` step is a wait (batch54's await-admission and the held
    moves of the process), and so is a dispatch the gate refuses; a full team cap is no wait of the Task's own."""
    from .admission import FilesHeld
    from .broker import CapacityFull
    from .director_channel import dispatch_error
    from .issue_team import PROCESS_HELD, team_status
    status = team_status(channel, state, issue)
    step = status.get("nextAction") or {}
    named = str(step.get("next") or "")
    if named in PROCESS_HELD or named.startswith("await"):
        why = " ".join(str(step.get("reason") or "").split())[:200]
        return dict(cause="held", reason=f"{named}{': ' + why if why else ''}")
    if step:
        return None
    stage = status.get("stage")
    if not (status.get("role") and stage in channel.cfg.get("targets", {})):
        return None
    error = dispatch_error(channel, state, issue, stage)
    from .journal import Conflict
    if error is None or isinstance(error, (CapacityFull, Conflict)) or not isinstance(error, Refused):
        # A journal-busy, a gateway or any other fault is no wait: only a definite refusal or hold is.
        return None
    from .seat_yield import fault
    said = " ".join(str(error).split())[:200] or fault(error)
    if isinstance(error, FilesHeld):
        return dict(cause="files", reason=f"its {stage} dispatch waits for files another Task is editing: {said}",
                    queue=(status["role"], error))
    return dict(cause="refused", reason=f"dispatching {stage} is refused: {said}")


def out_turn(state, issue, terminals, now=None):
    """The worker turn of this issue that is out, or None: dispatched and not settled, in this epoch, beside no team
    (a review or a filing holds no seat), and not one its Task left behind when it gave up its seat."""
    from .director import BESIDE_TEAMS, left_behind
    for row in state.get("actions", {}).values():
        if (row.get("issue") == issue and row.get("status") in OPEN
                and row.get("epoch", state.get("epoch")) == state.get("epoch") and row.get("stage") not in BESIDE_TEAMS and row.get("stage") != "issue-team"
                and row.get("planningSubject") != "correction"
                and not left_behind(state, row, terminals if terminals is not None else ())):
            terminal = row.get("terminal")
            if (now is not None and terminal and terminals is not None and "/" not in str(terminal) and terminal not in terminals
                    and now - stamp(row) > LAUNCH_GRACE and stamp(row)):
                # Recorded as out, but its terminal is gone: a stale flag, no worker is at this turn.
                continue
            return row
    return None


def dispatching_development(state, issue, lead, now):
    """Whether this Task's approved plan was settled less than IDLE_AFTER ago and its lead is to dispatch development:
    plan approval, the project's start and the developer dispatch are one piece of work, in which the lead keeps its seat."""
    from .seat_yield import IDLE_AFTER
    task = state.get("tasks", {}).get(str(issue)) or {}
    if task.get("stage") != "development" or not task.get("approvedPlan"):
        return False
    plans = [int(row.get("settledAt") or 0) for row in state.get("actions", {}).values()
             if row.get("issue") == issue and row.get("stage") == "plan" and row.get("status") == "settled"
             and row.get("disposition") == "approved" and row.get("epoch") == state.get("epoch")]
    return bool(plans) and now - max(plans) < IDLE_AFTER


def work_in_hand(state, issue, now, terminals):
    """Why this issue holds a seat, or None when it has no work in hand (the definition in the module's words)."""
    from .owner_stop import parked as task_parked
    if task_parked(state.get("tasks", {}).get(str(issue))):
        # Held for the owner or for process repair: whatever turn is recorded, nobody works the Task.
        return None
    out = out_turn(state, issue, terminals, now)
    if out:
        return f"{out.get('stage') or 'a'} out"
    if any(review.get("running") and review.get("issue") == issue for review in state.get("taskPRReviewAttempts", {}).values()):
        return "delivery review out"
    if any(row.get("repairPr") and row.get("repairPublication") == "pending" and row.get("issue") == issue
           and row.get("epoch") == state.get("epoch") for row in state.get("actions", {}).values()):
        return "repair publishing"
    lead = lead_of(state, issue)
    if lead and lead.get("status") in OPEN and lead.get("epoch") == state.get("epoch"):
        running = lead.get("terminal") and (terminals is None or lead["terminal"] in terminals)
        if running:
            found = waiting(state, issue, now)
            if found and found[0] in ("held", "refused") and dispatching_development(state, issue, lead, now):
                return "lead live (dispatching development)"
            if found and found[0] == "held" and "project's start" in found[1]:
                # The process is starting the Task for its lead, which asked for development and is answered once the
                # start is recorded: the lead keeps its seat (the start has its own bound) and is never stood down mid-step.
                return "lead live (its start is being made)"
            return None if found else "lead live"
        since = stamp(lead)
        if (not since or now - since <= LAUNCH_GRACE) and not waiting(state, issue, now):
            return "lead launching"
        return None
    task = state.get("tasks", {}).get(str(issue))
    if (task and task.get("slotEpoch") == state.get("epoch") and not task.get("slotWait")
            and task.get("stage") not in ("recover-development", *WORKLESS)):
        # Registered and waiting for its lead: the lead is launched in the pass that registered it.
        since = int(task.get("slotAt") or 0)
        return "lead launching" if (not since or now - since <= LAUNCH_GRACE) and not waiting(state, issue, now) else None
    return None


def booked(state, terminals):
    """The issues (and terminals no action owns) that may hold a seat: every one a record of this epoch ties to a
    team. `holders` keeps those with work in hand."""
    from .director import BESIDE_TEAMS, left_behind, teamed_issues
    from .owner_park import parked
    from .review_wait import process_carried
    recorded = state
    terminals = () if terminals is None else terminals
    out = set(terminals)
    lent = set(state.get("slotLent", {})) - set(map(str, teamed_issues(state)))
    for key, task in state.get("tasks", {}).items():
        if ("slotEpoch" in task and task["slotEpoch"] == state.get("epoch") and not task.get("slotWait") and key not in lent
                and task.get("stage") not in {"complete", "done", "recover-development", "await-split-delivery", "owner-decision"}
                and key not in state.get("landedTasks", {}) and not process_carried(recorded, key)):
            out.add(int(key))
    for receipt, action in state.get("actions", {}).items():
        terminal = action.get("terminal")
        if (not terminal and action.get("transport") == "send-claimed" and action.get("status") == "reserved"
                and action.get("epoch") == state.get("epoch") and type(action.get("issue")) is int):
            terminal = getattr(terminals, "pending_by_receipt", {}).get(receipt)
        issue = action.get("issue")
        if terminal in terminals:
            out.discard(terminal)
        if type(issue) is not int:
            continue
        if action.get("stage") in BESIDE_TEAMS or action.get("planningSubject") == "correction":
            continue
        task = state.get("tasks", {}).get(str(issue), {})
        if action.get("stage") == "issue-team" and task.get("stage") == "await-split-delivery":
            continue
        if action["status"] != "settled" and left_behind(recorded, action, terminals):
            continue
        if action["status"] == "settled" and terminal not in terminals and process_carried(recorded, str(issue)):
            continue
        unfinished = (bool(task) and task.get("stage") not in {"complete", "done", "recover-development", "await-split-delivery", "owner-decision"}
                      and str(issue) not in state.get("landedTasks", {}))
        continuing = unfinished and task.get("scope_evidence")
        if action.get("repairPr") and action.get("repairPublication") == "pending":
            continuing = True
        adopted = state.get("migrationInventory", {}).get(str(issue), {})
        if not task and (parked(adopted) or adopted.get("slotWait")):
            continue
        if ((terminal in terminals and (action["status"] != "settled" or unfinished))
                or (action.get("epoch", state.get("epoch")) == state.get("epoch") and (action["status"] != "settled" or continuing))):
            out.add(issue)
    for review in state.get("taskPRReviewAttempts", {}).values():
        if review.get("running") and review.get("issue"):
            out.add(review["issue"])
    return out


def holders(state, terminals=None, now=None):
    """{issue: why it holds its seat} in order: the one definition of who holds a team seat. A terminal that no
    recorded action owns holds one too (keyed by its address). `terminals` are the live terminals the seats are read
    against; None reads those the last pass of the broker recorded."""
    now = time.time() if now is None else now
    terminals = observed(state, terminals)
    rows = {}
    tracked = {*state.get("tasks", {}), *state.get("migrationInventory", {})}
    for holder in sorted(booked(state, terminals), key=str):
        if type(holder) is not int or (str(holder) not in tracked and holder in (terminals or ())):
            rows[holder] = "a terminal no recorded action owns"
            continue
        why = work_in_hand(state, holder, now, terminals)
        if why:
            rows[holder] = why
    return rows


def unowned(state, terminals):
    """A seat read as the capacity checks want it: the issues that hold one, with every terminal no action owns."""
    return set(holders(state, terminals))


def release(state, issue, now, why):
    """Take the seat of a Task that has no work in hand. Its lead, if one is recorded as running, is interrupted (the
    caller closes its terminal); the Task keeps its stage and every record, and stands in the slot queue at its
    priority: a returning Task outranks new selection, but it blocks no free seat while it cannot work."""
    from .seat_yield import mark
    record = record_of(state, issue)
    lead = lead_of(state, issue)
    from .review_wait import STOOD_DOWN
    open_lead = bool(lead and lead.get("status") in ("launched", "acknowledged") and lead.get("epoch") == state.get("epoch"))
    if why[0] in ("finished", "parked", "process"):
        return  # a finished, parked or process-carried Task joins no queue: the flow that stands its lead down settles it, and it holds no seat meanwhile
    if open_lead:
        lead.update(status="settled", disposition="interrupted", settledAt=now, seatYield=dict(step="seat-release", at=now))
    elif lead and lead.get("status") == "settled" and lead.get("disposition") == STOOD_DOWN:
        lead["disposition"] = "interrupted"
    cause, said = why
    last = (record.get("seatYields") or [{}])[-1]
    if not open_lead and lead and last.get("lead") == lead.get("id") and last.get("mark") == mark(state, issue):
        return  # this lead's seat was already given up for this state (an idle yield rests the Task): nothing more to record
    row = dict(at=now, step="seat-release", mark=mark(state, issue), lead=lead.get("id"), kind="process",
               reason=f"stood down at once, with no idle wait: {said}")
    record["seatYields"] = [*(record.get("seatYields") or [])[-4:], row]
    record.update(slotWait=now, slotResumed=True)
    record.pop("slotYielded", None)


def queue_order(state, now):
    """The Tasks of the slot queue that have a step now, in the order they take a seat."""
    from .director import seat_line
    return seat_line(state, now)


def line(state, cap, held, now):
    """One line for the log: who holds each seat, and what the rest wait for when a seat is free."""
    rows = [f"#{issue} {record_of(state, issue).get('stage') or record_of(state, issue).get('next')} ({why})"
            for issue, why in held.items() if type(issue) is int]
    text = f"Seats {len(held)}/{cap}: " + ", ".join(rows)
    if len(held) < cap:
        counts = {}
        for key in sorted({*state.get("tasks", {}), *state.get("migrationInventory", {})}, key=int):
            issue = int(key)
            if issue in held:
                continue
            found = waiting(state, issue, now)
            if found:
                if found[0] != "finished" and (state.get("tasks", {}).get(key) or {}).get("stage") not in ("complete", "done"):
                    counts[found[0]] = counts.get(found[0], 0) + 1
            elif key in state.get("tasks", {}) or (state.get("migrationInventory", {}).get(key) or {}).get("slotWait"):
                counts["workable"] = counts.get("workable", 0) + 1
        workable = counts.pop("workable", 0)
        text += ("; " + (f"{workable} workable Task(s) wait to be seated" if workable else "nothing else is workable")
                 + (": " + ", ".join(f"{count} {cause}" for cause, count in sorted(counts.items())) if counts else ""))
    return text


def workable_unseated(state, held, now):
    """The Tasks that could take a free seat now: they stand in the slot queue."""
    return [issue for issue in queue_order(state, now) if issue not in held]


def note_faults(state, cap, held, live, now, say):
    """The seat invariant. A seat that stays empty more than FAULT_AFTER seconds beside a workable Task, or a holder
    that has no work in hand, is said as "Seat fault:" and recorded in `seatFaults` (bounded). Returns True when the
    record changed."""
    import json
    before = json.dumps([state.get("seatWatch"), state.get("seatFaults")], sort_keys=True)
    faults = []
    queued = workable_unseated(state, held, now) if cap - len(held) > 0 else []
    if queued:
        watch = state.setdefault("seatWatch", {})
        watch.setdefault("since", now)
        watch["issues"] = queued
        if now - watch["since"] > FAULT_AFTER:
            free = cap - len(held)
            faults.append(dict(issues=queued[:free], reason=f"{free} seat(s) free for more than {FAULT_AFTER // 60} minutes "
                                                              f"while {', '.join('#%d' % n for n in queued[:free])} could work"))
    else:
        state.pop("seatWatch", None)
    for issue in [number for number in held if type(number) is int]:
        if not work_in_hand(state, issue, now, live):
            faults.append(dict(issues=[issue], reason=f"#{issue} holds a seat with no worker out and no admissible step"))
    known = {(tuple(row["issues"]), row["reason"]) for row in state.get("seatFaults", [])}
    for fault in faults:
        if (tuple(fault["issues"]), fault["reason"]) in known:
            continue
        state["seatFaults"] = [*state.get("seatFaults", [])[-(FAULTS_KEPT - 1):], dict(fault, at=now)]
        say(f"Seat fault: {fault['reason']}")
    return json.dumps([state.get("seatWatch"), state.get("seatFaults")], sort_keys=True) != before


def effective_terminals(channel, state, live, now):
    """The live terminals as the seats are read: one that a recorded lead or turn names and the listing lacks is still
    counted until it was absent on two readings at least GONE_AFTER seconds apart. A listing with nothing in it says nothing."""
    missing = channel.__dict__.setdefault("seatMissing", {})
    named = {row.get("terminal") for row in state.get("actions", {}).values()
             if row.get("status") in OPEN and row.get("epoch", state.get("epoch")) == state.get("epoch")}
    shown = copy.copy(live)
    if not live:
        # A listing with nothing in it says nothing: every recorded terminal is taken as running this pass.
        shown.update(terminal for terminal in named if terminal and "/" not in str(terminal))
        return shown
    for terminal in named:
        if not terminal or "/" in str(terminal):
            continue
        if terminal in live:
            missing.pop(terminal, None)
        elif now - missing.setdefault(terminal, now) < GONE_AFTER:
            shown.add(terminal)
    for terminal in [t for t in missing if t in live]:
        missing.pop(terminal)
    return shown


def fill(channel, now=None, *, seat=None, say=None, close=None):
    """One pass that keeps the seats working. Returns the text it said (the seats line), or None. See the module."""
    from .journal import Conflict
    say = say or (lambda text: print(text, file=sys.stderr, flush=True))
    now = int(time.time() if now is None else now)
    try:
        cap, raw = channel.broker.capacity()
    except (Refused, OSError, ValueError, KeyError, TypeError):
        return None
    live = raw
    for _ in range(4):
        tip, state = channel.store.read()
        if (not state or (state.get("owner") or {}).get("machine") != channel.cfg["machine"] or not channel.enabled()):
            return None
        state = copy.deepcopy(state)
        epoch = state["epoch"]
        live = effective_terminals(channel, state, raw, now)
        released = []
        changed = False
        # 1. the admission verdicts of the Tasks that have a lead on its way or running, against the state they were read at
        from .seat_yield import mark
        for key, task in state.get("tasks", {}).items():
            lead = lead_of(state, int(key))
            if not (lead and lead.get("status") in OPEN and lead.get("epoch") == epoch) and not (
                    task.get("slotEpoch") == epoch and not task.get("slotWait")):
                # a wait read for a state the Task has left is dropped; one that still describes its state stays, so a
                # Task given back its seat for it is not seated again to be refused the same step
                if (task.get("seatWait") or {}).get("mark") not in (None, mark(state, int(key))) and task.pop("seatWait", None):
                    changed = True
                continue
            if task.get("stage") in WORKLESS or str(key) in state.get("landedTasks", {}) or task.get("active"):
                continue
            try:
                found = admission_wait(channel, state, int(key))
            except Exception:  # a gate that cannot be read says nothing: the step stays admissible
                found = None
            before = task.get("seatWait")
            seen = channel.__dict__.setdefault("seatVerdicts", {})
            sign = (found["cause"], found["reason"]) if found else None
            prior = seen.get(key)
            if sign is not None and prior and prior[0] == sign and now - prior[1] >= VERDICT_AFTER:
                pass                                   # the same verdict twice: a definite wait
            elif sign is not None and not before:
                if not prior or prior[0] != sign:
                    seen[key] = (sign, now)
                found = None                           # read once: not yet a wait
            if sign is None:
                seen.pop(key, None)
            if found:
                if found.get("queue") and lead.get("status") == "acknowledged":
                    from .issue_team import queue_file_wait
                    role, held = found["queue"]
                    queue_file_wait(channel, lead, dict(operation="dispatch-role", issue=int(key), role=role), held)
                new = dict(cause=found["cause"], reason=found["reason"], mark=mark(state, int(key)))
                if not before or (before.get("cause"), before.get("reason"), before.get("mark")) != (new["cause"], new["reason"], new["mark"]):
                    task["seatWait"] = dict(new, at=now)
                    changed = True
            elif before:
                task.pop("seatWait")
                changed = True
        # 2. a seat that holds no work is taken at once
        held = holders(state, live, now)
        seen_now = dict(terminals=sorted(live), at=now)
        if (state.get("tasks") or state.get("actions")) and (state.get("seatObserved") or {}).get("terminals") != seen_now["terminals"]:
            state["seatObserved"] = seen_now
            changed = True
        for issue in sorted(number for number in booked(state, live) if type(number) is int):
            key = str(issue)
            task = state.get("tasks", {}).get(key) or {}
            if issue not in held:
                why = waiting(state, issue, now) or ("idle", "it has no lead and no launch on its way")
                lead = lead_of(state, issue)
                if (lead and lead.get("status") in OPEN and lead.get("epoch") == epoch and lead.get("terminal") in live
                        and why[0] not in ("finished", "parked", "process")):
                    released.append(dict(lead))
                release(state, issue, now, why)
                changed = True
            elif task.get("slotEpoch") == epoch and not task.get("slotAt") and held.get(issue) == "lead launching":
                task["slotAt"] = now
                changed = True
        faults = note_faults(state, cap, holders(state, live, now), live, now, say)
        if changed or faults:
            try:
                channel.store.append(tip, state)
            except Conflict:
                continue
        for lead in released:
            try:
                if close is None:
                    from .owner_stop import close_lead as close
                close(channel.cfg, state, lead)
            except Exception:
                pass
        break
    else:
        return None
    # 3. the free seats go to the first Task of the queue with work admissible now; one that is refused is skipped
    _, state = channel.store.read()
    seen = set()
    skipped = {}
    while True:
        held = holders(state, live, now)
        if len(held) >= cap:
            break  # only a Task that holds none was released in step 2, so a seat given up there is never one counted here
        pick = next((issue for issue in queue_order(state, now) if issue not in seen and issue not in held
                     and replaceable(state, issue)), None)
        if pick is None:
            break
        seen.add(pick)
        try:
            (seat or channel.assign_team)(pick, state)
        except Exception as error:  # refused at seating: the next Task of the queue is tried in this same pass
            from .seat_yield import fault
            skipped[pick] = " ".join(str(error).split())[:160] or fault(error)
        _, state = channel.store.read()
    held = holders(state, live, now)
    if len(held) < cap:
        # A free seat is offered to selection at once, not at the next minute.
        channel.boot_check_at = 0
    text = line(state, cap, held, now)
    if skipped:
        text += "; skipped at seating: " + ", ".join(f"#{n} ({why})" for n, why in sorted(skipped.items()))
    if text != getattr(channel, "seats_line", None):
        channel.seats_line = text
        say(text)
    return text


def replaceable(state, issue):
    """Whether a lead can be seated for this queued Task: none is recorded, or the last one ended in a way that
    wants a replacement (issue_team.admit_team). A queued existing pull request of a later iteration than the earliest
    open one is not seated here: selection seats it when nothing of the earlier iteration can start (the earliest
    iteration has the free seat first), and a free seat is offered to selection at once."""
    from .director import NO_ITERATION, WORKING
    working = WORKING.get(state.get("project")) or (state.get("boardOrder") or {}).get("working")
    entry = state.get("migrationInventory", {}).get(str(issue))
    if (entry and str(issue) not in state.get("tasks", {}) and working is not None
            and str(entry.get("iterationStart") or NO_ITERATION) > working):
        return False
    lead = lead_of(state, issue)
    return not lead or lead.get("epoch") != state.get("epoch") or (
        lead.get("status") == "settled" and lead.get("disposition") in ("interrupted", "not-delivered", "owner-decision"))


def hold(store, issue, reason, now=None):
    """Record that this Task's next step is refused now, against the state it was read at, so the queue, the seats and
    selection all pass it over until its state changes (`waiting`). Used by the pass that was refused its start."""
    from .journal import Conflict
    from .seat_yield import mark
    now = int(time.time() if now is None else now)
    for _ in range(4):
        tip, state = store.read()
        task = (state or {}).get("tasks", {}).get(str(issue))
        if not task:
            return False
        task["seatWait"] = dict(cause="refused", reason=reason, mark=mark(state, issue), at=now)
        try:
            store.append(tip, state)
            return True
        except Conflict:
            continue
    return False
