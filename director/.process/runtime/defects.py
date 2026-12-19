"""Process defects that last: a step of the process itself that has failed pass after pass.

A defect is the process's own fault, never a question for the owner. It is said once in the broker log when it is
raised and once when it ends, it is kept on disk while it lasts, and the broker's read-only `places` command lists
every defect that is open. The step it names keeps being tried, less often."""
import json
import re
import sys
import time
from pathlib import Path

RAISE_AFTER=10                      # failed passes in a row before the defect is raised
PACES=(60,60,60,60,60,120,240,480)  # seconds before each next pass; the last one repeats
LOG_DIGEST=re.compile(r"\b[0-9a-f]{64}\b")
# A measured amount inside a reason ("3.05 GiB free memory") differs from pass to pass and is still the same failure.
MEASURE=re.compile(r"\b\d+\.\d+\b")


def folder(cfg):
    return Path(cfg["witness"]).with_suffix(".defects")


def open_defects(cfg):
    """Every defect on record, oldest first."""
    rows=[]
    try:
        files=sorted(folder(cfg).glob("*.json"))
    except OSError:
        return rows
    for path in files:
        try:
            rows.append(json.loads(path.read_text()))
        except (OSError,ValueError):
            continue
    return sorted(rows,key=lambda row:row.get("since",0))


def line(row,*,clock=time.time):
    if row.get("text"):
        # A standing condition the process found, not a step that fails pass after pass: it has its own words.
        return "Process defect: "+row["text"]
    minutes=max(0,int((clock()-row.get("since",clock()))//60))
    return "Process defect: %s has failed %d passes in a row over %d minutes: %s"%(row["step"],row["passes"],minutes,row["words"])


class Repeated:
    """Count the passes of one step that fail the same way, pace the next pass, and raise and end its defect."""

    def __init__(self,cfg,key,step,*,clock=time.time,out=None):
        self.cfg,self.key,self.step,self.clock=cfg,key,step,clock
        self.out=out or (lambda text:print(text,file=sys.stderr,flush=True))
        self.count,self.words,self.since,self.raised=0,None,None,False

    def failed(self,words):
        """Record one failed pass. Returns (whether to say the failure now, seconds until the next pass). The same
        failure is said once: a log digest that differs from pass to pass does not make it a new one."""
        same=MEASURE.sub("<n>",LOG_DIGEST.sub("<log>",words))
        fresh=same!=self.words
        if fresh:
            self.count,self.words,self.since=0,same,self.clock()
        self.count+=1
        if self.count>=RAISE_AFTER:
            row=dict(key=self.key,step=self.step,passes=self.count,since=self.since,words=words)
            try:
                folder(self.cfg).mkdir(mode=0o700,parents=True,exist_ok=True)
                (folder(self.cfg)/(self.key+".json")).write_text(json.dumps(row,sort_keys=True))
            except OSError:
                pass
            if not self.raised:
                self.raised=True
                self.out(line(row,clock=self.clock))
        return fresh,PACES[min(self.count-1,len(PACES)-1)]

    def passed(self):
        """Record a pass that did not fail: the count starts over and an open defect ends."""
        if self.raised:
            self.out("Process defect ended: %s works again after %d failed passes"%(self.step,self.count))
        if self.raised or self.count>=RAISE_AFTER:
            try:
                (folder(self.cfg)/(self.key+".json")).unlink()
            except OSError:
                pass
        self.count,self.words,self.since,self.raised=0,None,None,False
