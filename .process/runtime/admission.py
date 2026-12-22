"""Check project launch prerequisites before committing the first worker reservation."""
import os
import hashlib
import json
import logging
import re
from pathlib import Path, PurePosixPath
import subprocess
import time

from .config import project_binding
from .dispatch import Refused
from .tracker import started_gaps
from .launch_argv import argv_for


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


def overlap_holder(state,issue):
    """The Task whose work writes the same files as this Task's development, which therefore waits for it; None when
    nothing holds those files for it."""
    try:
        claim_conflict(state,issue)
    except FilesHeld as held:
        found=re.fullmatch(r"write scope overlaps task #(\d+)",str(held))
        return int(found.group(1)) if found else None
    except (KeyError,TypeError,ValueError):
        return None
    return None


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
        if number==str(issue) or number in state.get("landedTasks",{}) or not writes_now(state,number,task) or behind(state,number,issue):
            continue
        claim=task.get("launchAdmission")
        if files.intersection(claimed_files(task,state,number) if claim else task.get("declaredFiles",[])):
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
    held=set() if releases(task) else set(claimed_files(task,state,issue))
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


def turn_out(state,number):
    """Whether a worker of this Task is out, or a dispatch of its own is in flight: its work is being done now."""
    return any(row.get("issue")==int(number) and row.get("status")!="settled"
               and row.get("stage") not in ("issue-team","backlog-filing") for row in state.get("actions",{}).values())


def line_key(state,number):
    """Where a Task stands in the line for files, by the order every Task without a seat follows (director.wait_order):
    the earliest iteration, then the Task that others wait on (a blocker goes before its dependents), then what its owner or a ruling resumed, then the longest wait, then the lowest number.
    One total order, so two Tasks never both stand ahead of each other."""
    from .director import wait_order
    record=state.get("tasks",{}).get(str(number)) or state.get("migrationInventory",{}).get(str(number)) or {}
    wait=state.get("fileWaits",{}).get(str(number)) or {}
    key=wait_order(record,wait.get("since") or record.get("slotWait") or 0,int(number))
    # Inside its iteration the Task that other Tasks wait on stands first: the claim follows the dependency, not the clock.
    from .seat_chain import precedence
    return precedence(state,number)+key[1:]


def behind_by_order(state,holder,issue):
    """Whether this holder's claim cannot block `issue`: the holder edits nothing (no worker of its own is out, no
    dispatch of its own in flight), waits for files itself, and stands after `issue` in the line. A claim belongs to
    a turn in flight, or to the Task that is earlier in the line: otherwise two Tasks that overlap and both wait
    would each wait for the other's claim and neither wait could end. What the holder wrote earlier is no reason to
    keep the claim: its correction asks for the files again, in its place in the line."""
    line={number for number,_ in file_line(state)}
    if int(issue) not in line or int(holder) not in line or turn_out(state,holder):
        return False
    from .seat_chain import blocks
    if blocks(state,issue,holder):
        return True
    if blocks(state,holder,issue):
        return False
    return line_key(state,issue)<line_key(state,holder)


def blockers(state,issue,files):
    """The Tasks whose claims keep a dispatch of `issue` for these files waiting, by the rules of check_files."""
    files=set(files)
    found=set()
    for number,task in state.get("tasks",{}).items():
        if number==str(issue) or number in state.get("landedTasks",{}) or not writes_now(state,number,task) or behind_by_order(state,number,issue):
            continue
        claim=task.get("launchAdmission")
        if files.intersection(claimed_files(task,state,number) if claim else task.get("declaredFiles",[])):
            found.add(int(number))
    return found


def wait_cycles(state):
    """The Tasks that wait for files on each other in a ring, each by the claim of the next, as sorted number lists.
    The line's order already stops two waiters from standing ahead of each other; this is the check that nothing else
    (a claim that does not release, an order that did not reach a Task) leaves a ring standing."""
    waiting={number:wait.get("files",[]) for number,wait in file_line(state)}
    edges={number:blockers(state,number,files)&set(waiting) for number,files in waiting.items()}
    rings=[]
    for start in sorted(edges):
        path=[start]
        def walk(node):
            for nxt in sorted(edges[node]):
                if nxt==start:
                    rings.append(sorted(path))
                    return True
                if nxt not in path and nxt>start:
                    path.append(nxt)
                    if walk(nxt):
                        return True
                    path.pop()
            return False
        walk(start)
    return rings


def ring_yielders(state):
    """The Tasks that give their claim up to break a ring of waits: every member that has no turn out, except the one
    that stands first in the line, which goes first."""
    given=set()
    for ring in wait_cycles(state):
        first=min(ring,key=lambda number:line_key(state,number))
        given.update(number for number in ring if number!=first and not turn_out(state,number))
    return given


