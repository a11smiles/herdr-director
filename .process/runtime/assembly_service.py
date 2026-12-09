"""Recover each nonempty hourly build from its signed assembly and build receipts."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import sys
import tempfile
import time

from .assembly_source import assembly_inputs,file_digest
from .assembly_worker import assemble_snapshot
from .assembly_publish import publish_build,train_metadata,publish_empty
from .authority import canonical
from .build_checks import run_train_step, verify_build
from .config import project_binding
from .dispatch import BudgetExhausted,Refused,check_epoch
from .exemptions import screen_train
from .journal import Conflict
from .plans import read_plan,save_bytes
from .pull_review import review_checkout,ReviewEvidenceChanged
from .train_source import git
from .train_provenance import draft_provenance, SCRIPTED_PROVENANCE_STEPS, script_verdict
from .promotion_record import member_failures
from .train_report import publish_report,report_confirmed
from .train_bisect import train_prefixes,next_probe


@contextmanager
def stored_assembly(binding,storage,saved):
    receipt = json.loads(read_plan(storage,saved["assembly"]))
    record = receipt["record"]
    bundle = storage/saved["bundle"]
    if file_digest(bundle)!=saved["bundle"]:
        raise Refused("train bundle differs from its signed assembly receipt")
    with tempfile.TemporaryDirectory(dir=storage) as tmp:
        repo = Path(tmp)
        git(repo,"init","--quiet","--bare","--template=")
        git(repo,"-c","fetch.fsckObjects=true","fetch","--no-tags",bundle,"refs/process/assembled:refs/process/assembled")
        if git(repo,"rev-parse","refs/process/assembled^{commit}")!=record["head"]:
            raise Refused("build source differs from assembled head")
        git(repo,"update-ref","refs/remotes/origin/"+binding["branch"],record["base"])
        yield dict(binding,root=str(repo)),receipt


def build_bundle(binding,storage,saved,image,run=verify_build):
    with stored_assembly(binding,storage,saved) as (source,receipt):
        record = receipt["record"]
        return run(source,record["base"],record["head"],image,archive=lambda data:save_bytes(storage,data))


def isolate_build_failure(binding,storage,job,image,run=verify_build):
    """Probe at most 1 + ceil(log2(N)) builds for N new PRs, including the pre-run base.

    The failing final build is already measured. Recovering a journaled probe costs zero new builds.
    """
    build = json.loads(read_plan(storage,job["build"]))
    broken = build["checks"][-1] if build["checks"] else None
    if build["passed"] or not broken or not broken["exit"] or build["image"]!=image:
        raise Refused("no measured build failure to isolate")
    with stored_assembly(binding,storage,job) as (source,assembly):
        record = assembly["record"]
        if (build["base"],build["head"])!=(record["base"],record["head"]):
            raise Refused("failing build belongs to another assembly")
        commits = train_prefixes(source["root"],record)
        rows = record["included"]
        first = next((i for i,row in enumerate(rows) if row["added_by_run"]==assembly["run"]),len(rows))
        if first==len(rows) or any(row["added_by_run"]!=assembly["run"] for row in rows[first:]):
            return dict(next="reconcile-existing-build-failure",unattributedBuild=job["build"])
        commits,rows = commits[first:],rows[first:]
        saved = dict(job.get("buildProbes",{})) if job.get("bisectedBuild")==job["build"] else {}
        saved[str(len(rows))] = dict(passed=False,evidence=job["build"])
        decision = next_probe(commits,saved)
        if decision["next"]=="probe":
            i = decision["index"]
            measured = run(source,record["base"],commits[i],image,archive=lambda data:save_bytes(storage,data),
                           selected=broken["command"])
            if (measured["head"]!=commits[i] or len(measured["checks"])!=1 or measured["checks"][0]["command"]!=broken["command"]):
                raise Refused("unexpected failing-build probe output")
            saved[str(i)] = dict(passed=measured["passed"],evidence=save_bytes(storage,canonical(measured)))
            decision = next_probe(commits,saved)
        result = dict(bisectedBuild=job["build"],buildProbes=saved)
        if decision["next"] in ("identified", "failure-predates-selection"):
            reference = decision.get("failing") or decision["evidence"]
            failed = json.loads(read_plan(storage, reference))["checks"][-1]
            lines = read_plan(storage, failed["log"]).decode("utf-8", errors="replace").splitlines()
            builds, maximum = len(saved) - 1, 1 + (len(rows) - 1).bit_length()
            evidence = dict(command=failed["command"], builds=builds, maximumBuilds=maximum,
                            errors=[line for line in lines if "error" in line.casefold()][:10], tail=lines[-30:])
            result["buildBisection"] = save_bytes(storage, canonical(evidence))
            outcome = ("fails before this run's PRs" if decision["next"] == "failure-predates-selection"
                       else f"attributed to PR #{rows[decision['index']-1]['pr']}")
            print(f"Build bisection: {builds} of {maximum} builds, {outcome}", flush=True)
        if decision["next"]=="identified":
            drop = rows[decision["index"]-1]
            drops = dict(job.get("buildDrops",{}))
            drops[str(drop["pr"])] = dict(pr=drop["pr"],head=drop["head"],issue=drop["issue"],
                                          command=failed["command"],log=failed["log"],boundary=decision,
                                          evidence=result["buildBisection"])
            return dict(result,next="assemble-train",buildDrops=drops)
        return dict(result,next="identify-build-failure" if decision["next"]=="probe" else "reconcile-existing-build-failure",
                    buildBoundary=decision)


class AssemblyService:
    def __init__(self,cfg,store,enabled,assess=None):
        self.cfg,self.store,self.enabled = cfg,store,enabled
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.future = None
        self.next_at = 0
        self.assess = assess

    def advance(self,*,capture=assembly_inputs,assemble=assemble_snapshot,build=build_bundle,screen=screen_train,
                publish=publish_build,metadata=train_metadata,provenance=draft_provenance,report=publish_report,
                isolate=isolate_build_failure,empty=publish_empty,member_checks=member_failures):
        if not self.enabled():
            return
        storage = Path(self.cfg["witness"]).with_suffix(".build-evidence")
        storage.mkdir(mode=0o700,exist_ok=True)
        with (storage/"lock").open("a+b") as lock:
            try:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                return
            _,state = self.store.read()
            if not state or (state.get("owner") or {}).get("machine")!=self.cfg["machine"]:
                return
            pending = [(slot,job) for slot,job in sorted(state.get("jobs",{}).items())
                       if job["job"]=="train-build" and job["state"]!="complete" and job.get("candidates")]
            if not pending:
                return
            binding = project_binding(self.cfg["worktree"])
            if binding["slug"]!=state["project"]:
                raise Refused("train builder belongs to another project")
            for slot,job in pending:
                step = job.get("next","screen-train")
                if step in {"screen-train","assemble-train"}:
                    drops = job.get("buildDrops",{})
                    reported = {r["pr"] for r in job.get("reportedMemberDrops",[])}
                    included = [r for r in job["candidates"] if str(r["pr"]) not in drops and r["pr"] not in reported]
                    packet = capture(binding,slot,included)
                    if "screened" in job:
                        screening = json.loads(read_plan(storage,job["screened"]))
                        eligible = {r["pr"]:r["head"] for r in screening["joined"]}
                        packet["prs"] = [r for r in packet["prs"] if eligible.get(r["pr"])==r["head"]]
                        for page in packet["pages"]:
                            search = page["data"]["prs"]
                            search["nodes"] = [p for p in search["nodes"] if eligible.get(p["number"])==p["headRefOid"]]
                    if packet["prior"] and not packet["prior"]["draft"]:
                        update = dict(state="complete",result="train-under-test",receipt=save_bytes(storage,canonical(packet["prior"])))
                    elif not packet["prs"]:
                        update = (dict(next="report-empty-assembly") if drops or reported else
                                  dict(state="complete",result="empty-train",receipt=save_bytes(storage,canonical(packet))))
                    elif step=="screen-train" and ({"exemptionCheck","exemptionVerifier"} & binding["project"].get("train",{}).keys()):
                        with review_checkout(binding) as trusted:
                            _,live = self.store.read()
                            check_epoch(live,state["epoch"])
                            if (not self.enabled() or live["owner"]["machine"]!=self.cfg["machine"]
                                    or live["jobs"][slot]!=job):
                                return
                            checked = screen(trusted,packet["branch"],packet["prs"],lock.fileno())
                        update = dict(next="assemble-train",screened=save_bytes(storage,canonical(checked)))
                    else:
                        at = slot.removeprefix(binding["slug"]+"/train-build/")
                        with tempfile.TemporaryDirectory(dir=storage) as tmp:
                            bundle = Path(tmp)/"train.bundle"
                            result = assemble(binding,packet,at,self.cfg["workerImage"],bundle)
                            digest = file_digest(bundle)
                            os.replace(bundle,storage/digest)
                        record = result["record"]
                        if reported:
                            record["dropped"].extend(job["reportedMemberDrops"])
                        evidence = save_bytes(storage,canonical(result))
                        update = dict(assembly=evidence,bundle=digest,head=record["head"],base=record["base"],
                                      next="verify-build" if record["included"] else "report-empty-assembly")
                        failed=member_checks(binding,record["included"])
                        if failed:
                            update.update(next="report-member-failures",failedMembers=failed)
                elif step=="report-member-failures":
                    from .promotion_rebuild import publish_drops
                    _,live = self.store.read()
                    check_epoch(live,state["epoch"])
                    if not self.enabled() or live["owner"]["machine"]!=self.cfg["machine"] or live["jobs"][slot]!=job:
                        return
                    record=json.loads(read_plan(storage,job["assembly"]))["record"]
                    entries,receipt=publish_drops(binding,record,dict(head=record["head"]),
                        dict(next="drop-failed-member-checks",failedMembers=job["failedMembers"]),
                        storage,slot.rsplit("/",1)[-1],lock.fileno())
                    update=dict(next="assemble-train",reportedMemberDrops=[*job.get("reportedMemberDrops",[]),*entries],
                                memberDropReceipts=[*job.get("memberDropReceipts",[]),receipt])
                elif step=="verify-build":
                    result = build(binding,storage,job,self.cfg["workerImage"])
                    if (result["project"],result["base"],result["head"],result["image"])!=(
                            binding["slug"],job["base"],job["head"],self.cfg["workerImage"]):
                        raise Refused("build checks returned a different source or image")
                    update = dict(build=save_bytes(storage,canonical(result)),
                                  next="publish-train" if result["passed"] else "identify-build-failure")
                elif step=="publish-train":
                    packet = capture(binding,slot,job["candidates"])
                    _,live = self.store.read()
                    check_epoch(live,state["epoch"])
                    if not self.enabled() or live["owner"]["machine"]!=self.cfg["machine"] or live["jobs"][slot]!=job:
                        return
                    published = publish(binding,packet,storage,job,slot,lock.fileno())
                    update = dict(publication=published,next="verify-train-metadata")
                elif step=="identify-build-failure":
                    update = isolate(binding,storage,job,self.cfg["workerImage"])
                elif step=="report-empty-assembly":
                    _,live = self.store.read()
                    check_epoch(live,state["epoch"])
                    if not self.enabled() or live["owner"]["machine"]!=self.cfg["machine"] or live["jobs"][slot]!=job:
                        return
                    at = slot.removeprefix(binding["slug"]+"/train-build/")
                    digest = empty(binding,job,storage,at,lock.fileno())
                    update = dict(state="complete",result="empty-train",receipt=digest)
                elif step=="verify-train-metadata":
                    if not self.enabled():
                        return
                    result = metadata(binding,job["publication"],storage,lock.fileno())
                    update = dict(metadata=result,next="review-train-provenance")
                elif step in {"reconcile-train-provenance-limit","correct-train-description"}:
                    update = dict(state="complete",next="reject-train",result="rejected-train",
                                  receipt=job.get("assessment") or job["provenance"])
                elif step in SCRIPTED_PROVENANCE_STEPS:
                    result = provenance(binding,job["publication"],job["metadata"],storage)
                    digest = save_bytes(storage,canonical(result))
                    accepted = script_verdict(result)
                    update = dict(state="complete",next="verified-draft" if accepted else "reject-train",
                                  result="verified-draft" if accepted else "rejected-train",receipt=digest)
                else:
                    continue
                for _ in range(8):
                    revision,current = self.store.read()
                    check_epoch(current,state["epoch"])
                    if (not self.enabled() or current["owner"]["machine"]!=self.cfg["machine"]
                            or current["jobs"][slot]!=job):
                        return
                    current["jobs"][slot].update(update)
                    try:
                        self.store.append(revision,current)
                        return True
                    except Conflict:
                        continue
                raise Conflict("train build receipt needs reconciliation")

    def poll(self):
        if not self.enabled() or time.monotonic()<self.next_at:
            return
        if self.future:
            if not self.future.done():
                return
            try:
                progressed = self.future.result()
            except Exception as error:
                print("Train build pending",type(error).__name__,file=sys.stderr,flush=True)
                progressed = False
            self.future = None
            if not progressed:
                self.next_at = time.monotonic()+60
                return
        self.future = self.pool.submit(run_train_step,self.enabled,self.advance)

    def close(self):
        self.pool.shutdown(wait=True)
