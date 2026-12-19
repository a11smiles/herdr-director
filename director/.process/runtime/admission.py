"""Check project launch prerequisites before committing the first worker reservation."""
import os
import hashlib
import json
import re
from pathlib import Path, PurePosixPath
import subprocess
import time

from .config import project_binding
from .dispatch import Refused
from .tracker import started_gaps


class LaunchHeld(Refused):
    """A measured project condition prevents launch."""


class FilesHeld(LaunchHeld):
    """Another Task is editing files this launch would edit. The process sends the launch itself once they are free."""
    def __init__(self,reason,files):
        super().__init__(reason)
        self.files=sorted(files)


RELEASED=frozenset(("complete","done","owner-decision"))
# Stages the process carries on a head that is already delivered, or that wait on other Tasks: no turn of the Task's
# own work edits a file there, however long the stage lasts.
CARRIED=frozenset(("publish-task-pr","verify-task-completion","await-split-delivery","adjudicate-delivery-gate"))


def awaits_start(task):
    """Whether this Task waits on the project's start of its approved plan: no development turn can be given to it
    until that start is recorded."""
    return bool(task.get("stage")=="development" and not task.get("active")
                and (task.get("launchAdmission") or {}).get("requiresStart")
                and (task.get("started") or {}).get("plan")!=task.get("approvedPlan"))


def releases(task):
    """Whether this Task edits nothing now: it is complete, parked or held for its owner, waits for a team slot,
    waits on its own start, or is at a stage the process carries on its delivered head. Its file claims hold nobody back meanwhile; it claims them again when development next
    starts."""
    return (task.get("stage") in RELEASED or bool(task.get("slotWait")) or awaits_start(task)
            or (task.get("stage") in CARRIED and not task.get("active")))


def file_waits(state):
    """The dispatches that wait for files, longest wait first, each while the lead that asked is still seated."""
    rows=[]
    for key,wait in state.get("fileWaits",{}).items():
        lead=state.get("actions",{}).get(wait.get("lead")) or {}
        if state.get("issueTeams",{}).get(key)==wait.get("lead") and lead.get("status")!="settled":
            rows.append((wait.get("since",0),int(key),wait))
    return [(issue,wait) for _,issue,wait in sorted(rows,key=lambda row:row[:2])]


def gave_seat_for_files(state,key):
    """Whether this Task gave its seat up to wait for files and has not been seated since. Its recorded wait keeps
    its place in line for those files, and its time in the line for a seat."""
    record=state.get("tasks",{}).get(str(key)) or state.get("migrationInventory",{}).get(str(key)) or {}
    last=(record.get("seatYields") or [{}])[-1]
    return bool(record.get("slotWait")) and record.get("slotYielded")==record.get("slotWait") and last.get("kind")=="files"


def file_line(state):
    """Who is in line for files, longest wait first: the seated waits, and the waits of Tasks that gave their seat up
    for them. Without the second a Task would lose its place by freeing its seat, and whoever asked next would take
    the files the moment they were released."""
    seated={issue for issue,_ in file_waits(state)}
    rows=[(wait.get("since",0),int(key),wait) for key,wait in state.get("fileWaits",{}).items()
          if int(key) in seated or gave_seat_for_files(state,key)]
    return [(issue,wait) for _,issue,wait in sorted(rows,key=lambda row:row[:2])]


def held_by(state,issue,files):
    """The Task other than `issue` that edits some of these files now, or None: one that has not released its claim
    (releases), or one whose pull request a repair turn is out for."""
    files=set(files)
    for number,task in state.get("tasks",{}).items():
        if number==str(issue) or number in state.get("landedTasks",{}) or releases(task) or behind(state,number,issue):
            continue
        claim=task.get("launchAdmission")
        if files.intersection(claimed_files(task) if claim else task.get("declaredFiles",[])):
            return int(number)
    for action in state.get("actions",{}).values():
        if (action.get("repairPr") and action.get("status")!="settled" and action.get("issue")!=int(issue)
                and str(action.get("issue")) not in state.get("landedTasks",{}) and files.intersection(action.get("repairFiles") or [])):
            return action["issue"]
    return None


def can_take(state,number,wait,asking=None,now=None):
    """Whether this waiter's place in the line holds `asking` back in this pass: nobody else edits the files it waits
    for, and it is seated, or it waits for a seat it is given before `asking` would be. A place refuses nobody while
    its own wait cannot end: a waiter without a seat whose dispatch the process holds, or that stands behind `asking`
    for a seat (a later iteration, a shorter wait), loses its turn to the next Task that can use the files and has it
    back once it is seated."""
    task=state.get("tasks",{}).get(str(number)) or {}
    if task.get("stage") in RELEASED or held_by(state,number,wait.get("files",[])) is not None:
        return False
    if any(issue==int(number) for issue,_ in file_waits(state)):
        return True
    from .dispatch_wait import unseated
    if unseated(state,number):
        return False
    if asking is None:
        return True
    from .director import wait_order
    mine=state.get("tasks",{}).get(str(asking)) or {}
    now=time.time() if now is None else now
    return wait_order(task,task.get("slotWait") or 0,int(number))<=wait_order(mine,mine.get("slotWait") or now,int(asking))