def behind(state,holder,issue):
    """Whether this holder's claim cannot block `issue` (behind_by_order), or the holder gives its claim up to break a
    ring of waits (ring_yielders)."""
    return behind_by_order(state,holder,issue) or (int(holder) in ring_yielders(state) and not turn_out(state,holder))


def claim_conflict(state,issue):
    """Refuse development on files another Task took while this Task's claim was released."""
    from .seat_chain import contested
    mine=contested(state,issue,claimed_files(state["tasks"][str(issue)],state,issue))
    if not mine:
        return
    for number,task in state.get("tasks",{}).items():
        if number==str(issue) or number in state.get("landedTasks",{}) or not writes_now(state,number,task) or behind(state,number,issue):
            continue
        if mine.intersection(claimed_files(task,state,number)):
            raise FilesHeld(f"write scope overlaps task #{number}",mine)
    for action in state.get("actions",{}).values():
        if (action.get("repairPr") and action["status"]!="settled" and action["issue"]!=issue
                and mine.intersection(action.get("repairFiles") or [])):
            raise FilesHeld(f"write scope overlaps repair for task #{action['issue']}",mine)
    from .seat_chain import claim_edges
    first=claim_edges(state,True).get(int(issue))
    if first:
        # The Task whose claim goes first (a blocker, the earlier claimant) has not delivered: its dependent never gets the files before it.
        raise FilesHeld(f"write scope overlaps task #{min(first)}",mine)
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
    from .seat_chain import contested
    files=resolved(names)
    wanted=files & set(binding.get("project",{}).get("hotFiles",[]))
    every,files=files,contested(state,issue,files)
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
        if str(issue)==number or number in state.get("landedTasks",{}) or not writes_now(state,number,task) or behind(state,number,issue):
            # A Task that writes nothing now (complete, parked, held, merged, awaiting its checks, review or train) holds nobody back.
            # Neither does one that waits in the file queue behind this Task with no turn out.
            continue
        if files.intersection(reconciled(task,"hotFiles",state,number)):
            raise FilesHeld(f"hot-file claim held by task #{number}",files)
        prior_files=reconciled(task,"writeFiles",state,number)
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
    return sorted(every),sorted(wanted)


def project_admission(cfg, state, issue):
    from .machine_health import held
    kernel=held()
    if kernel:
        raise LaunchHeld(kernel)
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
    held=unbegun_hold(binding,state,issue)
    if held:
        raise LaunchHeld("blocked by its ancestors: "+held[:500])
    script = Path(__file__).resolve().parents[1]/"scripts/launch-rules"
    args = [*argv_for(script),str(issue)]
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


def unbegun_hold(binding,state,issue):
    """Why a registered Task with no work of its own to keep may not launch: its Requirement or Feature is blocked, as the readiness
    test selection runs says (the sweep then takes it back to the backlog). '' for a Task with work to keep, which is never stopped by it."""
    from .backlog_structure import work_to_keep
    if work_to_keep(state,str(issue),state["tasks"][str(issue)]):
        return ""
    return ancestors_hold(binding,issue)


def ancestors_hold(binding,issue):
    """Why the Task's Requirement or Feature blocks it from starting (the ancestor half of the readiness test selection runs), or ''."""
    from .ancestor_blockers import current
    return current(binding).reason(issue)


_SAID=set()


WRITING_STAGES=("development","recover-development")


def writing(state,number,task):
    """Whether a turn that can write this Task's branch is out: an unsettled action of the Task in development or
    recovery of development, or a repair of its pull request. False when none is; None when it cannot be told (the turn
    named by the row is not in the journal). Without a journal or Task number only the row is
    read: a turn out keeps the claim, none out frees it (a repair then shows only where the caller excludes it)."""
    if state is None or number is None:
        return None if task.get("active") else False
    rows=state.get("actions",{})
    if task.get("active") and task["active"] not in rows:
        return None
    return any(str(row.get("issue"))==str(number) and row.get("status")!="settled"
               and (row.get("repairPr") or row.get("stage") in WRITING_STAGES) for row in rows.values())


def merged_release(task):
    """Whether this Task is delivered by what the journal holds: GitHub reported its pull request merged or its issue closed
    (backlog_structure.record_delivered), or its claims were released as merged (promotion.release_claims). Its work is on main
    whether or not the board has finished it."""
    publication=task.get("publication") if isinstance(task.get("publication"),dict) else {}
    return bool(publication.get("merged") or task.get("closedOnGithub")) or any(isinstance(row,dict) and row.get("reason")=="merged" for row in (task.get("claimReleases") or {}).values())


