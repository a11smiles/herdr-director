"""Give every failed delivery gate of a published Task an owner, so `resolve-task-gates` is never a dead end.

A hosted check that failed for a reason in its log, and a review thread nobody resolved, are findings: the process
records what failed and returns the Task to development, and the corrected head is reviewed again and published to
the same PR. A check that failed without a reason in its log (cancelled, timed out, no failure line) is run again
first. Every other failed gate has the owner OWNERS names; one that stands unchanged goes to the delivery-gate
decision instead of waiting on an idle lead."""
import json
import re
import subprocess
import sys
import time

from .authority import canonical
from .dispatch import Refused
from .plans import read_plan,save_bytes
from .seat_yield import fault
from . import host_refusal
from .check_report import ROUTE as CHECK_ROUTE


STAGES=("development","conformance","qa","completion")
RERUNS=2
MAX_FINDINGS=3
STALLED_SECONDS=1800
EXCERPT_LINES=120
EXCERPT_BYTES=8000
BAD={"failure","timed_out","cancelled","startup_failure","action_required"}
# Who resolves each gate the completion check can report as failed.
OWNERS={
    "checks":"development: the failing check's log excerpt is the finding (gate_findings.route); a check that failed "
             "without a reason in its log is run again first",
    "threads":"development: the unresolved review comments are the finding (gate_findings.route); the process "
              "resolves them once the corrected head is published",
    "mergeable":"development: the process prepares the merge of the default branch (base_merge.route)",
    "security":"development: the failing security review's findings (task_security.security_correction)",
    "provenance":"qa: the report's failed claims return to the analyst (task_publication.provenance_handoff); a failed "
                 "claim outside the current QA report returns to the architect who wrote the description "
                 "(gate_findings.provenance_claims)",
    "metadata":"process: the registered writer fills the block (metadata_assessment), then the correction turn",
    "delivery-check":"decision: the delivery-gate decision (gate_findings.stalled); a line of the description the check "
                     "faults goes back first to the architect who wrote it (gate_findings.description_returned)",
    "criteria":"decision: the delivery-gate decision (gate_findings.stalled)",
    "reviewed":"decision: the delivery-gate decision (gate_findings.stalled)",
    "qa":"decision: the delivery-gate decision (gate_findings.stalled)",
    "trunk":"decision: the delivery-gate decision (gate_findings.stalled)",
    "exemptions":"decision: the delivery-gate decision (gate_findings.stalled)",
    "draft":"process: the process marks the Task's pull request ready for review once every other gate is met "
            "(gate_findings.ready_draft); the delivery-gate decision only when GitHub refuses that write",
}
FINDING_GATES=("checks","threads")
# Stages that already own a published Task's failed gates, or wait on a decision about them.
SETTLED_STAGES=frozenset(("publish-task-pr","verify-task-completion","development","recover-development","complete",
                          "owner-decision","adjudicate-delivery-gate","adjudicate-review-scope"))
TEST_FILE=re.compile(r"(?:FAIL|FAILED|ERROR)[: ]+([\w@./-]+\.[A-Za-z]{1,5})(?=$|[\s:(])")
ANSI=re.compile(r"(?:\x1b|\^\[)\[[0-9;]*[A-Za-z]")
STAMP=re.compile(r"^﻿?[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z ")
MARKER=re.compile(r"fail|error|●|✕|✗|\bnot ok\b|traceback|panicked|exception",re.IGNORECASE)
NOISE=re.compile(r"##\[error\]Process completed with exit code|ELIFECYCLE|\bPASS\b|\|.*\||\b0 (?:failed|errors?|failures)\b|"
                 r"##\[(?:group|endgroup)\]|continue-on-error|fail-fast|--fail|failOn|FORCE_COLOR|"
                 r"error-?level|if: *failure\(\)",re.IGNORECASE)
WRAPPER=re.compile(r"##\[error\]Process completed with exit code|ELIFECYCLE|##\[(?:group|endgroup)\]")
NAMED=re.compile(r"(?:^|\s)(?:FAIL|FAILED|ERROR)[: ]|●|✕|✗|\bnot ok\b")
THREADS="""
query($id:ID!) { node(id:$id) { ... on PullRequestReviewThread { id isResolved isOutdated diffSide path line
  comments(first:1) { nodes { author { login } body createdAt } } } } }
"""
RESOLVE="mutation($id:ID!) { resolveReviewThread(input:{threadId:$id}) { thread { id isResolved } } }"


def clean(line):
    """One log line as its step printed it: no job and step columns, timestamp or colour codes."""
    text=line.rsplit("\t",1)[-1] if "\t" in line else line
    return ANSI.sub("",STAMP.sub("",text)).rstrip()


def excerpt(log):
    """(the failing names, a bounded excerpt) of a failed job's log: each line that names a failure with the lines
    that follow it. Both are empty when the log gives no reason, which is how an infrastructure failure reads."""
    lines=[clean(line) for line in log.splitlines()]
    marked=[index for index,line in enumerate(lines) if MARKER.search(line) and not NOISE.search(line)]
    if not marked:
        return [],""
    names,seen=[],set()
    for index in marked:
        line=lines[index].strip()
        if NAMED.search(lines[index]) and line not in seen and len(names)<20 and not line.endswith("● Console"):
            seen.add(line)
            names.append(line[:300])
    # The lines that name a failing test come first, each with the assertion that follows it; other error lines
    # share what is left of the bound.
    named=[index for index in marked if NAMED.search(lines[index])]
    # A test runner's captured console output is not the failure: the failing tests are shown before it.
    named.sort(key=lambda index:(lines[index].rstrip().endswith("● Console"),index))
    kept,shown,size=[],set(),0
    blocks=[index for index in named if "●" in lines[index] or "Traceback" in lines[index]]
    for index,reach in ([(index,2) for index in named if index not in blocks]+[(index,40) for index in blocks]
                        +[(index,6) for index in marked if index not in set(named)]):
        for at in range(index,min(index+reach,len(lines))):
            line=lines[at]
            if at in shown or not line.strip() or WRAPPER.search(line):
                continue
            shown.add(at)
            if line in kept:
                continue
            line=line[:300]
            if len(kept)>=EXCERPT_LINES or size+len(line)>EXCERPT_BYTES:
                return names,"\n".join(kept+["[excerpt cut here; the full log is at the check's link]"])
            kept.append(line)
            size+=len(line)+1
    return names,"\n".join(kept)


def job_log(slug,job,*,run=subprocess.run):
    """The failed steps' log of one Actions job; empty when the host no longer has it."""
    reply=run(["gh","run","view","--job",str(job),"--log-failed","-R",slug],capture_output=True,text=True,
              stdin=subprocess.DEVNULL,timeout=180)
    return reply.stdout if reply.returncode==0 else ""


