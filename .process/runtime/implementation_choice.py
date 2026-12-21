"""Construct an implementation case from a worker proposal and independently read project evidence."""
import hashlib
import json
from pathlib import Path, PurePosixPath
import subprocess
import time

from .alerts import queue_question
from .authority import canonical
from .dispatch import Refused,BudgetExhausted,worker_task
from .directions import applicable,effective
from .governor import decide_case, governor_target, read_case
from . import choice_ruling
from .incidental import signed_report
from .plans import read_plan,extract_scope
from .worker_receipts import source_for,action_area,publish_grant_reply


def owner_readback(cfg,state,reply):
    key=reply.get("question")
    question=state.get("questions",{}).get(key,{})
    if question.get("state")!="answered" or question.get("issue")!=reply["issue"]:
        return None
    root=Path(cfg["witness"]).with_suffix(".alerts")
    details=json.loads(read_plan(root,question["details"]))
    evidence=hashlib.sha256(details["evidence"].encode()).hexdigest()
    expected=hashlib.sha256(canonical([cfg["project"],reply["issue"],details["action"],evidence])).hexdigest()
    if key!=expected or reply["action"]!=details["action"]:
        raise Refused("owner answer differs from the original implementation choice")
    answer=read_plan(root,question["answer"]).decode()
    task=worker_task(state,reply["issue"],reply["receipt"])
    if task.get("active")!=reply["receipt"] or not set(details["criteria"])<=set(task["criteria"]):
        return None
    resolution=dict(reply,route="owner-direction",direction=answer,criteria=details["criteria"],
                    answer=question["answer"],authority="product-owner")
    if answer in details["options"] and not answer.startswith("measure-"):
        resolution.update(route="implement",choice=answer,criterion=details["criteria"][0],
                          nextActor=cfg["targets"][state["actions"][reply["receipt"]]["stage"]]["role"],
                          closure="Verify the assigned written criterion through its required delivery gates.")
    return resolution


OPTIONS,OPTION_LENGTH=(2,4),300


class Malformed(Refused):
    """A proposal the worker can correct: the reply says what is wrong with it."""


def proposal_problem(criterion,options,criteria):
    """Why this criterion and these options make no implementation choice, in words the worker can act on, or None.
    `process-worker choice` applies the same limits before it signs the request."""
    if criterion not in criteria:
        return "the criterion is not one of this Task's written criteria, copied exactly"
    if not isinstance(options,list) or not OPTIONS[0]<=len(options)<=OPTIONS[1]:
        return f"a choice has {OPTIONS[0]} to {OPTIONS[1]} options"
    for number,value in enumerate(options,1):
        if not isinstance(value,str) or not value or value.strip()!=value:
            return f"option {number} must be text with no space at either end"
        if len(value)>OPTION_LENGTH:
            return f"option {number} has {len(value)} characters and the limit is {OPTION_LENGTH}: state it more briefly"
    if len(set(options))!=len(options):
        return "the options must differ from one another"
    return None


