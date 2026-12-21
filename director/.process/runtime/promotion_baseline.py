"""Compare failing train tests with the captured default branch using the project's parsers."""
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile

from .authority import canonical
from .dispatch import Refused
from .plans import read_plan,save_bytes
from .promotion_matrix import snapshot_matrix
from .train_bisect import estimate,next_probe,train_prefixes
from .promotion_record import row_timings
from .tracker import query
from .pull_review import ReviewTargetChanged,review_checkout
from .launch_argv import argv_for


def restore_reports(folder,config,result,storage):
    # Only materialize files named by the trusted base configuration.
    folder.mkdir()
    names = {"evidence.md"} | {path for _,path in config["parsers"].values()}
    for name in sorted(names.intersection(result["files"])):
        target = folder/name
        target.parent.mkdir(parents=True,exist_ok=True)
        target.write_bytes(read_plan(storage,result["files"][name]))


def baseline_parser():
    return runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/baseline-compare.py"))


def base_project(source,train):
    """The project configuration as committed at the train's base, never the train's own copy."""
    return json.loads(subprocess.check_output(["git","--no-replace-objects","-C",source,"show",
                      train["base"]+":.process/project.json"],timeout=30))


def require_measured_train(result,train,image):
    if (result["pr"],result["base"],result["head"],result["image"]) != (train["pr"],train["base"],train["head"],image):
        raise Refused("baseline comparison needs the measured train at this base and head")


def require_project(config,binding):
    if (config["slug"],config["branch"]) != (binding["slug"],binding["branch"]):
        raise Refused("baseline configuration belongs to another project")


def compare_baseline(binding,source,train,image,receipt,storage,*,measure=snapshot_matrix):
    parser = baseline_parser()
    project = base_project(source,train)
    result = json.loads(read_plan(storage,receipt["evidence"]))
    require_measured_train(result,train,image)
    try:
        config = parser["configure"](project)
    except parser["Off"] as error:
        return dict(verdict="blocked",reason=str(error),rows=[])
    require_project(config,binding)
    with tempfile.TemporaryDirectory(prefix="promotion-baseline-") as scratch:
        root = Path(scratch)
        restore_reports(root/"train",config,result,storage)
        # The evidence document preserves matrix order through JSON journal serialization.
        head,results = parser["read_evidence"](str(root/"train"),config["ids"])
        if head != train["head"] or results != result["rows"]:
            raise Refused("train evidence and recorded matrix rows disagree")
        rows,passed = parser["classify"](config,str(root/"train"),results)
        reference = replay_on_default(parser,config,root,(binding,source,train,image,storage),rows,measure)
        for row in rows:
            row["tests"] = sorted(row["tests"] or [])
    return summarize_comparison(config,rows,passed,reference)


def replay_on_default(parser,config,root,context,rows,measure):
    """Measure the COMPARE rows on the default branch and settle each against it; returns the evidence digest."""
    binding,source,train,image,storage = context
    compare = {r["id"]:r["tests"] for r in rows if r["verdict"]=="COMPARE"}
    if not compare:
        return None
    observed = measure(binding,source,train,image,list(compare),lambda data:save_bytes(storage,data),baseline=True)
    if ((observed["pr"],observed["head"],observed["base"],observed["image"]) !=
        (train["pr"],train["base"],train["base"],image) or list(observed["rows"])!=list(compare)):
        raise Refused("baseline measurement belongs to different rows or source")
    reference = save_bytes(storage,canonical(observed))
    restore_reports(root/"base",config,observed,storage)
    base,base_rows = parser["read_evidence"](str(root/"base"),config["ids"])
    if base != train["base"] or base_rows != observed["rows"]:
        raise Refused("default branch evidence and recorded matrix rows disagree")
    verdicts = parser["compare_rows"](config,compare,str(root/"base"))
    for row in rows:
        if row["id"] in verdicts:
            verdict,tests,reason = verdicts[row["id"]]
            row.update(verdict=verdict,tests=tests or row["tests"],reason=reason)
    return reference


