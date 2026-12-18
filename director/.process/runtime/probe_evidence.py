"""Interpret independent QA observations against the public probe specified in the plan."""
import json
import re
import subprocess

from .dispatch import Refused


def names(items,*,empty=False):
    return (isinstance(items,list) and (empty or bool(items)) and
            all(isinstance(item,str) and item.strip() for item in items) and len(items)==len(set(items)))


def probe_contracts(text,criteria,prior=()):
    marker="```process-probes"
    if marker not in text:
        if prior:
            raise Refused("the revision omits a required probe")
        return []
    blocks=re.findall(r"^```process-probes[ \t]*\n(.*?)^```[ \t]*$",text,re.M|re.S)
    if len(blocks)!=1:
        raise Refused("expected one complete process-probes block")
    try:
        probes=json.loads(blocks[0])
    except ValueError as error:
        raise Refused("invalid probe contract JSON") from error
    fields={"id","criterion","entry","target","postcondition","windows","environments","prerequisites",
            "actions","teardownActions","redRequired"}
    if not isinstance(probes,list) or not probes:
        raise Refused("expected at least one required probe")
    for item in probes:
        if (not isinstance(item,dict) or set(item)-{"retainedTest","caseCheck","testCommand"}!=fields or item["criterion"] not in criteria
                or not all(isinstance(item[k],str) and item[k].strip() for k in ("id","entry","target","postcondition"))
                or not all(names(item[k]) for k in ("windows","environments"))
                or not all(names(item[k],empty=True) for k in ("actions","teardownActions","prerequisites"))
                or type(item["redRequired"]) is not bool):
            raise Refused("a probe must identify the criterion, public entry, owned target and observation contract")
        if "caseCheck" in item:
            from .case_evidence import validate_case
            validate_case(item["caseCheck"])
        if "testCommand" in item and (not isinstance(item["testCommand"],list) or not 1<=len(item["testCommand"])<=64
                or not all(isinstance(a,str) and a and "\0" not in a and len(a)<=4096 for a in item["testCommand"])):
            raise Refused("QA observation requires the argument vector for the admitted test")
        if "retainedTest" in item:
            from .plans import extract_scope
            retained=item["retainedTest"]
            if (not isinstance(retained,dict) or set(retained)!={"path","requirementQuote"}
                    or not isinstance(retained["requirementQuote"],str) or not retained["requirementQuote"].strip()
                    or retained["requirementQuote"] not in item["criterion"]
                    or retained["path"] not in extract_scope(text,criteria)):
                raise Refused("retained regression needs its written requirement and approved test file")
    if not names([item["id"] for item in probes]):
        raise Refused("probe IDs must be distinct")
    if {(p["id"],p["criterion"]) for p in prior}-{(p["id"],p["criterion"]) for p in probes}:
        raise Refused("the revision omits a required probe or changes its criterion")
    for old in prior:
        if "caseCheck" in old and next(p for p in probes if p["id"]==old["id"]).get("caseCheck")!=old["caseCheck"]:
            raise Refused("the revision changes an established decision predicate")
    return probes


def proof_assignment(task,finding):
    check=finding["proof"]
    assignment=dict(purpose="disposable",criterion=finding["criterion"],check=check)
    for probe in task.get("probeContracts",[]):
        if probe["id"]==check and probe["criterion"]==finding["criterion"] and "retainedTest" in probe:
            assignment.update(purpose="retained",**probe["retainedTest"])
    return assignment


def unavailable_proof(report):
    """Whether the developer reports that the assigned check cannot run in its worker, in place of red and green."""
    return (isinstance(report,dict) and set(report)=={"assignment","command","unavailable"}
            and isinstance(report["unavailable"],str) and bool(report["unavailable"].strip()))