def failed_checks(binding,head,*,read=None,log=job_log):
    """The hosted checks that concluded badly on `head`, newest run of each name: its conclusion, link, failed step,
    run and attempt, the failing names and a log excerpt, and whether the log gives a reason (`real`)."""
    if read is None:
        from .tracker import query as read
    slug=binding["slug"]
    pages=read(["api","--paginate","--slurp",f"repos/{slug}/commits/{head}/check-runs?per_page=100"])
    newest={}
    for page in pages:
        for row in page.get("check_runs",[]):
            if row["name"] not in newest or row["id"]>newest[row["name"]]["id"]:
                newest[row["name"]]=row
    found=[]
    for name,row in sorted(newest.items()):
        if row.get("status")!="completed" or row.get("conclusion") not in BAD:
            continue
        entry=dict(name=name,conclusion=row["conclusion"],url=row.get("html_url") or row.get("details_url"),
                   run=None,attempt=None,step=None,failing=[],excerpt="",real=row["conclusion"]=="failure")
        if ((row.get("app") or {}).get("slug"))=="github-actions":
            try:
                job=read(["api",f"repos/{slug}/actions/jobs/{row['id']}"])
            except Refused:
                job={}
            steps=[step["name"] for step in job.get("steps",[]) if step.get("conclusion")=="failure"]
            entry.update(run=job.get("run_id"),attempt=job.get("run_attempt") or 1,step=steps[0] if steps else None)
            # A job the host never started (no steps, a failure annotation) has no log and is no failure of the code.
            entry["hostRefused"]=host_refusal.refusal(slug,row["id"],job=job,read=read) if row["conclusion"]=="failure" else None
            entry["completedAt"]=host_refusal.epoch(row.get("completed_at"))
            entry["failing"],entry["excerpt"]=(excerpt(log(slug,row["id"])) if row["conclusion"]=="failure" and not entry["hostRefused"]
                                               else ([],""))
            # A job that failed with no failure line in its log is an infrastructure failure until it repeats.
            entry["real"]=row["conclusion"]=="failure" and bool(entry["excerpt"])
        found.append(entry)
    return found


def changed_files(binding,pr,*,read=None):
    """The paths the pull request changes, or None when the host does not say."""
    if read is None:
        from .tracker import query as read
    try:
        return [row["path"] for row in read(["pr","view",str(pr),"--repo",binding["slug"],"--json","files"])["files"]]
    except (Refused,KeyError,TypeError):
        return None


def outside_diff(row,files):
    """Whether every test file a failed check names is one the pull request does not change. Such a failure is
    more often the default branch or a loaded runner than the Task's change, so it is run again first."""
    named={match.group(1) for line in row.get("failing",[]) for match in [TEST_FILE.search(line)] if match}
    if not named or files is None:
        return False
    return not any(path==name or path.endswith("/"+name) for name in named for path in files)


def debt_tasks(binding,tests,*,read=None):
    """The open debt Tasks that name one of these test files: the work that owns a test failing outside every diff."""
    if read is None:
        from .tracker import query as read
    label=(binding.get("project") or {}).get("labels",{}).get("debt") or "debt"
    found=set()
    for name in tests:
        query=f'repo:{binding["slug"]} is:issue is:open label:{label} "{name.rsplit("/",1)[-1]}" in:title,body'
        for row in read(["api","-X","GET","search/issues","-f","q="+query]).get("items",[]):
            if (row.get("type") or {}).get("name") in (None,"Task"):
                found.add(row["number"])
    return sorted(found)


def outside_failure(binding,pr,head,*,measure=failed_checks,files=changed_files,rerun=None,reran=None,
                    find=debt_tasks,extra=0):
    """What to do with a head whose hosted checks failed only on tests in files the pull request does not change, or
    with no reason in the log. While re-runs remain the failed jobs are run again: dict(next="rerun"). Once they are
    spent: dict(next="blocked") with the test files and the open debt Tasks that name them. None when nothing
    failed or a failure is the pull request's own, which its developer corrects."""
    rows=measure(binding,head)
    changed=files(binding,pr) if any(row["real"] for row in rows) else None
    for row in rows:
        row["outside"]=bool(row["real"] and outside_diff(row,changed))
    if not rows or any(row["real"] and not row["outside"] for row in rows):
        return None
    again=[row for row in rows if row.get("run") and (row.get("attempt") or 1)<=RERUNS+extra]
    if again:
        for run_id,attempt in sorted({(row["run"],row.get("attempt") or 1) for row in again}):
            if reran is None or (run_id,attempt) not in reran:
                (rerun or rerun_failed)(binding["slug"],run_id)
                if reran is not None:
                    reran.add((run_id,attempt))
        return dict(next="rerun",checks=sorted(row["name"] for row in again),runs=sorted({row["run"] for row in again}),
                    outside=sorted(row["name"] for row in again if row["outside"]))
    tests=sorted({found.group(1) for row in rows if row["outside"] for line in row.get("failing",[])
                  for found in [TEST_FILE.search(line)] if found})
    if not tests:
        return None
    return dict(next="blocked",tests=tests,checks=sorted(row["name"] for row in rows if row["outside"]),debt=find(binding,tests))


def finding_files(storage,digest,*,load=read_plan):
    """The files a gate finding names: where each unresolved review comment sits, each failing test file, and
    each file left in conflict. A correction of that finding may change them whatever its plan's scope lists."""
    try:
        packet=json.loads(load(storage,digest))
    except (OSError,ValueError):
        return []
    named={row["path"] for row in packet.get("threads",[]) if row.get("path")}
    named.update(found.group(1) for row in packet.get("checks",[]) for line in row.get("failing",[])
                 for found in [TEST_FILE.search(line)] if found)
    named.update(packet.get("files",[]) if packet.get("gate") in ("base-moved","train-conflict") else [])
    return sorted(named)


def running(binding,head,*,read=None):
    """Whether a hosted check is still running on `head`."""
    if read is None:
        from .tracker import query as read
    pages=read(["api","--paginate","--slurp",f"repos/{binding['slug']}/commits/{head}/check-runs?per_page=100"])
    return any(row.get("status")!="completed" for page in pages for row in page.get("check_runs",[]))


