"""Apply authenticated, project-bound governance events against the conditional journal."""

import hashlib
import copy
import json
import re
import time
from .dispatch import Refused, acknowledge, check_epoch, forced, review_receipts, settle, turns_used
from .effects import deliver
from .journal import Conflict
from .director import archive_stopped_jobs, occupied_issues, claim, finished_local_director, needs_local_worker_recovery, retire
from .context import recovery_brief
from .herdr import address
from .workflow import authorize_correction, authorize_stage, authorize_draft, begin_task, finish_stage, reviewed_head, settle_answered_gate
from .reviews import Correction, record_stop, spend_review_permission, register_remeasurement
from .migration import history_baseline
from .admission import LaunchHeld,resource_scope, release_claims
from .task_source import validate_source
from .authority import canonical
from .plans import extract_scope,review_contract
from .probe_evidence import probe_contracts,proof_assignment
from .seat_yield import fault


class CapacityFull(Refused):
    """The measured machine has no free session slot."""


def require_capacity(state, capacity, issue=None, *, behalf=None):
    if capacity is not None:
        cap, observed = capacity()
        occupied=occupied_issues(state,observed)
        from .director import require_slot
        require_slot(state,occupied,cap,issue,behalf=behalf)


def require_project_resources(state, issue, stage, measure, capacity):
    task = state["tasks"][str(issue)]
    prior=task.get("launchAdmission",{})
    legacy_claim=prior.get("policy")=="launch-rules" and "writeFiles" not in prior
    if measure and ("launchAdmission" not in task or (stage == "development" and (task.get("recheckClaims") or legacy_claim))):
        task["launchAdmission"] = measure(state,issue)
        task.pop("recheckClaims",None)
        require_capacity(state,capacity,issue)
    elif stage == "development" and task.get("launchAdmission"):
        # Its claim was released while it was complete, parked or held: it holds again only if nobody took the files.
        from .admission import claim_conflict
        claim_conflict(state,issue)


def group_admission_inputs(state, issue, grant):
    """Exclude only disjoint sibling architect receipts from this request's input snapshot."""
    task = state["tasks"][str(issue)]
    group = task["startGroup"]
    from .admission import claimed_files
    files = set(grant.get("writeFiles", [])) | set(grant.get("hotFiles", []))
    tasks = dict(state["tasks"])
    siblings = set()
    for number, sibling in tasks.items():
        if number == str(issue) or sibling.get("startGroup") != group or sibling.get("slotEpoch") != state["epoch"]:
            continue
        claim = sibling.get("launchAdmission", {})
        if claim and ("writeFiles" not in claim or files.intersection(claimed_files(sibling))):
            continue
        siblings.add(int(number))
        tasks[number] = {k:v for k,v in sibling.items() if k not in {"launchAdmission", "active"}}
    receipts = {key for key,row in state["actions"].items()
                if row.get("issue") in siblings and row.get("stage") == "refinement"}
    architect_stages = {f"{n}/refinement" for n in siblings}
    inputs = dict(state, tasks=tasks,
                  actions={k:v for k,v in state["actions"].items() if k not in receipts},
                  workerLaunchParents={k:v for k,v in state.get("workerLaunchParents",{}).items() if k not in receipts},
                  requests={k:v for k,v in state.get("requests", {}).items() if v not in receipts},
                  stages={k:v for k,v in state["stages"].items() if k not in architect_stages})
    # Recovery deadlines are updated independently of task scope, ownership and grants.
    inputs.pop("taskRecovery", None)
    inputs.pop("directorBootstrap",None)
    return inputs


def unverified_checks(task,head):
    """The checks a developer could not show for this delivered head."""
    return [dict(row) for row in task.get("unverifiedChecks",[]) if row.get("head")==head]


def plan_reviewed(state,issue,plan):
    """Whether this plan has a review receipt. A turn that ended without a verdict reviewed nothing: it never
    blocks the review of its plan."""
    return any(row.get("plan")==plan for _,row in review_receipts(state,issue,"plan"))


