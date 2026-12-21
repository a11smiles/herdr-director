"""A failed hosted check that needs no code change ends by itself.

A development correction opened only by failed hosted checks (a gate correction whose packet lists checks and no review
comments, or a delivery-gate decision that stood on failed checks) is normally answered with a new commit. Some failures
are no code's fault: a runner that broke, a flaky test, a failure in a file the Task's approved scope does not hold. For
those the developer settles on its unchanged head with `checks.json` in its outbox, naming for every failed check the job,
the step, one quoted log line and a class: `environmental` or `outside-scope`. That result is admissible
(broker._verify_developer_head) and the process, not the developer, acts on it (gate_findings.route -> act):

- `environmental`: the failed run is run again on the same head, RERUNS times, SPACING seconds apart, and measured again;
  a check that then passes lets the Task go on to its delivery gate;
- still failing after those re-runs, or `outside-scope`: the failing check is a defect of the project's main or CI, not
  of this Task. One incidental finding is filed through the backlog-filing path naming job, step and log line, one
  "Check fault:" line is logged, and the Task waits on that finding like on a dependency (completionCheck
  await-task-blocker, who it waits for in `blockers`/`waits`) instead of parking. A new head (main merged in) or a check
  that passes ends the wait at the next measurement.

A correction for a review comment or a code finding is not covered: it still needs a commit or a reasoned answer."""
import hashlib
import json
import sys
from pathlib import Path

from .authority import canonical
from .dispatch import Refused,check_epoch
from .journal import Conflict
from .plans import read_plan,save_bytes
from .seat_yield import fault

FILE="checks.json"
CLASSES=("environmental","outside-scope")
SIZE=65536
RERUNS=2          # times the process runs a failed check again for an environmental report
SPACING=600       # seconds between a re-run and the next step
CYCLES=2          # reports of one head whose finding ended with the check still failing, before the delivery-gate decision
SHAPE=('{"<check name>": {"job": "<job>", "step": "<failing step>", "log": "<one quoted log line>", "class": '
       '"environmental" or "outside-scope"}, ...}')
ROUTE=("When a failure needs no code change because it is environmental or flaky, or lies outside this Task's approved "
       "scope, make no commit: write /run/process-outbox/"+FILE+" (or $PROCESS_WORKER_OUTBOX/"+FILE+") as "+SHAPE+" with "
       "one entry for every failed check, and settle approved on your unchanged head. The process then runs the check "
       "again itself, and files the failure as a defect of the project's main or CI if it stays; nothing is parked.")
REFUSED="delivery gate correction requires a new commit for independent verification"
QUOTE="check-fault/"


def names(packet):
    """The failed check names a correction packet lists when it was opened only by failed hosted checks (none for a
    delivery-gate decision that stood on `checks`), or None for any other correction."""
    if not isinstance(packet,dict) or packet.get("threads"):
        return None
    if packet.get("gate")=="checks" and packet.get("checks"):
        return [str(row.get("name")) for row in packet["checks"]]
    if packet.get("gate")=="delivery-gates" and packet.get("failed")==["checks"]:
        return []
    return None


def valid(said,wanted):
    """The report rows of a checks.json, or None unless every failed check is named with a job, step, log line and class."""
    if not isinstance(said,dict) or not said:
        return None
    rows=[]
    for name,value in said.items():
        if not isinstance(name,str) or not name.strip() or not isinstance(value,dict) or value.get("class") not in CLASSES:
            return None
        parts=[" ".join(str(value.get(key) or "").split()) for key in ("job","step","log")]
        if not all(parts):
            return None
        rows.append({"check":name.strip()[:200],"job":parts[0][:200],"step":parts[1][:200],"log":parts[2][:500],"class":value["class"]})
    return rows if all(name in {row["check"] for row in rows} for name in wanted) else None


def written(cfg,action_id,*,area=None):
    """The report a developer left in its outbox, or None."""
    if area is None:
        from .worker_receipts import action_area as area
    try:
        return json.loads((area(cfg,action_id)/"outbox"/FILE).read_bytes()[:SIZE])
    except (OSError,ValueError,Refused):
        return None


