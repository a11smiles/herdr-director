"""A seat kept for the blocker of a held Task is taken by that blocker in the same pass, or lent.

first_action calls `finish_kept` before it looks at selection. The blocker is registered, holds a team stage and its
reserved lead never left (transport "not-sent"): the send is finished through the existing recover path
(DirectorChannel.recover_delivery) when the blocker already holds the seat by that reservation or a seat is free. A
send that is in flight (send-claimed) is left alone. A launch that is refused or does not go out is recorded as the
base's admission hold (task_recovery.record_admission_hold), and selection lends its kept slot through the base loan
(scope_intake.select_next) so the queue head is admitted; later passes write nothing while the hold stands."""
import subprocess

from .broker import CapacityFull
from .dispatch import Refused
from .journal import Conflict

TEAM_STAGES = ("development", "conformance", "qa", "completion")
FAILED = (Refused, RuntimeError, OSError, ValueError, KeyError, TypeError, Conflict, subprocess.SubprocessError)


def lead_of(state, key):
    return state.get("actions", {}).get(state.get("issueTeams", {}).get(key)) or {}


def unsent_lead(state, key):
    """The reserved team turn of this Task whose send never left, or None. A send in flight is no such turn."""
    lead = lead_of(state, key)
    if (lead.get("status") == "reserved" and lead.get("epoch") == state.get("epoch") and not lead.get("terminal")
            and lead.get("transport") == "not-sent"):
        return lead


def held_reason(state, key):
    return (state.get("taskRecovery", {}).get(key) or {}).get("admissionHold")


def finish_kept(channel):
    """One pass over the seats kept for blockers. Never raises: what base finish_unsent tolerates, it tolerates."""
    from .director import kept_slots, occupied_issues
    try:
        _, state = channel.store.read()
        if not channel.enabled() or state.get("retirement") or not channel.broker.capacity:
            return []
        cap, live = channel.broker.capacity()
        launched = []
        for held, numbers in sorted(kept_slots(state, set(), lent=False).items()):
            for number in numbers:
                key = str(number)
                task = state.get("tasks", {}).get(key) or {}
                row = unsent_lead(state, key)
                if not row or task.get("stage") not in TEAM_STAGES or held_reason(state, key):
                    continue
                occupied = occupied_issues(state, live)
                if number not in occupied and len(occupied) >= cap:
                    continue
                reason = None
                try:
                    channel.recover_delivery(row)
                except CapacityFull:
                    break
                except FAILED as error:
                    reason = " ".join(str(error).split())[:120] or "refused"
                _, state = channel.store.read()
                if not unsent_lead(state, key):
                    launched.append(number)
                else:
                    hold(channel, state, number, reason or "its lead did not go out")
                break
        return launched
    except FAILED:
        return []


def hold(channel, state, number, reason):
    """Record the refusal as the base's admission hold: later passes ask nothing until the assignment changes, and
    selection lends the kept slot through the base loan (scope_intake.select_next) while the hold stands."""
    from .task_recovery import record_admission_hold
    key = str(number)
    row = state.get("taskRecovery", {}).get(key)
    if row:
        record_admission_hold(channel, state["owner"], state["epoch"], key, row, reason)
