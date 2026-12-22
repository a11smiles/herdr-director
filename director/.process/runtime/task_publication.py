"""Publish a verified worker commit through the registered project's PR opener."""
import json
import fcntl
import threading
import os
import re
import sys
import time
from concurrent.futures import Future,ThreadPoolExecutor,TimeoutError as FutureTimeout
from contextlib import nullcontext
from pathlib import Path
import subprocess
import tempfile

from . import gate_findings,review_threads
from .dispatch import Unreadable, Refused,check_epoch,BudgetExhausted
from .config import project_binding, registered_program
from .journal import Conflict
from .manual_merge import import_landed_task
from .migration_completion import advance_migrations,pull_open
from .review_coverage import covered as covered_by_principal
from .metadata_correction import BLOCK,architect_identity,editable_finding,merge_correction,verify_correction
from .plans import read_plan,save_bytes
from .pull_review import TASK,ReviewTargetChanged,review_checkout,task_evidence
from .tracker import query
from .task_completion import complete_task
from .task_start import start_task,CriteriaChanged
from .iteration import check_iteration
from .task_security import security_correction
from .task_links import link_task, requirement_lock
from .head_retarget import retarget_task
from .task_create import complete_create
from .train_source import git
from .worker_receipts import verify_pr_handoff,source_for
from .seat_yield import fault
from .launch_argv import argv_for


# How long the project may refuse the start of an approved plan for one reason before the Task is stopped.
START_BOUND=600
# The stages whose step the process takes itself with no team: its own lane, so a start that waits on the host (a
# project command can take minutes) never delays them, and they are served nearest to the merge first.
PROCESS_LANE=("verify-task-completion","publish-task-pr")


def owed_start(task):
    """Whether this Task is owed the project's start of its approved plan (a project command that can take minutes)."""
    return bool(task.get("stage")=="development" and not task.get("active")
                and (task.get("launchAdmission") or {}).get("requiresStart")
                and (task.get("started") or {}).get("plan")!=task.get("approvedPlan"))


def lane_of(task):
    """The lane that serves this Task: "steps" for a step the process takes with no team, "starts" for the start of an
    approved plan, "main" for everything else. Each Task is in one lane at a time, so its writes stay serial."""
    return "steps" if task.get("stage") in PROCESS_LANE else "starts" if owed_start(task) else "main"


def step_order(row):
    """Nearest to the merge first: a completion check before a pull request to publish, and in each a Task whose last
    measurement of this head only waits for its hosted checks (a read of one pull request, no clone) before one whose
    measurement is to be made: a slow measurement never keeps the nearly finished Tasks behind it."""
    key,task=row
    check,published=task.get("completionCheck") or {},task.get("publication") or {}
    waiting=check.get("next")=="await-task-checks" and check.get("head")==published.get("head")
    return (0 if task.get("stage")=="verify-task-completion" else 1,0 if waiting else 1,int(key))


# One writer at a time on a pull request: the completion check and the metadata sweep both write its description.
from .pr_locks import pr_lock,pr_write,PullBusy


# The seconds between looks for a Task that has come due or an ended step, and the seconds after which a worker still at its
# step is taken for hung: its Task gets a new worker (a step is idempotent and fenced by the journal) and the others are untouched.
STEP_SCAN=0.5
STEP_HANG=300
# A process step that took this many seconds is said on one line and kept on the Task's row (processLog, the last LOG_KEPT), so a long hand-off is named from data.
STEP_NOTE=5
LOG_KEPT=8
# A Task's step is taken again no sooner than this after it was last begun (the pass interval it always had).
STEP_GAP=15
SEAT=("seatYields","slotWait","slotYielded","slotResumed","dispatchWait","processLog")
PUBLICATION_BOUND=1800
# How old this pass's reading of the journal may be before a Task's step starts: the passes are long, and the record of a
# Task that moves while an earlier Task is measured is read again, not refused against.
FRESH_AFTER=5
# Hosted re-triggers (re-runs and reopens) made in any window of RETRIGGER_WINDOW seconds, whatever the passes: GitHub is
# asked gently after an outage, and a busy lane is paced as a quiet one is.
RETRIGGERS=2
RETRIGGER_WINDOW=15
# Workers of the process lane at once: the Tasks beyond the cap are served as workers end, the one longest unserved first.
STEP_THREADS=12
# Readings and writes of the journal a finished step is recorded with, and the pause (seconds, growing each time) after a write another writer moved.
RECORD_TRIES=12
RECORD_PAUSE=0.1
# Seconds a step waits for the sequencer's answer to its change before it fails loudly and is tried again next pass.
RECORD_WAIT=120
# Measurements of a Task's file claims made in one step when no claims check can verify them on a head that moved.
ADMIT_TRIES=5



def refusal_since(before,now_error,*,clock=None):
    """When the same refusal began: the earlier record's start when it is the same kind of refusal at the same stage. The
    text of a refusal varies with what it counted (journal commits, ids, timestamps), so it is no part of the key: a
    refusal that changes its words each pass is still the one that has stood, and its bound is reached."""
    before=before or {}
    same=before.get("since") and (before.get("error"),before.get("stage"))==(now_error.get("error"),now_error.get("stage"))
    return before["since"] if same else int((clock or time.time)())

class RecordMoved(Refused):
    """The Task's record changed in the journal while its step ran. Nothing was lost: the next pass reads the record as it
    is now and takes the step from there, so this is no refusal to say and no failure to count."""


class _Turn:
    """One task's publication step: the checkout, the observed journal state and its fenced collaborators."""
    def __init__(self,**fields):
        self.__dict__.update(fields)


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
    remote = (reply.get("data") or {}).get("repository") or {}
    task = remote.get("issue") or {}
    if (reply.get("errors") or remote.get("nameWithOwner","").casefold()!=binding["slug"].casefold()
            or task.get("number")!=issue or (task.get("issueType") or {}).get("name")!="Task"):
        raise Refused("PR publication cannot confirm the target Task")
    links = task["closedByPullRequestsReferences"]
    expected = [existing["pr"]] if existing else []
    if links["totalCount"]!=len(expected) or [node["number"] for node in links["nodes"]]!=expected:
        raise Refused("Task already has another closing PR or branch attribution changed")


KEPT="<!-- description-edits: lines an editor added that overlapped a corrected handoff, kept by the process -->"


def owned_sections(body):
    """(text, kept edits, metadata tail) of a PR description. The process writes the last two itself after the
    handoff text, so they are never another author's edit: the tail is the metadata block and what its writer
    put after it."""
    found=BLOCK.search(body)
    tail=body[found.start():].rstrip() if found else ""
    text,_,kept=(body[:found.start()] if found else body).partition(KEPT)
    return text.rstrip(),[line for line in kept.splitlines() if line.strip()],tail


LANE_LINE=re.compile(r"(?i)^\s*Lane:")


def without_lane(kept):
    """Kept edits without a Lane line: the lane is the metadata writer's own line in the handoff text, and a second
    one below it makes the description invalid."""
    return [line for line in kept if not LANE_LINE.match(line)]


def repaired_description(body):
    """The description with a Lane line the process kept by mistake removed, or None when there is none."""
    text,kept,block=owned_sections(body)
    if kept==without_lane(kept) or not any(LANE_LINE.match(line) for line in text.splitlines()):
        return None
    return join_sections(text,without_lane(kept),block)


def repair_description(binding,pr,*,read=None,update=None):
    """Remove the process's own duplicate Lane line from a published description. True when it was rewritten."""
    from .tracker import query
    body=(read or (lambda:query(["api",f'repos/{binding["slug"]}/pulls/{pr}']).get("body") or ""))()
    repaired=repaired_description(body)
    if repaired is None:
        return False
    (update or update_description)(binding,pr,repaired)
    return True


def join_sections(text,kept,block):
    return "\n\n".join(part for part in (text,"\n".join([KEPT,*kept]) if kept else "",block) if part)


def merge_texts(current,original,proposed):
    """The three-way merge of the handoff text, or None when the edits overlap."""
    with tempfile.TemporaryDirectory() as scratch:
        paths=[]
        for name,text in (("current",current),("original",original),("proposed",proposed)):
            path=Path(scratch)/name
            path.write_bytes(text.encode())
            paths.append(path)
        merged=subprocess.run(["git","merge-file","-p",*paths],capture_output=True,timeout=30)
    return None if merged.returncode else merged.stdout.decode()


def amend_description(current,original,proposed,keep=""):
    """Apply only the changes between the two signed handoffs. The metadata block and the kept edits are the
    process's own sections: they are set aside and written back after the new handoff text. Another author's
    additions survive the merge; where they overlap the correction, the handoff text wins and their lines are
    kept in a section below it, so a description edit never holds the publication."""
    if current==original or current==proposed:
        return proposed
    if not BLOCK.search(current) and KEPT not in current:
        merged=merge_texts(current,original,proposed)
        if merged is not None and keep in merged:
            return merged
    text,kept,block=owned_sections(current)
    before,_,_=owned_sections(original)
    after,_,revised=owned_sections(proposed)
    if text in (before,after):
        merged=after
    else:
        merged=merge_texts(text+"\n",before+"\n",after+"\n")
        merged=merged.rstrip() if merged is not None and keep.strip() in merged else None
    if merged is None:
        signed=set(before.splitlines())|set(after.splitlines())|set(kept)
        kept=kept+[line for line in dict.fromkeys(text.splitlines()) if line.strip() and line not in signed]
        merged=after
    return join_sections(merged,without_lane(kept) if any(LANE_LINE.match(line) for line in merged.splitlines()) else kept,
                         revised or block)


def update_description(binding,pr,text):
    reply=subprocess.run(["gh","api","--method","PATCH",f'repos/{binding["slug"]}/pulls/{pr}',"--input","-","--silent"],
                         input=json.dumps(dict(body=text)),text=True,capture_output=True,timeout=120)
    if reply.returncode:
        raise Refused(f"task PR description needs readback (exit {reply.returncode})")


def verified_handoff(state,issue,source,storage,qa_storage):
    """The settled architect handoff and its QA report, refused unless both match the Task, branch and head."""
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
    return task,action,handoff,qa


