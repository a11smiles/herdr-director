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
          "measured on the published pull request, not about what a criterion says: criterion may be null. When "
          "heldGate names openThreads or checks, those are the findings that hold the gate and earlier lists how "
          "each earlier finding was closed. resume-with-turns sends exactly those findings back for one more "
          "correction (one turn in each stage it needs), so closure says what the developer must change or answer "
          "for each; hold-for-process-repair is for a gate with no finding to correct.")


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
        if packet.get("threads"):
            # The comments that hold the gate, as the reviewer wrote them: none has a correction or a reason on this head.
            found["openThreads"]=[dict(thread=row.get("thread"),path=row.get("path"),line=row.get("line"),author=row.get("author"),
                                       **({"at":row["at"]} if row.get("at") else {}),comment=words(row.get("body"),2000),
                                       status="open: no correction or reason is recorded for it on this head")
                                  for row in packet["threads"]][:CLAIMS]
        if packet.get("checks"):
            found["checks"]=[words(json.dumps(row,sort_keys=True),600) for row in packet["checks"]][:10]
        if packet.get("answeredBefore"):
            found["answeredBefore"]=[dict(path=row.get("path"),line=row.get("line"),head=row.get("head"),comment=words(row.get("comment"),300),
                                          answer=words(row.get("answer"),300)) for row in packet["answeredBefore"]][:30]
        if gate.get("cause"):
            found["cause"]="found again what a correction had answered" if gate["cause"]=="again" else "a fourth distinct finding after three corrections"
        earlier=[]
        for digest in (record.get("gateFindings") or []):
            try:
                old=json.loads(load(storage,digest))
            except (OSError,ValueError,TypeError):
                continue
            earlier.append(dict(head=str(old.get("head"))[:12],gate=old.get("gate"),
                                threads=[dict(path=row.get("path"),line=row.get("line"),comment=words(row.get("body"),300)) for row in old.get("threads") or []],
                                checks=[words(json.dumps(row,sort_keys=True),200) for row in old.get("checks") or []]))
        if earlier:
            found["earlier"]=earlier
        if record.get("commentCases"):
            found["commentCases"]=[dict(round=row.get("round"),head=str(row.get("head"))[:12],choice=row.get("choice"),
                                        statement=words(row.get("statement"),400)) for row in record["commentCases"]]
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
