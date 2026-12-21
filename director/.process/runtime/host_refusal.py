"""GitHub Actions that refuses to start jobs is an account condition, not a Task's finding.

A hosted job the host never started has no steps and no log, and a failure annotation says why ("recent account payments
have failed"). Every pull request whose checks failed that way waits as a named process wait; no developer, re-run, reopen,
Governor turn or delivery-gate decision is spent on it. The owner gets ONE Alert for the project. The process probes by
re-running one check every PROBE_EVERY seconds, or at once when the Alert is answered; when a job really starts, the
condition ends, the Alert is withdrawn and the waiting pull requests are re-triggered (gate_findings.route, paced)."""
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sys
import time

from .dispatch import Refused
from .journal import Conflict
from .plans import read_plan

PREFIX="host-refused/"
PROBE_EVERY=600
PROBE_WAIT=300
OPTIONS=["fixed"]
# What the host said about a job, by job id: a job is never changed once it has completed.
_said={}


def epoch(stamp):
    try:
        return int(datetime.fromisoformat(str(stamp).replace("Z","+00:00")).timestamp())
    except ValueError:
        return 0


def refusal(slug,job_id,*,job=None,read=None):
    """The host's reason when this failed Actions job was never started (no steps, a failure annotation), else None."""
    if read is None:
        from .tracker import query as read
    if job_id in _said:
        return _said[job_id]
    job=job if job is not None else read(["api",f"repos/{slug}/actions/jobs/{job_id}"])
    text=None
    if job.get("conclusion")=="failure" and not job.get("steps"):
        notes=read(["api",f"repos/{slug}/check-runs/{job_id}/annotations"])
        said=[" ".join(str(row.get("message") or "").split()) for row in notes if row.get("annotation_level") in (None,"failure")]
        text=" ".join(part for part in said if part)[:400] or None
    if job.get("status")=="completed":
        _said[job_id]=text
    return text


def run_refusal(slug,run_id,*,read=None):
    """The host's reason when every failed job of this run was never started, else None."""
    if read is None:
        from .tracker import query as read
    jobs=read(["api",f"repos/{slug}/actions/runs/{run_id}/jobs?filter=latest&per_page=100"]).get("jobs",[])
    failed=[job for job in jobs if job.get("conclusion")=="failure"]
    said=[refusal(slug,job["id"],job=job,read=read) if job.get("id") else None for job in failed]
    return said[0] if failed and all(said) else None


def held(state,row):
    """Whether a failed check still stands under the condition: one that failed before the host recovered is stale,
    and is run again like any other check that failed without a reason."""
    cleared=(state.get("hostRefused") or {}).get("clearedAt")
    return not (cleared and (row.get("completedAt") or 0)<cleared)


def waiting(state):
    """(key, Task) of every Task whose recorded completion check waits on the host for the head it published."""
    found=[]
    for key,task in state.get("tasks",{}).items():
        check=task.get("completionCheck") or {}
        published=task.get("publication") or {}
        if (check.get("hostRefused") and check.get("head")==published.get("head") and not published.get("merged")
                and key not in state.get("landedTasks",{})):
            found.append((key,task))
    return found


def packet(state,text,since,count):
    project=state["project"]
    evidence=(f"GitHub did not start the hosted jobs on {project}: {text} {count} pull request{'' if count==1 else 's'} "
              "wait for it, and nothing merges meanwhile. This is the account's to fix (billing or spending limit). Answer "
              "fixed once it is; the process also probes by running one check again every 10 minutes, and when a job really "
              "starts it re-triggers every waiting pull request and withdraws this Alert.")
    action=PREFIX+str(since)
    return dict(project=project,issue=None,action=action,category="implementation",criteria=[],risk="unknown",
                options=list(OPTIONS),evidence=" ".join(evidence.split()),
                measurement=hashlib.sha256(f"{project}/{action}".encode()).hexdigest())


def alert_text(details):
    return details["reason"],details["evidence"]


def stale(state,rec,details):
    """The Alert is current only while the condition it names stands."""
    if not str(details.get("action")).startswith(PREFIX):
        return False
    cond=state.get("hostRefused") or {}
    return bool(cond.get("clearedAt")) or details["action"]!=PREFIX+str(cond.get("since"))


def apply(state,details,answer,now=None):
    """The owner's answer asks for a probe at once."""
    if isinstance(details,dict) and str(details.get("action")).startswith(PREFIX) and state.get("hostRefused"):
        state["hostRefused"]["answered"]=int(time.time() if now is None else now)


def _update(cfg,store,change):
    for _ in range(8):
        tip,state=store.read()
        if state["project"]!=cfg["project"] or (state.get("owner") or {}).get("machine")!=cfg["machine"]:
            raise Refused("host refusal belongs to another Director")
        if change(state) is False:
            return False
        try:
            store.append(tip,state)
            return True
        except Conflict:
            continue
    raise Conflict("host refusal record busy")


