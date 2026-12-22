"""Inspect the exact automation slots due for a project at a supplied instant."""
import argparse
import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from .scheduler import due, latest_due
from .config import broker_config, private_configuration, project_binding
from .train_candidates import train_inventory
from .jobs import MANAGED_JOBS, collect_delivery_queue, collect_progress, start_slot
from .dispatch import Refused
from .director import automation_window
from .build_checks import verify_build
from .authority import canonical
from .plans import save_bytes
from .pull_review import inspect_pull, review_checkout, review_metadata, review_packet
from .delivery import SHA
from .manual_merge import inspect_manual_merge
from .promotion import observe_train, stamp_promotion
from .promotion_matrix import matrix_image, snapshot_matrix
from .train_source import train_source, confirm_train_refs
from .tracker import query, selection_queue, status_queue
from .seat_yield import fault
from .launch_argv import argv_for


def review_inventory(binding,archive=None):
    """Use the project's capped, ordered completed-work queue at the installed entry point."""
    command = Path(__file__).resolve().parents[1] / "scripts/review-queue"
    with review_checkout(binding) as source:
        env = dict(os.environ, PROCESS_PROJECT_ROOT=source["root"])
        reply = subprocess.run([*argv_for(command), "--json"], cwd=source["root"], env=env,
                               capture_output=True, text=True, timeout=300)
    if reply.returncode not in (0, 2):
        raise Refused(f"review queue unavailable (exit {reply.returncode})")
    data = json.loads(reply.stdout)
    rows = data["items"]
    left = data["summary"]["left"]
    if (not isinstance(rows, list) or len(rows) > 150 or data["summary"]["items"] != len(rows)
            or type(left) is not int or left < 0):
        raise Refused("invalid review queue summary")
    candidates = []
    for row in rows:
        pr = row["pr"]
        if pr is None:
            candidates.append(dict(issue=row["issue"], pr=None, reason=row["reason"]))
        else:
            if type(pr) is not int or pr < 1 or not SHA.fullmatch(row["head"]):
                raise Refused("invalid PR identity in review queue")
            candidate = {key:row[key] for key in
                         ("issue","pr","head","mode","last","lastVerdict","findingsCount","legacy","merges","claim")}
            if archive is not None:
                history = {key:row[key] for key in ("issue","pr","head","last","lastVerdict","findings","legacy","merges")}
                candidate["historyEvidence"] = save_bytes(archive,canonical(history))
            candidates.append(candidate)
    return dict(scanned=len(rows), items=candidates, left=left)


def progress_inventory(binding):
    from .iteration import selected_iteration
    selected = selection_queue(binding,datetime.date.today(),selected=selected_iteration(binding))
    not_ready = [row for row in selected["issues"] if row["status"] == "Not Ready"]
    needs_review = status_queue(binding,"Needs Review")["items"]
    issues = query(["issue","list","--repo",binding["slug"],"--state","open","--limit","10",
                    "--json","number,title,author,createdAt"])
    return dict(notReady=[row["issue"] for row in not_ready],needsReview=[row["issue"] for row in needs_review],
                recentOpen=[{"issue":row["number"],"title":row["title"],"author":(row["author"] or {}).get("login"),
                             "createdAt":row["createdAt"]} for row in issues])


class ScheduledJournal:
    """A slot may write only while its original owning Director is still running."""
    def __init__(self, store, current):
        self.store = store
        self.current = current

    def read(self):
        return self.store.read()

    def append(self, revision, state):
        if not self.current(state):
            raise Refused("Director stopped during scheduled inventory")
        return self.store.append(revision, state)


def collect_due(cfg, store, now, read_queue=train_inventory, read_reviews=None, *,
                job_name=None, since=None, observe=observe_train,read_questions=None,read_progress=progress_inventory,
                director_window=automation_window,read_riders=None,budget=300,on_fault=None,resume=False):
    from . import check_budget
    check_budget.start(budget)
    try:
        return _collect_due(cfg,store,now,read_queue,read_reviews,job_name=job_name,since=since,observe=observe,
                            read_questions=read_questions,read_progress=read_progress,director_window=director_window,
                            read_riders=read_riders,on_fault=on_fault,resume=resume)
    finally:
        check_budget.clear()


