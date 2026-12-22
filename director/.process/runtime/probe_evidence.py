"""Interpret independent QA observations against the public probe specified in the plan."""
import json
import re
import subprocess

from .dispatch import Refused


def names(items,*,empty=False):
    return (isinstance(items,list) and (empty or bool(items)) and
            all(isinstance(item,str) and item.strip() for item in items) and len(items)==len(set(items)))


BLOCK="the ```process-probes block of the plan (one JSON list, after the ## Scope section)"


def omitted_probes(prior,probes=()):
    """The recorded probes the revision does not carry, each by id, criterion and public entry, with the block that holds it: what
    the worker adds back (unchanged) to have the revision accepted."""
    kept={(p["id"],p["criterion"]) for p in probes}
    gone=[p for p in prior if (p["id"],p["criterion"]) not in kept]
    left={p["id"] for p in gone}
    moved=[p for p in gone if any(q["id"]==p["id"] for q in probes)]
    said="; ".join(f"{p['id']} (criterion: {p['criterion'][:120]}; entry: {p.get('entry','')[:120]})" for p in gone)
    text=f"the revision omits {len(gone)} required probe{'s' if len(gone)!=1 else ''}: {said}. Put each back, with the same id and criterion, in {BLOCK}"
    if moved:
        text+="; "+", ".join(p["id"] for p in moved)+" is there but under another criterion"
    return text


def required_note(prior):
    """What an assignment says up front about the probes the Task already carries: each one's id, criterion and entry, and the block
    the revision must keep them in, so the first draft includes them."""
    if not prior:
        return ""
    rows="; ".join(f"{p['id']} (criterion: {p['criterion'][:120]}; entry: {p.get('entry','')[:120]})" for p in prior)
    return (f"\nThe plan already carries {len(prior)} required probe{'s' if len(prior)!=1 else ''}: {rows}. Keep each one, with the same "
            f"id and criterion, in {BLOCK}; a draft that drops one is refused.")


def probe_contracts(text,criteria,prior=()):
    marker="```process-probes"
    if marker not in text:
        if prior:
            raise Refused(omitted_probes(prior))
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
        raise Refused(omitted_probes(prior,probes))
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


class ProofRefused(Refused):
    """A refused proof names the field that failed and carries a valid submission for the same action."""
    def __init__(self,detail,assignment,head=None):
        self.example=proof_examples(assignment,head)
        super().__init__(f"proof.json {detail}. A valid proof for this action when the check cannot run here: "
                         +json.dumps(self.example["unavailable"],separators=(",",":"))
                         +" The red and green shape is in the example field of settle-refused.json.")


def proof_examples(assignment,head=None):
    """A valid proof of each shape for this assignment, to show a worker that cannot see the rule."""
    base=dict(assignment=assignment,command="<the exact command that reproduces the check>")
    return dict(unavailable=dict(base,unavailable="<one sentence naming what this worker lacks to run the check>"),
                redGreen=dict(base,red=dict(head="<a failing ancestor commit>",exit=1,observation="<what failed there>"),
                              green=dict(head=head or "<the submitted head>",exit=0,observation="<what passed here>")))


def proof_command(value):
    """The reproduction command as one line, given as text or as an argument list; None when it names nothing."""
    if isinstance(value,list) and value and all(isinstance(part,str) and part.strip() for part in value):
        value=" ".join(value)
    return " ".join(value.split()) if isinstance(value,str) and value.strip() else None


def unavailable_proof(report):
    """Whether the developer reports that the assigned check cannot run in its worker, in place of red and green."""
    return isinstance(report,dict) and "unavailable" in report and not ("red" in report and "green" in report)


def normalized_proof(assignment,report,head=None,action=None):
    """The proof in its documented shape. Harmless variation is accepted: the worker cannot read this rule."""
    def refuse(detail):
        raise ProofRefused(detail,assignment,head)
    if not isinstance(report,dict):
        refuse("must be one JSON object")
    given=report.get("assignment")
    named=(given==assignment or (action is not None and given==action)
           or (isinstance(given,dict) and all(given.get(key)==value for key,value in assignment.items())))
    if not named:
        refuse("field assignment: expected the object in proof-assignment.json, copied unchanged")
    if "check" in report and report["check"]!=assignment["check"]:
        refuse(f"field check: this action is assigned the check {assignment['check']}")
    command=proof_command(report.get("command"))
    if not command:
        refuse("field command: expected the reproduction command as text or as a list of arguments")
    if unavailable_proof(report):
        if not isinstance(report["unavailable"],str) or not report["unavailable"].strip():
            refuse("field unavailable: expected one sentence naming what this worker lacks to run the check")
        return dict(assignment=assignment,command=command,unavailable=" ".join(report["unavailable"].split()))
    for phase in ("red","green"):
        row=report.get(phase)
        if not isinstance(row,dict):
            refuse(f"field {phase}: expected an object with head, exit and observation, or the field unavailable "
                   "in place of red and green")
        if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}",str(row.get("head"))):
            refuse(f"field {phase}.head: expected the full commit that was tested")
        if type(row.get("exit"))!=int or (row["exit"]==0)!=(phase=="green"):
            refuse(f"field {phase}.exit: expected "+("0, the passing run" if phase=="green" else "the nonzero exit of the failing run"))
        if not isinstance(row.get("observation"),str) or not row["observation"].strip():
            refuse(f"field {phase}.observation: expected what the run showed")
    return dict(assignment=assignment,command=command,
                **{phase:{name:report[phase][name] for name in ("head","exit","observation")} for phase in ("red","green")})


