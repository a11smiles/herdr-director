"""Project ownership and worker capacity decisions. Commit mutations with the shared journal CAS."""

from .dispatch import Refused
from .journal import Conflict, turns
from .herdr import address, director_checkout
import secrets
import time
import json
import subprocess


def caller_identity(info):
    foreground = info.get("foreground") or {}
    app = (info.get("status") or {}).get("app")
    if (app in {"claude-code","codex","copilot","github-copilot"}
            and type(foreground.get("pid")) is int and foreground["pid"] > 0
            and type(info.get("created_ms")) is int):
        return dict(created=info["created_ms"],pid=foreground["pid"],app=app)
    return None


def active_director_program(info, receipt):
    if not info.get("keep"):
        return True
    # A recoverable terminal can outlive its program. Herdr reports the
    # foreground argv independently of the original launch, even after recovery.
    original = info.get("argv") or []
    foreground = info.get("foreground") or {}
    current = foreground.get("argv") or []
    return bool(info.get("pid") and foreground.get("pid") == info["pid"]
                and len(original)>1 and original[1:]==current[1:]
                and any(arg.startswith("type=bind,source=") and
                        arg.endswith("-"+receipt+"/requests,target=/run/process-requests")
                        for arg in original))


def automation_window(cfg, state, run=subprocess.run):
    """Only the signed owning launch can run this project's automations."""
    if not state or state.get("project") != cfg["project"]:
        return None
    from .directions import dispatch_hold
    if dispatch_hold(state,None,"automation") or any(
            row["scope"] == "project" and not row.get("resolution")
            for row in state.get("instructionConflicts",{}).values()):
        return None
    launch = state.get("directorLaunch") or {}
    terminal = launch.get("terminal")
    since = launch.get("startedAtMs")
    if (not terminal or launch.get("state") != "launched" or type(since) is not int or since <= 0
            or launch.get("machine") != cfg["machine"]
            or state.get("owner") != {"machine": cfg["machine"], "terminal": terminal}):
        return None
    try:
        result = run(["hc","get","--json",address(terminal)],capture_output=True,text=True,timeout=10,check=True)
        info = json.loads(result.stdout)
        if (info.get("state") == "live" and info.get("address") == terminal
                and (info.get("labels") or {}).get("process.director") == launch["id"]
                and (caller_identity(info)==launch["caller"] if launch.get("caller")
                     else active_director_program(info,launch["id"]))
                and director_checkout(info["cwd"], cfg["worktree"])):
            return {"terminal": terminal, "sinceMs": since}
    except (OSError, KeyError, ValueError, subprocess.SubprocessError):
        pass
    return None


def archive_stopped_jobs(state):
    """Keep unfinished receipts for audit without scheduling them in the successor window."""
    slot_field = {"coaching": "cause", "coaching-qa": "cause", "coaching-metadata": "cause",
                  "validator-metadata": "cause", "security": "slot"}
    inherited = {action.get(slot_field[action["stage"]]) for action in state.get("actions", {}).values()
                 if action.get("stage") in slot_field and action.get("epoch") == state.get("epoch")
                 and action.get("status") in {"reserved", "launched", "acknowledged"}}
    for slot, job in list(state.get("jobs", {}).items()):
        if job["state"] != "complete" and slot not in inherited:
            state.setdefault("stoppedJobs", {})[slot] = state["jobs"].pop(slot)


def finished_local_director(cfg, state, run=subprocess.run):
    launch = state.get("directorLaunch") or {}
    owner = state.get("owner") or {}
    if (launch.get("state") != "launched" or owner.get("machine") != cfg["machine"]
            or launch.get("machine") != owner["machine"] or launch.get("terminal") != owner.get("terminal")):
        return False
    return finished_local_launch(cfg, launch, run)


