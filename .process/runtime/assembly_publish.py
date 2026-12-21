"""Publish a verified build through the established draft train writer and confirm its hosted record."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import runpy
import shlex
import subprocess
import tempfile

from .authority import canonical
from .assembly_source import file_digest
from .dispatch import Refused
from .plans import read_plan,save_bytes
from .pull_review import review_checkout
from .train_source import git
from .tracker import query
from .launch_argv import argv_for


class Stale(Refused):
    """The default branch or a member moved after the train was assembled: the assembly is made again."""


def build_record(assembly,build,at):
    record = assembly["record"]
    if (not record["included"] or not build["passed"] or not build["checks"]
            or (record["base"],record["head"])!=(build["base"],build["head"])
            or any(check["exit"]!=0 for check in build["checks"])):
        raise Refused("draft publication requires confirmed green checks for the assembled train")
    commands = [dict(cmd=shlex.join(check["command"]),exit=check["exit"],seconds=check["seconds"],log=check["log"])
                for check in build["checks"]]
    run = dict(run=assembly["run"],at=at,kind="build",head=record["head"],result="PASS",commands=commands)
    return dict(record,runs=[*record["runs"],run])


def append_build_drops(record,saved,run,at):
    drops = list(record["dropped"])
    for row in saved.get("buildDrops",{}).values():
        identity = (row["pr"],row["head"],run)
        if not any((r["pr"],r["head"],r["run"])==identity for r in drops):
            drops.append(dict(pr=row["pr"],head=row["head"],reason="build",files=[],against_pr=None,run=run,at=at))
    return dict(record,dropped=drops)


def drop_arguments(saved,storage,directory):
    args = []
    for row in saved.get("buildDrops",{}).values():
        read_plan(storage,row["log"])  # Check the bound log before it is quoted on the Task.
        path = directory/f'build-evidence-{row["pr"]}.json'
        path.write_bytes(canonical(dict(check=shlex.join(row["command"]),log=str(storage/row["log"]))))
        args.extend(["--build-evidence",f'{row["pr"]}={path}'])
    return args


def check_drop_heads(binding,record,run):
    expected = {f'refs/pull/{r["pr"]}/head':r["head"] for r in record["dropped"] if r["run"]==run and r["reason"] in {"conflict","build"}}
    if expected:
        lines = git(binding["root"],"ls-remote","--refs","origin",*expected).splitlines()
        if {ref:sha for sha,ref in (line.split("\t") for line in lines)}!=expected:
            raise Refused("a dropped PR changed before publication")


def verify_drop_receipts(record,run,receipt,saved):
    expected = {(row["pr"],row["reason"]) for row in record["dropped"]
                if row["run"]==run and row["reason"] in {"build","conflict"}}
    confirmed = set()
    for row in receipt["dropped"]:
        identity = (row["pr"],row["reason"])
        measured = saved.get("buildDrops",{}).get(str(row["pr"]))
        if (row["result"] not in {"commented","already done"} or type(row["issue"])!=int or row["issue"]<1
                or identity in confirmed or (measured and row["issue"]!=measured["issue"])):
            raise Refused("train writer did not confirm the expected dropped issue")
        confirmed.add(identity)
    if confirmed!=expected:
        raise Refused("train writer did not account for every dropped PR")


def publish_empty(binding,saved,storage,at,lock):
    assembly = json.loads(read_plan(storage,saved["assembly"]))
    original = assembly["record"]
    empty = dict(original,head=original["base"],included=[])
    record = append_build_drops(empty,saved,assembly["run"],at)
    check_drop_heads(binding,record,assembly["run"])
    selected = [r for r in record["dropped"] if r["run"]==assembly["run"] and r["reason"] in {"conflict","build"}]
    if not selected:
        return save_bytes(storage,canonical(record))
    tool = Path(__file__).resolve().parents[1]/"scripts/train-publish"
    with review_checkout(binding) as source,tempfile.TemporaryDirectory(dir=storage) as tmp:
        directory = Path(tmp)
        path = directory/"record.json"
        path.write_bytes(canonical(record))
        args = [*argv_for(tool),path,"--repo",source["root"],"--run",assembly["run"],"--empty-drops-only","--json",
                *drop_arguments(saved,storage,directory)]
        result = subprocess.run(args,cwd=source["root"],env=dict(os.environ,PROCESS_PROJECT_ROOT=source["root"],TMPDIR=tmp),
                                pass_fds=(lock,),stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=900)
        if result.returncode:
            digest = save_bytes(storage,(result.stdout+"\n"+result.stderr).encode())
            raise Refused(f"empty train drop readback incomplete (exit {result.returncode}, log {digest})")
        receipt = json.loads(result.stdout)
        if receipt["exit"]!=0 or receipt["pushed"] or receipt["pr"] or receipt["problems"]:
            raise Refused("unexpected empty train publication")
        verify_drop_receipts(record,assembly["run"],receipt,saved)
        return save_bytes(storage,canonical(dict(record=record,result=receipt)))


def check_publication_refs(binding,assembly,record):
    default = "refs/heads/"+binding["branch"]
    branch = "refs/heads/"+record["train"]
    pulls = {f'refs/pull/{row["pr"]}/head':row["head"] for row in record["included"]}
    lines = git(binding["root"],"ls-remote","--refs","origin",default,branch,*pulls).splitlines()
    refs = {ref:sha for sha,ref in (line.split("\t") for line in lines)}
    if (refs.get(default)!=record["base"] or refs.get(branch) not in {assembly["refs"].get(branch),record["head"]}
            or any(refs.get(ref)!=sha for ref,sha in pulls.items())):
        raise Stale("train publication refs changed since assembly")


def read_draft(binding,number,branch,head,read,*,require_draft=True):
    pr = read(["api",f'repos/{binding["slug"]}/pulls/{number}'])
    if (pr["number"]!=number or pr["state"]!="open" or type(pr["draft"])!=bool or (require_draft and not pr["draft"]) or
            pr["head"]["ref"]!=branch or pr["head"]["sha"]!=head or pr["base"]["ref"]!=binding["branch"] or
            any((pr[side].get("repo") or {}).get("full_name", "").casefold()!=binding["slug"].casefold() for side in ("base","head"))):
        raise Refused("hosted draft PR does not reference the published train")
    return pr


def train_metadata(binding,published,storage,lock,*,read=query,run=subprocess.run,findings=None):
    """Recompute notes-only metadata, write when needed and verify the included heads."""
    record = json.loads(read_plan(storage,published["record"]))
    number,branch,head = published["pr"],published["branch"],published["head"]
    tool = Path(__file__).resolve().parents[1]/"scripts/pr-metadata"
    parser = runpy.run_path(str(tool.with_suffix(".py")))
    with review_checkout(binding) as source,tempfile.TemporaryDirectory(dir=storage) as tmp:
        root = source["root"]
        args = [*argv_for(tool),"--train",str(number),"--notes-only","--expected-head",head]
        if findings is not None:
            path = Path(tmp)/"security-findings.json"
            path.write_bytes(canonical(findings))
            args.extend(["--security-findings",path])
        def call(extra):
            reply = run([*args,*extra],cwd=root,env=dict(os.environ,PROCESS_PROJECT_ROOT=root,TMPDIR=tmp),
                        pass_fds=(lock,),stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=600)
            if reply.returncode and not (findings is not None and reply.returncode==4):
                log = save_bytes(storage,(reply.stdout+"\n"+reply.stderr).encode())
                raise Refused(f"train metadata incomplete (exit {reply.returncode}, log {log})")
            return reply.stdout
        def current():
            body = read_draft(binding,number,branch,head,read,require_draft=not published.get("promotion"))["body"]
            _,hosted = parser["blocks"](body,parser["RECORD_BLOCK"],"train-record")
            if hosted!=record:
                raise Refused("train record changed before metadata verification")
            return parser["blocks"](body,parser["TRAIN_BLOCK"],"train-metadata")[1]
        existing = current()
        expected = json.loads(call(["--json"]))
        heads = [(r["pr"],r["head"]) for r in record["included"]]
        if expected["train"]!=branch or [(p["pr"],p["head"]) for p in expected["prs"]]!=heads:
            raise Refused("train metadata describes different PRs or commits")
        if existing!=expected:
            call(["--write"])
        if current()!=expected:
            raise Refused("hosted train metadata differs from the verified notes")
        return save_bytes(storage,canonical(expected))


def publish_build(binding,packet,storage,saved,slot,lock,*,read=query):
    assembly = json.loads(read_plan(storage,saved["assembly"]))
    build = json.loads(read_plan(storage,saved["build"]))
    promotion = packet.get("promotion")
    job = "train-promotion" if promotion else "train-build"
    at = datetime.fromisoformat(slot.removeprefix(f'{binding["slug"]}/{job}/')).astimezone(timezone.utc)
    record = build_record(assembly,build,at.strftime("%Y-%m-%dT%H:%M:%SZ"))
    record = append_build_drops(record,saved,assembly["run"],at.strftime("%Y-%m-%dT%H:%M:%SZ"))
    branch = record["train"]
    if packet["branch"]!=branch or (not promotion and packet["prior"] and not packet["prior"]["draft"]):
        raise Refused("train is under promotion or belongs to a different slot")
    ready = {r["pr"]:r["head"] for r in packet["prs"]}
    if any(ready.get(r["pr"])!=r["head"] for r in record["included"]):
        raise Stale("a train participant left the Ready inventory")
    bundle = storage/saved["bundle"]
    if file_digest(bundle)!=saved["bundle"]:
        raise Refused("stored build bundle changed")
    scripts = Path(__file__).resolve().parents[1]/"scripts"
    with review_checkout(binding) as source,tempfile.TemporaryDirectory(dir=storage) as tmp:
        root = source["root"]
        directory = Path(tmp)
        ref = "refs/heads/"+branch
        if git(root,"rev-parse","HEAD")!=record["base"]:
            raise Stale("default branch advanced before train publication")
        git(root,"-c","fetch.fsckObjects=true","fetch","--no-tags",bundle,"refs/process/assembled:"+ref)
        body = directory/"record.json"
        body.write_bytes(canonical(record))
        args = [scripts/"train-publish",body,"--repo",root,"--run",assembly["run"],"--json",*drop_arguments(saved,storage,directory)]
        old = assembly["refs"].get(ref)
        if old and old!=record["head"]:
            # An ordinary fast-forward needs no force. A rebuild may replace only the captured ref.
            git(root,"fetch","--no-tags","origin",old)
            anc = subprocess.run(["git","-C",root,"merge-base","--is-ancestor",old,record["head"]],capture_output=True,timeout=60)
            if anc.returncode==1:
                args.extend(["--rebuilt-from",old])
            elif anc.returncode:
                raise Refused("unable to verify previous train ancestry")
        check_publication_refs(binding,assembly,record)
        check_drop_heads(binding,record,assembly["run"])
        if promotion:
            prior = read_draft(binding,promotion["pr"],branch,promotion["head"],read,require_draft=False)
            if prior["body"]!=packet["prior"]["body"]:
                raise Refused("promotion train description changed before its rebuild")
        env = dict(os.environ,PROCESS_PROJECT_ROOT=root,TMPDIR=tmp)
        def call(argv):
            reply = subprocess.run(argv,cwd=root,env=env,pass_fds=(lock,),stdin=subprocess.DEVNULL,
                                   capture_output=True,text=True,timeout=900)
            log = save_bytes(storage,(reply.stdout+"\n"+reply.stderr).encode())
            if reply.returncode:
                raise Refused(f"draft publication pending (exit {reply.returncode}, log {log})")
            return reply.stdout
        result = json.loads(call(args))
        mode = "(?:draft|ready)" if promotion else "draft"
        match = re.fullmatch(r"PR #([1-9][0-9]*) "+mode+r" description (?:written|unchanged)",result.get("pr") or "")
        if (not match or result["exit"]!=0 or result["head"]!=record["head"]
                or result["train"]!=branch or result["problems"]):
            raise Refused("draft PR writer did not confirm publication")
        number = int(match[1])
        verify_drop_receipts(record,assembly["run"],result,saved)
        if promotion and number!=promotion["pr"]:
            raise Refused("promotion rebuild changed the train PR identity")
        read_draft(binding,number,branch,record["head"],read,require_draft=not promotion)
        hosted = json.loads(call([*argv_for(scripts/"train-record"),"read",str(number),"--json"]))
        if any(hosted[k]!=record[k] for k in ("train","base","head","included","dropped")) or hosted["runs"][-1]!=record["runs"][-1]:
            raise Refused("hosted train record does not match the verified build")
        return dict(pr=number,branch=branch,head=record["head"],record=save_bytes(storage,canonical(hosted)))
