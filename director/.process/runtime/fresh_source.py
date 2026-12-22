"""A plan is drafted and reviewed on the default branch as it is now, not as it was when the Task was admitted.

A Task keeps the default-branch commit it was admitted on until its developer starts, and the developer's base is brought
up to date by the process (base_refresh). The architect that drafts the plan and the one that reviews it get the same
checkout, and a plan that depends on something merged since admission (a file, a prototype, a workflow) cannot be written
against a checkout that lacks it: each revision then names the missing file, and the Task spends its turns on a fault of
the process. A Task with no development yet, admitted on the default branch, is given the default branch's head for these
stages when that head contains the admitted commit; the process says so once."""
import subprocess
import sys

from .dispatch import Refused
from .task_source import materialize_source,validate_source
from .train_source import git

STAGES=("refinement","plan")
FAILURES=(Refused,OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError)
_said=set()


def current(cfg,state,issue,plain,stage,*,read=git,materialize=materialize_source,contains=None,out=None):
    """`plain` itself, or the default branch's present head when a drafting stage would otherwise start on an older commit
    of it that the head contains. Nothing here ever stops a dispatch."""
    task=state["tasks"][str(issue)]
    admitted=(task.get("launchAdmission") or {}).get("source") or {}
    ref=str(admitted.get("ref") or "")
    if (stage not in STAGES or task.get("artifact") or not ref.startswith("refs/heads/")
            or plain.get("revision")!=admitted.get("revision") or "remote" not in cfg or "worktree" not in cfg):
        return plain
    try:
        found=read(cfg["worktree"],"ls-remote","--refs","--exit-code",cfg["remote"],ref).split("\t")
        if len(found)!=2 or found[1]!=ref or found[0]==plain["revision"]:
            return plain
        newer=materialize(cfg,validate_source(dict(ref=ref,revision=found[0])))
        if not (contains or ancestor)(newer["repository"],plain["revision"],newer["revision"]):
            return plain
    except FAILURES as error:
        print(f"Task #{issue} {stage} starts on its admitted base: the default branch head could not be brought in: {error}",
              file=out or sys.stderr,flush=True)
        return plain
    if (issue,newer["revision"]) not in _said:
        _said.add((issue,newer["revision"]))
        print(f"Task #{issue} {stage} checkout brought up from {plain['revision'][:12]} to {ref.removeprefix('refs/heads/')} "
              f"{newer['revision'][:12]}",file=out or sys.stderr,flush=True)
    return newer


def ancestor(repository,older,newer):
    """Whether `older` is an ancestor of `newer` in `repository`; False when git cannot say."""
    return subprocess.run(["git","--no-replace-objects","-C",str(repository),"merge-base","--is-ancestor",older,newer],
                          stdin=subprocess.DEVNULL,capture_output=True,timeout=60).returncode==0
