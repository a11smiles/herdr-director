"""Pure dispatch bookkeeping. The trusted caller persists each transition by CAS before delivery."""

import hashlib
import json


def exhausted_stages(state,task,issue,stages):
    remaining=task.get("historyBaseline",{}).get("remaining",{})
    closed=[]
    for stage in stages:
        key=f"{issue}/{stage}"
        used=len(state.get("stages",{}).get(key,[]))+state.get("nativeReviewCharges",{}).get(key,0)
        if used>=remaining.get(stage,5):
            closed.append(stage)
    return closed

STAGES = frozenset(
    (
        "refinement",
        "plan",
        "development",
        "conformance",
        "qa",
        "completion",
        "governor",
        "security",
        "delivery-review",
        "train-provenance",
        "promotion-provenance",
        "principal-review",
        "backlog-filing",
        "question-sweep",
        "requirement-review",
        "prior-work-review",
        "iteration-conflict-review",
    )
)
TERMINAL = frozenset(("approved", "exhausted", "referred-to-owner"))
PROJECT_STAGES = frozenset(("coaching",))


class Refused(ValueError):
    pass


class BudgetExhausted(Refused):
    pass


def new_state(project):
    if not isinstance(project, str) or not project.strip():
        raise Refused("missing project identity")
    return {
        "version": 1,
        "project": project,
        "epoch": 0,
        "owner": None,
        "stages": {},
        "actions": {},
    }


def check_epoch(state, epoch):
    if type(epoch) is not int or epoch < 1 or epoch != state["epoch"] or state.get("retirement"):
        raise Refused("invalid owner epoch")


def worker_task(state, issue, receipt):
    task = state.get("tasks", {}).get(str(issue))
    if task:
        return task
    action = state["actions"].get(receipt, {})
    if (action.get("repairPr") and action["issue"] == issue and action["epoch"] == state["epoch"]
            and action["status"] == "acknowledged" and action.get("criteria")):
        return dict(active=receipt, stage="development", criteria=action["criteria"])
    return {}


