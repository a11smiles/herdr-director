"""Publish a verified worker commit through the registered project's PR opener."""
import json
import fcntl
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import tempfile

from .dispatch import Refused,check_epoch
from .config import project_binding, registered_program
from .journal import Conflict
from .manual_merge import import_landed_task
from .migration_completion import advance_migrations
from .metadata_correction import architect_identity,editable_finding,merge_correction,verify_correction
from .plans import read_plan,save_bytes
from .pull_review import TASK,review_checkout,task_evidence
from .tracker import query
from .task_completion import complete_task
from .task_start import start_task
from .iteration import check_iteration
from .task_security import security_correction
from .task_links import link_task, requirement_lock
from .task_create import complete_create
from .train_source import git
from .worker_receipts import verify_pr_handoff,source_for


def branch_pull(binding,branch,read=query):
    owner = binding["slug"].split("/")[0]
    found = read(["api","--method","GET","repos/"+binding["slug"]+"/pulls","-f","state=all","-f","head="+owner+":"+branch,
                  "-F","per_page=2"])
    if len(found)>1:
        raise Refused("task branch identifies multiple PRs")
    if not found:
        return None
    pr = found[0]
    if (pr["head"]["ref"]!=branch or pr["base"]["ref"]!=binding["branch"] or
            any(pr[s]["repo"]["full_name"].casefold()!=binding["slug"].casefold() for s in ("head","base"))):
        raise Refused("task branch belongs to a different PR or base")
    return dict(pr=pr["number"],head=pr["head"]["sha"],body=pr["body"],state=pr["state"],merged=bool(pr["merged_at"]))


def confirm_issue_target(binding,issue,existing,read=query):
    owner,repo = binding["slug"].split("/")
    reply = read(["api","graphql","-f","query="+TASK,"-f","owner="+owner,"-f","repo="+repo,"-F","issue="+str(issue)])
    remote = reply["data"]["repository"]
    task = remote["issue"]
    if (reply.get("errors") or remote["nameWithOwner"].casefold()!=binding["slug"].casefold()
            or task["number"]!=issue or (task["issueType"] or {}).get("name")!="Task"):
        raise Refused("PR publication cannot confirm the target Task")
    links = task["closedByPullRequestsReferences"]
    expected = [existing["pr"]] if existing else []
    if links["totalCount"]!=len(expected) or [node["number"] for node in links["nodes"]]!=expected:
        raise Refused("Task already has another closing PR or branch attribution changed")


def amend_description(current,original,proposed):
    """Apply only changes between the two signed handoffs, preserving other authors' additions."""
    if current==original or current==proposed:
        return proposed
    with tempfile.TemporaryDirectory() as scratch:
        paths=[]
        for name,text in (("current",current),("original",original),("proposed",proposed)):
            path=Path(scratch)/name
            path.write_bytes(text.encode())
            paths.append(path)
        merged=subprocess.run(["git","merge-file","-p",*paths],capture_output=True,timeout=30)
    if merged.returncode:
        raise Refused("corrected handoff overlaps an independent PR description edit")
    return merged.stdout.decode()


def update_description(binding,pr,text):
    reply=subprocess.run(["gh","api","--method","PATCH",f'repos/{binding["slug"]}/pulls/{pr}',"--input","-","--silent"],
                         input=json.dumps(dict(body=text)),text=True,capture_output=True,timeout=120)
    if reply.returncode:
        raise Refused(f"task PR description needs readback (exit {reply.returncode})")