def verify_proof(assignment,report,base,head,repository,action=None):
    proof=normalized_proof(assignment,report,head,action)
    def refuse(detail):
        raise ProofRefused(detail,assignment,head)
    if "unavailable" in proof:
        # A check the worker image cannot run is named and carried to the reviewers; it never stops the Task,
        # whether or not the developer also delivered a change.
        return
    red=proof["red"]["head"]
    if proof["green"]["head"]!=head:
        refuse(f"field green.head: expected the submitted head {head}")
    if red==head:
        refuse("field red.head: expected an earlier commit where the check fails, not the submitted head")
    if proof["red"]["observation"]==proof["green"]["observation"]:
        refuse("fields red.observation and green.observation: expected two different observations")
    if subprocess.run(["git","--no-replace-objects","-C",repository,"merge-base","--is-ancestor",red,head],
                      capture_output=True,timeout=30).returncode:
        refuse(f"field red.head: expected an ancestor of the submitted head {head}")
    if assignment["purpose"]=="disposable":
        if head!=base:
            refuse(f"is a disposable proof, which must leave the delivery head at {base}; the submitted head is {head}. "
                   "Submit the unavailable shape when the check cannot be shown without that change")
    else:
        path=assignment["path"]
        diff=subprocess.run(["git","--no-replace-objects","--literal-pathspecs","-C",repository,"diff","--quiet",
                             "--no-ext-diff",base,head,"--",path],capture_output=True,timeout=30)
        exists=subprocess.run(["git","--no-replace-objects","-C",repository,"cat-file","-t",head+":"+path],
                              capture_output=True,timeout=30)
        if diff.returncode!=1 or exists.stdout.strip()!=b"blob":
            refuse(f"is a retained proof, which must change the approved regression file {path} at the submitted head")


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
            raise Refused(f"probe observation for {cell[0]}/{cell[1]} has phase {phase!r} and head {row.get('head')}: "
                          f"a green observation must name the reviewed head {head}, a red one an earlier commit, "
                          "and phase must be red or green")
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


class ProbeRefused(Refused):
    """A refused probe matrix says what is accepted and carries a valid example for the same probe."""
    def __init__(self,detail,contract,head,carried):
        # The file holds both shapes for every probe; the line shows the observation unless the Task carries the check.
        self.example=probe_examples(contract,head,True)
        shown=self.example["unavailable"] if carried else self.example["observed"]
        super().__init__(f"{detail} Accepted for this probe: "+json.dumps({contract["id"]:shown},separators=(",",":"))
                         +" The example field of settle-refused.json holds every accepted shape.")


def probe_examples(contract,head,carried=False):
    """A conclusive observation row for this probe, and the unavailable form when the Task carries the check."""
    row=dict(phase="green",head=head,environment=contract["environments"][0],window=contract["windows"][0],
             fixture="<sha256 of this run's private fixture>",entry=contract["entry"],target=contract["target"],
             postcondition=contract["postcondition"],prerequisites=contract["prerequisites"],actions=contract["actions"],
             teardownActions=[],ownedTarget="<the subject this run owns>",observedTarget="<the subject this run owns>",
             beforeTeardown=True,windowObserved=True,holds=True,observation="<what was measured before teardown>")
    examples=dict(observed=[row])
    if carried:
        examples["unavailable"]=[dict(unavailable="<one sentence naming what this worker lacks to run the probe>")]
    return examples


def unavailable_reason(records):
    """Why a reviewer says the probe cannot run in its worker, or None when it does not say."""
    rows=records if isinstance(records,list) else [records]
    for row in rows:
        if isinstance(row,dict) and isinstance(row.get("unavailable"),str) and row["unavailable"].strip():
            return " ".join(row["unavailable"].split())
    return None


def verify_probes(contracts,reported,head,carried=()):
    """Every approved probe must be observed clean. A check the Task carries as not runnable in the worker image
    may instead be reported unavailable with the reason; a defect that was observed is never excused."""
    if not isinstance(reported,dict) or set(reported)!={row["id"] for row in contracts}:
        raise Refused("retain every approved probe and its observation matrix: the probes field needs exactly the keys "
                      +", ".join(sorted(row["id"] for row in contracts)))
    for row in contracts:
        records=reported[row["id"]]
        excused=row["id"] in carried and unavailable_reason(records)
        try:
            if not isinstance(records,list):
                raise Refused("expected probe attempts in execution order")
            result=assess(row,records,head)
        except Refused:
            if excused:
                continue
            raise
        if result=="clean" or (excused and result!="defect"):
            continue
        if result=="defect":
            raise Refused(f"probe {row['id']} is defect for criterion {row['criterion']}")
        cells=", ".join(f"{env}/{window}" for env in row["environments"] for window in row["windows"])
        detail=(f"probe {row['id']} is inconclusive for criterion {row['criterion']}: each cell ({cells}) needs a green "
                f"observation at head {head} with entry, target, postcondition, prerequisites and actions copied from the "
                "plan's probe, ownedTarget equal to observedTarget, beforeTeardown true, windowObserved true and holds true"
                +(", and a red observation of the defect at an earlier commit." if row["redRequired"] else "."))
        # Said for every probe: a reviewer that cannot make the observation has one answer that ends the turn.
        detail+=(" When this worker cannot run the probe at all, a row with the field unavailable, one sentence naming "
                 "what this worker lacks, is accepted in place of the observation: the Task then carries the check as "
                 "not run, and its delivery review decides the criterion.")
        raise ProbeRefused(detail,row,head,row["id"] in carried)
