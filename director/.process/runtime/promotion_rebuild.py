"""Rebuild a scheduled promotion from the current Ready inventory and its verified exemptions."""
import json
import os
from pathlib import Path
import subprocess
import tempfile

from .assembly_source import assembly_inputs,file_digest
from .assembly_service import build_bundle,isolate_build_failure
from .assembly_worker import assemble_snapshot
from .assembly_publish import publish_build,publish_empty,train_metadata
from .authority import canonical
from .dispatch import Refused
from .plans import read_plan,save_bytes
from .pull_review import review_checkout
from .train_source import git


STEPS = {"refresh-train-assembly","assemble-promotion","check-promotion-build","isolate-promotion-build",
         "publish-promotion-build","read-promotion-metadata","report-empty-promotion",
         "drop-principal-findings","drop-matrix-failure","drop-failed-member-checks"}


def drop_messages(record,train,candidate,storage):
    included = {row["pr"]:row for row in record["included"]}
    messages = {}
    if candidate["next"]=="drop-failed-member-checks":
        for row in candidate["failedMembers"].values():
            pr=row["pr"]
            if (included[pr]["head"],included[pr]["issue"])!=(row["head"],row["issue"]):
                raise Refused("failed hosted check belongs to another member")
            messages[pr]=("not-ready",f'Train {record["train"]} dropped PR #{pr} at {row["head"]}: {row["message"]}')
    elif candidate["next"]=="drop-matrix-failure":
        drop = candidate["matrixDrop"]
        change = included[drop["pr"]]
        if (change["head"],change["issue"])!=(drop["head"],drop["issue"]):
            raise Refused("matrix failure belongs to a different included PR")
        measured = json.loads(read_plan(storage,drop["failing"]))
        if (measured["pr"],measured["base"],measured["rows"].get(drop["row"]))!=(train["pr"],train["base"],"FAIL"):
            raise Refused("matrix drop requires measured failing evidence")
        report = read_plan(storage,measured["files"]["evidence.md"]).decode()
        section = report.split("\n## "+drop["row"]+"\n",1)[1].split("\n## ",1)[0]
        fields = dict(line[2:].split(": ",1) for line in section.splitlines() if line.startswith("- ") and ": " in line)
        if fields["Head"]!=measured["head"]:
            raise Refused("matrix drop has a different failing prefix")
        excerpt = read_plan(storage,measured["files"][fields["Output"]]).decode(errors="replace")
        tail = "\n".join(excerpt.splitlines()[-20:])[-2000:]
        text = (f'Train {record["train"]} at {train["head"]} failed row {drop["row"]}. '
                f'Test {drop["test"]} failed at prefix {measured["head"]}.\n\nCommand: {fields["Command"]}\n\n'
                + "\n".join("    "+line for line in tail.splitlines()))
        messages[drop["pr"]] = ("matrix",text)
    else:
        result = candidate["principalReport"]
        block = json.loads(read_plan(storage,result["metadata"]))
        for row in block["prs"]:
            if row["pr"] in result["drops"]:
                security = row["security"]
                if not security["dropped"] or row["head"]!=included[row["pr"]]["head"]:
                    raise Refused("principal drop does not match its included PR")
                details = "\n".join(f'- {f["level"]} {f["summary"]}' for f in security["findings"])
                messages[row["pr"]] = ("not-ready",f'Principal security review on train {train["head"]}:\n\n'+details)
        if set(messages)!=set(result["drops"]) or not messages:
            raise Refused("missing measured principal drop")
    return {str(pr):dict(head=included[pr]["head"],issue=included[pr]["issue"],reason=reason,message=text)
            for pr,(reason,text) in messages.items()}


def publish_drops(binding,record,train,candidate,storage,at,lock):
    messages = drop_messages(record,train,candidate,storage)
    stamp = save_bytes(storage,canonical(messages))
    entries = [dict(pr=int(pr),head=row["head"],reason=row["reason"],files=[],against_pr=None,run=stamp,at=at)
               for pr,row in messages.items()]
    empty_record = dict(record,included=[],head=record["base"],dropped=entries)
    evidence = {pr:{k:row[k] for k in ("head","issue","message")} for pr,row in messages.items()}
    tool = Path(__file__).resolve().parents[1]/"scripts/train-publish"
    with review_checkout(binding) as trusted,tempfile.TemporaryDirectory(dir=storage) as tmp:
        expected = {f'refs/pull/{pr}/head':r["head"] for pr,r in messages.items()}
        refs = git(trusted["root"],"ls-remote","--refs","origin",*expected).splitlines()
        if sorted(refs)!=sorted(sha+"\t"+ref for ref,sha in expected.items()):
            raise Refused("PR head changed before promotion drop reporting")
        root = Path(tmp)
        request,detail = root/"record.json",root/"drops.json"
        request.write_bytes(canonical(empty_record))
        detail.write_bytes(canonical(evidence))
        result = subprocess.run([tool,request,"--repo",trusted["root"],"--run",stamp,"--json","--empty-drops-only",
                                 "--promotion-drops",detail],cwd=trusted["root"],stdin=subprocess.DEVNULL,capture_output=True,
                                env=dict(os.environ,PROCESS_PROJECT_ROOT=trusted["root"],TMPDIR=tmp),pass_fds=(lock,),timeout=900)
        log = save_bytes(storage,result.stdout+b"\n"+result.stderr)
        if result.returncode:
            raise Refused(f"promotion drop reporting incomplete (exit {result.returncode}, log {log})")
        receipt = json.loads(result.stdout)
        expected = {(int(pr),r["issue"],r["reason"]) for pr,r in messages.items()}
        confirmed = {(r["pr"],r["issue"],r["reason"]) for r in receipt["dropped"] if r["result"] in {"commented","already done"}}
        if (receipt["exit"]!=0 or receipt["pushed"] or receipt["pr"] or receipt["problems"] or confirmed!=expected
                or len(receipt["dropped"])!=len(expected)):
            raise Refused("promotion issue readback does not match the measured drops")
        return entries,log


