"""Observe an admitted QA command inside the exact container assigned to its receipt."""
import json
import os
from pathlib import Path
import re
import stat
import subprocess

from .worker_receipts import action_area


def reported_tests(area,receipt):
    for path in (area/"outbox").glob("test-*.json"):
        ident=path.stem[5:]
        if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}",ident):
            continue
        try:
            fd=os.open(path,os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW)
            with os.fdopen(fd,"rb") as stream:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    continue
                row=json.loads(stream.read(513))
            if (row.get("receipt")==receipt and row.get("run")==ident and type(row.get("pid"))==int and row["pid"]>0
                    and row.get("state") in ("running","exited")):
                yield row
        except (ValueError,OSError,AttributeError):
            continue


def command_state(cfg,receipt,prior=None,*,lead=None,run=subprocess.run):
    area=action_area(cfg,receipt)
    reports=list(reported_tests(area,receipt))
    if not reports and prior is None:
        return dict(state="unknown")
    def docker(*arguments):
        return run(["docker",*arguments],timeout=12,capture_output=True,text=True,check=True).stdout
    owner_area=action_area(cfg,lead) if lead else area
    commands="/run/process-grant/"+("team-stages/"+receipt+"/grant/" if lead else "")+"qa-commands.json"
    selection=("ps","-aq","--no-trunc","--filter","label=process.worker="+(lead or receipt),"--filter",
               "label=process.worker.project="+cfg["project"])
    containers=docker(*selection).splitlines()
    if len(containers)!=1 or not re.fullmatch("[0-9a-f]{64}",containers[0]):
        return dict(state="exited",**prior) if not containers and prior else dict(state="unknown")
    container=containers[0]
    try:
        info,=json.loads(docker("inspect","--type","container",container))
    except subprocess.CalledProcessError:
        remaining=docker(*selection).splitlines()
        if container in remaining:
            raise
        if not remaining and prior and prior["container"]==container:
            return dict(state="exited",**prior)
        return dict(state="unknown")
    if (info["Id"]!=container or info["Image"]!=cfg["workerImage"] or not any(
            m["Destination"]=="/run/process-grant" and Path(m["Source"]).resolve()==(owner_area/"grant").resolve() and not m["RW"]
            for m in info["Mounts"])):
        return dict(state="unknown")
    inspector=("const fs=require('fs'),path=require('path'); const [commands,pid,run,receipt]=process.argv.slice(1);"
               "try { const e=fs.readFileSync('/proc/'+pid+'/environ','utf8').split('\\0');"
               "const a=fs.readFileSync('/proc/'+pid+'/cmdline','utf8').split('\\0').slice(0,-1);"
               "const approved=JSON.parse(fs.readFileSync(commands,'utf8'));"
               "const match=approved.some(c=>(c[0]===a[0]||c[0]===path.basename(a[0]||''))&&"
               "JSON.stringify(c.slice(1))===JSON.stringify(a.slice(1)));"
               "console.log(e.includes('PROCESS_TEST_RUN='+run)&&e.includes('PROCESS_TEST_RECEIPT='+receipt)&&match?'live':'gone');"
               "} catch(err){console.log(['ENOENT','ESRCH'].includes(err.code)?'gone':'unknown')}")
    seen={row["run"]:row["pid"] for row in reports}
    if prior:
        if prior["container"]!=container:
            return dict(state="unknown")
        seen[prior["run"]]=prior["pid"]
    exited=False
    for ident,pid in seen.items():
        result=docker("exec",container,"node","-e",inspector,commands,str(pid),ident,receipt).strip() if info["State"]["Running"] else "gone"
        if result=="live":
            return dict(state="running",run=ident,pid=pid,container=container)
        if prior and ident==prior["run"] and result=="gone":
            exited=True
    return dict(state="exited",**prior) if exited else dict(state="unknown")


def release_stalled_qa(cfg,store,receipt,enabled):
    _,state=store.read()
    row=state["actions"][receipt]
    if row.get("architectRequest",{}).get("selfStage")=="qa":
        return
    subject=(row.get("missingVerdict") or {}).get("exitedTest")
    def still_owned(live):
        action=live["actions"].get(receipt) or {}
        return (enabled() and live["owner"]==state["owner"] and live["epoch"]==state["epoch"]
                and not live.get("retirement") and action.get("status")=="settled" and not action.get("capacityReleased")
                and (action.get("missingVerdict") or {}).get("exitedTest")==subject)
    if not subject or (state.get("owner") or {}).get("machine")!=cfg["machine"] or not still_owned(state):
        return
    # A newer test or an unverifiable container leaves the original worker intact.
    if command_state(cfg,receipt,subject)["state"]!="exited":
        return
    identity=subject["container"]
    def remaining():
        result=subprocess.run(["docker","ps","-q","--no-trunc","--filter","id="+identity,"--filter",
                               "label=process.worker="+receipt,"--filter","label=process.worker.project="+cfg["project"]],
                              text=True,capture_output=True,check=True,timeout=15)
        return result.stdout.splitlines()
    present=remaining()
    if present==[identity]:
        if not still_owned(store.read()[1]):
            return
        subprocess.run(["docker","stop","--time","5",identity],check=True,capture_output=True,timeout=30)
    if remaining():
        return
    tip,live=store.read()
    if still_owned(live):
        live["actions"][receipt]["capacityReleased"]=dict(container=identity,grantRetained=True)
        store.append(tip,live)
