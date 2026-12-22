"""Apply independent QA evidence and confirm the project's Complete writer at the published head."""
import json
import sys
import hashlib
import os
import runpy
from pathlib import Path
import subprocess
import tempfile

from .authority import canonical
from .dispatch import Refused
from .plans import read_plan,save_bytes
from .process_text import exempt_recorded,ruling_ids
from .pull_review import (ReviewChecksPending,ReviewTargetChanged,inspect_pull,metadata_comment,refresh_attribution,review_checkout,
                          hosted_checks_failed,pull_facts,review_metadata,review_packet,stale_domains,task_evidence)
from .tracker import query
from .train_source import git
from .task_security import prior_security_findings
from .security_threads import resolve_verified
from .launch_argv import argv_for


def task_status(binding,issue):
    tracker = binding["project"]["tracker"]
    board = runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/board.py"))
    from .tracker import project_spelling
    result = board["project_item"](lambda *args:project_spelling(binding,query(list(args))),tracker["owner"],str(tracker["number"]),
                                   binding["slug"],issue,tracker["statusField"])
    return (result or {}).get("status")


def tracker_gap(report,issue,board,publication):
    """The blocked report when the board status or the journaled pull request is missing."""
    if not board:
        return dict(report,reason="tracker status unavailable",owner="director",
                    verification=f"Read Task #{issue} from the registered project board.")
    if not publication.get("pr") or not publication.get("head"):
        return dict(report,reason="no journaled task pull request",owner="director",
                    verification=f"Verify the linked pull request and its head for Task #{issue}.")
    return None


def read_pull(binding,report,issue,pr,head,inspect):
    """The inspected pull request, else the blocked report when it moved or could not be read."""
    try:
        return inspect(binding,pr,head),None
    except ReviewTargetChanged:
        return None,dict(report,reason="published head changed",owner="director",
                         verification=f"Reconcile the current head of PR #{pr} with Task #{issue}.")
    except (OSError,ValueError,Refused,subprocess.SubprocessError):
        return None,dict(report,reason="pull request evidence unavailable",owner="director",
                         verification=f"Read PR #{pr} and its checks at {head}.")


def check_validation(report,pull,pr,head):
    """The failed, pending or unavailable verdict of the hosted checks; None when they passed."""
    rollup=pull["checkRollup"]
    report.update(checkRollup=rollup,pendingChecks=pull["pendingChecks"],unresolvedThreads=len(pull["unresolved"]))
    if hosted_checks_failed(pull):
        return dict(report,validation="failed")
    if rollup in {"PENDING","EXPECTED"} or pull["pendingChecks"]:
        return dict(report,validation="pending")
    if pull.get("verifiedBillingChecks"):
        report["verifiedBillingChecks"]=pull["verifiedBillingChecks"]
    elif rollup!="SUCCESS":
        return dict(report,reason="final-head checks unavailable",owner="director",
                    verification=f"Read the latest check results for PR #{pr} at {head}.")
    return None


def premise_gap(report,premises,head):
    """The blocked report for the first completion premise that lacks verified evidence at the head."""
    report["premises"]=premises
    for row in premises.values():
        if row["status"]!="verified" or row.get("head")!=head:
            return dict(report,owner=row["owner"],reason="completion premise lacks evidence at the published head",
                        verification=row["verification"])
    return None


def completion_evidence(binding,state,issue,*,inspect=inspect_pull,status=task_status,cfg=None):
    """Read live final-head evidence for the published task without changing its tracker status."""
    task=state.get("tasks",{}).get(str(issue),{})
    adopted=state.get("migrationInventory",{}).get(str(issue),{})
    publication=task.get("publication") or adopted
    try:
        board=status(binding,issue)
    except (OSError,ValueError,Refused,subprocess.SubprocessError):
        board=None
    report=dict(issue=issue,trackerStatus=board,validation="unknown",checksVerified=False)
    gap=tracker_gap(report,issue,board,publication)
    if gap:
        return gap
    pr,head=publication["pr"],publication["head"]
    report.update(pr=pr,head=head)
    pull,gap=read_pull(binding,report,issue,pr,head,inspect)
    if gap:
        return gap
    gap=check_validation(report,pull,pr,head)
    if gap:
        return gap
    checked=task.get("completionCheck") or adopted.get("completionCheck") or {}
    from .case_evidence import decision_cases
    premises=decision_cases(cfg,state,issue,"completion")
    if premises:
        gap=premise_gap(report,premises,head)
        if gap:
            return gap
    return dict(report,validation="passed",checksVerified=True,
                completionRecorded=checked.get("head")==head and checked.get("next")=="complete")


