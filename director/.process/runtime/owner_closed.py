"""A Task its owner closed on the tracker is finished in the process: nothing of it is left running, held or asked."""
import subprocess
import sys
import time

from .dispatch import Refused
from .journal import Conflict

# One batched read of the issues' states serves a pass; it is repeated no oftener than this.
EVERY = 300
BATCH = 40
LAST = {}


def unfinished(state):
    """The Tasks the broker still tracks as unfinished: not done, not delivered, not landed by the process."""
    return sorted(int(key) for key, task in state.get("tasks", {}).items()
                  if key not in state.get("landedTasks", {}) and task.get("stage") not in ("complete", "done"))


def read_closed(state, issues):
    """The issues among `issues` that are closed on the tracker, read in batches of one request each."""
    from .tracker import query
    owner, _, name = str(state["project"]).partition("/")
    closed = []
    for at in range(0, len(issues), BATCH):
        chunk = issues[at:at + BATCH]
        fields = " ".join(f"i{n}: issue(number:{n}){{ state }}" for n in chunk)
        found = query(["api", "graphql", "-f", f"query=query($o:String!,$r:String!){{ repository(owner:$o,name:$r){{ {fields} }} }}",
                       "-f", f"o={owner}", "-f", f"r={name}"])["data"]["repository"]
        closed += [n for n in chunk if (found.get(f"i{n}") or {}).get("state") == "CLOSED"]
    return closed


def finish(state, issue, now):
    """Let go of everything this Task holds and record the owner's closing. Returns (leads to close, open PR or None)."""
    from .admission import claimed_files, release_claims
    from .dispatch_wait import seated_lead, stand_down
    from .seat_yield import end_turns
    task = state["tasks"][str(issue)]
    pr = (task.get("publication") or {}).get("pr") if isinstance(task.get("publication"), dict) else None
    lead = seated_lead(state, issue)
    if lead:
        task.setdefault("dispatchWait", dict(reason="closed by its owner"))
        stand_down(state, lead, now)
    for row in state["actions"].values():
        if row.get("issue") == issue and row.get("status") in ("reserved", "launched", "acknowledged") and row.get("id") != (lead or {}).get("id"):
            row.update(status="settled", disposition="interrupted", settledAt=now)
    for name in ("dispatchWait", "ownerDecision", "slotWait", "slotResumed", "slotYielded", "active"):
        task.pop(name, None)
    task.update(stage="done", active=None)
    state.setdefault("landedTasks", {})[str(issue)] = dict(record=dict(closedByOwner=now), status="closed-by-owner")
    files = claimed_files(task)
    if files:
        try:
            release_claims(task, files, "abandoned", f"closed-by-owner/{issue}")
        except Refused:
            pass
    return (dict(lead) if lead else None), pr


def sweep(channel, *, clock=time.time, out=None, close=None, closed=None):
    """Finish every unfinished Task whose issue the owner closed. The tracker is read once for all of them, and not
    again within EVERY seconds."""
    if not channel.enabled():
        return []
    now = int(clock())
    tip, state = channel.store.read()
    key = state.get("project")
    if now - LAST.get(key, 0) < EVERY:
        return []
    issues = unfinished(state)
    if not issues:
        return []
    LAST[key] = now
    try:
        ended = (closed or read_closed)(state, issues)
    except (Refused, KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
        return []
    if not ended:
        return []
    say = out or (lambda text: print(text, file=sys.stderr, flush=True))
    results = {issue: finish(state, issue, now) for issue in ended}
    try:
        channel.store.append(tip, state)
    except Conflict:
        LAST.pop(key, None)
        return []
    for issue, (_, pr) in results.items():
        say(f"Task #{issue} was finished by its owner (its issue is closed): its lead, workers, seat, claimed files, hold and "
            f"Alert are let go" + (f"; its pull request #{pr} is left open for the host" if pr else ""))
    for lead, _ in results.values():
        if lead:
            try:
                if close is None:
                    from .owner_stop import close_lead as close
                close(channel.cfg, state, lead)
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                pass
    return [(issue, "finished") for issue in ended]
