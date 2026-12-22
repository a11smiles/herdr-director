"""Relay typed project requests across an isolated Director container boundary."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from .journal import Conflict
from datetime import date

from .dispatch import Refused, BudgetExhausted, NoSeat
from .context import stop_guidance
from .reviews import ReviewStopped
from .herdr import find_director
from .effects import reconcile_launch, send_reserved
from .plans import read_plan
from .broker import CapacityFull,require_capacity
from .config import project_binding
from .update import export_worker_payload
from .tracker import selection_queue, recommend, ready_in_checkout, open_iteration_report, task_readiness
from .iteration import selected_iteration
from .admission import LaunchHeld
from .skills import herdr_guidance
from .scope_intake import register_selected, open_blockers
from .blockers import judge_stated_blockers
from .governor import read_case
from .bootstrap import continue_queue,first_action,launched_issue,released_hold,still_at_capacity
from .seat_yield import fault


def mailbox(cfg, receipt):
    if not re.fullmatch("[a-f0-9]{64}", receipt):
        raise Refused("invalid Director launch identity")
    project = hashlib.sha256(cfg["project"].encode()).hexdigest()
    return Path(cfg["witness"]).parent / (".director-" + project + "-" + receipt)


def mount_mailbox(cfg, receipt, worker):
    area = mailbox(cfg, receipt)
    area.mkdir(mode=0o700)
    requests, replies = area / "requests", area / "replies"
    requests.mkdir()
    requests.chmod(0o777)
    replies.mkdir()
    replies.chmod(0o755)
    public_kit = export_worker_payload(Path(__file__).resolve().parents[1], area/"worker-kit")
    program = public_kit / "bin/process-director"
    guidance = area/"guidance"
    herdr_guidance(guidance,"director","director")
    from .instruction_sources import write_grant
    write_grant(cfg,guidance,"director")
    mounts = []
    for source, target, mode in ((requests, "/run/process-requests", ""),
                                 (public_kit, "/run/process-kit", ",readonly"),
                                 (replies, "/run/process-replies", ",readonly"),
                                 (program, "/usr/local/bin/process-director", ",readonly"),
                                 (guidance, "/run/process-guidance", ",readonly")):
        if any(char in str(source) for char in (",", '"', "\n", "\r")):
            raise Refused("unsupported Director mount path")
        mounts.extend(["--mount", f"type=bind,source={source},target={target}{mode}"])
    pos = worker.index(cfg["workerImage"])
    spec=cfg.get("director",{})
    if "localInference" in spec:
        from .inference import provision
        worker=provision(area,cfg["project"],receipt,cfg["workerImage"],worker[pos+1:],dict(spec,role="director"))
        pos=worker.index(cfg["workerImage"])
    return [*worker[:pos], *mounts, *worker[pos:]]


def request_at(path):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Refused("Director request must be a regular file")
        raw = stream.read(257)
    if len(raw) > 256:
        raise Refused("Director request too large")
    packet = json.loads(raw)
    op = packet.get("operation") if isinstance(packet,dict) else None
    by_issue={"dispatch","recover-development","blockers","review-evidence","completion-evidence"}
    by_id={"session","archive-session","reap-session","coaching-report","ack-coaching","permit-review","accept-review","answer","ruling","direction"}
    shapes={"dispatch-role":{"issue","role"},"amend-plan-scope":{"issue","id"},"split-review":{"id","targets"},"directions":{"after"},"next":{"streams"},
            "start":set(),"resume":set(),"sessions":set(),"cleanup-candidates":set(),
            "pause-intake":set(),"resume-intake":set(),"intake-status":set()}
    fields={"nonce","operation"} | ({"issue"} if op in by_issue else {"id"} if op in by_id else shapes.get(op,set()))
    if (op not in by_issue|by_id|shapes.keys() or set(packet) != fields
            or (op=="split-review" and (not isinstance(packet["targets"],list) or not 2<=len(packet["targets"])<=10
                                        or any(type(n)!=int or n<1 for n in packet["targets"])))
            or (op=="directions" and (type(packet["after"])!=int or packet["after"]<0))
            or (op == "next" and (not isinstance(packet["streams"],list)
                                  or not all(isinstance(label,str) and label for label in packet["streams"])))
            or ("issue" in fields and (type(packet["issue"]) is not int or packet["issue"] <= 0))
            or ("role" in fields and (not isinstance(packet["role"],str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,63}",packet["role"])))
            or ("id" in fields and (not isinstance(packet["id"],str) or not re.fullmatch("[a-f0-9]{64}",packet["id"])))
            or str(uuid.UUID(packet["nonce"])) != packet["nonce"]):
        raise Refused("invalid Director request")
    return packet


def bound_stage(state,issue,task):
    """The stage a dispatch of this Task is bound to: the turn in flight, or the stage the Task is at."""
    from .workflow import draft_cause,held_stage
    stage = state["actions"][task["active"]]["stage"] if task.get("active") else held_stage(state,issue,task)
    if stage=="recover-development":
        stage="development"
    if not task.get("active") and draft_cause(state,issue):
        stage="refinement"
    return stage


def recorded_stop(state,issue,stage):
    """Refuse a dispatch while the stage has a recorded stop that no dispatch answers."""
    guidance=stop_guidance(state,issue)
    drafting=stage=="refinement" and guidance and guidance["next"]=="submit-corrected-plan"
    if guidance and not drafting and guidance["next"] not in {"dispatch-approved-candidate","dispatch-verified-correction","recover-development"}:
        raise ReviewStopped("stage has a recorded stop")


def dispatch_error(channel,state,issue,stage,*,strict=False):
    """The refusal the dispatch a lead would be told to send for this stage faces now, or None.

    It is the check the dispatch itself faces, in the same order: the stage the request is bound to, a recorded
    stop, the configured target, then the broker's admission with the iteration, Requirement, resource, start,
    review-permit and budget gates. A registered Task's refinement is checked like every other stage. A channel
    without a broker admission (and a pull request adopted without a registered Task, whose dispatch is delegated
    and not admitted here) is judged by the stage rule alone. A gate that cannot be read says nothing and the stage
    rule answers, unless `strict` asks for the error."""
    from .workflow import stage_refusal
    def rule():
        said=stage_refusal(state,issue,stage)
        return Refused(said) if said else None
    task=state.get("tasks",{}).get(str(issue))
    admission=getattr(getattr(channel,"broker",None),"dispatch_error",None)
    if not task or task.get("active") or admission is None:
        return rule()
    try:
        if correction_for_head(state,issue,task):
            # A correction of a rejected head is a different operation from a stage dispatch: the stage rule judges it.
            return rule()
        if bound_stage(state,issue,task)!=stage:
            return rule()
        recorded_stop(state,issue,stage)
        if stage not in channel.cfg.get("targets",{}):
            return Refused("task has no eligible worker stage")
        return admission(state,issue,stage)
    except Refused as error:
        return error
    except (KeyError,TypeError,ValueError,OSError,subprocess.SubprocessError):
        if strict:
            raise
        # A gate that could not be read says nothing: the step stays owed and the dispatch gives the answer.
        return rule()


def dispatch_refusal(channel,state,issue,stage):
    """Why the dispatch a lead would be told to send for this stage is refused now, in words, or None."""
    error=dispatch_error(channel,state,issue,stage)
    return error and (" ".join(str(error).split()) or fault(error))


def bind_dispatch(area, packet, state):
    """Publish one durable stage binding before the broker can reserve a worker turn."""
    issue, nonce = packet["issue"], packet["nonce"]
    record = area / ("dispatch-"+nonce)
    task = state.get("tasks",{}).get(str(issue))
    if not task or not task.get("scope_evidence"):
        raise Refused("dispatch requires a registered task with verified scope")
    stage = bound_stage(state,issue,task)
    intent = {"issue":issue,"epoch":state["epoch"],"stage":stage,"active":task.get("active"),
              "candidate":task.get("candidatePlan"), "artifact":task.get("artifact")}
    correction = correction_for_head(state,issue,task)
    if correction:
        intent["correction"] = correction
    if not record.exists():
        with tempfile.NamedTemporaryFile(dir=area,delete=False) as pending:
            tmp = Path(pending.name)
            try:
                pending.write(json.dumps(intent).encode())
                pending.flush()
                os.fsync(pending.fileno())
                try:
                    os.link(tmp,record)
                except FileExistsError:
                    pass
            finally:
                tmp.unlink(missing_ok=True)
    saved = json.loads(record.read_bytes())
    if saved["issue"] != issue or saved["epoch"] != state["epoch"]:
        raise Refused("Director dispatch identity changed")
    cause = "director/"+nonce
    key = hashlib.sha256(json.dumps([issue,saved["stage"],cause]).encode()).hexdigest()
    prior = saved["active"] or state.get("requests",{}).get(key)
    if saved.get("correction"):
        prior = prior or task.get("correctionReceipts",{}).get(saved["correction"])
    if prior:
        return state["actions"][prior], None
    if saved != intent:
        raise Refused("task changed after Director request")
    if saved.get("correction"):
        return None, ("correct-finding", saved["correction"])
    return None, saved["stage"]


def correction_for_head(state,issue,task):
    history=state["stages"].get(f'{issue}/{task["stage"]}',[])
    if task["stage"] not in {"conformance","qa"} or not history or not task.get("artifact"):
        return None
    from .workflow import carried_review
    if carried_review(state,issue,task):
        # The developer referred this rejection and its head goes to review again: it is not corrected a second time.
        return None
    if task.get("disputedReview") or (task.get("disputeCase") or {}).get("state")=="pending":
        # The developer disputed this rejection without a change: its head is reviewed again, or the Governor rules.
        return None
    receipt=history[-1]
    head=state["actions"][task["artifact"]]["head"]
    measurement=task.get("currentMeasurement") or {}
    answered=lambda key:task.get("correctionReceipts",{}).get(key)==task["artifact"]
    if measurement.get("receipt")==receipt and measurement["head"]==head:
        # A correction whose developer answered it and delivered the head as it was (nothing in the repository to
        # change) is done: the head is judged again by the review that asked for it, not corrected a second time.
        return None if answered(measurement["digest"]) else measurement["digest"]
    verdict=state["actions"][receipt]
    if verdict.get("disposition")=="revision-required" and verdict.get("inputHead")==head:
        return None if answered(receipt) else receipt


NO_REPLY = object()


def where(error):
    """The message of a failure and the innermost place that raised it, on one line, for the broker's log."""
    import traceback
    frames = traceback.extract_tb(error.__traceback__)
    place = f"{Path(frames[-1].filename).name}:{frames[-1].lineno} {frames[-1].name}" if frames else "no traceback"
    # The callers too: every journal write ends in the same innermost frame, and only the path tells them apart.
    path = " < ".join(f"{Path(frame.filename).name}:{frame.lineno} {frame.name}" for frame in reversed(frames[-5:-1]))
    return f"{str(error)[:300]!r} at {place}" + (f" (from {path})" if path else "")


