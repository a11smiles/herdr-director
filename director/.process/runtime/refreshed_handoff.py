"""A gate correction turn that was given the head of the process's own base refresh needs nothing more from its developer.

base_refresh.apply gives a development turn the process's merge of main into the Task's head (the Task's `baseRefreshed`
merge) as its source, so the turn's input head is that merge and no longer the head the delivery gate measured its finding
on (`gateCorrection.head`). A developer with nothing to change then hands the merge back unchanged, and the broker refused
it for lack of a new commit, three times, though the merge is that new commit. It is accepted as the correction: the head
is reviewed again and published, and the gate is measured again on it. A review comment or a finding is never closed
by this: the new head is measured, and what is still open on it goes back as a correction in its own right."""
REFUSED="delivery gate correction"   # what the broker says of every unchanged head it refuses for a gate correction


def refreshed(state,action):
    """Whether this gate correction turn's input head is the merge the process made of main into the head its finding was measured on."""
    task=state.get("tasks",{}).get(str(action.get("issue"))) or {}
    gate=task.get("gateCorrection") or {}
    merge=(task.get("baseRefreshed") or {}).get("merge")
    return bool(action.get("gateEvidence") and gate.get("digest")==action["gateEvidence"] and gate.get("head")
                and merge and merge==action.get("inputHead") and gate["head"]!=merge
                and (task.get("baseRefreshed") or {}).get("head")==gate["head"])


def lift(state,issue,record,now):
    """Lift the park of a Task whose development handoff was refused three times for no new commit, when the head it
    handed back is the process's own refresh of the base: the Task goes on at development, where that head is accepted.
    Returns what was done, or None."""
    own=record.get("ownerDecision") or {}
    said=str(own.get("stopped") or own.get("reason") or "")
    gate=record.get("gateCorrection") or {}
    base=record.get("baseRefreshed") or {}
    if (record.get("stage")!="owner-decision" or not own.get("defect") or REFUSED not in said or not gate.get("digest")
            or record.get("active") or not base.get("merge") or base.get("head")!=gate.get("head") or base["merge"]==gate.get("head")):
        return None
    from .owner_stop import resume
    asked=state.get("questions",{}).get(own.get("question"))
    if asked and asked.get("state") in ("open","pending"):
        asked["withdrawn"]=True
    resume(state,issue,record,grant=0)
    record.pop("slotResumed",None)
    return ("the refused handoff was of the head the process's own base refresh made, which is the new commit its gate "
            "correction asks for: the Task goes on at development, and that head is accepted when handed back")