def parked(state,task):
    """Whether a Task sits in a stage the completion check does not visit while its recorded check still says the
    published head failed a gate this module owns. Such a Task is routed from where it is: a review or handoff of
    the same head cannot change what the hosted check said."""
    check=task.get("completionCheck") or {}
    published=task.get("publication") or {}
    artifact=state.get("actions",{}).get(task.get("artifact")) or {}
    owed=(check.get("next") in {"resolve-task-gates","await-task-blocker"}
          or (check.get("next")=="await-task-checks" and (check.get("rerun") or check.get("reopened") or check.get("hostRefused"))))
    return bool(owed and not task.get("ownerDecision") and task.get("stage") not in SETTLED_STAGES and not task.get("active") and published.get("pr")
                and not published.get("merged") and check.get("head")==published.get("head")==artifact.get("head")
                and any(name in FINDING_GATES for name in check.get("failed",[]))
                and not (task.get("gateCorrection") or task.get("correction") or task.get("gateDecision")))


# How long the checks of a pull request the process opened again may take to start before they count as failed again.
REOPEN_WAIT=900


def set_pull_state(slug,pr,value,*,run=subprocess.run):
    """Close or open a pull request; the reply of the host."""
    return run(["gh","api","-X","PATCH",f"repos/{slug}/pulls/{pr}","-f","state="+value],text=True,capture_output=True,
               stdin=subprocess.DEVNULL,timeout=90)


def open_pull(slug,pr,*,run=subprocess.run):
    """Open a closed pull request again, trying three times; Refused when the host will not."""
    for _ in range(3):
        opened=set_pull_state(slug,pr,"open",run=run)
        if not opened.returncode:
            return
    raise Refused("the pull request could not be opened again: "+" ".join(opened.stderr.split())[:300])


def reopen_pull(slug,pr,*,run=subprocess.run):
    """Close the Task's pull request and open it again: GitHub starts the hosted checks afresh on the same head, which
    needs no developer and no new commit. The caller records `checksReopening` before this runs, and a pass that finds
    that marker with the pull request still closed opens it (task_publication._finish_reopen)."""
    closed=set_pull_state(slug,pr,"closed",run=run)
    if closed.returncode:
        raise Refused("the pull request could not be closed to start its hosted checks again: "+" ".join(closed.stderr.split())[:300])
    open_pull(slug,pr,run=run)


def told(row):
    """Whether a failed check carries text a developer can act on: the failing names or lines of its log."""
    return bool(row.get("excerpt") or row.get("failing"))


class Unretriable(Refused):
    """GitHub will not run this hosted check again by any means the process has: it is a finding for the Task's team."""


# What GitHub says of a run that is refused for good (too old, a superseded head, a trigger that cannot be retried),
# as opposed to a host that is down for a moment.
REFUSED_FOR_GOOD=re.compile(r"cannot be retried|cannot be re-?run|HTTP (?:403|404|409|422)")


def rerun_failed(slug,run_id,*,run=subprocess.run):
    """Run a failed hosted check again. The failed jobs first; when GitHub refuses that for good, the check suite is
    re-requested, then the whole run is started afresh. Raises Unretriable once none of them is allowed, and Refused
    when the host merely did not answer."""
    def post(path):
        return run(["gh","api","-X","POST",path],text=True,capture_output=True,stdin=subprocess.DEVNULL,timeout=90)
    reply=post(f"repos/{slug}/actions/runs/{run_id}/rerun-failed-jobs")
    if not reply.returncode:
        return
    said=[" ".join(reply.stderr.split())[:300]]
    if not REFUSED_FOR_GOOD.search(reply.stderr):
        raise Refused("the hosted check could not be run again: "+said[0])
    suite=run(["gh","api",f"repos/{slug}/actions/runs/{run_id}","--jq",".check_suite_id"],text=True,capture_output=True,
              stdin=subprocess.DEVNULL,timeout=90)
    paths=[f"repos/{slug}/check-suites/{suite.stdout.strip()}/rerequest"] if suite.returncode==0 and suite.stdout.strip().isdigit() else []
    for path in paths+[f"repos/{slug}/actions/runs/{run_id}/rerun"]:
        again=post(path)
        if not again.returncode:
            return
        said.append(" ".join(again.stderr.split())[:200])
        if not REFUSED_FOR_GOOD.search(again.stderr):
            raise Refused("the hosted check could not be run again: "+said[-1])
    raise Unretriable("the hosted check could not be run again by any means: "+"; ".join(said))


def thread_comments(binding,unresolved,*,read=None):
    """The unresolved review threads with the comment that opened each. The list comes from an earlier measurement, so
    each thread is read again here and one GitHub reports resolved is left out: a thread the process just resolved is
    not owed a second round because the measurement that listed it is older than the resolution."""
    if read is None:
        from .tracker import query as read
    rows=[]
    for row in unresolved[:30]:
        entry=dict(thread=row["thread"],path=row.get("path"),line=row.get("line"),author=None,body="",
                   **{name:row[name] for name in ("start","outdated","side") if row.get(name) is not None})
        if row.get("train"):
            entry["train"]=row["train"]
        if row.get("general"):
            # A comment carried to the pull request as a general comment has no thread to read: its text is its own.
            rows.append(dict(entry,general=True,url=row.get("url"),author=row.get("author"),body=(row.get("body") or "")[:2000]))
            continue
        try:
            node=(read(["api","graphql","-f","query="+THREADS,"-f","id="+row["thread"]]).get("data") or {}).get("node") or {}
            if node.get("isResolved") is True:
                continue
            first=((node.get("comments") or {}).get("nodes") or [{}])[0]
            entry.update(author=(first.get("author") or {}).get("login"),body=(first.get("body") or "")[:2000])
            entry.update(side=node.get("diffSide"),outdated=node.get("isOutdated"))
            if first.get("createdAt"):
                entry["at"]=first["createdAt"]
        except (Refused,KeyError,TypeError,AttributeError):
            pass
        rows.append(entry)
    return rows


def carried_elsewhere(state,issue,task):
    """{check: backlog Requirement} for each check this Task carries as not run whose run is filed in the backlog."""
    names={row.get("check") for row in [*task.get("unavailableProbes",[]),*task.get("unverifiedChecks",[])]}|set(task.get("unverifiedNoted",[]))
    found={}
    for item in state.get("incidentalFindings",{}).values():
        check=str(item.get("source") or "").removeprefix("carried-check/")
        if (item.get("issue")==issue and item.get("source")==f"carried-check/{check}" and check in names
                and item.get("status")=="filed" and type(item.get("requirement")) is int):
            found[check]=item["requirement"]
    return found