def started(slug,head,since,*,read=None):
    """True when a job of `head` began after `since`, False when one was refused again, None while none has reported."""
    if read is None:
        from .tracker import query as read
    pages=read(["api","--paginate","--slurp",f"repos/{slug}/commits/{head}/check-runs?per_page=100"])
    refused=False
    for page in pages:
        for row in page.get("check_runs",[]):
            if (row.get("app") or {}).get("slug")!="github-actions" or max(epoch(row.get("started_at")),epoch(row.get("completed_at")))<since-5:
                continue
            job=read(["api",f"repos/{slug}/actions/jobs/{row['id']}"])
            if job.get("status")!="completed" or job.get("steps") or job.get("conclusion")=="success":
                return True
            refused=True
    return False if refused else None


def sweep(cfg,store,binding,*,rerun,reopen,member,queue=None,read=None,clock=time.time,out=None):
    """One pass over the condition: record it, raise its one Alert, probe, and end it when a job starts."""
    say=out or (lambda text:print(text,file=sys.stderr,flush=True))
    slug=binding["slug"]
    now=int(clock())
    _,state=store.read()
    if not state or (state.get("owner") or {}).get("machine")!=cfg["machine"]:
        return
    cond=state.get("hostRefused") or {}
    rows=waiting(state)
    live=bool(cond) and not cond.get("clearedAt")
    if rows and not live:
        text=rows[0][1]["completionCheck"]["hostRefused"]
        def open_it(live_state):
            if live_state.get("hostRefused") and not live_state["hostRefused"].get("clearedAt"):
                return False
            live_state["hostRefused"]=dict(text=text,since=now,probeAt=now,alert=None,clearedAt=None)
        _update(cfg,store,open_it)
        say(f"GitHub Actions is not starting jobs on {slug}: {text}; {len(rows)} pull request"
            f"{'' if len(rows)==1 else 's'} wait, and one Alert asks the owner")
        _,state=store.read()
        cond=state["hostRefused"]
        live=True
    if not live:
        return
    if not cond.get("alert"):
        if queue is None:
            from .alerts import queue_question as queue
        key=queue(cfg,store,state["epoch"],packet(state,cond["text"],cond["since"],len(rows)),
                  dict(route="owner",reason=f"GitHub Actions is not starting jobs on {slug}"))
        _update(cfg,store,lambda live_state:live_state["hostRefused"].update(alert=key))
        _,state=store.read()
        cond=state["hostRefused"]
    probe=cond.get("probe")
    if probe:
        outcome=started(slug,probe["head"],probe["at"],read=read)
        if outcome is None and now-probe["at"]>=PROBE_WAIT:
            outcome=False
        if outcome:
            _update(cfg,store,lambda live_state:live_state["hostRefused"].update(clearedAt=now,probe=None))
            say(f"GitHub Actions started a job on {slug} again: the condition is cleared, its Alert is withdrawn and "
                "the waiting pull requests are re-triggered")
        elif outcome is False:
            _update(cfg,store,lambda live_state:live_state["hostRefused"].update(probe=None,probeAt=now,answered=None))
        return
    if not (cond.get("answered") or now-cond.get("probeAt",0)>=PROBE_EVERY) or not rows:
        return
    chosen=sorted(rows,key=lambda pair:(member(state,pair[1]),int(pair[0])))[0]
    key,task=chosen
    carried=bool(member(state,task))
    published=task["publication"]
    try:
        for run in task["completionCheck"].get("runs") or []:
            rerun(slug,run)
            break
        else:
            raise Refused("no run to run again")
    except Refused:
        if carried:
            # Every waiting pull request is carried by a train, which the process never closes: the probe is the re-run of
            # one check alone. A re-run GitHub refuses is tried again at the next interval, and the condition ends when
            # a job of the train's own checks starts (started), not when someone answers.
            _update(cfg,store,lambda live_state:live_state["hostRefused"].update(probeAt=now,answered=None))
            return
        reopen(key,task)
    _update(cfg,store,lambda live_state:live_state["hostRefused"].update(
        probe=dict(key=key,pr=published["pr"],head=published["head"],at=now),probeAt=now,answered=None))
    say(f"Task #{key}: PR #{published['pr']} is probed with its check run again to see whether GitHub starts jobs")


def service_caused(found,slug,*,read=None):
    """Whether this recorded gate finding exists only because the host did not do its job: hosted checks it never started
    (no steps, a failure annotation, no log), or a delivery-gates finding of failed checks that names no failing check
    to correct. Nothing in either is the code's."""
    if not isinstance(found,dict):
        return False
    if found.get("gate")=="delivery-gates":
        failed=set(found.get("failed") or [])
        return "checks" in failed and failed<={"checks","provenance"} and not found.get("checks") and not found.get("threads")
    checks=found.get("checks") or []
    if found.get("gate")!="checks" or found.get("threads") or not checks or any(row.get("excerpt") or row.get("failing") for row in checks):
        return False
    for row in checks:
        job=str(row.get("url") or "").rsplit("/job/",1)
        if len(job)!=2 or not job[1].isdigit() or not refusal(slug,int(job[1]),read=read):
            return False
    return True


