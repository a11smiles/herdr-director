"""Capture the hourly assembly's hosted reads and exact Git refs before running project code."""
from datetime import datetime
from pathlib import Path
import runpy
import hashlib
from types import SimpleNamespace

from .delivery import SHA
from .dispatch import Refused
from .train_source import git
from .tracker import query


def assembly_script():
    return runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/train-assemble.py"))


def file_digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda:file.read(1024*1024),b""):
            digest.update(chunk)
    return digest.hexdigest()


def assembly_inputs(binding,slot,candidates,*,read=query,promotion=None):
    job = "train-promotion" if promotion else "train-build"
    prefix = f'{binding["slug"]}/{job}/'
    if not slot.startswith(prefix):
        raise Refused("train assembly slot belongs to another project")
    at = datetime.fromisoformat(slot[len(prefix):])
    if at.tzinfo is None:
        raise Refused("train assembly slot requires an absolute instant")
    kit = assembly_script()
    cfg = kit["read_config"](binding["project"])
    if promotion:
        local = at.astimezone(cfg.zone)
        branch = cfg.prefix+local.strftime("%Y-%m-%d-%H%M")
        if local.strftime("%H:%M") not in cfg.promotions or promotion["branch"]!=branch:
            raise Refused("promotion rebuild must use its own scheduled train")
    else:
        branch = kit["train_name"](at,cfg)
    pages,cursors = [],set()
    cursor = None
    reader = SimpleNamespace(gh=lambda *args:read(list(args)))
    for _ in range(kit["MAX_PAGES"]):
        page = kit["graphql"](reader,cfg,branch,cursor)
        if page.get("errors"):
            raise Refused("partial GitHub train assembly read")
        pages.append(page)
        cursor = kit["next_cursor"](page)
        if cursor is None:
            break
        if cursor in cursors:
            raise Refused("duplicate train read cursor")
        cursors.add(cursor)
    else:
        raise Refused("train assembly inventory exceeds its configured page bound")
    allowed = {row["pr"]:row for row in candidates}
    # This hourly slot owns only the inventory it captured. A later Ready item belongs to its own slot.
    for page in pages:
        search = page["data"]["prs"]
        search["nodes"] = [pr for pr in search["nodes"] if pr["number"] in allowed
                           and pr["headRefOid"] == allowed[pr["number"]]["head"]]
        for pr in search["nodes"]:
            closing = pr["closingIssuesReferences"]
            closing["nodes"] = [task for task in closing["nodes"] if task["number"] in allowed[pr["number"]]["issues"]]
    prs,prior = kit["read_all"](pages)
    if len(prs)!=len({pr["number"] for pr in prs}):
        raise Refused("duplicate PR in train assembly snapshot")
    selected,_ = kit["select"](prs,cfg)
    packet = dict(branch=branch,pages=pages,prior=prior,prs=[dict(pr=p["number"],head=p["head"]) for p in selected])
    if promotion:
        train = promotion["train"]
        if (not prior or (prior["number"],prior["head"])!=(train["pr"],train["head"])
                or hashlib.sha256(prior["body"].encode()).hexdigest()!=train["body"]):
            raise Refused("promotion rebuild input changed since its hosted readback")
        packet["promotion"] = train
    return packet


def source_bundle(binding,packet,folder):
    root = binding["root"]
    default = "refs/heads/"+binding["branch"]
    branch = "refs/heads/"+packet["branch"]
    git(root,"check-ref-format",branch)
    pulls = {f'refs/pull/{row["pr"]}/head':row["head"] for row in packet["prs"]}
    lines = git(root,"ls-remote","--refs","origin",default,branch,*pulls).splitlines()
    refs = {ref:sha for sha,ref in (line.split("\t") for line in lines)}
    if (default not in refs or not all(SHA.fullmatch(value) for value in refs.values())
            or any(refs.get(key)!=value for key,value in pulls.items())
            or (packet["prior"] and refs.get(branch)!=packet["prior"]["head"])):
        raise Refused("assembly source changed after its hosted read")
    repo = folder/"source.git"
    git(folder,"init","--bare","--template=","--quiet",repo)
    origin = git(root,"remote","get-url","origin")
    git(repo,"fetch","--atomic","--no-tags","--no-write-fetch-head","--",origin,*(ref+":"+ref for ref in refs))
    if any(git(repo,"rev-parse","--verify",ref+"^{commit}")!=sha for ref,sha in refs.items()):
        raise Refused("assembly refs changed during fetch")
    bundle = folder/"input.bundle"
    git(repo,"bundle","create",bundle,*refs)
    return refs,bundle
