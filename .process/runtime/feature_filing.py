"""Bind missing Feature work to a settled analyst decision and native issue placement."""
import json
from pathlib import Path
import subprocess
import tempfile

from .debt_filing import criterion_of,file_native,filing_child,requirement_children,reserve_requirement
from .dispatch import Refused
from .feature_review import feature_packet,verify_feature
from .journal import Conflict
from .issue_ownership import check_ownership
from .plans import read_plan
from .pull_review import review_checkout
from .requirement_context import requirement_context
from .task_create import creation_inputs,create_remote
from .task_links import owned_state,requirement_lock


class FeatureScopeChanged(Refused):
    """Feature ownership changed outside its signed filing batch."""


def feature_decision(cfg,store,binding,receipt,enabled):
    _,state=owned_state(cfg,store,binding,enabled)
    action=state["actions"].get(receipt,{})
    feature=action.get("issue")
    def guard(live):
        if (action.get("planningSubject")!="feature" or action.get("status")!="settled" or
                action.get("disposition")!="approved" or live["epoch"]!=state["epoch"] or live.get("retirement")
                or live["stages"].get(f"{feature}/requirement-review",[])[-1:]!=[receipt]):
            raise Refused("planned Requirement needs the current settled Feature assessment")
    guard(state)
    archive=Path(cfg["witness"]).with_suffix(".requirement-evidence")
    packet=json.loads(read_plan(archive,action["evidence"]))
    report=json.loads(read_plan(archive,action["assessment"]))
    verify_feature(packet,action,report,"approved")
    return packet,report.get("newRequirements",[]),guard


def native_placement(binding,spec):
    with review_checkout(binding) as source,tempfile.TemporaryDirectory() as tmp:
        root=Path(source["root"])
        writer=(root/source["project"]["scripts"]["newIssue"]).resolve(strict=True)
        if not writer.is_relative_to(root):
            raise Refused("Requirement placement requires the registered issue writer")
        body=Path(tmp)/"requirement.md"
        body.write_text(spec["body"])
        args=[writer,"--check-requirement-placement",spec["title"],body,"Todo","--kind","Requirement",
              "--milestone",spec["milestone"],"--parent",str(spec["feature"]),"--tasks",str(spec["tasks"])]
        for label in spec["labels"]:
            args.extend(["--label",label])
        run=subprocess.run(args,cwd=root,text=True,capture_output=True,stdin=subprocess.DEVNULL,timeout=300)
        if run.returncode:
            raise Refused("registered writer could not reproduce Requirement placement")
        return json.loads(run.stdout)["iteration"]


def feature_ownership(packet,proposals,fresh):
    for key in ("repository","feature","statements","scope","filing","questions","decisionOwner"):
        if packet.get(key)!=fresh.get(key):
            raise FeatureScopeChanged("Feature changed since the signed filing proposal")
    baseline={r["number"]:r for r in packet["requirements"]}
    current={r["number"]:r for r in fresh["requirements"]}
    if any(current.get(n)!=r for n,r in baseline.items()):
        raise FeatureScopeChanged("existing native Requirement scope changed before filing")
    allowed={criterion_of(p["body"]):p for p in proposals}
    found={}
    for n in current.keys()-baseline.keys():
        row=current[n]
        criterion=" ".join(row["criteria"][0].split()) if len(row["criteria"])==1 else None
        if criterion not in allowed or criterion in found:
            raise FeatureScopeChanged("new native ownership differs from the signed Feature proposal")
        found[criterion]=n
    return found


def open_planned_requirement(cfg,store,binding,receipt,proposal,enabled,*,observe=feature_packet,placement=native_placement,
                             children=requirement_children,prepare=creation_inputs,send=create_remote,observe_requirement=requirement_context):
    _,state=owned_state(cfg,store,binding,enabled)
    if not state["actions"].get(receipt,{}).get("planningSubject"):
        from .requirement_split import signed_siblings
        from .debt_filing import sibling_criteria
        context,scopes,guard=signed_siblings(cfg,store,binding,receipt,enabled,observe_requirement)
        rows=[r for r in scopes if r["existing"] is None and r["title"]==proposal.get("title") and r["body"]==proposal.get("body")]
        if len(rows)!=1 or set(proposal)!={"feature","title","body","labels","tasks","iteration","milestone"}:
            raise Refused("native Requirement is outside the signed sibling partition")
        if placement(binding,proposal)!=proposal["iteration"]:
            raise Refused("sibling Requirement placement differs from the native rule")
        row=rows[0]
        spec=dict(context["filing"],feature=context["feature"]["number"],requirement=row,tasks=row["tasks"])
        return reserve_requirement(cfg,store,binding,receipt,proposal,enabled,spec,children,prepare,send,planning=True,
                                   guard=guard,identify=sibling_criteria)
    packet,proposals,guard=feature_decision(cfg,store,binding,receipt,enabled)
    feature_ownership(packet,proposals,observe(binding,packet["feature"],packet["revision"]))
    rows=[r for r in proposals if r["title"]==proposal.get("title") and r["body"]==proposal.get("body")]
    if len(rows)!=1:
        raise Refused("native Requirement is outside the signed Feature proposal")
    if set(proposal)!={"feature","title","body","labels","tasks","iteration","milestone"}:
        raise Refused("unexpected native Requirement fields")
    if placement(binding,proposal)!=proposal["iteration"]:
        raise Refused("planned Requirement placement differs from the native rule")
    row=rows[0]
    spec=dict(packet["filing"],feature=packet["feature"],requirement=row,tasks=row["tasks"])
    return reserve_requirement(cfg,store,binding,receipt,proposal,enabled,spec,children,prepare,send,planning=True,guard=guard)


