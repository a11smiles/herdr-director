"""Read process contracts from the selected release without consulting the checkout."""
from functools import lru_cache
import json
from pathlib import Path
import re

from .dispatch import Refused


@lru_cache(maxsize=4)
def policy(name):
    return json.loads((Path(__file__).resolve().parents[1]/"policy"/name).read_bytes())


def event_principal(request):
    schema=policy("events.json")
    operation=request.get("operation") if isinstance(request,dict) else None
    contract=schema["operations"].get(operation) if isinstance(operation,str) else None
    if not contract:
        raise Refused("unknown operation")
    required=set(schema["common"])|set(contract["required"])
    if (not required.issubset(request) or set(request)-required-set(contract["optional"])
            or type(request["schema"]) is not int or request["schema"]!=schema["schema"]):
        raise Refused("invalid event shape or project")
    return contract["principal"].format(cause=request.get("cause"))


def journal_event(event):
    rules=policy("journal.schema.json")["properties"]["event"]
    if not isinstance(event,dict) or set(event)!=set(rules["required"]):
        raise ValueError("invalid journal event")
    props=rules["properties"]
    version=event["version"]
    state=event["state"]
    if (type(version) is not int or version!=props["version"]["const"]
            or event["purpose"]!=props["purpose"]["const"]
            or not isinstance(event["project"],str) or not event["project"]
            or not isinstance(state,dict) or state.get("project")!=event["project"]
            or type(state.get("version",1)) is not int or state.get("version",1)!=props["state"]["properties"]["version"]["const"]):
        raise ValueError("invalid journal provenance or unsupported state version")


def project_values(value):
    rule=policy("project.schema.json")["$defs"]["portableValue"]
    if isinstance(value,dict):
        for name,child in value.items():
            if re.search(rule["propertyNames"]["not"]["pattern"],name):
                raise Refused("private credentials cannot be placed in project configuration")
            project_values(child)
    elif isinstance(value,list):
        for child in value:
            project_values(child)
    elif isinstance(value,str) and re.search(rule["not"]["pattern"],value):
        raise Refused("project configuration contains a private machine value")


def project_targets(project):
    selected=project.get("stageTargets",{})
    rules=policy("project.schema.json")["properties"]["stageTargets"]["additionalProperties"]["properties"]
    stage_policy=policy("stages.json")
    stages=set(stage_policy["stages"])|set(stage_policy["projectStages"])|{"director"}
    if not isinstance(selected,dict) or set(selected)-stages:
        raise Refused("invalid project stageTargets")
    for spec in selected.values():
        if not isinstance(spec,dict) or not spec or set(spec)-rules.keys():
            raise Refused("invalid project stageTargets")
        if "harness" in spec and spec["harness"] not in rules["harness"]["enum"]:
            raise Refused("invalid project stageTargets harness")
        model=spec.get("model","default")
        if not isinstance(model,str) or not model.strip() or model.startswith("-") or "\0" in model:
            raise Refused("invalid project stageTargets model")
    return selected