def handled_elsewhere(binding,state,issue,published,head,threads,*,close=None):
    """(the threads that stay, the threads answered) of a gate's open comments. A comment that names a check the Task's
    own record carries as not run, with its run filed as a backlog item, cannot be satisfied before merge: it is
    answered 'handled elsewhere' naming that item, resolved, and neither counted nor sent to a developer."""
    task=state["tasks"][str(issue)]
    carried=carried_elsewhere(state,issue,task)
    if not carried or not threads:
        return threads,[]
    if close is None:
        from .stop_rulings import close_comment as close
    kept,done=[],[]
    for row in threads:
        text=str(row.get("body") or "").lower()
        check=next((name for name in sorted(carried) if name.lower() in text or name.lower().replace("-"," ") in text),None)
        reply=(f"Handled elsewhere - the check {check} is carried as not run for this pull request and its run is "
               f"filed as backlog item #{carried[check]}; this comment cannot be satisfied before merge.") if check else None
        try:
            train=row.get("train")
            if reply and close(binding,train["pr"] if train else published.get("pr"),None if train else head,row["thread"],reply,body=reply):
                done.append(row)
                print(f"Task #{issue} review comment on PR #{published.get('pr')} is handled elsewhere: {check} is filed as "
                      f"backlog item #{carried[check]}",file=sys.stderr,flush=True)
                continue
        except (Refused,OSError,ValueError,KeyError,RuntimeError,subprocess.SubprocessError) as error:
            print(f"Task #{issue} review comment handled elsewhere pending: {fault(error)}",file=sys.stderr,flush=True)
        kept.append(row)
    return kept,done


def instruction(checks,threads,branch):
    parts=[]
    if checks:
        parts.append("The hosted checks of this task's pull request failed on your head: "
                     +"; ".join(row["name"]+(" (step "+row["step"]+")" if row.get("step") else "")
                                +(": "+", ".join(row["failing"][:6]) if row.get("failing") else "") for row in checks)
                     +". The failing lines of each log are under checks in correction.json. Reproduce the failure "
                     "with the project's own command, fix its cause in the code or its tests, and run the project's "
                     "full checks before you commit. There is one way to finish this: a new commit on top of your head that fixes "
                     "what the log lines name; the same head cannot be handed off again."
                     +("" if threads else " "+CHECK_ROUTE))
        silent=[row["name"] for row in checks if not told(row)]
        if silent:
            parts.append(f"{', '.join(silent)} failed with no failure text on GitHub: nothing in them says what to change, "
                         "so there is nothing for you to fix in them, and the process starts them again itself. Fix "
                         "only the checks above that name a failure.")
        outside=[row["name"] for row in checks if row.get("outside")]
        if outside:
            parts.append(f"The test that failed in {', '.join(outside)} is in a file your pull request does not change, "
                         f"and it failed again each time the check was run again. It may be failing on {branch} itself: "
                         f"merge the current {branch} into your head first, as a merge commit, and run the test again. "
                         "Change the code or the test only if it still fails after that merge.")
    if threads:
        from .review_threads import ANSWER_FORMS
        from .comment_rounds import BRIEF,NO_COMMIT
        parts.append("The pull request has review comments nobody resolved, listed under threads in correction.json "
                     "with their number, file and line. Change the code where a comment is right, and leave it as it "
                     "is where the comment is wrong. "+(BRIEF[:-len(NO_COMMIT)] if checks else BRIEF)+ANSWER_FORMS)
    parts.append(("When you change code, commit" if threads and not checks else "Commit")
                 +" the correction as a new commit on top of your head, with the task's usual Refs and Lane lines. "
                 f"Do not rebase or amend, and change nothing the failure does not require. The corrected head is "
                 f"reviewed again and published to the same pull request into {branch}.")
    return " ".join(parts)


def summary(packet):
    """One line for the log and the lead: what failed."""
    said=[row["name"]+(": "+row["failing"][0] if row.get("failing") else " "+row["conclusion"])
          for row in packet.get("checks",[])]
    if packet.get("threads"):
        said.append("%d unresolved review comment%s"%(len(packet["threads"]),"" if len(packet["threads"])==1 else "s"))
    return "; ".join(said)[:400]


def descends(state,issue,task,head):
    """Whether the Task's newest development head stands on `head`, the head its pull request is published on: a chain of its
    development turns, each started on the one before, reaches `head` or the merge of the default branch the process
    prepared on it. A finished Task has such a head when a later round (a base merge, a refused change) moved its work
    on without publishing it; its developer then starts there, and the comments on the published head are answered on it."""
    artifact=state["actions"].get(task.get("artifact")) or {}
    starts={head}
    for name in ("baseRefreshed","baseConflict"):
        found=task.get(name) or {}
        if found.get("head")==head and found.get("merge"):
            starts.add(found["merge"])
    made={}
    for receipt in state.get("stages",{}).get(f"{issue}/development",[]):
        row=state["actions"].get(receipt) or {}
        if row.get("head"):
            made[row["head"]]=row
    current=artifact
    for _ in range(40):
        if current.get("inputHead") in starts:
            return True
        current=made.get(current.get("inputHead"))
        if current is None:
            return False
    return False


