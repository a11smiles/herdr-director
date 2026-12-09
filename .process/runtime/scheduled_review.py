"""Prepare the hourly reviewer's evidence without blocking interactive worker receipts."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
import subprocess
import sys
import time

from .authority import canonical
from .config import project_binding
from .dispatch import BudgetExhausted,Refused,check_epoch
from .delivery_review import review_cause
from .journal import Conflict
from .job_cli import review_inventory
from .jobs import finish_review_inventory
from .plans import read_plan, save_bytes
from .pull_review import review_inputs,review_packet,ReviewTargetChanged,ReviewEvidenceChanged,ReviewChecksPending


def record_preparation(store,machine,epoch,slot,inventory,issue,receipt,*,previous=None):
    for _ in range(8):
        revision,state = store.read()
        check_epoch(state,epoch)
        if (state.get("owner") or {}).get("machine") != machine:
            raise Refused("hourly review ownership changed")
        job = state["jobs"][slot]
        if job.get("inventory") != inventory or job["job"] != "completed-work-review":
            raise Refused("hourly review inventory changed")
        saved = job.setdefault("preparations",{})
        if saved.get(str(issue)) != previous or job["state"] == "complete":
            return
        if receipt is None:
            saved.pop(str(issue),None)
        else:
            if receipt["next"]=="review-limit":
                stops = state.setdefault("deliveryReviewStops",{})
                stops.setdefault(str(issue),dict(issue=issue,stage="delivery-review",owner="director",
                                  next="reconcile-final-review",evidence=receipt["evidence"],
                                  last=receipt["last"],pr=receipt["pr"],head=receipt["head"]))
            saved[str(issue)] = receipt
            finish_review_inventory(job)
        try:
            store.append(revision,state)
            return
        except Conflict:
            continue
    raise Conflict("hourly review journal busy")


class ScheduledReview:
    def __init__(self,cfg,store,enabled,launch=None,publish=None):
        self.cfg,self.store,self.enabled = cfg,store,enabled
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.future = None
        self.next_at = 0
        self.retry = {}
        self.launch = launch
        self.publish = publish

    def prepare(self,binding,row,observe,inventory):
        archive = Path(self.cfg["witness"]).with_suffix(".review-evidence")
        history = None
        if row.get("historyEvidence"):
            try:
                history = json.loads(read_plan(archive,row["historyEvidence"]))
            except FileNotFoundError:
                pass
        if history is None:
            candidates = inventory(binding,archive)["items"]
            fresh = next((r for r in candidates if r["issue"] == row["issue"]),None)
            if not fresh or (fresh["pr"],fresh.get("head")) != (row["pr"],row["head"]):
                return dict(next="superseded",pr=row["pr"],head=row["head"])
            history = json.loads(read_plan(archive,fresh["historyEvidence"]))
        if any(history[name] != row[name] for name in ("issue","pr","head")):
            raise Refused("previous review evidence belongs to another task or head")
        packet = observe(binding,row["issue"],row["pr"],row["head"],history["last"],
                         lambda data:save_bytes(archive,data))
        packet["reviewHistory"] = history
        digest = save_bytes(archive,canonical(packet))
        return dict(next="review-evidence",pr=row["pr"],head=row["head"],evidence=digest,inputs=review_inputs(packet))

    def waiting_checks(self,row,error):
        archive = Path(self.cfg["witness"]).with_suffix(".review-evidence")
        digest = save_bytes(archive,canonical(error.names))
        return dict(next="await-ci",pr=row["pr"],head=row["head"],checks=digest,count=len(error.names))

    def advance(self,observe=review_packet,inventory=review_inventory):
        if not self.enabled():
            return
        _,state = self.store.read()
        if not state or (state.get("owner") or {}).get("machine") != self.cfg["machine"]:
            return
        for slot,job in sorted(state.get("jobs",{}).items()):
            if job["job"] != "completed-work-review" or job["state"] == "complete" or "inventory" not in job:
                continue
            for row in job["candidates"]:
                issue = row["issue"]
                key = (slot,issue)
                if self.retry.get(key,0) > time.monotonic():
                    continue
                prepared = job.get("preparations",{}).get(str(issue))
                if prepared and prepared["next"]!="await-ci":
                    if self.launch and prepared["next"] == "review-evidence":
                        cause = review_cause(prepared)
                        history = state["stages"].get(f"{issue}/delivery-review",[])
                        admitted = next((state["actions"][act] for act in history if state["actions"][act]["cause"]==cause),None)
                        if not admitted:
                            prior_stop = state.get("deliveryReviewStops",{}).get(str(issue))
                            if prior_stop:
                                record_preparation(self.store,self.cfg["machine"],state["epoch"],slot,job["inventory"],
                                                   issue,dict(next="review-limit",pr=row["pr"],head=row["head"],
                                                   evidence=prior_stop["evidence"],last=prior_stop["last"]),previous=prepared)
                                return True
                            try:
                                if self.launch(slot,row,prepared,cause):
                                    return True
                            except BudgetExhausted:
                                # Preserve the fifth delivery and assign a single durable incident across hourly slots.
                                record_preparation(self.store,self.cfg["machine"],state["epoch"],slot,job["inventory"],
                                                   issue,dict(next="review-limit",pr=row["pr"],head=row["head"],
                                                   evidence=prepared["evidence"],last=history[-1] if history else None),
                                                   previous=prepared)
                                return True
                            except (ReviewEvidenceChanged,ReviewTargetChanged) as error:
                                fresh = (dict(next="superseded",pr=row["pr"],head=row["head"])
                                         if isinstance(error,ReviewTargetChanged) else None)
                                record_preparation(self.store,self.cfg["machine"],state["epoch"],slot,
                                                   job["inventory"],issue,fresh,previous=prepared)
                                return True
                            except (OSError,ValueError,RuntimeError,subprocess.SubprocessError):
                                self.retry[key] = time.monotonic()+300
                                raise
                        elif (self.publish and admitted["status"]=="settled" and
                              str(issue) not in job.get("verdicts",{})):
                            try:
                                if self.publish(slot,row,admitted["id"]):
                                    return True
                            except ReviewChecksPending as error:
                                record_preparation(self.store,self.cfg["machine"],state["epoch"],slot,job["inventory"],
                                                   issue,self.waiting_checks(row,error),previous=prepared)
                                self.retry[key] = time.monotonic()+60
                                return True
                            except ReviewEvidenceChanged:
                                record_preparation(self.store,self.cfg["machine"],state["epoch"],slot,
                                                   job["inventory"],issue,None,previous=prepared)
                                return True
                            except ReviewTargetChanged:
                                record_preparation(self.store,self.cfg["machine"],state["epoch"],slot,
                                                   job["inventory"],issue,dict(next="superseded",pr=row["pr"],
                                                   head=row["head"]),previous=prepared)
                                return True
                            except (OSError,ValueError,RuntimeError,subprocess.SubprocessError):
                                self.retry[key] = time.monotonic()+300
                                raise
                            self.retry[key] = time.monotonic()+300
                    continue
                if row["pr"] is None:
                    result = dict(next="inspect-pr-link",reason=row["reason"])
                else:
                    binding = project_binding(self.cfg["worktree"])
                    if binding["slug"] != state["project"]:
                        raise Refused("scheduled reviewer checkout belongs to another project")
                    try:
                        result = self.prepare(binding,row,observe,inventory)
                    except ReviewChecksPending as error:
                        result = self.waiting_checks(row,error)
                        self.retry[key] = time.monotonic()+60
                        if result!=prepared:
                            record_preparation(self.store,self.cfg["machine"],state["epoch"],slot,job["inventory"],
                                               issue,result,previous=prepared)
                        continue
                    except ReviewTargetChanged:
                        result = dict(next="superseded",pr=row["pr"],head=row["head"])
                    except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError):
                        self.retry[key] = time.monotonic()+300
                        raise
                if self.enabled():
                    record_preparation(self.store,self.cfg["machine"],state["epoch"],slot,job["inventory"],issue,result,previous=prepared)
                self.retry.pop(key,None)
                return True

    def poll(self):
        if not self.enabled() or time.monotonic() < self.next_at:
            return
        if self.future:
            if not self.future.done():
                return
            try:
                progressed = self.future.result()
            except Exception as error:
                print("Hourly review preparation pending",type(error).__name__,file=sys.stderr,flush=True)
                progressed = False
            self.future = None
            if not progressed:
                self.next_at = time.monotonic()+60
                return
        self.future = self.pool.submit(self.advance)

    def close(self):
        self.pool.shutdown(wait=True)
