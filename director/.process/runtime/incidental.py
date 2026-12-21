"""Retain an authenticated observation separately from the originating worker's verdict."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from .authority import Authority,canonical
from .delivery_review import assessment_bytes
from .dispatch import Refused
from .journal import Conflict
from .plans import save_bytes


def signed_report(area,action_id,path,operation):
    match=re.fullmatch(re.escape(operation)+r"-([a-f0-9]{64})\.json",path.name)
    if not match:
        raise Refused("invalid worker report filename")
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Refused("worker receipt must be a regular file")
        raw=stream.read(32769)
    if len(raw)>32768:
        raise Refused("worker receipt exceeds size limit")
    packet=json.loads(raw)
    request=packet["request"]
    Authority(area/"allowed").verify(request,packet["signature"],"worker-"+action_id)
    digest=match[1]
    report=assessment_bytes(area,digest)
    return request,digest,report


def retain_worker_report(cfg,store,area,action_id,path):
    product=path.name.startswith("product-question-")
    operation="product-question" if product else "incidental"
    request,digest,report=signed_report(area,action_id,path,operation)
    observation=json.loads(report)
    if len(report)>16384 or not isinstance(observation,dict):
        raise Refused("invalid worker report")
    if product:
        if (set(observation)!={"parent","title","body"} or type(observation["parent"])!=int or observation["parent"]<1
                or not all(isinstance(observation[k],str) and observation[k].strip() for k in ("title","body"))):
            raise Refused("invalid product Question")
    elif (set(observation)!={"title","observed","outcome"}
            or not all(isinstance(value,str) and value.strip() for value in observation.values())
            or observation["observed"].strip()==observation["outcome"].strip()):
        raise Refused("invalid incidental observation")
    for _ in range(8):
        tip,state=store.read()
        action=state["actions"].get(action_id)
        if not action or (state.get("owner") or {}).get("machine")!=cfg["machine"]:
            raise Refused("inactive incidental report owner")
        expected=dict(schema=1,operation=operation,project=state["project"],epoch=action["epoch"],
                      issue=action["issue"],stage=action["stage"],cause=action_id,target=digest)
        if type(request.get("expires"))!=int or request!=dict(expected,expires=request["expires"]):
            raise Refused("incidental report differs from its worker grant")
        pending=state.setdefault("productQuestions" if product else "incidentalFindings",{})
        identity=next((key for key,row in pending.items() if row["issue"]==action["issue"] and row["digest"]==digest),
                      hashlib.sha256(canonical([action["issue"],digest])).hexdigest())
        from .question_hold import INSIDE,answered_numbers,attach_report,scope_inside,scope_report,scope_reported
        scope=not product and scope_report(state,action["issue"],observation)
        held=scope_inside(state,action["issue"],observation) if scope else []
        if held:
            raise Refused(INSIDE.format(files=", ".join(held)[:300]))
        known=scope_reported(state,action["issue"]) if scope and identity not in pending else None
        if known:
            # One report per Task and answered Questions: the same gap reported again attaches to the first.
            archive=Path(cfg["witness"]).with_suffix(".incidental-evidence")
            before=json.dumps(pending[known],sort_keys=True)
            attach_report(pending[known],action_id,save_bytes(archive,report))
            if json.dumps(pending[known],sort_keys=True)==before:
                return
        elif identity in pending:
            row=pending[identity]
            sources=row.get("sources",[row["source"]])
            if action_id in sources:
                return
            row["sources"]=[*sources,action_id]
        else:
            archive=Path(cfg["witness"]).with_suffix(".incidental-evidence")
            pending[identity]=dict(issue=action["issue"],source=action_id,status="pending" if product else "awaiting-architect",
                                   digest=save_bytes(archive,report))
            if scope:
                # The owner's answer needs work outside this Task: it is filed as the Task's blocker, not as debt.
                pending[identity].update(answerScope=True,questions=answered_numbers(state,action["issue"]))
        try:
            store.append(tip,state)
            return
        except Conflict:
            continue
    raise Conflict("incidental report needs journal reconciliation")