def admitted_stage(state, issue, stage, cause, epoch, capacity=None, require_plan=False, project_admission=None, targets=None,
                   check_iteration=None,check_interrupted=None,premise_config=None):
    check_epoch(state, epoch)
    forced("dispatch",issue=issue,stage=stage)
    if not isinstance(cause, str) or not 0 < len(cause) <= 256:
        raise Refused("invalid request identity")
    key = hashlib.sha256(json.dumps([issue, stage, cause]).encode()).hexdigest()
    requests = state.setdefault("requests", {})
    if key in requests:
        return state["actions"][requests[key]]
    if state.get("tasks", {}).get(str(issue), {}).get("active"):
        raise Refused("a different dispatch is already in flight")
    from .tracker_mirror import hold
    waiting=hold(state,issue,state.get("tasks",{}).get(str(issue),{}),stage)
    if waiting:
        # Named first: every later refusal of this dispatch is about a head whose criterion the process has yet to write.
        raise LaunchHeld(waiting)
    require_capacity(state,capacity,issue)
    if check_iteration:
        check_iteration(issue)
    task = state.get("tasks", {}).get(str(issue), {})
    plan = task.get("candidatePlan" if stage == "plan" else "approvedPlan")
    if require_plan and not plan and stage!="refinement":
        raise Refused("review requires a submitted plan and development requires its approval")
    if require_plan and stage == "plan":
        from .operational import resubmitted
        if plan_reviewed(state,issue,plan) and resubmitted(task,plan) is None:
            raise Refused("this plan already has a review receipt")
    if require_plan:
        closed=reviewed_head(state,issue,stage,task)
        if closed:
            raise Refused(closed)
    review_stop=task.get("reviewStop")
    permit=task.get("reviewPermit")
    forward=bool(review_stop and permit and task.get("forwardPermit") and task["forwardPermit"]==review_stop.get("receipt"))
    if review_stop:
        spend_review_permission(state, issue, stage)
        task.pop("forwardPermit",None)
    interrupted=None
    if stage=="development" and task.get("stage")=="recover-development":
        previous=task["interruptedWorker"]
        last=state["actions"][previous]
        if (not state.get("workerRefills",{}).get(previous,{}).get("finished") or last["disposition"]!="interrupted"
                or last.get("plan")!=plan or not last.get("interruptedEvidence")):
            raise LaunchHeld("interrupted developer work needs its original source evidence and approved plan")
        interrupted=dict(receipt=previous,digest=last["interruptedEvidence"])
        task.update(stage="development",recheckClaims=True)
    if project_admission:
        require_project_resources(state,issue,stage,project_admission,capacity)
    from .case_evidence import require_decision
    decision_evidence=require_decision(premise_config,state,issue,"dispatch")
    from .issue_text import STAGES as ISSUE_STAGES,require_readable
    if premise_config and stage in ISSUE_STAGES:
        require_readable(premise_config["project"],issue,task.get("criteria") or [])
    if interrupted and check_interrupted:
        check_interrupted(state,issue,interrupted,plan)
    if stage=="development" and task.get("resourceAssessment") and task["resourceAssessment"]!=plan:
        raise LaunchHeld("approved plan lacks the architect's measured development resources")
    if (stage=="development" and (task.get("launchAdmission") or {}).get("requiresStart")
            and (task.get("started") or {}).get("plan")!=task.get("approvedPlan")):
        raise LaunchHeld("awaiting the project's task-start gate for the approved plan")
    action = authorize_draft(state,issue,epoch) if stage=="refinement" else authorize_stage(state, issue, stage, epoch)
    if decision_evidence:
        action["dispatchEvidence"]=decision_evidence
    if interrupted:
        action["interruptedWork"]=interrupted
    if review_stop and review_stop["stage"]==stage:
        action["reviewAuthorization"]={"stop":review_stop,"permit":permit}
        if forward:
            # The process granted this permit by its own forward default; no owner or Governor chose it.
            action["reviewAuthorization"]["forward"]=True
    if stage=="plan":
        from .operational import ROUTE_RULE,declared
        if declared(state.get("tasks",{}).get(str(issue)) or {},plan) is not None:
            # Its brief states what a no-change plan is judged on (operational.REVIEW_NOTE).
            action["routeRule"]=ROUTE_RULE
        from .reviews import open_rejections
        # Only the findings no approval has answered are owed: the same list the reviewer's grant carries.
        reviews=open_rejections(state,issue,"plan",current=action["id"])
        if review_stop and review_stop.get("references") and review_stop["stage"]=="plan":
            action["inheritedPlanReferences"]=review_stop["references"]
        if reviews or action.get("inheritedPlanReferences"):
            action["priorPlanReviews"]=reviews
    if targets and stage in targets:
        action["assignedAgent"]={field:targets[stage][field] for field in ("harness","model") if field in targets[stage]}
    if plan:
        action["plan"] = plan
    if task.get("artifact"):
        artifact=state["actions"][task["artifact"]]
        action["inputHead"] = artifact["head"]
        from .base_merge import turn_start
        # A turn that resolves the merge of the moved default branch starts on that merge and must add a commit.
        action["inputHead"] = turn_start(task,action,artifact["head"])
        if stage in {"conformance","qa"} and artifact.get("proofAssignment") and artifact.get("assessment"):
            action["proofEvidence"]=artifact["assessment"]
        if stage in {"development","conformance","qa"} and task.get("unverifiedChecks"):
            # A check the worker image cannot run stays named on every later turn and head of the Task.
            action["unverifiedChecks"]=[dict(row) for row in task["unverifiedChecks"]]
        disputed=task.get("disputedReview") or {}
        if disputed.get("stage")==stage and disputed.get("head")==artifact["head"]:
            # This turn judges the disputed finding on the unchanged head, with the developer's response attached.
            action["dispute"]=task.pop("disputedReview")
            if action["dispute"].get("dismissed"):
                task.pop("disputeCase",None)
    if stage=="development" and task.get("carriedWork"):
        from .scope_amendment import carried_work
        # Commits a turn ended for a plan scope decision had made on this start go to the developer of this turn.
        kept=carried_work(task,action.get("inputHead"))
        if kept:
            action["carriedWork"]=kept
    requests[key] = action["id"]
    # The dispatch is admitted: whatever held it before holds it no longer.
    task.pop("dispatchWait",None)
    return action


class SettlementShape:
    """The fields a signed request may carry, and the kind of settlement its operation, stage and target imply."""

    def __init__(self, request, state, verify_coaching):
        operation, stage, target = request.get("operation"), request.get("stage"), request.get("target")
        self.fields = {"schema","operation","project","issue","stage","cause","epoch","expires","target"}
        self.dev_result = operation == "settle" and stage == "development" and target == "approved"
        if self.dev_result:
            self.fields.add("head")
            if "assessment" in request:
                self.fields.add("assessment")
            if "attribution" in request:
                self.fields.add("attribution")
        self.existing_qa = stage=="qa" and isinstance(request.get("cause"),str) and (state or {}).get("actions",{}).get(request["cause"],{}).get("existingPr")
        self.assessing = operation == "settle" and (self.existing_qa or stage in {"security","delivery-review","train-provenance","promotion-provenance","principal-review","backlog-filing","question-sweep","coaching","coaching-qa","coaching-metadata","validator-metadata","native-review","requirement-review","requirement-acceptance","prior-work-review","iteration-conflict-review"})
        self.handoff = operation=="settle" and stage in {"refinement","qa","completion"} and target=="approved"
        self.plan_approval = operation=="settle" and stage=="plan" and target=="approved"
        # A conformance approval carries the reviewer's risk verdict; one assigned before that verdict existed has none.
        self.risk_verdict = operation=="settle" and stage=="conformance" and target=="approved"
        if self.risk_verdict and "assessment" in request:
            self.fields.add("assessment")
        if self.assessing or self.handoff:
            self.fields.add("assessment")
        if self.plan_approval and "assessment" in request:
            self.fields.add("assessment")
        self.reviewing = (operation == "settle" and target == "revision-required"
                          and stage in {"plan","conformance","qa"})
        if self.reviewing and "finding" in request:
            self.fields.add("finding")
        if operation in {"ack","settle"} and "coaching" in request and verify_coaching:
            self.fields.add("coaching")
        self.revised_approval = self.assigned_proof = False

    def bind(self, action):
        """Note whether the action being settled calls for a revised-plan resolution or an assigned proof."""
        self.revised_approval = self.plan_approval and "priorPlanReviews" in action
        self.assigned_proof = self.dev_result and bool(action.get("proofAssignment"))

    @property
    def assessment_required(self):
        return bool(self.assessing or self.handoff or self.revised_approval or self.assigned_proof)


GATE_KEPT=300


def kept_gate(kept,name,gate,clock,*,fresh):
    """One of the dispatch's outside gates (the iteration and Requirement check, the resource measurement) with
    its last answer per Task kept for five minutes.

    The dispatch itself always asks again (fresh) and leaves its answer. The check that decides what a lead is told
    reuses an answer younger than five minutes, so a seated lead costs one measurement, not one a minute."""
    if gate is None:
        return None
    def ask(*args):
        key=(name,args[-1])
        found=kept.get(key)
        if fresh or not found or clock()>=found[0]:
            try:
                found=(clock()+GATE_KEPT,None,gate(*args))
            except Refused as error:
                # A hold the process lifts by reading again (evidence the tracker could not give) is never kept.
                found=(clock()+(0 if getattr(error,"reread",False) else GATE_KEPT),error,None)
            kept[key]=found
        if found[1] is not None:
            raise found[1].with_traceback(None)
        return copy.deepcopy(found[2])
    return ask



