"""Observe the train belonging to a promotion slot and reconcile an already merged train."""
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import tempfile
import time
import sys
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from .admission import claimed_files,release_claims
from .config import project_binding
from .delivery import SHA
from .dispatch import BudgetExhausted,Refused,check_epoch
from .journal import Conflict, turns, waited
from .pull_review import review_checkout,review_metadata
from .train_candidates import train_inventory
from .exemptions import screen_train
from .principal_review import PrincipalUnavailable,principal_packet,verify_principal
from .assembly_publish import train_metadata
from . import promotion_finish,promotion_rebuild
from .promotion_record import member_failures
from .pull_review import ReviewEvidenceChanged
from .authority import canonical
from .plans import read_plan,save_bytes
from .promotion_matrix import matrix_image, snapshot_matrix
from .promotion_baseline import baseline_bugs,compare_baseline,file_baseline_bugs,isolate_matrix_failure
from .tracker import query
from .train_source import git,train_source
from .train_slots import on_a_slot
from .seat_yield import fault
from .launch_argv import argv_for


TRAINS = """query($owner:String!,$repo:String!,$head:String!,$base:String!,$cursor:String) {
  repository(owner:$owner,name:$repo) {nameWithOwner defaultBranchRef {name target {oid}}
    pullRequests(headRefName:$head,baseRefName:$base,
    states:[OPEN,MERGED],first:100,after:$cursor) { totalCount pageInfo {hasNextPage endCursor}
    nodes {id number state body baseRefName headRefName headRefOid headRepository {nameWithOwner} merged mergeCommit {oid}}
  } }
}"""


def observe_train(binding, slot, *, read=query):
    slug = binding["slug"]
    prefix = slug+"/train-promotion/"
    if not slot.startswith(prefix):
        raise Refused("promotion slot belongs to another project or job")
    instant = datetime.fromisoformat(slot[len(prefix):])
    if instant.tzinfo is None:
        raise Refused("promotion slot must identify an instant")
    config = binding["project"]["train"]
    local = instant.astimezone(ZoneInfo(config["timeZone"]))
    if not on_a_slot(instant):
        raise Refused("promotion slot must be a whole minute")
    branch = config["branchPrefix"]+local.strftime("%Y-%m-%d-%H%M")
    owner, repo = slug.split("/")
    args = ["api","graphql","-f","query="+TRAINS,"-f","owner="+owner,"-f","repo="+repo,
            "-f","head="+branch,"-f","base="+binding["branch"]]
    seen, cursors, found = set(),set(),[]
    cursor, count = None,None
    while True:
        reply = read(args+(["-f","cursor="+cursor] if cursor else []))
        if reply.get("errors"):
            raise Refused("partial promotion inventory")
        repository = reply["data"]["repository"]
        if repository["nameWithOwner"].casefold() != slug.casefold():
            raise Refused("promotion inventory belongs to another repository")
        page = repository["pullRequests"]
        if count is None:
            count = page["totalCount"]
        if type(count) is not int or page["totalCount"] != count:
            raise Refused("train inventory changed")
        for pr in page["nodes"]:
            if pr["id"] in seen or not pr["id"]:
                raise Refused("duplicate or missing train PR identity")
            seen.add(pr["id"])
            if (pr["headRepository"] or {}).get("nameWithOwner","").casefold() != slug.casefold():
                continue
            if (pr["baseRefName"] != binding["branch"] or pr["headRefName"] != branch
                    or pr["state"] not in {"MERGED","OPEN"} or (pr["state"] == "MERGED") != pr["merged"]
                    or type(pr["number"]) is not int or pr["number"] < 1 or not SHA.fullmatch(pr["headRefOid"])):
                raise Refused("invalid train PR evidence")
            merged = (pr["mergeCommit"] or {}).get("oid") if pr["merged"] else None
            if pr["merged"] and (not merged or not SHA.fullmatch(merged)):
                raise Refused("missing train merge commit")
            train = dict(pr=pr["number"],head=pr["headRefOid"],merge=merged)
            if not merged:
                base = repository["defaultBranchRef"]
                if base["name"] != binding["branch"] or not SHA.fullmatch(base["target"]["oid"]):
                    raise Refused("promotion default branch identity changed")
                train.update(base=base["target"]["oid"],body=hashlib.sha256(pr["body"].encode()).hexdigest())
            found.append(train)
        info = page["pageInfo"]
        if info["hasNextPage"] is False:
            break
        cursor = info["endCursor"]
        if info["hasNextPage"] is not True or not cursor or cursor in cursors:
            raise Refused("incomplete train inventory")
        cursors.add(cursor)
    if len(seen) != count or len(found) > 1:
        raise Refused("incomplete or ambiguous promotion inventory")
    return dict(branch=branch,train=found[0] if found else None)


def read_record(binding,train):
    program = Path(__file__).resolve().parents[1]/"scripts/train-record"
    with tempfile.TemporaryDirectory(prefix="process-train-record-") as scratch:
        reply = subprocess.run([*argv_for(program),"read",str(train["pr"]),"--json"],cwd=binding["root"],
                               env=dict(os.environ,PROCESS_PROJECT_ROOT=binding["root"],TMPDIR=scratch),
                               stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=120)
    if reply.returncode:
        raise Refused(f"train record unavailable (exit {reply.returncode})")
    digest = re.search(r"description sha256 ([0-9a-f]{64});",reply.stderr)
    if not digest or digest[1] != train["body"]:
        raise Refused("train description changed during preparation")
    return json.loads(reply.stdout)