def route(binding,state,issue,storage,result,*,measure=failed_checks,rerun=rerun_failed,comments=thread_comments,
          reran=None,files=changed_files,find=debt_tasks,ready=None,answers=None,reopen=None,now=None,member=False):
    """The journal changes for a Task whose completion check failed on hosted checks or review threads: wait on a
    re-run, return to development with the finding, or go to the delivery-gate decision once its corrections are
    spent. None when neither gate failed or the Task already has a correction in hand."""
    task=state["tasks"][str(issue)]
    failed=[name for name in result.get("failed",[]) if name in FINDING_GATES]
    published=task.get("publication") or {}
    head=result.get("head")
    artifact=state["actions"].get(task.get("artifact")) or {}
    if (not (task.get("active") or task.get("gateCorrection") or task.get("correction")) and published.get("head")==head
            and ready_draft(binding,issue,published.get("pr"),head,result,mark=ready or mark_ready,done=reran)):
        # Nothing to decide and nothing for a role: the next pass measures the pull request as ready for review.
        return {}
    if ("provenance" in result.get("failed",[]) and not failed and result.get("evidence")
            and not (task.get("active") or task.get("gateCorrection") or task.get("correction")) and published.get("head")==head):
        # A failed claim has an owner at once: nothing waits for the gates to count as stalled.
        owned=provenance_claims(state,issue,storage,result)
        if owned:
            return owned
    if (result.get("failed")==["delivery-check"] and body_problems(result)
            and not (task.get("active") or task.get("gateCorrection") or task.get("correction")) and published.get("head")==head):
        # What the check faults is written in the description: its writer corrects it, and no developer is sent
        # after a text that no file of the checkout holds.
        from . import body_repair
        mended=body_repair.repair(binding,state,issue,storage,result)
        return mended if mended is not None else description_returned(state,issue,storage,result)
    if (not failed or task.get("active") or task.get("gateCorrection") or task.get("correction")
            or published.get("head")!=head
            or (artifact.get("head")!=head and not (failed==["threads"] and descends(state,issue,task,head)))):
        return None
    checks=[]
    if "checks" in failed:
        rows=measure(binding,head)
        if not rows and not threads_failed(result):
            # No hosted check of this head is failing now (the newest run of each is green or still running): the failed
            # rollup is stale, as after a host outage that has ended. Nothing is left to correct; the completion check
            # measures the head again next pass, and no developer, correction or delivery-gate decision is made of it.
            return dict(completionCheck=dict(next="await-task-checks",head=head,pr=published.get("pr"),checks=[],
                                             failed=result.get("failed",[]),evidence=result.get("evidence"),outside=[]))
        stuck=[row for row in rows if row.get("hostRefused") and host_refusal.held(state,row)]
        if stuck and len(stuck)==len(rows):
            # GitHub is not starting jobs: an account condition. The Task waits; no developer, re-run, reopen or decision.
            return dict(completionCheck=dict(
                next="await-task-checks",head=head,pr=published.get("pr"),checks=sorted(row["name"] for row in rows),
                hostRefused=stuck[0]["hostRefused"],runs=sorted({row["run"] for row in rows if row.get("run")}),
                failed=result.get("failed",[]),evidence=result.get("evidence"),outside=[]))
        # A check the host refused, beside one that failed for a reason, is not part of that finding.
        rows=[row for row in rows if row not in stuck]
        changed=files(binding,published.get("pr")) if any(row["real"] for row in rows) else None
        for row in rows:
            row["outside"]=bool(row["real"] and outside_diff(row,changed))
        # A developer reported these checks as needing no code change: the process runs them again, or files the fault.
        from . import check_report
        reported=check_report.act(binding,state,issue,task,head,published,rows,result,rerun=rerun,unretriable=Unretriable,
                                  now=int(time.time() if now is None else now))
        if reported is not None:
            return reported
        # A run GitHub will not run again is no wait: it is a finding for the Task's team, whatever its log says.
        refused={row["run"] for row in rows if reran is not None and ("refused",row.get("run")) in reran}
        again=[row for row in rows if (not row["real"] or row["outside"]) and row.get("run") not in refused and row.get("run")
               and (row.get("attempt") or 1)<=RERUNS]
        if again and not any(row["real"] and not row["outside"] for row in rows):
            for run_id,attempt in sorted({(row["run"],row.get("attempt") or 1) for row in again}):
                if reran is None or (run_id,attempt) not in reran:
                    try:
                        rerun(binding["slug"],run_id)
                    except Unretriable as error:
                        print(f"Task #{issue} hosted check run {run_id} cannot be run again: {error}",file=sys.stderr,flush=True)
                        refused.add(run_id)
                        if reran is not None:
                            reran.add(("refused",run_id))
                        continue
                    if reran is not None:
                        reran.add((run_id,attempt))
            again=[row for row in again if row["run"] not in refused]
        if again and not any(row["real"] and not row["outside"] for row in rows):
            return dict(completionCheck=dict(next="await-task-checks",head=head,pr=published.get("pr"),
                                             checks=sorted(row["name"] for row in again),
                                             rerun=sorted({row["run"] for row in again}),
                                             failed=result.get("failed",[]),evidence=result.get("evidence"),
                                             outside=sorted(row["name"] for row in again if row["outside"])))
        real=[row for row in rows if row["real"]]
        if real and all(row["outside"] for row in real):
            # The re-runs are spent and every failing test is outside the diff. While an open debt Task owns that
            # test, this Task waits on it instead of sending its developer after code that is not its own.
            tests=sorted({found.group(1) for row in real for line in row.get("failing",[])
                          for found in [TEST_FILE.search(line)] if found})
            try:
                debt=find(binding,tests) if tests else []
            except (Refused,OSError,KeyError,TypeError,ValueError,subprocess.SubprocessError):
                debt=[]
            if debt:
                recorded=list(task.get("answerBlockers",[]))
                return dict(answerBlockers=recorded+[number for number in debt if number not in recorded],
                            completionCheck=dict(next="await-task-blocker",head=head,pr=published.get("pr"),blockers=debt,
                                                 tests=tests,failed=result.get("failed",[]),evidence=result.get("evidence")))
        checks=[dict({key:row[key] for key in ("name","conclusion","url","step","failing","excerpt","outside")},
                     **({"unretried":True} if row.get("run") in refused else {}),
                     **({"hostRefused":row["hostRefused"]} if row.get("hostRefused") else {})) for row in rows]
    threads=[]
    if "threads" in failed and result.get("evidence"):
        try:
            unresolved=json.loads(read_plan(storage,result["evidence"]))["pull"]["unresolved"]
        except (OSError,ValueError,KeyError,TypeError):
            unresolved=[]
        threads=comments(binding,unresolved)
        threads,elsewhere=handled_elsewhere(binding,state,issue,published,head,threads)
        threads=[dict(row,number=index) for index,row in enumerate(threads,1)]
        if elsewhere and not threads and not checks:
            # Every open comment asks for what this Task carries as not run and has filed: nothing is left to correct.
            general=[row["thread"] for row in elsewhere if row.get("general")]
            return dict(generalSettled=sorted(set(task.get("generalSettled") or [])|set(general))) if general else {}
    if not checks and not threads:
        return None
    from . import comment_rounds
    # What the Task's earlier comments were answered with: a repeat is answered by reference, not corrected again.
    before=comment_rounds.answered_before(binding,state,issue,task,storage,answers=answers) if threads else []
    packet=dict(gate="checks" if checks else "threads",issue=issue,pr=published.get("pr"),head=head,checks=checks,
                threads=threads,instruction=instruction(checks,threads,binding["branch"]),
                **({"numbered":True,"mapped":True} if threads else {}),**({"answeredBefore":before} if before else {}))
    digest=save_bytes(storage,canonical(packet))
    if checks and not threads and not any(told(row) for row in checks):
        # Hosted checks that failed with no text anywhere, and that GitHub will not run again, give a developer nothing to
        # change and no commit that is more than an empty one. The process opens the pull request again, which starts
        # them afresh on the same head; if they fail again the same way, the delivery-gate decision has them.
        stamp=int(time.time() if now is None else now)
        opened=task.get("checksReopened") or {}
        if member and any(row.get("hostRefused") for row in checks):
            # Refused by the host before it recovered, on a pull request a train carries: the train's own checks decide;
            # nothing closes it, and nobody is sent for it.
            return dict(completionCheck=dict(next="await-task-checks",head=head,pr=published.get("pr"),
                                             checks=sorted(row["name"] for row in checks),failed=result.get("failed",[]),
                                             evidence=result.get("evidence"),outside=[]))
        if opened.get("head")!=head and not member:
            (reopen or reopen_pull)(binding["slug"],published.get("pr"))
            opened=dict(head=head,at=stamp)
            print(f"Task #{issue} hosted checks {', '.join(row['name'] for row in checks)} failed with no failure text and "
                  f"GitHub will not run them again: the process opened PR #{published.get('pr')} again to start them afresh",
                  file=sys.stderr,flush=True)
        if not member and stamp-opened["at"]<REOPEN_WAIT:
            return dict(checksReopened=opened,checksReopening=None,completionCheck=dict(
                next="await-task-checks",head=head,pr=published.get("pr"),checks=sorted(row["name"] for row in checks),
                reopened=opened["at"],failed=result.get("failed",[]),evidence=result.get("evidence"),outside=[]))
        names=", ".join(row["name"] for row in checks)
        # A pull request a train carries is never closed, not even for a moment: the train's own cleanup counts a member
        # that is closed as settled.
        why=("its pull request is carried by a train, which the process does not close" if member
             else "after the process opened the pull request again")
        return dict(checksReopening=None,stage="adjudicate-delivery-gate",gateDecision=dict(
            gate="checks",head=head,digest=digest,receipt=task.get("prReceipt"),exhausted=[],kit=release(),
            reason=f"delivery gates stayed failed: checks ({names} failed with no failure text; {why})"))
    earlier=list(task.get("gateFindings",[]))
    asked=comment_rounds.owed(state,issue,task,packet,digest,storage,before=before)
    if asked:
        # From the third round the comments still open are one Governor case, before any developer is sent again.
        return asked
    if digest in task.get("resolved",[]) or len(earlier)>=MAX_FINDINGS:
        # Which of the two it is stays with the decision: the Governor and the owner are told the one that fired.
        return dict(stage="adjudicate-delivery-gate",gateDecision=dict(
            gate=packet["gate"],head=head,digest=digest,receipt=task.get("prReceipt"),exhausted=[],reason="stage limit",
            cause="again" if digest in task.get("resolved",[]) else "fourth"))
    turns=dict(task.get("ownerTurns",{}))
    for stage in STAGES:
        # The correction and its re-review are extra turns the gate asks for, beyond the Task's own.
        turns[stage]=turns.get(stage,0)+1
    # The correction is bound to the head the developer starts on (the Task's newest, which stands on the published one).
    return dict(stage="development",correction=digest,gateCorrection=dict(head=artifact.get("head") or head,digest=digest),
                ownerTurns=turns,gateFindings=earlier+[digest],publicationError=None)


