"""Render final train rows from archived matrix results and verified baseline Bugs."""
from datetime import datetime
import json
import hashlib
import os
from pathlib import Path
import runpy
import subprocess
import sys
import time
from urllib.parse import urlencode

from .dispatch import Refused
from .plans import read_plan,save_bytes
from .authority import canonical
from .assembly_publish import read_draft
from .pull_review import ReviewEvidenceChanged
from .tracker import query
from .pull_review import inspect_pull, review_checkout
from .train_source import git
from .promotion_matrix import measured_rows
from .launch_argv import argv_for


def row_timings(text,rows):
    timing={}
    in_timing=False
    for line in text.splitlines():
        if line.startswith("## "):
            in_timing=line=="## Row timing"
        elif in_timing and line.startswith("| "):
            fields=line.strip("| ").split(" | ")
            if len(fields)==6 and fields[0] in rows:
                row,start,end=fields[:3]
                if row in timing:
                    raise Refused("duplicate train row timing")
                begin,finish=datetime.fromisoformat(start),datetime.fromisoformat(end)
                if not begin.tzinfo or not finish.tzinfo or finish<begin:
                    raise Refused("missing or invalid train row timing")
                timing[row]=dict(start=start,end=end,seconds=(finish-begin).total_seconds())
    return timing


def matrix_record(record,train,prepared,storage):
    receipt = prepared["matrix"]
    matrix = json.loads(read_plan(storage,receipt["evidence"]))
    if (matrix["pr"],matrix["head"],matrix["base"])!=(train["pr"],record["head"],record["base"]):
        raise Refused("matrix evidence refers to a different train")
    text = read_plan(storage,matrix["files"]["evidence.md"]).decode()
    results = measured_rows(text,train,prepared["rows"])
    if results!=matrix["rows"] or results!=receipt["rows"]:
        raise Refused("matrix archive disagrees with the signed row results")
    compared = {}
    if "baseline" in prepared:
        comparison = json.loads(read_plan(storage,prepared["baseline"]["evidence"]))
        if comparison["trainFailures"]:
            raise Refused("train has a new or unsettled matrix failure")
        compared = {r["id"]:r for r in comparison["rows"]}
    bugs = json.loads(read_plan(storage,prepared["bugs"])) if "bugs" in prepared else {}
    timing = row_timings(text,results)
    detail = {}
    current = None
    for line in text.splitlines():
        if line.startswith("## "):
            section = line[3:]
            current = section if section in results else None
            if current:
                detail[current]={}
        elif current and line.startswith("- "):
            key,sep,value = line[2:].partition(": ")
            if sep:
                detail[current][key] = value
    if set(timing)!=set(results) or set(detail)!=set(results):
        raise Refused("matrix timing or command evidence is incomplete")
    rows,commands = [],[]
    for row in prepared["rows"]:
        result = results[row]
        note = detail[row].get("Note")
        if row in compared and compared[row]["verdict"]=="BASELINE":
            numbers = {bugs.get("bugs",{}).get(test) for test in compared[row]["tests"]}
            if not bugs.get("verified") or not numbers or any(type(n)!=int or n<1 for n in numbers):
                raise Refused("baseline train row lacks a verified Bug")
            result,note = "BASELINE"," ".join("#"+str(n) for n in sorted(numbers))
        if result!="PASS" and result!="BASELINE" and "EXEMPT" not in result:
            raise Refused("failing matrix row cannot enter the promotion record")
        rows.append(dict(timing[row],id=row,result=result,note=note))
        commands.append(dict(cmd=detail[row]["Command"],exit=int(detail[row]["Exit"]),seconds=timing[row]["seconds"],
                             log=matrix["files"][detail[row]["Output"]]))
    run_id = "matrix-"+receipt["evidence"]
    at = min((datetime.fromisoformat(r["start"]) for r in rows)).isoformat()
    run = dict(run=run_id,at=at,kind="matrix",head=record["head"],
               result="PASS" if all(r["result"]=="PASS" for r in rows) else "PASS with documented exceptions",
               commands=commands)
    past = [r for r in record["runs"] if r.get("run")!=run_id]
    return dict(record,matrix=rows,runs=[*past,run])


