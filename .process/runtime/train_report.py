"""Publish the independent train provenance assessment and verify the resulting description."""
import json
import os
import re
import runpy
import subprocess
from pathlib import Path

from .assembly_publish import read_draft
from .dispatch import Refused
from .plans import read_plan,save_bytes
from .pull_review import ReviewEvidenceChanged
from .tracker import query
from .train_provenance import verify_provenance_assessment


START = "<!-- process:train-provenance -->"
END = "<!-- /process:train-provenance -->"


def rendered_body(body,packet,assessment):
    counts = packet["report"]["counts"]
    lines = [f'{counts["VERIFIED"]} verified, {counts["FAILED"]} failed, {counts["UNVERIFIABLE"]} unverifiable',
             f'Checker exit {packet["report"]["exit"]}',f'Started {packet["started"]}',f'Ended {packet["ended"]}']
    for item in assessment["manual"]:
        claim = packet["report"]["claims"][item["claim"]-1]
        lines.append(f'{claim["id"]} {claim["text"]} — {item["outcome"]}: {item["source"]}')
    lines.extend(f'{d["id"]}: {d["result"]}' for d in assessment["candidates"])
    plain = "\n".join(" ".join(line.split()) for line in lines)
    fence = "~" * max(3,1+max((len(m) for m in re.findall(r"~+",plain)),default=0))
    if any(marker in plain for marker in (START,END)):
        raise Refused("assessment contains a reserved report marker")
    section = f"{START}\n### Provenance check\n\n{fence}text\n{plain}\n{fence}\n{END}"
    if START in body or END in body:
        if body.count(START)!=1 or body.count(END)!=1 or body.index(START)>body.index(END):
            raise Refused("ambiguous train provenance section")
        left,rest = body.split(START,1)
        return left+section+rest.split(END,1)[1]
    return body+("\n" if body.endswith("\n") else "\n\n")+section+"\n"


def write_body(binding,number,text,storage,lock):
    result = subprocess.run(["gh","api","--method","PATCH",f'repos/{binding["slug"]}/pulls/{number}',
                             "--input","-","--silent"],input=json.dumps({"body":text}),text=True,capture_output=True,
                            pass_fds=(lock,),cwd=binding["root"],env=os.environ,timeout=120)
    if result.returncode:
        digest = save_bytes(storage,result.stderr.encode())
        raise Refused(f"train provenance report write requires readback (exit {result.returncode}, log {digest})")


def corrected_body(original,corrections):
    spans = []
    for edit in corrections:
        text = edit["original"]
        start = original.find(text)
        if start<0 or original.find(text,start+1)>=0:
            raise Refused("correction must identify unique original description text")
        spans.append((start,start+len(text),edit["replacement"]))
    result = original
    boundary = len(original)
    for start,end,replacement in sorted(spans,reverse=True):
        if end>boundary:
            raise Refused("train description corrections overlap")
        result = result[:start]+replacement+result[end:]
        boundary = start
    parser = runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/pr-metadata.py"))
    for name,label in (("RECORD_BLOCK","train-record"),("TRAIN_BLOCK","train-metadata")):
        def block(body):
            match,_ = parser["blocks"](body,parser[name],label)
            return match.group() if match else None
        if block(original)!=block(result):
            raise Refused("provenance corrections cannot rewrite the measured train record or metadata")
    return result


def publish_report(binding,job,action,storage,lock,*,read=query,write=write_body,correction=False):
    packet = json.loads(read_plan(storage,action["evidence"]))
    assessment = json.loads(read_plan(storage,action["assessment"]))
    outcome = "revision-required" if correction else "approved"
    stage = "promotion-provenance" if job["publication"].get("promotion") else "train-provenance"
    if (action["stage"]!=stage or action["status"]!="settled" or action["disposition"]!=outcome
            or action["id"]!=job["provenanceReview"] or action["assessment"]!=job["assessment"]
            or (packet["pr"],packet["head"],packet["branch"])!=tuple(job["publication"][k] for k in ("pr","head","branch"))):
        raise Refused("published train requires its settled provenance assessment")
    verify_provenance_assessment(packet,action,assessment,outcome)
    original = read_plan(storage,packet["body"]).decode()
    expected = corrected_body(original,assessment["corrections"]) if correction else rendered_body(original,packet,assessment)
    def current():
        return read_draft(binding,packet["pr"],packet["branch"],packet["head"],read,
                          require_draft=not job["publication"].get("promotion"))["body"]
    actual = current()
    if actual!=expected:
        if actual!=original:
            raise ReviewEvidenceChanged("train description changed before reporting")
        write(binding,packet["pr"],expected,storage,lock)
    if current()!=expected:
        raise ReviewEvidenceChanged("train description changed during report publication")
    return dict(body=save_bytes(storage,expected.encode()),assessment=action["assessment"])


def report_confirmed(original,latest):
    """New factual claims introduced by the report must be verified at its final body."""
    if any(original[key]!=latest[key] for key in ("pr","head","branch")) or latest["report"]["exit"]:
        return False
    def manual(packet):
        return [packet["report"]["claims"][index-1] for index in packet["report"]["manual"]]
    return manual(original)==manual(latest) and original.get("candidates",[])==latest.get("candidates",[]) and original["report"]["counts"]==latest["report"]["counts"]
