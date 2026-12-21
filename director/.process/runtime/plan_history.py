"""Read completed plan revisions separately from the lifetime limit on deliveries."""


def include_native(state,issue,records):
    histories=[r for r in records if r.get("planHistory",{}).get("initial")]
    if not histories:
        return
    history=state.setdefault("planHistory",{}).setdefault(str(issue),dict(initial=None,completed=[],turns=0))
    for record in histories:
        native=record["planHistory"]
        if not history["initial"]:
            history["initial"]=native["initial"]
        if history["initial"]!=native["initial"]:
            history["ambiguous"]=True
        for digest in native["completed"]:
            if digest not in history["completed"]:
                history["completed"].append(digest)
        if native["turns"]>=history["turns"] and native["latest"]:
            history.update(turns=native["turns"],latest=native["latest"],blob=record["blob"],path=record["path"])


def progress(state,issue):
    key=str(issue)
    native=state.get("planHistory",{}).get(key,{})
    task=state.get("tasks",{}).get(key,{})
    inventory=state.get("migrationInventory",{}).get(key,{})
    baseline=task.get("historyBaseline") or inventory.get("registration",{}).get("historyBaseline",{})
    stages=state.get("stages") or {}
    history=[receipt for receipt in stages.get(key+"/plan",[]) if receipt in state.get("actions",{})]
    initial=native.get("initial")
    completed=set(native.get("completed",[]))
    known=native.get("turns",0)
    minimum=max(known,inventory.get("minimumSpent",{}).get("plan",0))
    remaining=baseline.get("remaining") if isinstance(baseline,dict) else None
    limit_used=max(minimum,5-remaining.get("plan",0) if isinstance(remaining,dict) else 0)
    last=native.get("latest")
    complete=limit_used==known and not native.get("ambiguous")
    native_workers=[receipt for receipt in stages.get("native/"+key+"/plan",[]) if receipt in state.get("actions",{})]
    combined=sorted([*history,*native_workers],key=lambda receipt:state["actions"][receipt].get("ordinal",0))
    for receipt in combined:
        action=state["actions"][receipt]
        candidate=(action.get("subject") or {}).get("candidate") if action.get("stage")=="native-review" else action.get("plan")
        if candidate and not initial:
            initial=candidate
        if action.get("status")=="settled" and action.get("disposition") in {"approved","revision-required","exhausted"}:
            if not candidate:
                complete=False
                continue
            completed.add(candidate)
            last=dict(candidate=candidate,result=action["disposition"],receipt=receipt,finding=action.get("finding"))
            if action.get("stage")=="native-review":
                last["nativeAssessment"]=action.get("assessment")
    native_charges=state.get("nativeReviewCharges",{}).get(key+"/plan",0)
    return dict(turnsUsed=limit_used+len(history)+native_charges,changedRevisions=len(completed-{initial}),
                completeHistory=complete and native_charges==len(native_workers),latest=last)
