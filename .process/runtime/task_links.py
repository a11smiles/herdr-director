"""Serialize verified Task attachments to each Requirement through its signed project journal."""
import fcntl
import hashlib
from contextlib import contextmanager
from pathlib import Path

from .authority import canonical
from .dispatch import Refused
from .journal import Conflict, turns
from .plans import save_bytes
from .requirement_size import requirement_size
from .tracker import query


@contextmanager
def requirement_lock(cfg, parent):
    path = Path(cfg["witness"]).with_suffix(f".requirement-{parent}.lock")
    with path.open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def owned_state(cfg, store, binding, enabled):
    tip, state = store.read()
    if (not enabled() or not state or state["project"] != binding["slug"] or
            (state.get("owner") or {}).get("machine") != cfg["machine"]):
        raise Refused("operation requires the project's enabled owning broker")
    return tip, state


def attach(binding,parent,child,read=query):
    path="repos/"+binding["slug"]+"/issues/"
    task=read(["api",path+str(child)])
    task_id=task.get("id")
    if (task.get("number")!=child or (task.get("type") or {}).get("name")!="Task"
            or type(task_id)!=int or task_id<1):
        raise Refused("Task link target changed before writing")
    read(["api","--method","POST",path+str(parent)+"/sub_issues","-F","sub_issue_id="+str(task_id),
          "-F","replace_parent=true"])


def require_parent_room(cfg,store,state,size):
    """A Requirement at the tracker's native limit takes no further Task. The owner is not asked: the Task is not attached
    and the process files one backlog finding for the architect, who places the work under another Requirement by the
    standing placement rules (the backlog when nothing has room). The attempt is refused with that reason until then."""
    decision=size.get("placementDecision")
    if not decision:
        return
    parent=decision["parent"]
    reason=f"Requirement #{parent} already has {decision['children']} native children (limit {decision['limit']})"
    observation=dict(title=f"Requirement #{parent} is at the tracker's limit of native children"[:200],
                     observed=f"{reason}. Work meant for it cannot be attached there.",
                     outcome=f"Place the work meant for Requirement #{parent} under another Requirement by the standing placement rules.")
    digest=save_bytes(Path(cfg["witness"]).with_suffix(".incidental-evidence"),canonical(observation))
    identity=hashlib.sha256(canonical([parent,digest])).hexdigest()
    for _ in range(8):
        tip,live=store.read()
        findings=live.setdefault("incidentalFindings",{})
        if identity in findings:
            break
        findings[identity]=dict(issue=parent,source="parent-capacity/"+str(parent),status="awaiting-architect",digest=digest)
        try:
            store.append(tip,live)
            break
        except Conflict:
            continue
    raise Refused(f"{reason}. The work is placed under another Requirement by the architect's backlog filing; nobody is asked.")


def pending_changed(current,state,key,target):
    return current["epoch"]!=state["epoch"] or current.get("pendingTaskLinks",{}).get(key)!=target


def settle_pending(owned,store,binding,parent,child,state,target,exists,refused,measure,write):
    """Attach and clear the journaled pending link; None asks the caller to re-read and retry."""
    key=str(parent)
    if not exists and not refused:
        if pending_changed(owned()[1],state,key,target):
            return None
        write(binding,parent,target)
        if target not in measure(binding,parent,adding=target)["tasks"]:
            raise Refused("pending Task link requires hosted readback")
        exists=True
    tip,current=owned()
    if pending_changed(current,state,key,target):
        return None
    del current["pendingTaskLinks"][key]
    try:
        store.append(tip,current)
    except Conflict:
        return None
    if target!=child:
        return None
    if not exists:
        raise Refused(f"Requirement #{parent} no longer has room in its iteration for Task #{child}")
    return dict(requirement=parent,task=child,linked=True)


def link_task(cfg,store,binding,parent,child,enabled,*,measure=requirement_size,write=attach):
    if type(parent)!=int or type(child)!=int or min(parent,child)<1 or parent==child:
        raise Refused("link requires distinct positive Requirement and Task numbers")
    key=str(parent)
    def owned():
        return owned_state(cfg, store, binding, enabled)
    with requirement_lock(cfg,parent):
        for _ in turns(store, 12):
            tip,state=owned()
            if key in state.get("pendingTaskCreates",{}):
                raise Refused("reconcile the outstanding Task creation before attaching another Task")
            pending=state.setdefault("pendingTaskLinks",{})
            target=pending.get(key,child)
            size=measure(binding,parent,adding=target)
            exists=target in size["tasks"]
            if exists and key not in pending:
                return dict(requirement=parent,task=target,linked=True)
            if not exists:
                require_parent_room(cfg,store,state,size)
            refused=size["overLimit"] or bool(size["otherIteration"])
            if key not in pending:
                if refused:
                    raise Refused(f"Requirement #{parent} needs splitting or iteration alignment before linking Task #{target}")
                pending[key]=target
                try:
                    store.append(tip,state)
                except Conflict:
                    pass
                continue
            result=settle_pending(owned,store,binding,parent,child,state,target,exists,refused,measure,write)
            if result:
                return result
        raise Conflict("Task linking needs journal reconciliation")
