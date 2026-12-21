"""Rebuild a scheduled promotion from the current Ready inventory and its verified exemptions."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from .assembly_source import assembly_inputs,file_digest
from .assembly_service import build_bundle,isolate_build_failure
from .assembly_worker import assemble_snapshot
from .assembly_publish import publish_build,publish_empty,train_metadata
from .authority import canonical
from .dispatch import Refused
from .seat_yield import fault
from .plans import read_plan,save_bytes
from .pull_review import review_checkout
from .train_source import git
from .launch_argv import argv_for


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
        result = subprocess.run([*argv_for(tool),request,"--repo",trusted["root"],"--run",stamp,"--json","--empty-drops-only",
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


class _Run:
    """Everything one rebuild step may need: bindings, storage and the injected collaborators."""
    def __init__(self,**fields):
        self.__dict__.update(fields)


def _drop_step(run):
    original = run.record(run.binding,run.train)
    run.fence()
    entries,log = run.drop(run.binding,original,run.train,run.candidate,run.storage,run.at,run.lock)
    changes = dict(next="refresh-train-assembly",
                   promotionDrops=[*run.candidate.get("promotionDrops",[]),*entries],dropReceipt=log)
    return run.observation,dict(run.candidate,**changes)


def held_elsewhere(run):
    """{pull request: train} of the Ready pull requests that ride another open train which outranks this one. A read
    that fails holds nothing back: the pull request is listed on two drafts for now, and the later draft is rebuilt
    without it once the earlier one merges (the hourly build assembles from the open Ready inventory only)."""
    from .train_cleanup import held_by_other_trains
    try:
        return (getattr(run,"riders",None) or held_by_other_trains)(run.binding,run.train["pr"],run.observation["branch"])
    except (Refused,OSError,KeyError,TypeError,ValueError,subprocess.SubprocessError) as error:
        print("Open train read pending for the promotion rebuild",fault(error),*([str(error)[:300]] if isinstance(error,Refused) else []),
              file=sys.stderr,flush=True)
        return {}


def _refresh_step(run):
    candidate,storage = run.candidate,run.storage
    run.fence()
    screened = run.screen(run.binding,run.observation["branch"],[],run.lock,storage)
    checked = json.loads(read_plan(storage,screened["evidence"]))
    allowed = {(r["pr"],r["head"]) for r in checked["screen"]["joined"]}
    drops = candidate.get("buildDrops",{})
    # A member whose metadata block waits on a role or on a process repair leaves this train and stays Ready.
    held = candidate.get("metadataHeld",{})
    elsewhere = held_elsewhere(run)
    rows = [r for r in checked["ready"]["candidates"] if (r["pr"],r["head"]) in allowed and r["pr"] not in elsewhere and
            drops.get(str(r["pr"]),{}).get("head")!=r["head"] and held.get(str(r["pr"]),{}).get("head")!=r["head"]]
    left = []
    for r in checked["ready"]["candidates"]:
        why = ("screening" if (r["pr"],r["head"]) not in allowed else "riding" if r["pr"] in elsewhere else
               "dropped" if drops.get(str(r["pr"]),{}).get("head")==r["head"] else
               "held" if held.get(str(r["pr"]),{}).get("head")==r["head"] else None)
        if why:
            left.append(dict(pr=r["pr"],head=r["head"],issues=r.get("issues",[]),reason=why))
    # What the inventory itself kept out (a head that moved, unresolved comments, a validator that cannot verify it).
    left.extend(dict(pr=r["pr"],head=r.get("head"),issue=r.get("issue"),reason=r["reason"])
                for r in checked["ready"].get("excluded",[]) if "pr" in r and "reason" in r)
    for row in left:
        print(f"Promotion {getattr(run,'at','slot')} leaves PR #{row['pr']} out of its train: {row['reason']}",file=sys.stderr,flush=True)
    packet = run.capture(run.binding,run.slot,rows,promotion=run.observation)
    if packet["prs"]!=[dict(pr=r["pr"],head=r["head"]) for r in rows]:
        raise Refused("promotion Ready inventory changed during capture")
    changes = dict(next="assemble-promotion",rebuildInput=save_bytes(storage,canonical(packet)),
                   screening=screened["evidence"],excluded=left)
    return run.observation,dict(candidate,**changes)


def _assemble_step(run):
    candidate,storage = run.candidate,run.storage
    packet = json.loads(read_plan(storage,candidate["rebuildInput"]))
    with tempfile.TemporaryDirectory(dir=storage) as tmp:
        product = Path(tmp)/"train.bundle"
        result = run.assemble(run.binding,packet,run.at,run.image,product)
        digest = file_digest(product)
        os.replace(product,storage/digest)
    if candidate.get("promotionDrops"):
        result["record"]["dropped"].extend(candidate["promotionDrops"])
    changes = dict(assembly=save_bytes(storage,canonical(result)),bundle=digest,
                   next="check-promotion-build" if result["record"]["included"] else "report-empty-promotion")
    return run.observation,dict(candidate,**changes)


def _check_step(run):
    candidate,storage = run.candidate,run.storage
    result = run.build(run.binding,storage,candidate,run.image)
    record = json.loads(read_plan(storage,candidate["assembly"]))["record"]
    if (result["project"],result["base"],result["head"],result["image"])!=(run.binding["slug"],record["base"],record["head"],run.image):
        raise Refused("promotion build returned a different project, source or image")
    changes = dict(build=save_bytes(storage,canonical(result)),
                   next="publish-promotion-build" if result["passed"] else "isolate-promotion-build")
    return run.observation,dict(candidate,**changes)


def _isolate_step(run):
    changes = run.isolate(run.binding,run.storage,run.candidate,run.image)
    changes["next"] = {"assemble-train":"refresh-train-assembly","identify-build-failure":"isolate-promotion-build"
                       }.get(changes["next"],changes["next"])
    return run.observation,dict(run.candidate,**changes)


def _empty_step(run):
    run.fence()
    receipt = run.empty(run.binding,run.candidate,run.storage,run.at,run.lock)
    return run.observation,dict(run.candidate,next="empty-promotion",emptyEvidence=receipt)


def _publish_step(run):
    candidate,train,observation = run.candidate,run.train,run.observation
    packet = json.loads(read_plan(run.storage,candidate["rebuildInput"]))
    run.fence()
    result = run.publish(run.binding,packet,run.storage,candidate,run.slot,run.lock)
    updated = run.observe(run.binding,run.slot)
    if (updated["branch"]!=observation["branch"] or not updated["train"] or updated["train"]["pr"]!=train["pr"]
            or updated["train"]["head"]!=result["head"] or updated["train"]["merge"]):
        raise Refused("rebuilt promotion PR differs from its publication")
    changes = dict(next="read-promotion-metadata",publication=dict(result,promotion=True))
    return updated,dict(candidate,**changes)


def published_before(binding,observation,candidate,storage,record):
    """The preparation of a rebuild whose publication reached the hosted train before its broker stopped, or None.

    The journal still stands at publish-promotion-build, and the hosted train already carries the head and the record
    that build publishes. Its writer replaced the description, so the metadata block is gone until the metadata step
    writes it: the preparation goes on at that step instead of starting again without it."""
    train = observation["train"]
    if candidate.get("next")!="publish-promotion-build" or not train or train["merge"] or "assembly" not in candidate:
        return None
    built = json.loads(read_plan(storage,candidate["assembly"]))["record"]
    if (built["head"],built["base"],built["train"])!=(train["head"],train["base"],observation["branch"]):
        return None
    hosted = record(binding,train)
    if any(hosted[key]!=built[key] for key in ("train","base","head","included")):
        return None
    publication = dict(pr=train["pr"],branch=observation["branch"],head=train["head"],promotion=True,
                       record=save_bytes(storage,canonical(hosted)))
    return dict(candidate,next="read-promotion-metadata",publication=publication)


def _metadata_step(run):
    train = run.train
    run.fence()
    digest = run.metadata(run.binding,run.candidate["publication"],run.storage,run.lock)
    updated = run.observe(run.binding,run.slot)
    if not updated["train"] or any(updated["train"][k]!=train[k] for k in ("pr","head","base","merge")):
        raise Refused("promotion refs changed while publishing rebuilt metadata")
    kept = {"excluded":run.candidate["excluded"]} if "excluded" in run.candidate else {}
    return updated,dict(next="reload-rebuilt-record",metadata=digest,**kept)


_STEP_HANDLERS = {"drop-principal-findings":_drop_step,"drop-matrix-failure":_drop_step,
                  "drop-failed-member-checks":_drop_step,"refresh-train-assembly":_refresh_step,
                  "assemble-promotion":_assemble_step,"check-promotion-build":_check_step,
                  "isolate-promotion-build":_isolate_step,"report-empty-promotion":_empty_step,
                  "publish-promotion-build":_publish_step}


def rebuild(binding,slot,observation,candidate,storage,image,lock,screen,observe,fence,*,capture=assembly_inputs,
            assemble=assemble_snapshot,build=build_bundle,isolate=isolate_build_failure,publish=publish_build,
            metadata=train_metadata,empty=publish_empty,record=None,drop=publish_drops):
    run = _Run(binding=binding,slot=slot,observation=observation,candidate=candidate,storage=storage,image=image,
               lock=lock,screen=screen,observe=observe,fence=fence,capture=capture,assemble=assemble,build=build,
               isolate=isolate,publish=publish,metadata=metadata,empty=empty,record=record,drop=drop,
               at=slot.rsplit("/",1)[-1],train=observation["train"])
    return _STEP_HANDLERS.get(candidate["next"],_metadata_step)(run)