class DirectorCall:
    """One unanswered Director request with the state it was read against."""

    def __init__(self, packet, operation, response, ticket, previous, tip, state, terminal):
        self.packet, self.operation, self.response, self.ticket, self.previous = packet, operation, response, ticket, previous
        self.tip, self.state, self.terminal = tip, state, terminal
        self.snapshot = None


def seat_failure(error):
    """Why a selected Task's team was not seated, in one line: what the refusal says, or the kind of failure and what
    it says when the launch itself failed."""
    text=" ".join(str(error).split())[:300]
    if isinstance(error,Refused):
        return text or fault(error)
    return "its team could not be launched: "+fault(error)+(" "+text if text else "")


def past_conflicts(step,*,tries=4,said=None,what="Selection step"):
    """Run one step of a selection pass again when another writer changed the journal under it.

    The journal has many writers. A pass that reads it, measures for a while and then writes loses that race often;
    losing it is no reason to drop the pass and leave the free seats empty for another minute."""
    for attempt in range(tries):
        try:
            return step()
        except Conflict as error:
            if attempt==tries-1:
                raise
            (said or (lambda text:print(text,file=sys.stderr,flush=True)))(
                f"{what} repeated ({attempt+2} of {tries}): the journal changed under it, {where(error)}")


BOOKKEEPING_LIMIT=25
SEATS_PER_PASS=16   # a pass seats queued pull requests up to the free seats and never more than this


LAND_EVERY=600
LAND_TRIES=4


def land_finished(channel,epoch,*,binding=None,queue=None,inspect=None,land=None,out=None):
    """Record the existing pull requests that merged, without selecting anything. Selection records them as its
    first answer, but it does not run while every team seat is taken, and a merged Task would stay open work for as
    long as the seats stay full. Returns the Tasks recorded."""
    say=out or (lambda text:print(text,file=sys.stderr,flush=True))
    _,state=channel.store.read()
    if (not state or state.get("epoch")!=epoch or (state.get("owner") or {}).get("machine")!=channel.cfg["machine"]
            or not channel.enabled()):
        return []
    tracked=(set(map(int,state.get("migrationInventory",{})))-set(map(int,state.get("tasks",{})))
             -set(map(int,state.get("landedTasks",{}))))
    if not tracked:
        return []
    binding=binding or project_binding(channel.cfg["worktree"])
    if queue is None:
        queue=lambda binding,tracked:selection_queue(binding,date.today(),include_items=True,tracked=tracked,
                                                     selected=selected_iteration(binding))
    if inspect is None:
        from .migration import inspect_existing_task as inspect
    if land is None:
        from .manual_merge import import_landed_task as land
    done=[]
    found=queue(binding,tracked)
    # The board was read: records that name no iteration are given theirs, also while no selection runs.
    from .scope_intake import stamp_iterations
    stamp_iterations(channel.store,epoch,channel.enabled,found)
    for issue in found.get("finished",[]):
        inventory=inspect(binding,issue)
        merged=next((pull for pull in inventory["pulls"] if pull["state"]=="MERGED"),None)
        if inventory["next"]!="verify-landed-task" or not merged:
            continue
        try:
            for attempt in range(LAND_TRIES):
                try:
                    receipt=land(channel.store,channel.cfg["machine"],binding,issue,merged["pr"],merged["head"])
                    break
                except Conflict:
                    # The journal took another revision while the merge was read: the import is made again at once.
                    if attempt==LAND_TRIES-1:
                        raise
        except (Refused,Conflict) as error:
            say(f"Task #{issue} not landed yet: {' '.join(str(error).split())[:300] or fault(error)}")
            continue
        say(f"Task #{issue} landed: PR #{merged['pr']} merged and its tracker status is {receipt.get('status')}; "
            "recorded while every team seat is taken")
        done.append(issue)
    return done


def bookkeeping(result):
    """Whether this selection answer only records something that already happened and seats nobody."""
    return result.get("next")=="imported-merge" and type(result.get("issue")) is int


def unselected(action):
    """Why a finished minute pass chose no Task without asking selection, or None when selection spoke for itself."""
    route=action.get("next")
    if route=="reconcile-existing-action":
        state="is open" if action.get("observed") else "is not open: it is recovered first"
        return f"the {action.get('stage')} turn {str(action.get('receipt'))[:8]} is still out and its terminal {state}"
    if route=="reconcile-existing-stage":
        return f"Task #{action.get('issue')} waits at {action.get('stage')} and is taken up first"
    if route=="observe-capacity":
        return "every team seat is taken"
    if route=="observe-project-hold":
        return "the project is on hold"
    if route=="await-project-admission":
        return f"Task #{action.get('issue')} waits for the machine: {action.get('reason')}"
    if route=="no-eligible-task" and action.get("reason")=="new task assignments are paused":
        return "new task assignments are paused"
    return None