def _collect_due(cfg, store, now, read_queue, read_reviews, *, job_name, since, observe, read_questions, read_progress,
                 director_window, read_riders, on_fault=None, resume=False):
    train=cfg.get("trainEnabled") is True
    session=cfg.get("sessionTimersEnabled") is True
    if not train and not session:
        return []
    window = director_window(cfg,store.read()[1])
    if window is None:
        return []
    store = ScheduledJournal(store, lambda state: director_window(cfg, state) == window)
    started = datetime.datetime.fromtimestamp(window["sinceMs"]/1000,datetime.timezone.utc)
    since = max(since or now.replace(second=0,microsecond=0)-datetime.timedelta(minutes=1),started)
    if since >= now:
        return []
    binding = project_binding(cfg["worktree"])
    if binding["slug"] != cfg["project"]:
        raise Refused("schedule belongs to a different project")
    plan = schedules(binding)
    options = dict(schedules=plan,train_enabled=train,session_timers=session)
    jobs = (latest_due(cfg["project"],since,now,**options) if since is not None else due(cfg["project"],now,**options))
    if train:
        jobs = jobs + revived_promotions(cfg["project"],store.read()[1],now,jobs,options)
    work = [(job,slot) for job,slot in jobs if job in MANAGED_JOBS and (job_name is None or job == job_name)]
    if resume and job_name:
        # A worker that died left its slot reserved with nothing recorded; the tick after it collects that slot again.
        from .job_detach import unfinished
        work = sorted(set(work)|set(unfinished(store.read()[1],job_name,now)),key=lambda row:row[1])
    if not work:
        return []
    _, state = store.read()
    if not state or (state["owner"] or {}).get("machine") != cfg["machine"]:
        raise Refused("schedule requires current ownership")
    results, failed = [], None
    for job,slot in work:
        if director_window(cfg,store.read()[1]) != window:
            break
        try:
            results.append(collect_job(cfg,store,state,binding,job,slot,now,read_queue=read_queue,read_reviews=read_reviews,
                                       read_questions=read_questions,read_progress=read_progress,observe=observe,
                                       read_riders=read_riders or (riding_trains if read_queue is train_inventory else None)))
        except Exception as error:
            # One job's fault never stops the jobs after it. It is raised once they have run, so the caller knows the
            # tick did not complete and tries it again.
            print(f"Scheduled {job} pending",fault(error),file=sys.stderr,flush=True)
            if on_fault:
                on_fault(error,slot)
            failed = failed or error
    if failed is not None:
        raise failed
    return results


def collect_now(cfg, store, now, job_name, *, read_queue=train_inventory, read_reviews=None, observe=observe_train,
                read_questions=None, read_progress=progress_inventory, director_window=automation_window,
                read_riders=None, budget=300, on_fault=None, bring=None, on_demand=False):
    """Start one managed job on demand: the receipt rows (one) of the manual slot, or of the refusal in words. With `on_demand`
    the request is the process's own (not a person's): the slot is marked so, and a start that is refused or fails leaves no
    slot behind."""
    from . import check_budget
    check_budget.start(budget)
    try:
        return _collect_now(cfg,store,now,job_name,read_queue,read_reviews,observe,read_questions,read_progress,
                            director_window,read_riders,on_fault,bring,on_demand)
    finally:
        check_budget.clear()


