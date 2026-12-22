"""Remove the finished terminals the process leaves behind, a few each pass.

Every worker and every start request is a Herdr terminal that stays after it exits (`keep`), so a long run piles up
hundreds of them. The broker reads a worker's exit code and screen after the exit, so a worker terminal is removed
only once its action is settled in the record, or is unknown to the record and has been finished for a while. A
start terminal (the follower `director-start` opens) is read by nobody after it ends. Never removed: a live
terminal, one of another project, an Alert (`ask-*`), an unnamed terminal, and the terminal a lead shares with the
stage it works itself."""
import json
import re
import subprocess
import sys
import time
from pathlib import Path

EVERY = 180         # seconds between passes
LIMIT = 20          # removals in one pass
LOOKS = 40          # terminals read in detail in one pass
UNKNOWN_AGE = 1800  # seconds an unknown worker terminal has been finished before it is removed
START_AGE = 600     # seconds a start terminal has been finished before it is removed
RECHECK = 600       # seconds before a terminal that is not yet removable is read again
RECEIPT = re.compile(r"[0-9a-f]{64}")


def listed(run):
    out = run(["hc", "ls", "--all", "--json"], capture_output=True, text=True, timeout=30, check=True).stdout
    return [row for row in json.loads(out)["terminals"] if isinstance(row, dict)]


def protected(state):
    """Receipts and addresses that an unsettled action still holds: its own terminal and its lead's."""
    held = set()
    for row in state.get("actions", {}).values():
        if row.get("status") == "settled":
            continue
        request = row.get("architectRequest") or {}
        held.update(item for item in (row.get("id"), row.get("terminal"), request.get("lead") if request.get("selfStage") else None) if item)
    return held


def removable(cfg, state, held, detail, now):
    """Why this finished terminal may go ('settled', 'unknown', 'start'), or None when it stays."""
    labels = detail.get("labels") or {}
    finished = (detail.get("finished_ms") or 0) / 1000
    age = now - finished if finished else 0
    cwd = detail.get("cwd")
    inside = isinstance(cwd, str) and (Path(cwd).resolve() == Path(cfg["worktree"]).resolve()
                                       or Path(cfg["worktree"]).resolve() in Path(cwd).resolve().parents)
    argv = detail.get("argv") or []
    if (str(detail.get("name") or "").startswith("start-") and not labels.get("process.action")
            and len(argv) > 2 and str(argv[1]).endswith("director-start") and "--follow" in argv):
        return "start" if inside and age >= START_AGE else None
    receipt = labels.get("process.action")
    if not isinstance(receipt, str) or not RECEIPT.fullmatch(receipt) or labels.get("process.project") != cfg["project"]:
        return None
    if receipt in held or detail["address"] in held:
        return None
    action = state.get("actions", {}).get(receipt)
    if action:
        return "settled" if action.get("status") == "settled" else None
    return "unknown" if age >= UNKNOWN_AGE else None


def sweep(cfg, store, memory, *, enabled=lambda: True, clock=time.time, run=subprocess.run, out=None, limit=LIMIT):
    """One pass. Returns the addresses removed."""
    say = out or (lambda text: print(text, file=sys.stderr, flush=True))
    now = clock()
    if now < memory.get("due", 0):
        return []
    memory["due"] = now + EVERY
    _, state = store.read()
    if not state or (state.get("owner") or {}).get("machine") != cfg["machine"] or state.get("retirement") or not enabled():
        return []
    held, skip = protected(state), memory.setdefault("skip", {})
    for address in [a for a, until in skip.items() if until <= now]:
        del skip[address]
    candidates = [row for row in listed(run) if row.get("state") == "finished" and isinstance(row.get("address"), str)
                  and "/" not in row["address"] and isinstance(row.get("name"), str) and row["name"]
                  and not row["name"].startswith("ask-") and row["address"] not in skip and row["address"] not in held]
    removed, looked = [], 0
    for row in candidates:
        if len(removed) >= limit or looked >= LOOKS:
            break
        looked += 1
        address = row["address"]
        try:
            detail = json.loads(run(["hc", "get", "--json", address], capture_output=True, text=True, timeout=15, check=True).stdout)
            why = removable(cfg, state, held, detail, now) if detail.get("state") == "finished" and detail.get("address") == address else None
            if not why:
                # A terminal of an action still open is read again next pass: it is removed within one sweep of its
                # action settling, not a RECHECK after it was last read.
                receipt = (detail.get("labels") or {}).get("process.action")
                pending = state.get("actions", {}).get(receipt, {}).get("status") not in (None, "settled")
                skip[address] = now + (EVERY if pending else RECHECK)
                continue
            if run(["hc", "rm", address, "--json"], capture_output=True, text=True, timeout=15).returncode:
                skip[address] = now + RECHECK
                continue
            removed.append(f"{address} {row['name']} ({why})")
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            skip[address] = now + RECHECK
    if removed:
        say(f"Removed {len(removed)} finished terminals: " + ", ".join(removed))
    return removed
