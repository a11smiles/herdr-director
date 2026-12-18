"""Persist owner instructions with their original scope and ordered supersession history."""
import json
from pathlib import Path
import re

from .authority import canonical
from .dispatch import Refused,check_epoch
from .journal import Conflict
from .plans import save_bytes,read_plan


def direction_text(cfg,row):
    payload=json.loads(read_plan(Path(cfg["witness"]).with_suffix(".directions"),row["id"]))
    if (payload["project"]!=cfg["project"] or payload["scope"]!=row["scope"]
            or payload["supersedes"]!=row["supersedes"] or payload.get("effect")!=row.get("effect")
            or payload.get("topic")!=row.get("topic")):
        raise Refused("owner direction content does not match its journal entry")
    return dict(payload,id=row["id"],order=row["order"])


def applicable(state,issue,action):
    history=state.get("directions",{})
    retired={row["supersedes"] for row in history.values()}
    # An owner's answer to a Question the Task raised binds every action of that Task.
    scopes=["project",dict(issue=issue,action=action),dict(issue=issue,action="question-answer")]
    stage,_,receipt=action.partition("/") if isinstance(action,str) else ("","","")
    from .dispatch import STAGES
    if stage in STAGES and re.fullmatch("[a-f0-9]{64}",receipt):
        scopes.append(dict(issue=issue,action=stage))
    return sorted((row for key,row in history.items() if key not in retired and row["scope"] in scopes),
                  key=lambda row:row["order"])


def effective(cfg,state,issue,action):
    from .question_hold import with_question
    # An owner's answer is read with the Question it answers: "Option 1" alone tells an offline worker nothing.
    return [with_question(cfg,state,direction_text(cfg,row)) for row in applicable(state,issue,action)]


def dispatch_hold(state,issue,stage):
    return next((row for row in applicable(state,issue,stage) if row.get("effect")=="hold-dispatch"),None)


def require_released(state,issue,stage):
    from .admission import LaunchHeld
    conflict=next((item for item in state.get("instructionConflicts",{}).values()
                   if not item.get("resolution") and item["scope"] in ("project",dict(issue=issue,action=stage))),None)
    if conflict:
        raise LaunchHeld(f"Owner disposition required for {conflict['topic']}: {conflict['current']} and {conflict['proposed']}.")
    hold=dispatch_hold(state,issue,stage)
    if hold:
        raise LaunchHeld(f"Owner direction {hold['id']} holds this dispatch pending its sourced release.")


def direction_page(state,after):
    rows=state.get("directions",{})
    retired={row["supersedes"] for row in rows.values()}
    remaining=sorted((row for row in rows.values() if row["order"]>after and row["id"] not in retired),
                     key=lambda row:row["order"])
    return dict(instructions=remaining[:5],nextAfter=remaining[4]["order"] if len(remaining)>5 else None)


RETRY=object()


