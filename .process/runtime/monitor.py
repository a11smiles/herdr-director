"""Coalesce repeated observations into durable incidents; observations alone never dispatch work."""

import hashlib
import json
import time
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

from .dispatch import Refused
from .effects import reconcile_launch,send_reserved
from .journal import Conflict,settle, turns
from .herdr import find_launch,terminal_identity
from .seat_yield import fault


def observe(previous, *, project, task, kind, evidence, owner, wake):
    if kind not in {
        "stall",
        "budget",
        "rate-limit",
        "dependency",
        "uncertain-delivery",
    }:
        raise Refused("unknown monitored condition")
    if not owner or not wake or not evidence or type(task) is not int or task <= 0:
        raise Refused("incident needs an owner, wake condition and evidence")
    key = hashlib.sha256(
        json.dumps([project, task, kind], separators=(",", ":")).encode()
    ).hexdigest()
    record = {
        "id": key,
        "project": project,
        "task": task,
        "kind": kind,
        "evidence": evidence,
        "owner": owner,
        "wake": wake,
    }
    return record, previous.get(key) != record


# A project that sets no deadline has the one every assignment has: its worker's launch is read back from Herdr after it.
ACK_DEADLINE=1800


def reconcile_ack(cfg,store,action_id,enabled,send,*,find=find_launch,now=time.time):
    _,state=store.read()
    owner=(state or {}).get("owner") or {}
    if owner.get("machine")!=cfg["machine"] or state["project"]!=cfg["project"] or state.get("retirement"):
        return
    row=state["actions"][action_id]
    if row["status"] not in {"reserved","launched"} or row["epoch"]!=state["epoch"]:
        return
    deadline=cfg.get("acknowledgmentDeadlineSeconds") or ACK_DEADLINE
    started=row.get("reservedAt",row.get("firstObservedAt"))
    if started is None:
        # A historical reservation has no trustworthy send time or retry right.
        def first_seen(live):
            current=live["actions"][action_id]
            if (live["owner"]!=owner or live["epoch"]!=state["epoch"] or live.get("retirement")
                    or current["status"] not in {"reserved","launched"} or "firstObservedAt" in current):
                return False
            current["firstObservedAt"]=int(now())
        settle(store,first_seen)
        return
    if now()<started+deadline:
        return
    readable=True
    try:
        from .worker_receipts import action_area
        attached=(not row.get("architectRequest",{}).get("selfStage") or
                  (action_area(cfg,action_id)/"attached-in-lead").is_file())
        terminal=find(*terminal_identity(state,action_id),cfg["worktree"]) if attached else None
    except (ValueError,RuntimeError,OSError,subprocess.SubprocessError):
        terminal=None
        readable=False
    if terminal:
        if row.get("terminal") and terminal!=row["terminal"]:
            readable=False
        else:
            reconcile_launch(store,action_id,cfg["machine"],lambda *_:terminal)
    task=state.get("tasks",{}).get(str(row["issue"]),{})
    if (readable and not terminal and row["status"]=="reserved" and row.get("transport")=="not-sent"
            and task.get("active")==action_id and enabled() and row["stage"] in send):
        def deliver_current(action):
            _,live=store.read()
            if (not enabled() or live["owner"]!=owner or live["epoch"]!=state["epoch"]
                    or live["tasks"][str(action["issue"])].get("active")!=action_id):
                raise Refused("worker recovery authorization changed")
            return send[action["stage"]](action)
        send_reserved(store,action_id,state["epoch"],deliver_current)
        return
    for _ in range(8):
        tip,live=store.read()
        current=live["actions"][action_id]
        if (live["owner"]!=owner or live["epoch"]!=state["epoch"] or live.get("retirement")
                or current["status"] not in {"reserved","launched"}):
            return
        observation=dict(next="await-fresh-worker-ack",terminal=terminal,inventoryVerified=readable)
        if current.get("unconfirmed")==observation:
            return
        current["unconfirmed"]=observation
        try:
            store.append(tip,live)
            return
        except Conflict:
            continue
    raise Conflict("worker acknowledgment reconciliation changed")