def write_qa(binding,issue,raw):
    command = Path(__file__).resolve().parents[1]/"scripts/criteria"
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp)/"qa.json"
        path.write_bytes(raw)
        result = subprocess.run([*argv_for(command),"apply-qa",str(issue),path,"--by","qa-analyst"],cwd=binding["root"],capture_output=True,
                                stdin=subprocess.DEVNULL,env=dict(os.environ,PROCESS_PROJECT_ROOT=binding["root"]),timeout=180)
        if result.returncode:
            raise Refused(f"QA ledger update needs readback (exit {result.returncode})")


class DeliveryCheckFailed(Refused):
    def __init__(self,gaps):
        self.gaps=gaps
        super().__init__("project delivery check refused this PR head")


def fetch_verified_head(root,pr,head):
    git(root,"fetch","--no-tags","origin",f"refs/pull/{pr}/head")
    if git(root,"rev-parse","FETCH_HEAD^{commit}")!=head:
        raise Refused("task head changed before running the status writer")


def run_status_writer(root,command,issue,status,head,fence,recorded=()):
    """Run the writer in a disposable worktree at the verified head, after the ownership fence."""
    # The writer is selected from the default branch. Its delivery check measures HEAD in its working directory.
    with tempfile.TemporaryDirectory() as scratch:
        worktree = Path(scratch)/"task"
        git(root,"worktree","add","--detach",worktree,head)
        try:
            fence()
            return subprocess.run([*argv_for(command),str(issue),status],cwd=worktree,capture_output=True,stdin=subprocess.DEVNULL,
                                  env=dict(os.environ,PROCESS_PROJECT_ROOT=str(root),
                                           PROCESS_DELIVERY_RECORDS="tolerate",
                                           PROCESS_RECORDED_IDS=",".join(sorted(recorded))),timeout=900)
        finally:
            git(root,"worktree","remove","--force",worktree)


def confirm_status_reply(reply,issue,status,pr=None):
    lines=reply.stderr.decode(errors="replace").splitlines()
    prefix=f"- PR #{pr}: "
    if (reply.returncode==2 and len(lines)>1 and
            lines[0]==f"Refused: #{issue} can't be {status} until delivery-check passes on its PR at the pushed head:"
            and all(line.startswith(prefix) for line in lines[1:])):
        raise DeliveryCheckFailed([line[len(prefix):] for line in lines[1:]])
    if reply.returncode or f"#{issue} Status: {status}" not in reply.stdout.decode().splitlines():
        said=" | ".join(lines[-6:])[:900] if isinstance(lines,list) else ""
        raise Refused(f"project Complete writer needs readback (exit {reply.returncode})"+(": "+said if said else ""))


def ready_given_on(state,issue,head):
    """The head of the last approved delivery review when it is not this head: a Ready on the board was given to that
    head, and the hourly review lists only Complete. None when a review approved this head, and None when no approved
    review is recorded at all (a legacy or owner-set Ready the process leaves alone)."""
    rows=[state["actions"][r] for r in state.get("stages",{}).get(f"{issue}/delivery-review",[]) if r in state["actions"]]
    approved=[row for row in rows if row.get("disposition")=="approved" and row.get("head")]
    if not approved or any(row["head"]==head for row in approved):
        return None
    return approved[-1]["head"]


def say_returned(pr,old,head):
    print(f"PR #{pr} returned to Complete: Ready was given on {(old or 'an earlier head')[:12]}, the head is now {head[:12]}",
          file=sys.stderr,flush=True)


def write_status(binding,issue,status,pr,head,fence,recorded=()):
    from .config import registered_program
    root = Path(binding["root"]).resolve(strict=True)
    command = registered_program(binding, "setStatus")
    fetch_verified_head(root,pr,head)
    confirm_status_reply(run_status_writer(root,command,issue,status,head,fence,recorded) if recorded else run_status_writer(root,command,issue,status,head,fence),issue,status,pr)


def failed_completion_gates(packet):
    pull = packet["pull"]
    provenance = packet["provenance"]
    provenance_passed = (provenance["exit"] == 0 if "exit" in provenance
                         else not provenance.get("required"))
    def satisfied(key):
        return not packet[key].get("required") or packet[key]["passed"]
    gates = dict(checks=not hosted_checks_failed(pull), criteria=not packet["task"]["criterionProblems"], threads=not pull["unresolved"],
                 mergeable=pull["mergeable"]=="MERGEABLE", reviewed=pull["reviewedHead"],
                 # A delivery review cannot say Ready on a draft (delivery_review.verify_assessment): it is measured here.
                 draft=not pull.get("draft"),
                 metadata=packet["metadata"]["current"] and packet["metadata"]["valid"],
                 qa=satisfied("qaGate"), trunk=satisfied("trunk"),
                 exemptions=not packet["exemptions"]["required"] or packet["exemptions"]["eligible"],
                 provenance=provenance_passed)
    return [name for name, passed in gates.items() if not passed]


