"""A Governor answer the process refused, on a stop.

The provider answered and a check of the process refused the answer. That is no outage. A check on the answer itself
asks the Governor again in the same turn with the field named (governor.invoke); a stop whose answer was refused
twice by the same check, in one turn or in two, is asked no more: it takes the default of a stop, the hold for process
repair, and says so. It is never left open with no ruling."""

DEFAULT="it is held for process repair by default"


def closing(check):
    return f"the Governor's answer on this stop was refused twice by the same check ({check}): {DEFAULT}"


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
    if result.get("reasked") or any(row.get("refusedAnswer")==check for row in own[last+1:]):
        return dict(result,reason=closing(check),final=True)
    return result


def mark(row,result):
    """Record on the ruling row which check refused the answer, and whether the stop is asked again or closed."""
    if result.get("refused"):
        row["refusedAnswer"]=result["refused"]
        row["closed" if result.get("final") else "retry"]=True
    return row