def _manual_target(binding,state,job,now,on_demand=False):
    """The slot a manual request would take and the reason it cannot, as (slot, why). A promotion takes the slot of the
    train that is open; a build that would be deferred for a promotion is not started. The process's own request for the
    review job is stopped by the slot that stops it in the broker's eyes (review_on_demand.blocking_slot), no other."""
    from .manual_job import clock, in_flight, manual_slot
    if on_demand and job == "completed-work-review":
        from .review_on_demand import blocking_slot
        blocked = blocking_slot(state,now,False)
        flight = (blocked[0],{"state":blocked[1]}) if blocked else None
    else:
        flight = in_flight(state,job)
    if flight:
        return flight[0],f"already running: {job} {clock(flight[0])} ({flight[1].get('state')})"
    if job != "train-promotion":
        slot = manual_slot(binding["slug"],job,now)
        why = None
        if job == "train-build":
            from .train_slots import build_deferral
            why = build_deferral(binding,state,slot)
        return slot,(f"not started: {why}; its Ready pull requests are for the next train" if why else None)
    from .train_slots import next_promotion
    coming = next_promotion(binding,now)
    if not coming:
        return None,"not started: the project's train has no promotion time"
    held = (state.get("jobs") or {}).get(coming[0])
    if held:
        return coming[0],f"not started: the {clock(coming[0])} promotion is already {held.get('state')}"
    return coming[0],None


PAUSES = (0.5,1,2,4)


def settled(observe,binding,slot):
    """The observation of a renamed train, read again after each pause of PAUSES while the host does not yet show it (a read
    that lags a write is not a failed run); the words of the state it was left in when it never shows."""
    last = "the train is not readable under its new name"
    for pause in (0,)+tuple(PAUSES):
        time.sleep(pause)
        try:
            found = observe(binding,slot)
            if found["train"] is not None:
                return found
            last = "no train is readable under that name yet"
        except (Refused,OSError,subprocess.SubprocessError,ValueError,KeyError) as error:
            last = f"the host's read failed ({str(error)[:200]})"
    from .train_naming import minute_branch
    name = minute_branch(binding["project"]["train"],datetime.datetime.fromisoformat(slot.rsplit("/",1)[-1]))
    return (f"the train was renamed to {name} for this promotion and is not readable under that name ({last}); "
            "run the promotion again and it is taken from there")


def _collect_now(cfg, store, now, job, read_queue, read_reviews, observe, read_questions, read_progress, director_window,
                 read_riders, on_fault=None, bring=None, on_demand=False):
    from .manual_job import clock, discard, mark, receipt, refusal
    group = {"train":cfg.get("trainEnabled") is True,"session-timers":cfg.get("sessionTimersEnabled") is True}
    window = director_window(cfg,store.read()[1])
    if window is None:
        return [refusal(job,None,None,"project Director is stopped")]
    binding = project_binding(cfg["worktree"])
    if binding["slug"] != cfg["project"]:
        raise Refused("schedule belongs to a different project")
    setting = schedules(binding)["jobs"].get(job)
    if setting is None:
        return [refusal(job,None,None,f"the project has no {job} schedule")]
    if not group.get(setting["group"]):
        return [refusal(job,None,None,"managed delivery is paused for this project")]
    store = ScheduledJournal(store, lambda state: director_window(cfg, state) == window)
    _, state = store.read()
    if not state or (state["owner"] or {}).get("machine") != cfg["machine"]:
        raise Refused("schedule requires current ownership")
    if on_demand and job == "completed-work-review":
        from .review_on_demand import release_gone
        # The worker holds the job's lock itself: a slot left with no inventory is the work of one that is gone.
        if release_gone(store,state["epoch"],state,now,False,lambda slot,why:print(
                f"Delivery review slot {slot.rsplit('/',1)[-1]} cleared: {why}",file=sys.stderr,flush=True)):
            _, state = store.read()
    slot, why = _manual_target(binding,state,job,now,on_demand)
    if why:
        return [refusal(job,slot,(state.get("jobs") or {}).get(slot,{}).get("state"),why)]
    if job == "train-promotion":
        # Only a train that is open can be promoted: the promotion of an empty slot would end the slot before its train.
        from .train_naming import adopt, bring_forward, open_names
        coming = slot
        if observe(binding,slot)["train"] is None:
            # A train a run ahead of its slot already renamed for its own minute is the train of this request.
            try:
                found = adopt(binding,state,now)
            except (Refused,OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError) as error:
                return [refusal(job,coming,None,f"not started: {fault(error)}: {str(error)[:300]}")]
            if not found:
                return [refusal(job,slot,None,f"not started: no train is open for the {clock(slot)} promotion "
                                f"(open trains: {open_names(binding)})")]
            slot = found[0]
        else:
            # A promotion run ahead of its slot renames the train to the minute it merges, and takes that minute's slot.
            try:
                slot = (bring or bring_forward)(binding,state,coming,now)
            except Refused as error:
                return [refusal(job,coming,None,f"not started: {error}")]
        if slot != coming:
            seen = settled(observe,binding,slot)
            if isinstance(seen,str):
                return [refusal(job,coming,None,f"not started: {seen}")]
            # The read that showed the renamed train is the observation of its slot: no second read may say otherwise.
            known = {slot:seen}
            observe = (lambda first: lambda b,s: known[s] if s in known else first(b,s))(observe)
    try:
        record = collect_job(cfg,store,state,binding,job,slot,now,read_queue=read_queue,read_reviews=read_reviews,
                             read_questions=read_questions,read_progress=read_progress,observe=observe,
                             read_riders=read_riders or (riding_trains if read_queue is train_inventory else None))
    except Refused as error:
        if on_demand:
            discard(store,state["epoch"],slot)
        return [refusal(job,slot,None,f"not started: {error}")]
    except Exception as error:
        if on_demand:
            discard(store,state["epoch"],slot)
        if on_fault:
            on_fault(error,slot)
        raise
    mark(store,state["epoch"],slot,"onDemand" if on_demand else "manual")
    return [receipt(job,slot,dict(record,onDemand=True) if on_demand else record)]