def request_qa_result(terminal):
    subprocess.run(["hc","send",terminal,"Your observed QA test exited. Submit its scoped QA result through process-worker."],
                   stdin=subprocess.DEVNULL,capture_output=True,timeout=15,check=True)


def active_rate_owner(cfg,state,receipt):
    action = (state or {}).get("actions",{}).get(receipt)
    return (action and state["project"] == cfg["project"] and not state.get("retirement")
            and (state.get("owner") or {}).get("machine") == cfg["machine"]
            and state["epoch"] == action["epoch"] and action["status"] == "acknowledged")


def retain_rate_hold(cfg,store,area,receipt,path):
    from .incidental import signed_report
    request,digest,raw = signed_report(area,receipt,path,"rate-limit")
    hold = json.loads(raw)
    if (not isinstance(hold,dict) or set(hold) != {"bucket","wakeAt"} or hold["bucket"] not in ("graphql","rest")
            or type(hold["wakeAt"]) is not int or not 0 < hold["wakeAt"] <= 2**53-1):
        raise Refused("invalid tracker hold")
    for _ in range(8):
        tip,state = store.read()
        if not active_rate_owner(cfg,state,receipt):
            raise Refused("tracker hold requires its current worker")
        action = state["actions"][receipt]
        expected = dict(schema=1,operation="rate-limit",project=state["project"],epoch=state["epoch"],
                        issue=action["issue"],stage=action["stage"],cause=receipt,target=digest)
        expires = request.get("expires")
        if type(expires) is not int or request != dict(expected,expires=expires):
            raise Refused("tracker hold differs from the assigned receipt")
        holds = action.setdefault("rateHolds",{})
        if digest in holds:
            return
        if expires <= time.time():
            raise Refused("tracker hold signature expired")
        holds[digest] = dict(hold,observedAt=int(time.time()))
        try:
            store.append(tip,state)
            return
        except Conflict:
            continue
    raise Conflict("tracker hold changed during receipt collection")


def release_rate_holds(cfg,store,receipt,enabled,now):
    from .worker_receipts import action_area,publish_grant_reply
    for _ in range(8):
        tip,state = store.read()
        if not active_rate_owner(cfg,state,receipt) or not enabled():
            return
        due = {k:h for k,h in state["actions"][receipt].get("rateHolds",{}).items() if h["wakeAt"] <= now}
        if any("releasedAt" not in hold for hold in due.values()):
            for hold in due.values():
                hold.setdefault("releasedAt",now)
            try:
                store.append(tip,state)
            except Conflict:
                continue
        for digest,hold in due.items():
            path = action_area(cfg,receipt)/"grant"/("wake-"+digest+".json")
            if not path.exists() and enabled():
                publish_grant_reply(path,dict(receipt=receipt,request=digest,wakeAt=hold["wakeAt"]))
        return
    raise Conflict("tracker release changed during broker reconciliation")


