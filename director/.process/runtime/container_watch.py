"""End what a dead worker container left behind, in the pass after it is seen gone.

Every lead and worker runs in a container labelled with its receipt. When the container is gone (Docker was
restarted, the machine slept through a kill) the harness in the terminal stays up with nothing behind it, so
nothing it was given can come back. The watch lists the project's containers once a pass. A turn that is out with
no container in two passes running is ended as not delivered and takes no turn of its stage; a lead is settled as
interrupted, which seats its replacement in the same service pass. While Docker does not answer nothing is ended:
no answer says nothing about a container. And only a container this watch has seen running can be gone: one it
never saw (a launch that runs no container, a Docker that lists another machine's) is not judged."""
import json
import subprocess
import sys
import time
from pathlib import Path

from .journal import Conflict

GRACE = 120     # seconds a launch has to bring its container up before its absence counts
ASK = 8         # seconds Docker has to answer
ENDED = ("plan", "conformance", "qa", "development", "security", "delivery-review")


def listed(cfg, run=subprocess.run):
    """The receipts of the project's running worker containers, or None when Docker does not answer."""
    try:
        found = run(["docker", "ps", "--filter", "label=process.worker.project=" + cfg["project"], "--format",
                     '{{.Label "process.worker"}}'], check=True, capture_output=True, text=True, timeout=ASK)
    except (OSError, subprocess.SubprocessError):
        return None
    return {line.strip() for line in found.stdout.splitlines() if line.strip()}


def seen_before(cfg, memory, alive, state):
    """The receipts whose container this watch has seen running, kept beside the journal so a restart of the
    broker does not forget them. Receipts of turns that are no longer out are dropped."""
    kept = Path(str(cfg["witness"]) + ".containers") if cfg.get("witness") else None
    if "seen" not in memory:
        try:
            memory["seen"] = set(json.loads(kept.read_text())) if kept else set()
        except (OSError, ValueError, TypeError):
            memory["seen"] = set()
    out = {holder(row) for row in state.get("actions", {}).values() if row.get("status") != "settled"}
    seen = (memory["seen"] | alive) & out
    if seen != memory["seen"]:
        memory["seen"] = seen
        try:
            if kept:
                kept.write_text(json.dumps(sorted(seen)))
        except OSError:
            pass
    return seen


def holder(row):
    """The receipt whose container carries this turn: the lead's for a stage the lead works itself, else its own."""
    request = row.get("architectRequest") or {}
    return request.get("lead") if request.get("selfStage") and request.get("lead") else row["id"]


def gone(state, alive, now, seen):
    """The turns and leads that are out and whose container was seen running and is listed no longer, oldest first."""
    rows = [row for row in state.get("actions", {}).values()
            if row.get("epoch") == state.get("epoch") and row.get("status") in ("launched", "acknowledged")
            and row.get("terminal") and row.get("stage") != "governor"
            and now - int(row.get("sendClaimedAt") or row.get("reservedAt") or now) >= GRACE and holder(row) not in alive and holder(row) in seen]
    return sorted(rows, key=lambda row: (row.get("reservedAt") or 0, row["id"]))


def end(state, row, now):
    """End one turn or lead whose container is gone. Returns what was ended, or None when it is left to the
    recovery of its own stage."""
    record = dict(at=now, terminal=row.get("terminal"))
    if row["stage"] == "issue-team":
        from .seat_yield import end_turns
        end_turns(state, row, now)
        for turn in state["actions"].values():
            closed = turn.get("idleClosed")
            if isinstance(closed, dict) and closed.get("at") == now and holder(turn) == row["id"] and turn["id"] != row["id"]:
                turn["idleClosed"]["containerGone"] = True
        row.update(status="settled", disposition="interrupted", settledAt=now, containerGone=record)
        return "lead"
    if holder(row) != row["id"]:
        return None     # a stage its lead works itself ends with the lead
    if row["stage"] not in ENDED:
        return None
    if row.get("scopeRefusal"):
        return None     # it waits on a plan scope decision, which ends it: the stage is not given again before that
    if row["stage"] == "development":
        # A developer's turn is not ended by the idle rule's record alone: it is settled here, in this pass, and its
        # Task is given the stage again with what the developer left in its checkout.
        from .refill import release_gone
        release_gone(state, row, now)
        return "turn"
    if row.get("idleClosed"):
        return None
    from .idle_worker import end_turn
    end_turn(state, row, now, True)
    row["idleClosed"]["containerGone"] = True
    return "turn"


def sweep(cfg, store, memory, *, enabled=lambda: True, clock=time.time, run=subprocess.run, out=None, close=None):
    """One pass. Returns False when Docker did not answer, else True. `memory` keeps what was seen gone last pass."""
    say = out or (lambda text: print(text, file=sys.stderr, flush=True))
    now = int(clock())
    _, state = store.read()
    if not state or (state.get("owner") or {}).get("machine") != cfg["machine"] or state.get("retirement") or not enabled():
        return True
    alive = listed(cfg, run)
    if alive is None:
        if not memory.get("down"):
            memory["down"] = now
            say("Docker does not answer: no worker container can be checked and none is treated as gone until it answers")
        return False
    if memory.pop("down", None):
        say("Docker answers again")
    known = seen_before(cfg, memory, alive, state)
    missing = {row["id"] for row in gone(state, alive, now, known)}
    seen, memory["missing"] = memory.get("missing", set()), missing
    for key in sorted(missing & seen):
        for _ in range(8):
            tip, live = store.read()
            row = live["actions"].get(key) or {}
            if live.get("epoch") != state["epoch"] or row.get("id") not in {found["id"] for found in gone(live, alive, now, known)}:
                break
            what = end(live, row, now)
            if not what:
                break
            try:
                store.append(tip, live)
            except Conflict:
                continue
            say(f"{'Lead' if what == 'lead' else row['stage'].capitalize() + ' turn'} {key[:12]} of #{row['issue']} ended: its worker "
                f"container no longer exists. " + ("Its replacement is seated now and is given the Task's live step"
                                                   if what == "lead" else "The turn is not counted and the stage is given again"))
            try:
                if close is None:
                    from .owner_stop import close_lead as close
                close(cfg, live, row)
                if what == "turn" and row["stage"] != "development":
                    from .worker_receipts import action_area, release_worker_grant
                    release_worker_grant(action_area(cfg, key), cfg["project"], key)
            except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError):
                pass
            break
    return True
