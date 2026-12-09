"""Read the live evidence for each unfinished assignment when the Director resumes."""
import subprocess

from .delivery import SHA
from .config import project_binding
from .dispatch import Refused
from .herdr import launch_info,worker_launch_parent
from .migration import linked_pull_inventory
from .task_completion import task_status
from .task_source import validate_source
from .train_source import git


def registered_readback(cfg,store,state,enabled):
    binding=project_binding(cfg["worktree"])
    evidence=observe_tasks(cfg,binding,state)
    from .case_evidence import decision_cases
    for number,task in state.get("tasks",{}).items():
        if number in state.get("landedTasks",{}) or task["stage"] in {"complete","done"}:
            continue
        measured=decision_cases(cfg,state,int(number),"resume")
        if measured:
            row=evidence.setdefault(number,{})
            row["premises"]=measured
            unknown=next((item for item in measured.values() if item["status"]=="unknown"),None)
            if unknown:
                row.update(next="verify-premise",status="unknown",owner=unknown["owner"],verification=unknown["verification"])
            else:
                row.setdefault("next","resume-verified-task")
    return evidence,observe_creations(cfg,store,binding,state,enabled)


def observe_creations(cfg,store,binding,state,enabled):
    from .task_create import complete_create,observed
    decisions={}
    for parent,intent in state.get("pendingTaskCreates",{}).items():
        try:
            def still_owned():
                _,current=store.read()
                return enabled() and current["epoch"]==state["epoch"] and current["owner"]==state["owner"]
            if still_owned():
                receipt=complete_create(cfg,store,binding,int(parent),still_owned)
                if receipt:
                    decisions[parent]=dict(next="creation-observed",issue=receipt["number"])
            else:
                decisions[parent]=dict(next="verify-creation",observed=observed(binding,int(parent),intent))
        except (OSError,ValueError,Refused,subprocess.SubprocessError):
            decisions[parent]=dict(next="verify-creation")
    return decisions


def observe_tasks(cfg,binding,state,*,only=None,status=None,pulls=None,worker=None):
    status=status or task_status
    pulls=pulls or linked_pull_inventory
    worker=worker or launch_info
    if binding["slug"]!=cfg["project"]:
        raise Refused("Director recovery belongs to a different project")
    evidence={}
    refs={}
    for number,task in state.get("tasks",{}).items():
        receipt=task.get("active")
        if not receipt or (only is not None and int(number)!=only):
            continue
        issue=int(number)
        action=state["actions"][receipt]
        row=evidence[number]=dict(receipt=receipt,next="verify-tracker")
        try:
            row["trackerStatus"]=status(binding,issue)
            if not row["trackerStatus"]:
                continue
            row["next"]="verify-pull-request"
            linked=pulls(binding,issue)
            row["issueState"]=linked["state"]
            row["pulls"]=[{field:pr[field] for field in ("pr","state","head")} for pr in linked["pulls"]]
            row["next"]="verify-branch"
            source=(task.get("launchAdmission") or {}).get("source") or task.get("source")
            ref=validate_source(source)["ref"] if source else "refs/heads/"+binding["branch"]
            row["ref"]=ref
            if ref not in refs:
                remote=git(binding["root"],"ls-remote","--refs","origin",ref).split("\t")
                refs[ref]=remote[0] if len(remote)==2 and remote[1]==ref and SHA.fullmatch(remote[0]) else None
            row["refHead"]=refs[ref]
            row["next"]="verify-worker"
            live=worker(receipt,worker_launch_parent(state,receipt),cfg["worktree"])
            row["worker"]=dict(address=live["address"],state=live["state"]) if live else None
            publication=task.get("publication") or {}
            if linked["state"]!="OPEN":
                row["next"]="reconcile-closed-task"
            elif action["stage"]=="development" and binding.get("project",{}).get("tracker",{}).get("openStatuses") and (
                    row["trackerStatus"] not in binding["project"]["tracker"]["openStatuses"]):
                row["next"]="reconcile-tracker-status"
            elif publication and not any(pr["pr"]==publication.get("pr") and pr["head"]==publication.get("head")
                                         and pr["state"]=="OPEN" for pr in row["pulls"]):
                row["next"]="reconcile-pull-request"
            elif not refs[ref] or (source and refs[ref]!=source["revision"] and ref.startswith("refs/pull/")):
                row["next"]="reconcile-branch"
            elif live and (live["state"]!="live" or action.get("terminal") not in (None,live["address"])):
                row["next"]="reconcile-worker"
            elif not live and action["status"]!="reserved":
                row["next"]="reconcile-worker"
            else:
                row["next"]="recover-dispatch" if action["status"]=="reserved" else "observe-worker"
        except (OSError,KeyError,ValueError,Refused,subprocess.SubprocessError):
            # A failed read keeps its specific verification assigned to this issue.
            continue
    checks={"tracker":"Read the assigned Task's current status from its registered tracker.",
            "pull-request":"Read the linked pull request's number, state and head.",
            "branch":"Read the recorded ref from the project's origin.",
            "worker":"Look up the worker's receipt under the owning Herdr terminal.",
            "closed-task":"Read the Task's closure and the disposition of its linked pull request.",
            "tracker-status":"Read the Task's status and the project's dispatchable statuses."}
    for row in evidence.values():
        if row["next"] not in {"recover-dispatch","observe-worker"}:
            subject=row["next"].split("-",1)[1]
            row.update(status="unknown",owner="director",verification=checks[subject])
    return evidence
