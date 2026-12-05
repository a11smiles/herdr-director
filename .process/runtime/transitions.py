"""Base forward transitions. Verification must come from the trusted evidence evaluator."""

from .dispatch import Refused
from .contracts import policy


class InvalidTransition(Refused):
    pass


# The board does not mirror every internal handoff; only these actors can request each edge.
FLOW = {(stage,event):(frozenset(actors),target)
        for stage,event,actors,target in policy("events.json")["transitions"]}


def decide(stage, event, actor, *, verified):
    edge = FLOW.get((stage, event))
    if edge is None or actor not in edge[0] or verified is not True:
        raise InvalidTransition(
            "transition requires a permitted actor and verified evidence"
        )
    return edge[1]