def finished_local_launch(cfg, launch, run=subprocess.run):
    if launch.get("state") not in {"attaching","launched"} or launch.get("machine") != cfg["machine"]:
        return False
    terminal = address(launch["terminal"])
    receipt = launch.get("id")
    if not receipt:
        return False
    try:
        info = json.loads(run(["hc","get","--json",terminal],capture_output=True,
                              text=True,timeout=10,check=True).stdout)
    except subprocess.CalledProcessError as exc:
        if exc.returncode != 3 or "/" in terminal:
            raise
        error = json.loads(exc.stderr or exc.stdout)["error"]
        if error.get("kind") != "not_found" or error.get("message") != f'no terminal "{terminal}"':
            raise
    else:
        if info.get("address") != terminal:
            return False
        if not isinstance(info.get("labels"), dict):
            return False
        observed = info["labels"].get("process.director")
        if launch["state"]=="attaching" and info.get("state")=="live" and caller_identity(info)==launch.get("caller"):
            return False
        if observed == receipt:
            if launch.get("caller") and info.get("state")=="live":
                return caller_identity(info)!=launch["caller"]
            return (info.get("state") == "finished"
                    and director_checkout(info["cwd"], cfg["worktree"]))
        if "/" in terminal:
            return False
    # Herdr may recycle addresses across restarts. Confirm the launch itself
    # is absent independently of the terminal that submitted the prompt.
    listing = run(["hc","ls","--json","--label","process.director="+receipt],
                  capture_output=True,text=True,timeout=10,check=True)
    return json.loads(listing.stdout).get("terminals") == []


def open_session(store, machine, launch, observe, *, finished=None):
    """Reserve first. After an uncertain launch, read Herdr and never send the command again."""
    for _ in turns(store, 8):
        revision, state = store.read()
        if not state:
            raise Refused("commission project before opening Director")
        if state["owner"]:
            return {"state": "owned", **state["owner"]}
        if state.get("retirement", {}).get("successor", machine) != machine:
            raise Refused("another machine owns the handoff")
        prior = state.get("directorLaunch")
        if prior:
            if prior["machine"] != machine:
                return prior
            if prior.get("terminal"):
                if finished is None or not finished(prior):
                    return prior
                # The unclaimed launch ended. Reserve its replacement against
                # this revision so a concurrent claim or opener wins atomically.
            else:
                terminal = observe(prior["id"])
                if terminal is None:
                    return prior
                receipt = prior["id"]
                break
        receipt = secrets.token_hex(32)
        state["directorLaunch"] = {"id": receipt, "machine": machine, "state": "reserved"}
        try:
            store.append(revision, state)
        except Conflict:
            continue
        terminal = launch(receipt)
        break
    else:
        raise Conflict("Director launch journal busy")
    terminal = address(terminal)
    for _ in range(8):
        revision, state = store.read()
        record = state.get("directorLaunch", {})
        if record.get("id") != receipt:
            raise Refused("Director launch reservation changed")
        if record.get("terminal"):
            if record["terminal"] != terminal:
                raise Refused("conflicting Director launch receipt")
            return record
        record.update(state="launched", terminal=terminal)
        try:
            store.append(revision, state)
        except Conflict:
            continue
        return record
    raise Conflict("Director launched and awaits receipt reconciliation")


def pending_repair(state):
    for action in state["actions"].values():
        if not action.get("repairPr"):
            continue
        if action["status"] == "acknowledged" or action.get("repairPublication") == "pending":
            return True
        if action.get("epoch") == state["epoch"] and action["status"] in {"reserved", "launched"}:
            return True
    return False


def needs_local_worker_recovery(state):
    return pending_repair(state) or any(
        action.get("epoch") == state["epoch"] and action["status"] in {"reserved", "launched", "acknowledged"}
        for action in state["actions"].values()
    )


def retire(state, machine, terminal, successor, *, replace_local=False):
    if state.get("owner") != {"machine": machine, "terminal": terminal}:
        raise Refused("only the current Director can retire this ownership")
    if not isinstance(successor, str) or not 0 < len(successor) <= 200:
        raise Refused("invalid successor machine")
    if replace_local:
        if successor != machine or not needs_local_worker_recovery(state):
            raise Refused("worker recovery requires the original machine")
        parents=state.setdefault("workerLaunchParents",{})
        for receipt,action in state["actions"].items():
            if action.get("epoch")==state["epoch"] and (action.get("terminal") or action.get("transport")=="send-claimed"):
                parents.setdefault(receipt,terminal)
        launch=state.pop("directorLaunch")
        state["retirement"]=dict(owner=state["owner"],epoch=state["epoch"],successor=machine,
                                 launch={key:launch[key] for key in ("id","terminal","machine")},localRepairRecovery=True)
        state["owner"]=None
        return
    if any(a["status"] in {"reserved", "launched"} for a in state["actions"].values()):
        raise Refused("reconcile uncertain deliveries before retirement")
    if pending_repair(state):
        raise Refused("finish repair publication before retirement")
    if any(j["state"] != "complete" for j in state.get("jobs", {}).values()):
        raise Refused("reconcile outstanding job slots before retirement")
    if (state.get("pendingTaskLinks") or state.get("pendingTaskCreates") or
            any("number" not in item for item in state.get("debtRequirements",{}).values()) or
            any("number" not in item for item in state.get("filedProductQuestions",{}).values())):
        raise Refused("reconcile outstanding Requirement links before retirement")
    if any(q["state"] in {"reserved","open"} for q in state.get("questions",{}).values()):
        raise Refused("reconcile the live owner Alert before retirement")
    state["retirement"] = {"owner": state["owner"], "epoch": state["epoch"], "successor": successor}
    if state.get("directorLaunch"):
        state["retirement"]["launch"]={k:state["directorLaunch"].get(k) for k in ("id","terminal","machine")}
    state["epoch"] += 1
    state["owner"] = None
    state.pop("directorLaunch", None)