def assembly_principal(binding,train,members):
    tools = runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/pr-metadata.py"))
    with tempfile.TemporaryDirectory(prefix="process-train-risk-") as cache:
        path = train_source(cache,binding,train)
        config = json.loads(git(path,"show",train["base"]+":.process/project.json"))
        settings = tools["settings_of"](config)
        names = subprocess.check_output(["git","--no-replace-objects","-C",path,"diff","--no-renames",
                                         "--name-only","-z",train["base"],train["head"],"--"],timeout=180)
    floor = tools["risk_floor"]([os.fsdecode(p) for p in names.split(b"\0") if p],settings)[0]
    if tools["level"](floor)>=tools["level"](settings["security"]["principalMinLevel"]):
        return dict(pr=train["pr"],head=train["head"],risk=floor,members=members,blockAtLevel=settings["security"]["blockAtLevel"])


def left_inventory(binding,included,blocked,queue):
    """Whether a member whose metadata is invalid is no longer a Ready candidate at the head the train carries. Its
    block is then nobody's to repair on this train: the train is assembled again without it."""
    try:
        ready = {(row["pr"],row["head"]) for row in queue(binding,binding["project"]["train"]["readyStatus"])["candidates"]}
    except (Refused,OSError,KeyError,TypeError,ValueError,subprocess.SubprocessError):
        return False
    return any((row["pr"],row["head"]) not in ready for row in included if row["pr"] in blocked)


def prepare_open_train(binding, observation, *, record=read_record, metadata=review_metadata, aggregate=assembly_principal, member_checks=member_failures,
                       queue=train_inventory, unrecorded=lambda change: 0):
    train = observation["train"]
    value = record(binding,train)
    if value["train"] != observation["branch"] or value["head"] != train["head"] or value["base"] != train["base"]:
        return dict(next="refresh-train-assembly")
    try:
        failed=member_checks(binding,value["included"])
    except ReviewEvidenceChanged:
        return dict(next="refresh-train-assembly")
    if failed:
        return dict(next="drop-failed-member-checks",failedMembers=failed)
    security = binding["project"].get("prMetadata",{}).get("security",{})
    threshold = security.get("principalMinLevel","R2")
    levels = ("R0","R1","R2","R3")
    if threshold not in levels:
        raise Refused("invalid project principal risk threshold")
    principal, blocked, refused = [], [], []
    for change in value["included"]:
        # A train merges nothing out of compliance: a member nobody assessed is blocked here like any other refusal
        # (its own review tolerates the gap; the train does not).
        evidence = metadata(binding,change["pr"],change["head"])
        if evidence["head"] != change["head"] or evidence["pr"] != change["pr"]:
            raise Refused("metadata belongs to another included change")
        if not evidence["current"] or not evidence["valid"]:
            blocked.append(change["pr"])
            from .metadata_owners import reasons
            refused.append(dict(pr=change["pr"],head=change["head"],issue=change.get("issue"),reasons=reasons(evidence)))
        elif unrecorded(change):
            # Valid, but its band was computed before the journal's developer commits were noted: the process records
            # them and rewrites the block before this member may merge.
            from .metadata_assessment import UNRECORDED
            blocked.append(change["pr"])
            refused.append(dict(pr=change["pr"],head=change["head"],issue=change.get("issue"),
                                reasons=[UNRECORDED%unrecorded(change)]))
        risk = evidence["evidence"]["risk"]["floor"]
        if risk not in levels:
            raise Refused("included PR has no verified risk floor")
        if levels.index(risk) >= levels.index(threshold):
            principal.append(dict(pr=change["pr"],head=change["head"],risk=risk))
    rows = [row["id"] for row in binding["project"]["matrix"]]
    if not rows or len(set(rows)) != len(rows) or not all(isinstance(row,str) and row for row in rows):
        raise Refused("invalid train matrix row inventory")
    members = [dict(pr=row["pr"],head=row["head"]) for row in value["included"]]
    if blocked and left_inventory(binding,members,blocked,queue):
        return dict(next="refresh-train-assembly")
    whole = None if blocked else aggregate(binding,train,members)
    if whole:
        principal.append(whole)
    return dict(next="repair-included-metadata" if blocked else "screen-promotion-inventory",included=members,
                head=train["head"],base=train["base"],rows=rows,principal=principal,invalidMetadata=blocked,
                **(dict(blockedMembers=refused) if blocked else {}))


def promotion_screen(binding,branch,included,lock,storage,*,queue=train_inventory,screen=screen_train):
    ready = queue(binding,binding["project"]["train"]["readyStatus"])
    selected = [dict(pr=row["pr"],head=row["head"]) for row in ready["candidates"]]
    with review_checkout(binding) as source:
        result = screen(source,branch,selected,lock) if selected else dict(joined=[],report=None)
    # A rebuilt train keeps its members in the order they joined; the Ready inventory lists them by age. The train
    # matches when every member is still Ready at the head it carries, in any order. Work that became Ready after
    # the train was built does not send it back to be rebuilt: it rides the next train.
    def members(rows):
        return {(row["pr"],row["head"]) for row in rows}
    matched = members(included)<=members(result["joined"]) if included else not result["joined"]
    return dict(matched=matched,evidence=save_bytes(storage,canonical(dict(ready=ready,screen=result))))