def record_successor(state,request,*,machine,read_plan_text,check_registration):
    """Record a plan scope decision in `state`: the Task returns to its plan with the decided criteria and
    resources. Returns the reply and whether the state changed; the caller writes the journal."""
    if not state or (state.get("owner") or {}).get("machine")!=machine:
        raise Refused("plan scope change requires the owning broker")
    check_epoch(state,request["epoch"])
    issue=request["issue"]
    task=state.get("tasks",{}).get(str(issue),{})
    resources=resource_scope(request["resources"])
    decision={key:request[key] for key in ("approved","criteria","source","reason")}
    decision["resources"]=resources
    identity=hashlib.sha256(canonical(decision)).hexdigest()
    if identity in task.get("scopeDecisions",{}):
        return dict(issue=issue,decision=identity),False
    if (not request["approved"] or task.get("approvedPlan")!=request["approved"] or task.get("active")
            or task.get("stage") not in {"development","conformance","qa","completion"} or str(issue) in state.get("landedTasks",{})):
        raise Refused("scope decision must identify the current inactive approved plan")
    if not resources["files"] or (task["criteria"]==request["criteria"] and
            extract_scope(read_plan_text(request["approved"]),task["criteria"])==resources["files"]):
        raise Refused("evidence clarification or in-scope correction retains the approved plan")
    if check_registration:
        check_registration(issue,task.get("publication") or {},request["criteria"])
    task.setdefault("scopeDecisions",{})[identity]=decision
    task.update(scopeDecision=identity,stage="plan",criteria=list(request["criteria"]),candidatePlan=None,
                resources=resources,recheckClaims=True,correction=None)
    from .admission import trim_claims
    trim_claims(task)
    del task["approvedPlan"]
    for key in ("started","reviewPermit","reviewStop","adjudicatedCandidate","reviewRoute"):
        task.pop(key,None)
    if "probeContracts" in task:
        task["probeContracts"]=[p for p in task["probeContracts"] if p["criterion"] in request["criteria"]]
    return dict(issue=issue,decision=identity),True


from .refreshed_handoff import refreshed