def rebuild(binding,slot,observation,candidate,storage,image,lock,screen,observe,fence,*,capture=assembly_inputs,
            assemble=assemble_snapshot,build=build_bundle,isolate=isolate_build_failure,publish=publish_build,
            metadata=train_metadata,empty=publish_empty,record=None,drop=publish_drops):
    step = candidate["next"]
    at = slot.rsplit("/",1)[-1]
    train = observation["train"]
    if step in {"drop-principal-findings","drop-matrix-failure","drop-failed-member-checks"}:
        original = record(binding,train)
        fence()
        entries,log = drop(binding,original,train,candidate,storage,at,lock)
        changes = dict(next="refresh-train-assembly",promotionDrops=[*candidate.get("promotionDrops",[]),*entries],dropReceipt=log)
    elif step=="refresh-train-assembly":
        fence()
        screened = screen(binding,observation["branch"],[],lock,storage)
        checked = json.loads(read_plan(storage,screened["evidence"]))
        allowed = {(r["pr"],r["head"]) for r in checked["screen"]["joined"]}
        drops = candidate.get("buildDrops",{})
        rows = [r for r in checked["ready"]["candidates"] if (r["pr"],r["head"]) in allowed and
                drops.get(str(r["pr"]),{}).get("head")!=r["head"]]
        packet = capture(binding,slot,rows,promotion=observation)
        if packet["prs"]!=[dict(pr=r["pr"],head=r["head"]) for r in rows]:
            raise Refused("promotion Ready inventory changed during capture")
        changes = dict(next="assemble-promotion",rebuildInput=save_bytes(storage,canonical(packet)),
                       screening=screened["evidence"])
    elif step=="assemble-promotion":
        packet = json.loads(read_plan(storage,candidate["rebuildInput"]))
        with tempfile.TemporaryDirectory(dir=storage) as tmp:
            product = Path(tmp)/"train.bundle"
            result = assemble(binding,packet,at,image,product)
            digest = file_digest(product)
            os.replace(product,storage/digest)
        if candidate.get("promotionDrops"):
            result["record"]["dropped"].extend(candidate["promotionDrops"])
        changes = dict(assembly=save_bytes(storage,canonical(result)),bundle=digest,
                       next="check-promotion-build" if result["record"]["included"] else "report-empty-promotion")
    elif step=="check-promotion-build":
        result = build(binding,storage,candidate,image)
        record = json.loads(read_plan(storage,candidate["assembly"]))["record"]
        if (result["project"],result["base"],result["head"],result["image"])!=(binding["slug"],record["base"],record["head"],image):
            raise Refused("promotion build returned a different project, source or image")
        changes = dict(build=save_bytes(storage,canonical(result)),
                       next="publish-promotion-build" if result["passed"] else "isolate-promotion-build")
    elif step=="isolate-promotion-build":
        changes = isolate(binding,storage,candidate,image)
        changes["next"] = {"assemble-train":"refresh-train-assembly","identify-build-failure":"isolate-promotion-build"
                           }.get(changes["next"],changes["next"])
    elif step=="report-empty-promotion":
        fence()
        receipt = empty(binding,candidate,storage,at,lock)
        changes = dict(next="empty-promotion",emptyEvidence=receipt)
    elif step=="publish-promotion-build":
        packet = json.loads(read_plan(storage,candidate["rebuildInput"]))
        fence()
        result = publish(binding,packet,storage,candidate,slot,lock)
        updated = observe(binding,slot)
        if (updated["branch"]!=observation["branch"] or not updated["train"] or updated["train"]["pr"]!=train["pr"]
                or updated["train"]["head"]!=result["head"] or updated["train"]["merge"]):
            raise Refused("rebuilt promotion PR differs from its publication")
        observation = updated
        changes = dict(next="read-promotion-metadata",publication=dict(result,promotion=True))
    else:
        fence()
        digest = metadata(binding,candidate["publication"],storage,lock)
        updated = observe(binding,slot)
        if not updated["train"] or any(updated["train"][k]!=train[k] for k in ("pr","head","base","merge")):
            raise Refused("promotion refs changed while publishing rebuilt metadata")
        return updated,dict(next="reload-rebuilt-record",metadata=digest)
    return observation,dict(candidate,**changes)