def metadata_finding(issue,pr,head,body,measurement,sticky,storage):
    details=dict(issue=issue,pr=pr,head=head,body=body,validator=measurement["validationReport"],
                 evidence=measurement["evidence"],comment=sticky)
    finding=hashlib.sha256(canonical([head,measurement["validationReport"]])).hexdigest()
    return dict(next="correct-task-metadata",head=head,pr=pr,finding=finding,digest=save_bytes(storage,canonical(details)))


def signed_qa_report(state,issue,task,qa_storage,head):
    """The approved QA action, its raw report and the parsed report, when they belong to this Task's head and plan."""
    signed = state["actions"][task["qaReceipt"]]
    raw = read_plan(qa_storage,signed["assessment"])
    qa = json.loads(raw)
    if (signed["stage"]!="qa" or signed["disposition"]!="approved" or qa["head"]!=head or qa["issue"]!=issue
            or qa["plan"]!=task["approvedPlan"]):
        raise Refused("completion requires the QA report for this Task's published head and plan")
    return signed,raw,qa


def handoff_unchanged(pull,binding,qa):
    return qa["report"] in pull["body"] and pull["state"]=="OPEN" and pull["base"]==binding["branch"]


def qa_ledger_stale(task_source,qa,head):
    """The Task's QA ledger has criterion problems or lacks the signed evidence for the published head."""
    return bool(task_source["criterionProblems"]) or any(
        task_source["qaRecords"].get(str(r["number"]),{}).get("evidence")!=head+" "+signed_row["evidence"].strip()
        for r,signed_row in zip(task_source["criteria"],qa["criteria"]))