def threads_failed(result):
    """Whether the recorded completion check names a gate beside the hosted checks that has its own finding."""
    return any(name in ("threads","provenance","mergeable","delivery-check","criteria","reviewed","security","metadata")
               for name in result.get("failed",[]))


def lead_step(cfg,task,issue,role,*,load=read_plan):
    """What the lead is told while a gate finding is owed and no developer holds it, or None."""
    from pathlib import Path
    gate=task.get("gateCorrection") or {}
    if (task.get("stage")!="development" or task.get("active") or not gate.get("digest")
            or gate["digest"] not in task.get("gateFindings",[])):
        return None
    try:
        packet=json.loads(load(Path(cfg["witness"]).with_suffix(".pr-evidence"),gate["digest"]))
    except (OSError,ValueError):
        packet={}
    what=summary(packet) or "its delivery gates failed"
    return dict(next="dispatch-role",issue=issue,role=role,approvedPlan=task.get("approvedPlan"),
                gateFinding=dict(gate=packet.get("gate"),pr=packet.get("pr"),failed=what),
                reason=f"the pull request's delivery gates failed on the published head: {what}. Dispatch development "
                       "now: the developer receives the failing lines and corrects them. The corrected head is then "
                       "reviewed again by conformance and QA and published to the same pull request.")


def resolve_threads(binding,state,issue,storage,fence,*,read=None,run=subprocess.run):
    """Close the review comments a correction answered once it is the published head: a corrected comment is
    resolved without a reply, one answered with a reason gets the reason as its reply, and one with no answer line
    stays open. Returns the journal change that records it, or None."""
    from .review_threads import close_registered
    task=state["tasks"][str(issue)]
    published=task.get("publication") or {}
    if task.get("stage")!="verify-task-completion" or not published.get("pr"):
        return None
    changes=close_registered(binding,state,issue,task,storage,fence,published["head"],read=read)
    if changes:
        changes.pop("closedThreads",None)
    return changes


def body_place(body,claim):
    """Where in the pull request description a claim sits: its line and the heading it stands under."""
    before=body[:max(0,claim.get("start") or 0)].splitlines()
    heading=next((line.strip() for line in reversed(before) if line.startswith("#")),None)
    return f"line {claim.get('line')}"+(f", under \"{heading[:80]}\"" if heading else "")


