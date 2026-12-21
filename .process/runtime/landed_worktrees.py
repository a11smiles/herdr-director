"""Remove the worktree of a Task once it has landed.

Each started Task costs a worktree (about two gigabytes for glory) that nothing removed after the Task merged. The sweep
takes only a worktree that is directly under the project's worktree root (`<checkout>-worktrees`), named issue-<N>, whose
Task is recorded landed and has no work left in the journal, whose commit is what was merged (the head the merge record
names, or an ancestor of the merged tip) and whose tree has nothing uncommitted. Anything else is left and said once.
At most LIMIT worktrees are removed in a pass, each with one line."""
from pathlib import Path
import re
import subprocess
import sys

LIMIT=3
NAME=re.compile(r"issue-(\d+)")
SAID={}


def git(root,*args):
    return subprocess.run(["git","-C",str(root),*args],capture_output=True,text=True,timeout=120)


def worktree_root(checkout):
    path=Path(checkout)
    return path.parent/(path.name+"-worktrees")


def listed(checkout):
    """[(path, HEAD commit)] of the checkout's worktrees."""
    found,path,head=[],None,None
    for line in git(checkout,"worktree","list","--porcelain").stdout.splitlines()+[""]:
        if line.startswith("worktree "):
            path=line[9:]
        elif line.startswith("HEAD "):
            head=line[5:]
        elif not line and path:
            found.append((Path(path),head))
            path=head=None
    return found


def finished(state,key):
    """Whether the Task is landed and the journal holds no work for it."""
    task=(state.get("tasks") or {}).get(key)
    return (key in (state.get("landedTasks") or {}) and (task is None or task.get("stage") in {"complete","done"})
            and not (task or {}).get("active"))


def merged(checkout,head,record):
    """Whether this commit is what the Task landed: the merged head, or reachable from the merged tip."""
    if not isinstance(record,dict):
        return False
    if record.get("head")==head:
        return True
    tip=record.get("tip")
    return bool(tip) and git(checkout,"merge-base","--is-ancestor",head,tip).returncode==0


def say(key,text,out):
    if SAID.get(key)!=text:
        SAID[key]=text
        (out or (lambda line:print(line,file=sys.stderr,flush=True)))(text)


def sweep(checkout,state,*,limit=LIMIT,out=None):
    """Remove the worktrees of landed Tasks; returns the Tasks whose worktree was removed."""
    root=worktree_root(checkout)
    try:
        base=root.resolve(strict=True)
    except OSError:
        return []
    removed=[]
    for path,head in listed(checkout):
        found=NAME.fullmatch(path.name)
        if not found or len(removed)>=limit:
            continue
        key=found.group(1)
        if path.is_symlink() or path.parent.resolve()!=base or not finished(state,key):
            continue
        record=state["landedTasks"][key]
        if not merged(checkout,head,record):
            say((key,"merged"),f"Worktree of landed Task #{key} left in place: its commit {str(head)[:8]} is not what was merged",out)
            continue
        if git(path,"status","--porcelain").stdout.strip():
            say((key,"dirty"),f"Worktree of landed Task #{key} left in place: it has uncommitted work",out)
            continue
        done=git(checkout,"worktree","remove",str(path))
        if done.returncode:
            say((key,"refused"),f"Worktree of landed Task #{key} left in place: git refused ({' '.join(done.stderr.split())[:160]})",out)
            continue
        removed.append(int(key))
        (out or (lambda line:print(line,file=sys.stderr,flush=True)))(f"Removed the worktree of landed Task #{key}: {path}")
    return removed
