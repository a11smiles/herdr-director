"""Reconcile abandoned, isolated worker containers against their project's signed receipts."""
import json
from pathlib import Path
import re
import subprocess

from .dispatch import Refused
from .herdr import owned_session
from .journal import Conflict, turns
from .worker_receipts import action_area


def cleanup_candidates(cfg,state,owner,run=subprocess.run):
    if state.get("owner")!=owner or owner["machine"]!=cfg["machine"] or state.get("retirement"):
        raise Refused("worker cleanup inventory requires current ownership")
    result=run(["docker","ps","--filter","label=process.worker.project="+cfg["project"],
                "--format",'{{.Label "process.worker"}}'],check=True,capture_output=True,text=True,timeout=20)
    found=set()
    for receipt in result.stdout.splitlines():
        action=state["actions"].get(receipt,{})
        if (re.fullmatch("[a-f0-9]{64}",receipt) and action.get("epoch")==state["epoch"]
                and action.get("status")=="settled"):
            found.add(receipt)
    for receipt,entry in state.get("workerCleanup",{}).items():
        if entry["state"]=="pending" and entry["epoch"]==state["epoch"]:
            found.add(receipt)
    return sorted(found)


def worker_images(cfg):
    """The registered worker image and the ones it replaced: a worker that started before a rebuild keeps its image."""
    return {cfg["workerImage"],*cfg.get("retiredWorkerImages",[])}


def measured_container(cfg,receipt,run):
    def docker(*args):
        return run(["docker",*args],timeout=20,capture_output=True,text=True,check=True).stdout
    identities=docker("ps","-q","--no-trunc","--filter","label=process.worker="+receipt,
                      "--filter","label=process.worker.project="+cfg["project"]).splitlines()
    if not identities:return None
    if len(identities)!=1 or not re.fullmatch("[0-9a-f]{64}",identities[0]):
        raise Refused("ambiguous worker container")
    ident=identities[0]
    info,=json.loads(docker("inspect","--type","container",ident))
    labels=info["Config"]["Labels"]
    grant=(action_area(cfg,receipt)/"grant").resolve()
    if (info["Id"]!=ident or info["Image"] not in worker_images(cfg) or labels.get("process.worker")!=receipt
            or labels.get("process.worker.project")!=cfg["project"] or not info["State"]["Running"]
            or not any(m["Destination"]=="/run/process-grant" and m["RW"] is False and
                       Path(m["Source"]).resolve()==grant for m in info["Mounts"])):
        raise Refused("worker container differs from its assigned grant")
    return ident


def reap_worker(cfg,store,owner,receipt,*,observe=owned_session,run=subprocess.run,enabled=lambda:True):
    for _ in turns(store, 8):
        tip,state=store.read()
        if not enabled():raise Refused("project dispatch is paused")
        worker=observe(cfg,state,owner,receipt)
        if worker["delivery"]!="settled" or worker["herdr"] not in {"finished","absent"}:
            raise Refused("cleanup requires a settled worker with no live terminal")
        container=measured_container(cfg,receipt,run)
        ledger=state.setdefault("workerCleanup",{})
        prior=ledger.get(receipt)
        if prior is None:
            if container is None:return dict(state="clear")
            ledger[receipt]=dict(state="pending",container=container,epoch=state["epoch"])
        elif prior["epoch"]!=state["epoch"] or container and prior["container"]!=container:
            raise Refused("worker cleanup identity changed")
        elif container is None:
            if prior["state"]=="clear":return prior
            ledger[receipt]=dict(prior,state="clear")
        else:
            if prior["state"]!="pending":raise Refused("previously cleared worker container has reappeared")
            if not enabled():raise Refused("project dispatch is paused")
            run(["docker","stop","--time","5",container],check=True,timeout=20,capture_output=True,text=True)
            if measured_container(cfg,receipt,run):
                raise Refused("worker container stop remains unconfirmed")
            ledger[receipt]=dict(prior,state="clear")
        try:
            store.append(tip,state)
        except Conflict:
            continue
        if ledger[receipt]["state"]=="clear":return ledger[receipt]
    raise Conflict("cleanup journal changed during delivery")
