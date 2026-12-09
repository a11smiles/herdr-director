"""Read current-iteration repair evidence and route only already-authorized task work."""
from pathlib import Path
import hashlib
import json

from .authority import canonical
from .dispatch import Refused, check_epoch
from .jobs import start_slot
from .journal import Conflict
from .migration import linked_pull_inventory
from .plans import read_plan, save_bytes
from .iteration import selected_iteration
from .tracker import query,selection_queue,status_queue


def thread_pages(slug, route, read):
    pages = read(["api","--paginate","--slurp",f"repos/{slug}/{route}?per_page=100"])
    if not isinstance(pages,list) or not all(isinstance(page,list) for page in pages):
        raise Refused("review and repair needs complete comment pages")
    comments = [row for page in pages for row in page]
    if len({row["id"] for row in comments}) != len(comments):
        raise Refused("duplicate comment in review and repair inventory")
    return comments


def inventory(binding,today,*,read=query):
    queue = selection_queue(binding,today,read=read,selected=selected_iteration(binding),include_items=True)
    items = []
    for row in queue["issues"]:
        if row["status"] != "Not Ready":
            continue
        issue = row["issue"]
        links = linked_pull_inventory(binding,issue,read=read)
        item = dict(issue=issue, status="Not Ready", item=row["item"], pulls=[],
                    comments=thread_pages(binding["slug"],f"issues/{issue}/comments",read))
        for pr in links["pulls"]:
            if pr["state"] == "OPEN":
                route = f"pulls/{pr['pr']}"
                item["pulls"].append(dict(pr=pr["pr"],head=pr["head"],
                    comments=thread_pages(binding["slug"],route+"/comments",read),
                    reviews=thread_pages(binding["slug"],route+"/reviews",read)))
        items.append(item)
    review = status_queue(binding,"Needs Review",read=read)
    return dict(iteration=queue["iteration"],items=items,needsReview=[row["issue"] for row in review["items"]])


def conflict_for_pull(drops, pull):
    latest = next((drop for drop in reversed(drops)
                   if drop["pr"] == pull["pr"] and drop["head"] == pull["head"]), None)
    return latest if latest and latest["reason"] == "conflict" else None


def rejection_for_assignment(state, observation):
    queue = state.get("repairQueue", {})
    if queue.get("epoch") != state["epoch"] or observation.get("next") != "resume-existing-pr":
        return None
    for route in queue["routes"]:
        rejection = route.get("trainRejection")
        if route["issue"] == observation["issue"] and route["next"] == "verify-existing-pr" and rejection:
            if conflict_for_pull([rejection["drop"]], observation):
                return rejection
    return None


def repair_record(storage, job):
    publication = job.get("publication")
    if publication:
        digest = publication["record"]
        record = json.loads(read_plan(storage, digest))
        if (record["train"], record["head"]) != (publication["branch"], publication["head"]):
            raise Refused("train repair record differs from its publication")
        return digest, record
    if job.get("result") == "empty-train" and job.get("assembly"):
        digest = job["receipt"]
        packet = json.loads(read_plan(storage, digest))
        if "result" in packet and "record" in packet:
            from .assembly_publish import verify_drop_receipts
            result, record = packet["result"], packet["record"]
            if result["exit"] or result["pr"] or result["pushed"] or result["problems"] or record["included"]:
                raise Refused("unexpected empty train publication")
            run = json.loads(read_plan(storage, job["assembly"]))["run"]
            verify_drop_receipts(record, run, result, job)
            return digest, dict(record, dropped=[r for r in record["dropped"]
                                                 if r["run"] == run and r["reason"] in {"conflict","build"}])


def published_conflicts(cfg, state, pulls):
    storage = Path(cfg["witness"]).with_suffix(".build-evidence")
    candidates = {(pull["pr"], pull["head"]): pull for pull in pulls}
    found = {}
    for _, job in sorted(state.get("jobs", {}).items(), reverse=True):
        if not candidates:
            break
        if job["job"] != "train-build" or job["state"] != "complete":
            continue
        observed = repair_record(storage, job)
        if not observed:
            continue
        digest, record = observed
        for member in record["included"]:
            candidates.pop((member["pr"], member["head"]), None)
        rejected = {(row["pr"], row["head"]) for row in record["dropped"]}
        for key in rejected & candidates.keys():
            pull = candidates.pop(key)
            drop = conflict_for_pull(record["dropped"], pull)
            if drop:
                found[key] = dict(record=digest, train=record["train"], drop=drop)
    return found