def next_bootstrap_cycle(prior):
    following = dict(epoch=prior["epoch"], cycle=prior["cycle"] + 1)
    if "pendingIssue" in prior:
        following.update(pendingIssue=prior["pendingIssue"], dispatchOrigin=prior["dispatchOrigin"])
    return following


def claim(state, machine, terminal):
    if not all(isinstance(v, str) and 0 < len(v) <= 200 for v in (machine, terminal)):
        raise Refused("invalid Director address")
    candidate = {"machine": machine, "terminal": terminal}
    pending = state.get("directorLaunch")
    if pending and (pending["machine"] != machine or pending.get("terminal") != terminal):
        raise Refused("a different or unconfirmed Director launch is already reserved")
    if state["owner"] == candidate:
        return state["epoch"]
    retirement = state.get("retirement")
    if retirement and retirement["successor"] != machine:
        raise Refused("Director belongs to the designated successor")
    if state["owner"] is not None:
        raise Refused("existing Director owns project")
    if retirement and retirement.get("localRepairRecovery"):
        if not pending or pending.get("state")!="launched" or pending.get("id")==retirement["launch"]["id"]:
            raise Refused("repair recovery requires a confirmed replacement Director")
        bootstrap = state.get("directorBootstrap") or {}
        if bootstrap.get("epoch") == state["epoch"] and "action" in bootstrap:
            state["directorBootstrap"] = next_bootstrap_cycle(bootstrap)
    else:
        state["epoch"] += 1
    state["owner"] = candidate
    state.pop("retirement", None)
    return state["epoch"]


# Work that runs beside the issue teams and holds none of their slots. A train review carries its train's PR number
# in the issue field; that number is never a seated issue.
# A Governor case is one hosted call with no terminal: it never takes a team slot, so a parked Task is ruled on
# while every slot is in use.
# The analyst of a Question sweep reads the owner's answer to a Question, whose number is no Task's: the answer is
# applied while every slot is in use, and the Task it frees is what then asks for a slot.
BESIDE_TEAMS=frozenset({"delivery-review","backlog-filing","principal-review","train-provenance","promotion-provenance",
                        "governor","question-sweep","requirement-review","requirement-acceptance","validator-metadata"})


def teamed_issues(state):
    """The issues whose team has a lead assigned in this epoch: the teams the project cap already seats."""
    issues=set()
    for key in (state or {}).get("issueTeams",{}).values():
        lead=state["actions"].get(key) or {}
        if lead.get("status")!="settled" and lead.get("epoch")==state.get("epoch"):
            issues.add(lead["issue"])
    return issues


NO_ITERATION="9999-12-31"
WORKING={}      # project -> the day its earliest open iteration starts, from the last board read
BOARD={}        # project -> {issue: the day its iteration starts}, from the last board read
OFFERED={}      # project -> when its own selection last ran to its end
ASKED={}        # (project, issue) -> since when a free seat has been there for this queued Task of a later iteration
OFFER_WAIT=20


def wait_order(record,since,issue):
    """Where a Task without a seat stands among the others: the earliest iteration first, in it what its owner or a
    ruling resumed, then whoever has been without a seat longest. A record that names no iteration comes last: the
    first selection after a release stamps every record the board lists (scope_intake.stamp_iterations)."""
    return (str(record.get("iterationStart") or NO_ITERATION),not record.get("slotResumed"),since,issue)


def of_later(state,issue):
    """Whether this registered Task belongs to an iteration after the earliest one that is still open."""
    record=state.get("tasks",{}).get(str(issue))
    # What this process read from the board, else what the journal kept from the last process that read it.
    working=WORKING.get(state.get("project")) or (state.get("boardOrder") or {}).get("working")
    return bool(record) and working is not None and str(record.get("iterationStart") or NO_ITERATION)>working


