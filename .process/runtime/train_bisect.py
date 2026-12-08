"""Locate an introduced train failure at an adjacent passing and failing PR boundary."""
import json
import math
import subprocess

from .dispatch import Refused
from .train_source import git


def estimate(record, rows, timings):
    """Both endpoints already have evidence. Each targeted row search halves its interval."""
    members=record["included"]
    if not isinstance(members,list) or not members or not rows or len(set(rows))!=len(rows):
        raise Refused("bisection needs an included train and distinct selected rows")
    durations={}
    for item in timings or ():
        if item["id"] in rows:
            seconds=item["seconds"]
            if item["id"] in durations or type(seconds) not in (int,float) or not math.isfinite(seconds) or seconds<0:
                raise Refused("invalid or duplicate measured bisection row timing")
            durations[item["id"]]=seconds
    if set(durations)!=set(rows):
        raise Refused("missing measured bisection row timing")
    depth=(len(members)-1).bit_length()
    return f"At most {depth*len(rows)} row runs for this bisection; estimated {depth*sum(durations.values())/60:.2f} minutes."


def run_with_estimate(path, rows, dry_run, execute, *, evidence=None,project=None):
    record=json.loads(path.read_bytes())
    timings=record.get("matrix")
    if evidence or (not timings and project):
        from .promotion_record import row_timings
        if evidence:
            text=evidence.read_text()
        else:
            from .plans import read_plan
            binding,cfg,witness=registered_project(project)
            state,train,prepared=registered_promotion(binding,record)
            storage=witness.with_suffix(".matrix-evidence")
            matrix=json.loads(read_plan(storage,prepared["matrix"]["evidence"]))
            text=read_plan(storage,matrix["files"]["evidence.md"]).decode()
        lines=text.splitlines()
        if len(lines)<3 or not lines[2].endswith(f" at head {record['head']}."):
            raise Refused("matrix timing evidence belongs to a different head")
        timings=[dict(id=row,**value) for row,value in row_timings(text,rows).items()]
    print(estimate(record,rows,timings),flush=True)
    if not dry_run:
        return execute(record,rows)


def registered_project(project):
    from pathlib import Path
    from .config import broker_config,private_configuration,project_binding
    binding=project_binding(project)
    cfg=private_configuration(broker_config(binding["slug"]))
    return binding,cfg,Path(cfg["witness"])


def registered_promotion(binding,record):
    from .cli import broker_request
    state=broker_request(binding["slug"],"state")["state"]
    matches=[]
    for job in state.get("jobs",{}).values():
        observation=job.get("promotion") or {}
        train=observation.get("train") or {}
        if (job.get("job")=="train-promotion" and job.get("state")!="complete" and
                job.get("next")=="resolve-matrix-failures" and observation.get("branch")==record["train"]
                and (train.get("head"),train.get("base"))==(record["head"],record["base"])):
            matches.append((state,train,job["preparation"]))
    if len(matches)!=1:
        raise Refused("bisection requires one matching active promotion")
    return matches[0]


def registered_search(project, record, rows):
    """Inspect a registered measured train, using only its isolated executor and signed baseline."""
    from .build_checks import run_train_step
    from .director import automation_window
    def window():
        binding,cfg,_=registered_project(project)
        return cfg.get("trainEnabled") is True and automation_window(cfg,registered_promotion(binding,record)[0])
    if not run_train_step(window,lambda: search_rows(project,record,rows)):
        raise Refused("bisection requires the owning Director's active train")


def search_rows(project,record,rows):
    import fcntl
    from .build_checks import confirm_train_running
    from .plans import read_plan
    from .promotion import read_record
    from .promotion_baseline import isolate_matrix_failure
    from .promotion_matrix import matrix_image
    from .train_source import confirm_train_refs,train_source
    binding,cfg,witness=registered_project(project)
    with witness.with_suffix(".promotion-lock").open("a+b") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        state,train,prepared=registered_promotion(binding,record)
        if read_record(binding,train)!=record:
            raise Refused("supplied train differs from its current published record")
        storage=witness.with_suffix(".matrix-evidence")
        comparison=json.loads(read_plan(storage,prepared["baseline"]["evidence"]))
        eligible={r["id"] for r in comparison["rows"] if r["verdict"] in {"TRAIN-ONLY","NEW"} and r["tests"]}
        if not set(rows)<=eligible:
            raise Refused("selected rows require measured NEW or TRAIN-ONLY failures")
        if "matrixExecutor" in cfg:
            binding["matrixExecutor"]=cfg["matrixExecutor"]
        source=train_source(witness.with_suffix(".train-sources"),binding,train)
        for row in rows:
            candidate={key:value for key,value in prepared.items() if key not in ("matrixProbes","matrixBisectEstimate")}
            while candidate["next"]=="resolve-matrix-failures":
                confirm_train_running()
                candidate=isolate_matrix_failure(binding,source,train,matrix_image(cfg),candidate,
                    lambda *_:record,storage,selected=row,announce=False)
            confirm_train_refs(binding,train)
            print(json.dumps({"row":row,"next":candidate["next"],"culprit":candidate.get("matrixDrop")}))
        return True


def ancestor(repo,older,newer):
    result = subprocess.run(["git","--no-replace-objects","-C",repo,"merge-base","--is-ancestor",older,newer],
                            capture_output=True,timeout=120)
    if result.returncode not in (0,1):
        raise Refused("cannot verify a train prefix")
    return result.returncode==0


def train_prefixes(repo,record):
    """Recover the actual commits, including generated-file resolutions made during assembly."""
    head = record["head"]
    previous = record["base"]
    prefixes = [previous]
    merges = None
    for row in record["included"]:
        incoming = row["head"]
        if ancestor(repo,previous,incoming):
            previous = incoming
        elif not ancestor(repo,incoming,previous):
            if merges is None:
                lines = git(repo,"rev-list","--merges","--parents",record["base"]+".."+head).splitlines()
                merges = [line.split() for line in lines]
            matches = [oid for oid,*parents in merges if parents==[previous,incoming]]
            if len(matches)!=1:
                raise Refused("ambiguous integration commit in the train's ordered history")
            previous = matches[0]
        prefixes.append(previous)
    if prefixes[-1]!=head:
        raise Refused("ordered PR boundaries do not reproduce the published train head")
    return prefixes


def next_probe(prefixes,observed):
    """Only a measured pass/fail pair can identify a culprit. Keys survive JSON journal round trips."""
    end = len(prefixes)-1
    if end<1 or observed.get(str(end),{}).get("passed") is not False:
        raise Refused("bisection requires a measured failing final train")
    if "0" not in observed:
        return dict(next="probe",index=0)
    if observed["0"]["passed"] is not True:
        return dict(next="failure-predates-selection",evidence=observed["0"]["evidence"])
    lo,hi = 0,end
    while hi-lo>1:
        index = (hi+lo)//2
        if str(index) not in observed:
            return dict(next="probe",index=index)
        if observed[str(index)]["passed"]:
            lo = index
        else:
            hi = index
    if prefixes[lo]==prefixes[hi]:
        return dict(next="failure-not-reproducible",evidence=observed[str(hi)]["evidence"])
    return dict(next="identified",index=hi,passing=observed[str(lo)]["evidence"],failing=observed[str(hi)]["evidence"])
