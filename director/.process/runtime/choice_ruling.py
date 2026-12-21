"""The Governor rules an implementation choice its first reading could not settle.

A choice between engineering routes that all meet the written criteria is no decision of the product owner. When the
first reading of a developer's proposal ends without a route, the Governor is asked once more, as a ruling: it picks
the option that meets the criterion and, among several, the one that rests on no behaviour nobody has verified. The
owner is asked only when the options differ in what a written criterion delivers, and the Alert then says which
criterion and how. With no ruling at all the approved plan stands and nobody is asked."""
import hashlib
import json

from .dispatch import BudgetExhausted,Refused
from .journal import Conflict
from .process_text import citation

OWNER="ask-the-owner-a-product-difference"
KIND="choice"
PLAN_STANDS="plan-stands"
EXCERPT=12000
RULE=("A developer proposed these options for one written criterion and the first reading did not settle them. Rule on "
      "it: an engineering choice is nobody else's to make. Choose the option that meets the written criterion. When "
      "more than one meets it, choose the one that does not rest on behaviour that nobody has verified, even when it "
      "changes a step of the approved plan; closure then states exactly what the developer does, and names the planned "
      "step it replaces when there is one. Choose "+OWNER+" only when the options differ in what a written criterion "
      "delivers to the people it is written for; closure then names that criterion and states the difference. That an "
      "option is unverified, costs more work or changes the plan is no such difference. Quote decidingEvidence from the "
      "text of an option, a criterion or the plan.")


def proposed(first):
    """The developer's own options of the first packet, without the registered measurement it may carry."""
    return [option for option in first["options"] if not option.startswith("measure-")]


def packet(first,task,plan):
    """The ruling case for the choice of `first`: the same action, the options and criteria in the evidence so that
    they can be quoted, and a known risk, since a ruling among routes that meet the criteria classifies nothing."""
    facts=dict(json.loads(first["evidence"]),question=RULE,options=proposed(first),writtenCriteria=list(task["criteria"]))
    facts.pop("registeredCheck",None)
    if plan and "plan" not in facts:
        facts["planBeginning"]=plan[:EXCERPT]
    evidence=json.dumps(facts,sort_keys=True,ensure_ascii=False)
    case={key:first[key] for key in ("project","issue","action","category","criteria","nextActors")}
    return dict(case,risk="medium",options=[*proposed(first),OWNER],evidence=evidence,
                measurement=hashlib.sha256(evidence.encode()).hexdigest())


def decide(cfg,store,epoch,authority,evaluate,case,*,decide_case=None,grant=None):
    """One Governor turn on the ruling case. A Governor whose turns are spent gets the one turn of a kind of decision
    this Task never had (stop_rulings.grant_kind)."""
    from .governor import decide_case as settle,governor_target
    from .stop_rulings import NO_TURNS,grant_kind
    run=lambda:(decide_case or settle)(store,cfg["machine"],epoch,case,authority,cfg["governorEvidence"],evaluate,
                                       target=governor_target(cfg))
    try:
        return run()
    except BudgetExhausted:
        if (grant or grant_kind)(store,epoch,case["issue"],KIND):
            try:
                return run()
            except BudgetExhausted:
                pass
        return dict(route="owner",reason=NO_TURNS)


def outcome(case,result):
    """What the developer is told and whether the owner is asked: the ruled option, a product difference for the
    owner with its criterion and the difference, or the approved plan when no ruling came."""
    if result.get("route")=="await-evidence":
        return result
    if result.get("route")=="implement" and result.get("choice")==OWNER:
        difference=" ".join(str(result["closure"]).split())
        return dict(route="owner",product=True,action=case["action"],criterion=result["criterion"],difference=difference,
                    reason=(f"the options differ in what a written criterion delivers. Criterion: {result['criterion']} "
                            f"Difference: {difference}"))
    if result.get("route")=="implement":
        return dict(result,ruledBy="governor")
    why=result.get("reason") or "the Governor could not decide from the evidence"
    return dict(route=PLAN_STANDS,action=case["action"],
                reason=(f"The Governor gave no ruling on this choice ({why}). Nobody else is asked: the approved plan "
                        "stands. Follow its step, or settle the turn as referred with what stops you."))