def slot_rows(cfg, store, job, slot):
    """Read only: the one row of a slot, for the run list that follows it to its end ([] for a slot the journal lacks)."""
    from .manual_job import slot_row
    row = slot_row(store.read()[1] or {},job,slot)
    return [row] if row else []


def revived_promotions(project,state,now,jobs,options):
    """A Director relaunch archives every unfinished slot, and its automation window starts after the slot instant, so a
    promotion slot that was open when the Director was relaunched would never be collected again and its train would wait
    for the next slot. The latest promotion slot since the earliest such archived slot (within the one-day catch-up) is
    collected again: its train is observed afresh, and a train already merged is only reconciled."""
    held = state.get("jobs",{}) if state else {}
    stopped = [slot for slot,row in (state or {}).get("stoppedJobs",{}).items()
               if row.get("job") == "train-promotion" and slot not in held]
    instants = []
    for slot in stopped:
        try:
            instants.append(datetime.datetime.fromisoformat(slot.rsplit("/",1)[-1]))
        except ValueError:
            continue
    if not instants:
        return []
    earliest = min(instants)
    if earliest < now-datetime.timedelta(days=1):
        earliest = now-datetime.timedelta(days=1)
    found = [(job,slot) for job,slot in latest_due(project,earliest-datetime.timedelta(minutes=1),now,**options)
             if job == "train-promotion" and (job,slot) not in jobs
             and held.get(slot,{}).get("state") != "complete"]
    return found


def riding_trains(binding,state):
    """The pull requests that already ride a train which may still merge. A failed read says so and holds nothing
    back: the worst it costs is a pull request listed on two drafts, and the later draft is closed once it is empty."""
    from .train_cleanup import riding
    try:
        return riding(binding,state)
    except (Refused,OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError) as error:
        print("Open train read pending",fault(error),*([str(error)[:300]] if isinstance(error,Refused) else []),
              file=sys.stderr,flush=True)
        return {}


