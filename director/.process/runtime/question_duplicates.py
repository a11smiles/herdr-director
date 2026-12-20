"""One Question for one conflict, and so one Alert for it.

A review that finds two written sources in conflict files a Question for the owner. The same conflict comes back from a
later review worded differently, so a key made of its words is no key: a Question that cites an open Question by number,
or that names the same criterion of the same Requirement as an open Question filed for it, is that Question. It files
nothing, and a duplicate that was filed before is never asked of the owner in an Alert of its own."""
import json
from pathlib import Path
import re

from .plans import read_plan

CITED=re.compile(r"open Question #(\d+)")
PAIR=re.compile(r"[Cc]riterion (\d+) of #(\d+)")


def cited(*texts):
    """The numbers of the Questions these words cite."""
    return {int(number) for text in texts for number in CITED.findall(str(text or ""))}


def pair(*texts):
    """(Requirement or Task number, criterion number) of the first criterion these words name, or None."""
    for text in texts:
        found=PAIR.search(str(text or ""))
        if found:
            return int(found[2]),int(found[1])
    return None


def report_of(cfg,row):
    """The report a queued Question was filed from (parent, title, body), or {}."""
    try:
        return json.loads(read_plan(Path(cfg["witness"]).with_suffix(".incidental-evidence"),row["digest"]))
    except (OSError,ValueError,TypeError,KeyError):
        return {}


def matching(cfg,state,parent,title,body,*,skip=()):
    """The identity of the open Question already queued or filed for this conflict, or None: the new words cite its number,
    or it names the same criterion of the same Requirement."""
    wanted=pair(body,title)
    numbers=cited(title,body)
    for identity,row in sorted(state.get("productQuestions",{}).items(),key=lambda item:(item[1].get("number") or 0,item[0])):
        if identity in skip or row.get("applied") or row.get("duplicateOf"):
            continue
        if row.get("number") in numbers:
            return identity
        report=report_of(cfg,row)
        if report.get("parent")==parent and wanted and pair(report.get("body"),report.get("title"))==wanted:
            return identity
    return None


def duplicate_of(cfg,state,number,issue,asked):
    """The number of the older open Question this filed Question repeats, or None: it cites an open Question, or an older
    one holds the same Requirement's criterion. Its Alert is not raised, and one raised is withdrawn."""
    text=(issue.get("title"),issue.get("body"))
    earlier=sorted(other for other in cited(*text)-{number} if other in asked)
    if earlier:
        return earlier[0]
    wanted=pair(issue.get("body"),issue.get("title"))
    if not wanted:
        return None
    for row in sorted((row for row in state.get("productQuestions",{}).values() if row.get("number")),key=lambda row:row["number"]):
        if row["number"]>=number or row["number"] not in asked or row.get("applied"):
            continue
        report=report_of(cfg,row)
        if pair(report.get("body"),report.get("title"))==wanted:
            return row["number"]
    return None