def earlier_first(state,issue,now=None):
    """Why a queued Task of a later iteration does not take the free seat yet, or None. The earliest open iteration
    is offered the seat first, and only the project's own selection knows whether one of its Tasks can start now:
    the Task waits for one selection to run to its end after the seat came free. A seat is never kept empty for
    that: after OFFER_WAIT seconds without a selection the Task takes it. An existing pull request is seated by
    selection itself and waits for nothing here."""
    if not of_later(state,issue):
        # The board's iterations are not known here, or the Task is of the earliest open one.
        return None
    now=time.time() if now is None else now
    at=OFFERED.get(state.get("project"),0)
    asked=ASKED.setdefault((state.get("project"),issue),now)
    if at>asked or now-asked>=OFFER_WAIT:
        return None
    return "the earliest open iteration is offered the free team slot first"


def slot_rows(state):
    """(order, issue) of every Task and existing pull request that waits for a free team slot. The wait counts from
    when the seat was given up or the Task was released, never from before: the time a Task spent seated is no wait,
    so one that yields does not go ahead of one that has had no seat for longer."""
    from .owner_park import parked
    rows=[(wait_order(task,task["slotWait"],int(key)),int(key)) for key,task in state.get("tasks",{}).items()
          if task.get("slotWait") and task.get("stage") not in {"complete","done","owner-decision"}
          and key not in state.get("landedTasks",{})]
    # An existing PR its owner resumed waits the same way.
    from .seat_chain import leadless
    # A registered Task with no lead and no turn out waits for its team like a released one: the seat it was registered
    # for is no seat (a Task whose files another edits would otherwise hold it while it can do nothing).
    rows+=[(wait_order(task,(task.get("seatYields") or [{}])[-1].get("at") or task.get("slotYielded") or 0,int(key)),int(key))
           for key,task in state.get("tasks",{}).items() if leadless(state,key)]
    rows+=[(wait_order(entry,entry["slotWait"],int(key)),int(key)) for key,entry in state.get("migrationInventory",{}).items()
           if entry.get("slotWait") and not parked(entry) and key not in state.get("tasks",{})
           and key not in state.get("landedTasks",{})]
    return rows


def slot_queue(state,now=None):
    """The Tasks released from a hold or a park that wait for a free team slot, in the order they take one
    (wait_order). A Task that yielded an idle seat a moment ago is not in the queue yet: the rest of the queue and
    selection go first."""
    from .seat_yield import resting
    from .dispatch_wait import unseated
    now=time.time() if now is None else now
    # A Task whose dispatch the process holds takes no seat until the hold lifts.
    from .seat_yield import no_team_reason
    # A Task with no team step owed holds no place in the queue: a lead seated for it would idle and yield again.
    from .seat_chain import held_up
    held=held_up(state)
    rows=sorted(slot_rows(state),key=lambda row:seat_order(state,row,held))
    queue=[issue for _,issue in rows if not resting(state,issue,now) and not unseated(state,issue)
           and not no_team_reason(state,issue,now)]
    # A Task that waits for another open Task (a blocker, a park on Tasks, the earlier claimant of its files) cannot work: it
    # stands in no queue and takes no seat while that Task is undelivered, whoever it is ranked behind.
    from .seat_chain import waiting
    blocked=waiting(state)
    return [issue for issue in queue if not blocked.get(issue)]


HEADS_REFUSED={}   # (project, issue) -> when the launch of this queued Task was last refused
REFUSED_HEAD_HOLD=120


def note_head_refused(state,issue,now=None):
    """Record that the launch of a queued Task was refused in this pass (a hold, a refusal, a stop)."""
    HEADS_REFUSED[(state.get("project"),int(issue))]=time.time() if now is None else now


def launchable_queue(state,asking=None,now=None):
    """The slot queue without the Tasks whose launch was refused a moment ago: such a head keeps its place for its next
    try, but never keeps a free seat from the Task behind it or from selection. The asking Task is always counted."""
    now=time.time() if now is None else now
    return [number for number in slot_queue(state,now)
            if number==asking or now-HEADS_REFUSED.get((state.get("project"),number),0)>=REFUSED_HEAD_HOLD
            or queue_rank(state,number)==0]


NEARNESS=(("verify-task-completion","publish-task-pr","completion","delivery-review","security"),("qa",),("conformance",),
          ("development",))