def note_report(cfg,store,state,action,request,*,read=None,load=read_plan):
    """Record on a development turn opened only by failed hosted checks that it reports them as needing no code change.
    Its settlement is then taken on the unchanged head (broker._verify_developer_head) and the process acts on the
    report (workflow.finish_stage -> confirm). A result that names less than every failed check is not marked."""
    from .comment_rounds import _packet,_storage
    task=state.get("tasks",{}).get(str(action.get("issue")))
    if (not task or action.get("stage")!="development" or request.get("target")!="approved"
            or action.get("status")!="acknowledged" or action.get("repairPr") or not action.get("gateEvidence")
            or request.get("head")!=action.get("inputHead") or task.get("active")!=action.get("id")
            or (task.get("publication") or {}).get("head")!=action.get("inputHead") or action.get("checkReport")):
        return
    wanted=names(_packet(_storage(cfg),action["gateEvidence"],load))
    rows=None if wanted is None else valid((read or written)(cfg,action["id"]),wanted)
    if not rows:
        return
    for _ in range(8):
        tip,live=store.read()
        turn=live.get("actions",{}).get(action["id"]) or {}
        if turn.get("status")!="acknowledged":
            return
        turn["checkReport"]=rows
        try:
            store.append(tip,live)
            action["checkReport"]=rows
            return
        except Conflict:
            continue


def confirm(task,action):
    """Return a Task whose developer reported failed checks that need no code change to the completion check, which
    measures them again and acts (route -> act). True when it was such a turn."""
    published=task.get("publication") or {}
    if (action.get("stage")!="development" or action.get("disposition")!="approved" or not action.get("checkReport")
            or action.get("head")!=action.get("inputHead") or published.get("head")!=action.get("head")):
        return False
    task.pop("gateCorrection",None)
    task.update(stage="verify-task-completion",correction=None,checkReported=dict(
        head=action["head"],digest=action["gateEvidence"],rows=action["checkReport"],reruns=0,at=0,cycle=0,turn=action["id"]))
    return True


def line(report):
    return "; ".join(f"{row['check']} (job {row['job']}, step {row['step']}, class {row['class']}): \"{row['log']}\""
                     for row in report["rows"])


def waiting(head,published,rows,result,**more):
    return dict(next="await-task-checks",head=head,pr=published.get("pr"),checks=sorted({row["name"] for row in rows}),
                failed=result.get("failed",[]),evidence=result.get("evidence"),outside=[],**more)


def blocked(state,report,head,published,rows,result):
    """The wait of a Task whose failing check is filed as a defect of main or CI, or the report ready to measure again."""
    item=(state.get("incidentalFindings") or {}).get(report.get("finding")) if report.get("finding") else None
    numbers=[number for number in (item or {}).get("blocking") or ([item["number"]] if (item or {}).get("number") else [])
             if str(number) not in state.get("landedTasks",{})]
    done=bool(item) and item.get("status")=="filed" and not numbers
    if done:
        # The finding ended with the check still failing on this head: it is reported and measured again, a bounded number of times.
        if report.get("cycle",0)+1>=CYCLES:
            return None
        return dict(checkReported={key:value for key,value in dict(report,reruns=0,at=0,cycle=report.get("cycle",0)+1).items()
                                   if key not in ("fault","finding")})
    waits=("Task "+" and ".join(f"#{number}" for number in numbers)) if numbers else (
        "the backlog filing of its check fault "+str(report.get("finding") or "")[:12]).rstrip()
    changes=dict(checkReported=report,completionCheck=dict(
        next="await-task-blocker",head=head,pr=published.get("pr"),blockers=numbers,tests=[],failed=result.get("failed",[]),
        evidence=result.get("evidence"),checks=sorted({row["name"] for row in rows}),
        waits=f"{waits}: the failing hosted check is a defect of the project's main or CI, not of this Task"))
    if numbers:
        changes["answerBlockers"]=numbers
    return changes


