"""Locate an introduced train failure at an adjacent passing and failing PR boundary."""
import subprocess

from .dispatch import Refused
from .train_source import git


def ancestor(repo,older,newer):
    result = subprocess.run(["git","--no-replace-objects","-C",repo,"merge-base","--is-ancestor",older,newer],
                            capture_output=True,timeout=120)
    if result.returncode not in (0,1):
        raise Refused("cannot verify a train prefix")
    return result.returncode==0


def train_prefixes(repo,record):
    """Recover the actual commits, including generated-file resolutions made during assembly."""
    head = record["head"]
    previous = record["base"]
    prefixes = [previous]
    merges = None
    for row in record["included"]:
        incoming = row["head"]
        if ancestor(repo,previous,incoming):
            previous = incoming
        elif not ancestor(repo,incoming,previous):
            if merges is None:
                lines = git(repo,"rev-list","--merges","--parents",record["base"]+".."+head).splitlines()
                merges = [line.split() for line in lines]
            matches = [oid for oid,*parents in merges if parents==[previous,incoming]]
            if len(matches)!=1:
                raise Refused("ambiguous integration commit in the train's ordered history")
            previous = matches[0]
        prefixes.append(previous)
    if prefixes[-1]!=head:
        raise Refused("ordered PR boundaries do not reproduce the published train head")
    return prefixes


def next_probe(prefixes,observed):
    """Only a measured pass/fail pair can identify a culprit. Keys survive JSON journal round trips."""
    end = len(prefixes)-1
    if end<1 or observed.get(str(end),{}).get("passed") is not False:
        raise Refused("bisection requires a measured failing final train")
    if "0" not in observed:
        return dict(next="probe",index=0)
    if observed["0"]["passed"] is not True:
        return dict(next="failure-predates-selection",evidence=observed["0"]["evidence"])
    lo,hi = 0,end
    while hi-lo>1:
        index = (hi+lo)//2
        if str(index) not in observed:
            return dict(next="probe",index=index)
        if observed[str(index)]["passed"]:
            lo = index
        else:
            hi = index
    if prefixes[lo]==prefixes[hi]:
        return dict(next="failure-not-reproducible",evidence=observed[str(hi)]["evidence"])
    return dict(next="identified",index=hi,passing=observed[str(lo)]["evidence"],failing=observed[str(hi)]["evidence"])