def summarize_comparison(config,rows,passed,reference):
    failures = any(r["verdict"] not in {"BASELINE","EXEMPT"} for r in rows)
    needs_bugs = any(r["verdict"]=="BASELINE" for r in rows)
    verdict = "verify-bugs" if needs_bugs else "blocked" if failures else "passed"
    return dict(verdict=verdict,trainFailures=failures,passed=passed,rows=rows,defaultEvidence=reference,bugLabel=config["bug_label"])


def failing_row(report,selected):
    """The first row measured NEW or TRAIN-ONLY with named tests (and the selected id, when one is given)."""
    return next((r for r in report["rows"] if r["verdict"] in {"TRAIN-ONLY","NEW"} and r["tests"]
                 and (selected is None or selected==r["id"])),None)


def bisect_estimate(prepared,storage,record,row_id,announce):
    summary = prepared.get("matrixBisectEstimate")
    if not summary:
        matrix = json.loads(read_plan(storage,prepared["matrix"]["evidence"]))
        timed = row_timings(read_plan(storage,matrix["files"]["evidence.md"]).decode(),[row_id])
        summary = estimate(record,[row_id],[dict(id=k,**v) for k,v in timed.items()])
        if announce:
            print(summary,file=sys.stderr,flush=True)
    return summary


def probe_prefix(binding,source,train,image,measure,storage,row_id,commit):
    """Measure one train prefix for one row; returns (measurement digest, classified rows, passed)."""
    observed = measure(binding,source,train,image,[row_id],lambda data:save_bytes(storage,data),prefix=commit)
    if (observed["base"],observed["head"],observed["pr"],observed["image"],list(observed["rows"]))!=(
            train["base"],commit,train["pr"],image,[row_id]):
        raise Refused("matrix probe does not match its selected row and prefix")
    evidence = save_bytes(storage,canonical(observed))
    parser = baseline_parser()
    config = parser["configure"](base_project(source,train))
    with tempfile.TemporaryDirectory(prefix="promotion-probe-") as scratch:
        folder = Path(scratch)/"probe"
        restore_reports(folder,config,observed,storage)
        rows,passed = parser["classify"](config,str(folder),observed["rows"])
    return evidence,rows,passed


def isolate_matrix_failure(binding,source,train,image,prepared,read_record,storage,measure=snapshot_matrix,*,selected=None,announce=True):
    report = json.loads(read_plan(storage,prepared["baseline"]["evidence"]))
    row = failing_row(report,selected)
    if row is None:
        return dict(prepared,next="reconcile-matrix-evidence",unsettled=report["rows"])
    record = read_record(binding,train)
    if (record["base"],record["head"])!=(train["base"],train["head"]):
        raise Refused("matrix bisection source differs from the published train")
    row_id,name = row["id"],row["tests"][0]
    summary = bisect_estimate(prepared,storage,record,row_id,announce)
    commits = train_prefixes(source,record)
    probes = dict(prepared.get("matrixProbes",{}))
    probes["0"] = dict(passed=True,evidence=report["defaultEvidence"])
    probes[str(len(commits)-1)] = dict(passed=False,evidence=prepared["matrix"]["evidence"])
    boundary = next_probe(commits,probes)
    if boundary["next"]=="probe":
        index = boundary["index"]
        evidence,rows,passed = probe_prefix(binding,source,train,image,measure,storage,row_id,commits[index])
        if not passed and (len(rows)!=1 or rows[0]["verdict"]!="COMPARE"):
            return dict(prepared,next="reconcile-matrix-evidence",unsettled=rows,probeEvidence=evidence)
        probes[str(index)] = dict(passed=bool(passed or name not in rows[0]["tests"]),evidence=evidence)
        boundary = next_probe(commits,probes)
    result = dict(prepared,matrixProbes=probes,matrixBoundary=boundary,matrixBisectEstimate=summary)
    if boundary["next"]=="identified":
        change = record["included"][boundary["index"]-1]
        return dict(result,next="drop-matrix-failure",matrixDrop=dict(pr=change["pr"],head=change["head"],
                    issue=change["issue"],row=row_id,test=name,passing=boundary["passing"],failing=boundary["failing"]))
    return dict(result,next="resolve-matrix-failures" if boundary["next"]=="probe" else "reconcile-matrix-evidence")