def publish_task(binding,state,issue,source,storage,qa_storage,fence,*,lookup=branch_pull,verify=task_evidence,
                 confirm_issue=confirm_issue_target,update=update_description):
    task = state["tasks"][str(issue)]
    action = state["actions"][task["prReceipt"]]
    if (task["stage"]!="publish-task-pr" or task["active"] or action["stage"]!="completion" or
            action["status"]!="settled" or action["disposition"]!="approved"):
        raise Refused("PR publication requires the settled architect handoff")
    handoff = json.loads(read_plan(storage,action["assessment"]))
    verify_pr_handoff(state,action,handoff)
    head,branch = handoff["head"],handoff["branch"]
    if task.get("started") and branch!=task["started"]["branch"]:
        raise Refused("PR handoff changed the branch authorized by the project start command")
    qa = json.loads(read_plan(qa_storage,handoff["qa"]))
    if qa["issue"]!=issue or qa["head"]!=head or head!=source["revision"] or qa["report"] not in handoff["body"]:
        raise Refused("PR body does not preserve the approved QA report")
    existing = lookup(binding,branch)
    if existing and existing["merged"]:
        if existing["head"]!=head:
            raise Refused("task branch has already landed at another head")
        return dict(pr=existing["pr"],head=head,merged=True)
    if existing and existing["state"]!="open":
        raise Refused("task branch belongs to a closed PR")
    confirm_issue(binding,issue,existing)
    prior=task.get("publication") or {}
    correction=prior.get("handoff") and prior["handoff"]!=action["assessment"]
    if action.get("metadataEvidence"):
        if not correction or not existing or existing["head"]!=head or existing["pr"]!=prior["pr"]:
            raise Refused("metadata correction must target the original open PR and head")
        old=json.loads(read_plan(storage,prior["handoff"]))
        details=verify_correction(storage,action,old,handoff)
        if existing["pr"]!=details["pr"]:
            raise Refused("metadata correction targets a different PR")
        amended=merge_correction(existing["body"],details["body"],handoff["body"])
        fence()
        if lookup(binding,branch)!=existing:
            raise Refused("PR changed before publishing the metadata repair")
        if existing["body"]!=amended:
            update(binding,existing["pr"],amended)
        if lookup(binding,branch)!=dict(existing,body=amended):
            raise Refused("metadata correction needs hosted readback")
        verify(binding,issue,existing["pr"],head)
        return dict(pr=existing["pr"],head=head,merged=False,handoff=action["assessment"])
    if correction:
        old=json.loads(read_plan(storage,prior["handoff"]))
        if (not existing or existing["pr"]!=prior["pr"] or old["issue"]!=issue or old["branch"]!=branch
                or old["head"]!=prior["head"] or existing["head"] not in {old["head"],head}):
            raise Refused("corrected handoff must retain the original task, branch and PR")
        amended=amend_description(existing["body"],old["body"],handoff["body"])
    ref = "refs/heads/"+branch
    with review_checkout(binding) as trusted,tempfile.TemporaryDirectory() as tmp:
        if branch==trusted["branch"] or branch.startswith(trusted["project"].get("train",{}).get("branchPrefix","refs/")):
            raise Refused("task publication cannot update a protected branch")
        root = Path(trusted["root"])
        opener = registered_program(trusted, "openPr")
        remote = git(root,"remote","get-url","origin")
        checkout = Path(tmp)/"task"
        git(root,"clone","--no-local","--no-checkout","--single-branch","--branch",binding["branch"],"--",remote,checkout)
        git(checkout,"config","core.hooksPath","/dev/null")
        git(checkout,"-c","fetch.fsckObjects=true","fetch","--no-tags","--",source["repository"],head)
        git(checkout,"checkout","-qb",branch,head)
        seen = git(checkout,"ls-remote","--refs","origin",ref)
        if seen and seen!=head+"\t"+ref:
            previous = (task.get("launchAdmission") or {}).get("source",{})
            if (not existing or (not correction and previous.get("ref")!=f'refs/pull/{existing["pr"]}/head')
                    or seen!=existing["head"]+"\t"+ref):
                raise Refused("task branch was changed by another writer")
            git(checkout,"fetch","--no-tags","origin",ref)
            git(checkout,"merge-base","--is-ancestor",existing["head"],head)
        if seen!=head+"\t"+ref:
            fence()
            git(checkout,"push","origin",head+":"+ref)
        if git(checkout,"ls-remote","--refs","origin",ref)!=head+"\t"+ref:
            raise Refused("task branch readback differs from the approved head")
        notes_warning = None
        if source.get("verifiedHistory") and git(checkout,"ls-remote","--refs",source["repository"],"refs/notes/agent"):
            git(checkout,"fetch","--no-tags",source["repository"],"refs/notes/agent:refs/notes/agent")
            git(checkout,"config","user.name","Process")
            git(checkout,"config","user.email","process@localhost")
            share = Path(__file__).resolve().parents[1]/"scripts/agent-note"
            fence()
            shared = subprocess.run([share,"push-notes","origin"],cwd=checkout,capture_output=True,
                                    stdin=subprocess.DEVNULL,timeout=110)
            if shared.returncode or shared.stderr:
                notes_warning = save_bytes(storage,shared.stdout+b"\n"+shared.stderr)
        if correction and existing["body"]!=amended:
            fence()
            observed=lookup(binding,branch)
            if observed!=dict(existing,head=head):
                raise Refused("PR changed before publishing the corrected description")
            update(binding,existing["pr"],amended)
        if not existing:
            # The project opener runs gh against this checkout. A single-branch
            # clone initially tracks only the base, even after pushing the task.
            git(checkout,"remote","set-branches","--add","origin",branch)
            git(checkout,"fetch","--no-tags","origin",ref+":refs/remotes/origin/"+branch)
            if git(checkout,"rev-parse","refs/remotes/origin/"+branch)!=head:
                raise Refused("task branch changed before PR creation")
            git(checkout,"branch","--set-upstream-to=origin/"+branch,branch)
            body = Path(tmp)/"pr.md"
            body.write_text(handoff["body"])
            fence()
            confirm_issue(binding,issue,None)
            result = subprocess.run([opener,str(issue),handoff["title"],body],cwd=checkout,capture_output=True,
                                    stdin=subprocess.DEVNULL,env=dict(os.environ,PROCESS_PROJECT_ROOT=str(root)),timeout=300)
            if result.returncode:
                log = save_bytes(storage,result.stdout+b"\n"+result.stderr)
                raise Refused(f"project PR opener needs readback (exit {result.returncode}, log {log})")
        current = lookup(binding,branch)
        if (not current or current["state"]!="open" or current["head"]!=head or qa["report"] not in current["body"] or
                (not existing and current["body"]!=handoff["body"]) or (correction and current["body"]!=amended)):
            raise Refused("published PR differs from its authorized head or body")
        verify(binding,issue,current["pr"],head)
        result = dict(pr=current["pr"],head=head,merged=False,handoff=action["assessment"])
        if notes_warning:
            result["notesWarning"]=notes_warning
        return result