def provenance_claims(state,issue,storage,result,*,load=read_plan):
    """The journal changes for a published Task whose description fails the provenance check outside its current QA
    report (inside it, the completion already returns the report to the analyst). The architect wrote that part in
    the handoff: it gets the failed claims back as one correction of the completion stage. A sentence that fails
    again after such a correction is not sent a third time: it goes to the delivery-gate decision with both
    attempts named. None when the recorded check names no failed claim."""
    from .dispatch import exhausted_stages
    from .process_text import cite_ids
    task=state["tasks"][str(issue)]
    head=result.get("head")
    try:
        packet=json.loads(load(storage,result["evidence"]))
        claims=[row for row in packet["provenance"]["claims"] if row.get("verdict")=="FAILED"]
        body=str((packet.get("pull") or {}).get("body") or "")
    except (OSError,ValueError,KeyError,TypeError):
        return None
    if not claims:
        return None
    rows=[dict(id=row.get("id"),sentence=" ".join(str(row.get("sentence") or "").split()),text=row.get("text"),
               reason=row.get("reason"),where=body_place(body,row)) for row in claims]
    listed="; ".join(f"{row['id']} at {row['where']}: \"{row['sentence'][:300]}\" ({row['reason']})" for row in rows)
    pr=(task.get("publication") or {}).get("pr")
    finding=dict(gate="provenance",issue=issue,pr=pr,head=head,claims=rows,
                 instruction=f"The description of PR #{pr} fails the provenance check outside the current QA report, in "
                             f"text your handoff wrote or carried over: {listed}. Hand off the description again with "
                             "each of these sentences corrected to what the repository shows, or removed with the "
                             "superseded text it belongs to. Keep the current QA report word for word.")
    named=cite_ids(state,issue) if any(row.get("kind")=="sha" for row in claims) else []
    if named:
        finding["instruction"]+=(" A hexadecimal token is read as a commit. To refer to a Governor ruling of this Task write "
                                 f"\"Governor ruling {named[-1]}\" (recorded: {', '.join(named)}); any other id, such as the "
                                 "digest of your own request, is not a ruling id.")
    digest=save_bytes(storage,canonical(finding))
    earlier=list(task.get("provenanceReturned",[]))
    again=[(row,old) for row in rows for old in earlier if row["sentence"] in old["sentences"]]
    closed=exhausted_stages(state,task,issue,("completion",))
    if again or closed:
        row,old=again[0] if again else (rows[0],None)
        reason=(f"the same sentence failed the provenance check again after its correction: \"{row['sentence'][:200]}\" "
                f"({row['reason']}); first returned as {old['digest'][:12]} on {str(old['head'])[:12]}, failed again as "
                f"{digest[:12]} on {str(head)[:12]}" if again else "stage limit")
        return dict(stage="adjudicate-delivery-gate",gateDecision=dict(
            gate="provenance",head=head,digest=digest,receipt=task.get("prReceipt"),exhausted=closed,reason=reason,
            **({"attempts":[old["digest"],digest]} if again else {})))
    return dict(stage="completion",rechecks=dict(task.get("rechecks",{}),completion=digest),
                provenanceReturned=earlier+[dict(digest=digest,head=head,sentences=[row["sentence"] for row in rows])])


def body_problems(result):
    """The problems of a failed delivery check when every one of them is about the pull request's description."""
    problems=[" ".join(str(text).split()) for text in result.get("problems") or []]
    return problems if problems and all(text.startswith(("the body ","tolerated record gap: the body ")) for text in problems) else []


def description_returned(state,issue,storage,result):
    """The journal changes for a published Task whose delivery check faults only its description: a hash that names
    no commit of the branch, a Head line that is not the head, a missing line. The architect's handoff wrote that
    text and gets the faulted lines back as one correction of the completion stage; the head stays as it is. A line
    faulted again after such a correction is not sent a third time: it goes to the delivery-gate decision."""
    from .dispatch import exhausted_stages
    task=state["tasks"][str(issue)]
    head=result.get("head")
    problems=body_problems(result)
    pr=(task.get("publication") or {}).get("pr")
    finding=dict(gate="delivery-check",issue=issue,pr=pr,head=head,problems=problems,
                 instruction=f"The delivery check faults the description of PR #{pr}, in text your handoff wrote or carried "
                             f"over: {'; '.join(problems)[:1500]}. Hand off the description again for the same head "
                             f"{str(head)[:12]} with each of these corrected: a hash the description names is a commit "
                             "of this branch (write the commit, not the id of its tree), the Head line is the head, and "
                             "a line the check misses is there. Change nothing else and keep the current QA report word "
                             "for word.")
    digest=save_bytes(storage,canonical(finding))
    earlier=list(task.get("descriptionReturned",[]))
    again=[(text,old) for text in problems for old in earlier if text in old["problems"]]
    closed=exhausted_stages(state,task,issue,("completion",))
    if again or closed:
        text,old=again[0] if again else (problems[0],None)
        reason=(f"the delivery check faulted the same line of the description again after its correction: {text[:300]}; "
                f"first returned as {old['digest'][:12]} on {str(old['head'])[:12]}" if again else "stage limit")
        return dict(stage="adjudicate-delivery-gate",gateDecision=dict(
            gate="delivery-check",head=head,digest=digest,receipt=task.get("prReceipt"),exhausted=closed,reason=reason,
            kit=release()))
    return dict(stage="completion",rechecks=dict(task.get("rechecks",{}),completion=digest),
                descriptionReturned=earlier+[dict(digest=digest,head=head,problems=problems)])


def release():
    """The kit release that runs, which a decision about a measurement of the process's own is made under."""
    from .stop_rulings import kit_release
    try:
        return kit_release()
    except (OSError,ValueError):
        return None


STOOD=("delivery gates stayed failed: ","the completion check has answered ")


def measured_before(task,kit):
    """Whether a Task's delivery-gate decision rests on a measurement another kit release made: gates that stood
    failed, or a wait that never ended, found before the release that runs now was installed. The release may
    measure what the earlier one failed, so the completion check runs again before anybody is asked or sent. Once
    for each release, head and gate."""
    decision=task.get("gateDecision") or {}
    seen=task.get("gateRemeasured") or {}
    return bool(kit and not decision.get("held") and not decision.get("ownerAnswer")
                and str(decision.get("reason") or "").startswith(STOOD) and decision.get("kit")!=kit
                and (seen.get("kit"),seen.get("head"),seen.get("gate"))!=(kit,decision.get("head"),decision.get("gate")))


def mark_ready(slug,pr,*,run=subprocess.run):
    """Mark a Task's pull request ready for review, through the process's GitHub writer."""
    reply=run(["gh","pr","ready",str(pr),"--repo",slug],text=True,capture_output=True,stdin=subprocess.DEVNULL,timeout=90)
    if reply.returncode:
        raise Refused("the pull request could not be marked ready for review: "+" ".join(reply.stderr.split())[:300])


def ready_draft(binding,issue,pr,head,result,*,mark=mark_ready,done=None,out=None):
    """A Task's own pull request that is a draft with every other gate met is marked ready for review by the process:
    no role can do it. True when it was marked (the completion is measured again next pass), False when this is not
    that case. A refused write leaves its reason in result["draftRefusal"] for the delivery-gate decision. A train's
    pull request is never passed here: it stays a draft until its promotion."""
    if result.get("failed")!=["draft"] or not pr or result.get("head")!=head:
        return False
    key=("ready",pr,head)
    if done is not None and key in done:
        return True
    try:
        mark(binding["slug"],pr)
    except Refused as error:
        result["draftRefusal"]=str(error)
        return False
    if done is not None:
        done.add(key)
    print(f"Task #{issue}: PR #{pr} was a draft with every other delivery gate met on {str(head)[:12]}: the process marked "
          "it ready for review and measures its completion again",file=out or sys.stderr,flush=True)
    return True


# What the completion check answers while it waits, and the gate each wait stands for. None of them has an ender of
# its own: one that stands for WAIT_BOUND on the same head goes to the delivery-gate decision with what it waited for.
WAITS={"await-task-checks":"checks","reconcile-task-status":"delivery-check","reconcile-task-criteria":"criteria"}
OWNED=("resolve-task-gates",*WAITS)
WAIT_BOUND=3600


