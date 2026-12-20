"""A Task whose change is the written criterion of another tracker issue: the process writes that criterion itself.

Some Tasks deliver a criterion for a Task that already has its issue (reword #123's criterion). The change is a
repository file whose front matter names the issue's backlog id, and the criterion under work is judged on the live
tracker issue read beside that file. A worker runs offline and writes no issue, and nothing syncs the tracker from the
repository after a merge, so the live issue would keep the old words and every review would reject the unchanged head.
The Task's approved change is the criterion text: before QA or the delivery review judges the head, the process
replaces the criterion lines of the named issue with those of the file at that head, through the registered issue
writer under its fence, and records it. Reviews that judged the head before that write read stale tracker text; they
are credited as lost to the process (owner_stop.credit_stale_mirror) and judge it again."""
import re
import subprocess
import sys
import time

from .dispatch import Refused
from .journal import Conflict

NAMED=re.compile(r"\bTask #([1-9][0-9]{0,6}) \(([A-Za-z0-9][A-Za-z0-9._-]*)\)")
FRONT=re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n",re.S)
IDENTITY=re.compile(r"^id:\s*([^\s#]+)\s*$",re.M)
EVERY=60
LAST={}


def target(task):
    """(issue number, backlog id, file) the Task's criteria name beside a file of its approved change, or None."""
    files=[name for name in (task.get("resources") or {}).get("files",[]) if str(name).endswith(".md")]
    for text in task.get("criteria") or []:
        if "issue" not in text:
            continue
        for number,identity in NAMED.findall(text):
            name=next((f for f in files if f.rsplit("/",1)[-1]==identity+".md"),None)
            if name:
                return int(number),identity,name
    return None


def owed(state,issue,task):
    """(issue number, id, file, head) when this Task's delivered head has not had its criterion written, else None."""
    named=target(task)
    if not named or not task.get("artifact") or str(issue) in state.get("landedTasks",{}):
        return None
    head=state["actions"][task["artifact"]].get("head")
    done=task.get("trackerMirror") or {}
    return None if not head or (done.get("head")==head and done.get("issue")==named[0]) else (*named,head)


def hold(state,issue,task,stage):
    """Why a review's dispatch waits for the process to write the criterion its head delivers, or None."""
    waiting=owed(state,issue,task) if stage in ("conformance","qa") else None
    return (f"issue #{waiting[0]} does not yet read as the criterion this Task delivers; the process writes it first"
            if waiting else None)


def source_criteria(text,identity):
    """The criterion texts of the file the head delivers, or Refused when it is not the issue's backlog file."""
    from .requirement_context import native
    parser=native("criteria.py")
    front=FRONT.match(text)
    named=IDENTITY.search(front.group(1)) if front else None
    if not named or named.group(1)!=identity:
        raise Refused(f"the delivered file does not carry the id {identity}")
    found=parser["criterion_lines"](text.splitlines())
    if not found or parser["malformed"](text):
        raise Refused(f"the delivered file has no well-formed criterion for {identity}")
    return [row[2] for row in found]


def mirrored(body,criteria):
    """The issue's body with the lines of its criteria replaced by `criteria`, numbered, or Refused when the process may
    not write them: no criteria section, a ticked box or QA evidence already recorded against them."""
    from .requirement_context import native
    parser=native("criteria.py")
    lines=body.splitlines(keepends=True)
    found=parser["criterion_lines"]([line.rstrip("\r\n") for line in lines])
    if not found or parser["malformed"](body):
        raise Refused("the issue has no well-formed criteria to replace")
    if parser["ledger"](body) or any(tick for _,_,_,tick in found):
        raise Refused("the issue's criteria already carry QA evidence")
    delimiter=parser["newline"](body)
    first=found[0][0]
    drop={index for index,_,_,_ in found}
    out=[]
    for index,line in enumerate(lines):
        if index==first:
            out+=[f"- [ ] {n}. {text}{delimiter}" for n,text in enumerate(criteria,1)]
        elif index not in drop:
            out.append(line)
    after="".join(out)
    if not after.endswith(delimiter) and body.endswith(delimiter):
        after+=delimiter
    if [row["text"] for row in parser["parse"](after)]!=list(criteria):
        raise Refused("the criterion text did not survive native parsing")
    return after


