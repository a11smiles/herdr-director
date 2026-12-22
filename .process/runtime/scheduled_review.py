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
from .journal import Conflict,waited
from .process_text import exempt_recorded
from .job_cli import review_inventory
from .jobs import finish_review_inventory
from .plans import read_plan, save_bytes
from .pull_review import review_inputs,review_packet,ReviewTargetChanged,ReviewEvidenceChanged,ReviewChecksPending
from .seat_yield import fault


# Every step a review candidate's preparation can stand at, and what takes it on. The last three end the
# candidate's part of the slot (jobs.finish_review_inventory). A name outside this table is refused.
PREPARED = {"await-ci":"prepare_row","review-evidence":"continue_prepared",
            "review-limit":None,"superseded":None,"inspect-pr-link":None}


def record_preparation(store,machine,epoch,slot,inventory,issue,receipt,*,previous=None):
    for _ in waited():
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
    raise Conflict("the hourly review result could not be recorded: the journal was busy for every try; it is recorded on the next tick")


class ScheduledReview:
    def __init__(self,cfg,store,enabled,launch=None,publish=None):
        self.cfg,self.store,self.enabled = cfg,store,enabled
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.future = None
        self.next_at = 0
        self.retry = {}
        self.launch = launch
        self.publish = publish

    def prepare(self,binding,row,observe,inventory,exempt=None):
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
        packet = (exempt or (lambda packet:packet))(observe(binding,row["issue"],row["pr"],row["head"],history["last"],
                                             lambda data:save_bytes(archive,data)))
        packet["reviewHistory"] = history
        digest = save_bytes(archive,canonical(packet))
        return dict(next="review-evidence",pr=row["pr"],head=row["head"],evidence=digest,inputs=review_inputs(packet))

    def waiting_checks(self,row,error):
        archive = Path(self.cfg["witness"]).with_suffix(".review-evidence")
        digest = save_bytes(archive,canonical(error.names))
        return dict(next="await-ci",pr=row["pr"],head=row["head"],checks=digest,count=len(error.names))

    def record(self,state,slot,job,issue,receipt,previous):
        record_preparation(self.store,self.cfg["machine"],state["epoch"],slot,job["inventory"],issue,receipt,previous=previous)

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
                key = (slot,row["issue"])
                if self.retry.get(key,0) > time.monotonic():
                    continue
                prepared = job.get("preparations",{}).get(str(row["issue"]))
                if prepared and prepared["next"] not in PREPARED:
                    # A step this kit does not know (a receipt of another release) is prepared again from the start: it
                    # must not stop the candidates after it from being served, hour after hour.
                    print(f"Delivery review step {prepared['next']} of Task #{row['issue']} has no handler: its evidence is "
                          "prepared again",file=sys.stderr,flush=True)
                    self.record(state,slot,job,row["issue"],None,prepared)
                    return True
                if prepared and prepared["next"]!="await-ci":
                    if self.continue_prepared(state,slot,job,row,prepared,key):
                        return True
                    continue
                if self.prepare_row(state,slot,job,row,prepared,key,observe,inventory):
                    return True

    def continue_prepared(self,state,slot,job,row,prepared,key):
        """Launch or publish the review for evidence already prepared; True when the journal progressed."""
        if not (self.launch and prepared["next"] == "review-evidence"):
            return False
        issue = row["issue"]
        cause = review_cause(prepared)
        history = state["stages"].get(f"{issue}/delivery-review",[])
        from .delivery_review import AGAIN,FACTS,RERUNS,facts_owed,rerun_owed,review_runs
        runs = review_runs(state,issue,cause)
        admitted = runs[-1] if runs else None
        if not admitted:
            return self.launch_review(state,slot,job,row,prepared,key,cause,history)
        from .delivery_review import review_holder
        from .stop_rulings import STOP
        stopped = review_holder(state,issue).get("ownerDecision") or {}
        owed = facts_owed(state,issue,runs,self.criteria_passed)
        if stopped.get("governor")==STOP and stopped.get("stage")=="delivery-review":
            # Stopped on this review for the Governor: its ruling moves it, not another hour. A stop made for the reruns being
            # spent on a record that waited on measurements is released for the one review that is shown them.
            return bool(owed and self.release_spent_stop(state,issue,row,admitted))
        why = rerun_owed(state,issue,admitted,slot)
        if why and owed:
            self.say_once(admitted,f"Delivery review {admitted['id'][:12]} of Task #{issue} is run once more by the process: it is "
                          "now shown what the process measured at this head")
            return self.launch_review(state,slot,job,row,prepared,key,cause+AGAIN+FACTS,history)
        if why:
            if len(runs)<=RERUNS:
                self.say_once(admitted,f"Delivery review {admitted['id'][:12]} of Task #{issue} is run again by the process: {why}")
                return self.launch_review(state,slot,job,row,prepared,key,cause+AGAIN+str(len(runs)),history)
            # The review was run again as often as the process runs it and would say the same: nothing more is
            # the process's or the team's to do, so the Governor rules. Said once; later hours find it stopped.
            return self.stop_spent(state,issue,row,admitted,len(runs),why)
        if self.publish and admitted["status"]=="settled" and str(issue) not in job.get("verdicts",{}):
            return self.publish_verdict(state,slot,job,row,prepared,key,admitted)
        return False

    def say_once(self,admitted,text):
        said = self.__dict__.setdefault("rerunsSaid",set())
        if admitted["id"] not in said:
            said.add(admitted["id"])
            print(text,file=sys.stderr,flush=True)

    def criteria_passed(self,review):
        """Whether the review's recorded assessment found every written criterion passed."""
        try:
            found = json.loads(read_plan(Path(self.cfg["witness"]).with_suffix(".review-evidence"),review["assessment"]))
            return bool(found["criteria"]) and all(row.get("result")=="passed" for row in found["criteria"])
        except (OSError,ValueError,KeyError,TypeError):
            return False

    def release_spent_stop(self,state,issue,row,admitted):
        """Release a Task the Governor was given because this review was run again to its limit, so that the one review
        shown the process's measurements is made; True when it was released. Any other stop, or a ruled one, is left."""
        from .stop_rulings import STOP
        for _ in range(8):
            tip,live = self.store.read()
            check_epoch(live,state["epoch"])
            key = str(issue)
            task = live.get("tasks",{}).get(key)
            holder = task or live.get("migrationInventory",{}).get(key) or {}
            own = holder.get("ownerDecision") or {}
            ours = own.get("asked")==admitted["id"] if task else (own.get("pr"),own.get("head"))==(row["pr"],row["head"])
            if (not holder or key in live.get("landedTasks",{}) or holder.get("active") or own.get("governor")!=STOP
                    or own.get("stage")!="delivery-review" or not ours or own.get("productQuestion") or own.get("ownerChoice")):
                return False
            holder.pop("ownerDecision")
            if task:
                task["stage"] = "complete"
            try:
                self.store.append(tip,live)
            except Conflict:
                continue
            print(f"Task #{issue} released from its Governor stop for one more delivery review: its reviewer judged a record "
                  "written before publication, and the review is now shown what the process measured at this head",
                  file=sys.stderr,flush=True)
            return True
        return False

    def stop_spent(self,state,issue,row,admitted,count,why,*,clock=time.time):
        """Stop the Task, or the existing pull request, whose delivery review the process has run again to its limit
        without it moving: the Governor decides. True when the stop was written."""
        from .stop_rulings import STOP,entry_stop,review_words,task_stop
        reason = (f"the delivery review of PR #{row['pr']} at {str(row['head'])[:12]} was run {count} times and {why}; another "
                  "run would say the same, and no step is left to the team")
        correction = None
        if admitted.get("assessment"):
            try:
                found,correction = review_words(self.cfg,admitted)
                reason += f". The review found: {found}" if found else ""
            except (OSError,ValueError,KeyError,TypeError,Refused):
                correction = None
        for _ in range(8):
            tip,live = self.store.read()
            check_epoch(live,state["epoch"])
            key = str(issue)
            task = live.get("tasks",{}).get(key)
            entry = None if task else live.get("migrationInventory",{}).get(key)
            holder = task or entry
            if (not holder or key in live.get("landedTasks",{}) or holder.get("active")
                    or (holder.get("ownerDecision") or {}).get("governor")==STOP):
                return False
            now = int(clock())
            if task:
                own = task_stop(live,issue,task,dict(stage="delivery-review",resume="development",receipt=admitted["id"],reason=reason,
                                                     head=row["head"],**(dict(correction=correction) if correction else {})),now)
                task.update(stage="owner-decision",ownerDecision=own,active=None)
                lead = live["actions"].get(live.get("issueTeams",{}).get(key))
                if lead and lead["epoch"]==live["epoch"] and lead["status"]!="settled":
                    lead.update(status="settled",disposition="owner-decision",settledAt=now)
            else:
                entry["ownerDecision"] = entry_stop(live,issue,entry,dict(pr=row["pr"],head=row["head"],reason=reason,quiet=True,
                                                                          stage="delivery-review"),now)
            try:
                self.store.append(tip,live)
            except Conflict:
                continue
            print(f"Task #{issue} stopped for a Governor ruling: {reason}",file=sys.stderr,flush=True)
            return True
        return False

    def launch_review(self,state,slot,job,row,prepared,key,cause,history):
        issue = row["issue"]
        prior_stop = state.get("deliveryReviewStops",{}).get(str(issue))
        if prior_stop:
            self.record(state,slot,job,issue,dict(next="review-limit",pr=row["pr"],head=row["head"],
                                                  evidence=prior_stop["evidence"],last=prior_stop["last"]),prepared)
            return True
        try:
            return bool(self.launch(slot,row,prepared,cause))
        except BudgetExhausted:
            # Preserve the fifth delivery and assign a single durable incident across hourly slots.
            self.record(state,slot,job,issue,dict(next="review-limit",pr=row["pr"],head=row["head"],
                                                  evidence=prepared["evidence"],last=history[-1] if history else None),prepared)
            return True
        except (ReviewEvidenceChanged,ReviewTargetChanged) as error:
            fresh = (dict(next="superseded",pr=row["pr"],head=row["head"])
                     if isinstance(error,ReviewTargetChanged) else None)
            self.record(state,slot,job,issue,fresh,prepared)
            return True
        except Exception:
            # Whatever it was (a missing key in a stored packet as much as a refusal), this candidate waits and the
            # ones after it are served on the next pass.
            self.retry[key] = time.monotonic()+300
            raise

    def publish_verdict(self,state,slot,job,row,prepared,key,admitted):
        issue = row["issue"]
        try:
            if self.publish(slot,row,admitted["id"]):
                return True
        except ReviewChecksPending as error:
            self.record(state,slot,job,issue,self.waiting_checks(row,error),prepared)
            self.retry[key] = time.monotonic()+60
            return True
        except ReviewEvidenceChanged:
            self.record(state,slot,job,issue,None,prepared)
            return True
        except ReviewTargetChanged:
            self.record(state,slot,job,issue,dict(next="superseded",pr=row["pr"],head=row["head"]),prepared)
            return True
        except Exception:
            # Whatever it was (a missing key in a stored packet as much as a refusal), this candidate waits and the
            # ones after it are served on the next pass.
            self.retry[key] = time.monotonic()+300
            raise
        self.retry[key] = time.monotonic()+300
        return False

    def prepare_row(self,state,slot,job,row,prepared,key,observe,inventory):
        """Record the first evidence receipt for a candidate; False when it only waits on checks."""
        if row["pr"] is None:
            result = dict(next="inspect-pr-link",reason=row["reason"])
        else:
            binding = project_binding(self.cfg["worktree"])
            if binding["slug"] != state["project"]:
                raise Refused("scheduled reviewer checkout belongs to another project")
            try:
                from .narrow_correction import measuring
                observe = measuring(state,row["issue"],row["head"],observe)
                result = self.prepare(binding,row,observe,inventory,lambda packet:exempt_recorded(packet,state,row["issue"],row["head"],self.cfg))
            except ReviewChecksPending as error:
                result = self.waiting_checks(row,error)
                self.retry[key] = time.monotonic()+60
                if result!=prepared:
                    self.record(state,slot,job,row["issue"],result,prepared)
                return False
            except ReviewTargetChanged:
                result = dict(next="superseded",pr=row["pr"],head=row["head"])
            except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError):
                self.retry[key] = time.monotonic()+300
                raise
        if self.enabled():
            self.record(state,slot,job,row["issue"],result,prepared)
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
                # A refusal is worded by the process itself and names the cause. Other errors may carry private detail.
                print("Hourly review preparation pending",fault(error),
                      *([str(error)[:400]] if isinstance(error,Refused) else []),file=sys.stderr,flush=True)
                progressed = False
            self.future = None
            if not progressed:
                self.next_at = time.monotonic()+60
                return
        self.future = self.pool.submit(self.advance)

    def close(self):
        self.pool.shutdown(wait=True)
