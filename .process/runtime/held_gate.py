"""What a held delivery gate measured, for the Governor case of its stop.

A gate the process holds stops the Task for a Governor ruling. The ruling needs what failed, not only that it did: the
gates that stayed failed, the claims of the description that the provenance check failed, with their sentences and the
check's own reason, and the count the check ended with."""
import json
from pathlib import Path

from .plans import read_plan

CLAIMS=20
QUESTION=(" This stop is a delivery gate the process holds, in heldGate: the gates that stayed failed, each failed "
          "claim with its sentence and the check's reason, and what the check ended with. It is about what the gate "
          "measured on the published pull request, not about what a criterion says: criterion may be null.")


def words(value,limit):
    return " ".join(str(value or "").split())[:limit]


def claims(measured):
    report=(measured or {}).get("provenance") or {}
    rows=[dict(id=row.get("id"),verdict=row.get("verdict"),sentence=words(row.get("sentence"),300),text=words(row.get("text"),120),
               reason=words(row.get("reason"),200)) for row in report.get("claims",[]) if row.get("verdict") not in ("VERIFIED",None)]
    counts=report.get("counts") or {}
    last=("provenance check exit %s: %s" % (report.get("exit"),", ".join(f"{counts[name]} {name}" for name in sorted(counts)))
          if report else None)
    return rows[:CLAIMS],last


def facts(cfg,record,*,load=read_plan):
    """The held gate of this Task as the Governor reads it, or None when its stop is no held gate."""
    gate=(record or {}).get("gateDecision") or {}
    if not gate.get("held"):
        return None
    found=dict(gate=gate.get("gate"),head=gate.get("head"),held=words(gate["held"],400),reason=words(gate.get("reason"),400))
    try:
        storage=Path(cfg["witness"]).with_suffix(".pr-evidence")
        packet=json.loads(load(storage,gate["digest"]))
        found["failed"]=list(packet.get("failed") or [packet.get("gate")])
        if packet.get("owners"):
            found["owners"]={name:words(text,200) for name,text in packet["owners"].items()}
        if packet.get("problems"):
            found["problems"]=[words(row,300) for row in packet["problems"]][:CLAIMS]
        if packet.get("claims"):
            # A provenance finding that came back: its claims are in the packet itself.
            found["failedClaims"]=[dict(id=row.get("id"),sentence=words(row.get("sentence"),300),reason=words(row.get("reason"),200))
                                   for row in packet["claims"]][:CLAIMS]
        elif packet.get("evidence"):
            rows,last=claims(json.loads(load(storage,packet["evidence"])))
            if rows:
                found["failedClaims"]=rows
            if last:
                found["checkLastLine"]=last
        newest=(record.get("gateFindings") or [None])[-1]
        finding=json.loads(load(storage,newest)) if newest else {}
        if finding.get("head")==gate.get("head") and (finding.get("checks") or finding.get("threads")):
            # The finding the gate last returned for this same head: its failed checks and open comments.
            found["lastFinding"]=dict(checks=[words(json.dumps(row,sort_keys=True),400) for row in finding.get("checks") or []][:10],
                                      threads=[dict(path=row.get("path"),line=row.get("line"),author=row.get("author"),
                                                    comment=words(row.get("body"),300)) for row in finding.get("threads") or []][:10])
    except (OSError,ValueError,KeyError,TypeError,AttributeError):
        found["unread"]="the gate's recorded evidence could not be read"
    return found