def landed_publication(existing,head):
    """The receipt for a task branch already merged at the approved head; refuses a different head or a closed PR."""
    if existing and existing["merged"]:
        if existing["head"]!=head:
            raise Refused("task branch has already landed at another head")
        return dict(pr=existing["pr"],head=head,merged=True)
    if existing and existing["state"]!="open":
        raise Refused("task branch belongs to a closed PR")
    return None


def republish_metadata(binding,issue,context,fence,*,lookup,verify,update):
    """Amend only the original open PR's description with a verified metadata correction."""
    action,handoff,existing,prior,storage = (context[k] for k in ("action","handoff","existing","prior","storage"))
    head,branch = handoff["head"],handoff["branch"]
    if not context["correction"] or not existing or existing["head"]!=head or existing["pr"]!=prior["pr"]:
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
        with pr_write(existing["pr"]):
            update(binding,existing["pr"],amended)
    if lookup(binding,branch)!=dict(existing,body=amended):
        raise Refused("metadata correction needs hosted readback")
    verify(binding,issue,existing["pr"],head)
    return dict(pr=existing["pr"],head=head,merged=False,handoff=action["assessment"])


def corrected_description(existing,prior,handoff,issue,storage,keep=""):
    """The open PR's description with the corrected handoff applied, once the handoff keeps task, branch and PR."""
    old=json.loads(read_plan(storage,prior["handoff"]))
    head,branch = handoff["head"],handoff["branch"]
    # A head that answers review comments is on the PR before its handoff (push_answer): it is the Task's own.
    if (not existing or existing["pr"]!=prior["pr"] or old["issue"]!=issue or old["branch"]!=branch
            or old["head"]!=prior["head"] or existing["head"] not in {old["head"],head,prior.get("pushed")}):
        raise Refused("corrected handoff must retain the original task, branch and PR")
    return amend_description(existing["body"],old["body"],handoff["body"],keep)


def push_task_branch(checkout,task,existing,correction,head,ref,fence):
    """Push the approved head to the task branch unless it is already there; never over another writer's commits."""
    seen = git(checkout,"ls-remote","--refs","origin",ref)
    if seen and seen!=head+"\t"+ref:
        previous = (task.get("launchAdmission") or {}).get("source",{})
        # The process pushed this head itself before the default branch moved under it and no PR could be opened.
        merged = (task.get("baseMerge") or {}).get("head")
        own = not existing and merged and seen==merged+"\t"+ref
        if not own and (not existing or (not correction and previous.get("ref")!=f'refs/pull/{existing["pr"]}/head')
                        or seen!=existing["head"]+"\t"+ref):
            raise Refused("task branch was changed by another writer")
        git(checkout,"fetch","--no-tags","origin",ref)
        git(checkout,"merge-base","--is-ancestor",merged if own else existing["head"],head)
    if seen!=head+"\t"+ref:
        fence()
        git(checkout,"push","origin",head+":"+ref)
    if git(checkout,"ls-remote","--refs","origin",ref)!=head+"\t"+ref:
        raise Refused("task branch readback differs from the approved head")


def push_answer(binding,task,source,head,storage,fence,*,lookup=branch_pull):
    """Put a conformance-approved head that answers review comments on the Task's open PR ahead of its handoff, so
    the comments are closed without waiting for QA. Only the branch moves: the description, the recorded publication
    and the completion check stay with the handoff. Returns the journal change."""
    prior=task["publication"]
    branch=json.loads(read_plan(storage,prior["handoff"]))["branch"]
    existing=lookup(binding,branch)
    if not existing or existing["state"]!="open" or existing["merged"] or existing["pr"]!=prior["pr"] or source["revision"]!=head:
        raise Refused("the answering head needs the Task's open PR and its verified source")
    if existing["head"]!=head:
        with review_checkout(binding) as trusted,tempfile.TemporaryDirectory() as tmp:
            if branch==trusted["branch"] or branch.startswith(trusted["project"].get("train",{}).get("branchPrefix","refs/")):
                raise Refused("task publication cannot update a protected branch")
            root=Path(trusted["root"])
            checkout=Path(tmp)/"task"
            git(root,"clone","--config","maintenance.auto=false","--no-local","--no-checkout","--single-branch",
                "--branch",binding["branch"],"--",git(root,"remote","get-url","origin"),checkout)
            git(checkout,"config","core.hooksPath","/dev/null")
            git(checkout,"-c","fetch.fsckObjects=true","fetch","--no-tags","--",source["repository"],head)
            git(checkout,"checkout","-qb",branch,head)
            push_task_branch(checkout,task,existing,True,head,"refs/heads/"+branch,fence)
    return dict(publication=dict(prior,pushed=head))


def share_task_notes(checkout,source,storage,fence):
    """Publish the worker's attribution notes; returns the stored warning digest when the push is not clean."""
    if not (source.get("verifiedHistory") and git(checkout,"ls-remote","--refs",source["repository"],"refs/notes/agent")):
        return None
    git(checkout,"fetch","--no-tags",source["repository"],"refs/notes/agent:refs/notes/agent")
    git(checkout,"config","user.name","Process")
    git(checkout,"config","user.email","process@localhost")
    share = Path(__file__).resolve().parents[1]/"scripts/agent-note"
    fence()
    shared = subprocess.run([*argv_for(share),"push-notes","origin"],cwd=checkout,capture_output=True,
                            stdin=subprocess.DEVNULL,timeout=110)
    if shared.returncode or shared.stderr:
        return save_bytes(storage,shared.stdout+b"\n"+shared.stderr)
    return None


def track_task_branch(checkout,branch,ref,head):
    # The project opener runs gh against this checkout. A single-branch
    # clone initially tracks only the base, even after pushing the task.
    git(checkout,"remote","set-branches","--add","origin",branch)
    git(checkout,"fetch","--no-tags","origin",ref+":refs/remotes/origin/"+branch)
    if git(checkout,"rev-parse","refs/remotes/origin/"+branch)!=head:
        raise Refused("task branch changed before PR creation")
    git(checkout,"branch","--set-upstream-to=origin/"+branch,branch)


def open_pull_request(binding,issue,handoff,opener,checkout,body_path,root,storage,fence,confirm_issue):
    body_path.write_text(handoff["body"])
    fence()
    confirm_issue(binding,issue,None)
    result = subprocess.run([*argv_for(opener),str(issue),handoff["title"],body_path],cwd=checkout,capture_output=True,
                            stdin=subprocess.DEVNULL,env=dict(os.environ,PROCESS_PROJECT_ROOT=str(root)),timeout=300)
    if result.returncode:
        log = save_bytes(storage,result.stdout+b"\n"+result.stderr)
        raise Refused(f"project PR opener needs readback (exit {result.returncode}, log {log})")


def publish_task(binding,state,issue,source,storage,qa_storage,fence,*,lookup=branch_pull,verify=task_evidence,
                 confirm_issue=confirm_issue_target,update=update_description):
    task,action,handoff,qa = verified_handoff(state,issue,source,storage,qa_storage)
    head,branch = handoff["head"],handoff["branch"]
    existing = lookup(binding,branch)
    landed = landed_publication(existing,head)
    if landed:
        return landed
    confirm_issue(binding,issue,existing)
    prior=task.get("publication") or {}
    correction=prior.get("handoff") and prior["handoff"]!=action["assessment"]
    if action.get("metadataEvidence"):
        return republish_metadata(binding,issue,dict(action=action,handoff=handoff,existing=existing,prior=prior,
                                                     storage=storage,correction=correction),
                                  fence,lookup=lookup,verify=verify,update=update)
    if correction:
        amended=corrected_description(existing,prior,handoff,issue,storage,qa["report"])
    ref = "refs/heads/"+branch
    with review_checkout(binding) as trusted,tempfile.TemporaryDirectory() as tmp:
        if branch==trusted["branch"] or branch.startswith(trusted["project"].get("train",{}).get("branchPrefix","refs/")):
            raise Refused("task publication cannot update a protected branch")
        root = Path(trusted["root"])
        opener = registered_program(trusted, "openPr")
        remote = git(root,"remote","get-url","origin")
        checkout = Path(tmp)/"task"
        # A detached maintenance process could still write objects while this short-lived clone is removed.
        git(root,"clone","--config","maintenance.auto=false","--no-local","--no-checkout",
            "--single-branch","--branch",binding["branch"],"--",remote,checkout)
        git(checkout,"config","core.hooksPath","/dev/null")
        git(checkout,"-c","fetch.fsckObjects=true","fetch","--no-tags","--",source["repository"],head)
        git(checkout,"checkout","-qb",branch,head)
        push_task_branch(checkout,task,existing,correction,head,ref,fence)
        notes_warning = share_task_notes(checkout,source,storage,fence)
        if correction and existing["body"]!=amended:
            fence()
            observed=lookup(binding,branch)
            if observed!=dict(existing,head=head):
                raise Refused("PR changed before publishing the corrected description")
            with pr_write(existing["pr"]):
                update(binding,existing["pr"],amended)
        if not existing:
            track_task_branch(checkout,branch,ref,head)
            open_pull_request(binding,issue,handoff,opener,checkout,Path(tmp)/"pr.md",root,storage,fence,confirm_issue)
        current = lookup(binding,branch)
        if (not current or current["state"]!="open" or current["head"]!=head or qa["report"] not in current["body"] or
                (not existing and current["body"]!=handoff["body"]) or (correction and current["body"]!=amended)):
            raise Refused("published PR differs from its authorized head or body")
        verify(binding,issue,current["pr"],head)
        result = dict(pr=current["pr"],head=head,merged=False,handoff=action["assessment"])
        if notes_warning:
            result["notesWarning"]=notes_warning
        if correction and KEPT in amended and KEPT not in existing["body"]:
            result["descriptionWarning"]=("PR #%d description was edited where the corrected handoff changed it; "
                                          "the edited lines are kept below the handoff text"%current["pr"])
        return result


