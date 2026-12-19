"""Close the draft train pull requests that can no longer merge: those of promotion slots a later slot has followed,
and the one whose slot has ended with everything it carried already landed. Also name the pull requests that ride a
train still being promoted, so the hourly build does not put them on a second train."""
from datetime import datetime
import json
import re
import subprocess
from zoneinfo import ZoneInfo

from .dispatch import Refused
from .tracker import query


OPEN="""query($owner:String!,$repo:String!,$base:String!,$after:String){repository(owner:$owner,name:$repo){
  pullRequests(states:OPEN,baseRefName:$base,first:100,after:$after){pageInfo{hasNextPage endCursor}
    nodes{number isDraft headRefName body headRepository{nameWithOwner}
      headRef{target{... on Commit{tree{oid}}}} baseRef{target{... on Commit{tree{oid}}}}}}}}"""
RECORD=re.compile(r"<!-- train-record v1[ \t]*\r?\n(.*?)\r?\n[ \t]*-->",re.DOTALL)
LANDED=("Promotion slot %s has ended and %s, so this draft train is closed. Nothing is lost: its branch and its "
        "member pull requests are untouched.")
CARRIED="every pull request it carried has since merged or closed"
SAME_TREE="its branch holds exactly the files of the default branch"
EMPTY=("The hourly train build found no Ready pull request left for this draft train: every pull request it carried "
       "left the Ready inventory. It is closed; its branch and its member pull requests are untouched, and a pull "
       "request that becomes Ready again rides the train the next build makes.")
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


def members(body):
    """The pull request numbers a train's description records as included; none when it has no readable record."""
    found=RECORD.search(body or "")
    try:
        return [row["pr"] for row in json.loads(found.group(1))["included"]] if found else []
    except (ValueError,KeyError,TypeError):
        return []


def open_trains(binding,*,read=query):
    """Each open pull request of this repository's own train branches, with the instant of its promotion slot."""
    slug,config=binding["slug"],binding["project"]["train"]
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
            if instant is not None and (node["headRepository"] or {}).get("nameWithOwner","").casefold()==slug.casefold():
                rows.append(dict(node,instant=instant))
        info=page["pageInfo"]
        if info["hasNextPage"] is not True:
            return rows
        cursor=info["endCursor"]
        if not isinstance(cursor,str) or not cursor or cursor in cursors:
            raise Refused("incomplete open train pagination")
        cursors.add(cursor)


def promotions(binding,state):
    """{slot instant: its record} of the promotion slots on record."""
    prefix=binding["slug"]+"/train-promotion/"
    return {datetime.fromisoformat(slot[len(prefix):]):record for slot,record in state.get("jobs",{}).items()
            if record.get("job")=="train-promotion" and slot.startswith(prefix)}


def settled(binding,numbers,*,read=query):
    """True when every one of these pull requests is merged or closed."""
    owner,repo=binding["slug"].split("/")
    fields=" ".join("p%d:pullRequest(number:%d){state}"%(number,number) for number in sorted(set(numbers)))
    reply=read(["api","graphql","-f","query=query($owner:String!,$repo:String!){repository(owner:$owner,name:$repo){%s}}"%fields,
                "-f","owner="+owner,"-f","repo="+repo])
    found=((reply.get("data") or {}).get("repository") or {}) if not reply.get("errors") else {}
    if len(found)!=len(set(numbers)) or not all(row and row.get("state") for row in found.values()):
        raise Refused("GitHub returned an incomplete list of train members")
    return all(row["state"] in {"MERGED","CLOSED"} for row in found.values())


def landed(binding,node,*,read=query):
    """Why a train has nothing left to deliver, or None: its branch holds the default branch's own files, or every
    pull request its record includes is merged or closed."""
    def tree(side):
        return (((node.get(side) or {}).get("target") or {}).get("tree") or {}).get("oid")
    if tree("headRef") and tree("headRef")==tree("baseRef"):
        return SAME_TREE
    included=[number for number in members(node.get("body")) if type(number) is int and number>0]
    return CARRIED if included and settled(binding,included,read=read) else None


def superseded_trains(binding,state,*,read=query,trains=None):
    """[(pull request, its slot, how the slot ended)] for each open draft train of this repository whose slot is
    earlier than the latest promotion slot on record. Only the latest slot is ever reopened, so an earlier one's
    draft can no longer merge. A train that is not a draft, or belongs to a slot still being promoted, is left."""
    jobs=promotions(binding,state)
    if not jobs:
        return []
    latest=max(jobs)
    rows=[]
    for node in (open_trains(binding,read=read) if trains is None else trains):
        instant=node["instant"]
        record=jobs.get(instant)
        if not node["isDraft"] or instant>=latest or (record and record.get("state")!="complete"):
            continue
        ended=("was rejected" if record and record.get("result")=="rejected-train"
               else "ended without a merge" if record else "has no promotion result on record")
        rows.append((node["number"],instant.astimezone(ZoneInfo("UTC")).strftime("%Y-%m-%d %H:%M UTC"),ended))
    return rows


