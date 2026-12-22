"""Recover each nonempty hourly build from its signed assembly and build receipts."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import fcntl
import json
import os
import random
from pathlib import Path
import sys
import tempfile
import time

from .assembly_source import assembly_inputs,file_digest
from .assembly_worker import assemble_snapshot
from .assembly_publish import publish_build,train_metadata,publish_empty,Stale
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
from .train_slots import build_deferral,UNPUBLISHED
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


_STOP = object()

# Tries to write one receipt, the first pause between them in seconds and the longest one: about a minute of waiting.
COMMIT_TRIES, COMMIT_PAUSE, COMMIT_PAUSE_MAX = 12, 0.5, 8
# Steps that take long to run: their computed update is kept when its receipt write loses, not computed again.
KEPT_STEPS = {"verify-build","identify-build-failure"}


class _Turn:
    """One pending build job as seen by a step: where it lives and which collaborators the step may call."""
    def __init__(self,**fields):
        self.__dict__.update(fields)


class AssemblyService:
    def __init__(self,cfg,store,enabled,assess=None,sleep=time.sleep):
        self.cfg,self.store,self.enabled = cfg,store,enabled
        self.sleep = sleep
        self.kept = {}
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.future = None
        self.next_at = 0
        self.assess = assess

    def advance(self,*,capture=assembly_inputs,assemble=assemble_snapshot,build=build_bundle,screen=screen_train,
                publish=publish_build,metadata=train_metadata,provenance=draft_provenance,report=publish_report,
                isolate=isolate_build_failure,empty=publish_empty,member_checks=member_failures,close=None):
        if close is None:
            from .train_cleanup import close_empty_train
            from .dead_train import note_closed

            def close(binding,number):
                closed = close_empty_train(binding,number)
                note_closed(self.store,number)
                return closed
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
            fns = dict(capture=capture,assemble=assemble,build=build,screen=screen,publish=publish,metadata=metadata,
                       provenance=provenance,isolate=isolate,empty=empty,member_checks=member_checks,close=close)
            failed = None
            for index,(slot,job) in enumerate(pending):
                turn = _Turn(binding=binding,storage=storage,slot=slot,job=job,state=state,lock=lock,fns=fns)
                step = job.get("next","screen-train")
                deferred = self._defer(turn,step)
                if deferred:
                    _,state = self.store.read()
                    continue
                try:
                    handler = self._handler(step)
                    if not handler:
                        raise Refused(f"train build step {step} has no handler")
                    try:
                        update = self._kept_update(turn,step)
                        if update is None:
                            update = handler(turn)
                    except Stale as moved:
                        # What the train was assembled from has moved: it is assembled again from what is there now.
                        print(f"Train build {slot.rsplit('/',1)[-1]} assembled again: {moved}",file=sys.stderr,flush=True)
                        update = dict(next="assemble-train")
                except Exception as error:
                    # One build that cannot advance never keeps a later build from its train. A later build takes the
                    # Ready inventory itself, so the build it follows is closed with its reason instead of retried.
                    if index+1<len(pending):
                        words = " ".join(failure_words(error))
                        print(f"Train build {slot.rsplit('/',1)[-1]} closed, a later build follows it: {words}",
                              file=sys.stderr,flush=True)
                        self._commit(turn,dict(state="complete",result="superseded-build",failure=words[:600]))
                        _,state = self.store.read()
                        continue
                    failed = error
                    continue
                if update is _STOP:
                    return
                return self._commit_kept(turn,step,update)
            if failed:
                raise failed

    def _defer(self,turn,step):
        """End a build that has not yet written to its train when the promotion of the slot it feeds has reserved its
        slot: that promotion rebuilds from the Ready inventory itself, and a train changed under it makes it start over.
        Its pull requests stay Ready for the next train. The deferral update, or None."""
        if step not in UNPUBLISHED:
            return None
        _,live = self.store.read()
        why = build_deferral(turn.binding,live or {},turn.slot)
        if not why:
            return None
        print(f"Train build {turn.slot.rsplit('/',1)[-1]} deferred: {why}; its Ready pull requests are for the next train",
              file=sys.stderr,flush=True)
        update = dict(state="complete",result="deferred-for-promotion",reason=why)
        self._commit(turn,update)
        return update

    def _handler(self,step):
        """The method that performs one named build step, or None for a name that is not a build step."""
        name = STEP_METHODS.get(step)
        return getattr(self,name) if name else None

    def _step_base_fails(self,turn):
        """The build fails before any pull request of this run: no member can be dropped for it and no train is
        published. The slot ends saying so; its members stay Ready for the next build."""
        at = turn.slot.rsplit("/",1)[-1]
        print(f"Process defect: the {at} train build fails before any of its pull requests (the default branch or an "
              "earlier train member fails the build): no train is published from it",file=sys.stderr,flush=True)
        return dict(state="complete",result="build-fails-before-members",
                    receipt=turn.job.get("unattributedBuild") or turn.job["build"])

    def _still_owned(self,turn):
        """True while this machine still owns the unchanged job; raises when the epoch has moved."""
        _,live = self.store.read()
        check_epoch(live,turn.state["epoch"])
        return (self.enabled() and live["owner"]["machine"]==self.cfg["machine"]
                and live["jobs"][turn.slot]==turn.job)

    def _commit(self,turn,update):
        """Write one step's receipt. A journal the broker keeps writing is waited for with a growing, jittered pause
        between tries, about a minute in all; the job no longer owned or changed ends the wait at once."""
        for attempt in range(COMMIT_TRIES):
            revision,current = self.store.read()
            check_epoch(current,turn.state["epoch"])
            if (not self.enabled() or current["owner"]["machine"]!=self.cfg["machine"]
                    or current["jobs"][turn.slot]!=turn.job):
                return
            current["jobs"][turn.slot].update(update)
            try:
                self.store.append(revision,current)
                return True
            except Conflict:
                if attempt+1<COMMIT_TRIES:
                    self.sleep(min(COMMIT_PAUSE*2**attempt,COMMIT_PAUSE_MAX)*random.uniform(0.75,1.25))
        raise Conflict("train build receipt needs reconciliation")

    def _kept_key(self,turn,step):
        job = turn.job
        return (turn.slot,job.get("base"),job.get("head"),self.cfg["workerImage"],step)

    def _kept_update(self,turn,step):
        """The update an earlier pass computed for this very job and step but could not write, or None. A kept
        update of a job that has since changed is dropped."""
        held = self.kept.get(turn.slot)
        if held and held[0]!=self._kept_key(turn,step):
            del self.kept[turn.slot]
            held = None
        return held[1] if held else None

    def _commit_kept(self,turn,step,update):
        """Commit a step's update; the update of a long step is kept when the write loses, so the next pass writes
        it instead of running the step again."""
        if step not in KEPT_STEPS:
            return self._commit(turn,update)
        self.kept[turn.slot] = (self._kept_key(turn,step),update)
        written = self._commit(turn,update)
        self.kept.pop(turn.slot,None)
        return written

    def _screened_packet(self,turn,drops,reported):
        """The captured inventory of PRs not yet dropped, narrowed to those a saved screening still allows."""
        job,storage = turn.job,turn.storage
        included = [r for r in job["candidates"] if str(r["pr"]) not in drops and r["pr"] not in reported]
        packet = turn.fns["capture"](turn.binding,turn.slot,included)
        if "screened" in job:
            screening = json.loads(read_plan(storage,job["screened"]))
            eligible = {r["pr"]:r["head"] for r in screening["joined"]}
            packet["prs"] = [r for r in packet["prs"] if eligible.get(r["pr"])==r["head"]]
            for page in packet["pages"]:
                search = page["data"]["prs"]
                search["nodes"] = [p for p in search["nodes"] if eligible.get(p["number"])==p["headRefOid"]]
        return packet

    def _step_select(self,turn):
        job,storage,binding = turn.job,turn.storage,turn.binding
        drops = job.get("buildDrops",{})
        reported = {r["pr"] for r in job.get("reportedMemberDrops",[])}
        packet = self._screened_packet(turn,drops,reported)
        if packet["prior"] and not packet["prior"]["draft"]:
            return dict(state="complete",result="train-under-test",receipt=save_bytes(storage,canonical(packet["prior"])))
        if not packet["prs"]:
            if drops or reported:
                return dict(next="report-empty-assembly")
            prior = packet["prior"]
            if prior and prior.get("number"):
                # A draft from an earlier hour whose members all left the Ready inventory would stay open with nothing
                # to deliver until a later promotion slot superseded it: it is closed now, with the reason.
                turn.fns["close"](binding,prior["number"])
                print(f"Train PR #{prior['number']} closed: no Ready pull request is left for it",file=sys.stderr,flush=True)
                return dict(state="complete",result="empty-train",closedTrain=prior["number"],
                            receipt=save_bytes(storage,canonical(packet)))
            return dict(state="complete",result="empty-train",receipt=save_bytes(storage,canonical(packet)))
        if (job.get("next","screen-train")=="screen-train"
                and ({"exemptionCheck","exemptionVerifier"} & binding["project"].get("train",{}).keys())):
            return self._screen(turn,packet)
        return self._assemble(turn,packet,reported)

    def _screen(self,turn,packet):
        with review_checkout(turn.binding) as trusted:
            if not self._still_owned(turn):
                return _STOP
            checked = turn.fns["screen"](trusted,packet["branch"],packet["prs"],turn.lock.fileno())
        return dict(next="assemble-train",screened=save_bytes(turn.storage,canonical(checked)))

    def _assemble(self,turn,packet,reported):
        job,storage,binding = turn.job,turn.storage,turn.binding
        at = turn.slot.removeprefix(binding["slug"]+"/train-build/")
        with tempfile.TemporaryDirectory(dir=storage) as tmp:
            bundle = Path(tmp)/"train.bundle"
            result = turn.fns["assemble"](binding,packet,at,self.cfg["workerImage"],bundle)
            digest = file_digest(bundle)
            os.replace(bundle,storage/digest)
        record = result["record"]
        if reported:
            record["dropped"].extend(job["reportedMemberDrops"])
        evidence = save_bytes(storage,canonical(result))
        update = dict(assembly=evidence,bundle=digest,head=record["head"],base=record["base"],
                      next="verify-build" if record["included"] else "report-empty-assembly")
        failed = turn.fns["member_checks"](binding,record["included"])
        if failed:
            update.update(next="report-member-failures",failedMembers=failed)
        return update

    def _step_report_members(self,turn):
        from .promotion_rebuild import publish_drops
        job,storage = turn.job,turn.storage
        if not self._still_owned(turn):
            return _STOP
        record = json.loads(read_plan(storage,job["assembly"]))["record"]
        entries,receipt = publish_drops(turn.binding,record,dict(head=record["head"]),
            dict(next="drop-failed-member-checks",failedMembers=job["failedMembers"]),
            storage,turn.slot.rsplit("/",1)[-1],turn.lock.fileno())
        return dict(next="assemble-train",reportedMemberDrops=[*job.get("reportedMemberDrops",[]),*entries],
                    memberDropReceipts=[*job.get("memberDropReceipts",[]),receipt])

    def _step_verify_build(self,turn):
        job,storage,binding = turn.job,turn.storage,turn.binding
        result = turn.fns["build"](binding,storage,job,self.cfg["workerImage"])
        if (result["project"],result["base"],result["head"],result["image"])!=(
                binding["slug"],job["base"],job["head"],self.cfg["workerImage"]):
            raise Refused("build checks returned a different source or image")
        return dict(build=save_bytes(storage,canonical(result)),
                    next="publish-train" if result["passed"] else "identify-build-failure")

    def _step_publish(self,turn):
        packet = turn.fns["capture"](turn.binding,turn.slot,turn.job["candidates"])
        if not self._still_owned(turn):
            return _STOP
        _,live = self.store.read()
        why = build_deferral(turn.binding,live,turn.slot)
        if why:
            print(f"Train build {turn.slot.rsplit('/',1)[-1]} deferred: {why}; its Ready pull requests are for the next train",
                  file=sys.stderr,flush=True)
            return dict(state="complete",result="deferred-for-promotion",reason=why)
        published = turn.fns["publish"](turn.binding,packet,turn.storage,turn.job,turn.slot,turn.lock.fileno())
        return dict(publication=published,next="verify-train-metadata")

    def _step_identify(self,turn):
        return turn.fns["isolate"](turn.binding,turn.storage,turn.job,self.cfg["workerImage"])

    def _step_report_empty(self,turn):
        if not self._still_owned(turn):
            return _STOP
        at = turn.slot.removeprefix(turn.binding["slug"]+"/train-build/")
        digest = turn.fns["empty"](turn.binding,turn.job,turn.storage,at,turn.lock.fileno())
        return dict(state="complete",result="empty-train",receipt=digest)

    def _step_verify_metadata(self,turn):
        if not self.enabled():
            return _STOP
        result = turn.fns["metadata"](turn.binding,turn.job["publication"],turn.storage,turn.lock.fileno())
        return dict(metadata=result,next="review-train-provenance")

    def _step_reject(self,turn):
        return dict(state="complete",next="reject-train",result="rejected-train",
                    receipt=turn.job.get("assessment") or turn.job["provenance"])

    def _step_provenance(self,turn):
        job = turn.job
        result = turn.fns["provenance"](turn.binding,job["publication"],job["metadata"],turn.storage)
        digest = save_bytes(turn.storage,canonical(result))
        accepted = script_verdict(result)
        return dict(state="complete",next="verified-draft" if accepted else "reject-train",
                    result="verified-draft" if accepted else "rejected-train",receipt=digest)

    def poll(self):
        if not self.enabled() or time.monotonic()<self.next_at:
            return
        if self.future:
            if not self.future.done():
                return
            from .defects import Repeated
            if not hasattr(self,"repeated"):
                self.repeated = Repeated(self.cfg,"train-build","train build")
            pace = 60
            try:
                progressed = self.future.result()
                self.repeated.passed()
            except Conflict as error:
                # A receipt write that lost to a busy journal is not a defect of the step: its result is kept and
                # the next pass writes it within seconds.
                print("Train build pending",*failure_words(error),file=sys.stderr,flush=True)
                progressed = False
                pace = 5
            except Exception as error:
                # The same failure is said once, tried less often as it repeats, and raised as a process defect when
                # it lasts, as a failing promotion is.
                words = failure_words(error)
                fresh,pace = self.repeated.failed(" ".join(words))
                if fresh:
                    print("Train build pending",*words,file=sys.stderr,flush=True)
                progressed = False
            self.future = None
            if not progressed:
                self.next_at = time.monotonic()+pace
                return
        self.future = self.pool.submit(run_train_step,self.enabled,self.advance)

    def close(self):
        self.pool.shutdown(wait=True)


def failure_words(error):
    """The kind of failure, what it says on one line, and where it was raised. A refusal raised by a script the
    step loads has the same name as the process's own but is another class, and one raised without words says
    nothing, so the place is always given."""
    import traceback
    frames=traceback.extract_tb(error.__traceback__)
    place=[f"at {Path(frames[-1].filename).name}:{frames[-1].lineno}"] if frames else []
    text=" ".join(str(error).split())[:400]
    return [type(error).__name__,*([text] if text else []),*place]


# Every step a build job can stand at, and the method that performs it. A name outside this table is refused.
STEP_METHODS = {"screen-train":"_step_select","assemble-train":"_step_select",
                "report-member-failures":"_step_report_members","verify-build":"_step_verify_build",
                "publish-train":"_step_publish","identify-build-failure":"_step_identify",
                "reconcile-existing-build-failure":"_step_base_fails",
                "report-empty-assembly":"_step_report_empty","verify-train-metadata":"_step_verify_metadata",
                **{step:"_step_provenance" for step in SCRIPTED_PROVENANCE_STEPS},
                "reconcile-train-provenance-limit":"_step_reject","correct-train-description":"_step_reject"}
