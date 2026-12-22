"""No session of the project outlives its work, and no turn waits for a receipt that can never be accepted.

A worker session is the process's: when its action is settled, superseded or ended, the process closes the session and
removes it from the list. Four steps, every pass:

1. A launch that Herdr carries out but the journal never recorded (a restart fell between the two) is recorded from
   Herdr, so the worker's acknowledgment finds its launch receipt.
2. A turn whose receipt was refused its full count and whose worker has had a bound to correct it, or whose purpose
   another route has settled, is settled (interrupted, or exhausted at its last turn) with the reason, and its stage is
   free for its next turn through the normal path.
3. A live session whose action is settled is closed and removed.
4. A live session of the project that no unsettled action points at, for longer than a bound, is closed and said once
   as a `Session fault:`.

Never touched: the Director's terminal and the launch that owns it, an owner Alert (`ask-*`), a start helper, an
unnamed terminal, a terminal of another project, and every terminal an unsettled action holds or launched from."""
import json
import subprocess
import sys
import time

from .dispatch import Refused, last_turn
from .journal import Conflict

EVERY = 60               # seconds between passes
RECORDED_AFTER = 300     # seconds a claimed launch may stay unrecorded before Herdr's own record is taken
SETTLED_AFTER = 120      # seconds a settled worker's session may take to exit by itself
REFUSED_BOUND = 1800     # seconds a worker has to correct a receipt refused its full count: the acknowledgment deadline
UNOWNED_BOUND = 1800     # seconds a session may live with no unsettled action pointing at it
READ_AGAIN = 300         # seconds its worker's acknowledgment is given to be read again after a launch is recorded
FILING_LAST = 5          # turns of a backlog filing, as observe_filing_exit counts them
LOOKS = 40               # sessions read in detail in one pass
OPEN = frozenset(("reserved", "launched", "acknowledged"))
LEADS = frozenset(("issue-team", "governor"))


def say_default(text):
    print(text, file=sys.stderr, flush=True)


def listed(run):
    out = run(["hc", "ls", "--all", "--json"], capture_output=True, text=True, timeout=30, check=True).stdout
    return [row for row in json.loads(out)["terminals"] if isinstance(row, dict)]


def detail(run, address):
    row = json.loads(run(["hc", "get", "--json", address], capture_output=True, text=True, timeout=15, check=True).stdout)
    return row if row.get("address") == address else None


def held(state):
    """What no sweep may close: the Director, and the receipts, terminals and launch parents unsettled actions hold."""
    owner = state.get("owner") or {}
    launch = state.get("directorLaunch") or {}
    keep = {item for item in (owner.get("terminal"), launch.get("id"), launch.get("terminal")) if item}
    for receipt, row in state.get("actions", {}).items():
        if row.get("status") == "settled":
            continue
        request = row.get("architectRequest") or {}
        keep.update(item for item in (receipt, row.get("terminal"), request.get("lead") if request.get("selfStage") else None,
                                      state.get("workerLaunchParents", {}).get(receipt)) if item)
    return keep


def superseded(state, row):
    """Why this unsettled text-correction turn serves nothing any more, or None: its Task's correction record says the
    correction was settled, by a route other than this turn's own receipt."""
    if row.get("stage") != "requirement-review" or row.get("planningSubject") != "text" or row.get("status") not in OPEN:
        return None
    for task in state.get("tasks", {}).values():
        record = (task or {}).get("textCorrection") or {}
        if record.get("action") == row.get("id") and record.get("status") == "settled":
            return "its correction was settled by another route"
    return None


def refused_out(row, now):
    """Why this turn's receipt will never be accepted, or None: refused its full count, and its worker has had the
    bound to correct it since the last refusal and has not been acknowledged after it."""
    refusal = row.get("receiptRefusal") or {}
    if (row.get("status") not in OPEN or row.get("stage") in LEADS or row.get("stage") == "development"
            or (row.get("architectRequest") or {}).get("selfStage") or type(refusal.get("at")) is not int
            or int(row.get("acknowledgedAt") or 0) > refusal["at"] or now < refusal["at"] + REFUSED_BOUND):
        return None
    return "its receipt was refused %d times (%s) and not corrected within %d seconds" % (
        refusal.get("count", 0), refusal.get("reason", "refused"), REFUSED_BOUND)


def end_turn(state, row, now, reason):
    """Settle one open turn as not delivered, free the Task's slot and its recheck, and say why on the row."""
    from .workflow import restore_recheck
    # A Requirement's own review and correction turn that no receipt reached is bounded by its wait and its fault, never parked as
    # spent (undelivered.parks): the next turn of a fresh worker is the process's own way out. Every other turn is as it was.
    from .undelivered import parks
    spent = (row.get("ordinal", 0) >= FILING_LAST if row["stage"] == "backlog-filing" else parks(row) and bool(last_turn(state, row)))
    row.update(status="settled", disposition="exhausted" if spent else "interrupted", settledAt=now,
               endedBy=dict(reason=reason, at=now, terminal=row.get("terminal")))
    restore_recheck(state, row)
    task = state.get("tasks", {}).get(str(row.get("issue")))
    if task and task.get("active") == row["id"]:
        task["active"] = None
    return spent