def publish_principal(binding,observation,prepared,action,storage,lock,*,record=read_record,metadata=train_metadata):
    train = observation["train"]
    if (action["status"]!="settled" or action["stage"]!="principal-review" or action["disposition"]!="approved"
            or action["id"]!=prepared["principalAction"] or (action["pr"],action["head"])!=(train["pr"],train["head"])):
        raise Refused("principal receipt does not match the promotion head")
    packet = json.loads(read_plan(storage,action["evidence"]))
    if any(packet[k]!=train[k] for k in ("pr","base","head")):
        raise Refused("principal review belongs to another train revision")
    answer = json.loads(read_plan(storage,action["assessment"]))
    verify_principal(packet,action,answer,"approved")
    hosted = record(binding,train)
    publication = dict(pr=train["pr"],head=train["head"],branch=observation["branch"],promotion=True,
                       record=save_bytes(storage,canonical(hosted)))
    findings = dict(answer["results"])
    aggregate = findings.pop(str(train["pr"]),None)
    digest = metadata(binding,publication,storage,lock,findings=findings)
    block = json.loads(read_plan(storage,digest))
    entries = {row["pr"]:row for row in block["prs"]}
    drops = []
    for selected in packet["changes"]:
        number = selected["pr"]
        row = entries[number]
        security = row["security"]
        expected = answer["results"][str(number)]
        if (row["head"]!=selected["head"] or security["assessor"]!=expected["assessor"]
                or security["verdict"]!=expected["verdict"] or type(security["dropped"])!=bool):
            raise Refused("published principal review differs from the signed assessor's result")
        if security["dropped"]:
            drops.append(number)
    result = dict(metadata=digest,drops=drops,assessment=action["assessment"])
    if aggregate:
        threshold = packet["aggregate"]["blockAtLevel"]
        passed = aggregate["verdict"]=="pass" and all(f["level"]<threshold for f in aggregate["findings"])
        result["aggregate"] = dict(base=train["base"],head=train["head"],passed=passed)
    return result


def reconcile_train(binding, observation, lock):
    train = observation["train"]
    if not train or not train["merge"]:
        raise Refused("expected a merged train")
    command = Path(__file__).resolve().parents[1]/"scripts/train-promote"
    with tempfile.TemporaryDirectory(prefix="process-merged-train-") as directory:
        clone = Path(directory)/"verification"
        create = subprocess.run(["gh","repo","clone",binding["slug"],str(clone),"--","--no-checkout",
                                 "--single-branch","--branch",binding["branch"]],stdin=subprocess.DEVNULL,
                                capture_output=True,timeout=240,pass_fds=(lock,))
        if create.returncode:
            raise Refused("unable to create the train verification checkout")
        run = subprocess.run([*argv_for(command),str(train["pr"]),"--json","--reconcile-only"],
                             cwd=clone,env=dict(os.environ,PROCESS_PROJECT_ROOT=binding["root"]),
                             stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=900,pass_fds=(lock,))
    if run.returncode:
        raise Refused(f"merged train reconciliation incomplete (exit {run.returncode})")
    report = json.loads(run.stdout)
    if (report["pr"] != train["pr"] or report["train"] != observation["branch"] or report["exit"] != 0
            or report["verified_merge"] != train["merge"] or report["left"] or not isinstance(report["verified_tasks"],list)):
        raise Refused("incomplete promotion reconciliation receipt")
    return report


