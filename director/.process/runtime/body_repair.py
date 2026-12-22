"""A pull request description that only holds a local path is corrected by the process, not sent back to a worker.

The delivery check faults a description that names a path of the machine that wrote it (/tmp/..., /Users/...). Nothing in
the checkout holds that text and the fix is no judgment: the path is a file name once its directory is taken off. The
process reads the description from the pull request, takes the directories off the paths outside the current QA report (the
report is kept word for word), writes it back, and measures the head again. It does this once for each head; a description
that still fails after that, or whose paths sit inside the QA report, goes to the architect who wrote it as before."""
import json
import re
import sys

from .dispatch import Refused
from .plans import read_plan

PREFIX="the body holds a local path: "
LOCAL_PATH=re.compile(r"(?<![\w.])(?<![\w.]/)/(?:Users|private|tmp)/\S*")
TRAIL=re.compile(r"[`'\".,;:)\]>*]+$")
FAILURES=(Refused,OSError,ValueError,KeyError,TypeError,AttributeError)


def plain(match):
    """The path with its directories taken off, and whatever closed it (a quote, a bracket, a full stop) kept."""
    text=match.group(0)
    tail=TRAIL.search(text)
    core,rest=(text[:tail.start()],text[tail.start():]) if tail else (text,"")
    return (core.rstrip("/").rsplit("/",1)[-1] or "a local directory")+rest


def mend(body,report):
    """The body with the directories off every local path outside the QA report, or None when the report is not in it or
    a local path is left."""
    if report not in body:
        return None
    before,after=body.split(report,1)
    mended=LOCAL_PATH.sub(plain,before)+report+LOCAL_PATH.sub(plain,after)
    return None if LOCAL_PATH.search(mended.replace(report,"",1)) else mended


def repair(binding,state,issue,storage,result,*,read=None,write=None,load=read_plan):
    """The journal changes after the description was corrected ({} when the next pass measures it again), or None when the
    process cannot or has already done it for this head."""
    from .gate_findings import body_problems
    task=state["tasks"][str(issue)]
    published=task.get("publication") or {}
    head=result.get("head")
    problems=body_problems(result)
    if (not problems or not all(text.startswith(PREFIX) for text in problems) or not published.get("pr")
            or head in task.get("bodyRepaired",[]) or published.get("head")!=head):
        return None
    if read is None:
        from .tracker import query as read
    if write is None:
        from .task_publication import update_description as write
    try:
        report=json.loads(load(storage.with_suffix(".qa-evidence"),state["actions"][task["qaReceipt"]]["assessment"]))["report"]
        pull=read(["api",f'repos/{binding["slug"]}/pulls/{published["pr"]}'])
        body=pull.get("body")
        if (pull.get("state")!="open" or (pull.get("head") or {}).get("sha")!=head or not isinstance(body,str)
                or not isinstance(report,str) or not report.strip()):
            return None
        mended=mend(body,report)
        if mended is None or mended==body:
            return None
        write(binding,published["pr"],mended)
    except FAILURES as error:
        print(f"Task #{issue} description local paths not corrected by the process: {error}",file=sys.stderr,flush=True)
        return None
    print(f"Task #{issue} PR #{published['pr']} description held {len(problems)} local path(s): the process took the "
          "directories off them outside the QA report and measures the head again; no worker is sent",file=sys.stderr,flush=True)
    return dict(bodyRepaired=[*task.get("bodyRepaired",[]),head])