def waiting_ahead(state,issue,files,now=None):
    """The Task that asked for some of these files earlier, still waits for them and could take them now, or None.
    Files go to whoever waited longest, so a launch that overlaps many Tasks is never passed again and again. The
    line orders only Tasks that do not hold the files: the further turns of the Task that edits them (a correction
    after a review) are never refused for a Task that waits behind it, and a waiter that cannot take the files in
    this pass keeps its place without holding back whoever can use them now."""
    task=state.get("tasks",{}).get(str(issue)) or {}
    held=set() if releases(task) else set(claimed_files(task))
    for number,wait in file_line(state):
        if number==int(issue):
            return None
        # What this Task edits itself is not waited for, unless its claim is the idle one that gives way (behind).
        wanted=set(files) if behind(state,issue,number) else set(files)-held
        if wanted.intersection(wait.get("files",[])) and can_take(state,number,wait,issue,now):
            return number
    return None


def files_free(state,issue,files,now=None):
    """Whether a dispatch of this Task for these files would be admitted now, as far as the journal tells: nobody
    else edits them and nobody who can take them stands before it in the line."""
    return held_by(state,issue,files) is None and waiting_ahead(state,issue,files,now) is None


def behind(state,holder,issue):
    """Whether this holder's claim cannot block `issue`: the holder edits nothing (no turn of its work is out) and
    itself waits in the file queue behind `issue`. Otherwise the older waiter would wait for the holder's claim and
    the holder for the older waiter's place, and neither wait could end."""
    order=[number for number,_ in file_waits(state)]
    if int(issue) not in order or int(holder) not in order or order.index(int(issue))>order.index(int(holder)):
        return False
    if state.get("stages",{}).get(f"{int(holder)}/development"):
        # It has developed on these files: what it wrote is under review, and its correction edits them again.
        return False
    return not any(row.get("issue")==int(holder) and row.get("status")!="settled"
                   and row.get("stage") not in ("issue-team","backlog-filing") for row in state.get("actions",{}).values())


def claim_conflict(state,issue):
    """Refuse development on files another Task took while this Task's claim was released."""
    mine=set(claimed_files(state["tasks"][str(issue)]))
    if not mine:
        return
    for number,task in state.get("tasks",{}).items():
        if number==str(issue) or number in state.get("landedTasks",{}) or releases(task) or behind(state,number,issue):
            continue
        if mine.intersection(claimed_files(task)):
            raise FilesHeld(f"write scope overlaps task #{number}",mine)
    for action in state.get("actions",{}).values():
        if (action.get("repairPr") and action["status"]!="settled" and action["issue"]!=issue
                and mine.intersection(action.get("repairFiles") or [])):
            raise FilesHeld(f"write scope overlaps repair for task #{action['issue']}",mine)
    ahead=waiting_ahead(state,issue,mine)
    if ahead:
        raise FilesHeld(f"write scope is next for task #{ahead}, which has waited for it longer",mine)


def resource_scope(record):
    if (not isinstance(record,dict) or set(record) != {"files","sql","heavy"}
            or any(type(record[name]) is not bool for name in ("sql","heavy"))
            or not isinstance(record["files"],list)):
        raise Refused("invalid signed launch resources")
    for name in record["files"]:
        if (not isinstance(name,str) or name in {"","."} or not name.isprintable()
                or PurePosixPath(name).is_absolute() or ".." in PurePosixPath(name).parts
                or str(PurePosixPath(name)) != name):
            raise Refused("launch files must be repository-relative paths")
    if len(set(record["files"])) != len(record["files"]):
        raise Refused("duplicate launch path")
    return dict(files=sorted(record["files"]),sql=record["sql"],heavy=record["heavy"])


def declared_files(body):
    paths=[]
    section=False
    for line in body.splitlines():
        if line.startswith("#"):
            section=line.lstrip("#").strip().casefold() in {"scope","write scope"}
        elif section:
            match=re.fullmatch(r"- `([^`]+)`",line.strip())
            if match:
                paths.append(match[1])
    return resource_scope(dict(files=sorted(set(paths)),sql=False,heavy=False))["files"]