def stamp_promotion(store,machine,epoch,slot,observation,report,preparation=None):
    """Bind the trusted readback to this slot; release only matching idle task claims."""
    evidence = hashlib.sha256(json.dumps([observation,report],sort_keys=True,separators=(",",":")).encode()).hexdigest()
    train = observation["train"]
    if report is not None and (not train or not train["merge"]):
        raise Refused("promotion receipt does not match the observed train state")
    for _ in waited():
        revision,state = store.read()
        check_epoch(state,epoch)
        if (state["owner"] or {}).get("machine") != machine:
            raise Refused("promotion ownership changed")
        record = state["jobs"][slot]
        if record["job"] != "train-promotion":
            raise Refused("wrong promotion slot")
        if record["state"] == "complete":
            return record
        previous = (record.get("promotion") or {}).get("train")
        if previous and (not train or train["pr"] != previous["pr"]):
            raise Refused("the previously observed promotion PR is missing or replaced")
        if report is not None:
            for row in report["verified_tasks"]:
                task = state.get("tasks",{}).get(str(row["issue"]))
                if not task:
                    continue
                files = claimed_files(task)
                if files:
                    # The delivered head is the Task's artifact, or the head the process itself published on its pull
                    # request afterwards (a review comment answered on the delivered change moves only the latter).
                    publication = task.get("publication") if isinstance(task.get("publication"),dict) else {}
                    heads = {state["actions"].get(task.get("artifact"),{}).get("head"),publication.get("head")}-{None}
                    if not any(change["head"] in heads for change in row["changes"]):
                        raise Refused("verified PR differs from the claimed task's delivered head")
                    release_claims(task,files,"merged",evidence)
        if train and report is None:
            same = record.get("promotion") == observation
            if same and (preparation is None or preparation == record.get("preparation")):
                return record
            previous_preparation = record.pop("preparation", None) or {}
            if preparation is not None:
                record.update(preparation=preparation,next=preparation["next"])
                if previous_preparation.get("next") == "publish-final-description" and preparation["next"] == "review-train-provenance":
                    intent = previous_preparation["descriptionIntent"]
                    publication = intent["publication"]
                    if (publication != preparation.get("publication") or intent["body"] != train["body"]
                            or (publication["pr"],publication["head"],publication["branch"]) !=
                               (train["pr"],train["head"],observation["branch"])):
                        raise Refused("final train record differs from its confirmed publication")
                    record["publication"] = publication
                if preparation["next"] == "reload-rebuilt-record":
                    publication = previous_preparation.get("publication") or {}
                    if publication.get("pr") != train["pr"] or publication.get("head") != train["head"]:
                        raise Refused("rebuilt metadata does not belong to the verified publication")
                    record.update(publication=publication, metadata=preparation["metadata"])
                if "matrix" in preparation:
                    matrix = preparation["matrix"]
                    record.setdefault("matrices",{})[matrix["input"]] = matrix
                    if "baseline" in preparation:
                        record.setdefault("baselines",{})[matrix["input"]] = preparation["baseline"]
            else:
                record["next"] = "reconcile-merged-train" if train["merge"] else "verify-promotion-gates"
            record["promotion"] = observation
            if preparation and preparation["next"]=="empty-promotion":
                record.update(state="complete",result="empty-train",receipt=preparation["emptyEvidence"])
            elif preparation and preparation["next"]=="reject-train":
                record.update(state="complete",result="rejected-train",receipt=preparation["rejection"],
                              rejectedAt=int(time.time()))
            if preparation and preparation["next"]=="resolve-train-security-findings":
                record.update(state="complete",result="assembly-security-failed",receipt=preparation["principalReport"]["assessment"])
        else:
            record.pop("next",None)
            record.update(state="complete",promotion=observation,receipt=evidence)
        try:
            store.append(revision,state)
            return record
        except Conflict:
            continue
    raise Conflict("the train promotion could not be recorded: the journal was busy for every try; it is recorded on the next tick")


REJECTION_COOL_OFF = 1800
REJECTION_RETRIES = 3


def reopen_rejected(store,machine,binding,observe,*,clock=time.time):
    """Run the latest promotion slot again after its train was rejected, so one rejection does not hold every member
    until the next slot. The train is prepared afresh: it is screened, measured and checked again, and evidence for an
    unchanged head is reused. A slot is reopened at most REJECTION_RETRIES times, each after a cool-off; a rejection
    recorded without its time is due at once. A slot that a later one has followed stays rejected."""
    for _ in turns(store, 8):
        revision,state = store.read()
        if not state or (state.get("owner") or {}).get("machine") != machine:
            return None
        slots = [slot for slot,record in state.get("jobs",{}).items() if record["job"] == "train-promotion"]
        if not slots:
            return None
        slot = max(slots)
        record = state["jobs"][slot]
        retries = record.get("rejectionRetries",0)
        if (record["state"] != "complete" or record.get("result") != "rejected-train" or retries >= REJECTION_RETRIES
                or ("rejectedAt" in record and clock() < record["rejectedAt"]+REJECTION_COOL_OFF)):
            return None
        train = observe(binding,slot)["train"]
        previous = (record.get("promotion") or {}).get("train")
        if not train or train["merge"] or (previous and previous["pr"] != train["pr"]):
            return None
        record.setdefault("rejections",[]).append(record.pop("receipt"))
        for key in ("result","rejectedAt","preparation"):
            record.pop(key,None)
        record.update(state="reserved",next="verify-promotion-gates",rejectionRetries=retries+1,epoch=state["epoch"])
        try:
            store.append(revision,state)
            return slot
        except Conflict:
            continue
    raise Conflict("the train promotion could not be recorded: the journal was busy for every try; it is recorded on the next tick")