def show(binding,head,name,*,cfg=None,state=None,issue=None):
    """The file at the Task's delivered head, read from the verified source its reviewers' checkouts are built from
    (the process keeps a delivered head there before any pull request exists). A published head not held there is
    fetched from the remote."""
    from pathlib import Path
    from .train_source import git
    if cfg is not None:
        from .worker_receipts import source_for
        source=source_for(cfg,state,issue)
        if Path(source["repository"]).exists():
            return git(source["repository"],"show",f"{source['revision']}:{name}")
    git(binding["root"],"fetch","--no-tags","origin",head)
    return git(binding["root"],"show",f"{head}:{name}")


def mirror(cfg,store,binding,issue,enabled,*,read=None,write=None,fetch=None,head=None):
    """Write the criterion this Task's head delivers to the issue it names, once per head. Returns whether it wrote."""
    from .scope_reconciliation import edit_body
    from .task_links import owned_state,requirement_lock
    from .tracker import query
    read=read or query
    write=write or edit_body
    if head is None:
        from .base_merge import default_head as head
    for _ in range(8):
        tip,state=owned_state(cfg,store,binding,enabled)
        task=state.get("tasks",{}).get(str(issue)) or {}
        found=owed(state,issue,task)
        if not found:
            return False
        number,identity,name,delivered=found
        row=read(["api",f"repos/{binding['slug']}/issues/{number}"])
        if row.get("number")!=number or row.get("state")!="open":
            raise Refused(f"issue #{number} is not an open issue the process can write")
        before=row.get("body") or ""
        reader=fetch or (lambda b,h,n:show(b,h,n,cfg=cfg,state=state,issue=issue))
        after=mirrored(before,source_criteria(reader(binding,delivered,name),identity))
        def fence():
            _,live=owned_state(cfg,store,binding,enabled)
            if live["epoch"]!=state["epoch"] or live.get("retirement") or owed(live,issue,live["tasks"].get(str(issue),{}))!=found:
                raise Refused("the Task's head changed before its criterion was written")
            if (read(["api",f"repos/{binding['slug']}/issues/{number}"]).get("body") or "")!=before:
                raise Refused(f"issue #{number} changed before its criterion was written")
        changed=after!=before
        if changed:
            with requirement_lock(cfg,number):
                write(binding,number,after,head(binding),fence)
            if (read(["api",f"repos/{binding['slug']}/issues/{number}"]).get("body") or "")!=after:
                raise Refused(f"issue #{number} awaits exact readback of its criterion")
        tip,state=owned_state(cfg,store,binding,enabled)
        live=state["tasks"][str(issue)]
        if owed(state,issue,live)!=found:
            return changed
        live["trackerMirror"]=dict(issue=number,head=delivered,at=int(time.time()),changed=changed)
        try:
            store.append(tip,state)
            print(f"Task #{issue} delivers the criterion of issue #{number}: "
                  +("the process wrote it from the file at its head" if changed else "the issue already reads as the file at its head")
                  +f" ({name}), so its reviews judge the tracker text it delivers",file=sys.stderr,flush=True)
            return changed
        except Conflict:
            continue
    raise Conflict("tracker mirror needs journal reconciliation")


def sweep(channel,*,clock=time.time,binding=None,run=None):
    """Write every owed criterion of the project's Tasks, no oftener than EVERY seconds. Failures are said, not raised:
    the dispatch of a review stays held and the next pass tries again."""
    if not channel.enabled():
        return []
    _,state=channel.store.read()
    key=state.get("project") if state else None
    now=clock()
    if not state or now-LAST.get(key,0)<EVERY:
        return []
    owing=[int(k) for k,task in state.get("tasks",{}).items() if owed(state,int(k),task)]
    if not owing:
        return []
    LAST[key]=now
    from .config import project_binding
    binding=binding or project_binding(channel.cfg["worktree"])
    done=[]
    for issue in owing:
        try:
            (run or mirror)(channel.cfg,channel.store,binding,issue,channel.enabled)
            done.append(issue)
        except (Refused,OSError,ValueError,KeyError,RuntimeError,subprocess.SubprocessError) as error:
            print(f"Task #{issue} criterion write pending: {' '.join(str(error).split())[:300]}",file=sys.stderr,flush=True)
    return done