def landed_trains(binding,state,*,read=query,trains=None):
    """[(pull request, its slot, why)] for the open draft train of the latest promotion slot on record once that slot
    has ended and the train has nothing left to deliver. Its members went in with an earlier train that merged late,
    or were closed; no later slot is needed to see that it can no longer merge. The draft of a slot that has not come
    yet is left: the hourly build still owns it."""
    jobs=promotions(binding,state)
    if not jobs:
        return []
    latest=max(jobs)
    if jobs[latest].get("state")!="complete":
        return []
    rows=[]
    for node in (open_trains(binding,read=read) if trains is None else trains):
        if not node["isDraft"] or node["instant"]!=latest:
            continue
        why=landed(binding,node,read=read)
        if why:
            rows.append((node["number"],latest.astimezone(ZoneInfo("UTC")).strftime("%Y-%m-%d %H:%M UTC"),why))
    return rows


def riding(binding,state,*,read=query,retries=3):
    """{pull request: train} for each pull request included in an open train that may still merge: one already taken
    out of draft, or the train of the latest promotion slot while that slot is being promoted or can be reopened after
    a rejection. Such a pull request stays Ready until its train merges, and it belongs to that train alone."""
    jobs=promotions(binding,state)
    latest=max(jobs) if jobs else None
    record=jobs.get(latest) or {}
    live=bool(record) and (record.get("state")!="complete" or (record.get("result")=="rejected-train"
                                                             and record.get("rejectionRetries",0)<retries))
    found={}
    for node in open_trains(binding,read=read):
        if not node["isDraft"] or (live and node["instant"]==latest):
            for number in members(node.get("body")):
                found.setdefault(number,node["number"])
    return found


def held_by_other_trains(binding,number,branch,*,read=query):
    """{pull request: train} for each pull request included in another open train that outranks the train being rebuilt
    (this train's pull request `number`, on `branch`): one already taken out of draft, or the draft of a later slot.
    A rebuild assembles from the whole Ready inventory, so without this a pull request that became Ready after this
    train was built, and rides the later draft the hourly build made for it, would also be taken into this one. An
    earlier draft is left out: it may already be superseded, and the hourly build keeps work off it (riding)."""
    here=slot_instant(binding["project"]["train"],branch)
    found={}
    for node in open_trains(binding,read=read):
        if node["number"]==number or not (not node["isDraft"] or (here is not None and node["instant"]>here)):
            continue
        for member in members(node.get("body")):
            found.setdefault(member,node["number"])
    return found


def without_riding(observed,held):
    """A train inventory without the pull requests that already ride another train."""
    if not held or "candidates" not in observed:
        return observed
    kept=[row for row in observed["candidates"] if row["pr"] not in held]
    dropped=[dict(issue=issue,pr=row["pr"],head=row["head"],reason="rides-train-%d"%held[row["pr"]])
             for row in observed["candidates"] if row["pr"] in held for issue in row["issues"]]
    return dict(observed,candidates=kept,excluded=[*observed.get("excluded",[]),*dropped])


def close_empty_train(binding,number,*,run=subprocess.run):
    """Close a draft train whose members all left the Ready inventory, with one comment saying why."""
    reply=run(["gh","pr","close",str(number),"--repo",binding["slug"],"--comment",EMPTY],text=True,capture_output=True,timeout=90)
    if reply.returncode:
        raise Refused(f"empty train #{number} could not be closed: "+reply.stderr.strip()[:300])
    return number


def build_branch(binding,slot):
    """The train branch the hourly build of this slot assembles: the first promotion slot after the build's instant."""
    from .assembly_source import assembly_script
    kit=assembly_script()
    at=datetime.fromisoformat(slot.rsplit("/",1)[-1])
    return kit["train_name"](at,kit["read_config"](binding["project"]))


def close_emptied_draft(binding,slot,*,read=query,run=subprocess.run,branch=None):
    """The number of the open draft train this hourly build owns, closed because the build found no pull request left to
    carry (every member merged, closed or held off the train), or None. The build's own record ends empty without
    reaching the assembler, which is what closes an emptied draft; a draft already listing members that left would
    otherwise stay open and invalid until its slot."""
    wanted=branch or build_branch(binding,slot)
    for node in open_trains(binding,read=read):
        if node["headRefName"]==wanted and node["isDraft"]:
            return close_empty_train(binding,node["number"],run=run)
    return None


def close_superseded_trains(binding,state,*,read=query,run=subprocess.run):
    """Close each draft train that can no longer merge with one comment saying why; branches and members stay."""
    closed=[]
    if not promotions(binding,state):
        return closed
    trains=open_trains(binding,read=read)
    notes=[(number,NOTE%(slot,ended)) for number,slot,ended in superseded_trains(binding,state,trains=trains)]
    notes+=[(number,LANDED%(slot,why)) for number,slot,why in landed_trains(binding,state,read=read,trains=trains)]
    for number,note in notes:
        reply=run(["gh","pr","close",str(number),"--repo",binding["slug"],"--comment",note],
                  text=True,capture_output=True,timeout=90)
        if reply.returncode:
            raise Refused(f"superseded train #{number} could not be closed: "+reply.stderr.strip()[:300])
        closed.append(number)
    return closed
