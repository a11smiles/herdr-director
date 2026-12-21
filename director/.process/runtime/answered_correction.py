"""A correction its developer already answered on the unchanged head is no step a lead can dispatch.

The step "dispatch-verified-correction" asks for a development turn. When the turn that answered the rejection settled
approved on the very head it was given, the correction is recorded as answered (correctionReceipts) and the dispatch of
it is answered with that settled turn: no worker is sent. The review stage refuses the same head as already judged.
A lead told the correction then holds a step nothing in the process can perform, and was judged idle for it.

What the process does instead (text_correction): a rejection whose finding, or the Governor's ruling on it, names issue texts as
what is wrong has the business analyst correct those texts; the head is then judged again, because the review receipt
carries the digest of the texts it judged. `lift` returns a Task parked as a defect on such a rejection to its review once the
corrected texts are recorded, at most once for each rejection. Any other answered rejection is handed to the Governor in the
same pass (`text_correction.escalate`). `held_step` says so: the lead is never told a dispatch it would be refused."""

WAIT=("await-governor-receipt")


def answered(state, task, stop):
    """Whether the development turn that answered the rejection of `stop` delivered the head unchanged."""
    if not stop or stop.get("stage") not in ("conformance", "qa") or not task.get("artifact"):
        return False
    answer = state["actions"].get((task.get("correctionReceipts") or {}).get(stop["receipt"]))
    return bool(answer and answer["id"] == task["artifact"] and answer.get("status") == "settled"
                and answer.get("disposition") == "approved" and answer.get("head")
                and answer.get("head") == answer.get("inputHead"))


def held_step(state, task, stop, case):
    """The reason this rejection's correction is no dispatch, or None while a development turn can still be sent or the
    corrected texts are judged. Either way nothing is owed by the lead: the process has the issue texts corrected (text
    findings) or hands the loop to the Governor in the same pass (`text_correction.escalate`)."""
    if (not answered(state, task, stop) or (case or {}).get("state") == "change"
            or stop["receipt"] in (task.get("ownerReopened") or ())):
        return None
    row = task.get("textCorrection") or {}
    if row.get("receipt") == stop["receipt"] and row.get("status") == "settled":
        return None
    said = ("development already answered this finding on this very head, so a development dispatch is answered with that "
            "settled turn and sends no worker, and the review refuses the head as already judged. Nothing is owed by you: ")
    if row.get("receipt") == stop["receipt"] and row.get("status") in ("turn", "question"):
        return said + ("the finding is about tracker issue texts, which the process has the business analyst correct; the "
                       "review judges the head again once they are corrected and read back" if row["status"] == "turn" else
                       "the finding is about the texts of issues a team already started, which only the owner's answer to the "
                       "product Question the process filed may change")
    return said + "the process hands this loop to the Governor in this pass and sends no development dispatch"


def lift(state, issue, record, now):
    """Return a Task parked as a defect on such a step to the review that rejected its head, once for each rejection.
    No Governor turn and no owner is involved. Returns what was done, or None."""
    own = record.get("ownerDecision") or {}
    stop = record.get("reviewStop") or {}
    if (record.get("stage") != "owner-decision" or not own.get("defect") or own.get("productQuestion") or own.get("ownerChoice")
            or own.get("resume") != stop.get("stage") or record.get("answeredLift") == stop.get("receipt")
            or not answered(state, record, stop)
            or (record.get("textCorrection") or {}).get("receipt") != stop.get("receipt")
            or record["textCorrection"].get("status") != "settled"):
        return None
    from .owner_stop import resume
    from .workflow import permit_dispute
    head = state["actions"][record["artifact"]]["head"]
    asked = state.get("questions", {}).get(own.get("question"))
    if asked and asked.get("state") in ("open", "pending"):
        asked["withdrawn"] = True
    resume(state, issue, record, grant=0)
    record["answeredLift"] = stop["receipt"]
    record["ownerReopened"] = [*record.get("ownerReopened", []), stop["receipt"]]
    permit_dispute(record, head)
    record.pop("slotResumed", None)
    record.update(slotWait=now)
    return (f"the business analyst corrected the issue texts the {stop['stage']} finding on {head[:12]} names: the "
            f"{stop['stage']} review judges that head once more with them, no Governor turn is spent and nobody is asked")