class TaskPublication:
    def __init__(self,cfg,store,enabled,security=None,admission=None,check_start=None):
        self.cfg,self.store,self.enabled = cfg,store,enabled
        self.security = security
        self.admission = admission
        self.check_start = check_start
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.future,self.next_at = None,0

    def advance(self,*,publish=publish_task,materialize=source_for,complete=complete_task,start=start_task):
        if not self.enabled():
            return
        witness = Path(self.cfg["witness"])
        with witness.with_suffix(".publication-lock").open("a+b") as lock:
            try:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                return
            _,state = self.store.read()
            if not state or (state.get("owner") or {}).get("machine")!=self.cfg["machine"]:
                return
            binding = project_binding(self.cfg["worktree"])
            if binding["slug"]!=state["project"]:
                raise Refused("publication belongs to another registered checkout")
            for key,task in state.get("tasks",{}).items():
                starting = (task["stage"]=="development" and not task.get("active")
                            and (task.get("launchAdmission") or {}).get("requiresStart")
                            and (task.get("started") or {}).get("plan")!=task.get("approvedPlan"))
                if (not starting and task["stage"] not in {"publish-task-pr","verify-task-completion"}) or key in state.get("landedTasks",{}):
                    continue
                def fence():
                    tip,live = self.store.read()
                    check_epoch(live,state["epoch"])
                    if (not self.enabled() or live["owner"]!=state["owner"] or live["tasks"].get(key)!=task
                            or key in live.get("landedTasks",{})):
                        raise Refused("PR publication lost its current task or owner")
                    return tip,live
                issue = int(key)
                measured_tip = None
                try:
                    if starting:
                        if self.check_start:
                            self.check_start(int(key))
                        else:
                            check_iteration(binding,int(key))
                    if starting and task.get("recheckClaims"):
                        if self.admission is None:
                            raise Refused("development resource check unavailable")
                        measured_tip,measured_state=fence()
                        changes=dict(launchAdmission=self.admission(measured_state,issue),recheckClaims=False)
                    elif starting:
                        receipt = start(binding,state,issue,materialize(self.cfg,state,issue),witness.with_suffix(".plans"),
                                        witness.with_suffix(".pr-evidence"),fence)
                        changes = dict(started=receipt)
                    elif task["stage"]=="verify-task-completion":
                        result = complete(binding,state,issue,witness.with_suffix(".pr-evidence"),
                                          witness.with_suffix(".qa-evidence"),fence)
                        changes = dict(completionCheck=result)
                        if result["next"]=="correct-provenance-report":
                            digest=result["digest"]
                            history=state["stages"].get(f"{issue}/qa",[])
                            limit=task.get("historyBaseline",{}).get("remaining",{}).get("qa",5)
                            repeated=any(state["actions"][entry].get("gateEvidence")==digest for entry in history)
                            if repeated or len(history)>=limit:
                                changes.update(stage="adjudicate-delivery-gate",gateDecision=dict(
                                    gate="provenance",head=result["head"],digest=digest,receipt=task["qaReceipt"],
                                    exhausted=["qa"] if len(history)>=limit else [],
                                    reason="unchanged provenance finding" if repeated else "stage limit"))
                            else:
                                changes.update(stage="qa",rechecks=dict(task.get("rechecks",{}),qa=digest,completion=digest))
                        if result["next"]=="correct-task-metadata":
                            digest=result["digest"]
                            history=state["stages"].get(f"{issue}/completion",[])
                            limit=task.get("historyBaseline",{}).get("remaining",{}).get("completion",5)
                            repeated=any(state["actions"][entry].get("metadataFinding")==result["finding"] for entry in history)
                            actor=architect_identity(self.cfg["targets"]["completion"])
                            details=json.loads(read_plan(witness.with_suffix(".pr-evidence"),digest))
                            editable=editable_finding(details,actor)
                            if len(history)>=limit or repeated or not editable:
                                changes.update(stage="adjudicate-delivery-gate",gateDecision=dict(
                                    gate="metadata",head=result["head"],digest=digest,receipt=task["prReceipt"],
                                    exhausted=["completion"] if len(history)>=limit else [],
                                    reason="stage limit" if len(history)>=limit else "unchanged metadata finding"))
                                if task.get("metadataRemeasured")==digest:
                                    changes["gateDecision"]["reason"]="unchanged after remeasurement"
                                elif len(history)<limit and not editable:
                                    changes["gateDecision"]["reason"]="requires correction outside architect assessment fields"
                            else:
                                changes.update(stage="completion",metadataCorrection=dict(result,actor=actor),
                                               rechecks=dict(task.get("rechecks",{}),completion=digest))
                        if result.get("failed")==["security"]:
                            changes.update(security_correction(state,issue,witness.with_suffix(".pr-evidence"),witness.with_suffix(".plans")))
                        if result.get("next")=="review-task-security" and result==task.get("completionCheck") and self.security:
                            changes.update(self.security(binding,state,issue,witness.with_suffix(".pr-evidence"),fence))
                        if result["next"]=="complete":
                            changes["stage"]="complete"
                    else:
                        source = materialize(self.cfg,state,issue)
                        receipt = publish(binding,state,issue,source,witness.with_suffix(".pr-evidence"),
                                          witness.with_suffix(".qa-evidence"),fence)
                        if receipt["merged"]:
                            fence()
                            import_landed_task(self.store,self.cfg["machine"],binding,issue,receipt["pr"],receipt["head"])
                            continue
                        changes = dict(publication=receipt,stage="verify-task-completion")
                    if task.get("publicationError"):
                        changes["publicationError"]=None
                except Exception as error:
                    # Native project commands can supply their own refusal types. One task cannot starve its peers.
                    detail = save_bytes(witness.with_suffix(".pr-evidence"),str(error).encode())
                    changes = dict(publicationError=dict(stage=task["stage"],error=type(error).__name__,detail=detail))
                if all(task.get(name)==value for name,value in changes.items()):
                    continue
                for _ in range(8):
                    try:
                        tip,live = fence()
                    except Refused:
                        break
                    if measured_tip is not None and tip!=measured_tip:
                        break
                    live["tasks"][key].update(changes)
                    try:
                        self.store.append(tip,live)
                        break
                    except Conflict:
                        continue
                else:
                    raise Conflict("PR publication readback needs journal reconciliation")
            advance_migrations(self.cfg,self.store,binding,state,self.enabled)
            for parent,child in state.get("pendingTaskLinks",{}).items():
                link_task(self.cfg,self.store,binding,int(parent),child,self.enabled)
            for parent in state.get("pendingTaskCreates",{}):
                try:
                    with requirement_lock(self.cfg,int(parent)):
                        complete_create(self.cfg,self.store,binding,int(parent),self.enabled)
                except Refused as error:
                    print(f"Requirement #{parent} Task creation: {error}",file=sys.stderr,flush=True)

    def poll(self):
        if time.monotonic()<self.next_at or (self.future and not self.future.done()):
            return
        if self.future:
            try:
                self.future.result()
            except Exception as error:
                print("Task publication pending",type(error).__name__,file=sys.stderr,flush=True)
        self.next_at = time.monotonic()+15
        self.future = self.pool.submit(self.advance)

    def close(self):
        self.pool.shutdown(wait=True)