def seat_order(state,row,held=None):
    """The one order in which Tasks take free seats: the Task that owes the review comments of a draft train first
    (queue_rank), then the earliest open iteration (finished before a later one is served), and inside it strictly first in,
    first out by the time each entered its wait. The slot queue, the seats left for others and the lead service all take
    their order from here."""
    order,issue=row
    return (queue_rank(state,issue),order[0],order[2],issue)


def queue_rank(state,issue):
    """0 for a Task that owes the review comments of a draft train, 1 for every other: the train merges at its slot,
    so the Task that owes its comments takes a free seat before the rest of the queue, which keeps its own order
    (wait_order)."""
    from .review_threads import recorded
    task=state.get("tasks",{}).get(str(issue))
    entry=state.get("migrationInventory",{}).get(str(issue)) or {}
    pr=((task or {}).get("publication") or {}).get("pr") if task else entry.get("pr")
    return 0 if pr and any(row.get("train") for row in recorded(state,pr)) else 1


def waiting_routes(state):
    """The existing pull requests the repair queue holds that no team has taken yet, in queue order. One that waits
    for its owner is parked, not queued."""
    from .owner_park import parked
    queue=state.get("repairQueue") or {}
    return [route for route in queue.get("routes",[])
            if route.get("next")=="verify-existing-pr" and route.get("pulls") and not (route.get("selection") or {}).get("receipt")
            and str(route["issue"]) not in state.get("tasks",{}) and str(route["issue"]) not in state.get("landedTasks",{})
            and not parked(state.get("migrationInventory",{}).get(str(route["issue"])))]


def route_order(state,issue,now=None):
    """Where a queued existing pull request stands among the Tasks that wait for a seat: it has had none since the
    last turn of its work, or since it was first measured when nobody has worked it yet."""
    from .seat_yield import last_change
    entry=state.get("migrationInventory",{}).get(str(issue)) or {}
    since=last_change(state,issue) or entry.get("firstObservedAt") or int(time.time() if now is None else now)
    return wait_order(entry,since,issue)


def seat_line(state,now=None):
    """Every Task that waits for a team, in the order they are taken: the slot queue and the existing pull requests
    of the repair queue in one line (wait_order)."""
    from .seat_chain import held_up
    held=held_up(state)
    queue=slot_queue(state,now)
    order=dict((issue,key) for key,issue in slot_rows(state))
    rows=[(order[issue],issue) for issue in queue]
    rows+=[(route_order(state,route["issue"],now),route["issue"]) for route in waiting_routes(state) if route["issue"] not in order]
    return [issue for _,issue in sorted(rows,key=lambda row:(row[0][0],-held.get(row[1],0))+tuple(row[0][1:]))]


def waits_ahead(state,issue,queue):
    """The Tasks of the slot queue that a Task outside it waits behind. A queued existing pull request waits behind
    those that stand before it in the line, not behind every Task that gave up a seat after it began to wait. A new
    Task waits behind the queued Tasks of its own iteration and of earlier ones, never behind a later iteration."""
    order=dict((number,key) for key,number in slot_rows(state))
    if any(route["issue"]==issue for route in waiting_routes(state)):
        mine=route_order(state,issue)
        return [number for number in queue if order[number]<mine]
    record=state.get("tasks",{}).get(str(issue)) or state.get("migrationInventory",{}).get(str(issue)) or {}
    # A Task selection is about to register has no record yet: the board read that selected it placed it.
    start=record.get("iterationStart") or BOARD.get(state.get("project"),{}).get(issue)
    return [number for number in queue if not start or order[number][0]<=start]


def seat_held(state,issue,terminals=()):
    """Whether this issue holds a team slot of its own now: its Task is at work, or a lead or worker of its is
    assigned or running. An issue that is only counted because of work it did earlier holds none."""
    if issue in occupied_issues(dict(state,actions={}),()) or issue in terminals:
        return True
    return any(row.get("issue")==issue and row.get("status")!="settled" and row.get("epoch")==state.get("epoch")
               and row.get("stage") not in BESIDE_TEAMS and row.get("planningSubject")!="correction"
               and not left_behind(state,row,terminals)
               for row in state.get("actions",{}).values())


def left_behind(state,action,terminals):
    """Whether this turn is one its Task left behind when it gave up its seat: the Task waits for a free team slot
    and no terminal of the turn is open. A released Task holds a seat only by a seated lead or a live worker,
    whatever its turns say."""
    task=state.get("tasks",{}).get(str(action.get("issue"))) or {}
    return bool(task.get("slotWait") and action.get("stage")!="issue-team" and action.get("terminal") not in terminals)


