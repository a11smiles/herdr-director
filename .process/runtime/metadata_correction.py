"""Constrain an architect's metadata repair to the existing, independently verified PR."""
import json
import re

from .dispatch import Refused
from .plans import read_plan


BLOCK=re.compile(r"<!-- pr-metadata:[ \t]*\r?\n(.*?)\r?\n[ \t]*-->",re.DOTALL)


def architect_identity(target):
    role=target["role"]
    harness={"claude":"claude-code","copilot":"copilot-cli","codex":"codex"}[target["harness"]]
    model=target.get("model") or "unknown"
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
    if not architect_ids and revised.get("agents")==previous.get("agents",[])+[identity]:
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
                    raise Refused("assessment change must address the measured validator finding")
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