def charged(task,storage,slug,*,read=None,load=read_plan):
    """(current, earlier): the digest of the correction or gate decision the Task stands at when the host's failure caused
    it, else None; and the digests of the other findings the Task counted that the host's failure caused."""
    current=task.get("correction") or (task.get("gateCorrection") or {}).get("digest") or (task.get("gateDecision") or {}).get("digest")
    if task.get("stage") not in ("development","adjudicate-delivery-gate","owner-decision"):
        current=None
    own=[]
    for digest in dict.fromkeys([current,*task.get("gateFindings",[]),*task.get("resolved",[])]):
        if not digest:
            continue
        try:
            found=json.loads(load(storage,digest))
        except (OSError,ValueError,TypeError,Refused):
            continue
        if service_caused(found,slug,read=read):
            own.append(digest)
    return (current if current in own else None),[digest for digest in own if digest!=current]


def stranded(state,key,task,storage,slug,*,read=None,load=read_plan):
    """The digest of the correction or decision the Task stands at when the host's failure caused it, else None."""
    return charged(task,storage,slug,read=read,load=load)[0]


def credit_turns(state,issue,task,digest):
    """The development turns that answered this finding are turns the process lost (dispatch.process_fault_turns)."""
    ids=[key for key in state.get("stages",{}).get(f"{issue}/development",[])
         if str(state["actions"][key].get("cause") or "")=="correction/"+digest[:7]
         or state["actions"][key].get("gateEvidence")==digest]
    return [key for key in ids if key not in task.get("processFaultTurns",[])]


def return_stranded(cfg,store,binding,storage,*,read=None,clock=time.time,out=None):
    """What the host's failure charged to a Task is lifted: the correction or decision it was sent for returns it to
    waiting for its hosted checks (a stop or Governor hold made on it is dropped and its Governor cases are credited), the
    findings it counted earlier are uncounted, and the turns that answered them are credited as the process's own fault.
    Idempotent: a lifted finding is no longer recorded."""
    say=out or (lambda text:print(text,file=sys.stderr,flush=True))
    _,state=store.read()
    if not state or (state.get("owner") or {}).get("machine")!=cfg["machine"]:
        return
    from .gate_findings import STAGES
    for key,task in sorted(state.get("tasks",{}).items()):
        if key in state.get("landedTasks",{}) or not task.get("publication") or (task.get("publication") or {}).get("merged"):
            continue
        current,earlier=charged(task,storage,binding["slug"],read=read)
        if not current and not earlier:
            continue
        def back(live):
            task=live["tasks"][key]
            now_current,now_earlier=charged(task,storage,binding["slug"],read=read)
            if (now_current,now_earlier)!=(current,earlier):
                return False
            now=int(clock())
            lost=[]
            for digest in [*([current] if current else []),*earlier]:
                lost+=credit_turns(live,int(key),task,digest)
                task["gateFindings"]=[item for item in task.get("gateFindings",[]) if item!=digest]
                task["resolved"]=[item for item in task.get("resolved",[]) if item!=digest]
            if current:
                credited=bool(task.get("gateCorrection")) and not lost
                for row in live["actions"].values():
                    if row.get("issue")==int(key) and row.get("status") in ("reserved","launched","acknowledged"):
                        row.update(status="settled",disposition="interrupted",settledAt=now)
                if credited:
                    task["ownerTurns"]={name:max(0,count-1) if name in STAGES else count
                                        for name,count in (task.get("ownerTurns") or {}).items()}
                own=task.get("ownerDecision") or {}
                # The Governor cases opened on a stop this failure caused are the process's own fault (dispatch).
                lost+=[name for name in (own.get("asked"),own.get("receipt")) if isinstance(name,str) and name]
                published=task.get("publication") or {}
                for name in ("correction","gateCorrection","gateDecision","ownerDecision","spentStage","publicationError"):
                    task.pop(name,None)
                task.pop("slotResumed",None)
                task.update(stage="verify-task-completion",active=None,completionCheck=dict(
                    next="await-task-checks",head=published.get("head"),pr=published.get("pr"),failed=["checks"],checks=[],
                    evidence=None,outside=[]))
                lead=live["actions"].get(live.get("issueTeams",{}).get(key))
                if lead and lead.get("epoch")==live["epoch"] and lead.get("status")!="settled":
                    lead.update(status="settled",disposition="interrupted",settledAt=now)
            task["processFaultTurns"]=[*task.get("processFaultTurns",[]),*[name for name in dict.fromkeys(lost) if name not in task.get("processFaultTurns",[])]]
        if _update(cfg,store,back):
            say(f"Task #{key} is relieved of what GitHub's failure to start its hosted checks charged to it: "
                f"{'its stop or correction for them is lifted and it waits for its checks; ' if current else ''}"
                f"{len(earlier)} earlier finding(s) are uncounted and the turns they cost are credited as the process's own fault")