def kept_slots(state,occupied,*,lent=True):
    """The held Tasks whose blockers have no seat yet, each with the open Tasks it waits on.

    One slot is kept for each of them: the Tasks a held Task waits on start before any other work, and a held Task
    with one of its blockers at work keeps no further slot. A kept slot never sits empty: a blocker that selection
    found not startable (state.slotLent) keeps none, so the slot goes to the next Task in the queue, and the blocker
    takes the first slot that is free once it can start. `lent=False` lists those blockers as well."""
    from .question_hold import blocked
    away=state.get("slotLent",{}) if lent else {}
    holds={key:(entry.get("ownerDecision") or {}).get("waitsOnTasks") or []
           for key,entry in state.get("migrationInventory",{}).items() if key not in state.get("tasks",{})}
    holds.update({key:task["ownerDecision"].get("waitsOnTasks") or [] for key,task in state.get("tasks",{}).items()
                  if blocked(task)})
    from .seat_yield import no_team_reason
    kept={}
    for key,numbers in holds.items():
        # A slot is kept only for a blocker that can take a seat now: one held for the Governor, or with no team step
        # owed, would leave the slot empty.
        waiting=[number for number in numbers if str(number) not in state.get("landedTasks",{})
                 and state.get("tasks",{}).get(str(number),{}).get("stage") not in {"complete","done"}
                 and str(number) not in away and not no_team_reason(state,number)]
        if waiting and not occupied.intersection(waiting):
            kept[int(key)]=waiting
    return kept


def rest_words(state,occupied,cap,issue,now):
    """What a refused resting Task is told: it is not a full project. It gave up an idle seat, and the queue and selection have
    the seat first for the rest (until when, when the rest has a time bound; otherwise until its own state changes). The words
    never change while the rest lasts, so the same refusal is one hold and not a new line every pass."""
    from .seat_yield import HELD_REST,REST,record_of
    record=record_of(state,issue)
    last=(record.get("seatYields") or [{}])[-1]
    since=record.get("slotYielded") or now
    bound=HELD_REST if last.get("kind") in ("held","process","refused") else REST if last.get("kind")!="files" else None
    rest="resting until its own state changes" if bound is None else "resting until "+time.strftime("%H:%M:%SZ",time.gmtime(int(since+bound)))
    return f"Task #{issue} is {rest} after giving up an idle seat: the queue and selection have the seat first"


