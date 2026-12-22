"""Build a bounded, project-specific recovery brief from durable state."""

from .dispatch import Refused
from .directions import applicable
from .reviews import current_assignment


def completion_correction(state, issue, task):
    """The development correction a completion turn's finding owes: the architect settled revision-required with a written
    finding on the head still delivered. A bare row from before findings were required names nothing and owes nothing."""
    history = state.get("stages", {}).get(f"{issue}/completion", [])
    last = state.get("actions", {}).get(history[-1], {}) if history else {}
    head = (state.get("actions", {}).get(task.get("artifact")) or {}).get("head")
    if (task.get("active") or last.get("disposition") != "revision-required" or not last.get("finding")
            or not head or last.get("inputHead") != head):
        return None
    return dict(issue=issue, stage="completion", next="dispatch-verified-correction", receipt=last["id"],
                finding=last["finding"], candidate=head,
                reason="The architect's completion turn found work to change. Dispatch development to correct it: "
                       "the developer receives this finding; conformance, QA and completion judge the corrected head.")


def stop_guidance(state, issue):
    """A compact, executable handoff for this issue. It contains IDs, never review prose."""
    task = state.get("tasks", {}).get(str(issue), {})
    stage = task.get("stage")
    if stage=="recover-development":
        return dict(issue=issue,stage=stage,receipt=task["interruptedWorker"],next="recover-development")
    if stage=="await-split-delivery":
        route=task["splitDelivery"]
        return dict(issue=issue,stage=stage,next="follow-split-delivery",targets=route["targets"],receipt=route["receipt"])
    if stage=="adjudicate-review-scope":
        assignment=task["scopeReview"]
        return dict(issue=issue,stage=stage,receipt=assignment["receipt"],predecessor=assignment["predecessor"],
                    next="resolve-review-scope" if assignment.get("acceptedBy") else "accept-review")
    if stage == "owner-decision":
        info=state.get("planLimitHandoffs",{}).get(str(issue),{})
        if info:
            return dict(issue=issue,stage=stage,next="reconcile-plan-limit" if info["status"]!="complete" else
                        "read-plan-limit-decision",comment=info.get("comment"))
        return {"issue": issue, "stage": stage, "next": "route-owner-decision"}
    stop = task.get("reviewStop")
    if (not stop or stop["stage"] != stage) and stage == "completion":
        return completion_correction(state, issue, task)
    if not stop or stop["stage"] != stage:
        return None
    action = state["actions"][stop["receipt"]]
    if stage == "plan":
        proposed, reviewed = task.get("candidatePlan"), action["plan"]
        correction = "submit-corrected-plan"
    else:
        proposed = state["actions"][task["artifact"]]["head"]
        reviewed = action["inputHead"]
        correction = "dispatch-verified-correction"
    route = task.get("reviewRoute") if task.get("adjudicatedCandidate") == proposed else None
    permit = task.get("reviewPermit") == {"receipt": stop["receipt"], "candidate": proposed}
    case = task.get("disputeCase") or {}
    if permit:
        next_step = "dispatch-approved-candidate"
    elif case.get("state")=="pending" and case.get("receipt")==stop["receipt"]:
        # A finding rejected twice on one head is the Governor's to rule on; the broker falls back by itself.
        next_step = "await-governor-receipt"
    elif not proposed or proposed == reviewed:
        from .answered_correction import WAIT,held_step
        held = held_step(state, task, stop, case) if stage != "plan" else None
        next_step = WAIT if held else correction
    elif route == "return-for-correction":
        next_step = "submit-corrected-plan" if stage == "plan" else "supply-current-head-evidence"
        measurement = task.get("currentMeasurement") or {}
        if stage == "conformance" and measurement.get("head") == proposed and measurement.get("receipt") == stop["receipt"]:
            next_step = "dispatch-verified-correction"
    elif route == "owner":
        next_step = "route-owner-decision"
    else:
        next_step = "await-governor-receipt"
    result = {"issue": issue, "stage": stage, "next": next_step, "receipt": stop["receipt"],
              "finding": stop["finding"], "candidate": proposed}
    if route and task.get("reviewRouteReason"):
        result["reason"] = task["reviewRouteReason"]
    if next_step=="await-governor-receipt" and stage!="plan" and not route:
        from .answered_correction import held_step
        result["reason"] = held_step(state, task, stop, case) or result.get("reason")
    if case.get("receipt")==stop["receipt"] and case.get("state")=="change":
        result["reason"] = ("The developer disputed this finding and the review rejected it again on the same head. "
                            +(case.get("instruction") or "The Governor did not rule.")
                            +" Dispatch development to change the code; the developer receives this ruling.")
    if next_step=="dispatch-approved-candidate" and (task.get("disputedReview") or {}).get("head")==proposed:
        result["reason"] = ("The Governor dismissed the finding; dispatch this review stage on the same head."
                            if task["disputedReview"].get("dismissed") else
                            "The developer answered the finding without a code change. Dispatch this review stage on "
                            "the same head now; do not dispatch development. The reviewer receives the finding and "
                            "the developer's response.")
    return result


