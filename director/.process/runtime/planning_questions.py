"""Retain the next actor for each existing backlog Question across Director restarts."""
from .dispatch import Refused
from .journal import Conflict
from .task_links import owned_state


def record_routes(cfg,store,binding,enabled,subject,receipt,routes):
    stage=f"{subject}/requirement-review"
    for _ in range(8):
        tip,state=owned_state(cfg,store,binding,enabled)
        previous=state.get("planningQuestions",{}).get(str(subject))
        if not previous and not routes:
            return
        action=state["actions"].get(receipt,{})
        if (state.get("retirement") or state["stages"].get(stage,[])[-1:]!=[receipt] or
                action.get("status")!="settled" or action.get("disposition")!="approved" or not action.get("assessment")):
            raise Refused("Question routing needs the current signed coverage assessment")
        entry=dict(receipt=receipt,routes=routes)
        if previous==entry:
            return
        if previous and previous["receipt"]==receipt:
            raise Refused("a signed assessment cannot change its recorded Question route")
        if routes:
            state.setdefault("planningQuestions",{})[str(subject)]=entry
        else:
            del state["planningQuestions"][str(subject)]
        try:
            store.append(tip,state)
            return
        except Conflict:
            continue
    raise Conflict("Question ownership needs journal reconciliation")


def queued_routes(state):
    routes={}
    for subject,entry in state.get("planningQuestions",{}).items():
        if state["stages"].get(subject+"/requirement-review",[])[-1:]!=[entry["receipt"]]:
            continue
        for r in entry["routes"]:
            key=(r["issue"],r["role"],r["next"])
            row=routes.setdefault(key,dict(issue=r["issue"],role=r["role"],next=r["next"],subjects=[]))
            row["subjects"].append(int(subject))
            if r.get("owner"):
                row["owner"]=r["owner"]
    return [dict(routes[k],subjects=sorted(routes[k]["subjects"])) for k in sorted(routes)]
