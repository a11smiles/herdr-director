"""End a Requirement correction that the analyst could not carry out, so that it holds no Task.

After three turns the same gaps stood, and the correction was left at "resolve-requirement-correction" holding the Tasks it
named, for good. A gap the analyst cannot write is not the owner's to settle: a product decision is the analyst's own Question,
raised at once, and everything else is released. The released issues hold no Task from then on, whatever wording a later review
gives their gaps, and the gaps are filed once as one backlog finding for the architect. A dependency or duplicate-owner
conflict between Tasks the review could not support is released the same way: the native edge already orders the Tasks."""
import hashlib
import json
from pathlib import Path

from .authority import canonical
from .journal import Conflict
from .plans import save_bytes
from .task_links import owned_state

KINDS=("dependency-conflict","duplicate-owner")
SOURCE="requirement-correction/"


def unsupported(verdict):
    """The review's conflicts that no rewritten description settles: a dependency or a duplicate owner it could not support."""
    return [gap for gap in verdict.get("gaps",[]) if gap.get("conflict") in KINDS]


def released(state,requirement):
    row=(state.get("requirementCorrections",{}).get(str(requirement)) or {})
    return {int(n) for n in row.get("faultIssues",[])}


def holds_nothing(state,requirement,verdict):
    """The (issue, reason) pairs of this verdict that hold no Task: the conflicts it could not support and every gap of an issue
    whose correction was released, unless a contradiction (the owner's Question) or a missing Task."""
    gone=released(state,requirement)
    from .requirement_correction import typed_edge
    return {(gap["issue"],gap.get("reason")) for gap in verdict.get("gaps",[])
            if gap.get("conflict") in KINDS or typed_edge(gap) or (gap.get("issue") in gone and gap.get("conflict")!="contradiction")}


def finding(requirement,problem,gaps):
    reasons=sorted({" ".join(str(g.get("reason","")).split())[:400] for g in gaps})
    return dict(title=f"Requirement #{requirement}: written criteria the process could not correct"[:200],
                observed=(f"The review of Requirement #{requirement} still finds: {problem}. The business analyst could not correct "
                          "this in its turns, and it holds none of the Requirement's Tasks. "+" ".join(reasons))[:8000],
                outcome=f"Decide the written criteria of Requirement #{requirement} named above and amend them.")


def release(cfg,store,binding,enabled,requirement,anchor,items,gaps,problem):
    """Record the released issues and file the finding once (by its text). Returns whether it was newly filed."""
    observation=finding(requirement,problem,[*gaps,*items])
    digest=save_bytes(Path(cfg["witness"]).with_suffix(".incidental-evidence"),canonical(observation))
    identity=hashlib.sha256(canonical([anchor,digest])).hexdigest()
    issues=sorted({row["issue"] for row in items}|{gap["issue"] for gap in gaps if isinstance(gap.get("issue"),int)})
    for _ in range(8):
        tip,state=owned_state(cfg,store,binding,enabled)
        if identity in state.get("incidentalFindings",{}) and set(issues)<=released(state,requirement):
            return False  # nothing new: an idle pass writes nothing
        row=state.setdefault("requirementCorrections",{}).setdefault(str(requirement),{})
        row["faultIssues"]=sorted({*row.get("faultIssues",[]),*issues})
        new=identity not in state.setdefault("incidentalFindings",{})
        if new:
            state["incidentalFindings"][identity]=dict(issue=anchor,source=SOURCE+str(requirement),status="awaiting-architect",digest=digest)
        try:
            store.append(tip,state)
            return new
        except Conflict:
            continue
    return False


def file_edges(cfg,store,binding,enabled,requirement,gaps):
    """File each unsupported dependency edge once for the architect, keyed on the edge (its Task and its blocker), never on how the
    review worded it. The edge holds no Task and releases nothing else: the native link already orders the two Tasks. Returns the
    edges newly filed."""
    from .requirement_correction import typed_edge
    filed=[]
    for gap in gaps:
        edge=typed_edge(gap)
        if edge is None:
            continue
        observation=dict(title=f"Requirement #{requirement}: unsupported dependency #{edge[0]} -> #{edge[1]}",
                         observed=(f"The review of Requirement #{requirement} finds that the native dependency of #{edge[0]} on #{edge[1]} is "
                                   f"unsupported: nothing #{edge[1]} delivers is used by the written criteria of #{edge[0]}. "
                                   "The native link already orders the two Tasks, so it holds no Task.")[:8000],
                         outcome=f"End the dependency of #{edge[0]} on #{edge[1]}, or state in the criteria of #{edge[0]} what it needs of #{edge[1]}.")
        digest=save_bytes(Path(cfg["witness"]).with_suffix(".incidental-evidence"),canonical(observation))
        identity=hashlib.sha256(canonical([requirement,edge[0],edge[1],digest])).hexdigest()
        for _ in range(8):
            tip,state=owned_state(cfg,store,binding,enabled)
            if identity in state.get("incidentalFindings",{}):
                break
            state.setdefault("incidentalFindings",{})[identity]=dict(issue=edge[0],source=SOURCE+str(requirement),
                                                                    status="awaiting-architect",digest=digest)
            try:
                store.append(tip,state)
                filed.append(edge)
                break
            except Conflict:
                continue
    return filed