def check_files(binding,state,issue,names):
    root=Path(binding["root"]).resolve(strict=True)
    def resolved(names):
        try:
            return {str((root/name).resolve().relative_to(root)) for name in names}
        except ValueError as error:
            raise Refused("launch file escapes the project checkout") from error
    files=resolved(names)
    wanted=files & set(binding.get("project",{}).get("hotFiles",[]))
    for action in state.get("actions", {}).values():
        if (action.get("repairPr") and action["status"] != "settled" and action["issue"] != issue
                and str(action["issue"]) not in state.get("landedTasks", {})):
            claimed = action.get("repairFiles")
            if claimed is None:
                claimed = resolved(action["trainRejection"]["drop"]["files"])
            if files.intersection(claimed):
                raise FilesHeld(f"write scope overlaps repair for task #{action['issue']}",files)
    for number, task in state.get("tasks", {}).items():
        prior = task.get("launchAdmission") or {}
        if str(issue)==number or number in state.get("landedTasks",{}) or releases(task) or behind(state,number,issue):
            # A Task that is complete, parked, held or waiting for a slot edits nothing: its claims hold nobody back.
            # Neither does one that waits in the file queue behind this Task with no turn out.
            continue
        if files.intersection(prior.get("hotFiles",[])):
            raise FilesHeld(f"hot-file claim held by task #{number}",files)
        prior_files=prior.get("writeFiles",[])
        active=state.get("actions",{}).get(task.get("active"),{})
        if ("writeFiles" not in prior and prior.get("policy")=="launch-rules" and active.get("stage")=="development"
                and active.get("status")!="settled"):
            prior_files=resolved(task["resources"]["files"])
        if files.intersection(prior_files):
            raise FilesHeld(f"write scope overlaps task #{number}",files)
        if not prior and files.intersection(resolved(task.get("declaredFiles",[]))):
            raise FilesHeld(f"write scope reserved by task #{number}",files)
    ahead=waiting_ahead(state,issue,files)
    if ahead:
        raise FilesHeld(f"write scope is next for task #{ahead}, which has waited for it longer",files)
    return sorted(files),sorted(wanted)


def project_admission(cfg, state, issue):
    binding = project_binding(cfg["worktree"])
    if binding["slug"] != state["project"]:
        raise Refused("launch checkout belongs to another project")
    config = binding["project"]
    resources = state["tasks"][str(issue)].get("resources")
    files,wanted=check_files(binding,state,issue,(resources or {}).get("files",[]))
    if "director" not in config:
        result=dict(hotFiles=[],policy="project-without-director-rules")
        if files:
            result["writeFiles"]=files
        return result
    if resources is None:
        raise LaunchHeld("scope registrar must supply the task's file, SQL and heavy-run requirements")
    root = Path(binding["root"])
    gaps=started_gaps(root,issue)
    if gaps:
        # The lead is told which check holds the launch, so it can route the correction.
        raise LaunchHeld("the task failed its readiness checks: "+"; ".join(gaps)[:600])
    script = Path(__file__).resolve().parents[1]/"scripts/launch-rules"
    args = [script,str(issue)]
    for flag in ("sql","heavy"):
        if resources[flag]:
            args.append("--"+flag)
    for name in resources["files"]:
        args.extend(["--file",name])
    from .task_start import parked_env
    observed = subprocess.run(args,cwd=root,env=dict(os.environ,PROCESS_PROJECT_ROOT=str(root),**parked_env(state)),
                              stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=300)
    if observed.returncode == 1:
        gates = [line.split(":",2)[1].strip() for line in observed.stderr.splitlines()
                 if line.startswith("launch-rules:") and line.count(":") >= 2]
        raise LaunchHeld("launch held by "+", ".join(gates) if gates else "launch resource unavailable")
    if observed.returncode or observed.stdout != "launch\n":
        raise LaunchHeld("launch resource measurement incomplete")
    return dict(hotFiles=wanted,writeFiles=files,policy="launch-rules")


def claimed_files(task):
    admission=task.get("launchAdmission") or {}
    return sorted(set(admission.get("writeFiles",[]))|set(admission.get("hotFiles",[])))


def release_claims(task, files, reason, evidence):
    """Apply an authenticated lifecycle change to this task's own grants."""
    names = resource_scope(dict(files=files,sql=False,heavy=False))["files"]
    if not names or reason not in {"merged","rescoped","abandoned","reassigned"}:
        raise Refused("invalid claim release")
    key = hashlib.sha256(json.dumps([names,reason,evidence]).encode()).hexdigest()
    if key in task.get("claimReleases",{}):
        return False
    admission = task.get("launchAdmission") or {}
    held = set(claimed_files(task))
    if task.get("active") or not set(names) <= held:
        raise Refused("release requires the idle holding task")
    admission["hotFiles"] = sorted(set(admission.get("hotFiles",[])).difference(names))
    if "writeFiles" in admission:
        admission["writeFiles"]=sorted(held.difference(names))
    task.setdefault("claimReleases",{})[key] = dict(files=names,reason=reason,evidence=evidence)
    task["recheckClaims"] = True
    return True
