"""Serialize verified Task attachments to each Requirement through its signed project journal."""
import fcntl
import hashlib
from contextlib import contextmanager
from pathlib import Path

from .alerts import queue_question
from .authority import canonical
from .dispatch import Refused
from .journal import Conflict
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
    decision=size.get("placementDecision")
    if not decision:
        return
    parent=decision["parent"]
    reason=f"Requirement #{parent} already has {decision['children']} native children (limit {decision['limit']})"
    evidence=canonical(dict(placement=decision,iteration=size["iteration"])).decode()
    packet=dict(category="implementation",project=state["project"],issue=parent,action="parent-capacity",
                measurement=hashlib.sha256(evidence.encode()).hexdigest(),risk="high",evidence=evidence,
                criteria=[f"Preserve the required parent type and iteration for work intended for #{parent}."],
                options=["Make room under the intended Requirement","Identify a compatible split Requirement"])
    key=queue_question(cfg,store,state["epoch"],packet,dict(route="owner",reason=reason))
    raise Refused(f"{reason}. Placement requires the product owner's decision ({key}).")


def link_task(cfg,store,binding,parent,child,enabled,*,measure=requirement_size,write=attach):
    if type(parent)!=int or type(child)!=int or min(parent,child)<1 or parent==child:
        raise Refused("link requires distinct positive Requirement and Task numbers")
    key=str(parent)
    def owned():
        return owned_state(cfg, store, binding, enabled)
    with requirement_lock(cfg,parent):
        for _ in range(12):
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
            if not exists and not refused:
                _,current=owned()
                if current["epoch"]!=state["epoch"] or current.get("pendingTaskLinks",{}).get(key)!=target:
                    continue
                write(binding,parent,target)
                if target not in measure(binding,parent,adding=target)["tasks"]:
                    raise Refused("pending Task link requires hosted readback")
                exists=True
            tip,current=owned()
            if current["epoch"]!=state["epoch"] or current.get("pendingTaskLinks",{}).get(key)!=target:
                continue
            del current["pendingTaskLinks"][key]
            try:
                store.append(tip,current)
            except Conflict:
                continue
            if target==child:
                if not exists:
                    raise Refused(f"Requirement #{parent} no longer has room in its iteration for Task #{child}")
                return dict(requirement=parent,task=child,linked=True)
        raise Conflict("Task linking needs journal reconciliation")