class PromotionService:
    """Run potentially long readbacks outside the Director mail and worker receipt loop."""
    def __init__(self,cfg,store,enabled,principal=None,provenance=None):
        self.cfg,self.store,self.enabled = cfg,store,enabled
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.future = None
        self.next_at = 0
        self.principal = principal
        self.provenance = provenance

    def measured_preparation(self,binding,path,train,candidate,saved,measure):
        image = matrix_image(self.cfg)
        rows = candidate["rows"]
        expected = (train["pr"],train["base"],train["head"],image)
        identity = [binding["slug"],*expected,rows]
        if "matrixExecutor" in self.cfg:
            identity.append("macos")
        key = hashlib.sha256(canonical(identity)).hexdigest()
        receipt = saved.get("matrices",{}).get(key)
        if receipt is None:
            storage = Path(self.cfg["witness"]).with_suffix(".matrix-evidence")
            result = measure(binding,path,train,image,rows,lambda data:save_bytes(storage,data))
            if (tuple(result[k] for k in ("pr","base","head","image")) != expected
                    or list(result["rows"]) != rows or result["exit"] not in (0,1)
                    or "evidence.md" not in result["files"]):
                raise Refused("promotion matrix returned an unrelated or incomplete receipt")
            receipt = dict(input=key,evidence=save_bytes(storage,canonical(result)),
                           exit=result["exit"],rows=result["rows"])
        step = "compare-matrix-baseline"
        if receipt["exit"] == 0 and all(row == "PASS" for row in receipt["rows"].values()):
            step = "assess-principal-security" if candidate["principal"] else "verify-promotion-exemptions"
        return dict(candidate,matrix=receipt,next=step)

    def evidence_storage(self):
        return Path(self.cfg["witness"]).with_suffix(".matrix-evidence")

    def source_cache(self):
        return Path(self.cfg["witness"]).with_suffix(".train-sources")

    def confirm_unchanged(self,run):
        """The slot's source, owner and journal record are still what this pass observed; return the live journal or None."""
        if not self.enabled() or run.seam.observe(run.binding,run.slot)!=run.observation:
            return None
        _,live = self.store.read()
        check_epoch(live,run.state["epoch"])
        if live["owner"]["machine"]!=self.cfg["machine"] or live["jobs"][run.slot]!=run.saved:
            return None
        return live

    def needs_preparation(self,run):
        current,recorded = run.current,run.saved.get("promotion") or {}
        recovering_edit = (current.get("next") in (promotion_finish.WRITES | {"read-promotion-metadata"}) and
                           promotion_finish.matching_source(recorded,run.observation))
        return bool((recorded != run.observation and not recovering_edit) or not current
                    or current.get("next")=="reload-rebuilt-record" or run.saved["next"] == "repair-included-metadata"
                    or (current.get("next") in {"screen-promotion-inventory","verify-promotion-exemptions"}
                        and "included" not in current))

    def hold_for_threads(self,run,candidate):
        """The train is not promoted while a review comment on it is unresolved, or while its threads cannot be read.
        The held slot keeps its record unchanged, stays pending and is looked at again on the next poll; the held set
        is said once each time it changes. Returns True when the train is held."""
        from .train_threads import blocking,open_threads,FAILURES
        train = run.observation["train"]
        try:
            rows = blocking(run.binding,train["pr"],open_threads(run.binding,train["pr"]))
        except FAILURES as error:
            words = f"Train PR #{train['pr']} is held at its slot: its review comments cannot be read ({fault(error)}); it is promoted when they can be and none is unresolved"
        else:
            if not rows:
                self.held_say = None
                return False
            words = (f"Train PR #{train['pr']} is held at its slot: {len(rows)} review comment{'' if len(rows)==1 else 's'} "
                     f"{'is' if len(rows)==1 else 'are'} unresolved ({', '.join(sorted({row['path'] for row in rows}))}); "
                     "it is promoted when they are resolved")
        if words != getattr(self,"held_say",None):
            self.held_say = words
            print(words,file=sys.stderr,flush=True)
        run.preparation = candidate
        return True

    def publish_train(self,run,candidate):
        """Rebuild or finish the train under a fence that proves the slot was not lost before publication."""
        seam,state,saved = run.seam,run.state,run.saved
        def fence():
            _,live = self.store.read()
            check_epoch(live,state["epoch"])
            if (not self.enabled() or live["owner"]["machine"]!=self.cfg["machine"]
                    or live["jobs"][run.slot]!=saved or seam.observe(run.binding,run.slot)!=run.observation):
                raise Refused("promotion lost its source or owner before publication")
        storage = self.evidence_storage()
        try:
            if candidate["next"] in promotion_rebuild.STEPS:
                run.observation,run.preparation = promotion_rebuild.rebuild(run.binding,run.slot,run.observation,candidate,
                    storage,self.cfg["workerImage"],run.lock.fileno(),self.screen_for(run),seam.observe,fence,record=read_record)
            else:
                if candidate["next"]=="merge-verified-train" and self.hold_for_threads(run,candidate):
                    return True
                run.observation,run.preparation,run.report = promotion_finish.finish(run.binding,run.observation,run.slot,
                    candidate,state,storage,run.lock.fileno(),read_record,seam.observe,fence,self.provenance)
        except ReviewEvidenceChanged:
            run.observation = seam.observe(run.binding,run.slot)
            if not run.observation["train"] or run.observation["train"]["merge"]:
                return False
            run.preparation = seam.prepare(run.binding,run.observation)
        return True

    def screen_for(self,run):
        """The screen. The kit's own reads only the pull requests whose Task the journal has delivered: a member whose
        Task owes a correction is no candidate, so the train that carries it no longer matches and is rebuilt without
        it, the same way as when its head moves or it loses Ready."""
        if run.seam.screen is not promotion_screen:
            return run.seam.screen
        from .train_delivered import without_undelivered
        return lambda binding,branch,included,lock,storage:promotion_screen(
            binding,branch,included,lock,storage,
            queue=lambda project,ready:without_undelivered(run.state,train_inventory(project,ready)))

    def screen_inventory(self,run,candidate):
        if self.confirm_unchanged(run) is None:
            return False
        stage = candidate["next"]
        result = self.screen_for(run)(run.binding,run.observation["branch"],candidate["included"],run.lock.fileno(),
                                      self.evidence_storage())
        following = "verify-train-matrix" if stage=="screen-promotion-inventory" else "verify-promotion-provenance"
        run.preparation = dict(candidate,screening=result["evidence"],
                               next=following if result["matched"] else "refresh-train-assembly")
        return True

    def verify_train_matrix(self,run,candidate):
        path = run.seam.source(self.source_cache(),run.binding,run.train)
        identity = path.name
        if candidate.get("source") not in (None,identity):
            raise Refused("promotion source identity changed on recovery")
        run.preparation = dict(candidate,source=identity)
        if run.current == run.preparation and run.saved.get("promotion") == run.observation:
            _,live = self.store.read()
            check_epoch(live,run.state["epoch"])
            if (not self.enabled() or live["owner"]["machine"] != self.cfg["machine"]
                    or live["jobs"][run.slot] != run.saved):
                return False
            run.preparation = self.measured_preparation(run.binding,path,run.train,run.preparation,run.saved,run.seam.measure)
            if not self.enabled():
                return False
        return True

    def assess_principal(self,run,candidate):
        storage = self.evidence_storage()
        try:
            packet = run.seam.principal_source(run.binding,run.train,candidate["principal"],
                                               self.cfg["targets"]["principal-review"],storage)
            run.preparation = dict(candidate,next="review-principal-evidence",principalEvidence=save_bytes(storage,canonical(packet)))
        except PrincipalUnavailable as error:
            run.preparation = dict(candidate,next="select-independent-principal",reason=str(error))
        return True

    def review_principal(self,run,candidate):
        if not self.principal:
            return True
        try:
            action = self.principal(run.slot,run.saved,self.evidence_storage(),run.seam.observe)
        except BudgetExhausted:
            run.preparation = dict(candidate,next="reconcile-principal-review-limit")
        else:
            if action and action["status"]=="settled":
                run.preparation = dict(candidate,next="publish-principal-findings",principalAction=action["id"])
        return True

    def publish_principal_findings(self,run,candidate):
        storage = self.evidence_storage()
        live = self.confirm_unchanged(run)
        if live is None:
            return False
        action = live["actions"][candidate["principalAction"]]
        result = run.seam.principal_write(run.binding,run.observation,candidate,action,storage,run.lock.fileno())
        updated = run.seam.observe(run.binding,run.slot)
        if updated["branch"]!=run.observation["branch"] or not updated["train"] or any(
                updated["train"].get(k)!=run.train.get(k) for k in ("pr","base","head","merge")):
            raise Refused("train changed during principal findings publication")
        run.observation = updated
        run.preparation = dict(candidate,principalReport=result,next="drop-principal-findings" if result["drops"]
                               else "resolve-train-security-findings" if result.get("aggregate",{}).get("passed") is False
                               else "verify-promotion-exemptions")
        return True

    def compare_matrix_baseline(self,run,candidate):
        matrix = candidate["matrix"]
        baseline = run.saved.get("baselines",{}).get(matrix["input"])
        if baseline is None:
            storage = self.evidence_storage()
            path = run.seam.source(self.source_cache(),run.binding,run.train)
            if path.name != candidate["source"]:
                raise Refused("baseline source differs from the train matrix")
            result = run.seam.compare(run.binding,path,run.train,matrix_image(self.cfg),matrix,storage)
            baseline = dict(verdict=result["verdict"],evidence=save_bytes(storage,canonical(result)))
        following = {"blocked":"resolve-matrix-failures","verify-bugs":"verify-baseline-bugs",
                     "passed":"assess-principal-security" if candidate["principal"] else "verify-promotion-exemptions"}
        run.preparation = dict(candidate,baseline=baseline,next=following[baseline["verdict"]])
        return True

    def resolve_matrix_failures(self,run,candidate):
        path = run.seam.source(self.source_cache(),run.binding,run.train)
        run.preparation = isolate_matrix_failure(run.binding,path,run.train,matrix_image(self.cfg),candidate,
                                                 read_record,self.evidence_storage(),run.seam.measure)
        return True

    def verify_baseline_bugs(self,run,candidate):
        storage = self.evidence_storage()
        comparison = json.loads(read_plan(storage,candidate["baseline"]["evidence"]))
        matches = run.seam.bugs(run.binding,comparison)
        following = "assess-principal-security" if candidate["principal"] else "verify-promotion-exemptions"
        if comparison.get("trainFailures"):
            following = "resolve-matrix-failures"
        if not matches["verified"]:
            following = "await-baseline-bugs" if candidate.get("filing") else "file-baseline-bugs"
        run.preparation = dict(candidate,bugs=save_bytes(storage,canonical(matches)),next=following)
        return True

    def file_baseline_bugs(self,run,candidate):
        storage = self.evidence_storage()
        comparison = json.loads(read_plan(storage,candidate["baseline"]["evidence"]))
        matches = json.loads(read_plan(storage,candidate["bugs"]))
        if self.confirm_unchanged(run) is None:
            return False
        journal = Path(self.cfg["witness"]).with_suffix(".baseline-filings")/candidate["matrix"]["input"]
        receipt = run.seam.file_bugs(run.binding,run.train,comparison,matches,storage,journal,run.lock.fileno())
        run.preparation = dict(candidate,filing=receipt,next="await-baseline-bugs")
        return True

    def step_for(self,name):
        """The handler for a promotion preparation step, or None when the step is not this service's to run."""
        if name in promotion_finish.STEPS|promotion_rebuild.STEPS:
            return self.publish_train
        if name in {"screen-promotion-inventory","verify-promotion-exemptions"}:
            return self.screen_inventory
        return {"verify-train-matrix":self.verify_train_matrix,"assess-principal-security":self.assess_principal,
                "select-independent-principal":self.assess_principal,
                "review-principal-evidence":self.review_principal,"publish-principal-findings":self.publish_principal_findings,
                "compare-matrix-baseline":self.compare_matrix_baseline,"resolve-matrix-failures":self.resolve_matrix_failures,
                "verify-baseline-bugs":self.verify_baseline_bugs,"await-baseline-bugs":self.verify_baseline_bugs,
                "file-baseline-bugs":self.file_baseline_bugs,
                **{step:self.reject_unresolved for step in self.UNRESOLVED}}.get(name)

    # A preparation that ends here has no step left that this train can take: the train is rejected with the reason,
    # so its slot completes and its members ride the next train instead of waiting on a step nobody runs.
    UNRESOLVED = {"reconcile-principal-review-limit":"its principal review has no turn left",
                  "reconcile-matrix-evidence":"its matrix failures could not be attributed to one member",
                  "reconcile-existing-build-failure":"its build fails before any of its members"}
    # Steps the slot's own record answers: the stamp completes the slot, or the next pass prepares the train afresh.
    SETTLED = {"reject-train","empty-promotion","reload-rebuilt-record","repair-included-metadata",
               "resolve-train-security-findings"}

    # A probe or a build can fail for a reason that is gone a pass later (memory, a remote), so the step that led
    # here is run again this many times before the train is rejected. A principal review with no turn left gets no
    # turn back by waiting: it is rejected at once, and the next train's pull request has its own turns.
    AGAIN = {"reconcile-matrix-evidence":"resolve-matrix-failures","reconcile-existing-build-failure":"check-promotion-build"}
    RETRIES = 2

    def reject_unresolved(self,run,candidate):
        train = run.observation["train"]
        reason = self.UNRESOLVED[candidate["next"]]
        tried = candidate.get("unresolvedRetries",{}).get(candidate["next"],0)
        if candidate["next"] in self.AGAIN and tried<self.RETRIES:
            again = self.AGAIN[candidate["next"]]
            print(f"Train PR #{train['pr']} is at {candidate['next']} ({reason}): {again} is run again "
                  f"({tried+1} of {self.RETRIES}) before the train is rejected",file=sys.stderr,flush=True)
            kept = {key:value for key,value in candidate.items() if key not in ("unsettled","probeEvidence")}
            run.preparation = dict(kept,next=again,
                                   unresolvedRetries=dict(candidate.get("unresolvedRetries",{}),**{candidate["next"]:tried+1}))
            return True
        receipt = save_bytes(self.evidence_storage(),canonical(dict(
            step=candidate["next"],reason=reason,pr=train["pr"],head=train["head"],unsettled=candidate.get("unsettled"))))
        print(f"Process defect: train PR #{train['pr']} rejected at {candidate['next']}: {reason}; its members ride "
              "the next train, which is rejected the same way if the cause is not in this train",file=sys.stderr,flush=True)
        run.preparation = dict(candidate,next="reject-train",rejection=receipt)
        return True

    def unrecorded_for(self,run):
        """How many commits of a member's approved developer turns have no attribution note, read once for each head;
        a head that cannot be read counts none."""
        from .metadata_assessment import unrecorded
        owed = {}
        def count(change):
            key = (change["pr"],change["head"])
            if key not in owed:
                try:
                    owed[key] = unrecorded(self.cfg,run.state,run.binding,change["pr"],change["head"],change.get("issue"))
                except (Refused,OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError):
                    owed[key] = 0
            return owed[key]
        return count

    def prepare_train(self,run):
        """Prepare an open train for its next step; False ends the whole pass."""
        run.saved = run.state["jobs"][run.slot]
        run.current = run.saved.get("preparation") or {}
        if self.needs_preparation(run):
            resumed = promotion_rebuild.published_before(run.binding,run.observation,run.current,self.evidence_storage(),
                                                         read_record)
            if resumed:
                # The slot records the publication first; the metadata step runs on the next pass, from that record.
                print(f"Train PR #{run.train['pr']} was rebuilt and published before this broker started: its "
                      "metadata step is taken up",file=sys.stderr,flush=True)
                run.preparation = resumed
                return True
            options = {}
            if run.seam.prepare is prepare_open_train:
                options["unrecorded"] = self.unrecorded_for(run)
            run.preparation = run.seam.prepare(run.binding,run.observation,**options)
            if "excluded" in run.current and "excluded" not in run.preparation:
                # What the rebuild left out of this train is recorded with it, whichever step the preparation is at.
                run.preparation = dict(run.preparation,excluded=run.current["excluded"])
            if run.preparation.get("next")=="repair-included-metadata":
                # Each refused block has an owner, and the train waits on it for a bounded number of passes.
                from .metadata_owners import settle
                def fence():
                    if not self.enabled():
                        raise Refused("this broker no longer leads the project")
                run.preparation = settle(self.cfg,run.state,run.binding,run.preparation,run.current,fence=fence)
        candidate = run.preparation or run.current
        step = self.step_for(candidate["next"])
        if not step and candidate["next"] not in self.SETTLED:
            # A step no handler runs would leave the slot reserved for ever behind a pass that reports success.
            raise Refused(f"promotion step {candidate['next']} has no handler")
        return step(run,candidate) if step else True

    def advance_slot(self,run):
        """Observe one slot, reconcile or prepare its train, then stamp the result; False ends the whole pass."""
        run.observation = run.seam.observe(run.binding,run.slot)
        run.report = run.preparation = None
        run.train = run.observation["train"]
        if run.train and run.train["merge"]:
            if not self.enabled():
                return False
            run.report = run.seam.reconcile(run.binding,run.observation,run.lock.fileno())
        elif run.train and not self.prepare_train(run):
            return False
        if run.preparation is not None:
            if not self.enabled():
                return False
            if run.seam.observe(run.binding,run.slot) != run.observation:
                raise Refused("train changed while preparing the promotion")
        stamp_promotion(self.store,self.cfg["machine"],run.state["epoch"],run.slot,run.observation,run.report,run.preparation)
        return True

    def advance(self, *, observe=observe_train, reconcile=reconcile_train, prepare=prepare_open_train,
                source=train_source, measure=snapshot_matrix, compare=compare_baseline, bugs=baseline_bugs,
                file_bugs=file_baseline_bugs,screen=promotion_screen,principal_source=principal_packet,principal_write=publish_principal):
        if not self.enabled():
            return
        seam = SimpleNamespace(observe=observe,reconcile=reconcile,prepare=prepare,source=source,measure=measure,
                               compare=compare,bugs=bugs,file_bugs=file_bugs,screen=screen,
                               principal_source=principal_source,principal_write=principal_write)
        lock_path = Path(self.cfg["witness"]).with_suffix(".promotion-lock")
        with lock_path.open("a+b") as lock:
            try:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                return
            _,state = self.store.read()
            if not state or (state.get("owner") or {}).get("machine") != self.cfg["machine"]:
                return
            if any(record["job"] == "train-promotion" and record.get("result") == "rejected-train"
                   for record in state.get("jobs",{}).values()):
                if reopen_rejected(self.store,self.cfg["machine"],project_binding(self.cfg["worktree"]),observe):
                    _,state = self.store.read()
            self.sweep_drafts(state)
            pending = [slot for slot,record in state.get("jobs",{}).items()
                       if record["job"] == "train-promotion" and record["state"] != "complete"]
            if not pending:
                return
            binding = project_binding(self.cfg["worktree"])
            if binding["slug"] != state["project"]:
                raise Refused("promotion checkout belongs to another project")
            if "matrixExecutor" in self.cfg:
                binding["matrixExecutor"] = self.cfg["matrixExecutor"]
            failed = None
            for slot in sorted(pending):
                if not self.enabled():
                    return
                try:
                    if not self.advance_slot(SimpleNamespace(seam=seam,binding=binding,slot=slot,lock=lock,state=state)):
                        return
                except Exception as error:
                    # One slot that cannot advance never keeps a later slot from its train: the later slots are
                    # advanced in this same pass, and the first failure is then reported and counted as before.
                    failed = failed or error
                    _,state = self.store.read()
            if failed:
                raise failed

    def sweep_drafts(self,state):
        """Every half hour, close the draft trains of slots a later slot has followed; a failure only says so."""
        if time.monotonic() < getattr(self,"sweep_at",0):
            return
        self.sweep_at = time.monotonic()+1800
        from .train_cleanup import close_superseded_trains
        try:
            binding = project_binding(self.cfg["worktree"])
            if binding["slug"] == state["project"]:
                for number in close_superseded_trains(binding,state):
                    print("Superseded draft train closed",number,file=sys.stderr,flush=True)
        except (Refused,OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError) as error:
            print("Superseded train sweep pending",fault(error),*([str(error)[:400]] if isinstance(error,Refused) else []),
                  file=sys.stderr,flush=True)

    def poll(self):
        if not self.enabled() or time.monotonic() < self.next_at:
            return
        if self.future:
            if not self.future.done():
                return
            from .defects import Repeated
            if not hasattr(self,"repeated"):
                self.repeated = Repeated(self.cfg,"train-reconciliation","train reconciliation")
            pace = 60
            try:
                self.future.result()
                self.repeated.passed()
            except Exception as error:
                # A refusal or a lost revision is worded by the process itself and names the cause. The same failure
                # is said once, tried less often as it repeats, and raised as a process defect when it lasts.
                words = " ".join([fault(error),*([str(error)[:400]] if isinstance(error,(Refused,RuntimeError)) else [])])
                fresh,pace = self.repeated.failed(words)
                if fresh:
                    print("Train reconciliation pending",words,file=sys.stderr,flush=True)
            self.next_at = time.monotonic()+pace
            from .build_checks import run_train_step
            self.future = self.pool.submit(run_train_step,self.enabled,self.advance)
            return
        self.next_at = time.monotonic()+60
        from .build_checks import run_train_step
        self.future = self.pool.submit(run_train_step,self.enabled,self.advance)

    def close(self):
        self.pool.shutdown(wait=True)