def returned_gate(state,key,task):
    """The Not Ready verdict on this finished Task's published head that passed every criterion and has not had
    its gates measured again. A verdict that failed a criterion has already moved the Task out of `complete`."""
    lead=state.get("actions",{}).get(state.get("issueTeams",{}).get(key)) or {}
    verdict=lead.get("reviewVerdict") or {}
    published=task.get("publication") or {}
    if (verdict.get("action") and verdict.get("status")!="Ready" and published.get("pr")
            and (verdict.get("pr"),verdict.get("head"))==(published["pr"],published.get("head"))
            and verdict["action"] not in (lead.get("criterionRejection"),lead.get("qaRecheck"),task.get("gateRechecked"))):
        return verdict["action"]
    return None


def risk_recheck(task,result,storage):
    """The changes that ask the conformance reviewer for a risk verdict grounded in the pull request's own files:
    an uncharged recheck of the published head, after which the completion check writes the block."""
    from .authority import canonical
    digest=save_bytes(storage,canonical(dict(gate="risk",pr=result["pr"],head=result["head"],named=result["named"])))
    return dict(stage="conformance",riskRecheck=dict(head=result["head"],digest=digest,named=result["named"]),
                rechecks=dict(task.get("rechecks",{}),conformance=digest))


def provenance_handoff(state,task,issue,result):
    from .dispatch import exhausted_stages
    digest=result["digest"]
    history=state["stages"].get(f"{issue}/qa",[])
    repeated=any(state["actions"][entry].get("gateEvidence")==digest for entry in history)
    closed=exhausted_stages(state,task,issue,("qa","completion"))
    if repeated or closed:
        return dict(stage="adjudicate-delivery-gate",gateDecision=dict(
            gate="provenance",head=result["head"],digest=digest,receipt=task["qaReceipt"],exhausted=closed,
            reason="stage limit" if closed else "unchanged provenance finding"))
    return dict(stage="qa",rechecks=dict(task.get("rechecks",{}),qa=digest,completion=digest))