def final_description(binding,observation,prepared,storage,record,*,read=query):
    train = observation["train"]
    pr = read_draft(binding,train["pr"],observation["branch"],train["head"],read,require_draft=False)
    if hashlib.sha256(pr["body"].encode()).hexdigest()!=train["body"]:
        raise ReviewEvidenceChanged("train body changed before preparing the matrix report")
    scripts = Path(__file__).resolve().parents[1]/"scripts"
    parser = runpy.run_path(str(scripts/"pr-metadata.py"))
    mark,metadata = parser["blocks"](pr["body"],parser["TRAIN_BLOCK"],"train-metadata")
    if metadata is None or [(r["pr"],r["head"]) for r in metadata["prs"]]!=[(r["pr"],r["head"]) for r in record["included"]]:
        raise Refused("final train metadata does not cover the included heads")
    if prepared.get("principal") and metadata!=json.loads(read_plan(storage,prepared["principalReport"]["metadata"])):
        raise Refused("final train is missing its verified principal findings")
    rendering = runpy.run_path(str(scripts/"train-record.py"))
    updated = matrix_record(record,train,prepared,storage)
    kept = rendering["kept_text"](pr["body"][:mark.start()]+pr["body"][mark.end():])
    rendering["refuse_kept_block"](kept,train["pr"])
    final,body = rendering["fit"](updated,rendering["preamble_of"](kept))
    body = body.rstrip("\n")+"\n\n"+mark.group()+"\n"
    # fit() bounds only the rendered record; the verified metadata block is appended afterwards and can exceed the host limit.
    if len(body)>65536:
        raise Refused("final train description exceeds the hosted size limit")
    number,branch,head = train["pr"],observation["branch"],train["head"]
    title = f'[train] {branch.removeprefix(binding["project"]["train"]["branchPrefix"])}: {len(final["included"])} PRs'
    return dict(publication=dict(pr=number,branch=branch,head=head,record=save_bytes(storage,canonical(final)),promotion=True),
                title=title,body=save_bytes(storage,body.encode()),previous=train["body"],metadata=save_bytes(storage,canonical(metadata)))


def publish_final_description(binding,intent,storage,lock,*,read=query,run=subprocess.run):
    number,branch,head = (intent["publication"][k] for k in ("pr","branch","head"))
    def current():
        pr = read_draft(binding,number,branch,head,read,require_draft=False)
        return pr["title"],hashlib.sha256(pr["body"].encode()).hexdigest()
    wanted = (intent["title"],intent["body"])
    seen = current()
    if seen!=wanted:
        if seen[1]!=intent["previous"]:
            raise ReviewEvidenceChanged("unreviewed train changes predate the final matrix report")
        data = dict(title=wanted[0],body=read_plan(storage,wanted[1]).decode())
        reply = run(["gh","api","--method","PATCH",f'repos/{binding["slug"]}/pulls/{number}',"--input","-","--silent"],
                    input=json.dumps(data),text=True,capture_output=True,pass_fds=(lock,),cwd=binding["root"],timeout=180)
        if reply.returncode:
            raise Refused("final train body publication needs readback")
    if current()!=wanted:
        raise ReviewEvidenceChanged("train body or title changed during final publication")
    return wanted[1]


def train_validation_runs(slug, train, changed, read=query):
    """Every hosted validation run of this train started since the description or its ready state last changed."""
    filters = urlencode(dict(event="pull_request_target", created=">="+changed, per_page=100))
    endpoint = f"repos/{slug}/actions/workflows/trusted-train.yml/runs?{filters}"
    runs = []
    page = 1
    while True:
        batch = read(["api", f"{endpoint}&page={page}"])["workflow_runs"]
        runs.extend(batch)
        if len(batch) < 100:
            break
        page += 1
    return [row for row in runs if row["event"]=="pull_request_target"
            and row["path"]==".github/workflows/trusted-train.yml"
            and row["display_title"]==f"trusted-train-{train['pr']}"
            and row["head_repository"]["full_name"].casefold()==slug.casefold()]


def train_metadata_check_passed(slug, branch, train, changed, read=query):
    if not changed:
        return False
    matching = train_validation_runs(slug, train, changed, read)
    if not matching:
        return False
    latest = max(matching, key=lambda row: (row["run_number"], row["run_attempt"]))
    if latest["created_at"]<changed or latest["status"]!="completed" or latest["conclusion"]!="success":
        return False
    receipt = "train-{pr}-{base}-{head}-{body}".format(**train)
    jobs = read(["api",f"repos/{slug}/actions/runs/{latest['id']}/jobs?filter=latest&per_page=100"])["jobs"]
    return any(job["name"]==receipt and job["status"]=="completed" and job["conclusion"]=="success" for job in jobs)


VALIDATION_RERUNS=3
VALIDATION_GRACE=600
_waits={}


