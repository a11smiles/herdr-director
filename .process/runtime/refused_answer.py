"""A Governor answer the process refused, on a stop.

The provider answered and a check of the process refused the answer. That is no outage: the stop is asked once more,
and a second answer refused by the same check on the same stop ends the asking, as a Governor with no turn does."""


def closing(check):
    return f"the Governor's answer on this stop was refused twice by the same check ({check})"


def bound(record,packet,result,*,rows=None):
    """The result to carry out. A refused answer whose check already refused an answer on this stop becomes final."""
    check=result.get("refused")
    if not check:
        return result
    stop=packet["action"].rsplit("/",1)[0]+"/"
    listed=rows if rows is not None else [row for row in (record or {}).get("governorRulings",[]) if row.get("stage")=="stop"]
    own=[row for row in listed if str(row.get("case","")).startswith(stop)]
    # A stop closed this way and looked at again later (a new kit release, a changed Task) is asked afresh.
    last=max((index for index,row in enumerate(own) if row.get("closed")),default=-1)
    if any(row.get("refusedAnswer")==check for row in own[last+1:]):
        return dict(result,reason=closing(check),final=True)
    return result


def mark(row,result):
    """Record on the ruling row which check refused the answer, and whether the stop is asked again or closed."""
    if result.get("refused"):
        row["refusedAnswer"]=result["refused"]
        row["closed" if result.get("final") else "retry"]=True
    return row