def open_action_rows(state):
    """(issue, stage, row) for every action whose latest stage receipt is not settled, in issue then stage order."""
    pending = []
    for stage_key, history in state["stages"].items():
        action = state["actions"][history[-1]]
        if action["status"] == "settled":
            continue
        pending.append(
            (
                action["issue"],
                action["stage"],
                {
                    "issue": action["issue"],
                    "stage": action["stage"],
                    "turn": action["ordinal"],
                    "delivery": action["status"],
                    "receipt": action["id"],
                    **({"unconfirmed":action["unconfirmed"]} if action.get("unconfirmed") and
                       action["status"] in {"reserved","launched"} else {}),
                },
            )
        )
    pending.sort(key=lambda entry: (entry[0] or 0, entry[1]))
    return pending


def waiting_task_pairs(state):
    """(issue, stage) of every unlanded, unfinished task with no dispatch in flight, sorted."""
    return sorted(
        (int(issue), task["stage"])
        for issue, task in state.get("tasks", {}).items()
        if not task["active"] and task["stage"] not in {"complete","done"} and issue not in state.get("landedTasks",{})
    )


def stalled_worker_rows(state, limit):
    """The recorded stalls of the current epoch's stall watch."""
    watch = state.get("stallWatch",{})
    if watch.get("epoch") != state["epoch"]:
        watch = {}
    return watch.get("stalls",[])[:limit]


def assessed_coaching_reports(state, limit):
    return [{"slot":slot,"action":job["action"],"next":"read-coaching-report"}
            for slot,job in sorted(state.get("jobs",{}).items())
            if job.get("job")=="coaching" and job["state"]=="assessed"][:limit]


def open_instruction_conflicts(state, limit):
    return [row for row in state.get("instructionConflicts",{}).values() if not row.get("resolution")][:limit]


def latest_direction_ids(state, limit):
    return [row["id"] for row in applicable(state,None,None)[-limit:]]


def backlog_decision_summary(state, limit):
    from .planning_questions import queued_routes
    routes = queued_routes(state)
    return {"backlog_decision_count":len(routes), "backlog_decisions":routes[:limit]}


def current_review_assignments(state, limit):
    return [row for row in state.get("reviewAssignments",{}).values()
            if current_assignment(state,row["receipt"])][:limit]


def existing_work_rows(state, limit):
    return [dict(issue=int(k),**{name:value for name,value in record.items() if name!="row"})
            for k,record in sorted(state.get("migrationInventory",{}).items())
            if k not in state.get("landedTasks",{})][:limit]


def task_recovery_rows(state, limit):
    return sorted(state.get("taskRecovery",{}).values(),key=lambda row:(row["due"],row["issue"]))[:limit]