def require_slot(state,occupied,cap,issue=None,*,behalf=None):
    """Refuse a team slot beyond the cap. A released Task takes the next free slot in its turn, and no other new
    Task takes a slot that a released Task is waiting for. A Task that a held Task waits on comes before both: one
    slot is kept for it, and work done to make it startable (behalf) takes that slot too."""
    from .broker import CapacityFull
    from .seat_yield import resting
    if issue is not None and resting(state,issue,time.time()):
        raise CapacityFull(rest_words(state,occupied,cap,int(issue),time.time()))
    if issue is not None and int(issue) not in occupied:
        from .seat_chain import waiting
        blockers=sorted(waiting(state).get(int(issue),()))
        if blockers:
            raise CapacityFull("project issue cap reached: Task #%d waits for Task #%d, which is delivered first and takes no seat from it"%(int(issue),blockers[0]))
    queue=launchable_queue(state,issue)
    free=cap-len(occupied)
    kept=kept_slots(state,set(occupied))
    # A blocker whose slot is lent is still seated ahead of the queue the moment a slot is free for it.
    blockers={number for numbers in kept_slots(state,set(occupied),lent=False).values() for number in numbers}
    # The Tasks that owe the review comments of a draft train come before every other use of a free seat: the train
    # merges at its slot. A kept slot and a blocker's turn both stand behind them.
    train=[number for number in queue if number!=issue and queue_rank(state,number)==0]
    # A blocker that stands in the slot queue is a started Task: it is served in its place in the queue, like the others.
    # Only a blocker that is not queued is a fresh one, and it comes after the queue.
    if (issue in blockers and issue not in queue) or behalf in blockers:
        if issue not in occupied and free<=0:
            ASKED.pop((state.get("project"),issue if issue in blockers else behalf),None)
            raise CapacityFull("project issue cap reached")
        # Started work is finished before a fresh blocker begins: a blocker takes a seat only when the queue leaves one
        # over, and only one fresh blocker holds a seat while a started Task is queued.
        waiting=[number for number in queue if number!=issue]
        if issue not in occupied and waiting and queue_rank(state,issue)!=0:
            if train and free-len(train)<=0:
                raise CapacityFull("project issue cap reached: the next free team slot is for Task #%d, which owes the review comments of a draft train"%train[0])
            if free-len(waiting)<=0:
                raise CapacityFull("project issue cap reached: the next free team slot is for Task #%d, which started before it"%waiting[0])
            if any(str(number) in map(str,occupied) for number in blockers):
                raise CapacityFull("project issue cap reached: a fresh blocker holds a seat while started Tasks wait")
        # A blocker of a later iteration comes before the other later work, never before work of the earliest open
        # iteration that can start now.
        first=None if issue in occupied else earlier_first(state,issue if issue in blockers else behalf)
        if first:
            raise CapacityFull("project issue cap reached: "+first)
        return
    def keeps():
        held,numbers=sorted(kept.items())[0]
        return f"Task #{numbers[0]}, which Task #{held} waits on"
    if issue in queue:
        # A Task never stands in the way of its own lead's return: what it is counted for is the seat it asks for.
        free=cap-len(set(occupied)-{issue})
        # Started work is finished before a blocker is seated: a kept slot holds back only what stands behind the queue.
        if queue.index(issue)>=free:
            ASKED.pop((state.get("project"),issue),None)
            raise CapacityFull("project issue cap reached: the Task waits for the next free team slot"+
                               "")
        first=earlier_first(state,issue)
        if first:
            raise CapacityFull("project issue cap reached: "+first)
    elif issue is None:
        # A selection with no Task named yet goes ahead while it could seat something: it considers the Tasks a
        # held Task waits on first, and it is what seats a resumed existing PR.
        adopted=[number for number in queue if str(number) not in state.get("tasks",{})]
        # A queued Task of a later iteration does not stand before the earliest open one: selection runs to offer
        # that iteration the seat.
        put_off=[number for number in queue if of_later(state,number)]
        if free<=0 or (free-len(queue)<=0 and not kept and not adopted and not put_off):
            raise CapacityFull("project issue cap reached")
    elif issue not in occupied and free-len(waits_ahead(state,issue,queue))-len(kept)<=0:
        raise CapacityFull("project issue cap reached"+
                           (f": the next free team slot is kept for {keeps()}" if kept and free-len(waits_ahead(state,issue,queue))>0 else ""))


def occupied_issues(state, terminals):
    from .owner_park import parked
    # A released Task that waits for a slot holds none, exactly like a parked one.
    from .review_wait import process_carried
    recorded=state
    from .dispatch_wait import unseated
    # A Task whose dispatch the process holds, with no lead seated, holds no seat either: the hold names what it
    # waits for, and the Task takes its place in the queue when it lifts (dispatch_wait.release).
    from .seat_chain import leadless
    state=dict(state,tasks={key:dict(task,stage="owner-decision") if task.get("slotWait") or unseated(recorded,key) or leadless(recorded,key) else task
                            for key,task in state.get("tasks",{}).items()})
    occupied=set(terminals)
    # A registered blocker whose slot is lent and that has no team holds no seat by its registration alone.
    lent=set(state.get("slotLent",{}))-set(map(str,teamed_issues(state)))
    for key,task in state.get("tasks",{}).items():
        if ("slotEpoch" in task and task["slotEpoch"]==state.get("epoch") and key not in lent and
                task.get("stage") not in {"complete","done","recover-development","await-split-delivery","owner-decision"}
                and key not in state.get("landedTasks",{}) and not process_carried(recorded,key)):
            occupied.add(int(key))
    for receipt, action in state.get("actions",{}).items():
        terminal=action.get("terminal")
        if (not terminal and action.get("transport") == "send-claimed" and action.get("status") == "reserved"
                and action.get("epoch") == state.get("epoch") and type(action.get("issue")) is int):
            terminal = getattr(terminals, "pending_by_receipt", {}).get(receipt)
        issue=action.get("issue")
        if terminal in terminals:
            occupied.discard(terminal)
        if type(issue) is not int:
            continue
        if action.get("stage") in BESIDE_TEAMS or action.get("planningSubject")=="correction":
            # A Requirement's criteria correction is the analyst's work beside the teams, not a Task team.
            continue
        task=state.get("tasks",{}).get(str(issue),{})
        if action.get("stage")=="issue-team" and task.get("stage")=="await-split-delivery":
            continue
        if action["status"]!="settled" and left_behind(recorded,action,terminals):
            # A turn left out when its Task gave up its seat: its worker is gone and the Task waits in the queue.
            continue
        if action["status"]=="settled" and terminal not in terminals and process_carried(recorded,str(issue)):
            # A Task whose lead was stood down and which the process carries holds no seat by a turn that has ended.
            continue
        unfinished=(bool(task) and task.get("stage") not in
                    {"complete","done","recover-development","await-split-delivery","owner-decision"}
                    and str(issue) not in state.get("landedTasks",{}))
        continuing=unfinished and task.get("scope_evidence")
        if action.get("repairPr") and action.get("repairPublication")=="pending":
            continuing=True
        adopted=state.get("migrationInventory",{}).get(str(issue),{})
        if not task and (parked(adopted) or adopted.get("slotWait")):
            # An existing PR that waits for its owner, or for a free slot after its owner resumed it, holds no
            # slot: its team was released.
            continue
        # A settled turn on an existing pull request holds no seat by itself. Its seated lead or an open turn holds
        # it; once both have ended nobody works it, and selection seats it again in its turn.
        if ((terminal in terminals and (action["status"]!="settled" or unfinished)) or (action.get("epoch",state.get("epoch"))==state.get("epoch")
                and (action["status"]!="settled" or continuing))):
            occupied.add(issue)
    for review in state.get("taskPRReviewAttempts",{}).values():
        if review.get("running") and review.get("issue"):
            occupied.add(review["issue"])
    return occupied