def file_feature_scope(cfg,store,binding,receipt,enabled,**adapters):
    packet,_,_=feature_decision(cfg,store,binding,receipt,enabled)
    with requirement_lock(cfg,f"planning-{packet['feature']}"):
        return run_feature_batch(cfg,store,binding,receipt,enabled,**adapters)


def run_feature_batch(cfg,store,binding,receipt,enabled,*,observe=feature_packet,checkout=review_checkout,
                      write=file_native,child=filing_child,ownership=check_ownership):
    packet,proposals,guard=feature_decision(cfg,store,binding,receipt,enabled)
    feature=packet["feature"]
    if not proposals:
        return []
    def live():
        tip,state=owned_state(cfg,store,binding,enabled)
        guard(state)
        return tip,state
    def inventory():
        return feature_ownership(packet,proposals,observe(binding,feature,packet["revision"]))
    def save(status,position=None,numbers=None):
        for _ in range(8):
            tip,state=live()
            entries=state.setdefault("featureFilings",{})
            old=entries.get(str(feature),{})
            if old.get("receipt")==receipt and old.get("status")=="complete":
                return old
            row=dict(receipt=receipt,status=status,position=position,numbers=numbers or [])
            if row==old:
                return row
            entries[str(feature)]=row
            try:
                store.append(tip,state)
                return row
            except Conflict:
                continue
        raise Conflict("Feature filing awaits journal reconciliation")
    def materialize(task,n):
        return dict(task,body=task["body"].replace("#{{requirement}}",f"#{n}"))
    _,state=live()
    last=state.get("featureFilings",{}).get(str(feature),{})
    if last.get("receipt")==receipt and last["status"]=="complete":
        return last["numbers"]
    interrupted=last.get("position") if last.get("receipt")==receipt else None
    found=inventory()
    with checkout(binding) as source:
        for row in proposals:
            spec=dict(packet["filing"],tasks=row["tasks"])
            if criterion_of(row["body"]) not in found:
                ownership(binding,"Requirement",feature,row)
                for task in row["tasks"]:
                    ownership(binding,"Task",None,task)
            write(source,receipt,spec,"Requirement",feature,row,planning=True,check_only=True)
            # Template validation is local. Native placement runs only with the resolved parent.
            for task in row["tasks"]:
                write(source,receipt,spec,"Task",feature,materialize(task,feature),planning=True,check_only=True)
        save("pending",interrupted)
        result=[]
        for i,row in enumerate(proposals):
            criterion=criterion_of(row["body"])
            found=inventory()
            n=found.get(criterion)
            req_position=["requirement",i]
            spec=dict(packet["filing"],tasks=row["tasks"])
            if n is None or interrupted==req_position:
                save("pending",req_position)
                n=write(source,receipt,spec,"Requirement",feature,row,planning=True)
                if inventory().get(criterion)!=n:
                    raise Refused("missing native Requirement receipt under its Feature")
            _,state=live()
            owned=any(r.get("number")==n and r.get("finding")==receipt and not r.get("adopted")
                      for r in state.get("plannedRequirements",{}).values())
            children=[]
            if owned:
                for j,template in enumerate(row["tasks"]):
                    inventory()
                    task=materialize(template,n)
                    target=child(binding,n,task["body"])
                    position=["task",i,j]
                    if target is None or interrupted==position:
                        if target is None:
                            ownership(binding,"Task",n,task)
                        save("pending",position)
                        target=write(source,receipt,spec,"Task",n,task,planning=True,recover=interrupted==position)
                        if child(binding,n,task["body"])!=target:
                            raise Refused("missing native Task receipt under its new Requirement")
                    children.append(target)
            result.append(dict(requirement=n,tasks=children,reused=not owned))
        inventory()
        return save("complete",numbers=result)["numbers"]