def baseline_bugs(binding,report,read=query):
    parser = baseline_parser()
    names = sorted({name for row in report["rows"] if row["verdict"]=="BASELINE" for name in row["tests"]})
    if not names or report["verdict"]!="verify-bugs":
        raise Refused("expected named default-branch failures")
    config = dict(slug=binding["slug"],bug_label=report["bugLabel"])
    bugs = {}
    for offset in range(0,len(names),parser["ALIASES"]):
        chunk = names[offset:offset+parser["ALIASES"]]
        result = read(["api","graphql","-f","query="+parser["search_query"](config,chunk)])
        if result.get("errors"):
            raise Refused("incomplete baseline Bug search")
        _,matches = parser["read_answer"](result,len(chunk))
        bugs.update({name:parser["lowest_bug"](name,issues) for name,issues in zip(chunk,matches)})
    return dict(bugs=bugs,verified=all(type(number) is int and number>0 for number in bugs.values()))


def file_baseline_bugs(binding,train,report,matches,storage,journal,lock):
    """Resume the project's durable Bug/child writer before accepting a new Bug lookup."""
    default = json.loads(read_plan(storage,report["defaultEvidence"]))
    if default["head"] != train["base"] or default["pr"] != train["pr"] or default["base"] != train["base"]:
        raise Refused("baseline filing requires default-branch evidence for this train")
    journal.mkdir(mode=0o700,parents=True,exist_ok=True)
    command = Path(__file__).resolve().parents[1]/"scripts/baseline-bugs"
    with review_checkout(binding) as source,tempfile.TemporaryDirectory(dir=journal) as tmp:
        directory = Path(tmp)
        head = subprocess.check_output(["git","-C",source["root"],"rev-parse","HEAD"],text=True,timeout=30).strip()
        if head != train["base"]:
            raise ReviewTargetChanged("default branch changed before baseline filing")
        config = runpy.run_path(str(command.with_name("baseline-compare.py")))["configure"](source["project"])
        evidence = directory/"main"
        restore_reports(evidence,config,default,storage)
        rows = [dict(row,bugs={test:matches["bugs"][test] for test in row["tests"]} if row["verdict"]=="BASELINE" else None)
                for row in report["rows"]]
        detail = dict(train_head=train["head"],main_sha=head,main_evidence=str(evidence),rows=rows)
        request,receipt = directory/"input.json",directory/"filed.json"
        request.write_bytes(canonical(detail))
        result = subprocess.run([*argv_for(command),"--detail",request,"--json",receipt],cwd=source["root"],pass_fds=(lock,),
                                env=dict(os.environ,PROCESS_PROJECT_ROOT=source["root"],TMPDIR=str(journal)),
                                stdin=subprocess.DEVNULL,capture_output=True,timeout=900)
        log = save_bytes(storage,result.stdout+b"\n"+result.stderr)
        if result.returncode or not receipt.is_file():
            raise Refused(f"baseline filing needs reconciliation (exit {result.returncode}, log {log})")
        filed = json.loads(receipt.read_bytes())
        expected = {row["id"]+" "+test for row in rows if row["verdict"]=="BASELINE"
                    for test in row["tests"] if row["bugs"][test] is None}
        confirmed = all(type(filed[field].get(key)) is int and filed[field][key]>0
                        for field in ("tasks","bugs") for key in expected)
        if filed["main_sha"]!=head or filed["exit"]!=0 or filed["errors"] or not expected or not confirmed:
            raise Refused("baseline filing did not confirm its Bug and Task children")
        return dict(receipt=save_bytes(storage,canonical(filed)),log=log)