class DirectorChannel:
    def __init__(self, cfg, store, broker, authority,*,enabled=None,on_start=None,inventory_capacity=None,team_transport=None):
        self.cfg, self.store = cfg, store
        self.broker, self.authority = broker, authority
        self.inventory_capacity=inventory_capacity
        self.team_transport=team_transport
        self.prefix = ".director-" + hashlib.sha256(cfg["project"].encode()).hexdigest() + "-"
        self.next_scan = 0
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.team_pool=ThreadPoolExecutor(max_workers=1)
        self.mailboxes=ThreadPoolExecutor()
        self.mailbox_jobs={}
        self.team_future=None
        self.selection = None
        self.tracker_request = None
        self.resume_request = None
        self.reconciled_request = None
        self.enabled=enabled or (lambda:self.cfg.get("dispatchEnabled") is True)
        self.on_start=on_start
        self.boot_future=None
        self.boot_check_at=0

    def collect_bootstrap(self):
        future,self.boot_future=self.boot_future,None
        completed=future.result()
        action=(completed or {}).get("action") or {}
        # A turn that is out stops no selection by itself: it is named only when no team seat is free, and then the
        # seats are what is said.
        self.say_no_selection(self.full_seats(self.store.read()[1])
                              if action.get("next") in ("observe-capacity","reconcile-existing-action") else unselected(action))
        if completed and launched_issue(completed.get("action",{})):
            self.boot_check_at=0
        elif completed and completed.get("fast") and completed.get("wakeAt"):
            # A free seat with a Task waiting for it: the next pass is at the early wake the pass recorded.
            self.boot_check_at=min(self.boot_check_at,completed["wakeAt"])

    def scheduled_bootstrap(self,now):
        """The minute's selection. A read of the host that fails (Herdr unreachable, an answer that cannot be used) ends
        this pass of it only: it is said once and the selection runs again on the next pass."""
        from .dispatch import transient
        try:
            self.run_scheduled_bootstrap(now)
            from .read_faults import clear
            clear(self,"Selection")
        except Exception as error:
            if not transient(error):
                raise
            from .read_faults import hold
            if not hold(self,"Selection",error):
                # The same failure for five minutes is no longer the host failing: it is raised as it was before.
                raise
            self.boot_check_at=0
            self.say_no_selection("the host could not be read ("+fault(error)+"); it is read again on the next pass")

    def run_scheduled_bootstrap(self,now):
        if not self.cfg.get("automaticSources"):
            return
        if self.boot_future and not self.boot_future.done():
            return
        if self.boot_future:
            self.collect_bootstrap()
        if now<self.boot_check_at:
            return
        _,state=self.store.read()
        saved=(state or {}).get("directorBootstrap") or {}
        # Looked at again each minute, or at the early wake a pass recorded for a free seat that a Task waits for.
        minute=(int(now)//60+1)*60
        early=saved.get("wakeAt",0) if "action" in saved and saved.get("fast") else 0
        self.boot_check_at=early if now<early<minute else minute
        owner=(state or {}).get("owner") or {}
        if not saved or saved["epoch"]!=state["epoch"] or owner.get("machine")!=self.cfg["machine"]:
            return
        if "action" in saved and saved.get("wakeAt",0)>now:
            return
        if (saved.get("action") or {}).get("next")=="observe-project-hold" and not self.enabled():
            return
        launch=state.get("directorLaunch") or {}
        if (launch.get("state")!="launched" or launch.get("terminal")!=owner["terminal"] or
                find_director(launch["id"],self.cfg["worktree"])!=owner["terminal"]):
            self.say_no_selection("the Director's terminal "+str(owner.get("terminal"))+" is not running its recorded launch")
            return
        if still_at_capacity(self,state,saved):
            self.say_no_selection(self.full_seats(state))
            self.land_while_full(now,state["epoch"])
            return
        self.boot_future=self.pool.submit(continue_queue,self,mailbox(self.cfg,launch["id"]),owner,state["epoch"])

    def land_while_full(self,now,epoch):
        """Every ten minutes while no Task can be selected, record the merges that landed, on the selection thread."""
        future=self.__dict__.get("land_future")
        if future and not future.done():
            return
        if future:
            self.land_future=None
            error=future.exception()
            if error:
                print("Landing of merged Tasks pending",fault(error)," ".join(str(error).split())[:300],
                      file=sys.stderr,flush=True)
        if now<self.__dict__.get("land_at",0):
            return
        self.land_at=now+LAND_EVERY
        self.land_future=self.pool.submit(land_finished,self,epoch)

    def full_seats(self,state):
        """Why no Task is selected while every team seat is taken: who holds each seat."""
        from .director import seat_holders
        try:
            cap,live=self.broker.capacity()
            from .director import occupied_issues
            taken=len(occupied_issues(state,live))
            rows=seat_holders(state,live,cap)
            if taken>=cap:
                head=f"every team seat is taken ({cap}): "
            elif any(row.startswith("a free seat is kept") for row in rows):
                head=f"{taken} of {cap} team seats are taken, the free seat is kept for a blocker: "
            elif any(" is given the free seat first" in row for row in rows):
                head=f"{taken} of {cap} team seats are taken, the free seat goes to the queue head: "
            else:
                head=f"{taken} of {cap} team seats are taken, no Task can take the free seat: "
            return head+"; ".join(rows)
        except (Refused,OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError) as error:
            return "every team seat is taken, and who holds them could not be read ("+fault(error)+")"

    def say_no_selection(self,reason,*,out=None):
        """Say once per change why the minute pass selects nothing, so a pass that does not run is never silent."""
        if reason!=getattr(self,"no_selection",None):
            self.no_selection=reason
            if reason:
                (out or (lambda text:print(text,file=sys.stderr,flush=True)))("Selection not run: "+reason)

    def close(self):
        from . import coverage_wait
        coverage_wait.close()
        self.team_pool.shutdown(wait=True)
        self.mailboxes.shutdown(wait=True)
        self.pool.shutdown(wait=True)

    def read_resume_sources(self,nonce,state):
        from .resume_sources import registered_readback
        assignments=[(key,t.get("active"),t.get("publication"),t.get("source"),t.get("launchAdmission"))
                     for key,t in state.get("tasks",{}).items() if t.get("active") or
                     any("resume" in p.get("caseCheck",{}).get("decisions",[]) for p in t.get("probeContracts",[]))]
        identity=(nonce,state["epoch"],state["owner"],assignments)
        if self.resume_request is not None:
            saved,future=self.resume_request
            if not future.done():
                return None
            if identity==saved:
                return future.result()
        if not assignments and not state.get("pendingTaskCreates"):
            return {},{}
        self.resume_request=(identity,self.pool.submit(registered_readback,self.cfg,self.store,state,self.enabled))
        return None

    def dispatch(self,area,packet,state):
        if packet.get("role"):
            raise Refused("only the assigned issue architect can dispatch a specialist")
        guidance=stop_guidance(state,packet["issue"])
        if guidance and guidance["next"]=="await-governor-receipt":
            raise ReviewStopped("stage is awaiting the Governor's recorded decision")
        return self.assign_team(packet["issue"],state)

    def assign_team(self,issue,state):
        from .issue_team import assign
        from .seat_yield import gates_measured,needs_no_team
        from .seat_yield import no_team_reason
        done=no_team_reason(state,issue,asking=True)
        if done:
            # Its review and its train are the process's own: a lead seated for it would hold a seat with no step.
            raise NoSeat("the pull request takes no seat: "+done)
        try:
            return assign(self,issue,state)
        except Refused as held:
            # A gate that refuses the lead itself is a named wait: the Task takes no seat until it lifts.
            from .dispatch_wait import note_refusal
            note_refusal(self,issue,held,at="admission")
            raise

    def dispatch_member(self,area,packet,state):
        issue=packet["issue"]
        from .dispatch import forced
        forced("lead-request",issue=issue,role=packet.get("role"))
        task=state.get("tasks",{}).get(str(issue),{})
        if task.get("stage")=="recover-development":
            from .refill import recover_evidence
            if packet.get("role")!=self.cfg["targets"]["development"]["role"]:
                raise Refused("interrupted development belongs to the issue developer")
            recover_evidence(self.cfg,self.store,task["interruptedWorker"],state["owner"]["terminal"],self.enabled)
            _,state=self.store.read()
        if (str(issue) not in state.get("tasks",{}) and
                state.get("migrationInventory",{}).get(str(issue),{}).get("next")=="resume-existing-pr"):
            from .review_repair import delegate_repair, rejection_for_assignment
            observation = state["migrationInventory"][str(issue)]
            from .issue_team import rejected_criterion
            verdict=rejected_criterion(state,issue,observation)
            if verdict:
                from .issue_team import team_status
                route=team_status(self,state,issue)["nextAction"]
                if route and route["next"]=="route-owner-decision":
                    return route
                if packet.get("role")!=self.cfg["targets"]["development"]["role"]:
                    raise Refused("the signed criterion finding requires the issue developer")
                from .review_repair import delegate_criterion_repair
                return delegate_criterion_repair(self,issue,verdict)
            rejection = rejection_for_assignment(state, dict(observation, issue=issue))
            if rejection:
                if packet.get("role") not in (None,self.cfg["targets"]["development"]["role"]):
                    raise Refused("train conflict is delegated to the issue developer")
                return delegate_repair(self,issue,rejection)
            developer=self.cfg["targets"].get("development",{}).get("role")
            if developer and packet.get("role")==developer:
                # A PR that conflicts with the default branch has that merge resolved before any review goes on.
                from .review_repair import delegate_base_merge,merge_referred,thread_turn_due
                # A merge its developer referred to the owner is not prepared again while the head's review
                # comments have not been sent to anyone: those are answered first.
                merging=None if (merge_referred(state,issue,observation) and thread_turn_due(state,issue,observation)
                                 ) else delegate_base_merge(self,issue)
                if merging:
                    return merging
                # Review comments nobody resolved are corrected before the head is reviewed for security.
                from .review_repair import delegate_thread_repair
                answering=delegate_thread_repair(self,issue)
                if answering:
                    return answering
            from .issue_team import team_status
            if team_status(self,state,issue)["stage"]=="security":
                if packet.get("role")!=self.cfg["targets"]["security"]["role"]:
                    raise Refused("existing PR security review requires the configured security role")
                from .issue_team import delegate_adopted_security
                return delegate_adopted_security(self,state,issue)
            if team_status(self,state,issue)["stage"]=="conformance":
                if packet.get("role")!=self.cfg["targets"]["conformance"]["role"]:
                    raise Refused("existing PR conformance requires its assigned reviewer")
                from .native_review_worker import delegate_adopted
                return delegate_adopted(self,state,issue)
            developer=self.cfg["targets"].get("development",{}).get("role")
            if developer and packet.get("role")==developer:
                from .review_repair import delegate_ci_repair
                return delegate_ci_repair(self,issue)
            if packet.get("role") not in (None,self.cfg["targets"]["qa"]["role"]):
                raise Refused("existing PR evidence is delegated to QA")
            from .reviewer_launch import delegate_existing_qa
            return delegate_existing_qa(self,issue)
        result,stage=bind_dispatch(area,packet,state)
        if "role" in packet:
            target=result["stage"] if result is not None else "development" if isinstance(stage,tuple) else stage
            from .effects import team_request
            if (team_request.get() or {}).get("selfStage")==target:
                target="refinement"
            if self.cfg["targets"].get(target,{}).get("role")!=packet["role"]:
                raise Refused("requested role differs from the registered next stage")
        if result is not None:
            return self.recover_delivery(result)
        recorded_stop(state,issue,stage)
        event=dict(schema=1,project=self.cfg["project"],issue=issue,epoch=state["epoch"],expires=int(time.time())+60)
        if isinstance(stage,tuple):
            event.update(operation=stage[0],receipt=stage[1])
        else:
            if stage not in self.cfg["targets"]:
                raise Refused("task has no eligible worker stage")
            event.update(operation="dispatch",stage=stage,target=stage,cause="director/"+packet["nonce"])
        return self.broker.apply(event,self.authority.sign(event,self.cfg["directorSigningKey"]))

    def reconcile_context(self,nonce,live):
        from .alerts import refresh_placement
        from .refill import check_dependency_wait,dependency_waits
        identity=(nonce,live["epoch"],live["owner"])
        if self.reconciled_request and self.reconciled_request[0]==identity:
            return self.reconciled_request[1]
        snapshot=self.read_resume_sources(nonce,live)
        if snapshot is None:
            return None
        sources,creations=snapshot
        for key in dependency_waits(live):
            check_dependency_wait(self,key,live["owner"],live["epoch"],force=True)
        for key,row in live.get("questions",{}).items():
            if row["state"]=="pending" and row.get("action","parent-capacity")=="parent-capacity":
                refresh_placement(self.cfg,self.store,key)
        for prior in live["actions"].values():
            if prior.get("stage")=="issue-team" and prior["status"]=="reserved":
                self.recover_delivery(prior)
                continue
            source=sources.get(str(prior["issue"]),{})
            if (prior.get("status")=="reserved" and source.get("receipt")==prior["id"]
                    and source["next"]=="recover-dispatch"):
                self.recover_delivery(prior,observation=source)
        self.reconciled_request=(identity,snapshot)
        return snapshot

    def recover_team(self,state,current,task):
        """Reconcile a team assignment whose launch never reached transport, assigning again within capacity."""
        from .herdr import find_launch
        observed=reconcile_launch(self.store,current["id"],self.cfg["machine"],
                    lambda key,parent:find_launch(key,parent,self.cfg["worktree"]))
        if observed.get("transport")=="not-sent" and observed["status"]=="reserved" and self.enabled():
            from .directions import dispatch_hold
            if dispatch_hold(state,current["issue"],task.get("stage") or "issue-team"):
                return observed
            if self.broker.capacity:
                cap,terminals=self.broker.capacity()
                from .director import occupied_issues
                if len(occupied_issues(state,terminals) | {current["issue"]})>cap:
                    return observed
            return self.assign_team(current["issue"],state)
        return observed

    def recover_repair(self,state,current):
        """Finish a repair or adopted-QA delegation whose launch never reached transport."""
        from .herdr import find_launch
        receipt=current["id"]
        observed=reconcile_launch(self.store,receipt,self.cfg["machine"],
                    lambda key,parent:find_launch(key,parent,self.cfg["worktree"]))
        if observed["status"]=="reserved" and observed.get("transport")=="not-sent" and self.enabled():
            finding=current.get("qaRejection") or current.get("deliveryRejection") or current.get("conformanceRejection")
            finding=finding or current.get("securityRejection")
            if current.get("baseMerge"):
                from .review_repair import delegate_base_merge
                delegate_base_merge(self,current["issue"])
            elif current.get("ciRejection"):
                from .review_repair import delegate_ci_repair
                delegate_ci_repair(self,current["issue"])
            elif current.get("threadRejection"):
                from .review_repair import delegate_thread_repair
                delegate_thread_repair(self,current["issue"])
            elif finding:
                from .review_repair import delegate_criterion_repair
                delegate_criterion_repair(self,current["issue"],state["actions"][finding])
            elif current.get("repairPr"):
                from .review_repair import delegate_repair
                delegate_repair(self,current["issue"],current["trainRejection"])
            else:
                from .reviewer_launch import delegate_existing_qa
                delegate_existing_qa(self,current["issue"],expected=current)
        return self.store.read()[1]["actions"][receipt]

    def recover_delivery(self, action, *, observation=None):
        """Reconcile a launch reply or finish an admitted send that never reached transport."""
        if action.get("status")!="reserved" or action.get("transport") not in {"not-sent","send-claimed"}:
            return action
        from .herdr import find_launch
        _,state=self.store.read()
        receipt=action["id"]
        current=state["actions"][receipt]
        owner=state.get("owner") or {}
        task=state.get("tasks",{}).get(str(action["issue"]),{})
        if (current["stage"]=="issue-team" and current["epoch"]==state["epoch"]
                and owner.get("machine")==self.cfg["machine"]):
            return self.recover_team(state,current,task)
        if ((current.get("repairPr") or (current.get("existingPr") and current["stage"]=="qa")) and current["status"]=="reserved"
                and owner.get("machine")==self.cfg["machine"] and current["epoch"]==state["epoch"]):
            return self.recover_repair(state,current)
        if (owner.get("machine")!=self.cfg["machine"] or current["epoch"]!=state["epoch"]
                or task.get("active")!=receipt or current["status"]!="reserved" or current["stage"] not in self.broker.executor):
            return current
        observed=reconcile_launch(self.store,receipt,self.cfg["machine"],
                    lambda key,parent:find_launch(key,parent,self.cfg["worktree"]))
        if observed["status"]!="reserved" or observed.get("transport")!="not-sent" or not self.enabled():
            return observed
        if self.cfg.get("automaticSources"):
            from .resume_sources import observe_tasks
            issue=observed["issue"]
            if observation is None:
                binding=project_binding(self.cfg["worktree"])
                observation=observe_tasks(self.cfg,binding,state,only=issue).get(str(issue),{})
            if observation.get("receipt")!=receipt or observation.get("next")!="recover-dispatch":
                return observed
        cap,live=self.broker.capacity()
        from .director import occupied_issues,teamed_issues
        occupied=occupied_issues(state,live)
        # Over its cap, the project still sends work for a team it has already seated.
        if ((len(occupied)>cap and current["issue"] not in teamed_issues(state))
                or (current["issue"] not in occupied and len(occupied)>=cap)):
            return observed
        if self.broker.check_iteration:
            self.broker.check_iteration(current["issue"])
        try:
            return send_reserved(self.store,receipt,state["epoch"],self.broker.executor[current["stage"]])
        except (CapacityFull,LaunchHeld):
            return self.store.read()[1]["actions"][receipt]

    def recover_development(self,area,issue,state,terminal):
        from .refill import recover_evidence
        task=state.get("tasks",{}).get(str(issue),{})
        source=task.get("interruptedWorker")
        if not source:
            raise Refused("Task has no interrupted developer receipt")
        nonce=str(uuid.uuid5(uuid.NAMESPACE_URL,self.cfg["project"]+"/recover/"+source))
        if task["stage"]=="recover-development":
            recover_evidence(self.cfg,self.store,source,terminal,self.enabled)
            _,state=self.store.read()
        elif not state["actions"].get(source,{}).get("interruptedEvidence") and not (area/("dispatch-"+nonce)).is_file():
            raise Refused("Task no longer awaits interrupted-work recovery")
        return self.dispatch(area,dict(issue=issue,nonce=nonce),state)

    def split_task(self,packet,owner,epoch):
        from .scope_split import route_split
        binding=project_binding(self.cfg["worktree"])
        result=route_split(self.cfg,self.store,binding,owner,epoch,packet["id"],packet["targets"])
        if result["next"]!="register-split-task":
            return result
        if self.store.read()[1].get("taskIntakePaused"):
            return dict(next="no-eligible-task",reason="new task assignments are paused")
        issue=result["issue"]
        if not self.cfg.get("automaticSources"):
            return dict(result,next="register-scope")
        queue=selection_queue(binding,date.today(),include_items=True,tracked=[issue],selected=selected_iteration(binding))
        for field in ("issues","existing"):
            queue[field]=[row for row in queue.get(field,[]) if row["issue"]==issue]
        queue["finished"]=[number for number in queue.get("finished",[]) if number==issue]
        def enabled():
            _,state=self.store.read()
            if not self.enabled() or state["owner"]!=owner or state["epoch"]!=epoch:
                raise Refused("split registration lost its owning Director")
            require_capacity(state,self.broker.capacity,issue)
            return True
        _,state=self.store.read()
        admitted=register_selected(self.cfg,self.store,binding,queue,set(map(int,state["tasks"])),epoch,enabled)
        if admitted["next"]!="dispatch":
            return dict(admitted,sourceReview=packet["id"])
        return route_split(self.cfg,self.store,binding,owner,epoch,packet["id"],packet["targets"])

    def select(self, streams, claimed, active,epoch,*,origin=None,eligible=None,required_status=None,start_group=False):
        if self.store.read()[1].get("taskIntakePaused"):
            return dict(next="no-eligible-task",reason="new task assignments are paused")
        binding = project_binding(self.cfg["worktree"])
        if binding["slug"] != self.cfg["project"]:
            raise Refused("selection checkout belongs to another project")
        if not binding["project"].get("tracker"):
            return dict(next="no-eligible-task",reason="project has no registered tracker")
        automatic = bool(self.cfg.get("automaticSources"))
        tracked = ()
        if automatic:
            _, current = self.store.read()
            tracked = set(map(int,current.get("migrationInventory",{}))) - set(claimed)
        queue = selection_queue(binding, date.today(), streams=streams, active=active,include_items=automatic,tracked=tracked,
                                selected=selected_iteration(binding))
        if eligible is not None:
            queue=dict(queue,filtered=True,issues=[r for r in queue["issues"] if r["issue"] in eligible],
                       existing=[r for r in queue.get("existing",[]) if r["issue"] in eligible],
                       finished=[n for n in queue.get("finished",[]) if n in eligible])
        if required_status is not None:
            queue=dict(queue,filtered=True,issues=[r for r in queue["issues"] if r["status"]==required_status],
                       existing=[r for r in queue.get("existing",[]) if r["status"]==required_status],finished=[])
        if self.cfg.get("automaticSources"):
            def enabled():
                _,live=self.store.read()
                if live.get("taskIntakePaused"):
                    raise LaunchHeld("new task assignments are paused")
                if not self.enabled() or live["owner"]["machine"]!=self.cfg["machine"] or live["epoch"]!=epoch:
                    raise Refused("selection lost its authorized owner or project dispatch is paused")
                issue=next(iter(eligible)) if eligible and len(eligible)==1 else None
                require_capacity(live,self.broker.capacity,issue)
                return True
            options={"origin":origin} if origin else {}
            if eligible is None and required_status is None:
                options["blockers"]=open_blockers
                options["stated"]=judge_stated_blockers
            from .description_rewrite import repairer
            options["repair"]=repairer(self.cfg,self.store,enabled,self.broker.capacity)
            if start_group and origin and eligible is None and required_status is None and self.broker.capacity is not None:
                options["capacity"]=self.broker.capacity
            if required_status=="Not Ready" and eligible and len(eligible)==1:
                options["repair_issue"]=next(iter(eligible))
            if binding["project"]["tracker"].get("requirementCoverage"):
                from .analyst import task_review
                from .coverage_wait import fenced
                # A step abandoned as stuck and started again can no longer append to the journal or read the gate as open.
                fenced_store,fenced_gate=fenced(self.store,self.enabled)
                options["coverage"]=lambda issue:task_review(self.cfg,fenced_store,binding,issue,fenced_gate,self.broker.capacity)
            own=eligible is None and required_status is None
            refused=[]
            booked=set()
            given=[]   # the seats this pass gave to queued pull requests, in the order they were given
            def answer(result=None):
                """What the pass answers: the last seat given (or the answer that starts a Task, which the caller launches), with
                the issues of the earlier seats named, and each seat said once in the log."""
                if given:
                    print("Pass seated "+", ".join(f"#{row['issue']}" for row in given),file=sys.stderr,flush=True)
                if result is not None:
                    return dict(result,also=[row["issue"] for row in given]) if given else result
                return dict(given[-1],also=[row["issue"] for row in given[:-1]]) if len(given)>1 else given[-1]
            def failed_after_seating(error,where):
                print(f"Selection after seating #{given[-1]['issue']} {where}: {fault(error)} {' '.join(str(error).split())[:200]}"
                      "; it is tried again on the next pass",file=sys.stderr,flush=True)
                return answer()
            while True:
                skipped={issue for issue,_ in refused}
                try:
                    result=past_conflicts(lambda:register_selected(self.cfg,self.store,binding,queue,frozenset(claimed)|skipped,
                                                                   epoch,enabled,**options))
                except Exception as error:
                    # A seat this pass already gave stands and is the pass's answer; what failed is said and tried on the next pass.
                    if not given:
                        raise
                    return failed_after_seating(error,"was not measured")
                if own and bookkeeping(result) and len(booked)<BOOKKEEPING_LIMIT:
                    # Recording a merge that already landed seats nobody: the pass goes on to the next answer.
                    booked.add(result["issue"])
                    claimed=frozenset(claimed)|booked
                    continue
                if own:
                    self.report_open_iterations(binding,queue,result,claimed)
                if result["next"]!="resume-existing-pr":
                    if given and result["next"]!="dispatch":
                        # Nothing more to launch: whatever the later answer says, the seats given are the pass's answer.
                        return answer()
                    break
                try:
                    assigned=self.assign_team(result["issue"],self.store.read()[1])
                except Exception as error:
                    # One existing pull request that cannot be seated never keeps the seat from the next one. A
                    # launch that failed is not a refusal, and it ends the pass no more than a refusal does.
                    soft=(isinstance(error,(Refused,RuntimeError)) and own and len(refused)<3
                          and not (isinstance(error,CapacityFull) and not self.seat_free()))
                    if soft:
                        refused.append((result["issue"],seat_failure(error)))
                        continue
                    if given:
                        return failed_after_seating(error,"could not seat #%d"%result["issue"])
                    raise
                self.free_seat(None)
                given.append(dict(next="dispatched",issue=result["issue"],receipt=assigned["id"],
                                  terminal=assigned.get("terminal"),stage=assigned["stage"]))
                try:
                    more=bool(own and self.broker.capacity and len(given)<SEATS_PER_PASS and self.seat_free()
                              and self.queued_pulls(self.store.read()[1],frozenset(claimed)|{result["issue"]}))
                except Exception as error:
                    return failed_after_seating(error,"could not look for the next queued entry")
                if more:
                    # A seat is still free and another queued pull request waits for it: it is seated in this pass too, in the
                    # queue's order. Nothing is measured for the seat that is left over; the next pass does that. Without a
                    # measured capacity there is no count of free seats, so one entry is seated and the next pass takes the rest.
                    claimed=frozenset(claimed)|{result["issue"]}
                    continue
                return answer()
            if own:
                self.free_seat(result,refused)
            return answer(result)
        result=recommend(queue, claimed, lambda issue: ready_in_checkout(binding["root"], issue))
        if eligible is None and required_status is None:
            self.report_open_iterations(binding,queue,result,claimed)
        return result

    def queued_pulls(self,state,claimed):
        """The queued existing pull requests that wait for a seat and that selection would hand out from the queue itself."""
        from .director import slot_queue
        from .owner_park import parked
        receipts=state.get("migrationInventory",{})
        return [number for number in slot_queue(state) if number not in claimed and str(number) not in state.get("tasks",{})
                and (receipts.get(str(number)) or {}).get("next")=="resume-existing-pr" and not parked(receipts.get(str(number)))]

    def seat_free(self):
        """Whether a team seat is free right now. False when that cannot be measured."""
        from .director import occupied_issues
        if not self.broker.capacity:
            return True
        try:
            cap,live=self.broker.capacity()
            return len(occupied_issues(self.store.read()[1],live))<cap
        except (Refused,OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError):
            return False

    def queue_answer(self,state,issue):
        """What a queued Task is told when it asks for the free seat: the words of the refusal, or that the seat is its own
        and its lead has not launched yet."""
        from .director import occupied_issues,require_slot
        try:
            cap,live=self.broker.capacity()
            require_slot(state,occupied_issues(state,live),cap,issue)
        except Refused as held:
            return str(held)
        except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError):
            return "waits for its turn in the slot queue"
        return self.ADMITTED

    ADMITTED="is admitted to the seat and its lead is not launched yet"

    def unlaunched_rows(self,state,rows):
        """A Task admitted to a free seat whose lead was not launched for more than two passes is named with the reason
        nothing launched it and what is done: its stranded lead is marked for replacement, so the next launch seats it."""
        passes=self.__dict__.setdefault("free_passes",{})
        held={issue for issue,reason in rows if reason==self.ADMITTED}
        for issue in [issue for issue in passes if issue not in held]:
            passes.pop(issue)
        found=[]
        for issue,reason in rows:
            if issue not in held:
                found.append((issue,reason))
                continue
            passes[issue]=passes.get(issue,0)+1
            if passes[issue]<=2:
                found.append((issue,reason))
                continue
            from .head_refusal import reason as refusal
            from .review_wait import replace_stranded,stranded_lead
            task=state.get("tasks",{}).get(str(issue)) or {}
            words=refusal(state,issue) or stranded_lead(state,str(issue),task) or "nothing recorded why its lead was not launched"
            action="its launch is asked again on the next pass and the Task behind it is offered the seat meanwhile"
            if stranded_lead(state,str(issue),task):
                from .journal import settle
                now=int(time.time())
                def mark(current,issue=str(issue)):
                    if not stranded_lead(current,issue,current["tasks"][issue]):
                        return False
                    replace_stranded(current,issue,current["tasks"][issue],now)
                if settle(self.store,mark) is not None:
                    action="its ended lead is marked for replacement now, so the next launch seats it"
            found.append((issue,f"waited more than 2 passes at a free seat with no lead launched ({words}); {action}"))
        return found

    def free_seat(self,result,refused=(),*,out=None):
        """Say once per change who was refused a team seat that is free, so an empty seat is never silent."""
        line=None
        if result is not None and result.get("next") not in {"dispatch","dispatched"}:
            from .director import slot_queue
            _,state=self.store.read()
            if self.seat_free():
                tried={issue for issue,_ in refused}
                rows=[*refused,*((issue,self.queue_answer(state,issue)) for issue in slot_queue(state) if issue not in tried)]
                rows=self.unlaunched_rows(state,rows)
                answer=f"selection answered {result.get('next')}"+(f" ({result['reason']})" if result.get("reason") else "")
                line="Seat free, nobody admitted: "+("; ".join(f"#{issue} {reason}" for issue,reason in rows)+"; " if rows else "")+answer
        if line!=getattr(self,"free_seat_line",None):
            self.free_seat_line=line
            if line:
                print(line,file=out or sys.stderr,flush=True)

    def report_open_iterations(self,binding,queue,result,claimed):
        """Say once which Tasks keep an earlier iteration open when selection moved on to a later one."""
        earlier=queue.get("earlier")
        if not earlier:
            return
        seen=(result.get("issue"),[(group["iteration"],[(task["issue"],task["status"],task["issue"] in claimed)
                                                         for task in group["tasks"]]) for group in earlier])
        if seen==getattr(self,"open_iterations",None):
            return
        self.open_iterations=seen
        def gaps(issue):
            try:
                return [gap["reason"] for gap in task_readiness(binding["root"],issue,assign=lambda *_:False,ancestors=True)["gaps"]]
            except (Refused,OSError,subprocess.SubprocessError) as error:
                return [str(error) or "readiness could not be measured"]
        from .scope_intake import passed_over
        for line in open_iteration_report(earlier,result.get("issue"),claimed,gaps,waits=passed_over(binding),result=result):
            print(line,file=sys.stderr,flush=True)

    def next_task(self, packet, state):
        if state.get("taskIntakePaused"):
            return dict(next="no-eligible-task",reason="new task assignments are paused")
        tasks = state.get("tasks", {})
        landed = frozenset(map(int,state.get("landedTasks",{})))
        claimed = frozenset(map(int, tasks)) | landed
        active = frozenset(int(issue) for issue,task in tasks.items()
                           if int(issue) not in landed and task["stage"] not in {"complete","done"})
        identity = (state["epoch"], claimed, active)
        if self.selection:
            nonce, initial, future = self.selection
            if not future.done():
                return None
            self.selection = None
            if nonce == packet["nonce"]:
                try:
                    result=future.result()
                    registered = (result.get("next")=="dispatch" and
                                  tasks.get(str(result["issue"]),{}).get("scope_evidence")==result["scope"])
                    imported = result.get("next")=="imported-merge" and result["issue"] in landed
                    if initial!=identity and not (initial[0]==identity[0] and (registered or imported)):
                        return dict(next="refresh-selection", reason="project work changed during selection")
                    return result
                except CapacityFull:
                    return dict(next="no-eligible-task",reason="project issue cap reached")
                except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError) as error:
                    raise Refused("task selection measurement unavailable") from error
        try:
            require_capacity(state, self.broker.capacity)
        except CapacityFull:
            return dict(next="no-eligible-task",reason="project issue cap reached")
        future = self.pool.submit(self.select, tuple(packet["streams"]), claimed, active,state["epoch"])
        self.selection = packet["nonce"], identity, future
        return None

    def poll(self):
        now = time.monotonic()
        if now < self.next_scan:
            return
        self.next_scan = now + 1
        from .issue_team import service
        if self.cfg.get("checkoutRoot") and (self.team_future is None or self.team_future.done()):
            if self.team_future and self.team_future.exception():
                print("Issue mailbox polling failed",fault(self.team_future.exception()),where(self.team_future.exception()),file=sys.stderr,flush=True)
            self.team_future=self.team_pool.submit(service,self)
        try:
            self.scheduled_bootstrap(time.time())
        except (Refused,RuntimeError,OSError,ValueError,KeyError,subprocess.SubprocessError) as error:
            print("Director bootstrap observation pending",fault(error),where(error),file=sys.stderr,flush=True)
        parent = Path(self.cfg["witness"]).parent
        for area in parent.glob(self.prefix + "*"):
            try:
                self.process(area)
            except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as error:
                words=("Director request pending",fault(error),where(error))
                if words!=getattr(self,"request_words",None):
                    # The same failure is met on every pass: it is said once, with what it says.
                    self.request_words=words
                    print(*words,file=sys.stderr,flush=True)

    def process(self, area):
        call = self.receive(area)
        if call is None:
            return
        packet, operation = call.packet, call.operation
        try:
            if not self.reconcile_before(call):
                return
            result = getattr(self, self.OPERATIONS.get(operation, "operate_signed"))(area, call)
            if result is NO_REPLY:
                return
            reply = dict(nonce=packet["nonce"], accepted=True, result=result)
        except LaunchHeld as hold:
            reply = dict(nonce=packet["nonce"], accepted=False,
                         stop=dict(issue=packet.get("issue"),next="await-project-admission",reason=str(hold)))
        except (BudgetExhausted, ReviewStopped) as error:
            _, current = self.store.read()
            detail = stop_guidance(current, packet["issue"]) or {
                "issue": packet["issue"], "stage": current["tasks"][str(packet["issue"])]["stage"],
                "next": "route-owner-decision"}
            from .owner_stop import spent_correction
            task = current.get("tasks",{}).get(str(packet["issue"])) or {}
            if isinstance(error,BudgetExhausted) and task and spent_correction(current,packet["issue"],task):
                # The step the guidance names is the one refused: say so, and say what happens instead.
                detail = dict(detail,next="route-owner-decision")
                detail["reason"] = ("Development has no turn left for this correction. The Governor rules on the open "
                                    "finding and the process carries the ruling out; do not dispatch again.")
            detail.setdefault("reason","The broker refused this dispatch: "+str(error)+".")
            reply = dict(nonce=packet["nonce"], accepted=False, stop=detail)
        except Refused as error:
            reply = dict(nonce=packet["nonce"], accepted=False, reason=" ".join(str(error).split())[:300])
            if operation=="split-review" and call.state.get("owner")==self.owner(call):
                reply["stop"]=dict(issue=call.state["actions"].get(packet["id"],{}).get("issue"),
                                   next="correct-split",sourceReview=packet["id"],reason=str(error))
        self.publish_reply(call, reply)

    def receive(self, area):
        """The unanswered request from the registered Director terminal, or None when there is nothing to answer."""
        try:
            packet = request_at(area / "requests/request")
        except FileNotFoundError:
            return None
        response = area / "replies/response"
        ticket = response.parent / packet["nonce"]
        previous_nonce = json.loads(response.read_bytes())["nonce"] if response.exists() else None
        if previous_nonce == packet["nonce"]:
            return None
        if ticket.is_file():
            self.publish_current(ticket, response, previous_nonce)
            return None
        # A request follows what the Director has just seen, often another process's write a moment ago, which a
        # read this process is sharing may not hold yet. The journal is observed now for each unanswered request.
        fresh = getattr(type(self.store), "read_fresh", None)
        tip, state = fresh(self.store) if fresh else self.store.read()
        launch = (state or {}).get("directorLaunch", {})
        receipt = area.name[len(self.prefix):]
        if (launch.get("id") != receipt or launch.get("machine") != self.cfg["machine"]
                or launch.get("state") != "launched"):
            return None
        terminal = find_director(receipt, self.cfg["worktree"])
        if not terminal or launch["terminal"] != terminal:
            raise Refused("Director mailbox requires the registered live terminal")
        if launch.get("caller"):
            from .director import caller_identity
            from .herdr import verify_director_session
            if caller_identity(verify_director_session(terminal,self.cfg["worktree"]))!=launch["caller"]:
                raise Refused("Director request belongs to a previous caller session")
        operation = packet["operation"]
        if operation=="dispatch-role":
            operation="dispatch"
        if operation=="amend-plan-scope":
            raise Refused("a plan scope decision belongs to the Task's lead, from its own session")
        if operation == "start" and launch.get("startedAtMs") and state["owner"] == {"machine": self.cfg["machine"], "terminal": terminal}:
            operation = "resume"
        return DirectorCall(packet, operation, response, ticket, previous_nonce, tip, state, terminal)

    def owner(self, call):
        return dict(machine=self.cfg["machine"],terminal=call.terminal)

    def require_owner(self, call, message):
        if call.state["owner"] != self.owner(call):
            raise Refused(message)

    def reconcile_before(self, call):
        """Measure project sources before an operation that depends on them; False while that measurement is pending."""
        operation, packet, state = call.operation, call.packet, call.state
        if not (self.cfg.get("automaticSources") and not (operation=="next" and state.get("taskIntakePaused")) and operation in
                {"resume","dispatch","recover-development","next","accept-review","split-review","permit-review"}):
            return True
        if state.get("owner")!=self.owner(call):
            raise Refused("Director reconciliation requires current ownership")
        call.snapshot=self.reconcile_context(packet["nonce"],state)
        if call.snapshot is None:
            return False
        previous=state
        call.tip,call.state=self.store.read()
        if call.state["owner"]!=previous["owner"] or call.state["epoch"]!=previous["epoch"]:
            raise Refused("Director ownership changed during recovery")
        if operation in {"dispatch","recover-development"}:
            measured=call.snapshot[0].get(str(packet["issue"]))
            if measured and measured["next"] not in {"recover-dispatch","observe-worker","resume-verified-task"}:
                raise LaunchHeld(f"Task #{packet['issue']} requires {measured['next']} before dispatch.")
        return True

    OPERATIONS = {"pause-intake":"operate_intake","resume-intake":"operate_intake","intake-status":"operate_intake",
                  "session":"operate_session","coaching-report":"operate_coaching","ack-coaching":"operate_coaching",
                  "sessions":"operate_sessions","reap-session":"operate_reap","cleanup-candidates":"operate_cleanup",
                  "archive-session":"operate_archive","next":"operate_next","split-review":"operate_tracker",
                  "blockers":"operate_tracker","completion-evidence":"operate_tracker","accept-review":"operate_accept_review",
                  "permit-review":"operate_permit_review","review-evidence":"operate_review_evidence",
                  "direction":"operate_direction","directions":"operate_direction","ruling":"operate_ruling",
                  "answer":"operate_answer","dispatch":"operate_dispatch","recover-development":"operate_dispatch"}

    def operate_intake(self, area, call):
        from .dispatch import check_epoch
        from .journal import Conflict
        operation=call.operation
        owner=self.owner(call)
        epoch=call.state["epoch"]
        for attempt in range(8):
            check_epoch(call.state,epoch)
            if call.state["owner"]!=owner:
                raise Refused("task intake belongs to the owning Director")
            paused=call.state.get("taskIntakePaused",False)
            if operation=="intake-status" or paused==(operation=="pause-intake"):
                break
            paused=operation=="pause-intake"
            call.state["taskIntakePaused"]=paused
            try:
                self.store.append(call.tip,call.state)
                break
            except Conflict:
                if attempt==7:
                    raise
                call.tip,call.state=self.store.read()
        return dict(project=self.cfg["project"],taskIntakePaused=paused)

    def operate_session(self, area, call):
        from .herdr import owned_session
        return owned_session(self.cfg,call.state,self.owner(call),call.packet["id"])

    def operate_coaching(self, area, call):
        from .coaching import director_report
        return director_report(self.cfg,self.store,self.owner(call),
                               call.packet["id"],acknowledge=call.operation=="ack-coaching")

    def operate_sessions(self, area, call):
        state=call.state
        if state["owner"]!=self.owner(call) or state.get("retirement"):
            raise Refused("session inventory requires current ownership")
        cap,live=(self.inventory_capacity or self.broker.capacity)()
        from .director import occupied_issues
        return dict(live=len(occupied_issues(state,live)),cap=cap,workers=len(live))

    def operate_reap(self, area, call):
        from .guard_sessions import reap_worker
        if not self.enabled():
            raise Refused("project dispatch is paused")
        return reap_worker(self.cfg,self.store,self.owner(call),call.packet["id"],enabled=self.enabled)

    def operate_cleanup(self, area, call):
        from .guard_sessions import cleanup_candidates
        return cleanup_candidates(self.cfg,call.state,self.owner(call))

    def operate_archive(self, area, call):
        from .herdr import archive_session
        if not self.enabled():
            raise Refused("project dispatch is paused")
        return archive_session(self.cfg,self.store,self.owner(call),call.packet["id"])

    def operate_next(self, area, call):
        self.require_owner(call,"selection requires current ownership")
        result = self.next_task(call.packet,call.state)
        return NO_REPLY if result is None else result

    def operate_tracker(self, area, call):
        operation, packet, state = call.operation, call.packet, call.state
        owner=self.owner(call)
        self.require_owner(call,"tracker operation belongs to the active Director")
        if self.tracker_request is None:
            self.tracker_request=(packet["nonce"],self.submit_tracker(call,owner))
        nonce,future=self.tracker_request
        if not future.done():
            return NO_REPLY
        self.tracker_request=None
        if nonce!=packet["nonce"]:
            return NO_REPLY
        result=future.result()
        if operation=="blockers":
            from .refill import acknowledge_dependencies
            acknowledge_dependencies(self.store,owner,state["epoch"],result)
        return result

    def submit_tracker(self, call, owner):
        operation, packet, state = call.operation, call.packet, call.state
        if operation=="split-review":
            return self.pool.submit(self.split_task,packet,owner,state["epoch"])
        from .blockers import dependency_graph
        binding=project_binding(self.cfg["worktree"])
        if binding["slug"]!=self.cfg["project"]:
            raise Refused("tracker report belongs to another project")
        if operation=="completion-evidence":
            from .task_completion import completion_evidence
            return self.pool.submit(completion_evidence,binding,state,packet["issue"],cfg=self.cfg)
        return self.pool.submit(dependency_graph,binding,packet["issue"])

    def operate_accept_review(self, area, call):
        from .reviews import accept_scope_review
        return accept_scope_review(self.store,self.owner(call),call.state["epoch"],call.packet["id"])

    def operate_permit_review(self, area, call):
        state, packet = call.state, call.packet
        if state["owner"]!=self.owner(call) or not self.enabled():
            raise Refused("a native review exception requires the active project Director")
        fd=os.open(area/"requests"/("review-"+packet["id"]),os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW)
        with os.fdopen(fd,"rb") as stream:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise Refused("expected a regular review decision file")
            raw=stream.read(16385)
        if len(raw)>16384 or hashlib.sha256(raw).hexdigest()!=packet["id"]:
            raise Refused("Director review decision differs from the submitted bytes")
        decision=json.loads(raw)
        if not isinstance(decision,dict) or set(decision)!={"subject","source","reason","expires"}:
            raise Refused("specify the measured review subject, source, reason and expiry")
        event=dict(decision,schema=1,project=self.cfg["project"],operation="issue-review-permit",epoch=state["epoch"])
        return self.broker.apply(event,self.authority.sign(event,self.cfg["directorSigningKey"]))

    def operate_review_evidence(self, area, call):
        from .plan_history import progress
        from .reviews import stopped_review_case
        from .worker_receipts import action_area,source_for
        state=call.state
        self.require_owner(call,"review evidence requires current project ownership")
        issue=call.packet["issue"]
        adopted=state.get("migrationInventory",{}).get(str(issue),{})
        if not adopted and str(issue) not in state.get("tasks",{}) and str(issue) not in state.get("planHistory",{}):
            raise Refused("unknown task")
        def finding(action):
            return action_area(self.cfg,action["id"])/("finding-"+action["finding"])
        result=(stopped_review_case(self.cfg,state,issue,finding,source_for,inspect=True)
                if str(issue) in state.get("tasks",{}) else None)
        history=progress(state,issue)
        result=self.assigned_review(state,issue) or result
        if result is None and adopted.get("pr"):
            result=self.adopted_review(state,issue,adopted,history)
        if result is None and not history["turnsUsed"]:
            raise Refused("task has no current stopped review")
        stop=state.get("tasks",{}).get(str(issue),{}).get("reviewStop",{})
        if result is None or stop.get("stage")=="plan":
            result=dict(result or {"issue":issue},planReview=history)
        return result

    def assigned_review(self, state, issue):
        """The current review assignment awaiting a verdict for the task, or None."""
        from .reviews import current_assignment,last_authoritative_review
        from .worker_receipts import load_review
        for receipt,row in state.get("reviewAssignments",{}).items():
            if row["issue"]==issue and not row["finding"] and current_assignment(state,receipt):
                action=state["actions"][receipt]
                return dict(issue=issue,assignment=row,disposition=action["disposition"],
                            observation=action.get("missingVerdict"),ordinal=action["ordinal"],
                            previousVerdict=last_authoritative_review(state,action,lambda prior:load_review(self.cfg,prior)))
        return None

    def adopted_review(self, state, issue, adopted, history):
        """The measured review evidence of an adopted pull request."""
        from .directions import effective
        rows=[{k:a[k] for k in ("id","stage","reviewStage","status","disposition","assessment","inputHead","subject")
               if k in a} for a in state["actions"].values() if a["issue"]==issue and
              a["stage"] in {"qa","conformance","native-review","delivery-review"}]
        for review in rows:
            action=state["actions"][review["id"]]
            if action.get("existingPr")==adopted["pr"] and review["stage"]=="qa" and review.get("assessment"):
                review["report"]=json.loads(read_plan(Path(self.cfg["witness"]).with_suffix(".qa-evidence"),
                                                      review["assessment"]))
        return dict(issue=issue,pr=adopted["pr"],observedHead=adopted["head"],reviews=rows,
                    directions=effective(self.cfg,state,issue,"conformance"),planReview=history)

    def operate_direction(self, area, call):
        from .directions import direction_page,direction_text
        state, packet = call.state, call.packet
        self.require_owner(call,"direction readback requires current project ownership")
        if call.operation=="directions":
            return direction_page(state,packet["after"])
        row=state.get("directions",{}).get(packet["id"])
        if row is not None:
            return direction_text(self.cfg,row)
        if packet["id"] not in state.get("instructionConflicts",{}):
            raise Refused("unknown owner direction")
        return json.loads(read_plan(Path(self.cfg["witness"]).with_suffix(".directions"),packet["id"]))

    def operate_ruling(self, area, call):
        self.require_owner(call,"Governor readback requires current project ownership")
        return read_case(call.state,call.packet["id"],self.cfg["governorEvidence"],self.authority)

    def operate_answer(self, area, call):
        packet=call.packet
        self.require_owner(call,"answer requires current project ownership")
        question = call.state.get("questions",{}).get(packet["id"],{})
        if question.get("state") != "answered":
            raise Refused("no correlated owner reply")
        archive = Path(self.cfg["witness"]).with_suffix(".alerts")
        return dict(id=packet["id"],issue=question["issue"],answer=read_plan(archive,question["answer"]).decode(),
                    applied=question.get("applied",False))

    def operate_dispatch(self, area, call):
        self.require_owner(call,"dispatch requires current ownership")
        if call.operation=="recover-development":
            return self.recover_development(area,call.packet["issue"],call.state,call.terminal)
        return self.dispatch(area,call.packet,call.state)

    def operate_signed(self, area, call):
        """Apply the Director's own signed event to the broker (start, resume and the remaining state changes)."""
        operation, packet, state = call.operation, call.packet, call.state
        event = dict(schema=1, operation=operation, project=self.cfg["project"],
                     machine=self.cfg["machine"], terminal=call.terminal)
        if operation == "start":
            event.update(revision=call.tip, expires=int(time.time()) + 60)
        else:
            event.update(epoch=state["epoch"])
        signature=self.authority.sign(event,self.cfg["directorSigningKey"])
        result=self.broker.apply(event,signature)
        if packet["operation"]=="start" and self.on_start:
            self.on_start(self.store.read()[1])
        if operation=="resume" and call.snapshot is not None:
            sources,creations=call.snapshot
            if sources:
                result["brief"]["sourceReadback"]={key:sources[key] for key in list(sources)[:5]}
                result["brief"]["sourceReadbackCount"]=len(sources)
            if creations:
                result["brief"]["creationReadback"]={key:creations[key] for key in list(creations)[:5]}
        if packet["operation"]=="start" and self.cfg.get("automaticSources"):
            return self.attach_bootstrap(area,result)
        return result

    def attach_bootstrap(self, area, result):
        """Attach the saved bootstrap action to a start reply, or begin or collect its computation."""
        saved=result["brief"].pop("director_bootstrap",{})
        if saved.get("epoch")==result["brief"]["epoch"] and "action" in saved and not released_hold(saved,self.enabled):
            result["bootstrap"]=saved
            return result
        if self.boot_future is None:
            self.boot_future=self.pool.submit(first_action,self,area,result["brief"]["owner"],result["brief"]["epoch"])
        elif self.boot_future.done():
            self.collect_bootstrap()
        return NO_REPLY

    def publish_reply(self, call, reply):
        response, ticket = call.response, call.ticket
        with tempfile.NamedTemporaryFile(dir=response.parent, delete=False) as out:
            temp = Path(out.name)
            try:
                out.write(json.dumps(reply).encode())
                out.flush()
                os.fchmod(out.fileno(), 0o444)
                os.fsync(out.fileno())
                os.replace(temp, ticket)
                self.publish_current(ticket, response, call.previous)
            finally:
                temp.unlink(missing_ok=True)

    @staticmethod
    def publish_current(ticket, response, previous):
        # Unique names remain visible to running containers across broker restarts.
        # Keep the shared name for clients already pinned to an earlier release.
        alias = response.parent / (".current-" + str(uuid.uuid4()))
        try:
            os.link(ticket, alias)
            os.replace(alias, response)
        finally:
            alias.unlink(missing_ok=True)
        if previous and re.fullmatch(r"[a-f0-9-]{36}", previous):
            (response.parent / previous).unlink(missing_ok=True)