def reserve(state, issue, stage, cause, epoch, *, approved_correction=False, new_governor_measurement=False,
            verified_delivery_head=False,iteration_key=None,existing_qa=False,train_repair=False,repair_worker=None,qa_repair=False):
    check_epoch(state, epoch)
    finding=state.get("incidentalFindings",{}).get(cause) if stage=="backlog-filing" and isinstance(cause,str) else None
    backlog=bool(finding and finding["issue"]==issue and finding["status"]=="awaiting-architect")
    if not backlog and stage!="iteration-conflict-review" and str(issue) in state.get("landedTasks",{}):
        raise Refused("task already landed")
    if stage in PROJECT_STAGES:
        raise Refused("coaching requires a scheduled project window")
    if type(issue) is not int or issue < 1 or stage not in STAGES:
        raise Refused("invalid issue or canonical stage")
    if not isinstance(cause, str) or not 0 < len(cause) <= 256:
        raise Refused("invalid operation identity")
    stage_key=f"{issue}/{stage}"
    native=state.get("nativeReviewWorkers",{}).get(stage_key)
    if native and state["actions"][native]["status"]!="settled":
        raise Refused("prior native reviewer needs reconciliation")
    if native:
        from .native_review_permits import stopped_native
        if stopped_native(state,stage_key):
            raise Refused("native review stopped and requires the exact corrected candidate authorization")
    identity_fields=[state["project"],issue,stage,cause]
    if backlog:
        prior = next((key for key in reversed(state["stages"].get(stage_key, []))
                      if state["actions"][key]["cause"] == cause), None)
        if prior:
            previous = state["actions"][prior]
            if previous.get("disposition") != "interrupted":
                return previous
            identity_fields.append(prior)
    if stage=="iteration-conflict-review":
        if not verified_delivery_head or not isinstance(iteration_key,str) or len(iteration_key)!=64 or any(c not in "0123456789abcdef" for c in iteration_key):
            raise Refused("iteration review needs its registered project and iteration identity")
        stage_key=f"iteration/{iteration_key}/{stage}"
        identity_fields.append(iteration_key)
    elif iteration_key is not None:
        raise Refused("iteration identity belongs only to iteration conflict review")
    identity=json.dumps(identity_fields,separators=(",",":"))
    action_id = hashlib.sha256(identity.encode()).hexdigest()
    if action_id in state["actions"]:
        return state["actions"][action_id]
    from .directions import require_released
    require_released(state,issue,stage)
    history = state["stages"].get(stage_key, [])
    if history:
        previous = state["actions"][history[-1]]
        if previous["status"] != "settled":
            raise Refused("prior delivery needs reconciliation")
        if previous["disposition"] == "exhausted":
            raise BudgetExhausted("stage limit reached")
        reopen = (
            approved_correction is True
            and ((stage == "development" and cause.startswith("correction/"))
                 or (stage=="refinement" and cause.startswith(("after/","governor/")))
                 or (stage in {"conformance", "qa", "completion"} and cause.startswith("recheck/")))
            and previous["disposition"] == "approved"
        )
        if (stage == "governor" and new_governor_measurement is True and
                previous["disposition"] in {"approved", "referred-to-owner"}):
            reopen = True
        if backlog and previous["disposition"]=="approved":
            reopen=True
        if existing_qa and stage=="qa" and previous.get("existingPr") and previous["disposition"]=="approved":
            observed=state.get("migrationInventory",{}).get(str(issue),{})
            from .issue_team import adopted_qa_recheck
            recheck=adopted_qa_recheck(state,issue,observed)
            reopen=(observed.get("pr")==previous["existingPr"] and isinstance(existing_qa,str)
                    and (previous.get("inputHead")!=existing_qa or (recheck and observed.get("head")==existing_qa
                         and cause.endswith("/recheck/"+recheck) and previous.get("recheckVerdict")!=recheck)))
        if (train_repair or qa_repair) and stage=="development" and previous.get("repairPr") and previous["disposition"]=="approved":
            observed = state.get("migrationInventory", {}).get(str(issue), {})
            reopen = (previous["repairPr"] == observed.get("pr") and previous.get("head") == observed.get("head")
                      and previous["inputHead"] != observed.get("head"))
        task=state.get("tasks",{}).get(str(issue),{})
        decision=task.get("scopeDecision")
        if (decision and decision in task.get("scopeDecisions",{}) and cause=="successor/"+decision
                and stage in {"refinement","plan","development","conformance","qa","completion"}
                and previous["disposition"]=="approved"):
            reopen=True
        if stage in {"security","delivery-review","train-provenance","promotion-provenance","principal-review","question-sweep","requirement-review","prior-work-review","iteration-conflict-review"} and verified_delivery_head and previous["disposition"] == "approved":
            reopen = True
        if previous["disposition"] in TERMINAL and not reopen:
            raise Refused("stage is closed")
    project_scope=stage=="iteration-conflict-review"
    task = {} if backlog or project_scope else state.get("tasks", {}).get(str(issue), {})
    migrated=state.get("migrationInventory",{}).get(str(issue))
    if not backlog and not project_scope and not task and migrated:
        task=migrated.get("registration",{})
        repair_choice = stage == "governor" and repair_worker and worker_task(state, issue, repair_worker).get("active") == repair_worker
        standalone = (existing_qa and stage=="qa") or ((train_repair or qa_repair) and stage=="development") or repair_choice
        if not standalone and (stage!="delivery-review" or "historyBaseline" not in task):
            raise Refused("existing PR requires its original delivery history")
    if task.get("scope_evidence") and "historyBaseline" not in task:
        raise BudgetExhausted("historical stage evidence required")
    available = task["historyBaseline"]["remaining"].get(stage,0) if "historyBaseline" in task else 5
    if (train_repair or repair_worker) and "historyBaseline" not in task:
        available = 1
    if type(available)==int:
        available-=state.get("nativeReviewCharges",{}).get(stage_key,0)
    if type(available)!=int or not 0<=available<=5 or len(history)>=available:
        raise BudgetExhausted("stage limit reached")
    action = {
        "id": action_id,
        "epoch": epoch,
        "issue": issue,
        "stage": stage,
        "cause": cause,
        "ordinal": 5 - available + len(history) + 1,
        "status": "reserved",
    }
    state["actions"][action_id] = action
    state["stages"].setdefault(stage_key, []).append(action_id)
    return action


def record_launch(state, action_id, epoch, terminal):
    """The terminal exists. Only an independent worker response may acknowledge the task."""
    check_epoch(state, epoch)
    rec = state["actions"][action_id]
    if rec["epoch"] != epoch or not isinstance(terminal, str) or not terminal.strip():
        raise Refused("invalid launch receipt")
    if rec["status"] != "reserved":
        if rec.get("terminal") == terminal:
            return
        raise Refused("conflicting launch receipt")
    rec.update(status="launched", terminal=terminal)


def acknowledge(state, action_id, epoch, terminal):
    check_epoch(state, epoch)
    rec = state["actions"][action_id]
    if rec["epoch"] != epoch or not isinstance(terminal, str) or not terminal.strip():
        raise Refused("invalid acknowledgment")
    if rec["status"] == "launched" and rec["terminal"] != terminal:
        raise Refused("worker terminal differs from launch receipt")
    if rec["status"] not in {"reserved", "launched"}:
        if rec.get("terminal") == terminal:
            return
        raise Refused("conflicting delivery receipt")
    rec.update(status="acknowledged", terminal=terminal)


def settle(state, action_id, epoch, disposition):
    check_epoch(state, epoch)
    rec = state["actions"][action_id]
    if disposition not in TERMINAL | {"revision-required"}:
        raise Refused("invalid disposition")
    if disposition == "revision-required" and rec["ordinal"] == 5:
        disposition = "exhausted"
    if rec["status"] == "settled" and rec["disposition"] == disposition:
        return
    if rec["status"] != "acknowledged":
        raise Refused("missing acknowledgment or conflicting outcome")
    rec.update(status="settled", disposition=disposition)
