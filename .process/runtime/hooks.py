"""Map a native harness event to a bounded broker request. Hooks do not confer dispatch authority."""
from .dispatch import Refused

EVENTS={
 "SessionStart":"recover","PreToolUse":"admit-tool","PostToolUse":"observe",
 "PostToolUseFailure":"observe-failure","Stop":"record-stop","SubagentStop":"worker-exit",
}


def hook_request(harness,event,payload):
    if harness not in {"claude","codex","copilot"} or event not in EVENTS or not isinstance(payload,dict):
        raise Refused("unsupported harness hook")
    result={"harness":harness,"event":event,"operation":EVENTS[event]}
    if event=="SessionStart":
        result["reason"]=payload.get("source","startup")
        if result["reason"] not in {"startup","resume","clear","compact"}:
            raise Refused("unknown recovery reason")
    elif event=="PreToolUse":
        tool=payload.get("tool_name")
        if not isinstance(tool,str) or not tool or len(tool)>100:
            raise Refused("invalid tool name")
        result["tool"]=tool
        result["requiresBroker"]=True
    # User-provided tool output and large transcripts never enter the Director projection.
    return result
