"""Close the draft train pull requests of promotion slots that a later slot has followed."""
from datetime import datetime
import subprocess
from zoneinfo import ZoneInfo

from .dispatch import Refused
from .tracker import query


OPEN="""query($owner:String!,$repo:String!,$base:String!,$after:String){repository(owner:$owner,name:$repo){
  pullRequests(states:OPEN,baseRefName:$base,first:100,after:$after){pageInfo{hasNextPage endCursor}
    nodes{number isDraft headRefName headRepository{nameWithOwner}}}}}"""
NOTE=("Promotion slot %s %s, and a later slot has followed it, so this draft train is closed. Its member pull "
      "requests are untouched: every one that is still Ready rides the next train.")


def slot_instant(config,branch):
    """The instant of the promotion slot a train branch was built for, or None for any other branch."""
    prefix=config["branchPrefix"]
    if not branch.startswith(prefix):
        return None
    try:
        local=datetime.strptime(branch[len(prefix):],"%Y-%m-%d-%H%M").replace(tzinfo=ZoneInfo(config["timeZone"]))
    except ValueError:
        return None
    return local if local.strftime("%H:%M") in config["promotions"] else None


def superseded_trains(binding,state,*,read=query):
    """[(pull request, its slot, how the slot ended)] for each open draft train of this repository whose slot is
    earlier than the latest promotion slot on record. Only the latest slot is ever reopened, so an earlier one's
    draft can no longer merge. A train that is not a draft, or belongs to a slot still being promoted, is left."""
    slug,config=binding["slug"],binding["project"]["train"]
    prefix=slug+"/train-promotion/"
    jobs={datetime.fromisoformat(slot[len(prefix):]):record for slot,record in state.get("jobs",{}).items()
          if record.get("job")=="train-promotion" and slot.startswith(prefix)}
    if not jobs:
        return []
    latest=max(jobs)
    owner,repo=slug.split("/")
    args=["api","graphql","-f","query="+OPEN,"-f","owner="+owner,"-f","repo="+repo,"-f","base="+binding["branch"]]
    rows,cursor,cursors=[],None,set()
    while True:
        reply=read(args+(["-f","after="+cursor] if cursor else []))
        if reply.get("errors"):
            raise Refused("GitHub returned an incomplete list of open trains")
        page=reply["data"]["repository"]["pullRequests"]
        for node in page["nodes"]:
            instant=slot_instant(config,node["headRefName"])
            if (instant is None or not node["isDraft"] or instant>=latest
                    or (node["headRepository"] or {}).get("nameWithOwner","").casefold()!=slug.casefold()):
                continue
            record=jobs.get(instant)
            if record and record.get("state")!="complete":
                continue
            ended=("was rejected" if record and record.get("result")=="rejected-train"
                   else "ended without a merge" if record else "has no promotion result on record")
            rows.append((node["number"],instant.astimezone(ZoneInfo("UTC")).strftime("%Y-%m-%d %H:%M UTC"),ended))
        info=page["pageInfo"]
        if info["hasNextPage"] is not True:
            return rows
        cursor=info["endCursor"]
        if not isinstance(cursor,str) or not cursor or cursor in cursors:
            raise Refused("incomplete open train pagination")
        cursors.add(cursor)


def close_superseded_trains(binding,state,*,read=query,run=subprocess.run):
    """Close each superseded draft train with one comment naming its slot's outcome; branches and members stay."""
    closed=[]
    for number,slot,ended in superseded_trains(binding,state,read=read):
        reply=run(["gh","pr","close",str(number),"--repo",binding["slug"],"--comment",NOTE%(slot,ended)],
                  text=True,capture_output=True,timeout=90)
        if reply.returncode:
            raise Refused(f"superseded train #{number} could not be closed: "+reply.stderr.strip()[:300])
        closed.append(number)
    return closed