def waiting(reason,*,clock=time.monotonic,out=None):
    """Say why the merge waits, once for each new reason and again every five minutes; the merge step never waits
    in silence. Returns None, the merge step's own word for "not yet"."""
    now=clock()
    if _waits.get("reason")!=reason or now-_waits.get("at",0)>=300:
        _waits.update(reason=reason,at=now)
        print("Train merge pending",reason,file=out or sys.stderr,flush=True)
    return None


def rerun_hosted(endpoint,*,run=subprocess.run):
    reply = run(["gh","api","-X","POST",endpoint],text=True,capture_output=True,timeout=90)
    if reply.returncode:
        raise Refused("the hosted train validation could not be run again: "+reply.stderr.strip()[:300])


def recover_train_validation(slug, train, changed, *, read=query, write=None, now=None):
    """Why the hosted validation of this train has not passed yet, after acting on it: a failed run is run again up
    to VALIDATION_RERUNS times, and a train no run has validated VALIDATION_GRACE seconds after it was marked ready
    is reported as "untriggered" for the caller to trigger. A run that still fails after its re-runs is a measured
    rejection, which the slot's retry reopens later."""
    matching = train_validation_runs(slug, train, changed, read)
    live = [row for row in matching if row.get("conclusion")!="skipped"]
    if not live:
        since = datetime.fromisoformat(changed.replace("Z","+00:00")).timestamp()
        if (time.time() if now is None else now)-since>=VALIDATION_GRACE:
            return "untriggered"
        return "the hosted train validation has not started yet"
    latest = max(live, key=lambda row: (row["run_number"], row["run_attempt"]))
    if latest["status"]!="completed":
        return "the hosted train validation is running"
    if latest["conclusion"]=="success":
        return "the hosted train validation passed for an earlier description; a new run is due"
    from .host_refusal import run_refusal
    refused = run_refusal(slug,latest["id"],read=read)
    if refused:
        return "the hosted train validation waits: hosted checks are not being started by GitHub: "+refused
    attempt = latest.get("run_attempt") or 1
    write = write or rerun_hosted
    if attempt>VALIDATION_RERUNS:
        raise TrainRejected(f"hosted train validation {latest['conclusion']} after {VALIDATION_RERUNS} re-runs")
    write(f"repos/{slug}/actions/runs/{latest['id']}/rerun")
    return f"the hosted train validation {latest['conclusion']}; running it again (re-run {attempt} of {VALIDATION_RERUNS})"


class TrainRejected(Refused):
    """A measured final failure ends this promotion slot."""


def rerun_failed_checks(slug, rows, run, read):
    """A failed required hosted check on the train head is run again, not rejected: its run's failed jobs are re-run until
    VALIDATION_RERUNS attempts have failed. Returns True while a re-run is running or was just started (the train waits),
    False when the checks can be judged, and raises TrainRejected when the attempts are used up. A run that is still
    running is waited for, and a job GitHub never started is the caller's host_refused wait, never a rejection."""
    import re
    pattern = r"https://github\.com/"+re.escape(slug)+r"/actions/runs/([0-9]+)/job/[0-9]+"
    runs = {}
    for row in rows:
        match = re.fullmatch(pattern, row.get("link") or "", re.IGNORECASE)
        if not match:
            return False
        runs.setdefault(match[1], []).append(row["name"])
    waiting_on = False
    for run_id, names in runs.items():
        info = read(["api", f"repos/{slug}/actions/runs/{run_id}"])
        if info.get("status") != "completed":
            waiting_on = True
        elif (info.get("run_attempt") or 1) > VALIDATION_RERUNS:
            raise TrainRejected(f"failed hosted checks after {VALIDATION_RERUNS} re-runs: "+", ".join(names))
        else:
            reply = run(["gh", "api", "-X", "POST", f"repos/{slug}/actions/runs/{run_id}/rerun-failed-jobs"],
                        text=True, capture_output=True, timeout=90)
            if reply.returncode:
                raise Refused("the failed hosted checks could not be run again: "+(reply.stderr or "").strip()[:300])
            waiting_on = True
    return waiting_on