def owner_packet(case):
    """The case as its owner is asked it: the developer's options only."""
    return dict(case,options=[option for option in case["options"] if option!=OWNER])


def record(store,epoch,issue,result,question,now,request=None):
    """Keep the outcome on the Task: an Alert of this choice that is not the product Question is withdrawn, and a
    ruled option is an amendment of the approved plan that every later turn of the Task is told."""
    from .dispatch import check_epoch
    for _ in range(8):
        tip,state=store.read()
        check_epoch(state,epoch)
        task=state.get("tasks",{}).get(str(issue)) or state.get("migrationInventory",{}).get(str(issue))
        if not task:
            return False
        task.setdefault("choiceRuled",{})[result["action"]]=dict(route=result["route"],question=question,at=now)
        if result["route"]=="implement":
            task.setdefault("planAmendments",[]).append(dict(
                case=result["action"],criterion=result["criterion"],choice=result["choice"],
                statement=" ".join(str(result["closure"]).split()),plan=task.get("approvedPlan"),at=now,
                **({"request":request} if request else {})))
        try:
            store.append(tip,state)
            return True
        except Conflict:
            continue
    raise Conflict("choice ruling needs journal reconciliation")


def stale(state,rec,details):
    """An Alert about an implementation choice is withdrawn once the choice was ruled, unless it is the Question that
    ruling put to the owner, and once the turn that asked has ended: an answer reaches only that turn."""
    action=str(details.get("action"))
    if not action.startswith("implementation/"):
        return False
    asking=state.get("actions",{}).get(action.removeprefix("implementation/"))
    if asking is not None and asking.get("status")!="acknowledged":
        return True
    task=state.get("tasks",{}).get(str(rec["issue"])) or state.get("migrationInventory",{}).get(str(rec["issue"])) or {}
    ruled=(task.get("choiceRuled") or {}).get(action)
    if not ruled:
        return False
    asked=state.get("questions",{}).get(ruled.get("question") or "") or {}
    return asked.get("details")!=rec.get("details")


def brief(task):
    """What every turn of a Task is told about the Governor's rulings that amended its approved plan."""
    rows=[row for row in task.get("planAmendments",[]) if row.get("plan")==task.get("approvedPlan")]
    if not rows:
        return ""
    return ("\nThe Governor ruled on an implementation choice of this Task, and each ruling amends the approved plan: "
            "where a step of the plan differs, the ruling governs, and work that follows it conforms to the plan. "
            +"To cite a ruling in a pull request description write \"Governor ruling <id>\" with the id named here: no other hash, "
              "request number or digest is recorded for it. "
            +" ".join(f"For the criterion {json.dumps(row['criterion'])} the developer takes this option: "
                       f"{json.dumps(row['choice'])}. {row['statement']} (Governor ruling {citation(row.get('case'))})" for row in rows))


def backfill_requests(cfg,store,snapshot,enabled):
    """Record on each ruled implementation choice the digest of the signed proposal it answered, where the ruling was recorded
    before the digest was: the one signed choice proposal in the outbox of the turn that asked, made for this Task and this
    turn, is the one the ruling answered. A turn with none or several is left as it is (the match would not be unambiguous).
    True when a journal write was made."""
    from .incidental import signed_report
    from .owner_stop import _write
    from .worker_receipts import action_area
    changed=False
    for key,task in snapshot.get("tasks",{}).items():
        found={}
        for row in task.get("planAmendments") or []:
            case=str(row.get("case"))
            if row.get("request") or not case.startswith("implementation/"):
                continue
            receipt=case.removeprefix("implementation/")
            proposals=[]
            try:
                area=action_area(cfg,receipt)
                for path in sorted((area/"outbox").glob("choice-*.json")):
                    request,digest,_=signed_report(area,receipt,path,"choice")
                    if request.get("cause")==receipt and request.get("issue")==int(key) and request.get("operation")=="choice":
                        proposals.append(digest)
            except (OSError,KeyError,TypeError,ValueError,Refused):
                continue
            if len(proposals)==1:
                found[case]=proposals[0]
        if not found:
            continue

        def change(state,live,found=found):
            for row in live.get("planAmendments") or []:
                if row.get("case") in found and not row.get("request"):
                    row["request"]=found[row["case"]]

        if _write(store,snapshot,enabled,key,task,change):
            changed=True
    return changed
