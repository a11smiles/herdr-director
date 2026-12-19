"""Checks a Task carries as not run in the worker image: who they are, and how the Task says so when it is delivered.

A check is carried when a developer referred it, or submitted its assigned proof as unavailable. Reviewers settle
with that probe marked unavailable; the delivered Task then names it on its pull request and in the backlog."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys

from .authority import canonical
from .dispatch import Refused,check_epoch
from .journal import Conflict
from .plans import read_plan,save_bytes
from .seat_yield import fault


MARK="<!-- process-unverified-check %s -->"


def carried(cfg,state,issue,task):
    """Each check this Task carries, once, with its criterion and the reason given when one was."""
    rows={}
    for row in task.get("unverifiedChecks",[]):
        if row.get("check"):
            rows.setdefault(row["check"],dict(check=row["check"],criterion=row.get("criterion")))
    for row in task.get("unavailableProbes",[]):
        # A QA reviewer reported the approved probe as one its worker cannot run (unrunnable).
        if row.get("check"):
            rows.setdefault(row["check"],dict(check=row["check"],criterion=row.get("criterion"),reason=row.get("reason")))
    for key in state.get("stages",{}).get(f"{issue}/development",[]):
        action=state["actions"][key]
        proof=action.get("proofAssignment") or {}
        if not proof.get("check") or action.get("disposition")!="approved" or not action.get("assessment") or not cfg.get("witness"):
            continue
        try:
            report=json.loads(read_plan(Path(cfg["witness"]).with_suffix(".review-evidence"),action["assessment"]))
        except (OSError,ValueError,Refused):
            continue
        if isinstance(report,dict) and isinstance(report.get("unavailable"),str) and report["unavailable"].strip():
            row=rows.setdefault(proof["check"],dict(check=proof["check"],criterion=proof.get("criterion")))
            row["reason"]=" ".join(report["unavailable"].split())
    return list(rows.values())


def unrunnable(task,report,known=()):
    """The approved probes a QA report gives as unavailable, with its reason, that the Task does not carry yet. A
    probe may need what no worker has before the Task is delivered (a run of a hosted workflow on the main branch
    against a real environment). Refusing that report again and again asks the reviewer for an observation it
    cannot make, and nobody else is asked. The Task carries the probe instead: its pull request says so, a backlog
    item asks for the run where it can be made, and the delivery reviewer must decide the criterion as passed or
    failed from what it can read (decided). A defect that was observed is never excused (verify_probes)."""
    from .probe_evidence import unavailable_reason
    reported=report.get("probes") if isinstance(report,dict) else None
    if not isinstance(reported,dict):
        return []
    return [dict(check=row["id"],criterion=row.get("criterion"),reason=why) for row in task.get("probeContracts",[])
            if row["id"] not in known and (why:=unavailable_reason(reported.get(row["id"])))]


def decided(rows,criteria,results):
    """A delivery reviewer decides a carried check's criterion from what it can read. Leaving it unverified would only
    send the Task back to a QA turn that cannot run the check either."""
    plain=lambda text:" ".join(str(text or "").split()).casefold()
    for criterion,result in zip(criteria,results):
        if result.get("result")!="unverified":
            continue
        text=plain(criterion.get("text"))
        check=next((row["check"] for row in rows if row.get("criterion") and text
                    and (plain(row["criterion"]) in text or text in plain(row["criterion"]))),None)
        if check:
            raise Refused(f"criterion {criterion['number']} rests on {check}, which this Task carries as not run in the "
                          "worker image; the pull request says so and a backlog item asks for the run. Give that criterion "
                          f'the result passed or failed, judged from the delivered change, the QA evidence and the hosted '
                          f'checks, for example {{"number":{criterion["number"]},"result":"passed","evidence":"<what you read '
                          f'and why it satisfies the criterion; {check} was not run here>"}}. unverified is not accepted for it.')


def comment(rows):
    """The note a delivered Task leaves on its pull request, one line per carried check."""
    lines=[MARK%",".join(sorted(row["check"] for row in rows)),""]
    for row in rows:
        line=f"Not verified in the worker image: `{row['check']}` — {row.get('criterion') or 'the criterion its plan names'}"
        if row.get("reason"):
            line+=f" ({row['reason']})"
        lines.append(line)
    lines.append("")
    lines.append("The reviewers judged this criterion from the delivered change and the checks that do run. "
                 "A backlog item asks for each check above to be run where its tools exist.")
    return "\n".join(lines)


def post_comment(binding,pr,body,*,run=subprocess.run):
    """Post the note unless the pull request already carries it."""
    mark=body.splitlines()[0]
    seen=run(["gh","pr","view",str(pr),"--repo",binding["slug"],"--json","comments"],cwd=binding["root"],
             capture_output=True,text=True,timeout=180,stdin=subprocess.DEVNULL)
    if seen.returncode:
        raise Refused("the pull request's comments could not be read")
    if any(mark in (row.get("body") or "") for row in json.loads(seen.stdout).get("comments",[])):
        return
    sent=run(["gh","pr","comment",str(pr),"--repo",binding["slug"],"--body-file","-"],cwd=binding["root"],input=body,
             capture_output=True,text=True,timeout=180)
    if sent.returncode:
        raise Refused("the unverified-check note could not be posted")


def observation(issue,row):
    lacking=(row.get("reason") or "the worker image lacks the tools its probe needs").rstrip(". ")
    return dict(title=f"Verify {row['check']} outside the worker image"[:200],
                observed=(f"Task #{issue} was delivered with the check {row['check']} not run: {lacking}. "
                          f"Criterion: {row.get('criterion') or 'the criterion its plan names'}")[:8000],
                outcome=f"Run {row['check']} in an environment that has what the worker image lacks and record its result.")


def file_findings(cfg,state,issue,rows):
    """Enter each carried check in the backlog-filing queue once."""
    findings=state.setdefault("incidentalFindings",{})
    for row in rows:
        source="carried-check/"+row["check"]
        if any(item.get("issue")==issue and item.get("source")==source for item in findings.values()):
            continue
        digest=save_bytes(Path(cfg["witness"]).with_suffix(".incidental-evidence"),canonical(observation(issue,row)))
        identity=hashlib.sha256(canonical([issue,digest])).hexdigest()
        findings.setdefault(identity,dict(issue=issue,source=source,status="awaiting-architect",digest=digest))


def record_delivered(cfg,store,binding,snapshot,enabled,*,post=post_comment):
    """Once a Task with a carried check has its pull request, say so there and file the check for the backlog."""
    changed=False
    for key,task in snapshot.get("tasks",{}).items():
        pr=(task.get("publication") or {}).get("pr")
        if not pr:
            continue
        issue=int(key)
        try:
            rows=[row for row in carried(cfg,snapshot,issue,task) if row["check"] not in task.get("unverifiedNoted",[])]
            if not rows:
                continue
            post(binding,pr,comment(rows))
            for _ in range(8):
                tip,state=store.read()
                check_epoch(state,snapshot["epoch"])
                if not enabled() or state["owner"]!=snapshot["owner"] or key not in state.get("tasks",{}):
                    break
                live=state["tasks"][key]
                file_findings(cfg,state,issue,rows)
                live["unverifiedNoted"]=sorted({*live.get("unverifiedNoted",[]),*(row["check"] for row in rows)})
                try:
                    store.append(tip,state)
                    changed=True
                    break
                except Conflict:
                    continue
        except (OSError,KeyError,TypeError,ValueError,RuntimeError,subprocess.SubprocessError) as error:
            print(f"Task #{key} unverified-check note pending: {fault(error)}: {error}",file=sys.stderr,flush=True)
    return changed
