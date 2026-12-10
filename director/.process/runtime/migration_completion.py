"""Finish a pre-cutover handoff using its original project gates without issuing new stage turns."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys

from .authority import canonical
from .dispatch import Refused, check_epoch
from .journal import Conflict
from .plans import read_plan, save_bytes
from .pull_review import inspect_pull, review_checkout, review_packet, task_evidence
from .task_completion import DeliveryCheckFailed, failed_completion_gates, task_status, write_status


def eligible(pull):
    gate, delivery = pull.get("planGate") or {}, pull.get("delivery") or {}
    return (gate.get("approved") and gate.get("scope") and gate.get("conforms")
            and delivery.get("criteria",0)>0 and delivery.get("missingQa")==[]
            and delivery.get("qaWithoutExactHead")==[] and delivery.get("criterionProblems")==[]
            and delivery.get("reviewedHead") and delivery.get("unresolved")==[] and delivery.get("pendingChecks")==[]
            and delivery.get("mergeable")=="MERGEABLE")


def complete_existing(binding, issue, pull, storage, fence, *, measure=review_packet, inspect=inspect_pull,
                      evidence=task_evidence, status=task_status, write=write_status, checkout=review_checkout):
    if not eligible(pull):
        raise Refused("existing handoff needs more verified original evidence")
    head, number = pull["head"], pull["pr"]
    tracker = binding["project"]["tracker"]
    completion = tracker["completion"]
    starting = status(binding,issue)
    if starting not in set(tracker["openStatuses"]) | set(completion["finished"]):
        raise Refused("existing task no longer has an eligible tracker status")
    packet = measure(binding,issue,number,head)
    proof=pull.get("signedQa") or {}
    if (proof.get("head")==head and proof.get("pr")==number and proof.get("issue")==issue
            and packet["metadata"].get("valid") and not packet["metadata"]["current"]):
        from .pull_review import refresh_attribution
        fence()
        refresh_attribution(binding,number,head)
        packet=measure(binding,issue,number,head)
    task, pr = packet["task"], packet["pull"]
    if (pr["state"]!="OPEN" or pr["head"]!=head or pr["pr"]!=number or pr["base"]!=binding["branch"]
            or task["issue"]!=issue or task["base"]!=pull["delivery"]["base"] or pr["pendingChecks"]
            or hashlib.sha256(canonical(task)).hexdigest()!=pull["delivery"]["qaSnapshot"]):
        raise Refused("existing delivery measurements belong to another revision")
    failed = failed_completion_gates(packet)
    # The old workflow's checked criteria and required independent QA matrix are the original handoff.
    # Never synthesize a signed worker receipt from a historical assertion.
    signed=(proof.get("issue")==issue and proof.get("pr")==number and proof.get("head")==head and
            proof.get("receipt") and proof.get("assessment") and proof.get("criteria")==[r["text"] for r in task["criteria"]])
    verified=packet["qaGate"].get("passed") if packet["qaGate"].get("required") else signed
    if (not verified or not task["criteria"]
            or len(task["criteria"])!=pull["delivery"]["criteria"]
            or any(not row["ticked"] or not (task["qaRecords"].get(str(row["number"])) or {}).get("evidence","").startswith(head+" ")
                   for row in task["criteria"])):
        failed.append("original-qa")
    if packet["metadata"]["evidence"]["risk"]["intermediate"]["verdict"] not in {"passed","not required"}:
        failed.append("security")
    if packet.get("ownerReviewDependencies"):
        failed.append("dependencies")
    receipt = save_bytes(storage,canonical(dict(planGate=pull["planGate"],signedQa=proof,packet=packet)))
    if failed:
        return dict(next="resolve-existing-pr-gates",pr=number,head=head,failed=failed,evidence=receipt)
    with checkout(binding) as trusted:
        fence()
        if (inspect(trusted,number,head,include_body=True)!=pr or evidence(trusted,issue,number,head)!=task
                or status(trusted,issue)!=starting):
            raise Refused("existing handoff changed before completion")
        if starting not in completion["finished"]:
            try:
                write(trusted,issue,completion["status"],number,head,fence)
            except DeliveryCheckFailed as refusal:
                return dict(next="resolve-existing-pr-gates",pr=number,head=head,failed=["delivery-check"],
                            problems=refusal.gaps,evidence=receipt)
            starting=completion["status"]
    if status(binding,issue)!=starting or inspect(binding,number,head)["head"]!=head:
        raise Refused("existing completion requires tracker and PR readback")
    return dict(next="complete",pr=number,head=head,status=starting,evidence=receipt)


def advance_migrations(cfg,store,binding,snapshot,enabled,*,complete=complete_existing):
    archive=Path(cfg["witness"]).with_suffix(".scope-evidence")
    for key,entry in snapshot.get("migrationInventory",{}).items():
        if not entry.get("verifyCompletion") or key in snapshot.get("tasks",{}) or key in snapshot.get("landedTasks",{}):
            continue
        if entry.get("completionSource")==entry["evidence"]:
            continue
        def fence():
            tip,state=store.read()
            check_epoch(state,snapshot["epoch"])
            if (not enabled() or state["owner"]!=snapshot["owner"] or state["project"]!=binding["slug"]
                    or state["migrationInventory"].get(key)!=entry or key in state.get("tasks",{}) or key in state.get("landedTasks",{})):
                raise Refused("existing Task verification lost its owner or observed handoff")
            return tip,state
        try:
            fence()
            saved=json.loads(read_plan(archive,entry["evidence"]))
            pull=next((p for p in saved["inventory"]["pulls"] if p["state"]=="OPEN"),None)
            if pull is None:
                continue
            if (saved["inventory"]["issue"],pull["pr"],pull["head"])!=(int(key),entry["pr"],entry["head"]):
                raise Refused("migration archive differs from registered task")
            from .issue_team import adopted_qa_recheck
            recheck=adopted_qa_recheck(snapshot,int(key),entry)
            for receipt in reversed(snapshot.get("stages",{}).get(f"{key}/qa",[])):
                qa=snapshot["actions"][receipt]
                if (qa.get("existingPr"),qa.get("inputHead"))!=(pull["pr"],pull["head"]):
                    continue
                if (qa.get("status")=="settled" and qa.get("disposition")=="approved" and qa.get("assessment")
                        and (not recheck or qa.get("recheckVerdict")==recheck)):
                    pull["signedQa"]=dict(issue=int(key),pr=pull["pr"],head=pull["head"],criteria=qa["criteria"],
                                          receipt=receipt,assessment=qa["assessment"])
                break
            outcome=complete(binding,int(key),pull,archive,fence)
        except (OSError,KeyError,TypeError,ValueError,RuntimeError,subprocess.SubprocessError) as error:
            # Recovery must retry an interrupted status write even if the issue and PR timestamps did not change.
            print(f"Existing Task #{key} verification pending: {type(error).__name__}",file=sys.stderr,flush=True)
            continue
        for _ in range(8):
            try:
                tip,state=fence()
                state["migrationInventory"][key].update(completionCheck=outcome,completionSource=entry["evidence"])
                store.append(tip,state)
                break
            except Conflict:
                continue
            except Refused:
                break
