"""Move project evidence through an existing SSH connection or an owner-private local inbox."""
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from .config import private_configuration
from .dispatch import Refused
from .handoff import SHA256, private_dir, regular, restore


def project_key(slug):
    return hashlib.sha256(slug.encode()).hexdigest()


def addresses(project,digest):
    if not SHA256.fullmatch(project) or not SHA256.fullmatch(digest):
        raise Refused("handoff needs a project identifier and archive digest")


def incoming(home, project, digest):
    addresses(project,digest)
    return private_dir(home/"state"/"incoming"/project)/digest


def receive(home, project, digest, size, stream):
    if type(size)!=int or size<1:
        raise Refused("handoff needs a positive archive size")
    target=incoming(home,project,digest)
    with tempfile.NamedTemporaryFile(dir=target.parent,delete=False) as out:
        scratch=Path(out.name)
        try:
            h=hashlib.sha256()
            remaining=size
            while remaining:
                block=stream.read(min(1024*1024,remaining))
                if not block:
                    raise Refused("truncated handoff transfer")
                remaining-=len(block)
                h.update(block)
                out.write(block)
            if stream.read(1) or h.hexdigest()!=digest:
                raise Refused("handoff transfer length or digest differs")
            out.flush()
            os.fsync(out.fileno())
            os.replace(scratch,target)
        finally:
            scratch.unlink(missing_ok=True)
    return target


def transmit(home, project, digest, stream):
    addresses(project,digest)
    cfg=private_configuration(home/"brokers"/(project+".json"))
    if project_key(cfg["project"])!=project:
        raise Refused("handoff transfer belongs to another registered project")
    path=Path(cfg["witness"]).with_suffix(".handoffs")/digest
    with regular(path) as source:
        shutil.copyfileobj(source,stream,1024*1024)


def restore_retirement(cfg,state,record,*,home=None):
    home=home or Path.home()/".process"
    project=project_key(cfg["project"])
    digest=record["sha256"]
    if state["retirement"]["owner"]["machine"] == cfg["machine"]:
        archive = Path(cfg["witness"]).with_suffix(".handoffs") / digest
        addresses(project, digest)
        restore(cfg, state, record, archive)
        return
    local=incoming(home,project,digest)
    if not local.exists():
        old=state["retirement"]["owner"]["machine"]
        peer=cfg.get("handoffPeers",{}).get(old,old)
        if not isinstance(peer,str) or not re.fullmatch(r"(?:[\w.][\w.-]*@)?[\w.][\w.-]*",peer,re.ASCII):
            raise Refused("no SSH destination for the retiring project owner")
        remote=f'python3 -B ~/.process/bin/process handoff-send --project-id {project} --sha256 {digest}'
        cmd=["ssh","-o","BatchMode=yes","-o","StrictHostKeyChecking=yes","-o","ConnectTimeout=10",
             "-o","ServerAliveInterval=15","-o","ServerAliveCountMax=3","--",peer,remote]
        with tempfile.TemporaryFile(dir=local.parent) as copy:
            run=subprocess.run(cmd,stdin=subprocess.DEVNULL,stdout=copy,stderr=subprocess.PIPE,timeout=900)
            if run.returncode or copy.tell()!=record["size"]:
                raise Refused("the retiring broker's private handoff archive is unavailable")
            copy.seek(0)
            receive(home,project,digest,record["size"],copy)
    restore(cfg,state,record,local)