class Broker:
    def __init__(self, project, store, trust, executor, clock=time.time, *, machine=None, capacity=None,
                 verify_head=None, archive_plan=None, verify_finding=None, load_finding=None,
                 archive_measurement=None, load_measurement=None, project_admission=None,verify_assessment=None,
                 archive_handoff=None,restore_handoff=None,check_registration=None,targets=None,check_iteration=None,
                 check_interrupted=None,review_deadline=1800,read_plan_text=None,premise_config=None,verify_coaching=None):
        self.premise_config=premise_config
        self.gates={}
        self.read_plan_text=read_plan_text
        self.review_deadline=review_deadline
        self.check_interrupted=check_interrupted
        self.check_iteration=check_iteration
        self.targets=targets
        self.project = project
        self.store = store
        self.trust = trust
        self.executor = executor
        self.clock = clock
        self.machine = machine
        self.capacity = capacity
        self.project_admission = project_admission
        self.verify_head = verify_head
        self.archive_plan = archive_plan
        self.verify_finding = verify_finding
        self.verify_assessment = verify_assessment
        self.verify_coaching = verify_coaching
        self.load_finding = load_finding
        self.archive_measurement = archive_measurement
        self.load_measurement = load_measurement
        self.archive_handoff = archive_handoff
        self.restore_handoff = restore_handoff
        self.check_registration = check_registration

    OPERATIONS = {"issue-review-permit":"_issue_permit","release-claims":"_release_claims","remeasure-finding":"_remeasure_finding",
                  "submit-plan":"_submit_plan","authorize-successor":"_authorize_successor",
                  "resolve-plan-history":"_resolve_plan_history","correct-finding":"_correct_finding","resume":"_resume",
                  "register-task":"_register_task","start":"_authorized_ownership","retire":"_authorized_ownership"}

    def apply(self, request, signature):
        from .contracts import event_principal
        principal = event_principal(request)
        self.trust.verify(request, signature, principal)
        return self.admit(request)

    def admit(self, request):
        """Route a verified request to its operation, or admit it as a dispatch, acknowledgment or settlement."""
        handler = self.OPERATIONS.get(request.get("operation"))
        if handler:
            return getattr(self, handler)(request)
        tip, state = self.store.read()
        shape = SettlementShape(request, state, self.verify_coaching)
        self._check_admissible(request, tip, state, shape)
        op = request["operation"]
        if op == "dispatch":
            return self._dispatch(request)
        if op in {"settle", "ack"}:
            return self._settle(request, tip, state, shape)
        raise Refused("unknown operation")

    def _issue_permit(self, request):
        from .native_review_permits import issue_permit
        return issue_permit(self.store,self.machine,self.project,request,self.clock)

    def _remeasure_finding(self, request):
        fields = {"schema","operation","project","issue","epoch","expires","receipt","head","criterion","check","observed"}
        if (set(request) != fields or type(request["schema"]) is not int or request["schema"] != 1
                or request["project"] != self.project or type(request["expires"]) is not int
                or request["expires"] <= self.clock() or type(request["issue"]) is not int
                or not self.archive_measurement or not self.load_finding):
            raise Refused("invalid signed remeasurement")
        return register_remeasurement(self.store,self.machine,request,self.load_finding,self.archive_measurement)

    def _resume(self, request):
        if (set(request) != {"operation", "schema", "project", "epoch", "machine", "terminal"}
                or type(request["schema"]) is not int or request["schema"] != 1
                or request["project"] != self.project or request["machine"] != self.machine):
            raise Refused("invalid Director recovery authorization")
        tip, state = self.store.read()
        owner = {"machine": self.machine, "terminal": address(request["terminal"])}
        if not state or state["project"] != self.project or state["owner"] != owner:
            raise Refused("Director recovery requires current ownership")
        check_epoch(state, request["epoch"])
        return {"revision": tip, "brief": recovery_brief(state)}

    def _authorized_ownership(self, request):
        if self.machine is not None and request.get("machine") != self.machine:
            raise Refused("Director ownership operation belongs to another machine")
        return self._ownership(request)

    def _check_admissible(self, request, tip, state, shape):
        """Refuse a request of the wrong shape, expired, or aimed at a project this broker does not own."""
        if (
            set(request) != shape.fields
            or request["schema"] != 1
            or request["project"] != self.project
        ):
            raise Refused("invalid event shape or project")
        if type(request["expires"]) is not int or self.clock() >= request["expires"]:
            raise Refused("expired request")
        if not tip or not state or state.get("project") != self.project:
            raise Refused("no verified project state")
        if self.machine is not None and (state.get("owner") or {}).get("machine") != self.machine:
            raise Refused("only the active project broker can admit this operation")
        check_epoch(state, request["epoch"])
        if request["operation"]=="settle" and request.get("stage")=="issue-team":
            raise Refused("the team remains assigned until the reviewer's Ready verdict is published")

    def _group_admission(self, request):
        """The admission step for one dispatch, reusing a sibling's measurement within a start group."""
        previous = None
        def admit(live, issue, stage, cause, epoch):
            nonlocal previous
            task = live.get("tasks", {}).get(str(issue), {})
            grouped = (stage == "refinement" and task.get("startGroup") and task.get("slotEpoch") == epoch
                       and not task.get("launchAdmission") and self.project_admission is not None)
            reuse = (grouped and previous and self.clock() < request["expires"]
                     and group_admission_inputs(live, issue, previous[1]) == previous[0])
            before = copy.deepcopy(live) if grouped and not reuse else None
            action = admitted_stage(live, issue, stage, cause, epoch, capacity=self.capacity,
                        require_plan=self.archive_plan is not None, targets=self.targets,
                        project_admission=(lambda *_: previous[1]) if reuse else self.gate("resources",fresh=True),
                        check_iteration=None if reuse else self.gate("iteration",fresh=True),
                        check_interrupted=self.check_interrupted,premise_config=self.premise_config)
            if before is not None and "launchAdmission" in task:
                grant = task["launchAdmission"]
                if "writeFiles" in grant:
                    previous = group_admission_inputs(before, issue, grant), grant
            return action
        return admit

    def gate(self,name,*,fresh):
        source=self.project_admission if name=="resources" else self.check_iteration
        return kept_gate(self.gates,name,source,self.clock,fresh=fresh)

    def dispatch_refusal(self,state,issue,stage):
        """Why a dispatch of this stage would be refused now, or None: the dispatch's own admission, with every gate
        it faces, run on a copy of the state that is thrown away.

        The step a lead is told is decided with this, so the process names no dispatch it would then refuse. One
        pass asks it several times for the same Task: an answer for an unchanged Task is reused for twenty seconds."""
        task=state.get("tasks",{}).get(str(issue),{})
        mark=hashlib.sha256(json.dumps([task,state["stages"].get(f"{issue}/{stage}",[])],sort_keys=True,default=str).encode()).hexdigest()
        error=self.dispatch_error(state,issue,stage)
        return error and (" ".join(str(error).split()) or fault(error))

    def dispatch_error(self,state,issue,stage):
        """The refusal itself, so a caller can tell a hold from a refusal that is none."""
        task=state.get("tasks",{}).get(str(issue),{})
        mark=hashlib.sha256(json.dumps([task,state["stages"].get(f"{issue}/{stage}",[])],sort_keys=True,default=str).encode()).hexdigest()
        found=self.gates.get(("answer",issue,stage))
        if found and found[1]==mark and self.clock()<found[0]:
            return found[2]
        answer=self.measured_refusal(state,issue,stage)
        self.gates[("answer",issue,stage)]=(self.clock()+20,mark,answer)
        return answer

    def measured_refusal(self,state,issue,stage):
        scratch=copy.deepcopy(state)
        try:
            admitted_stage(scratch,issue,stage,"lead-step",state["epoch"],capacity=self.capacity,
                           require_plan=self.archive_plan is not None,targets=self.targets,
                           project_admission=self.gate("resources",fresh=False),
                           check_iteration=self.gate("iteration",fresh=False),
                           check_interrupted=self.check_interrupted,premise_config=self.premise_config)
        except Refused as error:
            return error
        return None

    def _dispatch(self, request):
        if request["target"] != request["stage"] or request["target"] not in self.executor:
            raise Refused("unregistered execution target")
        return deliver(
            self.store,
            request["issue"],
            request["stage"],
            request["cause"],
            request["epoch"],
            self.executor[request["target"]],
            before_admit=self._check_plan_change if self.read_plan_text and request["stage"]=="plan" else None,
            admit=self._group_admission(request),
        )

    def _settle(self, request, tip, state, shape):
        op = request["operation"]
        forced("settle",issue=request.get("issue"),operation=op)
        for _ in range(8):
            action = state["actions"].get(request["cause"])
            if (
                not action
                or action["issue"] != request["issue"]
                or action["stage"] != request["stage"]
            ):
                raise Refused("target action mismatch")
            if "coaching" in request:
                self._record_coaching(op, action, request)
            shape.bind(action)
            if shape.dev_result and shape.assigned_proof!=("assessment" in request):
                raise Refused("developer must supply the assigned red and green proof")
            if shape.plan_approval and shape.revised_approval!=("assessment" in request):
                raise Refused("revised plan approval requires a resolution for each prior finding")
            if op == "ack":
                if action.get("terminal") != request["target"]:
                    raise Refused("acknowledgment lacks matching launch receipt")
                acknowledge(state, action["id"], request["epoch"], request["target"])
                action.setdefault("acknowledgedAt", int(self.clock()))
            elif (action["status"]=="settled" and action.get("rejectedAssessment") and shape.handoff
                  and request.get("assessment")==action["rejectedAssessment"] and request["target"]=="approved"):
                return action
            elif (
                action["status"] == "settled"
                and action["disposition"] == request["target"]
            ):
                return self._replay_settlement(action, request, shape)
            else:
                self._settle_action(state, action, request, shape)
            try:
                from .dispatch import transient
                for again in range(3):
                    try:
                        self.store.append(tip, state)
                        break
                    except Conflict:
                        raise
                    except Exception as error:
                        # The write failed, so nothing is recorded: the same write is made again at once.
                        if again == 2 or not transient(error):
                            raise
            except Conflict:
                tip, state = self.store.read()
                continue
            return action
        raise Conflict("project journal busy")

    def _record_coaching(self, op, action, request):
        stored = action.setdefault("coachingSnapshots",{}).get(op)
        if stored is not None and stored != request["coaching"]:
            raise Refused("coaching evidence changed on replay")
        if stored is None:
            role = self.verify_coaching(action, request["coaching"])
            if role:
                action["coachingRole"] = role
            action["coachingSnapshots"][op] = request["coaching"]

    def _replay_settlement(self, action, request, shape):
        """A repeated settlement must carry exactly the evidence it was first settled with."""
        if shape.dev_result and (action.get("head") != request["head"] or action.get("attribution")!=request.get("attribution")):
            raise Refused("developer head changed after settlement")
        if shape.reviewing and action.get("finding") != request.get("finding"):
            raise Refused("review finding changed after settlement")
        if shape.assessment_required and action.get("assessment") != request["assessment"]:
            raise Refused("delivery assessment changed after settlement")
        if shape.risk_verdict and action.get("assessment") != request.get("assessment"):
            raise Refused("delivery assessment changed after settlement")
        return action

    def _verify_settlement(self, state, action, request, shape):
        """Check the evidence a settlement carries; returns the verified assessment, if one was required."""
        verified = None
        if shape.plan_approval:
            from .case_evidence import require_decision
            rows=require_decision(self.premise_config,state,action["issue"],"approve")
            if rows:
                action["approvalEvidence"]=rows
        if shape.reviewing and action.get("plan"):
            if self.verify_finding is None or action["status"] != "acknowledged":
                raise Refused("authenticated review evidence required")
            rows=self.verify_finding(state, action, request.get("finding"))
            action["finding"] = request["finding"]
            if isinstance(rows,list) and rows:
                # The findings' ids and sentences, bounded, stay in the journal with the settlement.
                action["findingRows"]=rows
        if shape.dev_result:
            self._verify_developer_head(state, action, request)
        if shape.assessment_required:
            if self.verify_assessment is None or action["status"] != "acknowledged":
                raise Refused("authenticated delivery assessment required")
            verified=self.verify_assessment(action,request["assessment"],request["target"])
            action["assessment"] = request["assessment"]
        if shape.risk_verdict and (self.verify_assessment is not None or "assessment" in request):
            if self.verify_assessment is None or action["status"] != "acknowledged":
                raise Refused("authenticated delivery assessment required")
            verified=self.verify_assessment(action,request.get("assessment"),request["target"])
            if "assessment" in request:
                action["assessment"] = request["assessment"]
        return verified

    def _verify_developer_head(self, state, action, request):
        if self.verify_head is None or action["status"] != "acknowledged":
            raise Refused("verified developer artifact required")
        if (action.get("gateEvidence") and request["head"]==action.get("inputHead") and not action.get("answersOnly")
                and not action.get("checkReport") and not refreshed(state,action)):
            # A turn that answers every review comment with a reason changes no code (comment_rounds.note_answers, check_report.note_report). The head
            # of the process's own base refresh is the new commit, however little the developer changed (refreshed_handoff).
            owed=None
            ruled=False
            if self.premise_config is not None:
                from .comment_rounds import gate_owed
                try:
                    from .comment_rounds import final,ruled_after_review
                    ruled=ruled_after_review(state,action.get("issue"),action["inputHead"],action["gateEvidence"])
                    owed=gate_owed(self.premise_config,action,settled=final(
                        state["tasks"].get(str(action.get("issue")),{}),action["gateEvidence"]),ruled=ruled)
                except (OSError,ValueError,TypeError,KeyError,AttributeError):
                    owed=None
            # A correction that names nothing a developer can change is handed off unchanged: the process starts the
            # hosted checks again itself (gate_findings.route). Any other unchanged head is refused with what is missing.
            if not (owed and owed.get("nothing")):
                raise Refused("delivery gate correction: "+owed["said"] if owed else
                              "delivery gate correction requires a new commit for independent verification; a turn that "
                              "changes no code because every review comment is answered with a reason writes each reason "
                              "to answers.json in its outbox first")
            stops=state.get("deliveryReviewStops",{})
            if ruled and (stops.get(str(action.get("issue"))) or {}).get("head")==action["inputHead"]:
                # The Governor ruled on the review that stop was recorded for: its new review is not held back by it.
                stops.pop(str(action["issue"]))
        if "attribution" in request:
            self.verify_head(state, action, request["head"],request["attribution"])
            action["attribution"]=request["attribution"]
        else:
            self.verify_head(state, action, request["head"])
        action["head"] = request["head"]
        if not action.get("repairPr"):
            state["tasks"][str(action["issue"])]["artifact"] = action["id"]

    def _settle_action(self, state, action, request, shape):
        verified = self._verify_settlement(state, action, request, shape)
        if (shape.handoff and action.get("metadataEvidence") and isinstance(verified,dict)
                and "invalidMetadataSubmission" in verified):
            from .metadata_correction import return_invalid_submission
            action.pop("assessment")
            return_invalid_submission(state,action,request["assessment"],verified["invalidMetadataSubmission"])
        elif shape.assessing:
            self._settle_assessed(state, action, request, verified)
        elif action.get("repairPr"):
            settle(state, action["id"], request["epoch"], request["target"])
            if action["disposition"] == "approved":
                action["repairPublication"] = "pending"
            from .review_repair import reconcile_repair_outcome
            reconcile_repair_outcome(state, action)
        elif action["stage"]=="refinement":
            self._settle_refinement(state, action, request, verified)
        elif action.get("networkRetry"):
            # The worker asked for network facts (network_facts.note_requests): the turn is settled and credited as a
            # turn lost to the process, and the same stage is owed again with the answers.
            settle(state, action["id"], request["epoch"], request["target"])
            state["tasks"][str(action["issue"])]["active"] = None
            # A head it delivered for a delivery gate's finding answers the finding: nothing is owed again for it.
            settle_answered_gate(state, state["tasks"][str(action["issue"])])
        else:
            finish_stage(state, request["issue"], action["id"], request["epoch"], request["target"])
            if shape.handoff:
                key = "qaReceipt" if action["stage"]=="qa" else "prReceipt"
                state["tasks"][str(action["issue"])][key] = action["id"]
        self._record_outcome(state, action, shape)

    def _settle_assessed(self, state, action, request, verified):
        settle(state,action["id"],request["epoch"],request["target"])
        if action["stage"] == "coaching":
            self._settle_coaching(state, action, verified)
        if action["stage"]=="coaching-qa":
            self._settle_coaching_qa(state, action, verified)
        if action["stage"]=="backlog-filing":
            item=state["incidentalFindings"][action["cause"]]
            item.update(status="ready-to-file",assessment=action["assessment"],architect=action["id"])

    def _settle_coaching(self, state, action, verified):
        job = state["jobs"][action["cause"]]
        if job["action"] != action["id"] or job["evidence"] != action["evidence"]:
            raise Refused("coaching review lost its scheduled window")
        job.update(state="awaiting-qa" if job.get("deliveryRequired") else "assessed",
                   assessment=action["assessment"])
        if job.get("deliveryRequired"):
            job["coachingOnly"] = verified["coachingOnly"]
            job["lane"] = verified["lane"]
            job["reviewedTree"] = verified["tree"]
            if action.get("expectedTree"):
                if job.get("qaDisposition")!="approved" or verified["tree"]!=action["expectedTree"]:
                    raise Refused("one-pass coaching correction requires its independent approval")
                job["state"] = "reviewed"

    def _settle_coaching_qa(self, state, action, verified):
        job = state["jobs"][action["cause"]]
        if job.get("qaAction")!=action["id"] or job["state"]!="awaiting-qa":
            raise Refused("coaching QA lost its assigned patch")
        job.update(state="correction-required" if verified["hasFindings"] else "reviewed",
                   qaAssessment=action["assessment"],qaDisposition=action["disposition"])
        job.pop("correctionEvidence",None)
        if verified.get("correctedTree"):
            job["correctedTree"] = verified["correctedTree"]
        if verified["hasFindings"] and (turns_used(state,action["cause"])>=5
                or action["disposition"]=="exhausted"):
            job.update(state="adjudicate-coaching",stopEvidence=action["assessment"])

    def _settle_refinement(self, state, action, request, verified):
        task=state["tasks"][str(action["issue"])]
        if task.get("active")!=action["id"] or task["stage"]!="plan" or task.get("candidatePlan")!=action["previousPlan"]:
            raise Refused("draft does not belong to the current plan request")
        settle(state,action["id"],request["epoch"],request["target"])
        task["active"]=None
        if action["disposition"]=="approved":
            task["candidatePlan"]=verified["plan"]
            if verified.get("reviewContract") is not None:
                task["reviewContract"]=verified["reviewContract"]
            if "probeContracts" in verified:
                task["probeContracts"]=verified["probeContracts"]
            if verified["resources"] is not None:
                task.update(resources=verified["resources"],resourceAssessment=verified["plan"],recheckClaims=True)
                from .admission import trim_claims
                trim_claims(task)
            from .operational import record_draft
            record_draft(task,verified)
            if verified.get("narrow"):
                from .scope_amendment import narrow_successor
                narrow_successor(state,action["issue"],verified["narrow"],int(self.clock()))
        elif action["disposition"] in ("referred-to-owner","exhausted"):
            task["stage"]="owner-decision"
            task.pop("planReturn",None)

    def _record_outcome(self, state, action, shape):
        """Stamp the settlement, record a stop, and assign the owner review it calls for."""
        action["settledAt"]=int(self.clock())
        if not shape.assessing and not action.get("repairPr") and action["disposition"] in {"revision-required","exhausted"}:
            record_stop(state,state["tasks"][str(action["issue"])],action)
        if not shape.existing_qa and (action["stage"] in {"plan","conformance","qa"} or (
                state.get("tasks",{}).get(str(action["issue"]),{}).get("stage")=="owner-decision"
                and action["disposition"] in {"exhausted","referred-to-owner"})):
            from .reviews import assign_review
            stop=state["tasks"][str(action["issue"])].get("reviewStop") or {}
            if stop.get("receipt")==action["id"] or action["disposition"] in {"exhausted","referred-to-owner"}:
                assign_review(state,action,self.review_deadline)
        if action["stage"] == "plan" and action["disposition"] in {"approved","revision-required","exhausted"}:
            # A plan resubmitted after its owner's answer had the one further review that answer called for.
            state["tasks"][str(action["issue"])].pop("resubmittedPlan",None)
        if action["stage"] == "plan" and action.get("plan") and action["disposition"] == "approved":
            state["tasks"][str(action["issue"])]["approvedPlan"] = action["plan"]
            # A plan that changes no repository file is never started: its owner verifies it by hand.
            from .operational import park
            park(state,action,action["settledAt"])

    def _correct_finding(self, request):
        if (set(request) != {"schema","operation","project","issue","epoch","receipt","expires"}
                or request["project"] != self.project or type(request["schema"]) is not int or request["schema"] != 1
                or type(request["issue"]) is not int or type(request["expires"]) is not int
                or request["expires"] <= self.clock() or not isinstance(request["receipt"],str)
                or self.load_finding is None or "development" not in self.executor):
            raise Refused("invalid correction request")
        def admit(state,issue,stage,receipt,epoch):
            check_epoch(state,epoch)
            if (state.get("owner") or {}).get("machine") != self.machine:
                raise Refused("correction belongs to a different broker")
            task = state.get("tasks",{}).get(str(issue),{})
            prior = task.get("correctionReceipts",{}).get(receipt)
            if prior:
                previous=state["actions"][prior]
                if previous.get("disposition")!="not-delivered":
                    return previous
                if (task.get("stage")!="development" or task.get("active")
                        or state["stages"][f"{issue}/development"][-1]!=prior):
                    return previous
                require_capacity(state,self.capacity,issue)
                if self.check_iteration:
                    self.check_iteration(issue)
                require_project_resources(state,issue,"development",self.project_admission,self.capacity)
                return authorize_stage(state,issue,"development",epoch)
            measurement = task.get("currentMeasurement") or {}
            measured = measurement.get("digest") == receipt
            review_id = measurement["receipt"] if measured else receipt
            review = state["actions"].get(review_id,{})
            if (review.get("stage") not in {"conformance","qa"} or review.get("issue") != issue
                    or review.get("disposition") != "revision-required" or not review.get("finding")
                    or review["stage"] != task.get("stage") or not task.get("artifact")
                    or state["stages"][str(issue)+"/"+review["stage"]][-1] != review_id):
                raise Refused("correction requires the current authenticated finding")
            head = state["actions"][task["artifact"]]["head"]
            expected_head = measurement["head"] if measured else review.get("inputHead")
            if head != expected_head or task.get("approvedPlan") != review.get("plan"):
                raise Refused("finding belongs to a different head or plan")
            finding = self.load_measurement(receipt) if measured else self.load_finding(review)
            if finding["kind"] != "criterion-gap":
                raise Refused("development correction requires a named criterion gap")
            require_capacity(state,self.capacity,issue)
            if self.check_iteration:
                self.check_iteration(issue)
            require_project_resources(state,issue,"development",self.project_admission,self.capacity)
            evidence = receipt if measured else review["finding"]
            correction = Correction(finding["criterion"],head,evidence,finding["expected"],finding["observed"])
            action = authorize_correction(state,issue,correction,head,{correction.identity()},epoch)
            action.update(plan=review["plan"],inputHead=head,reviewReceipt=review_id)
            if task.get("unverifiedChecks"):
                # The developer is told which check its worker cannot run, so the correction is never referred for it.
                action["unverifiedChecks"]=[dict(row) for row in task["unverifiedChecks"]]
            assignment_source=self.load_finding(review) if measured else finding
            if assignment_source.get("proof") and assignment_source["criterion"]==finding["criterion"]:
                action["proofAssignment"]=proof_assignment(task,assignment_source)
            if measured:
                action["measurement"] = receipt
            task.setdefault("correctionReceipts",{})[receipt] = action["id"]
            return action
        return deliver(self.store,request["issue"],"development",request["receipt"],request["epoch"],
                       self.executor["development"],admit=admit)

    def _check_plan_change(self,state,issue,stage,cause,epoch):
        from .reviews import assign_review,finding_references,revision_evidence
        check_epoch(state,epoch)
        if self.machine and (state.get("owner") or {}).get("machine")!=self.machine:
            raise Refused("review requires the current Director")
        key=hashlib.sha256(json.dumps([issue,stage,cause]).encode()).hexdigest()
        task=state.get("tasks",{}).get(str(issue),{})
        if (key in state.get("requests",{}) or task.get("active") or task.get("stage")!="plan"
                or not task.get("candidatePlan")):
            return
        prior=next((row for _,row in reversed(review_receipts(state,issue,"plan"))),{})
        if prior.get("disposition")!="revision-required" or not prior.get("finding"):
            return
        if task.get("reviewPermit")=={"receipt":prior["id"],"candidate":task["candidatePlan"]}:
            # The adjudication admitted this very candidate for review: refusing it as unchanged would undo that ruling.
            return
        finding=self.load_finding(prior)
        entry=dict(reviewedPlan=self.read_plan_text(prior["plan"]),plan=prior["plan"],finding=finding,
                   references=finding_references(prior["id"],finding))
        changes=revision_evidence([entry],self.read_plan_text(task["candidatePlan"]),task["criteria"])
        if any(row["changed"] for row in changes):
            return
        reason="No substantive correction to the rejected work. Director recovery is required."
        if task.get("reviewStop"):
            raise Refused(reason)
        task["reviewStop"]=dict(stage=stage,receipt=prior["id"],finding=prior["finding"])
        assignment=assign_review(state,prior,self.review_deadline,observed_at=int(self.clock()))
        assignment["reason"]="unchanged-correction"
        return reason

    def _resolve_plan_history(self,request):
        fields={"operation","schema","project","issue","epoch","expires","history","retain","text","reason","source"}
        if (set(request)!=fields or request["project"]!=self.project or type(request["schema"])!=int or request["schema"]!=1
                or type(request["issue"])!=int or type(request["expires"])!=int or request["expires"]<=self.clock()
                or not all(isinstance(request[k],str) and 0<len(request[k].strip())<=4000 for k in ("source","reason"))
                or not self.check_registration or not self.archive_plan):
            raise Refused("invalid signed plan history recovery")
        tip,state=self.store.read()
        if not state or (state.get("owner") or {}).get("machine")!=self.machine:
            raise Refused("scope recovery requires the owning broker")
        check_epoch(state,request["epoch"])
        issue=request["issue"]
        entry=state.get("migrationInventory",{}).get(str(issue),{})
        conflicts=entry.get("scopeRecovery",[])
        if (len(conflicts)!=1 or not conflicts[0]["criteria"] or conflicts[0]["history"]!=request["history"]
                or conflicts[0]["approved"]["sha256"]!=request["retain"] or str(issue) in state.get("landedTasks",{})):
            raise Refused("recovery must name the measured history and the exact earlier approved plan")
        row={k:request[k] for k in ("history","retain","reason","source")}
        row.update(issue=issue,criteria=conflicts[0]["criteria"])
        decisions=state.setdefault("planHistoryDecisions",{})
        if decisions.get(request["history"])==row:
            return row
        if request["history"] in decisions:
            raise Refused("this plan history already has a recorded recovery")
        self.check_registration(issue,entry,row["criteria"])
        digest,_=self.archive_plan(request["text"],row["criteria"])
        if digest!=row["retain"]:
            raise Refused("recovery text differs from the actual approved plan")
        decisions[request["history"]]=row
        entry["next"]="resume-existing-pr" if entry.get("pr") else "reconcile-existing-task-history"
        self.store.append(tip,state)
        return row

    def _authorize_successor(self,request):
        fields={"operation","schema","project","issue","epoch","expires","approved","criteria","resources","source","reason"}
        if (set(request)!=fields or request["project"]!=self.project or type(request["schema"])!=int or request["schema"]!=1
                or type(request["issue"])!=int or type(request["expires"])!=int or request["expires"]<=self.clock()
                or not self.read_plan_text or not self.check_registration or not isinstance(request["criteria"],list)
                or not request["criteria"] or not all(isinstance(c,str) and c.strip() for c in request["criteria"])
                or not all(isinstance(request[k],str) and 0<len(request[k].strip())<=4000 for k in ("source","reason"))):
            raise Refused("invalid signed plan scope decision")
        tip,state=self.store.read()
        result,changed=self.decide_successor(state,request)
        if changed:
            self.store.append(tip,state)
        return result

    def decide_successor(self,state,request):
        """Record a plan scope decision in `state`: the Task returns to its plan with the decided criteria and
        resources. Returns the reply and whether the state changed; the caller writes the journal."""
        return record_successor(state,request,machine=self.machine,read_plan_text=self.read_plan_text,
                                check_registration=self.check_registration)

    def _submit_plan(self, request):
        fields = {"schema","operation","project","issue","epoch","previous","text","expires"}
        if (set(request) != fields or request["project"] != self.project or type(request["schema"]) is not int
                or request["schema"] != 1 or type(request["issue"]) is not int or type(request["expires"]) is not int
                or request["expires"] <= self.clock() or self.archive_plan is None):
            raise Refused("invalid signed plan submission")
        base,state = self.store.read()
        if not state or (state.get("owner") or {}).get("machine") != self.machine:
            raise Refused("plan submission requires the active project broker")
        check_epoch(state,request["epoch"])
        task = state.get("tasks",{}).get(str(request["issue"]))
        if not task or task["stage"] != "plan" or task["active"]:
            raise Refused("task is not awaiting a plan")
        if task.get("resourceAssessment"):
            raise Refused("submit the architect draft with the measured resources for this registered Task")
        contract=review_contract(request["text"],task.get("reviewContract"))
        probes=probe_contracts(request["text"],task["criteria"],task.get("probeContracts",()))
        digest, paths = self.archive_plan(request["text"],task["criteria"])
        narrowed=False
        if task.get("scopeDecision") and paths!=task["scopeDecisions"][task["scopeDecision"]]["resources"]["files"]:
            from .scope_amendment import narrows
            narrowed=narrows(task["scopeDecisions"][task["scopeDecision"]]["resources"],paths,None)
            if not narrowed:
                raise Refused("successor files differ from the recorded scope decision")
        if task.get("candidatePlan") != digest:
            if task.get("candidatePlan") != request["previous"]:
                raise Refused("plan submission superseded")
            task["candidatePlan"] = digest
            if narrowed:
                from .scope_amendment import narrow_successor
                narrow_successor(state,request["issue"],paths,int(self.clock()))
            if contract is not None:
                task["reviewContract"]=contract
            if probes or "probeContracts" in task:
                task["probeContracts"]=probes
            base = self.store.append(base,state)
        return {"revision":base,"plan":digest}

    def _release_claims(self, request):
        fields = {"schema","operation","project","issue","epoch","expires","scope","evidence","files","reason"}
        if (set(request) != fields or type(request["schema"]) is not int or request["schema"] != 1
                or request["project"] != self.project or type(request["issue"]) is not int
                or type(request["expires"]) is not int or request["expires"] <= self.clock()
                or not isinstance(request["evidence"],str) or not re.fullmatch("[0-9a-f]{64}",request["evidence"])):
            raise Refused("invalid signed claim release")
        if request["reason"] == "merged":
            raise Refused("merge releases require a verified train result")
        tip, state = self.store.read()
        if not state or (state.get("owner") or {}).get("machine") != self.machine:
            raise Refused("claim release requires current broker ownership")
        check_epoch(state,request["epoch"])
        task = state.get("tasks",{}).get(str(request["issue"]),{})
        if not task.get("scope_evidence") or task["scope_evidence"] != request["scope"]:
            raise Refused("claim release must identify its holding task's scope")
        if release_claims(task,request["files"],request["reason"],request["evidence"]):
            tip = self.store.append(tip,state)
        return dict(revision=tip,issue=request["issue"],hotFiles=task["launchAdmission"]["hotFiles"])

    def _register_task(self, request):
        fields = {"schema", "operation", "project", "issue", "epoch", "criteria", "evidence", "expires", "history"}
        if "resources" in request:
            fields.add("resources")
            resources = resource_scope(request["resources"])
        if "source" in request:
            fields.add("source")
            source = validate_source(request["source"])
        if (set(request) != fields or type(request["schema"]) is not int or request["schema"] != 1
                or request["project"] != self.project or type(request["expires"]) is not int
                or self.clock() >= request["expires"] or not isinstance(request["evidence"], str)
                or not re.fullmatch("[0-9a-f]{64}", request["evidence"])):
            raise Refused("invalid signed task scope")
        tip, state = self.store.read()
        if not state or (self.machine is not None and (state.get("owner") or {}).get("machine") != self.machine):
            raise Refused("task registration requires the active project broker")
        check_epoch(state, request["epoch"])
        issue = request["issue"]
        baseline = history_baseline(request["history"])
        from .scope_reconciliation import pending_scope
        if pending_scope(state,issue):
            raise Refused("verify the pending Task scope amendment before registering delivery")
        recorded=state.get("migrationInventory",{}).get(str(issue),{})
        if any(row["history"] not in state.get("planHistoryDecisions",{}) for row in recorded.get("scopeRecovery",[])):
            raise Refused("plan history requires a recorded recovery decision for its rejected or unresolved successor")
        if self.check_registration and str(issue) not in state.get("tasks",{}):
            self.check_registration(issue,recorded,request["criteria"])
        if recorded or issue<=(state.get("scopeIntake") or {}).get("issue",0):
            if request["history"]=={"newTask":True}:
                raise Refused("pre-cutover work cannot acquire a new Task budget")
            if any(baseline["remaining"][stage]>max(0,5-n) for stage,n in recorded.get("minimumSpent",{}).items()):
                raise Refused("registered history omits observed legacy reviews")
            if recorded.get("pr") and request.get("source")!=dict(ref=f"refs/pull/{recorded['pr']}/head",revision=recorded["head"]):
                raise Refused("task registration must preserve the observed closing PR head")
        if str(issue) in state.get("landedTasks",{}):
            raise Refused("task already landed")
        if recorded.get("pr"):
            if (recorded["next"]!="resume-existing-pr" or str(issue) in state.get("tasks",{})
                    or hashlib.sha256(canonical(request["criteria"])).hexdigest()!=recorded.get("criteriaDigest")
                    or recorded["evidence"]!=request["evidence"]):
                raise Refused("existing PR registration needs its observed scope and current delivery inventory")
            registration=dict(scope=request["evidence"],source=source,historyBaseline=baseline)
            if "resources" in request:
                registration["resources"]=resources
            if "registration" in recorded and recorded["registration"]!=registration:
                raise Refused("existing PR registration already has a frozen history and scope")
            if "registration" not in recorded:
                recorded["registration"]=registration
                tip=self.store.append(tip,state)
            return dict(revision=tip,issue=issue,scope_evidence=request["evidence"],next="resume-existing-pr",
                        pr=recorded["pr"],head=recorded["head"])
        if request.get("source",{}).get("ref","").startswith("refs/pull/"):
            raise Refused("reconcile the existing closing PR before registering its scope")
        begin_task(state, issue, request["criteria"])
        task = state["tasks"][str(issue)]
        if not task.get("scope_evidence") and recorded.get("scopeRecovery"):
            recovery=state["planHistoryDecisions"][recorded["scopeRecovery"][0]["history"]]
            if recovery["criteria"]!=request["criteria"]:
                raise Refused("recovered approval has different written criteria")
            task.update(stage="development",approvedPlan=recovery["retain"],candidatePlan=recovery["retain"],
                        adoptedPlan=recovery["history"])
        evidence = task.get("scope_evidence")
        if evidence is not None and evidence != request["evidence"]:
            raise Refused("task scope evidence changed")
        if "resources" in request and "resources" in task and task["resources"] != resources:
            raise Refused("registered task resource scope changed")
        if "historyBaseline" in task and baseline != task["historyBaseline"]:
            raise Refused("initial stage budget cannot be replaced")
        if "source" in request and task.get("source",source)!=source:
            raise Refused("registered starting revision cannot be replaced")
        if (evidence is None or "historyBaseline" not in task or ("resources" in request and "resources" not in task)
                or ("source" in request and "source" not in task)):
            if "source" in request:
                if "source" not in task and task.get("launchAdmission"):
                    raise Refused("starting revision already admitted")
                task["source"] = source
            if "resources" in request:
                if "resources" not in task and "launchAdmission" in task:
                    raise Refused("task already admitted")
                task["resources"] = resources
            task["historyBaseline"] = baseline
            task["scope_evidence"] = request["evidence"]
            tip = self.store.append(tip, state)
        return {"revision": tip, "issue": issue, "scope_evidence": request["evidence"]}

    def _ownership(self, request):
        fields = {"schema", "operation", "project", "revision", "machine", "terminal", "expires"}
        retiring = request["operation"] == "retire"
        if retiring:
            fields.add("successor")
        if (set(request) != fields or type(request["schema"]) is not int or request["schema"] != 1
                or request["project"] != self.project or type(request["expires"]) is not int
                or self.clock() >= request["expires"]):
            raise Refused("invalid Director ownership authorization")
        terminal = address(request["terminal"])
        tip, state = self.store.read()
        if not tip or not state or state["project"] != self.project:
            raise Refused("commission project before starting Director")
        if tip != request["revision"]:
            raise Refused("stale Director ownership authorization")
        epoch = state["epoch"]
        replace_local=False
        if retiring:
            if (self.premise_config and request["successor"] == request["machine"]
                    and (needs_local_worker_recovery(state) or any(job["state"] != "complete" for job in state.get("jobs", {}).values()))
                    and finished_local_director(self.premise_config, state)):
                archive_stopped_jobs(state)
                replace_local=needs_local_worker_recovery(state)
            retire(state, request["machine"], terminal, request["successor"],replace_local=replace_local)
            if self.archive_handoff and not replace_local:
                package=self.archive_handoff(state,tip,request["successor"])
                if package:
                    state["retirement"]["evidenceArchive"]=package
        else:
            previous=state.get("retirement") or {}
            if previous.get("evidenceArchive"):
                if previous["successor"]!=request["machine"] or not self.restore_handoff:
                    raise Refused("successor must restore the signed project handoff before claiming ownership")
                self.restore_handoff(state,previous["evidenceArchive"])
            claim(state, request["machine"], terminal)
        launch = state.get("directorLaunch") or {}
        activated = not retiring and launch.get("terminal") == terminal and not launch.get("startedAtMs")
        if activated:
            archive_stopped_jobs(state)
            launch["startedAtMs"] = int(self.clock() * 1000)
        if state["epoch"] != epoch or activated or replace_local:
            tip = self.store.append(tip, state)
        return {"revision": tip, "brief": recovery_brief(state)}