class TaskPublication:
    def __init__(self,cfg,store,enabled,security=None,admission=None,check_start=None,metadata=None,lane="all",claims=None):
        self.cfg,self.store,self.enabled,self.lane = cfg,store,enabled,lane
        # The sweep that keeps the block of every open Task PR and train PR valid; the running broker supplies it.
        self.metadata = metadata
        self.security = security
        self.admission = admission
        # The cheap half of the admission (the file claims against the record as it is): checked again inside the writer hold.
        self.claims = claims
        self.check_start = check_start
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.future,self.next_at = None,0
        self._local,self.abandoned = threading.local(),{}
        self._retrigger_lock = threading.Lock()
        self.held,self.merges,self.drops,self.paced = {},{},{},{}
        self.main_seen = None
        self.reruns,self.stalled = set(),{}
        self.retriggered = []
        self.threads_at = {}
        self.reused = {}
        from .train_threads import DraftThreads
        self.draft_threads = DraftThreads()
        self.open_pulls,self.pull_open = {},pull_open
        self.coverage,self.covered = {},covered_by_principal
        from .ready_left_out import LeftOut
        self.left_out = LeftOut()
        # Whether the broker has a restart on a new release waiting: the pass ends after the step in hand, so that restart
        # leaves at once instead of after every remaining Task (the broker sets it).
        self.restarting = lambda:False

    def advance(self,*,publish=publish_task,materialize=source_for,complete=complete_task,start=start_task):
        if not self.enabled():
            return
        witness = Path(self.cfg["witness"])
        suffix = ".publication-lock" if self.lane in ("all","main") else f".publication-{self.lane}-lock"
        with witness.with_suffix(suffix).open("a+b") as lock:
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
            if complete is complete_task:
                # The completion check writes the block's assessed fields itself, from the recorded verdicts.
                from functools import partial
                from .metadata_assessment import assess_task
                complete = partial(complete_task,assess=partial(assess_task,self.cfg),config=self.cfg)
            funcs = dict(publish=publish,materialize=materialize,complete=complete,start=start)
            from .reviewer_launch import unreserved_review
            base = {}
            self.main_seen = None
            read_at=time.monotonic()
            STOP=object()
            def make_serve(state,read_at):
                def serve(key,task):
                    nonlocal state,read_at
                    if self.lane!="all" and lane_of(task)!=self.lane:
                        return None
                    if time.monotonic()-read_at>FRESH_AFTER:
                        # An earlier Task's step took long: this Task is taken from the journal as it is now, so the fence
                        # of its step compares against what the step read.
                        _,again=self.store.read()
                        read_at=time.monotonic()
                        if not again or (again.get("owner") or {}).get("machine")!=self.cfg["machine"]:
                            return STOP
                        state=again
                        task=state.get("tasks",{}).get(key)
                        if task is None:
                            return None
                    if self._finish_reopen(binding,state,key,task):
                        return None
                    starting = owed_start(task)
                    if not starting and self._refresh_base(binding,state,key,task,witness):
                        # The Task's base was brought up to the default branch: its other steps are taken from the record as it is now.
                        return None
                    dropped = not starting and self._train_dropped(state,key,task)
                    # A published Task whose recorded check failed a gate is routed whatever stage it was left in.
                    parked = not starting and not dropped and gate_findings.parked(state,task)
                    # A finished Task whose review said Not Ready with every criterion passed, or whose published risk
                    # rationale the sweep found ungrounded, has its gates and metadata measured once more.
                    returned = (not starting and not dropped and task["stage"]=="complete" and not task.get("active")
                                and (returned_gate(state,key,task) or (self.metadata and key in self.metadata.flagged)
                                     or unreserved_review(state,key,task)))
                    # The default branch moved past the base this finished head's security review was made on. The
                    # pull request's metadata no longer counts that review, so its completion is measured once more.
                    moved = (not starting and not dropped and key not in state.get("landedTasks",{})
                             and self._review_base_moved(binding,task,base))
                    # The review made again on the current base has settled and was never recorded on the Task: it is
                    # recorded now, so the hosted validator counts it.
                    repeat = (not starting and not dropped and not moved and key not in state.get("landedTasks",{})
                              and self._repeat_unrecorded(binding,state,key,task,base))
                    # The last train build left this finished Task out for a reason its completion check clears: it is
                    # measured again at once (ready_left_out), a bounded number of times.
                    owed = None if (starting or dropped or parked or key in state.get("landedTasks",{}) or returned or moved or repeat
                                    ) else self.left_out.pick(state,key,task)
                    returned = returned or moved or repeat or bool(owed)
                    if (not starting and not dropped and not parked and not returned and key not in state.get("landedTasks",{})
                            and review_threads.before_security(task) and review_threads.owed_registered(state,key,task)):
                        # Unresolved comments on the head whose security review is owed: answered first, by its developer.
                        self._review_comments(_Turn(binding=binding,state=state,key=key,task=task,issue=int(key),
                                                    witness=witness,funcs=funcs,fence=self._fence(state,key,task),
                                                    measured_tip=None))
                        return None
                    if (not starting and not dropped and not parked and not returned
                            and task["stage"] not in {"publish-task-pr","verify-task-completion"}
                            ) or key in state.get("landedTasks",{}):
                        if not starting and not dropped and key not in state.get("landedTasks",{}):
                            self._review_comments(_Turn(binding=binding,state=state,key=key,task=task,issue=int(key),
                                                        witness=witness,funcs=funcs,fence=self._fence(state,key,task),
                                                        measured_tip=None))
                        return None
                    if self.metadata:
                        self.metadata.flagged.discard(key)
                    turn = _Turn(binding=binding,state=state,key=key,task=task,issue=int(key),witness=witness,starting=starting,
                                 parked=parked,returned=returned,moved=moved,repeat=repeat,owed=owed,
                                 funcs=funcs,fence=self._fence(state,key,task),measured_tip=None)
                    if dropped:
                        # A train left this finished Task out for a conflict: once its head conflicts with the default
                        # branch it goes back to its developer with the merge prepared, like any other Task. While it
                        # still merges, the conflict is with another member of the train, and it goes back with that
                        # member's side of the files, as an adopted pull request does.
                        changes = self._base_moved(turn) or self._member_conflict(turn)
                        if changes:
                            self._record(turn,changes)
                        return None
                    try:
                        try:
                            changes = self._changes(turn)
                        except Exception as error:
                            from .dispatch import transient
                            if not transient(error) or isinstance(error,(Refused,RecordMoved,Conflict,PullBusy)) and not isinstance(error,Unreadable):
                                raise
                            # A read or a host answer that failed once is made again at once: the step is idempotent.
                            changes = self._changes(turn)
                        if changes is None:
                            return None
                        if task.get("publicationError"):
                            changes["publicationError"]=None
                        if task.get("processStep"):
                            changes["processStep"]=None
                        if self._review_owed(changes):
                            # The answer is recorded and the review it owes is reserved in this step; a refusal of the
                            # reservation is handled as any refusal of this step is, below.
                            self._record(turn,changes)
                            self._reserve_review(binding,key,witness,changes)
                            return None
                    except RecordMoved:
                        return None
                    except PullBusy as error:
                        # Another worker is writing the pull request: this step ends for the pass, with no second clone now.
                        self._say_held(key,task["stage"],error,witness,what="pull request busy")
                        return None
                    except Exception as error:
                        # Native project commands can supply their own refusal types. One task cannot starve its peers.
                        detail = save_bytes(witness.with_suffix(".pr-evidence"),str(error).encode())
                        changes = dict(publicationError=dict(stage=task["stage"],error=fault(error),detail=detail))
                        if starting:
                            # A start is tried again every pass. Its refusal is said, and one that stands is stopped.
                            since = refusal_since(task.get("publicationError"),changes["publicationError"])
                            changes["publicationError"]["since"] = since
                            said = self._say_held(key,task["stage"],error,witness,what="start refused")
                            if isinstance(error,CriteriaChanged) and self._replan_criteria(turn,error.criteria):
                                return None
                            from .admission import FilesHeld
                            # A start behind the files another Task edits waits for that Task, which the refusal names; it is tried every pass and ends when they are free.
                            if (int(time.time())-since>=START_BOUND and not isinstance(error,FilesHeld)
                                    and self._stop_start(turn,said)):
                                return None
                        if not starting:
                            said = self._say_held(key,task["stage"],error,witness)
                            if self._stop_spent(turn,error,said):
                                return None
                            if (isinstance(error,ReviewTargetChanged) and task["stage"]=="verify-task-completion"
                                    and retarget_task(self.store,turn.binding,key)):
                                return None
                            # A branch the moved default branch conflicts with goes back to its developer.
                            moved = self._base_moved(turn)
                            if moved:
                                changes = moved
                            else:
                                # The step is tried again every pass. The same refusal standing past its bound has
                                # no step left for the team: the Governor rules on it and the seat is free.
                                since = refusal_since(task.get("publicationError"),changes["publicationError"])
                                changes["publicationError"]["since"] = since
                                from .admission import LaunchHeld
                                if (not isinstance(error,LaunchHeld) and int(time.time())-since>=PUBLICATION_BOUND
                                        and self._stop_start(turn,said,stage=task["stage"])):
                                    return None
                    self._record(turn,changes)
                return serve
            serve = make_serve(state,read_at)
            if self.lane=="steps":
                self._serve_steps(make_serve,STOP,state)
                return
            order = list(state.get("tasks",{}).items())
            for key,task in order:
                if self.restarting() and lane_of(task)==self.lane:
                    # A restart on a new release waits for this pass: the steps are fenced by the journal and the Tasks not
                    # yet served are the first the next pass serves. Nothing after this Task is started.
                    return
                try:
                    stop = serve(key,task) is STOP
                    if stop:
                        return
                    from .read_faults import clear
                    clear(self,"Publication step",key)
                except Exception as error:
                    # One Task whose step fails (a read, a write of the journal, a host answer) is tried again next pass
                    # and the Tasks after it are served as usual.
                    self._task_fault(key,error)
            if self.lane=="starts":
                return
            self._host_refusal(binding,state)
            self._follow_up(binding,state)

    def _serve_steps(self,make_serve,STOP,state):
        """The process lane: each Task with a step has a worker of its own, which exists while that step runs and is gone when it
        ends, so one Task's slow publish or measurement never holds another's. What the single worker protected is held precisely instead:
        - the journal: every record is a change queued to the journal's one sequencer (change_queue), checked against the
          Task's own row when it is applied, so concurrent Tasks land in order and none is lost;
        - one Task's steps stay one at a time: a Task in hand is not served again until its step has ended;
        - a pull request's description: one writer at a time (pr_locks.pr_write), taken only around the write itself, never
          across a read, a clone or a measurement;
        - scratch clones: each step makes its own (review_checkout).
        The pass goes on while any step is in hand, serving the Tasks that come due, and ends when none is. A worker still
        at its step after STEP_HANG is given up and the Task gets one new worker; a Task with two given-up workers still
        running gets no third until one returns, so a hung Task costs one bound once and at most two blocked threads."""
        from .read_faults import clear
        from . import pr_locks
        inflight,begun,gave_up = {},{},set()
        stopped = False
        def spawn(key,task,serve):
            future = Future()
            def work():
                try:
                    pr_locks.waited(reset=True)
                    self._local.step = dict(began=time.time(),stage=task.get("stage"),used=False)
                    result = serve(key,task)
                    self._say_step(key,task,time.time()-self._local.step["began"])
                    future.set_result(result)
                except BaseException as error:
                    future.set_exception(error)
                finally:
                    self._local.step = None
            threading.Thread(target=work,name="step-%s"%key,daemon=True).start()
            return future
        while True:
            for key,future in list(inflight.items()):
                if not future.done():
                    continue
                del inflight[key]
                try:
                    if future.result() is STOP:
                        stopped = True
                    else:
                        clear(self,"Publication step",key)
                except Exception as error:
                    self._task_fault(key,error)
            for key in list(inflight):
                if time.monotonic()-begun[key]>STEP_HANG:
                    # Its worker is hung: the Task is given a new one, this one's answer (if it ever comes) is dropped.
                    self.abandoned.setdefault(key,[]).append(inflight.pop(key))
                    gave_up.add(key)   # its new worker is the next pass's: this pass waits one bound for it, not two
                    minutes = (time.monotonic()-begun[key])/60
                    begun[key] = -STEP_GAP
                    print(f"Task #{key} process step held {minutes:.0f} min by a worker that has not returned: "
                          f"{'a new worker takes the step' if self._free_to_replace(key) else 'it is not replaced again until one returns'}; "
                          "the other Tasks' workers are untouched",file=sys.stderr,flush=True)
            if stopped or self.restarting():
                if not inflight:
                    return
                time.sleep(STEP_SCAN)
                continue
            _,live = self.store.read()
            if not live or (live.get("owner") or {}).get("machine")!=self.cfg["machine"]:
                if not inflight:
                    return
                time.sleep(STEP_SCAN)
                continue
            now = time.monotonic()
            due = sorted(((key,task) for key,task in live.get("tasks",{}).items()
                          if lane_of(task)=="steps" and key not in inflight and key not in gave_up and self._free_to_replace(key)
                          and now-begun.get(key,-STEP_GAP)>=STEP_GAP),key=lambda row:(begun.get(row[0],-float("inf")),step_order(row)))
            running = len(inflight)+sum(1 for futures in self.abandoned.values() for future in futures if not future.done())
            for key,task in due[:max(STEP_THREADS-running,0)]:
                begun[key] = now
                inflight[key] = spawn(key,task,make_serve(live,time.monotonic()))
            if not inflight:
                return
            time.sleep(STEP_SCAN)

    def _free_to_replace(self,key):
        """Whether the Task may be given a worker: fewer than two of its given-up workers are still running."""
        alive = [future for future in self.abandoned.get(key,[]) if not future.done()]
        if alive:
            self.abandoned[key] = alive
        else:
            self.abandoned.pop(key,None)
        return len(alive)<2

    def _say_step(self,key,task,took):
        """One line for a process step that took STEP_NOTE seconds or more. The row of its time is written in the same change that
        records its result (_record), and a step that changed nothing writes nothing."""
        if took>=STEP_NOTE:
            from . import pr_locks
            print(f"Process step of Task #{key} at {task.get('stage')} took {took:.1f} s "
                  f"({pr_locks.waited():.0f} s waiting for the pull request's lock)",file=sys.stderr,flush=True)

    def _task_fault(self,key,error):
        """A step of one Task that raised: said once while its words stand, again every 30 minutes; a failed read
        counts nothing against the Task."""
        from .dispatch import transient
        if transient(error):
            from .read_faults import hold
            hold(self,"Publication step",error,issue=key)
            return
        text=fault(error)+" "+" ".join(str(error).split())[:300]
        said=self.held.get("step/"+key)
        if not said or said[0]!=text or time.monotonic()-said[1]>=1800:
            self.held["step/"+key]=(text,time.monotonic())
            print(f"Task #{key} publication step pending",text,file=sys.stderr,flush=True)

    def _reopen_marked(self,turn,slug,pr):
        """Close the pull request and open it again, a hosted write only the owning broker makes. The marker is in the
        journal before the pull request is closed, so a crash or a refusal between the two calls leaves a pass that opens it."""
        mark=dict(head=turn.task["publication"]["head"],at=int(time.time()))
        for _ in range(8):
            tip,live=turn.fence()
            live["tasks"][turn.key]["checksReopening"]=mark
            try:
                self.store.append(tip,live)
            except Conflict:
                continue
            turn.task["checksReopening"]=mark
            break
        else:
            raise Conflict("PR publication marker needs journal reconciliation")
        gate_findings.reopen_pull(slug,pr)

    def _host_refusal(self,binding,state):
        """GitHub that does not start hosted jobs: its one Alert, its probe, and the Tasks it stranded."""
        from . import host_refusal
        storage=Path(self.cfg["witness"]).with_suffix(".pr-evidence")
        def rerun(slug,run_id):
            gate_findings.rerun_failed(slug,run_id)
        def reopen(key,task):
            _,live=self.store.read()
            turn=_Turn(binding=binding,state=live,key=key,task=live["tasks"][key],issue=int(key),witness=Path(self.cfg["witness"]),
                       funcs={},fence=self._fence(live,key,live["tasks"][key]),measured_tip=None)
            self._reopen_marked(turn,binding["slug"],turn.task["publication"]["pr"])
        try:
            host_refusal.return_stranded(self.cfg,self.store,binding,storage)
            host_refusal.sweep(self.cfg,self.store,binding,rerun=rerun,reopen=reopen,
                               member=lambda live,task:self._on_train(live,task))
            from . import check_never_started
            check_never_started.sweep(self.cfg,self.store,binding,storage,reopen=reopen)
        except Exception as error:
            from .dispatch import transient
            from .read_faults import hold
            if transient(error):
                hold(self,"Host refusal",error)
            said=self.held.get("host-refusal")
            text=fault(error)+" "+" ".join(str(error).split())[:300]
            if not said or said[0]!=text or time.monotonic()-said[1]>=1800:
                self.held["host-refusal"]=(text,time.monotonic())
                print("Host refusal pending",text,file=sys.stderr,flush=True)

    def _on_train(self,state,task):
        """Whether a train's record includes this Task's published head. A record that cannot be read counts as yes."""
        published=task.get("publication") or {}
        from .review_repair import repair_record,train_records
        try:
            for suffix,job in train_records(state):
                observed=repair_record(Path(self.cfg["witness"]).with_suffix(suffix),job)
                if observed and any((row["pr"],row["head"])==(published.get("pr"),published.get("head"))
                                    for row in observed[1]["included"]):
                    return True
        except Exception:
            return True
        return False

    def _finish_reopen(self,binding,state,key,task):
        """A pull request the process closed to start its checks again is opened again, every pass, until it is open.
        True when this pass owns the Task's step (the pull request was closed, or the marker is now cleared)."""
        published=task.get("publication") or {}
        if not task.get("checksReopening") or not published.get("pr") or published.get("merged"):
            return False
        turn=_Turn(binding=binding,state=state,key=key,task=task,issue=int(key),witness=Path(self.cfg["witness"]),
                   funcs={},fence=self._fence(state,key,task),measured_tip=None)
        try:
            pull=query(["api",f"repos/{binding['slug']}/pulls/{published['pr']}"])
            if pull.get("state")=="closed" and not pull.get("merged_at") and not pull.get("merged"):
                turn.fence()
                gate_findings.open_pull(binding["slug"],published["pr"])
                print(f"Task #{key}: PR #{published['pr']} was closed to start its hosted checks again and is open again",
                      file=sys.stderr,flush=True)
            self._record(turn,dict(checksReopening=None))
        except RecordMoved:
            pass
        except Exception as error:
            text=fault(error)+" "+" ".join(str(error).split())[:300]
            said=self.held.get("reopen/"+key)
            if not said or said[0]!=text or time.monotonic()-said[1]>=1800:
                self.held["reopen/"+key]=(text,time.monotonic())
                print(f"Task #{key} PR #{published['pr']} still closed, opened again every pass",text,file=sys.stderr,flush=True)
        return True

    def _fence(self,state,key,task):
        # Whether the Task holds a seat is no part of what a publication or a start reads: a seat given up or a
        # wait noted while the step runs does not undo it.
        def work(record):
            return {name:value for name,value in (record or {}).items() if name not in SEAT}
        def check(live):
            check_epoch(live,state["epoch"])
            if (not self.enabled() or live["owner"]!=state["owner"] or key in live.get("landedTasks",{})
                    or key not in live.get("tasks",{})):
                raise Refused("PR publication lost its current task or owner")
            if work(live["tasks"].get(key))!=work(task):
                raise RecordMoved("PR publication's Task record moved while the step ran; the next pass takes it from the record as it is")
        def fence():
            tip,live = self.store.read()
            check(live)
            return tip,live
        # What the change queue asks again of the record as it then is, when it applies this step's change in order.
        fence.check = check
        return fence

    def _review_comments(self,turn,*,push=push_answer):
        """Give the review comments of a Task outside the completion check their owner: return it to development
        for comments on its published head, add them to a correction not yet started, publish a
        conformance-approved head that answers comments, and close what that head answered."""
        key,task,state=turn.key,turn.task,turn.state
        storage=turn.witness.with_suffix(".pr-evidence")
        published=task.get("publication") or {}
        if self._reuse_train_answers(turn,storage):
            return
        try:
            changes=(review_threads.route_registered(turn.binding,state,key,task,storage)
                     or review_threads.ride(state,key,task,storage,binding=turn.binding))
            if changes:
                if changes.get("stage"):
                    gate_findings.announce(key,changes,storage)
                elif changes.get("threadRider"):
                    print(f"Task #{key}: the review comments on PR #{published.get('pr')} are added to the correction "
                          "its developer has not started, so one turn answers both",file=sys.stderr,flush=True)
                return self._record(turn,changes)
            head=review_threads.unpublished_answer(state,turn.issue,task,storage)
            if head:
                changes=push(turn.binding,task,turn.funcs["materialize"](self.cfg,state,turn.issue),head,storage,turn.fence)
                print(f"Task #{key}: head {head[:12]} answers review comments and conformance approved it; it is now on "
                      f"PR #{published['pr']} ahead of the handoff",file=sys.stderr,flush=True)
                return self._record(turn,changes)
            pushed=published.get("pushed")
            if pushed and review_threads.answering_actions(state,turn.issue,task,storage):
                changes=review_threads.close_registered(turn.binding,state,turn.issue,task,storage,turn.fence,pushed)
                if changes:
                    closed=changes.pop("closedThreads")
                    self.threads_at.pop(published["pr"],None)
                    if not closed:
                        return self._record(turn,changes)
                    print(f"Task #{key}: {len(closed)} review comment{'' if len(closed)==1 else 's'} on PR "
                          f"#{published['pr']} closed by the answering head {pushed[:12]}",file=sys.stderr,flush=True)
                    return self._record(turn,changes)
        except RecordMoved:
            return
        except Exception as error:
            text=fault(error)+" "+" ".join(str(error).split())[:300]
            said=self.held.get("comments/"+key)
            if not said or said[0]!=text or time.monotonic()-said[1]>=1800:
                self.held["comments/"+key]=(text,time.monotonic())
                print(f"Task #{key} review comments pending",text,file=sys.stderr,flush=True)

    def _reuse_train_answers(self,turn,storage):
        """Answer a draft train's comment with the reason this Task already gave for the same comment on the same file, and
        resolve it (train_answers): no turn is spent on it. True when no comment is left to answer."""
        from . import train_answers
        key,task,state=turn.key,turn.task,turn.state
        published=task.get("publication") or {}
        if not published.get("pr"):
            return False
        rows=review_threads.recorded(state,published["pr"],published.get("head"))
        seen=tuple(sorted(row["thread"] for row in rows if row.get("train") and row.get("digest")))
        if not seen or self.reused.get(key)==seen:
            return False
        try:
            closed,left=train_answers.reuse(turn.binding,state,key,task,turn.witness.with_suffix(".pr-evidence"),turn.fence)
        except RecordMoved:
            return True
        except train_answers.FAILURES as error:
            text=fault(error)+" "+" ".join(str(error).split())[:300]
            if self.held.get("reuse/"+key,(None,))[0]!=text:
                self.held["reuse/"+key]=(text,time.monotonic())
                print(f"Task #{key} earlier answers to the draft train comments not applied: {text}",file=sys.stderr,flush=True)
            return False
        if not closed:
            self.reused[key]=seen
            return False
        self.draft_threads.at=None
        for row in rows:
            if row["thread"] in closed:
                print(f"Train comment on #{row['train']['pr']} for PR #{published['pr']}: Task #{key} answers it with the "
                      "reason it gave for the same comment on the same file, and it is resolved",file=sys.stderr,flush=True)
        return not left

    def _train_dropped(self,state,key,task):
        """Whether the newest train that tried this finished Task's published head left it out for a conflict."""
        published = task.get("publication") or {}
        if task["stage"]!="complete" or task.get("active") or not published.get("pr"):
            return False
        from .review_repair import published_conflicts,train_records
        # One reading for each train record: a finished build, or a promotion's rebuilt or final publication.
        builds = tuple((job.get("publication") or {}).get("record") or job.get("receipt") for _,job in train_records(state))
        seen = (published["pr"],published["head"],builds)
        if self.drops.get(key,(None,))[0]!=seen:
            try:
                found = bool(builds and published_conflicts(self.cfg,state,[dict(pr=published["pr"],head=published["head"])]))
            except (OSError,KeyError,TypeError,ValueError,RuntimeError):
                return False
            self.drops[key] = (seen,found)
        return self.drops[key][1]

    def _paced(self,kind,key,error=None,step=None):
        """One measurement that is made every pass, counted when it fails. With no error: True when it is due, None
        while a failure is being paced. With False: it worked, and an open defect ends. With an error: the failure
        is said once, tried less often as it repeats, and raised as a process defect when it lasts."""
        from .defects import Repeated
        name = kind+"/"+key
        if error is None:
            return True if time.monotonic()>=self.paced.get(name,(None,0))[1] else None
        counter = self.paced.get(name,(None,0))[0]
        if error is False:
            if counter:
                counter.passed()
                self.paced.pop(name)
            return True
        counter = counter or Repeated(self.cfg,kind+"-"+key,step)
        text = fault(error)+" "+" ".join(str(error).split())[:300]
        fresh,pace = counter.failed(text)
        self.paced[name] = (counter,time.monotonic()+pace)
        if fresh:
            print(step,"pending",text,file=sys.stderr,flush=True)
        return None

    def _member_conflict(self,turn):
        """The changes that send a Task a train dropped for a conflict with another member back to development."""
        from .base_merge import member_conflict
        from .review_repair import published_conflicts
        published = turn.task["publication"]
        if self._paced("drop",turn.key) is None:
            return None
        try:
            found = published_conflicts(self.cfg,turn.state,[dict(pr=published["pr"],head=published["head"])])
            rejection = found.get((published["pr"],published["head"]))
            changes = rejection and member_conflict(self.cfg,turn.state,turn.issue,turn.witness.with_suffix(".pr-evidence"),
                                                    rejection)
        except Exception as error:
            self._paced("drop",turn.key,error,f"Task #{turn.key} train conflict repair")
            return None
        self._paced("drop",turn.key,False)
        if changes:
            drop = rejection["drop"]
            print(f"Task #{turn.key} returns to development: the train left PR #{drop['pr']} out for a conflict with "
                  f"PR #{drop.get('against_pr')} in {', '.join(drop['files'])[:300]}",file=sys.stderr,flush=True)
        return changes

    def _refresh_base(self,binding,state,key,task,witness):
        """Bring the base of a Task that is owed a development turn up to the default branch's head (base_refresh): the
        process merges the default branch into the Task's head, or carries it to the developer when the merge
        conflicts, and holds the dispatch when the files its plan and criteria name are still missing. True when
        the journal was written."""
        from . import base_refresh
        if not base_refresh.due(task) or self._paced("refresh",key) is None:
            return False
        try:
            if self.main_seen is None:
                from .base_merge import default_head
                self.main_seen = default_head(binding)
            from .plans import read_plan
            def text_of(record):
                try:
                    return read_plan(witness.with_suffix(".plans"),record["approvedPlan"]).decode("utf-8","replace")
                except (OSError,ValueError,KeyError):
                    return ""
            def absent_of(tip,paths):
                return base_refresh.missing(tip["repository"],tip["revision"],paths) if paths else []
            now = int(time.time())
            changes = base_refresh.refresh_task(self.cfg,state,int(key),self.main_seen,now,branch=binding["branch"],
                                                text_of=text_of,absent_of=absent_of)
        except Exception as error:
            self._paced("refresh",key,error,f"Task #{key} base refresh")
            return False
        self._paced("refresh",key,False)
        if not changes:
            return False
        fence = self._fence(state,key,task)
        earlier = dict(task.get("baseMissing") or {})
        for _ in range(8):
            try:
                tip,live = fence()
            except Refused:
                return True
            except RecordMoved:
                return True
            refreshed = base_refresh.record(live,int(key),dict(changes),now)
            try:
                self.store.append(tip,live)
            except Conflict:
                continue
            found = live["tasks"][key]
            missing = found.get("baseMissing")
            if missing and (earlier.get("paths"),earlier.get("main"))!=(missing["paths"],missing["main"]):
                print(f"Task #{key} names paths not in {binding['branch']} {missing['main'][:12]}: "
                      +", ".join(missing["paths"])[:300]+" (the developer is told; nothing is held)",file=sys.stderr,flush=True)
            if refreshed:
                what = found.get("baseRefreshed") or found.get("baseConflict")
                print(f"Task #{key} base brought up to {binding['branch']} {what['base'][:12]}: "
                      +("merged by the process" if found.get("baseRefreshed") else "conflict in "+", ".join(what["files"])[:300]
                        +" left to its developer"),file=sys.stderr,flush=True)
            return True
        raise Conflict("base refresh needs journal reconciliation")

    def _base_moved(self,turn):
        """The changes that send a Task whose head conflicts with the default branch back to development, or None."""
        from .base_merge import default_head,prepare,route
        seen = {}
        def head_of(binding):
            seen["base"] = default_head(binding)
            return seen["base"]
        def make(cfg,source,head,base,branch,trailer):
            # A head already found to merge with this default-branch head is not measured again every pass.
            if self.merges.get(turn.key)==(head,base):
                return None
            made = prepare(cfg,source,head,base,branch,trailer)
            if not made:
                self.merges[turn.key] = (head,base)
            return made
        if self._paced("merge",turn.key) is None:
            return None
        try:
            changes = route(self.cfg,turn.binding,turn.state,turn.issue,turn.witness.with_suffix(".pr-evidence"),
                            head_of=head_of,make=make)
        except Exception as error:
            self._paced("merge",turn.key,error,f"Task #{turn.key} base merge")
            return None
        self._paced("merge",turn.key,False)
        if changes:
            print(f"Task #{turn.key} returns to development: {turn.binding['branch']} moved to "
                  f"{changes['baseMerge']['base'][:12]} and conflicts in {', '.join(changes['baseMerge']['files'])[:300]}",
                  file=sys.stderr,flush=True)
        return changes

    def _stop_spent(self,turn,error,said):
        """A security review the process itself runs for the completion check has no turn left: the Task parks for a
        Governor ruling at once, as a lead's refused dispatch of it would (refused_handoff.park_dispatch), and the
        ruling's turns reach the stage (owner_stop.resume). It is said once, and no pass tries the step again. True
        when the stop was written."""
        from .dispatch import BudgetExhausted
        from .refused_handoff import park_dispatch
        if not isinstance(error,BudgetExhausted) or (turn.task.get("completionCheck") or {}).get("next")!="review-task-security":
            return False
        for _ in range(8):
            try:
                tip,live = turn.fence()
            except Refused:
                return False
            lead = live["actions"].get(live.get("issueTeams",{}).get(turn.key)) or dict(issue=turn.issue)
            park_dispatch(live,lead,"security"," ".join(str(error).split())[:300],int(time.time()),spent=True)
            try:
                self.store.append(tip,live)
            except Conflict:
                continue
            print(f"Task #{turn.key} stopped for a Governor ruling: its security stage has no turn left ({said[:200]}); its seat is free",
                  file=sys.stderr,flush=True)
            return True
        return False

    def _stop_start(self,turn,said,stage=None):
        """Stop a Task whose start the project keeps refusing, or (`stage`) whose publication or completion check
        keeps being refused for the same reason: nobody on its team can lift that, so the Governor rules on it and
        its seat and files are free. True when the stop was written."""
        import hashlib
        from .authority import canonical
        from .stop_rulings import task_stop
        key,issue = turn.key,turn.issue
        reason = (f"the project's start of the approved plan has been refused for {START_BOUND//60} minutes ({said[:300]}); "
                  "no development turn can be given until it starts and no step is left to the team")
        if stage:
            reason = (f"{stage} has been refused for {PUBLICATION_BOUND//60} minutes for the same reason ({said[:300]}); "
                      "the process tries it itself and no step is left to the team")
        for _ in range(8):
            try:
                tip,live = turn.fence()
            except Refused:
                return False
            task = live["tasks"][key]
            now = int(time.time())
            receipt = hashlib.sha256(canonical([live["project"],issue,"refused-"+(stage or "start"),task.get("approvedPlan"),said[:300]])).hexdigest()
            # The stop records which step was refused: a re-examination then runs that step again (stop_rulings).
            own = dict(task_stop(live,issue,task,dict(stage=stage or "development",resume=stage or "development",receipt=receipt,reason=reason),now),
                       refused=stage or "start")
            task.update(stage="owner-decision",ownerDecision=own,active=None)
            if stage:
                # A ruling that returns the Task to this step gives it the whole bound again.
                task.pop("publicationError",None)
            lead = live["actions"].get(live.get("issueTeams",{}).get(key)) or {}
            if lead.get("status") in ("reserved","launched","acknowledged"):
                lead.update(status="settled",disposition="owner-decision",settledAt=now)
            try:
                self.store.append(tip,live)
            except Conflict:
                continue
            print(f"Task #{key} stopped for a Governor ruling: {reason}; its seat is free",file=sys.stderr,flush=True)
            return True
        return False

    def _replan_criteria(self,turn,found):
        """Send a Task whose start the project refused because its written criteria changed after its plan was approved
        back to its plan (criteria_replan): no team step or ruling can lift that refusal. True when it was written."""
        from .criteria_replan import apply
        key,issue = turn.key,turn.issue
        plans = turn.witness.with_suffix(".plans")
        for _ in range(8):
            try:
                tip,live = turn.fence()
                from .criteria_replan import rerecord
                if rerecord(live,issue,found):
                    try:
                        self.store.append(tip,live)
                    except Conflict:
                        continue
                    print(f"Task #{key} start refused at {turn.task['stage']}: the project reads its criteria in other spacing or "
                          "numbering than the Task recorded; they are recorded as the project reads them and the start is tried again",
                          file=sys.stderr,flush=True)
                    return True
                decision,said = apply(live,issue,found,int(time.time()),read_plan_text=lambda digest:read_plan(plans,digest).decode(),
                                      machine=self.cfg["machine"])
            except Exception:
                # Refused, or a plan archive or record that cannot be read: the start is stopped for the Governor
                # after its bound, and the other Tasks of this pass go on.
                return False
            try:
                self.store.append(tip,live)
            except Conflict:
                continue
            print(f"Task #{key} start refused at {turn.task['stage']}: its written criteria changed after plan approval; the "
                  f"approved plan is superseded and the Task is back at plan (decision {decision[:12]}). {said}",
                  file=sys.stderr,flush=True)
            return True
        return False

    def _say_held(self,key,stage,error,witness,what="publication held"):
        """Print why a Task's publication is held: once for each new reason, then every five minutes. Returns the
        reason in words."""
        text = " ".join(str(error).split())
        log = re.search(r"log ([0-9a-f]{64})",text)
        if log:
            try:
                lines = [line.strip() for line in read_plan(witness.with_suffix(".pr-evidence"),log[1]).decode("utf-8","replace").splitlines()
                         if line.strip()]
                text += ": "+lines[-1] if lines else ""
            except (OSError,Refused):
                pass
        said = self.held.get(key)
        now = time.monotonic()
        if not said or said[0]!=text or now-said[1]>=300:
            self.held[key] = (text,now)
            print(f"Task #{key} {what} at {stage}:",fault(error),text[:500],file=sys.stderr,flush=True)
        return text

    def _changes(self,turn):
        """The journal changes one task's next step produces, or None when it landed by itself."""
        if turn.starting:
            return self._start_changes(turn)
        if getattr(turn,"parked",False):
            return self._parked_changes(turn)
        if getattr(turn,"repeat",False):
            return self.security(turn.binding,turn.state,turn.issue,turn.witness.with_suffix(".pr-evidence"),turn.fence) or None
        if getattr(turn,"returned",False):
            changes = self._completion_changes(turn)
            verdict = returned_gate(turn.state,turn.key,turn.task)
            if verdict:
                changes["gateRechecked"] = verdict
            if getattr(turn,"moved",None):
                # Measured once for a base. A review owed on the new base is the Task's completion step again: its
                # team dispatches the security review and nothing returns to development.
                changes["completionBase"] = turn.moved
                if (changes.get("completionCheck") or {}).get("next")=="review-task-security" and "stage" not in changes:
                    changes["stage"] = "verify-task-completion"
                    print(f"Task #{turn.key}: the security review of PR #{turn.task['publication']['pr']} at "
                          f"{str(turn.task['publication']['head'])[:12]} was made on base "
                          f"{turn.task['securityReview']['base'][:12]} and the default branch is now {turn.moved[:12]}; "
                          "its completion waits for the security review on that base (the train's principal review does not cover it)",file=sys.stderr,flush=True)
            elif (changes.get("completionCheck") or {}).get("next")=="review-task-security" and "stage" not in changes:
                # Left out of the train build, returned by a verdict or flagged by the sweep, for a review it owes: its team
                # dispatches it from the completion step, and it is reserved in this step.
                changes["stage"] = "verify-task-completion"
            return changes
        if turn.task["stage"]=="verify-task-completion":
            return self._completion_changes(turn)
        return self._publish_changes(turn)

    def _repeat_unrecorded(self,binding,state,key,task,seen):
        """Whether a finished Task has an approved security review of its unchanged head on the default branch's
        current head that its record does not yet hold: the review that was repeated settled and was not recorded."""
        passed,published = task.get("securityReview") or {},task.get("publication") or {}
        if (task.get("stage")!="complete" or task.get("active") or not self.security or passed.get("verdict")!="pass"
                or not published.get("head") or passed.get("head")!=published["head"] or not passed.get("base")):
            return False
        if "head" not in seen:
            from .migration_completion import base_head
            try:
                seen["head"] = base_head(binding)
            except (Refused,OSError,ValueError,RuntimeError,subprocess.SubprocessError):
                seen["head"] = None
        live = seen["head"]
        if not live or live==passed["base"]:
            return False
        return any(row.get("head")==published["head"] and row.get("reviewBase")==live and row.get("status")=="settled"
                   and row.get("disposition")=="approved" and row.get("assessment")
                   for row in (state["actions"].get(name,{}) for name in state.get("stages",{}).get(f"{key}/security",[])))

    def _review_base_moved(self,binding,task,seen):
        """The default branch's head, when this finished Task's passed security review was made on an earlier one and
        its completion has not been measured on this one. The head is read once in a pass, and only when asked."""
        passed,published = task.get("securityReview") or {},task.get("publication") or {}
        if (task.get("stage")!="complete" or task.get("active") or not passed.get("base") or passed.get("verdict")!="pass"
                or not published.get("pr") or passed.get("head")!=published.get("head")):
            return None
        if "head" not in seen:
            from .migration_completion import base_head
            try:
                seen["head"] = base_head(binding)
            except (Refused,OSError,ValueError,RuntimeError,subprocess.SubprocessError):
                seen["head"] = None
        live = seen["head"]
        if not live or live in (passed["base"],task.get("completionBase")):
            return None
        # A pull request that has merged or closed has no review to make again: a finished Task stays in the journal
        # after its train lands. What the host said is kept, so it is asked once for a pull request and head.
        mark = (published["pr"],published["head"])
        if mark not in self.open_pulls:
            try:
                self.open_pulls[mark] = self.pull_open(binding,*mark)
            except (Refused,OSError,KeyError,TypeError,ValueError,RuntimeError,subprocess.SubprocessError):
                return None
        if not self.open_pulls[mark]:
            return None
        # A PR the train's principal review covers keeps its pass for the head whatever the base: nothing to measure.
        # One it does not cover owes the review on the new base. What cannot be read is not covered.
        if mark not in self.coverage:
            self.coverage[mark] = self.covered(binding,*mark)
        return None if self.coverage[mark] else live

    def _parked_changes(self,turn):
        """Route the failed gates of a Task left outside the completion check, from its recorded check."""
        check = turn.task["completionCheck"]
        if check.get("rerun"):
            try:
                if gate_findings.running(turn.binding,check["head"]):
                    return None
            except Refused:
                return None
        changes = self._gate_findings(turn,dict(check,next="resolve-task-gates"),stall=False)
        if changes is None and check.get("rerun"):
            # The check passed when it ran again and nothing else is a finding: the Task goes on from its stage.
            return dict(completionCheck=None)
        return changes or None

    def _start_changes(self,turn):
        issue,task,witness = turn.issue,turn.task,turn.witness
        if self.check_start:
            self.check_start(issue)
        else:
            check_iteration(turn.binding,issue)
        if str(issue) in turn.state.get("planLimitHandoffs",{}):
            # The process handed this plan to the owner as out of reviews, and a review approved it after all.
            from .plan_limit import withdraw_limit
            if withdraw_limit(self.cfg,self.store,turn.binding,issue,turn.fence):
                print(f"Task #{issue} plan hand-off withdrawn: its plan was approved, and its status is set back so "
                      "that the project can start it",file=sys.stderr,flush=True)
                return None
        if task.get("recheckClaims"):
            if self.admission is None:
                raise Refused("development resource check unavailable")
            return self._admit(turn)
        receipt = turn.funcs["start"](turn.binding,turn.state,issue,turn.funcs["materialize"](self.cfg,turn.state,issue),
                                      witness.with_suffix(".plans"),witness.with_suffix(".pr-evidence"),turn.fence)
        return dict(started=receipt)

    def _admit(self,turn):
        """A remeasured file claim is recorded only against the journal revision its claims were checked on. The reads of the
        measurement (GitHub, git, the project's launch rules, the source) take longer than the gap between journal writes, so
        they are made first, on no lock; the writers are held only to check the claims again on the head as it is and to write.
        A head that moved with the claims unchanged is no reason to measure again; without a claims check it is, up to ADMIT_TRIES."""
        hold = getattr(self.store,"hold",None) or nullcontext
        for _ in range(ADMIT_TRIES):
            tip,seen = turn.fence()
            measured = self.admission(seen,turn.issue)
            with hold():
                tip_now,now = turn.fence()
                if tip_now!=tip:
                    if not self.claims:
                        continue
                    self.claims(now,turn.issue)
                changes = dict(launchAdmission=measured,recheckClaims=False)
                for name in ("publicationError","processStep"):
                    if turn.task.get(name):
                        changes[name] = None
                turn.measured_tip = tip_now
                self._record(turn,changes)
            return None
        raise RecordMoved("the journal moved on every measurement of the Task's claims; the next pass measures them again")

    def _completion_changes(self,turn):
        binding,state,issue,task,witness = turn.binding,turn.state,turn.issue,turn.task,turn.witness
        result = turn.funcs["complete"](binding,state,issue,witness.with_suffix(".pr-evidence"),
                                        witness.with_suffix(".qa-evidence"),turn.fence)
        changes = dict(completionCheck=result)
        try:
            # The review comments a correction answered are closed once it is the published head.
            closed = gate_findings.resolve_threads(binding,state,issue,witness.with_suffix(".pr-evidence"),turn.fence)
            if closed:
                # The check above was measured before they were closed: the next pass measures the gates again.
                self.threads_at.pop((task.get("publication") or {}).get("pr"),None)
                return closed
        except (Refused,OSError,KeyError,TypeError,ValueError,subprocess.SubprocessError) as error:
            print(f"Task #{turn.key} review threads not resolved",fault(error),str(error)[:200],file=sys.stderr,flush=True)
        if result.get("next")=="resolve-task-gates" and "reviewed" in result.get("failed",[]):
            # Nobody owns a head its code reviewer has not reviewed: the process asks, asks once more, then says so.
            from .migration_completion import request_code_review
            changes["reviewAsked"] = review_threads.ask_review(
                task.get("reviewAsked"),result.get("head"),time.time(),lambda:request_code_review(binding,task["publication"]["pr"]),
                lambda text:print(text,file=sys.stderr,flush=True),f"Task #{turn.key}: PR #{task['publication']['pr']}")
        if result["next"]=="correct-provenance-report":
            changes.update(provenance_handoff(state,task,issue,result))
        if result["next"]=="correct-task-metadata":
            changes.update(self._metadata_changes(turn,result))
        if result["next"]=="recheck-task-risk":
            changes.update(risk_recheck(task,result,witness.with_suffix(".pr-evidence")))
            print(f"Task #{turn.key} returns to conformance for its risk verdict: the recorded rationale names "
                  f"{', '.join(result['named'])[:300]}, which PR #{result['pr']} does not change",file=sys.stderr,flush=True)
        if result.get("failed")==["security"]:
            changes.update(security_correction(state,issue,witness.with_suffix(".pr-evidence"),witness.with_suffix(".plans")))
        if result["next"]=="complete":
            changes["stage"]="complete"
        if result["next"]=="resolve-task-gates" and "mergeable" in result.get("failed",[]):
            # GitHub reports the published head as unmergeable: when it conflicts with the default branch, the Task
            # returns to its developer with the merge prepared.
            changes.update(self._base_moved(turn) or {})
        if result["next"] in gate_findings.OWNED and "stage" not in changes:
            # No failed gate is left to an idle lead: each has an owner (gate_findings.OWNERS).
            changes.update(self._gate_findings(turn,result) or {})
        return changes

    def _review_owed(self,changes):
        """Whether these changes record a measurement that owes the security review, which this step then reserves."""
        check = changes.get("completionCheck") or {}
        return bool(check.get("next")=="review-task-security" and changes.get("stage","verify-task-completion")=="verify-task-completion"
                    and self.security and not self.restarting())

    def _reserve_review(self,binding,key,witness,changes):
        """The review a measurement of the published head has just recorded as owed is reserved in this step. It was
        reserved only when a later pass measured the same answer again, which cost every Task one whole pass of the
        process lane between the answer and the turn. Every check of the first measurement stands: this reads the record
        as it now is and goes on only when it holds exactly the measurement just made."""
        check = changes.get("completionCheck") or {}
        if not self._review_owed(changes):
            return
        _,live = self.store.read()
        task = live.get("tasks",{}).get(key)
        if (not task or key in live.get("landedTasks",{}) or task.get("stage")!="verify-task-completion"
                or task.get("active") or task.get("completionCheck")!=check):
            return
        fence = self._fence(live,key,task)
        try:
            more = self.security(binding,live,int(key),witness.with_suffix(".pr-evidence"),fence)
        except BudgetExhausted as error:
            # The measurement is recorded: a stage with no turn left is parked in this step, not by the next pass's.
            said = self._say_held(key,task["stage"],error,witness)
            if self._stop_spent(_Turn(key=key,task=task,issue=int(key),fence=fence,measured_tip=None),error,said):
                return
            raise
        if more:
            self._record(_Turn(key=key,task=task,fence=fence,measured_tip=None),more)

    def _take_retrigger(self):
        """One hosted re-trigger, or a refusal when RETRIGGERS were made within the last RETRIGGER_WINDOW seconds."""
        with self._retrigger_lock:
            now = time.monotonic()
            self.retriggered = [at for at in self.retriggered if now-at<RETRIGGER_WINDOW]
            if len(self.retriggered)>=RETRIGGERS:
                raise Refused("hosted re-triggers are paced: the next one is taken within a few seconds")
            self.retriggered.append(now)

    def _gate_findings(self,turn,result,stall=True):
        """The changes that give a Task's failed delivery gates an owner: a re-run of a check that failed without a
        reason, a return to development with the finding, or the delivery-gate decision."""
        storage = turn.witness.with_suffix(".pr-evidence")
        def rerun(slug,run_id):
            self._take_retrigger()
            turn.fence()
            gate_findings.rerun_failed(slug,run_id)
        def reopen(slug,pr):
            self._take_retrigger()
            self._reopen_marked(turn,slug,pr)
        def ready(slug,pr):
            # A hosted write: only the broker that still owns the Task's publication makes it.
            turn.fence()
            return gate_findings.mark_ready(slug,pr)
        try:
            changes = gate_findings.route(turn.binding,turn.state,turn.issue,storage,result,rerun=rerun,reran=self.reruns,
                                          ready=ready,reopen=reopen,
                                          member=self._on_train(turn.state,turn.task))
            if changes is None and stall:
                self._seed_stall(turn.key,turn.task)
                changes = self._persist_stall(turn.key,turn.task,gate_findings.stalled(
                    turn.state,turn.issue,storage,result,self.stalled,time.monotonic()))
            elif changes and "stage" in changes and turn.task.get("stallSince"):
                changes = dict(changes,stallSince=None)
        except Exception as error:
            text = fault(error)+" "+" ".join(str(error).split())[:300]
            said = self.held.get("gates/"+turn.key)
            if not said or said[0]!=text or time.monotonic()-said[1]>=1800:
                self.held["gates/"+turn.key] = (text,time.monotonic())
                print(f"Task #{turn.key} failed gates pending",text,file=sys.stderr,flush=True)
            return False
        if changes:
            gate_findings.announce(turn.key,changes,storage)
        return changes

    def _seed_stall(self,key,task):
        """After a restart the broker's memory of when a Task's gates were first seen failed is read from the record."""
        rec=task.get("stallSince")
        if rec and key not in self.stalled:
            ago=max(0,time.time()-rec["at"])
            self.stalled[key]=(tuple(tuple(part) if isinstance(part,list) else part for part in rec["key"]),time.monotonic()-ago)

    def _persist_stall(self,key,task,changes):
        """Record in the journal, once, when a stall is first seen, and clear it when it ends; a pass in which nothing
        changed writes nothing. Wall-clock time, so a restart keeps it."""
        rec,entry=task.get("stallSince"),self.stalled.get(key)
        if changes:
            return dict(changes,stallSince=None) if rec else changes
        if entry is None:
            return dict(stallSince=None) if rec else None
        wanted=[list(part) if isinstance(part,tuple) else part for part in entry[0]]
        if rec and rec["key"]==wanted:
            return None
        return dict(stallSince=dict(key=wanted,at=int(time.time()-(time.monotonic()-entry[1]))))

    def _metadata_changes(self,turn,result):
        """Send the PR description back for correction, or to the delivery gate once corrections are exhausted."""
        state,issue,task,witness = turn.state,turn.issue,turn.task,turn.witness
        digest=result["digest"]
        history=state["stages"].get(f"{issue}/completion",[])
        limit=task.get("historyBaseline",{}).get("remaining",{}).get("completion",5)
        repeated=any(state["actions"][entry].get("metadataFinding")==result["finding"] for entry in history)
        actor=architect_identity(self.cfg["targets"]["completion"])
        details=json.loads(read_plan(witness.with_suffix(".pr-evidence"),digest))
        editable=editable_finding(details,actor)
        if not (len(history)>=limit or repeated or not editable):
            return dict(stage="completion",metadataCorrection=dict(result,actor=actor),
                        rechecks=dict(task.get("rechecks",{}),completion=digest))
        reason="stage limit" if len(history)>=limit else "unchanged metadata finding"
        if task.get("metadataRemeasured")==digest:
            reason="unchanged after remeasurement"
        elif len(history)<limit and not editable:
            reason="requires correction outside architect assessment fields"
        return dict(stage="adjudicate-delivery-gate",gateDecision=dict(
            gate="metadata",head=result["head"],digest=digest,receipt=task["prReceipt"],
            exhausted=["completion"] if len(history)>=limit else [],reason=reason))

    def _publish_changes(self,turn):
        witness = turn.witness
        if self._park_empty(turn):
            return None
        source = turn.funcs["materialize"](self.cfg,turn.state,turn.issue)
        receipt = turn.funcs["publish"](turn.binding,turn.state,turn.issue,source,witness.with_suffix(".pr-evidence"),
                                        witness.with_suffix(".qa-evidence"),turn.fence)
        if receipt["merged"]:
            turn.fence()
            import_landed_task(self.store,self.cfg["machine"],turn.binding,turn.issue,receipt["pr"],receipt["head"])
            return None
        if receipt.get("descriptionWarning"):
            print("Task #%d: %s"%(turn.issue,receipt["descriptionWarning"]),file=sys.stderr,flush=True)
        return dict(publication=receipt,stage="verify-task-completion")

    def _park_empty(self,turn):
        """A delivery that holds no commit has no pull request to open: the host refuses one. The Task is parked for
        its owner's verification in this pass, with its seat given up, and nothing is tried again. True when parked."""
        from .operational import empty_delivery,park_delivered
        head = empty_delivery(turn.state,turn.issue,turn.task)
        if not head:
            return False
        for _ in range(8):
            tip,live = turn.fence()
            if not park_delivered(live,turn.issue,int(time.time())):
                return False
            try:
                self.store.append(tip,live)
            except Conflict:
                continue
            print(f"Task #{turn.key} delivered no change: the head it handed off, {head[:12]}, is the commit its branch "
                  "started from, so there is no pull request to open. Nothing is published; its seat is given up and "
                  "its owner is asked to verify it",file=sys.stderr,flush=True)
            return True
        raise Conflict("PR publication readback needs journal reconciliation")

    def _step_row(self):
        """The row of the step in hand when it has taken STEP_NOTE seconds, once: it rides in the change that records the step's
        result, so a step that changed nothing writes nothing."""
        step = getattr(self._local,"step",None)
        if not step or step["used"]:
            return None
        now = time.time()
        if now-step["began"]<STEP_NOTE:
            return None
        from . import pr_locks
        step["used"] = True
        return dict(stage=step["stage"],begun=int(step["began"]),ended=int(now),waited=int(pr_locks.waited()))

    def _record(self,turn,changes):
        """Record the changes unless they are already recorded. A step that measured under the journal's writer hold (an admission:
        `measured_tip` is the head it measured) writes directly, on that head only: the hold is this thread's, and the sequencer's
        thread would wait out its whole bound for it. Every other change is queued to the journal's one sequencer
        (change_queue), which applies it, in order with every other worker's, to the Task's row as it then is and appends once for
        the batch. Ownership loss or a moved record drops them silently."""
        key,task = turn.key,turn.task
        if all(task.get(name)==value for name,value in changes.items()):
            return
        from .journal import holding
        if getattr(turn,"measured_tip",None) is not None or holding():
            # Whatever a thread records while it holds the writer lock goes straight to the journal, on the head it measured
            # when it measured one: the sequencer's thread would wait for that lock for the whole hold.
            return self._record_measured(turn,changes)
        from .change_queue import queue_for
        check = turn.fence.check
        row = self._step_row()
        def patch(live,k):
            live["tasks"][k].update(changes)
            if row:
                live["tasks"][k]["processLog"] = (list(live["tasks"][k].get("processLog") or [])+[row])[-LOG_KEPT:]
        future = queue_for(self.store).submit(key,lambda live,k:check(live),patch)
        try:
            future.result(timeout=RECORD_WAIT)
        except Refused:
            return
        except (Conflict,FutureTimeout):
            raise Conflict("PR publication readback needs journal reconciliation")

    def _record_measured(self,turn,changes):
        key = turn.key
        from .dispatch import transient
        for attempt in range(RECORD_TRIES):
            try:
                tip,live = turn.fence()
            except Refused:
                return
            except Exception as error:
                # A read of the journal that failed is made again at once; nothing was written.
                if not transient(error) or attempt==RECORD_TRIES-1:
                    raise
                continue
            if getattr(turn,"measured_tip",None) is not None and tip!=turn.measured_tip:
                return
            live["tasks"][key].update(changes)
            try:
                self.store.append(tip,live)
                return
            except Conflict:
                return   # the head moved: what was measured on the earlier one is measured again, not recorded
            except Exception as error:
                if not transient(error) or attempt==RECORD_TRIES-1:
                    raise
        raise Conflict("PR publication readback needs journal reconciliation")

    def _follow_up(self,binding,state):
        try:
            # Every pass reads the unresolved review comments of every open pull request the process owns.
            review_threads.observe(self.store,binding,self.store.read()[1],self.enabled,self.threads_at,
                                   extra=self.draft_threads)
        except Exception as error:
            print("Review comments not read:",fault(error),str(error)[:200],file=sys.stderr,flush=True)
        advance_migrations(self.cfg,self.store,binding,self.store.read()[1],self.enabled)
        from .owner_park import park_exhausted
        park_exhausted(self.cfg,self.store,binding,self.store.read()[1],self.enabled)
        from .carried_checks import record_delivered
        record_delivered(self.cfg,self.store,binding,self.store.read()[1],self.enabled)
        from .check_report import file_faults
        file_faults(self.cfg,self.store,self.store.read()[1],self.enabled)
        if self.metadata is not None:
            try:
                self.metadata.run(binding,self.store.read()[1])
            except Exception as error:  # A sweep that cannot run never holds publication back.
                print("PR metadata sweep:",fault(error),str(error)[:200],file=sys.stderr,flush=True)
        for parent,child in state.get("pendingTaskLinks",{}).items():
            link_task(self.cfg,self.store,binding,int(parent),child,self.enabled)
        for parent in state.get("pendingTaskCreates",{}):
            try:
                with requirement_lock(self.cfg,int(parent)):
                    complete_create(self.cfg,self.store,binding,int(parent),self.enabled)
            except Refused as error:
                from .task_create import say_changed
                say_changed(("create",parent),f"Requirement #{parent} Task creation: {error}")

    def poll(self):
        if time.monotonic()<self.next_at or (self.future and not self.future.done()):
            return
        if self.future:
            try:
                self.future.result()
            except Exception as error:
                print("Task publication pending",fault(error)," ".join(str(error).split())[:300],file=sys.stderr,flush=True)
        self.next_at = time.monotonic()+15
        self.future = self.pool.submit(self.advance)

    def close(self):
        # A pass in hand may be minutes into a step: closing never waits for it.
        self.pool.shutdown(wait=False,cancel_futures=True)