def observe_missing_verdict(cfg,store,receipt,enabled,*,read=None,clock=None,probe=None):
    from .herdr import launch_info
    from .reviews import assign_review
    from .worker_receipts import action_area
    clock=clock or time.time
    _,snapshot=store.read()
    owner=snapshot.get("owner") or {}
    row=snapshot["actions"][receipt]
    def pending(state):
        action=state["actions"][receipt]
        return (enabled() and owner.get("machine")==cfg["machine"] and state["owner"]==owner
                and state["epoch"]==row["epoch"] and not state.get("retirement")
                and row["stage"] in {"plan","conformance","qa"} and action["status"] in {"launched","acknowledged"}
                and (state.get("tasks",{}).get(str(row["issue"]),{}).get("active")==receipt
                     or (row.get("existingPr") and row["stage"]=="qa" and
                         state.get("stages",{}).get(f"{row['issue']}/qa",[])[-1:]==[receipt])))
    if not pending(snapshot):
        return
    area=action_area(cfg,receipt)
    def awaiting():
        return (area/"grant").is_dir() and (area/"outbox").is_dir() and not (area/"outbox/settle.json").exists()
    if not awaiting():
        return
    info=(read or launch_info)(*terminal_identity(snapshot,receipt),cfg["worktree"])
    if not info:
        # Herdr holds no terminal for this acknowledged adopted-PR QA: its worker is gone and cannot report.
        if row.get("existingPr") and row["stage"]=="qa" and row["status"]=="acknowledged":
            return release_absent_qa(cfg,store,receipt,pending,awaiting,clock)
        return
    if info.get("address")!=row["terminal"]:
        return
    stopped_test=None
    if row["stage"]=="qa" and info.get("state")=="live":
        from .qa_progress import command_state
        interval=cfg.get("acknowledgmentDeadlineSeconds") or 1800
        progress=row.get("qaProgress") or {}
        now=int(clock())
        if now<progress.get("checkAt",row.get("reservedAt",0)+interval):
            return
        request=row.get("architectRequest",{})
        lead=request.get("lead") if request.get("selfStage")=="qa" else None
        observation=(probe(cfg,receipt,progress.get("test")) if probe else
                     command_state(cfg,receipt,progress.get("test"),lead=lead))
        if observation["state"]=="unknown":
            return
        subject={k:observation[k] for k in ("run","pid","container")}
        if observation["state"]=="running" or progress.get("state")!="collect-report":
            next_state="verified-test" if observation["state"]=="running" else "collect-report"
            def progressed(current):
                if not pending(current) or current["actions"][receipt].get("qaProgress",{})!=progress or not awaiting():
                    return False
                current["actions"][receipt]["qaProgress"]=dict(state=next_state,test=subject,checkAt=now+interval,
                                                                owner=row["terminal"],escalationOwner=owner)
            if settle(store,progressed) is None:
                return
            if next_state=="collect-report":
                request_qa_result(row["terminal"])
            return
        stopped_test=subject
    elif info.get("state")!="finished":
        return
    for _ in range(8):
        tip,state=store.read()
        if not pending(state) or not awaiting():
            return
        action=state["actions"][receipt]
        action.update(status="settled",disposition="referred-to-owner",settledAt=int(clock()),
                      missingVerdict=dict(terminal=row["terminal"],exitCode=info.get("exit_code"),priorStatus=action["status"]))
        if stopped_test:
            action["missingVerdict"]["exitedTest"]=stopped_test
        if not row.get("existingPr"):
            state["tasks"][str(row["issue"])].update(stage="owner-decision",active=None)
        assignment=assign_review(state,action,cfg.get("acknowledgmentDeadlineSeconds") or 1800)
        try:
            store.append(tip,state)
            return assignment
        except Conflict:
            continue
    raise Conflict("review terminal readback changed")


GONE_REVIEWS=("security","delivery-review")


def end_gone_review(cfg,store,receipt,enabled,memory,*,read=None,clock=time.time,wait=120):
    """End a security or delivery review whose worker terminal finished or no longer exists and left no verdict. It
    is acted on only when two passes at least `wait` seconds apart find it so. True when the turn was ended."""
    from .herdr import launch_info
    from .idle_worker import end_turn
    from .worker_receipts import action_area
    _,state=store.read()
    row=state["actions"][receipt]
    owner=state.get("owner") or {}
    def out(live):
        action=live["actions"][receipt]
        return (enabled() and owner.get("machine")==cfg["machine"] and live["owner"]==owner and live["epoch"]==action["epoch"]
                and not live.get("retirement") and action["stage"] in GONE_REVIEWS and action["status"] in {"launched","acknowledged"}
                and action.get("terminal") and not action.get("architectRequest",{}).get("selfStage"))
    area=action_area(cfg,receipt)
    if not out(state) or (area/"outbox/settle.json").exists() or (area/"received-settle").exists():
        memory.pop(receipt,None)
        return False
    info=(read or launch_info)(*terminal_identity(state,receipt),cfg["worktree"])
    if info and (info.get("address")!=row["terminal"] or info.get("state")!="finished"):
        memory.pop(receipt,None)
        return False
    now=int(clock())
    first=memory.setdefault(receipt,now)
    if now-first<wait:
        return False
    for _ in range(8):
        tip,live=store.read()
        if not out(live):
            return False
        end_turn(live,live["actions"][receipt],now,False)
        live["actions"][receipt]["idleClosed"]["workerGone"]="finished" if info else "absent"
        try:
            store.append(tip,live)
            memory.pop(receipt,None)
            return True
        except Conflict:
            continue
    raise Conflict("review terminal readback changed")


