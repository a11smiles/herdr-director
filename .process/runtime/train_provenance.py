"""Collect replayable evidence for the independent train provenance review."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import runpy
import subprocess

from .assembly_publish import read_draft
from .authority import canonical
from .dispatch import Refused, reserve
from .plans import read_plan, save_bytes
from .pull_review import review_checkout, review_provenance, ReviewEvidenceChanged
from .tracker import query
from .train_source import git
from .launch_argv import argv_for


def admit_provenance(state,number,stage,cause,epoch,*,slot,evidence,packet):
    job = state["jobs"][slot]
    expected_stage = {"train-build":"train-provenance","train-promotion":"promotion-provenance"}.get(job["job"])
    details = job.get("preparation",{}) if expected_stage=="promotion-provenance" else job
    source = details.get("publication",{})
    if (stage!=expected_stage or job["state"]=="complete" or details.get("next")!="assess-train-provenance"
            or details.get("provenance")!=evidence
            or (number,source.get("head"),source.get("branch"))!=(packet["pr"],packet["head"],packet["branch"])
            or number!=source.get("pr") or cause!=provenance_cause(packet)):
        raise Refused("train assessment must identify its published PR, body, and measured claims")
    action = reserve(state,number,stage,cause,epoch,verified_delivery_head=True)
    if "evidence" not in action:
        action.update(slot=slot,pr=number,head=packet["head"],body=packet["body"],evidence=evidence)
    return action


SCRIPTED_PROVENANCE_STEPS = {"review-train-provenance", "verify-reported-train",
    "assess-train-provenance", "report-train-provenance", "correct-train-description",
    "reconcile-train-provenance-limit", "reconcile-promotion-provenance-limit"}


def script_verdict(packet):
    report = packet["report"]
    return report["exit"] == 0 and report["manual"] == []


def provenance_cause(packet):
    facts = {k:packet[k] for k in ("pr","head","body","report")}
    facts["candidates"] = packet.get("candidates",[])
    return "train-provenance/"+hashlib.sha256(canonical(facts)).hexdigest()


def verify_provenance_assessment(packet,action,assessment,outcome):
    identity = {key:action[key] for key in ("pr","head","body","evidence")}
    keys = set(identity)|{"manual","findings","candidates"}
    if isinstance(assessment,dict) and isinstance(assessment.get("summary"),str):
        keys.add("summary")
    if isinstance(assessment,dict) and "exit" in assessment:
        if type(assessment["exit"]) is not int or assessment["exit"]!=packet["report"]["exit"]:
            raise Refused("reported train exit differs from the measured check")
        keys.add("exit")
    if outcome=="revision-required":
        keys.add("corrections")
    if (not isinstance(assessment,dict) or set(assessment)!=keys
            or any(assessment[key]!=value for key,value in identity.items())):
        raise Refused("incorrect train assessment identity")
    manual = assessment["manual"]
    if (not isinstance(manual,list) or any(not isinstance(item,dict) or
            set(item)!={"claim","outcome","source"} or type(item["claim"])!=int or
            item["outcome"] not in ("found","not-found","relayed-ruling") or not isinstance(item["source"],str) or not item["source"].strip()
            for item in manual) or [item["claim"] for item in manual]!=packet["report"]["manual"]):
        raise Refused("each unverifiable claim requires its hand-check outcome and source")
    decisions = assessment["candidates"]
    if (not isinstance(decisions,list) or any(not isinstance(row,dict) or set(row)!={"id","result"} or
            row["result"] not in ("supports","does-not-support","unclear") for row in decisions)
            or [row["id"] for row in decisions] != [row["id"] for row in packet.get("candidates",[])]):
        raise Refused("each located span needs its reviewer's support decision")
    findings = assessment["findings"]
    if not isinstance(findings,list) or any(not isinstance(f,str) or not f.strip() for f in findings):
        raise Refused("invalid train findings")
    if outcome=="approved" and not findings and packet["report"]["exit"]==0 and all(row["outcome"]!="not-found" for row in manual):
        return
    if outcome=="revision-required" and findings:
        corrections = assessment["corrections"]
        if isinstance(corrections,list) and corrections and all(isinstance(edit,dict) and set(edit)=={"original","replacement"}
                and isinstance(edit["original"],str) and edit["original"].strip() and isinstance(edit["replacement"],str)
                and edit["original"]!=edit["replacement"] for edit in corrections):
            return
        raise Refused("a train description correction requires exact text edit pairs")
    raise Refused("train verdict contradicts the findings or measured check")


def settle_history(report,record):
    """Accept the commits the train's own signed record keeps as history: the heads of members it dropped and the
    heads of earlier assemblies that a rebuild replaced. They are in no clone of the train, so the checker cannot find
    them; the description block was already matched against the broker's saved record. The train's current head, its
    base and its members' heads are not history and keep the checker's verdict."""
    if "claims" not in report:
        return report
    current = {record.get("head"),record.get("base"),*(row["head"] for row in record.get("included",[]))}
    history = {row["head"] for key in ("dropped","runs") for row in record.get(key,[])
               if isinstance(row.get("head"),str)} - current
    claims = [dict(claim,verdict="VERIFIED",reason=None,location="train record history")
              if claim["verdict"]=="FAILED" and claim["kind"]=="sha" and any(head.startswith(claim["text"]) for head in history)
              else claim for claim in report["claims"]]
    counts = {verdict:sum(claim["verdict"]==verdict for claim in claims) for verdict in ("VERIFIED","FAILED","UNVERIFIABLE")}
    return dict(report,claims=claims,counts=counts,exit=2 if counts["FAILED"] else 0)


def script_name(argv):
    """The kit script a command runs, by name: argv_for puts the script's interpreter in front of it."""
    for word in argv[:4]:
        try:
            with open(word, "rb") as handle:
                if handle.read(2) == b"#!":
                    return Path(str(word)).name
        except (OSError, TypeError):
            continue
    return Path(str(argv[0])).name