def unended(state,issue,storage,result,seen,now):
    """The delivery-gate decision for a completion check that has given the same waiting answer on the same head
    for WAIT_BOUND: hosted checks that never finish or never start, a tracker status the completion cannot write
    from, criteria that differ from the QA report. Nothing else ends those waits."""
    task=state["tasks"][str(issue)]
    name=result["next"]
    key=(str(issue),result.get("head"),name,tuple(sorted(map(str,result.get("checks") or []))),str(result.get("status")))
    if task.get("active") or task.get("gateCorrection") or task.get("correction") or task.get("gateDecision") or result.get("rerun"):
        seen.pop(str(issue),None)
        return None
    first=seen.get(str(issue))
    if not first or first[0]!=key:
        seen[str(issue)]=(key,now)
        return None
    if now-first[1]<WAIT_BOUND:
        return None
    what={"await-task-checks":"its hosted checks have not finished"+(": "+", ".join(map(str,result.get("checks") or []))
                              if result.get("checks") else f" (rollup {result.get('rollup')}: no check has reported)"),
          "reconcile-task-status":f"the tracker status of the Task is {result.get('status')}, from which the completion is not written",
          "reconcile-task-criteria":"the Task's written criteria differ from the criteria of its QA report"}[name]
    minutes=int((now-first[1])//60)
    reason=f"the completion check has answered {name} for {minutes} minutes on this head and nothing ends that wait: {what}"
    packet=dict(gate="delivery-gates",issue=issue,pr=(task.get("publication") or {}).get("pr"),head=result.get("head"),
                failed=[WAITS[name]],owners={WAITS[name]:OWNERS.get(WAITS[name],"decision")},waited=name,minutes=minutes,
                instruction=f"The published pull request cannot be completed: {what}. Correct what that measures within "
                            "the approved scope.")
    seen.pop(str(issue),None)
    return dict(stage="adjudicate-delivery-gate",gateDecision=dict(
        gate=WAITS[name],head=result.get("head"),digest=save_bytes(storage,canonical(packet)),receipt=task.get("prReceipt"),
        exhausted=[],reason=reason,kit=release()))


def stalled(state,issue,storage,result,seen,now):
    """The delivery-gate decision for failed gates no step resolves, once they have stood unchanged for
    STALLED_SECONDS. `seen` remembers when each Task's failed gates were first seen."""
    if result.get("next") in WAITS:
        return unended(state,issue,storage,result,seen,now)
    task=state["tasks"][str(issue)]
    # A draft is the process's own to mark ready: it is decided only when GitHub refused that write.
    refusal=result.get("draftRefusal")
    failed=sorted(name for name in result.get("failed",[]) if name!="draft" or refusal)
    key=(str(issue),result.get("head"),tuple(failed))
    asked=task.get("reviewAsked") or {}
    # A head its code reviewer has not reviewed waits for the review the process asks for, twice
    # (review_threads.ask_review). Once both requests went unanswered the wait has no ender: it is decided, with that
    # as its reason, like any other gate that stands.
    unanswered=failed==["reviewed"] and bool(asked.get("defect")) and asked.get("head")==result.get("head")
    if (not failed or task.get("active") or task.get("gateCorrection") or task.get("correction") or task.get("gateDecision")
            or (failed==["reviewed"] and not unanswered)):
        seen.pop(str(issue),None)
        return None
    first=seen.get(str(issue))
    if not unanswered:
        if not first or first[0]!=key:
            seen[str(issue)]=(key,now)
            return None
        if now-first[1]<STALLED_SECONDS:
            return None
    packet=dict(gate="delivery-gates",issue=issue,pr=(task.get("publication") or {}).get("pr"),head=result.get("head"),
                failed=failed,owners={name:OWNERS.get(name,"decision") for name in failed},
                evidence=result.get("evidence"),problems=result.get("problems"),**({"draftRefusal":refusal} if refusal else {}),
                instruction="These delivery gates of the published pull request failed and stayed failed: "
                            +", ".join(failed)+". Correct what each one measures within the approved scope.")
    digest=save_bytes(storage,canonical(packet))
    seen.pop(str(issue),None)
    return dict(stage="adjudicate-delivery-gate",gateDecision=dict(
        gate="+".join(failed),head=result.get("head"),digest=digest,receipt=task.get("prReceipt"),exhausted=[],
        kit=release(),
        reason="delivery gates stayed failed: "+", ".join(failed)+(" ("+refusal+")" if refusal else "")
               +(f" (the code reviewer gave no review of this head after {asked.get('count')} requests)" if unanswered else "")))


def announce(issue,changes,storage,out=None):
    """Say once, in the broker log, what the process did with the failed gates."""
    out=out or sys.stderr
    if changes.get("stage")=="development":
        try:
            packet=json.loads(read_plan(storage,changes["correction"]))
        except (OSError,ValueError):
            packet={}
        print(f"Task #{issue} returns to development: PR #{packet.get('pr')} failed {summary(packet)}",file=out,flush=True)
    elif changes.get("stage")=="completion" and changes.get("provenanceReturned"):
        sent=changes["provenanceReturned"][-1]
        print(f"Task #{issue} returns to its architect: the description fails the provenance check outside the QA report "
              f"in {len(sent['sentences'])} sentence(s): "+"; ".join(text[:160] for text in sent["sentences"]),file=out,flush=True)
    elif changes.get("stage")=="completion" and changes.get("descriptionReturned"):
        sent=changes["descriptionReturned"][-1]
        print(f"Task #{issue} returns to its architect: the delivery check faults only the description, in "
              f"{len(sent['problems'])} line(s): "+"; ".join(text[:200] for text in sent["problems"]),file=out,flush=True)
    elif changes.get("stage")=="adjudicate-delivery-gate" and changes["gateDecision"].get("round"):
        print(f"Task #{issue} review comments go to the Governor as one case: round {changes['gateDecision']['round']} of "
              f"comments, on head {str(changes['gateDecision'].get('head'))[:12]}; no developer is sent before the ruling",
              file=out,flush=True)
    elif changes.get("stage")=="adjudicate-delivery-gate":
        print(f"Task #{issue} delivery gates go to a decision: {changes['gateDecision']['reason']}",file=out,flush=True)
    elif (changes.get("completionCheck") or {}).get("rerun"):
        check=changes["completionCheck"]
        why=("its failing test is in a file the pull request does not change" if check.get("outside")
             else "no failure in its log")
        print(f"Task #{issue} hosted check run again ({why}): {', '.join(check['checks'])}",file=out,flush=True)
