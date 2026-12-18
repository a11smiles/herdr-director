"""Constrain an architect's metadata repair to the existing, independently verified PR."""
import json
import re
import subprocess

from .dispatch import Refused
from .plans import read_plan


BLOCK=re.compile(r"<!-- pr-metadata:[ \t]*\r?\n(.*?)\r?\n[ \t]*-->",re.DOTALL)


def superseded_metadata_run(runs,pr,head):
    matching=[row for row in runs if row["path"]==".github/workflows/pr-metadata.yml"
              and row["event"] in {"pull_request","pull_request_target"} and row["head_sha"]==head
              and [item["number"] for item in row["pull_requests"]]==[pr]]
    if not matching or any(row["status"]!="completed" for row in matching):
        return None
    newest=max(matching,key=lambda row:row["id"])
    if newest["conclusion"]=="success":
        return max((row["id"] for row in matching if row["conclusion"] in {"failure","cancelled"}
                    and row["run_attempt"]==1 and row["id"]<newest["id"]),default=None)


def recheck_corrected_metadata(binding,pr,head,fence):
    from .tracker import query
    endpoint="repos/"+binding["slug"]+"/actions"
    pages=query(["api","--paginate","--slurp","--method","GET",endpoint+"/runs",
                 "-f","head_sha="+head,"-F","per_page=100"])
    run=superseded_metadata_run([r for page in pages for r in page["workflow_runs"]],pr,head)
    if run:
        fence()
        subprocess.run(["gh","api","--method","POST",endpoint+"/runs/"+str(run)+"/rerun"],
                       check=True,capture_output=True,timeout=60)
    return run


def architect_identity(target):
    role=target["role"]
    harness={"claude":"claude-code","copilot":"copilot-cli","codex":"codex"}[target["harness"]]
    # A role registered without a model runs its harness's default; an identity never says unknown.
    model=target.get("model") or {"codex":"gpt-6.2-astra"}.get(target["harness"],"default")
    ident=re.sub(r"[^a-z0-9.]+","-",(role+"-"+harness+"-"+model).lower()).strip("-")
    return dict(id=ident,role=role,model=model,harness={"claude-code":"Claude Code","copilot-cli":"GitHub Copilot CLI",
                                                       "codex":"Codex"}[harness])


def split_block(body):
    matches=list(BLOCK.finditer(body))
    if len(matches)!=1:
        raise Refused("metadata correction requires a single identifiable PR metadata block")
    match=matches[0]
    return body[:match.start()],match.group(1),body[match.end():]


def editable_finding(details,identity):
    try:
        metadata=json.loads(split_block(details["body"])[1])
    except (Refused,ValueError):
        return False
    if not isinstance(metadata,dict) or not isinstance(metadata.get("assessments"),dict):
        return False
    agents=metadata.get("agents",[])
    if not isinstance(agents,list) or any(not isinstance(row,dict) or not isinstance(row.get("id"),str) for row in agents):
        return False
    actors={row["id"] for row in agents if
            all(row.get(key)==value for key,value in identity.items() if key!="id")}
    for line in details["validator"].splitlines():
        match=re.match(r"^- (?:the key )?assessments\.(risk|confidence)\.(level|assessor|rationale) ",line)
        if match and "needs a completed security review" not in line:
            section=metadata["assessments"].get(match[1],{})
            if isinstance(section,dict) and section.get("assessor") in (None,"unknown",*actors):
                return True
    return False


def assessor_entry(entry,identity,receipt):
    if not isinstance(entry,dict) or any(entry.get(k)!=v for k,v in identity.items()):
        return False
    facts=dict(commits=0,lines={"added":0,"removed":0},wallSeconds=None,activeSeconds=None,tokens=None)
    for key,value in entry.items():
        if key in identity:
            continue
        if key=="sessions" and (value==[] or (receipt and value==[receipt])):
            continue
        if key not in facts or json.dumps(value,sort_keys=True)!=json.dumps(facts[key],sort_keys=True):
            return False
    return True


def verify_correction(storage,action,original,proposed):
    details=json.loads(read_plan(storage,action["metadataEvidence"]))
    if (details["issue"],details["head"])!=(action["issue"],action["inputHead"]):
        raise Refused("metadata evidence identifies a different task or head")
    if any(proposed[key]!=original[key] for key in ("issue","head","qa","branch","title")):
        raise Refused("metadata correction changed the approved handoff")
    before,old,after=split_block(details["body"])
    start,new,end=split_block(proposed["body"])
    if (start,end)!=(before,after) or new==old:
        raise Refused("metadata correction must change only the hosted metadata block")
    previous,revised=json.loads(old),json.loads(new)
    if not all(isinstance(block,dict) for block in (previous,revised)):
        raise Refused("PR metadata must be an object")
    identity=action["metadataArchitect"]
    architect_ids={row["id"] for row in previous.get("agents",[]) if isinstance(row,dict) and
                   all(row.get(key)==value for key,value in identity.items() if key!="id")}
    agents=revised.get("agents")
    if (not architect_ids and isinstance(agents,list) and agents and agents[:-1]==previous.get("agents",[])
            and assessor_entry(agents[-1],identity,action.get("id"))):
        if any(row.get("id")==identity["id"] for row in previous.get("agents",[]) if isinstance(row,dict)):
            raise Refused("the architect metadata identity conflicts with an existing participant")
        architect_ids.add(identity["id"])
        revised["agents"].pop()
        if not any(revised.get("assessments",{}).get(section,{}).get("assessor")==identity["id"]
                   for section in ("risk","confidence")):
            raise Refused("new architect identity must own a corrected assessment")
    for name in ("confidence","risk"):
        old_section=previous.get("assessments",{}).get(name,{})
        new_section=revised.get("assessments",{}).get(name,{})
        if old_section==new_section:
            continue
        if old_section.get("assessor") not in (None,"unknown",*architect_ids) or new_section.get("assessor") not in architect_ids:
            raise Refused("architect cannot replace another assessor's judgment")
        for field in ("assessor","level",*(("rationale",) if name=="risk" else ())):
            if old_section.get(field)!=new_section.get(field):
                path="assessments."+name+"."+field
                if not any(line.startswith(("- "+path+" ","- the key "+path+" is missing"))
                           for line in details["validator"].splitlines()):
                    raise Refused("Preserve "+path+" from the measured PR body. The validator did not request changing it.")
            old_section.pop(field,None)
            new_section.pop(field,None)
    if revised!=previous:
        raise Refused("metadata correction changed fields outside the architect assessment")
    return details


def merge_correction(current,original,proposed):
    _,observed,_=split_block(current)
    previous=split_block(original)[1]
    revised=split_block(proposed)[1]
    if observed==revised:
        return current
    if observed!=previous:
        raise Refused("another writer changed the measured PR metadata")
    match=BLOCK.search(current)
    return current[:match.start(1)]+revised+current[match.end(1):]


def return_invalid_submission(state,action,digest,reason):
    from .workflow import finish_stage
    task=state["tasks"][str(action["issue"])]
    finish_stage(state,action["issue"],action["id"],action["epoch"],"revision-required")
    action.update(rejectedAssessment=digest,refusal=reason)
    if action["disposition"]=="exhausted":
        task.update(stage="adjudicate-delivery-gate",gateDecision=dict(gate="metadata",head=task["publication"]["head"],
                    digest=action["metadataEvidence"],receipt=action["id"],exhausted=["completion"],reason="stage limit"))
        return
    task["metadataCorrection"]=dict(task["completionCheck"],actor=action["metadataArchitect"],refusal=reason)
    task.setdefault("rechecks",{})["completion"]=action["metadataEvidence"]