def settle_ended(cfg, store, receipt, decide, clock):
    """Settle `receipt` when `decide(state,row)` still gives a reason on the journal as it is now. Returns
    (reason, terminal, exhausted) or None."""
    for _ in range(8):
        tip, state = store.read()
        row = state.get("actions", {}).get(receipt)
        reason = decide(state, row) if row and row.get("status") in OPEN and row.get("epoch") == state.get("epoch") else None
        if not reason:
            return None
        spent = end_turn(state, row, int(clock()), reason)
        try:
            store.append(tip, state)
        except Conflict:
            continue
        return reason, row.get("terminal"), spent
    return None


def close(run, address):
    for verb in ("kill", "rm"):
        run(["hc", verb, address], text=True, capture_output=True, timeout=15)


def record_launches(cfg, store, now, find, say):
    """Record the terminal Herdr holds for a launch the journal lost."""
    from .effects import reconcile_launch
    from .herdr import terminal_identity
    _, state = store.read()
    recorded = []
    for receipt, row in list(state.get("actions", {}).items()):
        if (row.get("status") != "reserved" or row.get("transport") != "send-claimed" or row.get("terminal")
                or row.get("epoch") != state.get("epoch") or now < int(row.get("sendClaimedAt") or now) + RECORDED_AFTER):
            continue
        try:
            found = find(*terminal_identity(state, receipt), cfg["worktree"])
            if found:
                reconcile_launch(store, receipt, cfg["machine"], lambda *_: found)
        except (OSError, ValueError, RuntimeError, Refused, Conflict, subprocess.SubprocessError):
            continue  # this launch is read again next pass; the others are not held up by it
        if found:
            recorded.append(receipt)
            say(f"Launch of {row['stage']} for #{row['issue']} recorded from Herdr ({receipt[:12]}): the worker "
                f"session {found} was running and the journal had lost it; its acknowledgment is read again")
    return recorded


def sweep(cfg, store, memory, *, enabled=lambda: True, clock=time.time, run=subprocess.run, out=None, find=None):
    """One pass. Returns the addresses closed."""
    say = out or say_default
    now = int(clock())
    if now < memory.get("due", 0):
        return []
    memory["due"] = now + EVERY
    _, state = store.read()
    if not state or (state.get("owner") or {}).get("machine") != cfg["machine"] or state.get("retirement") or not enabled():
        return []
    if find is None:
        from .herdr import find_launch as find
    grace = memory.setdefault("grace", {})
    for receipt in record_launches(cfg, store, now, find, say):
        grace[receipt] = now + READ_AGAIN
    _, state = store.read()
    closed, ended = [], []
    for receipt, row in list(state["actions"].items()):
        why = superseded(state, row) or refused_out(row, now)
        if why and enabled() and grace.get(receipt, 0) <= now:
            done = settle_ended(cfg, store, receipt, lambda live, current: (superseded(live, current) or refused_out(current, now)), clock)
            if done:
                ended.append((receipt, row, done))
    for receipt, row, (reason, terminal, spent) in ended:
        from .worker_receipts import action_area, release_worker_grant
        try:
            release_worker_grant(action_area(cfg, receipt), cfg["project"], receipt)
        except (OSError, KeyError, ValueError, RuntimeError, Refused):
            pass
        text = (f"Turn of {row['stage']} for #{row['issue']} ended ({receipt[:12]}): {reason}; its session is closed and "
                + ("it has no turn left" if spent else "the stage is given again"))
        say(("Process fault: " + text) if spent else text)
        if terminal:
            close(run, terminal)
            closed.append(terminal)
    _, state = store.read()
    keep, seen = held(state), memory.setdefault("seen", {})
    project, looked, found = cfg["project"], 0, []
    live = [row for row in listed(run) if row.get("state") == "live" and isinstance(row.get("address"), str)
            and "/" not in row["address"] and isinstance(row.get("name"), str) and row["name"]
            and not row["name"].startswith(("ask-", "start-")) and row["address"] not in keep and row["address"] not in closed]
    for row in live:
        if looked >= LOOKS:
            break
        looked += 1
        try:
            info = detail(run, row["address"])
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            continue
        labels = (info or {}).get("labels") or {}
        receipt = labels.get("process.action")
        if not info or info.get("state") != "live" or labels.get("process.project") != project or not isinstance(receipt, str) or receipt in keep:
            continue
        action = state["actions"].get(receipt)
        if action is not None and action.get("status") == "settled":
            if now >= int(action.get("settledAt") or 0) + SETTLED_AFTER:
                found.append((row, "settled"))
        elif action is None:
            first = seen.setdefault(row["address"], now)
            created = int((info.get("created_ms") or 0) // 1000) or first
            if now >= max(min(first, created), 0) + UNOWNED_BOUND and now - first >= EVERY:
                found.append((row, "unowned"))
    for address in [a for a in seen if a not in {r["address"] for r in live}]:
        del seen[address]
    for row, kind in found:
        if not enabled():
            break
        close(run, row["address"])
        closed.append(row["address"])
        seen.pop(row["address"], None)
        if kind == "unowned":
            say(f"Session fault: {row['address']} {row['name']} was live with no unsettled action pointing at it for "
                f"over {UNOWNED_BOUND // 60} minutes; the process closed it")
    settled = [row for row, kind in found if kind == "settled"]
    if settled:
        say(f"Closed {len(settled)} sessions of settled work: " + ", ".join(f"{r['address']} {r['name']}" for r in settled))
    return closed