def seat_holders(state,terminals,cap=None):
    """One phrase per occupied team seat, in order: the Task, where it stands, and whether anyone works it. With the
    cap, the seats selection leaves free for others are named as well, so the phrases count every seat that is
    taken: a free seat is left for the Task that waits for it in the slot queue (require_slot) and a kept one for the
    blocker of a held Task."""
    teams=state.get("issueTeams",{})
    rows=[]
    for holder in sorted(occupied_issues(state,terminals),key=str):
        if type(holder) is not int:
            rows.append(f"terminal {holder}, which no recorded action owns")
            continue
        task=state.get("tasks",{}).get(str(holder))
        adopted=state.get("migrationInventory",{}).get(str(holder),{})
        lead=state.get("actions",{}).get(teams.get(str(holder))) or {}
        where=(f"at {task.get('stage')}" if task else
               f"existing PR #{adopted['pr']}" if adopted.get("pr") else "with a turn out")
        out=sorted({str(row.get("stage")) for row in state.get("actions",{}).values() if row.get("issue")==holder
                    and row.get("status") not in (None,"settled") and row.get("stage") not in ("issue-team","backlog-filing")})
        if out:
            where+=" with "+", ".join(out)+" out"
        if lead.get("status") not in (None,"settled") and lead.get("terminal") in terminals:
            team=f"its lead open in {lead['terminal']}"
        elif lead.get("status") not in (None,"settled"):
            team="its lead recorded but not running"
        else:
            team="registered and waiting for its lead" if task and task.get("slotEpoch")==state.get("epoch") else "no lead"
        rows.append(f"#{holder} {where}, {team}")
    if cap is not None:
        rows+=seats_left_for_others(state,occupied_issues(state,terminals),cap)
    return rows


def seats_left_for_others(state,occupied,cap):
    """The phrases for the free seats a selection with no Task named leaves alone: the Tasks that wait in the slot
    queue come first, then the blockers a held Task waits on (the same count require_slot makes)."""
    free=cap-len(occupied)
    if free<=0:
        return []
    from .broker import CapacityFull
    def admitted(number):
        # The same refusal the Task meets when it asks for the seat: a Task admission would refuse is given nothing.
        try:
            require_slot(state,set(occupied),cap,number)
            return True
        except CapacityFull:
            return False
    rows=[f"#{number} waits in the slot queue and is given the free seat first"
          for number in [number for number in launchable_queue(state) if admitted(number)][:free]]
    kept=kept_slots(state,set(occupied))
    for held,numbers in sorted(kept.items()):
        if len(rows)<free:
            rows.append(f"a free seat is kept for Task #{numbers[0]}, which Task #{held} waits on")
    return rows


def available_slots(open_sessions, reservations, cap):
    if type(cap) is not int or cap < 1:
        raise Refused("invalid session cap")
    # Reconcile only by verified claim ID. Distinct uncorrelated sessions still count.
    observed = set(open_sessions)
    return max(0, cap - len(observed.union(reservations)))
