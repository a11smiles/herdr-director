"""Capture the exact constituent diffs and verify a principal train review."""
import hashlib
from pathlib import Path
import runpy
import subprocess

from .authority import canonical
from .dispatch import Refused,reserve
from .plans import save_bytes
from .pull_review import review_checkout,ReviewEvidenceChanged
from .tracker import query
from .train_source import git


class PrincipalUnavailable(Refused):
    """The registered principal models are absent or all have a conflict of interest."""


def registered_models(spec):
    models = spec.get("alternateModels",[])
    if not isinstance(models,list) or any(not isinstance(model,str) or not model.strip() for model in models):
        raise Refused("invalid registered alternate principal models")
    found = list(dict.fromkeys(([spec["model"]] if spec.get("model") else [])+models))
    if not found:
        # A registration that names no principal model reviews with the shared defaults for its harness.
        from .settings import shared_settings
        default = shared_settings().get("stageDefaults",{}).get("principal-review",{})
        if spec.get("harness") and spec.get("harness")==default.get("harness"):
            found = list(dict.fromkeys(default.get("models",[])))
    return found


def principal_packet(binding,train,selected,spec,storage,*,read=query):
    metadata_keys={"claude":"claude-code","codex":"codex","copilot":"copilot-cli"}
    if spec.get("harness") not in metadata_keys or spec.get("role")!="principal-security-architect":
        raise Refused("principal review requires the registered principal and its model identity")
    # Read all selected PRs in one GraphQL request. Each field is generated from an integer PR number.
    if not selected or any(type(row["pr"])!=int or row["pr"]<=0 for row in selected):
        raise Refused("invalid principal PR selection")
    aggregate = next((row for row in selected if row["pr"]==train["pr"]),None)
    members = aggregate["members"] if aggregate else selected
    selected_members = {row["pr"]:row for row in selected if row["pr"]!=train["pr"]}
    fields = " ".join("p%d:pullRequest(number:%d){number body headRefOid}"%(r["pr"],r["pr"]) for r in members)
    owner,repo = binding["slug"].split("/")
    document = 'query($owner:String!,$repo:String!){repository(owner:$owner,name:$repo){nameWithOwner '+fields+'}}'
    reply = read(["api","graphql","-f","query="+document,"-f","owner="+owner,"-f","repo="+repo])
    remote = reply["data"]["repository"]
    if reply.get("errors") or remote["nameWithOwner"].casefold()!=binding["slug"].casefold():
        raise Refused("incomplete principal PR attribution")
    tools = runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/pr-metadata.py"))
    rows = []
    authors = set()
    with review_checkout(binding) as source:
        root = source["root"]
        refs = {r["pr"]:r["head"] for r in [*members,train]}
        git(root,"fetch","--atomic","--no-tags","origin",*(f"refs/pull/{pr}/head:refs/process/pull/{pr}" for pr in refs))
        if git(root,"rev-parse","HEAD")!=train["base"] or any(git(root,"rev-parse",f"refs/process/pull/{pr}")!=sha for pr,sha in refs.items()):
            raise ReviewEvidenceChanged("train or selected principal PR changed")
        def patch(base,head):
            diff = subprocess.check_output(["git","--no-replace-objects","-C",root,"diff","--no-ext-diff","--no-textconv",
                                            "--no-color","--binary",base,head,"--"],stderr=subprocess.PIPE,timeout=180)
            return save_bytes(storage,diff)
        for row in members:
            pr,head = row["pr"],row["head"]
            info = remote["p"+str(pr)]
            if (info["number"],info["headRefOid"])!=(pr,head) or git(root,"merge-base",head,train["head"])!=head:
                raise ReviewEvidenceChanged("principal PR is missing from the assembled train")
            _,block = tools["blocks"](info["body"],tools["PR_BLOCK"],"pr-metadata")
            if not block or not isinstance(block.get("agents"),list):
                raise Refused("principal review requires measured PR agent metadata")
            models = [agent["model"] for agent in block["agents"]]
            if any(not isinstance(m,str) or not m.strip() for m in models):
                raise Refused("principal PR attribution has an unidentified model")
            authors.update(model.casefold() for model in models)
            if pr in selected_members:
                rows.append(dict(selected_members[pr],models=models,patch=patch(git(root,"merge-base",train["base"],head),head)))
        extra = {"aggregate":dict(aggregate,base=train["base"],patch=patch(train["base"],train["head"]))} if aggregate else {}
    model = next((m for m in registered_models(spec) if m.casefold() not in authors),None)
    if model is None:
        raise PrincipalUnavailable("no registered independent model for the selected principal PRs")
    harness_name=tools["HARNESS_NAMES"][metadata_keys[spec["harness"]]]
    assessor = tools["agent_id"]({"agent":dict(role=spec["role"],harness=harness_name,model=model)})
    return dict(pr=train["pr"],head=train["head"],base=train["base"],harness=spec["harness"],model=model,assessor=assessor,changes=rows,**extra)


def principal_cause(packet):
    return "principal/"+hashlib.sha256(canonical(packet)).hexdigest()


def admit_principal(state,number,stage,cause,epoch,*,slot,evidence,packet):
    job = state["jobs"][slot]
    prepared = job.get("preparation") or {}
    train = job.get("promotion",{}).get("train") or {}
    if (job["job"]!="train-promotion" or job["state"]=="complete" or stage!="principal-review"
            or prepared.get("next")!="review-principal-evidence" or prepared.get("principalEvidence")!=evidence
            or number!=packet["pr"] or any(train.get(k)!=packet[k] for k in ("pr","head","base")) or cause!=principal_cause(packet)):
        raise Refused("principal review does not match the measured train")
    action = reserve(state,number,stage,cause,epoch,verified_delivery_head=True)
    if "evidence" not in action:
        action.update(slot=slot,pr=number,head=train["head"],evidence=evidence)
    return action


def verify_principal(packet,action,assessment,outcome):
    if (not isinstance(assessment,dict) or set(assessment)!={"pr","head","evidence","results"}
            or any(assessment[k]!=action[k] for k in ("pr","head","evidence")) or outcome!="approved"):
        raise Refused("principal assessment must identify the assigned evidence")
    results = assessment["results"]
    expected = {str(row["pr"]) for row in packet["changes"]}
    if packet.get("aggregate"):
        expected.add(str(packet["pr"]))
    if not isinstance(results,dict) or set(results)!=expected:
        raise Refused("principal assessment must cover exactly the selected PRs")
    for value in results.values():
        if (not isinstance(value,dict) or set(value)!={"assessor","verdict","findings"}
                or value["assessor"]!=packet["assessor"] or value["verdict"] not in ("pass","fail")
                or not isinstance(value["findings"],list) or (value["verdict"]=="fail" and not value["findings"])
                or any(not isinstance(f,dict) or set(f)!={"level","summary"} or f["level"] not in ("R0","R1","R2","R3")
                       or not isinstance(f["summary"],str) or not f["summary"].strip() for f in value["findings"])):
            raise Refused("invalid principal assessor, verdict or risk finding")