def collect(cfg,store,epoch,slot,binding,today,*,read_inventory=inventory):
    _, current = store.read()
    if (current.get("owner") or {}).get("machine") != cfg["machine"] or current["project"] != binding["slug"]:
        raise Refused("repair inventory requires the owning project and machine")
    _, existing = start_slot(store,epoch,"review-repair",slot,{"review-repair"})
    if existing["state"] == "complete":
        return existing
    packet = read_inventory(binding,today)
    evidence = save_bytes(Path(cfg["witness"]).with_suffix(".repair-evidence"),canonical(packet))
    for _ in range(8):
        tip,state = store.read()
        check_epoch(state,epoch)
        if (state.get("owner") or {}).get("machine") != cfg["machine"]:
            raise Refused("repair inventory lost ownership")
        record = state["jobs"][slot]
        if record["state"] == "complete":
            return record
        routes = []
        previous = state.get("repairQueue",{})
        prior_routes = {r["issue"]:r for r in previous.get("routes",[])} if previous.get("epoch")==epoch else {}
        conflicts = published_conflicts(cfg, state, (pull for item in packet["items"] for pull in item["pulls"]))
        for item in packet["items"]:
            issue = item["issue"]
            task = state.get("tasks",{}).get(str(issue))
            if str(issue) in state.get("landedTasks",{}):
                continue
            material = hashlib.sha256(canonical(item)).hexdigest()
            route = dict(issue=issue, evidence=evidence, material=material)
            for pull in item["pulls"]:
                conflict = conflicts.get((pull["pr"], pull["head"]))
                if conflict:
                    route["trainRejection"] = conflict
                    break
            if task and task.get("active"):
                route.update(next="observe-current-action",receipt=task["active"])
            elif task and task.get("scope_evidence") and task["stage"] not in {"done","complete"}:
                from .task_recovery import assignment
                route.update(next="reconcile-existing-assignment",assignment=assignment(state,str(issue),task))
            else:
                route.update(next="verify-existing-pr",pulls=[dict(pr=p["pr"],head=p["head"]) for p in item["pulls"]])
                prior = prior_routes.get(issue,{})
                if prior.get("material")==material and (prior.get("selection") or {}).get("receipt"):
                    route["selection"] = prior["selection"]
            routes.append(route)
        record.update(state="complete",receipt=evidence,iteration=packet["iteration"],routes=routes,
                      needsReview=packet["needsReview"])
        state["repairQueue"] = dict(slot=slot,epoch=epoch,routes=routes,evidence=evidence)
        try:
            store.append(tip,state)
            return record
        except Conflict:
            continue
    raise Conflict("review and repair ownership changed during inventory")


def route_existing(director):
    """Adopt a verified Not Ready item through the normal limited selection path."""
    if not director.enabled() or not director.cfg.get("automaticSources"):
        return
    _,state = director.store.read()
    queue = state.get("repairQueue",{})
    epoch = state["epoch"]
    if (queue.get("epoch") != epoch or (state.get("owner") or {}).get("machine") != director.cfg["machine"]
            or state.get("retirement")):
        return
    for route in queue["routes"]:
        issue = route["issue"]
        selection = route.get("selection") or {}
        if (route["next"] != "verify-existing-pr" or not route["pulls"] or str(issue) in state.get("tasks",{})
                or str(issue) in state.get("landedTasks",{}) or selection.get("receipt")
                or route.get("checkedSlot")==queue["slot"]):
            continue
        from .broker import CapacityFull,require_capacity
        try:
            require_capacity(state,director.broker.capacity,issue)
        except CapacityFull:
            continue
        result = director.select((),list(map(int,state.get("tasks",{}))),(),epoch,eligible={issue},required_status="Not Ready")
        # Other routes and receipts may have progressed while the tracker was read.
        for _ in range(8):
            tip,live = director.store.read()
            check_epoch(live,epoch)
            current = live.get("repairQueue",{})
            if (current.get("slot") != queue["slot"] or current.get("evidence") != queue["evidence"]
                    or not director.enabled() or live["owner"]["machine"] != director.cfg["machine"]):
                return
            row = next(r for r in current["routes"] if r["issue"] == issue)
            if row.get("selection")!=route.get("selection") or row.get("checkedSlot")==queue["slot"]:
                return
            row["selection"] = result
            row["checkedSlot"] = queue["slot"]
            try:
                director.store.append(tip,live)
                return
            except Conflict:
                continue
        raise Conflict("repair selection needs reconciliation")