def choice_packet(cfg,state,action,proposal):
    issue=action["issue"]
    task=worker_task(state,issue,action["id"])
    scoped={"criterion","options"}
    check_fields={"checkPath","onPass","onFail"}
    if not isinstance(proposal,dict) or set(proposal) not in (scoped,scoped|check_fields):
        raise Refused("use only the typed implementation choice fields")
    criterion=proposal["criterion"]
    options=proposal["options"]
    problem=proposal_problem(criterion,options,task["criteria"])
    if problem:
        raise Malformed(problem)
    source=dict(revision=action["inputHead"]) if action.get("repairPr") else source_for(cfg,state,issue)
    facts=dict(criterion=criterion,revision=source["revision"],stage=action["stage"])
    directions=effective(cfg,state,issue,"implementation/"+action["id"])
    if directions:
        facts["ownerDirections"]=directions
    plan=None
    if action.get("plan"):
        plan=read_plan(Path(cfg["witness"]).with_suffix(".plans"),action["plan"]).decode()
        facts["planDigest"]=action["plan"]
        if len(plan.encode())<=16384:
            facts["plan"]=plan
    spec={}
    if "checkPath" in proposal:
        path=proposal["checkPath"]
        if (not isinstance(path,str) or not plan or path not in extract_scope(plan,task["criteria"])
                or PurePosixPath(path).name!="heavy-lock.py" or len(options)!=2
                or {proposal["onPass"],proposal["onFail"]}!=set(options)):
            raise Refused("registered check needs the scoped source and both proposed outcomes")
        git=["git","--no-replace-objects","-C",source["repository"]]
        entry=subprocess.run([*git,"--literal-pathspecs","ls-tree","-z",source["revision"],"--",path],
                             check=True,capture_output=True,timeout=30).stdout
        meta,sep,name=entry.partition(b"\t")
        fields=meta.split()
        if (not sep or name!=path.encode()+b"\0" or len(fields)!=3 or fields[0] not in (b"100644",b"100755")
                or fields[1]!=b"blob"):
            raise Refused("registered check needs the regular source blob at the assigned revision")
        oid=fields[2].decode("ascii")
        size=int(subprocess.check_output([*git,"cat-file","-s",oid],timeout=30))
        if not 0<size<=2**20:
            raise Refused("registered check source exceeds its measurement limit")
        blob=subprocess.check_output([*git,"cat-file","blob",oid],timeout=30)
        digest=hashlib.sha256(blob).hexdigest()
        spec["conditional"]=dict(check="nested-signal-exit",subject=digest,
                                 branches={"pass":proposal["onPass"],"fail":proposal["onFail"]})
        facts["registeredCheck"]=dict(path=path,source=digest,
            behavior=("The registered check runs the nested-handler, signal-order, single-cleanup and exit-code tests "
                      "on both Python runtimes, including reentry before the outer handler records its signal."),
            impact=("Running the check uses disposable local fixtures. It changes no project files or deployment. "
                    "A failed check returns the scoped correction to the assigned developer for verification."))
        options=["measure-nested-signal-exit",*options]
    evidence=json.dumps(facts,sort_keys=True)
    return dict(project=state["project"],issue=issue,action="implementation/"+action["id"],risk="unknown",
                category="implementation",criteria=[criterion],options=options,evidence=evidence,
                nextActors=[cfg["targets"][action["stage"]]["role"]],measurement=hashlib.sha256(evidence.encode()).hexdigest(),**spec)