SILENT_AFTER=300


def end_silent_analyst(cfg,store,receipt,enabled,memory,*,read=None,clock=time.time,wait=120,run=subprocess.run):
    """End a Question analyst's turn whose session stopped, or whose terminal is gone, with no result received. The
    result that counts is the one the worker settled through its signed outbox: with that present nothing is ended.
    The turn is not counted, and the Question's assessment is given again once. True when the turn was ended."""
    from .herdr import launch_info
    from .worker_receipts import action_area,release_worker_grant
    _,state=store.read()
    row=state["actions"][receipt]
    owner=state.get("owner") or {}
    def out(live):
        action=live["actions"][receipt]
        return (enabled() and owner.get("machine")==cfg["machine"] and live["owner"]==owner and live["epoch"]==action["epoch"]
                and not live.get("retirement") and action["stage"] in ("question-sweep","requirement-acceptance")
                and action["status"] in {"launched","acknowledged"} and action.get("terminal"))
    area=action_area(cfg,receipt)
    if not out(state) or (area/"outbox/settle.json").exists() or (area/"received-settle").exists():
        memory.pop(receipt,None)
        return False
    info=(read or launch_info)(*terminal_identity(state,receipt),cfg["worktree"])
    now=int(clock())
    if info and info.get("address")!=row["terminal"]:
        memory.pop(receipt,None)
        return False
    if info and info.get("state")=="live":
        from .idle_worker import IDLE
        if (info.get("status") or {}).get("state") not in IDLE:
            memory.pop(receipt,None)
            return False
        since=max(int(info.get("status_ms") or 0)//1000,int(row.get("acknowledgedAt") or row.get("sendClaimedAt") or row.get("reservedAt") or 0))
        if now-since<SILENT_AFTER:
            return False
    else:
        if now-memory.setdefault(receipt,now)<wait:
            return False
    for _ in range(8):
        tip,live=store.read()
        if not out(live):
            return False
        action=live["actions"][receipt]
        action.update(status="settled",disposition="interrupted",settledAt=now,voided=True,
                      idleClosed=dict(terminal=action["terminal"],reminders=0,at=now,toolOutage=False,silentAnalyst=True,
                                      workerGone=("live" if info and info.get("state")=="live" else "finished" if info else "absent")))
        try:
            store.append(tip,live)
            break
        except Conflict:
            continue
    else:
        raise Conflict("analyst terminal readback changed")
    memory.pop(receipt,None)
    # The session is closed after the journal says so: a late settle from it is no longer accepted.
    if info and info.get("state")=="live":
        run(["hc","kill",row["terminal"]],text=True,capture_output=True,timeout=15)
    release_worker_grant(area,cfg["project"],receipt)
    return True


def release_absent_qa(cfg,store,receipt,pending,awaiting,clock):
    """Close an adopted-PR QA turn whose worker terminal no longer exists, so the same evidence can be assigned again."""
    from .worker_receipts import action_area
    for _ in range(8):
        tip,state=store.read()
        if not pending(state) or not awaiting():
            return
        action=state["actions"][receipt]
        action.update(status="settled",disposition="interrupted",settledAt=int(clock()),
                      missingVerdict=dict(terminal=action["terminal"],absent=True,priorStatus=action["status"]))
        from .workflow import restore_recheck
        restore_recheck(state,action)
        try:
            store.append(tip,state)
        except Conflict:
            continue
        (action_area(cfg,receipt)/"grant/key").unlink(missing_ok=True)
        return
    raise Conflict("QA terminal readback changed")


UNSENT_GRACE=600


def release_lost_send(cfg,store,receipt,*,find=find_launch,clock=time.time,grace=300,unsent=UNSENT_GRACE):
    """Close a launch that was claimed but never reached Herdr, so it is sent again. A send that failed with anything
    but a refused executable leaves its row reserved with the send claimed and no terminal: nothing else ends that.
    A turn recorded as reserved and not sent whose broker ended before its send is closed the same way once `unsent`
    seconds have passed with no terminal for it: no turn is counted and the stage is given again."""
    from .effects import SENDING,fail_launch
    from .herdr import terminal_identity
    if receipt in SENDING:
        return False
    from .worker_receipts import action_area
    for _ in turns(store, 8):
        tip,state=store.read()
        action=state["actions"].get(receipt,{})
        claimed=action.get("transport")=="send-claimed"
        if (action.get("status")!="reserved" or action.get("transport") not in ("send-claimed","not-sent") or action.get("terminal")
                or action.get("epoch")!=state["epoch"] or type(action.get("issue")) is not int
                or action.get("stage")=="governor" or (action.get("stage")=="issue-team" and not claimed)
                or clock()<(action.get("sendClaimedAt",0)+grace if claimed else action.get("reservedAt") or clock())+(0 if claimed else unsent)):
            return False
        # A stage the lead runs itself is attached in the lead's own terminal; every other worker has its own.
        attached=(not action.get("architectRequest",{}).get("selfStage") or (action_area(cfg,receipt)/"attached-in-lead").is_file())
        if attached and find(*terminal_identity(state,receipt),cfg["worktree"]) is not None:
            return False
        fail_launch(state,action,"the launch was claimed and no worker terminal exists after %d seconds"%grace if claimed
                    else "the launch was recorded and never sent, and no worker terminal exists after %d seconds"%unsent)
        try:
            store.append(tip,state)
            return True
        except Conflict:
            continue
    raise Conflict("lost launch readback changed")


STEP_SAID={}


class DeliveryWatch:
    def __init__(self,cfg,store,enabled,send,*,director=None,session_timers=None):
        self.cfg,self.store,self.enabled,self.send=cfg,store,enabled,send
        self.pool=ThreadPoolExecutor(max_workers=1)
        self.future=None
        self.gone_reviews={}
        self.next=0
        self.next_cleanup=0
        self.session_timers = session_timers or (lambda: cfg.get("sessionTimersEnabled") is True)
        self.next_stall_check = 0
        self.director=director if cfg.get("automaticSources") else None

    def step(self,name,run,*,out=None):
        """Run one step of the pass, again when another writer changed the journal under it. A step that still
        fails says so by name and place, and the steps after it run."""
        from .director_channel import past_conflicts,where
        say=out or (lambda text:print(text,file=sys.stderr,flush=True))
        said=self.__dict__.setdefault("stepSaid",{}) if self is not None else STEP_SAID
        try:
            result=past_conflicts(run,said=say,what=name)
        except (ValueError,RuntimeError,OSError,subprocess.SubprocessError) as error:
            # One line per state: again only when its words change or every 30 minutes, never once per pass.
            from .dispatch import transient
            from .read_faults import hold,holder
            if transient(error):
                # A read that failed is retried next pass; the same failure for five minutes is said as a process defect.
                hold(self if self is not None else holder(None),f"Monitor step {name}",error,out=say)
            text=f"{name} pending {fault(error)} {where(error)}"
            if said.get(name,(None,0))[0]!=text or time.monotonic()-said[name][1]>=1800:
                said[name]=(text,time.monotonic())
                say(text)
        else:
            from .read_faults import clear,holder
            clear(self if self is not None else holder(None),f"Monitor step {name}")
            said.pop(name,None)
            return result

    def advance(self):
        _,state=self.store.read()
        if not state or (state.get("owner") or {}).get("machine")!=self.cfg["machine"]:
            return
        if time.monotonic() >= self.next_stall_check and self.session_timers() and not state.get("retirement"):
            self.next_stall_check = time.monotonic()+15
            from .config import project_binding
            from .job_cli import schedules
            from .stall_watch import policy,tick
            binding = project_binding(self.cfg["worktree"])
            if binding["slug"] != self.cfg["project"]:
                raise Refused("stall chain project binding changed")
            if "stall-watchdog" in schedules(binding)["jobs"]:
                # A read or a write that fails here ends the stall check of this pass only: the steps after it run.
                self.step("Stall check",lambda:tick(self.cfg,self.store,state["epoch"],int(time.time()),*policy(binding)))
        # A worker container that no longer exists ends its turn here, before anything else looks at the turn.
        from .container_watch import sweep as dead_containers
        docker=None
        if self.director is not None and self.enabled():
            docker=self.step("Dead containers",lambda:dead_containers(self.cfg,self.store,self.__dict__.setdefault("containers",{}),
                                                                     enabled=self.enabled))
            _,state=self.store.read()
        if self.director is not None and self.enabled():
            from .machine_health import sweep as machine_health
            self.step("Machine health",lambda:machine_health(self.cfg,state,self.__dict__.setdefault("machineHealth",{})))
        if (docker and self.director is not None and self.enabled() and not state.get("retirement")
                and time.monotonic()>=self.next_cleanup and any(a["status"]=="settled" for a in state["actions"].values())):
            from .guard_sessions import cleanup_candidates,reap_worker
            from .herdr import owned_session
            self.next_cleanup=time.monotonic()+60
            owner=state["owner"]
            try:
                for receipt in cleanup_candidates(self.cfg,state,owner):
                    if owned_session(self.cfg,state,owner,receipt)["herdr"] in {"absent","finished"}:
                        reap_worker(self.cfg,self.store,owner,receipt,enabled=self.enabled)
            except (ValueError,RuntimeError,OSError,subprocess.SubprocessError) as error:
                print("Worker cleanup pending",fault(error),file=sys.stderr,flush=True)
        if self.director is not None and self.enabled() and not state.get("retirement"):
            from .terminal_sweep import sweep as remove_finished
            # Finished terminals are removed a few at a time; a pass that fails ends this step only.
            self.step("Finished terminals",lambda:remove_finished(self.cfg,self.store,self.__dict__.setdefault("terminals",{}),
                                                                  enabled=self.enabled))
            from .lingering_sessions import sweep as close_lingering
            # Sessions whose work is over are closed, and a turn whose receipt can never be accepted is ended.
            self.step("Lingering sessions",lambda:close_lingering(self.cfg,self.store,self.__dict__.setdefault("lingering",{}),
                                                                 enabled=self.enabled))
            _,state=self.store.read()
        for key,row in state["actions"].items():
            try:
                if row.get("rateHolds") and row["status"] == "acknowledged":
                    release_rate_holds(self.cfg,self.store,key,self.enabled,int(time.time()))
                    if any(hold["wakeAt"] > time.time() for hold in row["rateHolds"].values()):
                        continue
                if row["stage"]=="qa" and row["status"]=="settled" and (row.get("missingVerdict") or {}).get("exitedTest"):
                    from .qa_progress import release_stalled_qa
                    try:
                        release_stalled_qa(self.cfg,self.store,key,self.enabled)
                    except (OSError,RuntimeError,ValueError,subprocess.SubprocessError) as error:
                        print("QA worker retirement pending",key,fault(error),file=sys.stderr,flush=True)
                if row["stage"] in {"plan","conformance","qa"} and row["status"] in {"launched","acknowledged"}:
                    try:
                        observe_missing_verdict(self.cfg,self.store,key,self.enabled)
                    except (ValueError,RuntimeError,OSError,subprocess.SubprocessError) as error:
                        print("Reviewer readback pending",key,fault(error),file=sys.stderr,flush=True)
                if row["stage"] in GONE_REVIEWS and row["status"] in {"launched","acknowledged"}:
                    try:
                        if end_gone_review(self.cfg,self.store,key,self.enabled,self.gone_reviews):
                            print(f"{row['stage']} of #{row['issue']} ended without a verdict ({key[:12]}): its worker terminal is gone; "
                                  "the stage is free for its next turn",file=sys.stderr,flush=True)
                    except (ValueError,RuntimeError,OSError,subprocess.SubprocessError) as error:
                        print("Reviewer readback pending",key,fault(error),file=sys.stderr,flush=True)
                if row["stage"] in ("question-sweep","requirement-acceptance") and row["status"] in {"launched","acknowledged"}:
                    try:
                        if end_silent_analyst(self.cfg,self.store,key,self.enabled,self.gone_reviews):
                            print(f"{'Requirement acceptance' if row['stage']=='requirement-acceptance' else 'Question assessment'} of #{row['issue']} ended without a result ({key[:12]}): its analyst stopped "
                                  "without settling; it is given again within its bound",file=sys.stderr,flush=True)
                    except (ValueError,RuntimeError,OSError,subprocess.SubprocessError) as error:
                        print("Question analyst readback pending",key,fault(error),file=sys.stderr,flush=True)
                if row["status"]=="reserved" and row.get("transport") in ("send-claimed","not-sent") and not row.get("terminal"):
                    try:
                        if release_lost_send(self.cfg,self.store,key):
                            print(f"Lost launch of {row['stage']} for #{row['issue']} released ({key[:12]}): no worker terminal exists; "
                                  "no turn is counted and it is sent again",file=sys.stderr,flush=True)
                    except (ValueError,RuntimeError,OSError,subprocess.SubprocessError) as error:
                        print("Lost launch readback pending",key,fault(error),file=sys.stderr,flush=True)
                started=row.get("reservedAt",row.get("firstObservedAt"))
                if (row["epoch"]==state["epoch"] and row["stage"]!="governor" and row["status"] in {"reserved","launched"} and
                        (started is None or time.time()>=started+(self.cfg.get("acknowledgmentDeadlineSeconds") or ACK_DEADLINE))):
                    try:
                        reconcile_ack(self.cfg,self.store,key,self.enabled,self.send)
                    except (ValueError,RuntimeError,OSError,subprocess.SubprocessError) as error:
                        print("Worker acknowledgment reconciliation pending",key,fault(error),file=sys.stderr,flush=True)
            except Exception as error:
                # One odd action row ends its own inspection only: the rows and steps after it still run.
                from .director_channel import where
                print("Action inspection pending",key[:12],fault(error),where(error),file=sys.stderr,flush=True)
        if self.director is not None and self.enabled():
            from .refill import check_dependency_wait,dependency_waits,needs_exit_observation,observe_release,refill
            from .director_channel import mailbox
            from .herdr import find_director
            for key,row in state["actions"].items():
                if needs_exit_observation(row):
                    try:
                        observe_release(self.cfg,self.store,key,self.enabled)
                    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as error:
                        print("Worker release observation pending",key,fault(error),file=sys.stderr,flush=True)
            _,state=self.store.read()
            owner=state.get("owner") or {}
            if owner.get("machine")!=self.cfg["machine"] or not self.enabled():
                return
            for key in dependency_waits(state):
                try:
                    check_dependency_wait(self.director,key,owner,state["epoch"])
                except (ValueError,RuntimeError,OSError,subprocess.SubprocessError) as error:
                    print("Dependency readback pending",key,fault(error),file=sys.stderr,flush=True)
            pending=[key for key,row in state.get("workerRefills",{}).items() if row["next"]=="select-replacement"]
            launch=state.get("directorLaunch") or {}
            def refill_pending():
                # A terminal host that does not answer ends only this step: it is read again on the next pass.
                if find_director(launch["id"],self.cfg["worktree"])==owner["terminal"]:
                    for key in pending:
                        self.step("Worker refill",lambda key=key:refill(self.director,mailbox(self.cfg,launch["id"]),key,owner,state["epoch"]))
            if pending and owner.get("machine")==self.cfg["machine"] and launch.get("state")=="launched":
                self.step("Worker refill",refill_pending)
            from .task_recovery import reconcile_task_actions
            from .dispatch_wait import sweep as dispatch_waits
            self.step("Dispatch holds",lambda:dispatch_waits(self.director))
            from .owner_closed import sweep as owner_closed
            self.step("Owner closed",lambda:owner_closed(self.director))
            from .merged_close import sweep as merged_close
            self.step("Merged closed",lambda:merged_close(self.director))
            from .merged_status import sweep as merged_status
            self.step("Merged status",lambda:merged_status(self.director,self.__dict__.setdefault("mergedStatus",{})))
            from .merged_backfill import sweep as merged_backfill
            self.step("Merged backfill",lambda:merged_backfill(self.director,self.__dict__.setdefault("mergedBackfill",{})))
            self.step("Task recovery",lambda:reconcile_task_actions(self.director))
            from .tracker_mirror import sweep as tracker_criteria
            self.step("Tracker criteria",lambda:tracker_criteria(self.director))
            if self.session_timers() and state.get("repairQueue"):
                from .review_repair import route_existing
                self.step("Existing PR routing",lambda:route_existing(self.director))
            if self.session_timers():
                for slot,job in state.get("jobs",{}).items():
                    if job["job"]=="coaching":
                        said=self.__dict__.setdefault("coachingSaid",{})
                        try:
                            self.advance_coaching(slot,job)
                            said.pop(slot,None)
                        except Exception as error:
                            # Whatever one coaching window raises, the windows after it and the steps after them run, and
                            # a window that keeps failing the same way says so once.
                            words=f"{fault(error)} {str(error)[:200]}"
                            if said.get(slot)!=words:
                                said[slot]=words
                                print("Coaching window pending",slot,fault(error),file=sys.stderr,flush=True)
                    elif job["job"]=="validator-update" and job["state"]=="checking-publication":
                        from .validator_job import advance as advance_validator
                        # Seatless and bounded: the job counts its own failed passes; whatever leaks past it is said once.
                        try:
                            advance_validator(self.director,slot,lambda:self.director.enabled() and self.session_timers())
                        except Exception as error:
                            said=self.__dict__.setdefault("validatorSaid",{})
                            words=f"{fault(error)} {str(error)[:200]}"
                            if said.get(slot)!=words:
                                said[slot]=words
                                print("Validator update job pending",slot,fault(error),file=sys.stderr,flush=True)

    def advance_coaching(self,slot,job):
        from .coaching import launch_coaching_qa,launch_window
        from .coaching_publish import publish_review
        from .coaching_metadata import check_publication
        def enabled():
            return self.director.enabled() and self.session_timers()
        if job["state"]=="correction-required" or job["state"]=="reserved" and not job.get("action"):
            launch_window(self.director,slot,job,self.session_timers)
        elif job["state"]=="awaiting-qa" and not job.get("qaAction"):
            launch_coaching_qa(self.director,slot,job,self.session_timers)
        elif job["state"]=="reviewed":
            publish_review(self.director,slot,enabled)
        elif job["state"]=="checking-publication":
            check_publication(self.director,slot,enabled)

    def poll(self):
        if ((self.director is None and not self.cfg.get("acknowledgmentDeadlineSeconds") and not self.session_timers()) or
                time.monotonic()<self.next or self.future and not self.future.done()):
            return
        if self.future:
            try:
                self.future.result()
            except Exception as error:
                from .director_channel import where
                print("Worker acknowledgment inventory pending",fault(error),where(error),file=sys.stderr,flush=True)
        self.next=time.monotonic()+min(15,self.cfg.get("acknowledgmentDeadlineSeconds") or 15)
        self.future=self.pool.submit(self.advance)

    def close(self):
        self.pool.shutdown(wait=True)