def validate_direction(payload):
    """The checked (topic, scope, superseded id) of an owner direction, or Refused."""
    if not isinstance(payload,dict) or set(payload)-{"effect","topic"}!={"instruction","source","scope","supersedes"}:
        raise Refused("owner direction requires instruction, source, scope and supersedes")
    topic=payload.get("topic")
    if "topic" in payload and (not isinstance(topic,str) or not re.fullmatch(r"[a-z][a-z0-9.-]{0,79}",topic)):
        raise Refused("an instruction topic must be a stable rule name")
    for key,limit in (("instruction",4000),("source",1000)):
        if not isinstance(payload[key],str) or not payload[key].strip() or len(payload[key])>limit:
            raise Refused("invalid owner direction "+key)
    scope=payload["scope"]
    if scope!="project" and (not isinstance(scope,dict) or set(scope)!={"issue","action"}
            or type(scope["issue"])!=int or scope["issue"]<1 or not isinstance(scope["action"],str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,255}",scope["action"])):
        raise Refused("owner direction needs project scope or one issue and one action")
    if "effect" in payload:
        from .dispatch import STAGES
        if payload["effect"]!="hold-dispatch" or (scope!="project" and scope["action"] not in STAGES):
            raise Refused("a dispatch hold applies to the project or one named issue and stage")
    old=payload["supersedes"]
    if old is not None and (not isinstance(old,str) or not re.fullmatch("[a-f0-9]{64}",old)):
        raise Refused("invalid superseded direction")
    return topic,scope,old


def topic_conflict(cfg,store,tip,state,key,payload,topic,scope):
    """Repeat of the current topic ruling, a journaled conflict with it, RETRY on a busy journal, or None."""
    rows=state["directions"]
    retired={row["supersedes"] for row in rows.values()}
    current=next((r for k,r in rows.items() if k not in retired and r.get("topic")==topic and r["scope"]==scope),None)
    if not current:
        return None
    prior=direction_text(cfg,current)
    if (prior["instruction"],prior.get("effect"))==(payload["instruction"],payload.get("effect")):
        return prior
    record=dict(topic=topic,scope=scope,current=current["id"],proposed=key,owner="product-owner",
                next="record-sourced-supersession")
    state.setdefault("instructionConflicts",{})[key]=record
    try:
        store.append(tip,state)
    except Conflict:
        return RETRY
    return store.read()[1]["instructionConflicts"][key]


def add_direction(state,key,payload,topic,scope,old):
    """Insert the direction, resolving any recorded conflict on its topic, and release spent review permits."""
    rows=state["directions"]
    conflicts=state.get("instructionConflicts",{})
    if old is not None and (old not in rows or rows[old]["scope"]!=scope or
                            any(row["supersedes"]==old for row in rows.values())):
        raise Refused("the superseded direction must be current and have the same scope")
    rows[key]=dict(id=key,scope=scope,order=len(rows)+1,supersedes=old)
    if topic:
        rows[key]["topic"]=topic
    for record in conflicts.values():
        if old and record["current"]==old and not record.get("resolution"):
            if topic!=record["topic"]:
                raise Refused("resolve the recorded conflict with a sourced disposition on the same topic")
            record["resolution"]=key
    if "effect" in payload:
        rows[key]["effect"]=payload["effect"]
    # A permit already consumed has removed its stop. Preserve every spent turn.
    for number,task in state.get("tasks",{}).items():
        stop=task.get("reviewStop")
        candidate=task.get("adjudicatedCandidate") or (task.get("reviewPermit") or {}).get("candidate")
        if stop and candidate:
            operation=f"review/{stop['stage']}/{stop['receipt']}/{candidate}"
            if scope=="project" or scope==dict(issue=int(number),action=operation):
                for field in ("reviewPermit","adjudicatedCandidate","reviewRoute","reviewRouteReason","currentMeasurement"):
                    task.pop(field,None)


def record_direction(cfg,store,payload):
    topic,scope,old=validate_direction(payload)
    raw=canonical(dict(payload,project=cfg["project"]))
    for _ in range(8):
        tip,state=store.read()
        if not state or state["project"]!=cfg["project"] or (state.get("owner") or {}).get("machine")!=cfg["machine"]:
            raise Refused("owner instruction requires the project's owning broker")
        check_epoch(state,state["epoch"])
        key=save_bytes(Path(cfg["witness"]).with_suffix(".directions"),raw)
        rows=state.setdefault("directions",{})
        if key in rows:
            return direction_text(cfg,rows[key])
        conflicts=state.get("instructionConflicts",{})
        if key in conflicts:
            return conflicts[key]
        if topic and old is None:
            outcome=topic_conflict(cfg,store,tip,state,key,payload,topic,scope)
            if outcome is RETRY:
                continue
            if outcome is not None:
                return outcome
        add_direction(state,key,payload,topic,scope,old)
        try:
            store.append(tip,state)
        except Conflict:
            continue
        _,observed=store.read()
        if observed.get("directions",{}).get(key)!=rows[key]:
            raise Refused("owner direction needs journal readback")
        return direction_text(cfg,observed["directions"][key])
    raise Conflict("owner directions changed during recording")