def act(binding,state,issue,task,head,published,rows,result,*,rerun,unretriable=Refused,now,say=None):
    """The journal changes for a Task whose developer reported its failed checks as needing no code change, measured
    now as `rows`: a run again, a wait for it, the fault filed and waited on, or None when this Task has no such report on this head."""
    report=task.get("checkReported") or {}
    if report.get("head")!=head or not rows:
        return None
    say=say or (lambda text:print(text,file=sys.stderr,flush=True))
    if report.get("fault"):
        return blocked(state,report,head,published,rows,result)
    said={row["check"]:row for row in report["rows"]}
    classes={(said.get(row["name"]) or report["rows"][0])["class"] for row in rows}
    runs=sorted({row["run"] for row in rows if row.get("run")})
    if classes!={"outside-scope"}:
        if report["reruns"] and now-report["at"]<SPACING:
            return dict(completionCheck=waiting(head,published,rows,result))
        if report["reruns"]<RERUNS and runs:
            spent=0
            for run in runs:
                try:
                    rerun(binding["slug"],run)
                except unretriable:
                    spent+=1
            if spent<len(runs):
                return dict(checkReported=dict(report,reruns=report["reruns"]+1,at=now),
                            completionCheck=waiting(head,published,rows,result,rerun=runs))
    found=dict(report,fault=dict(at=now,checks=sorted({row["name"] for row in rows}),runs=runs))
    say(f"Check fault: Task #{issue} PR #{published.get('pr')} on {head[:12]}: {line(report)}. It needs no code change and "
        "stays failed, so it is a defect of the project's main or CI: filed as one incidental finding; the Task waits on it, "
        "is not parked, and is measured again when the check or its head changes")
    return blocked(state,found,head,published,rows,result)


def observation(issue,report):
    return dict(title=("Fix failing hosted check "+", ".join(row["check"] for row in report["rows"]))[:200],
                observed=(f"Task #{issue}'s pull request stays failed on hosted check(s) that need no code change from it. "
                          +line(report))[:8000],
                outcome="Make the failing hosted check pass on the default branch, so that pull requests are not held by it.")


def file_faults(cfg,store,snapshot,enabled):
    """Enter each recorded check fault in the backlog-filing queue once and name it on its Task."""
    changed=False
    for key,task in snapshot.get("tasks",{}).items():
        report=task.get("checkReported") or {}
        if not report.get("fault") or report.get("finding"):
            continue
        try:
            for _ in range(8):
                tip,state=store.read()
                check_epoch(state,snapshot["epoch"])
                live=(state.get("tasks") or {}).get(key) or {}
                mine=live.get("checkReported") or {}
                if not enabled() or state["owner"]!=snapshot["owner"] or not mine.get("fault") or mine.get("finding"):
                    break
                source=f"{QUOTE}{mine['head'][:12]}/{mine.get('cycle',0)}"
                findings=state.setdefault("incidentalFindings",{})
                identity=next((name for name,item in findings.items() if item.get("issue")==int(key) and item.get("source")==source),None)
                if identity is None:
                    digest=save_bytes(Path(cfg["witness"]).with_suffix(".incidental-evidence"),canonical(observation(int(key),mine)))
                    identity=hashlib.sha256(canonical([int(key),digest])).hexdigest()
                    findings.setdefault(identity,dict(issue=int(key),source=source,status="awaiting-architect",digest=digest))
                mine["finding"]=identity
                try:
                    store.append(tip,state)
                    changed=True
                    break
                except Conflict:
                    continue
        except (OSError,KeyError,TypeError,ValueError,RuntimeError,Refused) as error:
            print(f"Task #{key} check fault filing pending: {fault(error)}: {error}",file=sys.stderr,flush=True)
    return changed


def lift(state,issue,record,now):
    """Lift the park of a Task whose development worker's handoff was refused for lack of a route for failed hosted
    checks that need no code change: the process measures the checks itself (the completion check), and a failure that
    stays is given to a developer with the route in its brief. Returns what was done, or None."""
    own=record.get("ownerDecision") or {}
    said=str(own.get("stopped") or own.get("reason") or "")
    gate=record.get("gateCorrection") or {}
    check=record.get("completionCheck") or {}
    if (record.get("stage")!="owner-decision" or not own.get("defect") or REFUSED not in said or not gate.get("digest")
            or record.get("active")):
        return None
    if check.get("failed")!=["checks"] or check.get("head")!=gate.get("head"):
        return None
    from .owner_stop import resume
    asked=state.get("questions",{}).get(own.get("question"))
    if asked and asked.get("state") in ("open","pending"):
        asked["withdrawn"]=True
    resume(state,issue,record,grant=0)
    record.pop("gateCorrection",None)
    record.update(stage="verify-task-completion",correction=None)
    record.pop("slotResumed",None)
    return ("a failed hosted check that needs no code change now has a route: the process measures the checks of this head "
            "itself, runs them again and files a failure that stays; the Task stands at its completion check and no "
            "Governor turn is spent")
