"""Deliver a measured branch to the worker that owns the original implementation scope."""
import json
import os
from pathlib import Path
import tempfile

from .dispatch import Refused
from .governor import read_case
from .worker_receipts import action_area


def deliver_branches(cfg,state,authority):
    if (state.get("owner") or {}).get("machine")!=cfg["machine"]:
        return
    for case,receipt in state.get("governorCases",{}).items():
        decision=state["actions"][receipt]
        anchor=decision.get("conditionalTask")
        if not anchor or not decision.get("conditionalActor"):
            continue
        issue=decision["issue"]
        task=state.get("tasks",{}).get(str(issue),{})
        active=task.get("active")
        if (not active or task["stage"]!=anchor["stage"] or task.get("approvedPlan")!=anchor["plan"]
                or task.get("artifact")!=anchor["artifact"]):
            continue
        worker=state["actions"][active]
        history=state["stages"].get(f"{issue}/{worker['stage']}",[])
        if (worker["epoch"]!=state["epoch"] or worker["stage"]!=anchor["stage"]
                or (anchor["active"]!=active if anchor["active"] else len(history)!=anchor["turns"]+1)
                or cfg["targets"].get(worker["stage"],{}).get("role")!=decision["conditionalActor"]):
            continue
        grant=action_area(cfg,active)/"grant"
        if not (grant/"assignment.json").is_file():
            continue
        target=grant/("governor-"+case+".json")
        if target.is_file():
            continue
        ruling=read_case(state,case,cfg["governorEvidence"],authority)
        if ruling.get("route")!="implement" or ruling["criterion"] not in task["criteria"]:
            raise Refused("conditional delivery lacks a verified criterion")
        with tempfile.NamedTemporaryFile("w",dir=grant,delete=False) as draft:
            path=Path(draft.name)
            json.dump(dict(case=case,receipt=active,**ruling),draft)
            draft.flush()
            os.fchmod(draft.fileno(),0o444)
        try:
            os.replace(path,target)
        finally:
            path.unlink(missing_ok=True)
