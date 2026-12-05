"""Check a managed worker's credential grant against project authority before dispatch."""
from dataclasses import dataclass
from .dispatch import Refused


@dataclass(frozen=True)
class WorkerGrant:
    project:str
    action:str
    destination:str
    permissions:frozenset
    expires:int


def accept_inference_grant(grant,*,project,action,destination,now):
    if (grant.project!=project or grant.action!=action or grant.destination!=destination
            or type(grant.expires) is not int or grant.expires<=now
            or grant.permissions!=frozenset({"inference"})):
        raise Refused("worker needs an unexpired inference-only grant for this action")