def complete_task(binding,state,issue,storage,qa_storage,fence,*,inspect=inspect_pull,evidence=task_evidence,
                  ledger=write_qa,measure=review_packet,metadata=review_metadata,refresh=refresh_attribution,
                  write=write_status,current_status=task_status,checkout=review_checkout,comment=metadata_comment,
                  assess=None,config=None,qa_record=False,changed=None):
    task = state["tasks"][str(issue)]
    pr,head = (task["publication"][k] for k in ("pr","head"))
    signed,raw,qa = signed_qa_report(state,issue,task,qa_storage,head)
    status = binding["project"]["tracker"]["completion"]["status"]
    starting = current_status(binding,issue)
    pull = inspect(binding,pr,head,include_body=True)
    self_checked = signed.get("verificationKind")=="architect-self-check"
    if self_checked and (pull.get("checkRollup") in (None,"PENDING") or pull["pendingChecks"]):
        return dict(next="await-task-checks",checks=pull["pendingChecks"],head=head,rollup=pull.get("checkRollup"))
    if not handoff_unchanged(pull,binding,qa):
        raise Refused("PR changed after the architect handoff")
    already_written = starting in binding["project"]["tracker"]["completion"]["finished"]
    old=ready_given_on(state,issue,head) if starting=="Ready" else None
    if old is not None:
        already_written=False
    if not already_written and old is None and starting not in binding["project"]["tracker"].get("openStatuses",[]):
        return dict(next="reconcile-task-status",head=head,status=starting)
    task_source = evidence(binding,issue,pr,head)
    if [r["text"] for r in task_source["criteria"]]!=[r["criterion"] for r in qa["criteria"]]:
        return dict(next="reconcile-task-criteria",head=head)
    parent=task_source.get("parent")
    if parent and f"Refs #{parent}" not in (line.strip() for line in pull["body"].splitlines()):
        from .task_publication import update_description
        amended=pull["body"].rstrip("\n")+f"\n\nRefs #{parent}\n"
        fence()
        if inspect(binding,pr,head,include_body=True)!=pull:
            raise Refused("PR changed before adding the Task parent reference")
        update_description(binding,pr,amended)
        if inspect(binding,pr,head,include_body=True)["body"]!=amended:
            raise Refused("Task parent reference requires hosted readback")
        return dict(next="await-task-checks",pr=pr,head=head,checks=["pr-metadata"])
    if pull["pendingChecks"] and not qa_ledger_stale(task_source,qa,head):
        # Nothing to write while the hosted checks run: the answer needs no clone of the default branch, which every
        # pass of every waiting Task would otherwise make (a minute each, in front of the Tasks behind it).
        return dict(next="await-task-checks",checks=pull["pendingChecks"],head=head)
    with checkout(binding) as trusted:
        if qa_ledger_stale(task_source,qa,head):
            fence()
            ledger(trusted,issue,raw)
        if pull["pendingChecks"]:
            return dict(next="await-task-checks",checks=pull["pendingChecks"],head=head)
        initial = metadata(trusted,pr,head)
        if not initial.get("malformed") and (not initial["current"] or stale_domains(initial)):
            fence()
            refresh(trusted,pr,head,derived_domains=stale_domains(initial))
            pull=inspect(trusted,pr,head,include_body=True)
            if not handoff_unchanged(pull,binding,qa):
                raise Refused("PR changed during metadata refresh")
            initial = metadata(trusted,pr,head)
            if not initial["current"]:
                raise Refused("PR attribution differs after readback")
        if assess is not None and not initial.get("malformed"):
            # The process writes the assessed fields itself, from the matrix and the recorded review verdicts.
            written=assess(state,issue,trusted,pr,head,initial,pull["body"],fence)
            if isinstance(written,dict):
                # The recorded risk verdict is about files this pull request does not change: its reviewer is asked again.
                return dict(written,pr=pr,head=head)
            if written:
                return dict(next="await-task-checks",pr=pr,head=head,checks=["pr-metadata"])
        def correction():
            sticky=comment(trusted,pr)
            current=inspect(trusted,pr,head,include_body=True)
            if current["state"]!="OPEN" or current["base"]!=binding["branch"] or current["body"]!=pull["body"]:
                raise Refused("PR changed before preparing the metadata correction")
            return metadata_finding(issue,pr,head,pull["body"],initial,sticky,storage)
        if initial.get("malformed"):
            return correction()
        if pull.get("checkRollup")=="FAILURE" and initial.get("valid"):
            from .metadata_correction import recheck_corrected_metadata
            retry=recheck_corrected_metadata(trusted,pr,head,fence)
            if retry:
                return dict(next="await-task-checks",checks=["pr-metadata"],head=head,metadataRun=retry)
        review = initial["evidence"]["risk"]["intermediate"]
        recorded = task.get("securityReview") or {}
        # A recorded pass stands for the head it reviewed, whatever the default branch is now, when the train's principal
        # review covers the PR. Any other pass, and a recorded failure, counts on the base it was made on.
        from .review_coverage import from_evidence,hosted_counts
        on_base = bool(recorded.get("base")) and recorded["base"]==pull.get("baseOid")
        current_review = recorded.get("head")==head and (on_base or (recorded.get("verdict")=="pass" and from_evidence(initial["evidence"])
                                                                         and hosted_counts(binding)))
        if current_review and recorded.get("verdict")=="fail":
            return dict(next="resolve-task-gates",head=head,failed=["security"],review=recorded["review"])
        needs_review=review["verdict"]!="not required"
        followup=prior_security_findings(state,issue,storage,tolerant=True)
        if (needs_review and review["verdict"]!="passed") or ((needs_review or followup) and
                (not current_review or recorded.get("verdict")!="pass")):
            return dict(next="review-task-security",head=head,pr=pr)
        if (current_review and recorded.get("verdict")=="pass" and review["verdict"]=="passed"
                and initial["evidence"]["risk"].get("securityReview")=="completed"
                and "needs a completed security review" in initial.get("validationReport","")):
            fence()
            refresh(trusted,pr,head,derived_security=True)
            pull=inspect(trusted,pr,head,include_body=True)
            if pull["state"]!="OPEN" or pull["base"]!=binding["branch"] or qa["report"] not in pull["body"]:
                raise Refused("PR changed during security metadata refresh")
            initial=metadata(trusted,pr,head)
        if followup and pull["unresolved"]:
            action=state["actions"][recorded["action"]]
            packet=json.loads(read_plan(storage,action["evidence"]))
            report=json.loads(read_plan(storage,action["assessment"]))
            if packet.get("rechecks")!=followup:
                raise Refused("security recheck assignment differs from the corrected artifact history")
            resolve_verified(trusted,action,packet,report,pull["unresolved"],fence)
        if initial.get("valid") is False:
            return correction()
        if self_checked and pull.get("checkRollup") not in {"SUCCESS","FAILURE","ERROR"}:
            return dict(next="await-task-checks",checks=pull["pendingChecks"],head=head,rollup=pull.get("checkRollup"))
        try:
            packet = exempt_recorded(measure(trusted,issue,pr,head),state,issue,head,config)
        except ReviewChecksPending as pending:
            return dict(next="await-task-checks",checks=pending.names,head=head)
        pull = packet["pull"]
        failed = failed_completion_gates(packet)
        if self_checked and pull.get("checkRollup") not in {"SUCCESS","FAILURE"} and "checks" not in failed:
            failed.append("checks")
        if "provenance" in failed:
            claims=[row for row in packet["provenance"]["claims"] if row["verdict"]=="FAILED"]
            start=pull["body"].find(qa["report"])
            if claims and start>=0 and any(start<=row["start"]<row["end"]<=start+len(qa["report"]) for row in claims):
                finding=dict(issue=issue,pr=pr,head=head,gate="provenance",claims=claims,report=qa["report"])
                return dict(next="correct-provenance-report",head=head,reportOwner="qa",
                            digest=save_bytes(storage,canonical(finding)))
        if failed:
            return dict(next="resolve-task-gates",head=head,failed=failed,evidence=save_bytes(storage,canonical(packet)))
        from .qa_record import stale_rows
        # Raised before the head's first completion, or after a delivery review answered Not Ready on it, and once for a
        # head: a finished Task another caller measures again keeps its Complete, and a record QA answered stands.
        raise_now=(not already_written or qa_record) and task.get("qaRecordRaised")!=head
        stale=stale_rows(pull["body"]) if raise_now else []
        review=task.get("reviewFindings") or {}
        said=[]
        if raise_now and review.get("head")==head and not stale:
            # The review said Not Ready with every criterion passed and names no file of this diff: its findings are
            # about the record, whatever words they use, and QA gets them as they were written.
            from .qa_record import about_the_record
            from .gate_findings import changed_files
            if about_the_record(review.get("findings") or [],(changed or changed_files)(binding,pr)):
                said=list(review["findings"])
        if stale or said:
            if stale:
                instruction=(f"The description of PR #{pr} still marks these QA rows and gates BLOCKED for a publication "
                             f"or hosted run that has since happened: {', '.join(stale)}. Every hosted check of head "
                             f"{str(head)[:12]} has run and the delivery gates hold. Measure each of those rows and gates "
                             "again on the published head, and report its result as measured: PASS with its evidence, "
                             "or FAIL or BLOCKED with the reason it is not met now.")
            else:
                instruction=(f"The delivery review answered Not Ready on head {str(head)[:12]} of PR #{pr} with every criterion "
                             "passed, and its findings name no file of the pull request, so they are about the QA record in "
                             "the description. The findings, word for word:\n"+"\n".join("- "+text for text in said)
                             +"\nMeasure what each finding says on the published head and report each row or gate as measured.")
            from .qa_record import mentioned_rows
            named=stale or mentioned_rows(qa["report"],said)
            recorded=task.get("securityReview") or {}
            instruction+=(" Update only the rows and gates named; do not change any other row"+(f" (named: {', '.join(named)})" if named else "")
                          +". The facts the process measured on this head are in correction.json under measured: restate them, do not guess.")
            measured=dict(head=head,checks=dict(rollup=pull.get("checkRollup"),pending=list(pull["pendingChecks"])),
                          mergeable=pull["mergeable"],unresolvedThreads=len(pull["unresolved"]),
                          security=dict(verdict=recorded.get("verdict"),head=recorded.get("head")))
            finding=dict(gate="qa-record",issue=issue,pr=pr,head=head,rows=named,reviewerFindings=said,instruction=instruction,
                         measured=measured,report=qa["report"])
            return dict(next="refresh-qa-record",head=head,pr=pr,rows=stale,digest=save_bytes(storage,canonical(finding)))
        fence()
        if pull_facts(inspect(trusted,pr,head,include_body=True))!=pull_facts(pull) or current_status(trusted,issue)!=starting:
            raise Refused("task PR changed before its Complete write")
        if already_written:
            return dict(next="complete",pr=pr,head=head,status=starting)
        try:
            ids=ruling_ids(state,issue)
            write(trusted,issue,status,pr,head,fence,ids) if ids else write(trusted,issue,status,pr,head,fence)
        except DeliveryCheckFailed as refusal:
            return dict(next="resolve-task-gates",pr=pr,head=head,failed=["delivery-check"],problems=refusal.gaps)
        if old is not None:
            say_returned(pr,old,head)
    if current_status(binding,issue)!=status or inspect(binding,pr,head)["head"]!=head:
        raise Refused("Complete was not confirmed on the verified task head")
    return dict(next="complete",pr=pr,head=head,status=status)