def verify_proof(assignment,report,base,head,repository):
    if unavailable_proof(report):
        # A check the worker image cannot run is named and carried to the reviewers; it never stops the Task.
        if report["assignment"]!=assignment or not isinstance(report["command"],str) or not report["command"].strip():
            raise Refused("proof evidence must identify the assigned check and reproduction command")
        if assignment["purpose"]=="disposable" and head!=base:
            raise Refused("disposable proof must preserve the delivery head")
        return
    if (not isinstance(report,dict) or set(report)!={"assignment","red","green","command"}
            or report["assignment"]!=assignment or not isinstance(report["command"],str) or not report["command"].strip()):
        raise Refused("proof evidence must identify the assigned check and reproduction command")
    for phase in ("red","green"):
        row=report[phase]
        if (not isinstance(row,dict) or set(row)!={"head","exit","observation"} or type(row["exit"])!=int
                or (row["exit"]==0)!=(phase=="green") or not isinstance(row["observation"],str)
                or not row["observation"].strip() or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}",str(row["head"]))):
            raise Refused("proof requires a failing red observation and a passing green observation")
    red=report["red"]["head"]
    if (report["green"]["head"]!=head or red==head or report["red"]["observation"]==report["green"]["observation"]
            or subprocess.run(["git","--no-replace-objects","-C",repository,"merge-base","--is-ancestor",red,head],
                              capture_output=True,timeout=30).returncode):
        raise Refused("red and green must identify the tested source revisions")
    if assignment["purpose"]=="disposable":
        if head!=base:
            raise Refused("disposable proof must preserve the delivery head")
    else:
        path=assignment["path"]
        diff=subprocess.run(["git","--no-replace-objects","--literal-pathspecs","-C",repository,"diff","--quiet",
                             "--no-ext-diff",base,head,"--",path],capture_output=True,timeout=30)
        exists=subprocess.run(["git","--no-replace-objects","-C",repository,"cat-file","-t",head+":"+path],
                              capture_output=True,timeout=30)
        if diff.returncode!=1 or exists.stdout.strip()!=b"blob":
            raise Refused("retained proof requires the changed approved regression file at the submitted head")


def observed(contract,row):
    """Only an owned subject measured before teardown can establish a postcondition."""
    if not isinstance(row,dict):
        return "inconclusive"
    target=row.get("ownedTarget")
    actions=row.get("actions")
    teardown=row.get("teardownActions")
    if (row.get("entry")!=contract["entry"] or row.get("target")!=contract["target"]
            or row.get("postcondition")!=contract["postcondition"]
            or not isinstance(target,str) or not target.strip() or row.get("observedTarget")!=target
            or row.get("prerequisites")!=contract["prerequisites"]
            or actions!=contract["actions"]
            or not names(teardown,empty=True) or not set(teardown)<=set(contract["teardownActions"])
            or row.get("beforeTeardown") is not True or not isinstance(row.get("observation"),str) or not row["observation"].strip()
            or not re.fullmatch(r"[0-9a-f]{64}",str(row.get("fixture","")))
            or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})",str(row.get("head","")))):
        return "inconclusive"
    if row.get("holds") is False:
        return "defect"
    if row.get("holds") is True and row.get("windowObserved") is True:
        return "clean"
    return "inconclusive"


def assess(contract,rows,head):
    required={(env,window) for env in contract["environments"] for window in contract["windows"]}
    clean=set()
    defects=set()
    red=set()
    green=set()
    missing=set()
    attempts=set()
    for row in rows:
        if not isinstance(row,dict):
            raise Refused("expected an individual probe observation")
        cell=(row.get("environment"),row.get("window"))
        if not all(isinstance(value,str) for value in cell) or cell not in required:
            raise Refused("probe environment or window differs from the approved contract")
        phase=row.get("phase")
        if phase not in {"red","green"} or (row.get("head")==head)!=(phase=="green"):
            raise Refused("probe observation belongs to another candidate or phase")
        if not isinstance(row.get("fixture"),str) or not isinstance(row.get("head"),str):
            raise Refused("missing probe fixture or source revision")
        comparison=(*cell,row["fixture"])
        identity=(phase,row.get("head"),comparison)
        if identity in attempts:
            raise Refused("repeat of an unchanged probe fixture")
        attempts.add(identity)
        result=observed(contract,row)
        if phase=="red":
            if result=="defect" and row.get("windowObserved") is True:
                red.add(comparison)
        elif result=="defect":
            defects.add(cell)
        elif result=="clean":
            clean.add(cell)
            green.add(comparison)
        else:
            missing.add(cell)
    if defects:
        return "defect"
    if required-clean or missing or red-green:
        return "inconclusive"
    if contract["redRequired"] and {env for env,_,_ in red}!=set(contract["environments"]):
        return "inconclusive"
    return "clean"


def verify_probes(contracts,reported,head):
    if not isinstance(reported,dict) or set(reported)!={row["id"] for row in contracts}:
        raise Refused("retain every approved probe and its observation matrix")
    for row in contracts:
        records=reported[row["id"]]
        if not isinstance(records,list):
            raise Refused("expected probe attempts in execution order")
        result=assess(row,records,head)
        if result!="clean":
            raise Refused(f"probe {row['id']} is {result} for criterion {row['criterion']}")