def handle_choices(cfg,store,authority,evaluate):
    _,snapshot=store.read()
    if not snapshot or (snapshot.get("owner") or {}).get("machine")!=cfg["machine"]:
        return
    active_workers = {t["active"] for t in snapshot.get("tasks",{}).values() if t.get("active")}
    active_workers.update(a["id"] for a in snapshot["actions"].values()
                          if a.get("repairPr") and a["status"] == "acknowledged" and a["epoch"] == snapshot["epoch"])
    for active in sorted(active_workers):
        area=action_area(cfg,active)
        for path in sorted((area/"outbox").glob("choice-*.json")):
            reply=area/"grant"/path.name
            _,state=store.read()
            direction_ids=[r["id"] for r in applicable(state,state["actions"][active]["issue"],"implementation/"+active)]
            again=False
            if reply.is_file():
                previous=json.loads(reply.read_bytes())
                if previous.get("directions",[])==direction_ids:
                    if previous.get("route")=="owner" and previous.get("question"):
                        if state["owner"]==snapshot["owner"] and state["epoch"]==snapshot["epoch"]:
                            resolved=owner_readback(cfg,state,previous)
                            if resolved:
                                publish_grant_reply(reply,resolved)
                            # An Alert that asks the owner an engineering choice, opened before the Governor ruled
                            # such choices, is still unanswered: the choice is ruled now and the Alert withdrawn.
                            again=(not resolved and not previous.get("product")
                                   and state.get("questions",{}).get(previous["question"],{}).get("state")!="answered")
                    if not again:
                        continue
            action=state["actions"][active]
            if (state["owner"]!=snapshot["owner"] or state["epoch"]!=action["epoch"]
                    or worker_task(state,action["issue"],active).get("active")!=active):
                break
            if action["status"]!="acknowledged":
                continue
            try:
                request,digest,raw=signed_report(area,active,path,"choice")
                expected=dict(schema=1,operation="choice",project=state["project"],epoch=state["epoch"],
                              issue=action["issue"],stage=action["stage"],cause=active,target=digest)
                if (type(request.get("expires")) is not int or (request["expires"]<=time.time() and not again)
                        or request!=dict(expected,expires=request["expires"])):
                    raise Refused("choice does not match the current worker grant")
                packet=choice_packet(cfg,state,action,json.loads(raw))
                prior=state.get("governorMeasurements",{}).get(str(action["issue"])+"/"+packet["measurement"])
                cached=None
                if prior and state["actions"][prior].get("workerReceipt"):
                    original=state["actions"][prior]
                    replay=dict(packet,action="implementation/"+original["workerReceipt"])
                    if hashlib.sha256(canonical(replay)).hexdigest()==original["cause"]:
                        packet=replay
                        if original["workerReceipt"]!=active:
                            cached=original["cause"]
                try:
                    if cached:
                        result=read_case(state,cached,cfg["governorEvidence"],authority)
                        if result["route"]=="await-evidence":
                            result=decide_case(store,cfg["machine"],state["epoch"],packet,authority,
                                               cfg["governorEvidence"],evaluate,successor=active)
                    else:
                        result=decide_case(store,cfg["machine"],state["epoch"],packet,authority,cfg["governorEvidence"],evaluate,
                                           target=governor_target(cfg))
                except BudgetExhausted:
                    result=dict(route="owner",reason="Governor stage budget exhausted")
                if result["route"]=="await-evidence":
                    continue
                first=packet
                if result["route"]=="owner":
                    # No route came of the first reading: the Governor rules the choice, and the owner is asked only
                    # for a difference in what a written criterion delivers.
                    case=choice_ruling.packet(packet,worker_task(state,action["issue"],active),
                                              read_plan(Path(cfg["witness"]).with_suffix(".plans"),action["plan"]).decode()
                                              if action.get("plan") else None)
                    result=choice_ruling.outcome(case,choice_ruling.decide(cfg,store,state["epoch"],authority,evaluate,case))
                    if result["route"]=="await-evidence":
                        continue
                    packet=choice_ruling.owner_packet(case)
                _,current=store.read()
                if (current["owner"]!=state["owner"] or current["epoch"]!=state["epoch"]
                        or worker_task(current,action["issue"],active).get("active")!=active or
                        direction_ids!=[r["id"] for r in applicable(current,action["issue"],"implementation/"+active)]):
                    break
                question=queue_question(cfg,store,state["epoch"],packet,result)
                if packet is not first:
                    choice_ruling.record(store,state["epoch"],action["issue"],result,question,int(time.time()),request=digest)
                if question:
                    referral=dict(result,question=question,action=packet["action"],issue=action["issue"],receipt=active)
                    result=owner_readback(cfg,current,referral) or referral
            except Malformed as error:
                if again:
                    continue
                result=dict(route="refused",reason=f"The proposal was refused: {error}.")
            except (Refused,ValueError,KeyError,TypeError):
                if again:
                    # The earlier reply stands until the choice can be ruled.
                    continue
                result=dict(route="refused",reason="The request could not be verified against the current task and grant.")
            if direction_ids:
                result=dict(result,directions=direction_ids)
            publish_grant_reply(reply,dict(result,receipt=active,issue=action["issue"]))
