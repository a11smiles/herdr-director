"""The description text the process itself writes is not judged by the provenance check.

Two forms are exempt, each only in the exact form its writer produces: the sentence a Governor ruling recorded for
a head (convergence.limitation, kept in the Task's governorRulings) and the pr-metadata block (the one metadata_correction
splits) of a packet whose metadata is valid and current, when its risk rationale is one the process recorded. A claim is exempt only when its whole span lies inside
such a span of the body, so a worker's own sentence, or a sentence that only resembles a recorded ruling, is still judged."""
import json
import re

from .metadata_correction import BLOCK

# The tokens the delivery check faults in a description (delivery_check.SHA and LOCAL_PATH): a ruling sentence quotes
# finding text, so these are taken out of it where it is written.
HASH=re.compile(r"(?<![0-9A-Za-z_-])[0-9a-f]{7,40}(?![0-9A-Za-z_-])")
LOCAL=re.compile(r"(?<![\w.])(?<![\w.]/)/(?:Users|private|tmp)/[^\s\"]*")


def clean_limitation(text):
    """A ruling sentence without a hash that may name no commit and without a local path: each becomes a word."""
    return LOCAL.sub("[local path]",HASH.sub(lambda found:found.group(0) if found.group(0).isdigit() else "[id]",text))


def ruled_limitations(state,issue,head):
    """The ruling sentences the journal recorded for this Task at this head."""
    task=(state.get("tasks") or {}).get(str(issue)) or {}
    found=[row["limitation"] for row in task.get("governorRulings",[])
           if isinstance(row,dict) and isinstance(row.get("limitation"),str) and row["limitation"].strip()
           and row.get("head")==head]
    # A row recorded before the sentence was cleaned is still written, and so exempt, in its cleaned form.
    return list(dict.fromkeys(found+[clean_limitation(text) for text in found]))


def recorded_rationales(cfg,state,issue,head,evidence):
    """The risk rationales the process itself writes into a block for this head: the recorded verdict's and the two
    defaults. Empty of the first when nothing is recorded or the record cannot be read."""
    from .metadata_assessment import OUTSIDE_RISK,PREDATES_RISK,recorded
    allowed=[PREDATES_RISK,OUTSIDE_RISK]
    try:
        assess,_=recorded(cfg,state,issue,head,evidence)
        allowed.append(assess["risk"]["rationale"])
    except (OSError,KeyError,TypeError,ValueError):
        pass
    return allowed


def process_spans(body,limitations,rationales=None):
    """[(start,end)] of the process-written text in a body: each recorded ruling sentence, each valid metadata block."""
    spans=[]
    for text in limitations:
        start=body.find(text)
        while start>=0:
            spans.append((start,start+len(text)))
            start=body.find(text,start+len(text))
    for found in BLOCK.finditer(body if rationales is not None else ""):
        try:
            meta=json.loads(found.group(1))
            rationale=meta["assessments"]["risk"]["rationale"]
        except (ValueError,KeyError,TypeError):
            continue
        # The block is the process's own only where its one free-text field is what the process recorded.
        if isinstance(meta,dict) and "schemaVersion" in meta and rationale in rationales:
            spans.append((found.start(),found.end()))
    return spans


def exempt_recorded(packet,state,issue,head,cfg=None):
    """exempt_process_text with what the journal recorded for this Task and head. The metadata block is exempt only
    when the configuration is given to read the recorded verdicts."""
    metadata=packet.get("metadata") if isinstance(packet,dict) else None
    rationales=None
    if cfg is not None and isinstance(metadata,dict) and metadata.get("valid") and metadata.get("current"):
        rationales=recorded_rationales(cfg,state,issue,head,metadata.get("evidence") or {})
    return exempt_process_text(packet,ruled_limitations(state,issue,head),rationales)


def exempt_process_text(packet,limitations,rationales=None):
    """The packet with every provenance claim inside process-written text counted VERIFIED, and its counts, manual
    list and exit recomputed. The packet itself when nothing is exempted."""
    report=packet.get("provenance")
    body=(packet.get("pull") or {}).get("body")
    if not isinstance(report,dict) or not report.get("required") or not isinstance(body,str) or not report.get("claims"):
        return packet
    spans=process_spans(body,limitations,rationales)
    claims=[]
    changed=False
    for row in report["claims"]:
        inside=row.get("verdict")!="VERIFIED" and any(
            isinstance(row.get("start"),int) and isinstance(row.get("end"),int) and start<=row["start"]<row["end"]<=end
            for start,end in spans)
        changed=changed or inside
        claims.append(dict(row,verdict="VERIFIED",exempt="process-written text") if inside else row)
    if not changed:
        return packet
    counts={"VERIFIED":0,"FAILED":0,"UNVERIFIABLE":0}
    for row in claims:
        counts[row["verdict"]]+=1
    manual=[index for index,row in enumerate(claims,1) if row["verdict"]=="UNVERIFIABLE"]
    return dict(packet,provenance=dict(report,claims=claims,counts=counts,manual=manual,exit=2 if counts["FAILED"] else 0))