def draft_provenance(binding, publication, metadata, storage, *, read=query, run=subprocess.run):
    number, branch, head = (publication[key] for key in ("pr", "branch", "head"))
    def body():
        return read_draft(binding, number, branch, head, read,require_draft=not publication.get("promotion"))["body"]
    before = body()
    parser = runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/pr-metadata.py"))
    for pattern, label, saved in (("TRAIN_BLOCK","train-metadata",metadata),
                                  ("RECORD_BLOCK","train-record",publication["record"])):
        if parser["blocks"](before,parser[pattern],label)[1] != json.loads(read_plan(storage,saved)):
            raise ReviewEvidenceChanged(f"train description has different {label}")
    evidence = {}
    def capture(argv, **options):
        result = run(argv, **options)
        evidence[script_name(argv)] = {
            "exit":result.returncode, "stdout":save_bytes(storage,result.stdout.encode()),
            "stderr":save_bytes(storage,result.stderr.encode())}
        return result
    start = datetime.now(timezone.utc).isoformat()
    candidates = []
    with review_checkout(binding) as source:
        root = source["root"]
        git(root,"fetch","--no-tags","origin",f"refs/pull/{number}/head")
        if git(root,"rev-parse","FETCH_HEAD") != head:
            raise ReviewEvidenceChanged("train head changed before provenance verification")
        report = settle_history(review_provenance(source,number,head,before,run=capture,required=True),
                                json.loads(read_plan(storage,publication["record"])))
        locator = Path(__file__).resolve().parents[1]/"scripts/provenance-locate"
        if os.environ.get("PROVENANCE_LLM_URL") and locator.is_file():
            located = capture([*argv_for(locator),"--pr",str(number),"--json"],cwd=root,env=dict(os.environ,PROCESS_PROJECT_ROOT=root),
                    stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=600)
            if located.returncode==0:
                report_data = json.loads(located.stdout)
                if report_data["pr"]!=number:
                    raise Refused("locator returned evidence for a different train")
                candidates = [dict(id=f'{sentence["id"]}/{index}',sentence=sentence["text"],**span)
                              for sentence in report_data["sentences"] for index,span in enumerate(sentence["candidates"],1)]
        else:
            evidence["provenance-locate"] = {"status":"NOT-RUN","reason":"locator or model endpoint unavailable"}
    if body() != before:
        raise ReviewEvidenceChanged("train description changed during provenance verification")
    if not evidence.get("provenance-check"):
        raise Refused("missing train provenance checker output")
    return dict(pr=number,head=head,branch=branch,body=save_bytes(storage,before.encode()),
                started=start,ended=datetime.now(timezone.utc).isoformat(),commands=evidence,report=report,candidates=candidates)