def recovery_brief(state, *, attention=(), limit=5):
    from .refill import dependency_waits
    if type(limit) is not int or not 1 <= limit <= 20:
        raise Refused("invalid brief limit")
    pending = open_action_rows(state)
    # Only registered IDs belong here. User or worker prose stays in private evidence.
    notices = sorted(set(attention))
    waiting = waiting_task_pairs(state)
    slots = sorted(slot for slot, job in state.get("jobs", {}).items() if job["state"] != "complete")
    questions = sorted(state.get("questions",{}).items(),key=lambda item:(item[1]["state"]=="answered",item[0]))
    watch = state.get("stallWatch",{})
    if watch.get("epoch") != state["epoch"]:
        watch = {}
    return {
        "project": state["project"],
        "stall_check": {key:value for key,value in watch.items()
                       if key in {"lastRun","dueAt","epoch"}},
        "stalled_workers": stalled_worker_rows(state, limit),
        "coaching_reports": assessed_coaching_reports(state, limit),
        "repair_routes": state.get("repairQueue",{}).get("routes",[])[:limit]
                         if state.get("repairQueue",{}).get("epoch")==state["epoch"] else [],
        "owner": state["owner"],
        "epoch": state["epoch"],
        **({"director_bootstrap":{key:value for key,value in state["directorBootstrap"].items()
                                  if key in {"epoch","cycle","action","wakeAt"}}}
           if state.get("directorBootstrap",{}).get("epoch")==state["epoch"] else {}),
        "project_direction_count":len(applicable(state,None,None)),
        "direction_history_count":len(state.get("directions",{})),
        "instruction_conflicts": open_instruction_conflicts(state, limit),
        **backlog_decision_summary(state, limit),
        "latest_project_directions": latest_direction_ids(state, limit),
        "task_intake_paused":state.get("taskIntakePaused",False),
        "open_count": len(pending),
        "open": [entry[2] for entry in pending[:limit]],
        "waiting_task_count": len(waiting),
        "review_assignments": current_review_assignments(state, limit),
        "pending_worker_refills":[dict(issue=row["issue"],source=key,next=row["next"]) for key,row in
                                  sorted(state.get("workerRefills",{}).items()) if row["next"]=="select-replacement"][:limit],
        "dependency_waits":[dict(issue=row["issue"],source=key,due=dep["due"],owner=dep["owner"],
                                 delivery=dep.get("delivery"),checkAt=dep["checkAt"])
                            for key in sorted(dependency_waits(state)) if (row:=state["workerRefills"][key])
                            and (dep:=row.get("dependencies"))][:limit],
        "incidental_count":sum(item["status"]!="filed" for item in state.get("incidentalFindings",{}).values()),
        "migration_count":len(state.get("migrationInventory",{}).keys()-state.get("landedTasks",{}).keys()),
        "existing_work": existing_work_rows(state, limit),
        "waiting_tasks": [{"issue": i, "stage": s} for i, s in waiting[:limit]],
        "delivery_gate_decisions": [dict(issue=i,**state["tasks"][str(i)]["gateDecision"]) for i,_ in waiting
                                    if state["tasks"][str(i)].get("gateDecision")][:limit],
        "publication_checks": [dict(issue=i,next=(task.get("completionCheck") or {}).get("next",s),
                                    error=task.get("publicationError"),head=(task.get("publication") or {}).get("head"))
                               for i,s in waiting if s in {"publish-task-pr","verify-task-completion"}
                               for task in [state["tasks"][str(i)]]][:limit],
        "review_stops": [{"issue":i, **(stop_guidance(state,i) or {}), **state["tasks"][str(i)]["reviewStop"],
                          "route":state["tasks"][str(i)].get("reviewRoute","adjudication"),
                          "authorized":bool(state["tasks"][str(i)].get("reviewPermit"))} for i,s in waiting
                         if state["tasks"][str(i)].get("reviewStop")][:limit],
        "pending_job_count": len(slots),
        "pending_job_slots": slots[:limit],
        "missing_review_links": list(sorted(state.get("missingReviewLinks",{}).values(),
                                            key=lambda item:item["issue"]))[:limit],
        "delivery_review_limits": [stop for issue,stop in sorted(state.get("deliveryReviewStops",{}).items())
                                   if issue not in state.get("landedTasks",{})][:limit],
        "owner_questions": [dict(id=key,issue=rec["issue"],state=rec["state"],
                                 **({"answer":rec["answer"]} if rec.get("answer") else {}))
                            for key,rec in questions[:limit]],
        "governor_cases": [dict(issue=state["actions"][receipt]["issue"],id=case)
                           for case,receipt in state.get("governorCases",{}).items()
                           if str(state["actions"][receipt]["issue"]) not in state.get("landedTasks",{})
                           and state["stages"][str(state["actions"][receipt]["issue"])+"/governor"][-1]==receipt][:limit],
        "attention_count": len(notices),
        "task_recovery": task_recovery_rows(state, limit),
        "attention_ids": notices[:limit],
    }