def current_train_checks(binding, train, run=subprocess.run, *, member=False, read=None):
    """Use the train PR's current job results. The commit rollup also counts superseded runs."""
    gate = runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/qa-gate-check.py"))
    fields = "name,bucket,workflow,link"
    result = run(["gh","pr","checks",str(train["pr"]),"--repo",binding["slug"],"--json",fields],
                 text=True,capture_output=True,timeout=90)
    if result.returncode not in (0,1,8) or not result.stdout.strip():
        return False
    checks = json.loads(result.stdout)
    if member:
        checks = member_check_rows(binding["slug"],checks)
    else:
        # The hosted train validation is judged by its own run and receipt, and a failed run of it is run again
        # (recover_train_validation); it never rejects the train from this list.
        checks = [row for row in checks if row.get("workflow")!="trusted-train"]
    scanning = any(row["id"]=="codeql" for row in binding["project"].get("matrix",[]))
    if scanning and binding["project"].get("codeScanningBillingException") is True:
        names = {row["name"] for row in checks if row["bucket"]=="fail" and gate["SCANNING"].fullmatch(row["name"])}
        if names:
            exempt = gate["billing_disabled"](binding["slug"],train["head"],names,gate["gh"])
            checks = [dict(row,bucket="pass") if row["name"] in exempt and row["bucket"]=="fail" else row for row in checks]
    failed = [row["name"] for row in checks if row["bucket"] in {"fail","cancel"}]
    if failed and host_refused(binding["slug"],[row for row in checks if row["bucket"] in {"fail","cancel"}]):
        # GitHub did not start these jobs (an account condition): the train and its members wait; nothing is rejected.
        return False
    if failed and not member:
        # The train's own checks are run again before the train is rejected (a flake must not cost the slot).
        if rerun_failed_checks(binding["slug"],[row for row in checks if row["bucket"] in {"fail","cancel"}],run,read or query):
            return False
    if failed:
        raise TrainRejected("failed hosted checks: "+", ".join(failed))
    if scanning:
        if gate["scanning_problems"](str(train["pr"]),binding["slug"],train["head"],checks,threads=False):
            return False
    return bool(checks) and all(row["bucket"] in (("pass",) if gate["SCANNING"].fullmatch(row["name"])
                                                  else gate["PASSING_CHECKS"]) for row in checks)


def host_refused(slug,rows,*,read=query):
    """Whether every one of these failed checks is a job GitHub never started (host_refusal)."""
    import re
    from .host_refusal import refusal
    pattern=r"https://github\.com/"+re.escape(slug)+r"/actions/runs/[0-9]+/job/([0-9]+)"
    for row in rows:
        match=re.fullmatch(pattern,row.get("link") or "",re.IGNORECASE)
        if not match or not refusal(slug,int(match[1]),read=read):
            return False
    return bool(rows)


def member_check_rows(slug,checks,*,read=query):
    """The hosted train validator is applicable only to the assembled train."""
    import re
    result=[]
    paths={}
    pattern=r"https://github\.com/"+re.escape(slug)+r"/actions/runs/([0-9]+)/job/[0-9]+"
    for row in checks:
        match=re.fullmatch(pattern,row.get("link",""),re.IGNORECASE) if row.get("workflow")=="trusted-train" else None
        if match:
            run_id=match[1]
            if run_id not in paths:
                paths[run_id]=read(["api",f"repos/{slug}/actions/runs/{run_id}"])["path"]
            if paths[run_id]==".github/workflows/trusted-train.yml":
                continue
        result.append(row)
    return result


def member_failures(binding,members,*,check=current_train_checks,refs=git,require_passing=False):
    if not members:
        return {}
    expected={f'refs/pull/{row["pr"]}/head':row["head"] for row in members}
    def confirm():
        lines=refs(binding["root"],"ls-remote","--refs","origin",*expected).splitlines()
        if {ref:sha for sha,ref in (line.split("\t") for line in lines)}!=expected:
            raise ReviewEvidenceChanged("member head changed while reading its checks")
    confirm()
    failed={}
    pending=False
    for row in members:
        try:
            if not check(binding,row,member=True):
                pending=True
        except TrainRejected as error:
            failed[str(row["pr"])]=dict(pr=row["pr"],issue=row["issue"],head=row["head"],message=str(error))
    confirm()
    if not failed and pending and require_passing:
        return None
    return failed


def require_verified_provenance(train,prepared,storage):
    packet = json.loads(read_plan(storage,prepared["verifiedProvenance"]))
    if ((packet["pr"],packet["head"],packet["body"])!=(train["pr"],train["head"],train["body"])
            or packet["report"]["exit"]!=0 or train["body"]!=prepared["provenanceReport"]["body"]):
        raise Refused("the final provenance evidence differs from the train at merge time")