def train_queue(state,binding,read_queue,read_riders=None,cfg=None,slot=None):
    """The Ready inventory a train may carry. A Task that waits on a Question is never delivered, so its pull request
    stays out; for the hourly build, so does a pull request already on a train that may still merge."""
    from .question_hold import without_held
    from .train_cleanup import without_riding
    observed = read_queue(binding, binding["project"]["train"]["readyStatus"])
    if slot and read_riders and isinstance(observed,dict):
        # A member of this slot's train left out only because its measurement ran out of time stays on it.
        from .train_cleanup import kept_members
        observed = kept_members(state,binding,slot,observed)
    observed = without_held(state,observed)
    if read_riders and observed.get("candidates"):
        observed = without_riding(observed,read_riders(binding,state))
    if cfg and isinstance(observed,dict) and observed.get("candidates"):
        # A band computed before the process recorded its developer turns' notes is wrong: no pull request joins a
        # train until they are recorded and its block rewritten.
        from .metadata_assessment import without_unrecorded
        observed = without_unrecorded(cfg,state,binding,observed)
    if cfg and isinstance(observed,dict) and observed.get("candidates"):
        # A block the process could not repair is its open defect: the pull request joins no train until it validates.
        from .metadata_owners import held,without_held as without_defects
        try:
            observed = without_defects(observed,held(cfg))
        except (OSError,KeyError,TypeError,ValueError):
            pass
    if slot and read_riders and isinstance(observed,dict):
        from .train_cleanup import kept_members,report_losses
        observed = kept_members(state,binding,slot,observed)
        report_losses(binding,slot,observed)
    return observed


def collect_job(cfg,store,state,binding,job,slot,now,*,read_queue,read_reviews,read_questions,read_progress,observe,
                read_riders=None):
    """Record one due slot of one managed job and return its journal record."""
    if job == "coaching":
        from .coaching import prepare_window
        return prepare_window(cfg,store,state["epoch"],slot)
    if job == "review-repair":
        from .review_repair import collect
        return collect(cfg,store,state["epoch"],slot,binding,now.date())
    if job == "stall-watchdog":
        from .stall_watch import policy, tick
        return tick(cfg,store,state["epoch"],int(now.timestamp()),*policy(binding),watchdog_slot=slot)
    if job == "progress":
        return collect_progress(store,cfg["machine"],state["epoch"],slot,int(now.timestamp()),
                                lambda:read_progress(binding),Path(cfg["witness"]).with_suffix(".progress-evidence"))
    if job == "train-promotion":
        _, record = start_slot(store,state["epoch"],job,slot,{"train-promotion"})
        if record["state"] != "complete":
            observation = observe(binding,slot)
            record = stamp_promotion(store,cfg["machine"],state["epoch"],slot,observation,None)
        return record
    def load():
        if job=="train-build" and read_riders:
            # A train named for a promotion it cannot merge at is renamed before this build reads the inventory.
            from .train_naming import correct_names
            correct_names(binding,state,slot)
        if job=="question-sweep":
            if read_questions:
                return read_questions(binding)
            from .question_sweep import answered_board
            board=answered_board(binding,"Answered",queue=status_queue)
            try:
                from .question_sweep import repair_candidates
                held={row["issue"] for row in board["items"]}
                board=dict(board,items=board["items"]+[row for row in repair_candidates(binding,state) if row["issue"] not in held])
            except (OSError,ValueError,KeyError,RuntimeError,subprocess.SubprocessError) as error:
                # A Question that could not be read stays for the next sweep; the answered ones are not held back.
                print("Question reassessment read pending",fault(error),file=sys.stderr,flush=True)
            return board
        if job == "completed-work-review":
            if read_reviews is not None:
                return read_reviews(binding)
            return review_inventory(binding,Path(cfg["witness"]).with_suffix(".review-evidence"))
        if job == "train-build":
            from .train_slots import build_deferral
            why = build_deferral(binding,state,slot)
            if why:
                print(f"Train build {slot.rsplit('/',1)[-1]} deferred: {why}; its Ready pull requests are for the next train",
                      file=sys.stderr,flush=True)
                return dict(items=[],scanned=0,deferred=why)
            from . import train_measure
            from .train_cleanup import slot_members
            train_measure.FIRST = slot_members(binding,slot)
        return train_queue(state,binding,read_queue,read_riders if job == "train-build" else None,cfg,
                           slot if job == "train-build" else None)
    lock = Path(cfg["cache"])/"train-build.lock" if job == "train-build" and cfg.get("cache") else None
    if job == "train-build":
        from . import train_measure
        train_measure.PHASES.clear()
        train_measure.MEASURED_DIR = Path(cfg["cache"])/"train-measured" if cfg.get("cache") else None
    began = time.monotonic()
    try:
        record = collect_delivery_queue(store,cfg["machine"],state["epoch"],job,slot,load,*([lock] if lock else []))
    finally:
        if job == "train-build":
            train_measure.MEASURED_DIR = None
            train_measure.FIRST = frozenset()
    if job == "train-build" and isinstance(record,dict) and not record.get("running") and train_measure.PHASES:
        train_measure.PHASES["assembly"] = max(0,time.monotonic()-began-sum(train_measure.PHASES.values()))
        print(train_measure.report(slot,len(record.get("candidates") or ())),file=sys.stderr,flush=True)
    if (job == "train-build" and isinstance(record,dict) and record.get("state") == "complete"
            and record.get("result") == "empty-train"):
        if not keep_train_open(record):
            close_emptied_draft_train(binding,slot)
    return record