def writes_now(state,number,task):
    """The one reading of whether a Task holds files against another: it is WRITING them now (`writing`: a development or
    recovery turn, or a repair of its pull request, is out). An open pull request, a Task awaiting its checks, review or train,
    parked, held or complete, and one whose claims were released as merged, hold nothing; its next turn asks for the files
    again and is refused only while another Task writes them. When the journal cannot tell (`writing` is None) the old
    reading stands: it holds unless it releases (`releases`). Selection (backlog_structure.returned_holds), the seat order
    (seat_chain.can_hold) and every dispatch check (claim_conflict, check_files, held_by, blockers) ask this."""
    turn=writing(state,number,task)
    return turn is True or (turn is None and not releases(task) and not merged_release(task))


def left_scope(task,name):
    """Whether the row itself records that this file left the Task's scope: a narrowing removed it, or a recorded
    scope decision listed it and the current scope does not."""
    if name in ((task.get("resources") or {}).get("files") or []):
        return False
    if any(name in (item.get("removed") or []) for item in task.get("scopeNarrowings") or []):
        return True
    return any(name in ((decision.get("resources") or {}).get("files") or []) for decision in (task.get("scopeDecisions") or {}).values())


def stale_claims(task,held,writes):
    """The files among `held` this Task no longer claims, by one rule for the reading and for the trim at narrowing.
    A file outside the scope that the row records as having left it is stale unless a turn that can write the branch
    is out (`writes` True) or cannot be told (None). Any other file outside the scope is stale only when every scope
    entry has an equal claim (a symlinked path is claimed under its resolved name, which only the checkout can
    resolve) and no turn is out."""
    scope=(task.get("resources") or {}).get("files")
    if scope is None:
        return set()
    outside=set(held)-set(scope)
    stale={name for name in outside if left_scope(task,name)} if writes is False else set()
    admission=task.get("launchAdmission") or {}
    if not task.get("active") and not set(scope)-(set(admission.get("writeFiles") or [])|set(admission.get("hotFiles") or [])):
        stale|=outside
    return stale


_SAID=set()


def reconciled(task,name,state=None,number=None):
    """The files this Task claims under `name` (writeFiles or hotFiles): the recorded claim that its approved scope still
    lists. A file the row records as having left the scope holds nothing unless a turn that can write the branch is out
    (stale_claims); a claim it cannot show stale is kept: a row without a recorded scope; a scope entry with no equal
    claim; a turn out, which is said once. Nothing is written."""
    held=(task.get("launchAdmission") or {}).get(name) or []
    scope=(task.get("resources") or {}).get("files")
    outside=sorted(set(held)-set(scope or []))
    if scope is None or not outside:
        return list(held)
    stale=stale_claims(task,held,writing(state,number,task))
    kept=sorted(set(outside)-stale)
    if kept and task.get("active"):
        key=(str(task["active"]),name,tuple(kept))
        if key not in _SAID:
            _SAID.add(key)
            logging.getLogger(__name__).warning("task with a turn out claims %s outside its scope %s; kept: %s",name,sorted(scope),kept)
    return [item for item in held if item not in stale]


def claimed_files(task,state=None,number=None):
    return sorted(set(reconciled(task,"writeFiles",state,number))|set(reconciled(task,"hotFiles",state,number)))


def raw_claims(task):
    """Every file the row records as claimed, whatever its scope says: what a release of claims checks against."""
    admission=task.get("launchAdmission") or {}
    return sorted(set(admission.get("writeFiles",[]))|set(admission.get("hotFiles",[])))


def trim_claims(task):
    """Drop from this Task's claims every file its scope no longer lists. A Task whose scope was narrowed (or replaced
    by a successor plan) claims nothing it will not write, whatever its stage; a file still in scope keeps its claim,
    and a file the scope gained is claimed only by the check at development."""
    admission=task.get("launchAdmission")
    scope=(task.get("resources") or {}).get("files")
    if not admission or scope is None:
        return
    for name in ("writeFiles","hotFiles"):
        if name in admission:
            admission[name]=sorted(set(admission[name])-stale_claims(task,admission[name],False))


def release_claims(task, files, reason, evidence):
    """Apply an authenticated lifecycle change to this task's own grants."""
    names = resource_scope(dict(files=files,sql=False,heavy=False))["files"]
    if not names or reason not in {"merged","rescoped","abandoned","reassigned"}:
        raise Refused("invalid claim release")
    key = hashlib.sha256(json.dumps([names,reason,evidence]).encode()).hexdigest()
    if key in task.get("claimReleases",{}):
        return False
    admission = task.get("launchAdmission") or {}
    held = set(raw_claims(task))
    if task.get("active") or not set(names) <= held:
        raise Refused("release requires the idle holding task")
    admission["hotFiles"] = sorted(set(admission.get("hotFiles",[])).difference(names))
    if "writeFiles" in admission:
        admission["writeFiles"]=sorted(held.difference(names))
    task.setdefault("claimReleases",{})[key] = dict(files=names,reason=reason,evidence=evidence)
    task["recheckClaims"] = True
    return True