def inspect_open_train(binding,branch,train):
    """The hosted train exactly as reviewed: open, on its branch, unedited and free of conflicts. A review thread
    never rejects it; the promotion service holds the train while one is unresolved."""
    pull = inspect_pull(binding,train["pr"],train["head"],include_body=True,promotion=True)
    if (pull["state"]!="OPEN" or pull["base"]!=binding["branch"] or pull["headBranch"]!=branch
            or hashlib.sha256(pull["body"].encode()).hexdigest()!=train["body"]):
        raise ReviewEvidenceChanged("the hosted train changed after provenance review")
    if pull.get("mergeable")=="CONFLICTING" or pull["mergeState"]=="DIRTY":
        raise TrainRejected("train conflicts with the default branch")
    return pull


def confirm_merge(reply,storage,train,observation):
    if reply.returncode:
        log = save_bytes(storage,(reply.stdout+"\n"+reply.stderr).encode())
        raise Refused(f"promotion requires hosted reconciliation (exit {reply.returncode}, log {log})")
    result = json.loads(reply.stdout)
    if result["pr"]!=train["pr"] or result["train"]!=observation["branch"] or result["exit"]!=0 or not result["verified_merge"]:
        raise Refused("promotion writer did not confirm the merged train")
    return result


def train_checks_wait(binding,train,pull,storage,*,read=None,now=None):
    """Why the train's hosted checks have not passed. "Still running" is said only of a required check that has a run
    queued or in progress on the current head; a required check with no run at all is started again and then asked
    of the owner (check_never_started)."""
    from . import check_never_started as started
    slug,pr,head = binding["slug"],train["pr"],train["head"]
    since = max(filter(None,(started.epoch_of(pull.get("lastEditedAt")),started.epoch_of(pull.get("readyAt")))),default=None)
    why = started.evaluate(slug,binding["branch"],pr,head,storage,kind="train",since=since,read=read,now=now,
                           reopen=lambda:started.train_reopen(slug,pr,storage))
    if why:
        return why
    try:
        live = started.running(started.required_contexts(slug,binding["branch"],read=read),started.runs_on(slug,head,read=read))
    except (Refused,OSError,ValueError,KeyError,TypeError):
        live = True
    return "the train's hosted checks are still running" if live else "the train's required checks have not all passed"


def promote_verified(binding,observation,prepared,storage,lock,*,run=subprocess.run):
    train = observation["train"]
    require_verified_provenance(train,prepared,storage)
    program = Path(__file__).resolve().parents[1]/"scripts/train-promote"
    with review_checkout(binding) as source:
        if git(source["root"],"rev-parse","HEAD")!=train["base"]:
            raise ReviewEvidenceChanged("default branch advanced before the merge")
        branch = observation["branch"]
        from . import check_never_started
        check_never_started.finish_reopen(binding["slug"],train["pr"],storage)
        pull = inspect_open_train(binding,branch,train)
        from .train_threads import blocking
        if blocking(binding,train["pr"],pull["unresolved"]):
            # A thread opened after the service last read the train: the merge waits for it to be resolved.
            return waiting("a review thread opened since the last pass is unresolved on the train")
        ready = ["gh","pr","ready",str(train["pr"]),"--repo",binding["slug"]]
        hosted = dict(check=True,cwd=source["root"],pass_fds=(lock,),text=True,capture_output=True,timeout=90)
        if pull["draft"]:
            run(ready,**hosted)
            return waiting("the train was marked ready; its hosted validation starts now")
        if not current_train_checks(binding,train):
            return waiting(train_checks_wait(binding,train,pull,storage))
        if pull["mergeState"] not in ("CLEAN","HAS_HOOKS","UNSTABLE"):
            return waiting("GitHub reports the train as "+str(pull["mergeState"]))
        changed = max(filter(None,(pull["lastEditedAt"],pull["readyAt"])),default=None)
        if not pull["readyAt"] or not changed:
            return waiting("GitHub has not recorded when the train was marked ready")
        if not train_metadata_check_passed(binding["slug"],branch,train,changed):
            reason = recover_train_validation(binding["slug"],train,changed)
            if reason=="untriggered":
                # Only a ready-for-review event starts the hosted validation, so the train returns to draft and the
                # next pass marks it ready again.
                run(ready+["--undo"],**hosted)
                reason = "no hosted validation ran for the train; it was returned to draft to start one"
            return waiting(reason)
        reply = run([*argv_for(program),str(train["pr"]),"--json","--verified-body="+train["body"]],cwd=source["root"],
                    env=dict(os.environ,PROCESS_PROJECT_ROOT=source["root"]),pass_fds=(lock,),stdin=subprocess.DEVNULL,
                    text=True,capture_output=True,timeout=900)
    return confirm_merge(reply,storage,train,observation)