def keep_train_open(record):
    """True, and a "Train fault:" line, when a build ended with no member only because their measurement ran out of
    time ("not ready this build"): a transient state closes no train; it stays open and the next build measures again."""
    from .train_cleanup import pending_rows
    waiting = pending_rows(record)
    if waiting:
        print("Train fault: the build ended with no member and its train stays open: "
              +"; ".join("PR #%s %s"%(row.get("pr"),row["detail"]) for row in waiting),file=sys.stderr,flush=True)
    return bool(waiting)


def close_emptied_draft_train(binding,slot):
    """An hourly build that found nothing to carry ends without the assembler: the draft it owns, if any, is closed here.
    A failed read or close is said and tried again by the next hourly build."""
    from .train_cleanup import close_emptied_draft
    try:
        number = close_emptied_draft(binding,slot)
    except Exception as error:
        # Best effort: the build's own record is already kept, whatever this step could not read or close.
        print("Empty train close pending",fault(error),*([str(error)[:300]] if isinstance(error,Refused) else []),
              file=sys.stderr,flush=True)
        return None
    if number:
        print(f"Train PR #{number} closed: no Ready pull request is left for it",file=sys.stderr,flush=True)
    return number


def schedules(project):
    from .settings import schedule_settings
    root = Path(project["root"])
    old = root/".process/project/schedules.json"
    if not old.exists():
        return schedule_settings(project["project"])
    file = old.resolve(strict=True)
    if not file.is_relative_to(root):
        raise ValueError("schedule escaped project")
    return json.loads(file.read_text())


def build_parser():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation",choices=["due","queue","review","review-packet","metadata","inspect-merge","verify-build","verify-matrix"])
    parser.add_argument("--issue",type=int)
    parser.add_argument("--previous-head")
    parser.add_argument("--base")
    parser.add_argument("--image")
    parser.add_argument("--evidence-dir",type=Path)
    parser.add_argument("--project",type=Path,required=True)
    parser.add_argument("--at")
    parser.add_argument("--since")
    parser.add_argument("--job",choices=["completed-work-review","train-build"])
    parser.add_argument("--pr",type=int)
    parser.add_argument("--head")
    parser.add_argument("--train-enabled",action="store_true")
    parser.add_argument("--session-timers",action="store_true")
    return parser


def register_matrix_executor(project,image):
    """A registered native matrix pins the verification image and supplies the executor."""
    registered = broker_config(project["slug"])
    if os.path.lexists(registered):
        config = private_configuration(registered)
        if config["project"] != project["slug"]:
            raise Refused("registered matrix belongs to another project")
        if "matrixExecutor" in config:
            if matrix_image(config) != image:
                raise Refused("verification requires the registered native matrix image")
            project["matrixExecutor"] = config["matrixExecutor"]


