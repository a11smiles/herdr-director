"""Fresh host enrollment binds an independently signed handoff to an ephemeral machine challenge."""
import secrets
import time
from pathlib import Path
import json
import fcntl

from .dispatch import Refused


def challenge(directory,project,machine,*,clock=time.time):
    directory=Path(directory)
    directory.mkdir(mode=0o700,parents=True,exist_ok=True)
    request={"type":"commission","project":project,"machine":machine,
             "nonce":secrets.token_hex(32),"expires":int(clock())+300}
    with (directory/request["nonce"]).open("x") as f:json.dump(request,f)
    return request


def enroll(directory,request,attestation,signature,trust,store,witness,*,clock=time.time):
    directory=Path(directory)
    nonce=request.get("nonce")
    if not isinstance(nonce,str) or len(nonce)!=64 or any(x not in "0123456789abcdef" for x in nonce):
        raise Refused("invalid commissioning nonce")
    path=directory/nonce
    with path.open("r+") as f:
        fcntl.flock(f,fcntl.LOCK_EX)
        saved=json.load(f)
        if saved!=request or request["expires"]<=clock():raise Refused("challenge expired or already used")
        trust.verify(attestation,signature,"process-handoff")
        if attestation.get("challenge")!=request or attestation.get("previousOwnerFenced") is not True:
            raise Refused("handoff is not a fresh fenced owner attestation")
        head,state=store.read()
        if not head or head!=attestation.get("head") or state["project"]!=request["project"]:
            raise Refused("handoff differs from the observed signed head")
        fence = state.get("retirement")
        if (not isinstance(fence, dict) or state.get("owner") is not None
                or fence.get("successor") != request["machine"]
                or type(fence.get("epoch")) is not int or state.get("epoch") != fence["epoch"] + 1):
            raise Refused("signed journal lacks a retirement for this successor")
        witness.observe(request["project"],head,lambda a,b:a==b,commission=True)
        f.seek(0);f.truncate();json.dump({"consumed":nonce},f);f.flush()
