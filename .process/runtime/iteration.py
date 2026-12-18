"""Read the Director's selected iteration before admitting a task worker."""
from functools import cache
from pathlib import Path
import runpy
from .admission import LaunchHeld
from .tracker import query


MEMBERSHIP="""query($owner:String!,$repo:String!,$issue:Int!,$field:String!,$after:String){
 repository(owner:$owner,name:$repo){nameWithOwner issue(number:$issue){number projectItems(first:100,after:$after){
 nodes{isArchived project{number owner{... on Organization{login} ... on User{login}} field(name:$field){__typename}}
 iteration:fieldValueByName(name:$field){... on ProjectV2ItemFieldIterationValue{title}}}
 pageInfo{hasNextPage endCursor}}}}}"""


@cache
def settings_module():
    return runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/director_settings.py"))


def selected_iteration(binding):
    if binding["project"].get("tracker") is None:
        return None
    settings=settings_module()
    try:
        return settings["read_settings"](str(Path(binding["root"])/".process/project.json"))["iteration"]
    except settings["Failure"] as error:
        raise LaunchHeld("cannot verify the Director's selected iteration") from error


def check_iteration(binding,issue,*,read=query):
    """Hold a launch only against an iteration the Director's settings name. With none named, the working iteration
    is the earliest one with unfinished Tasks (tracker.working_iterations): it orders new selection and never
    stops a Task that is already under work in a later iteration."""
    selected=selected_iteration(binding)
    if selected is None:
        return
    membership=iteration_membership(binding,issue,read=read)
    if membership is None:
        return
    actual=membership["title"]
    if actual!=selected:
        raise LaunchHeld(f"task belongs to {actual or 'the backlog'}; selected iteration is {selected}")


def iteration_membership(binding,issue,*,read=query):
    tracker=binding["project"]["tracker"]
    if tracker.get("kind")!="github-project":
        raise LaunchHeld("cannot verify the selected iteration on this tracker")
    slug=binding["slug"]
    owner,repo=slug.split("/")
    args=["api","graphql","-f","query="+MEMBERSHIP,"-f","owner="+owner,"-f","repo="+repo,
          "-F","issue="+str(issue),"-f","field="+tracker.get("iterationField","Iteration")]
    after=[]
    seen=set()
    membership=None
    while True:
        response=read([*args,*after])
        source=(response.get("data") or {}).get("repository") or {}
        item=source.get("issue") or {}
        if response.get("errors") or source.get("nameWithOwner","").casefold()!=slug.casefold() or item.get("number")!=issue:
            raise LaunchHeld("tracker did not confirm the selected task")
        items=item.get("projectItems")
        if not isinstance(items,dict) or not isinstance(items.get("nodes"),list) or not isinstance(items.get("pageInfo"),dict):
            raise LaunchHeld("incomplete task iteration read")
        for row in items["nodes"]:
            project=row["project"]
            if (not row["isArchived"] and project["number"]==tracker["number"] and
                    project["owner"]["login"].casefold()==tracker["owner"].casefold()):
                if membership is not None:
                    raise LaunchHeld("task has ambiguous current Project membership")
                membership=row
        page=items["pageInfo"]
        if page["hasNextPage"] is False:
            break
        cursor=page["endCursor"]
        if page["hasNextPage"] is not True or not isinstance(cursor,str) or not cursor or cursor in seen:
            raise LaunchHeld("incomplete task iteration read")
        seen.add(cursor)
        after=["-f","after="+cursor]
    if membership is None:
        raise LaunchHeld("task is absent from the configured Project")
    field=membership["project"]["field"]
    if field is None and "iterationField" not in tracker:
        return
    if field!={"__typename":"ProjectV2IterationField"}:
        raise LaunchHeld("the configured Project iteration field is unavailable")
    return dict(title=(membership["iteration"] or {}).get("title"))