def verify_matrix_command(parser,args,project):
    if (not all((args.pr,args.base,args.head,args.image,args.evidence_dir)) or
            any((args.issue,args.previous_head,args.at,args.since,args.job,args.train_enabled,args.session_timers))):
        parser.error("verify-matrix requires project, PR, base, head, image and evidence directory")
    register_matrix_executor(project,args.image)
    train = dict(pr=args.pr,base=args.base,head=args.head)
    with tempfile.TemporaryDirectory(prefix="train-source-") as tmp:
        source = train_source(Path(tmp),project,train)
        policy = json.loads(subprocess.check_output(["git","--no-replace-objects","-C",source,
                            "show",args.base+":.process/project.json"],timeout=30))
        rows = [row["id"] for row in policy["matrix"]]
        result = snapshot_matrix(project,source,train,args.image,rows,lambda data:save_bytes(args.evidence_dir,data))
        confirm_train_refs(project,train)
    print(json.dumps(result))
    parser.exit(result["exit"])


def verify_build_command(parser,args,project):
    if (not all((args.base,args.head,args.image,args.evidence_dir)) or any((args.pr,args.issue,args.previous_head,
            args.at,args.since,args.job,args.train_enabled,args.session_timers))):
        parser.error("verify-build requires project, default-branch base, train head, image and evidence directory")
    result = verify_build(project,args.base,args.head,args.image,archive=lambda log:save_bytes(args.evidence_dir,log))
    print(json.dumps(result))
    if not result["passed"]:
        parser.exit(1)


def review_packet_command(parser,args,project):
    if not all((args.issue,args.pr,args.head)) or any((args.at,args.since,args.job,args.train_enabled,args.session_timers)):
        parser.error("review-packet requires project, Task, PR and expected head")
    archive = (lambda data:save_bytes(args.evidence_dir,data)) if args.evidence_dir else None
    print(json.dumps(review_packet(project,args.issue,args.pr,args.head,args.previous_head,archive)))


def inspect_command(parser,args,project):
    if not args.pr or not args.head or args.job or args.at or args.train_enabled or args.session_timers:
        parser.error("review requires project, PR and expected head")
    inspect = {"review":inspect_pull,"metadata":review_metadata,"inspect-merge":inspect_manual_merge}[args.operation]
    print(json.dumps(inspect(project,args.pr,args.head)))


def queue_command(parser,args,project):
    if not args.job or args.at or args.train_enabled or args.session_timers:
        parser.error("queue requires a job and project")
    if args.job == "completed-work-review":
        inventory = review_inventory(project)
    else:
        inventory = train_inventory(project, project["project"]["train"]["readyStatus"])
    print(json.dumps(inventory))


def due_command(parser,args,project):
    if not args.at or args.job:
        parser.error("due requires a timestamp and project")
    plan=schedules(project)
    end = datetime.datetime.fromisoformat(args.at)
    options = dict(schedules=plan,train_enabled=args.train_enabled,session_timers=args.session_timers)
    if args.since:
        jobs = latest_due(project["slug"],datetime.datetime.fromisoformat(args.since),end,**options)
    else:
        jobs = due(project["slug"],end,**options)
    print(json.dumps([{"job":n,"slot":s} for n,s in jobs]))


def reject_misplaced_options(parser,args):
    """Options that belong to another operation are refused, in the order the operations claim them."""
    if args.base or args.image or (args.evidence_dir and args.operation != "review-packet"):
        parser.error("unexpected verification options for this operation")


def main(argv=None):
    parser=build_parser()
    args=parser.parse_args(argv)
    try:
        project=project_binding(args.project)
        if args.operation == "verify-matrix":
            return verify_matrix_command(parser,args,project)
        if args.operation == "verify-build":
            return verify_build_command(parser,args,project)
        reject_misplaced_options(parser,args)
        if args.operation == "review-packet":
            return review_packet_command(parser,args,project)
        if args.issue is not None or args.previous_head is not None:
            parser.error("issue and previous-head belong to review-packet")
        if args.since and args.operation != "due":
            parser.error("--since belongs to due")
        if args.operation in {"review","metadata","inspect-merge"}:
            return inspect_command(parser,args,project)
        if args.pr is not None or args.head is not None:
            parser.error("PR and head belong to review")
        if args.operation == "queue":
            return queue_command(parser,args,project)
        due_command(parser,args,project)
    except (OSError,ValueError,KeyError,TypeError,RuntimeError,subprocess.SubprocessError) as error:parser.exit(2,str(error)+"\n")
