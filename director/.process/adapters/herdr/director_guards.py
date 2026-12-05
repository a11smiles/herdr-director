"""Read the owning Director's watch and safely release abandoned worker containers."""
import argparse
import json
import os
from pathlib import Path
import stat
import subprocess
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from runtime.director_client import request


def parser():
    found=argparse.ArgumentParser(prog="director-guards",allow_abbrev=False)
    steps=found.add_subparsers(dest="operation",required=True)
    for name in ("sessions","watch","reap","supervise"):
        child=steps.add_parser(name,allow_abbrev=False)
        child.add_argument("--worktrees",help="historical checkout hint")
        if name in {"watch","supervise"}:
            child.add_argument("--director-state")
            child.add_argument("--guard-state")
        if name=="watch":
            child.add_argument("--once",action="store_true")
            child.add_argument("--at")
        if name=="reap":
            child.add_argument("--log")
            child.add_argument("--lock-dir")
            child.add_argument("--agent-temp",action="append")
        if name=="supervise":
            child.add_argument("--events")
            child.add_argument("--reap-log")
    return found


def append_report(path,record):
    if not path:return
    fd=os.open(path,os.O_WRONLY|os.O_APPEND|os.O_CREAT|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
    with os.fdopen(fd,"a") as stream:
        info=os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode&0o077:
            raise ValueError("guard report must be an owner-private regular file")
        stream.write(json.dumps(record,sort_keys=True)+"\n")


def execute(args,broker=request):
    if args.operation=="sessions":
        return broker("sessions")["live"]
    output={}
    if args.operation in {"watch","supervise"}:
        output["watch"]=broker("resume")["brief"]
        append_report(getattr(args,"events",None),output["watch"])
    if args.operation in {"reap","supervise"}:
        cleaned=[]
        for receipt in broker("cleanup-candidates"):
            worker=broker("session",receipt)
            if worker["delivery"]=="settled" and worker["herdr"] in {"finished","absent"}:
                cleaned.append(dict(receipt=receipt,result=broker("reap-session",receipt)))
                append_report(getattr(args,"log",None) or getattr(args,"reap_log",None),cleaned[-1])
        output["cleanup"]=cleaned
    return output


if __name__=="__main__":
    try:
        print(json.dumps(execute(parser().parse_args())))
    except (ValueError,KeyError,OSError,subprocess.SubprocessError) as error:
        print("director-guards: "+str(error),file=sys.stderr)
        sys.exit(3)
