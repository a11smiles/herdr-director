"""Measure the direct Tasks of a Requirement against its registered project iteration."""
from datetime import date, timedelta
from .dispatch import Refused
from .tracker import query

TASK_PARENT="""query($owner:String!,$repo:String!,$issue:Int!){repository(owner:$owner,name:$repo){nameWithOwner
  issue(number:$issue){number issueType{name} parent{number issueType{name} repository{nameWithOwner}}}}}"""


def task_sizing(binding,issue,*,read=query):
    owner,repo=binding["slug"].split("/")
    from .pass_reads import once
    # Selection measures a Task, and so does its Requirement review and the read made ahead of both: its parent is read once a pass.
    result=once("task-parent",binding,issue,read,lambda:read(["api","graphql","-f","query="+TASK_PARENT,"-f","owner="+owner,"-f","repo="+repo,"-F","issue="+str(issue)]),
                keep=lambda found:isinstance(found,dict) and not found.get("errors"))
    repository=(result.get("data") or {}).get("repository") or {}
    task=repository.get("issue") or {}
    if (result.get("errors") or repository.get("nameWithOwner","").casefold()!=binding["slug"].casefold()
            or task.get("number")!=issue or (task.get("issueType") or {}).get("name")!="Task"):
        raise Refused("pre-start sizing could not confirm the Task")
    parent=task.get("parent") or {}
    if parent.get("repository",{}).get("nameWithOwner","").casefold()!=binding["slug"].casefold():
        raise Refused("pre-start sizing requires the Task's project parent")
    kind=(parent.get("issueType") or {}).get("name")
    if kind=="Bug":
        return None
    if kind!="Requirement":
        raise Refused("Task must belong to a Requirement or Bug")
    result=once("size",binding,parent["number"],read,lambda:requirement_size(binding,parent["number"],read=read))
    if issue not in result["tasks"]:
        raise Refused("Task and Requirement disagree on parentage")
    return result

MEMBERS="""projectItems(first:100){totalCount pageInfo{hasNextPage endCursor} nodes{
  id isArchived project{id} iteration:fieldValueByName(name:$field){... on ProjectV2ItemFieldIterationValue{iterationId startDate duration}}}}"""
SUBS="""query($owner:String!,$repo:String!,$number:Int!,$field:String!,$after:String){
  repository(owner:$owner,name:$repo){nameWithOwner issue(number:$number){id number body issueType{name} """+MEMBERS+"""
  subIssues(first:100,after:$after){totalCount pageInfo{hasNextPage endCursor}
  nodes{id number repository{nameWithOwner} issueType{name} """+MEMBERS+"""}}}}}"""
MORE="""query($id:ID!,$field:String!,$after:String!){node(id:$id){... on Issue{id
  projectItems(first:100,after:$after){totalCount pageInfo{hasNextPage endCursor}
  nodes{id isArchived project{id} iteration:fieldValueByName(name:$field){... on ProjectV2ItemFieldIterationValue{iterationId startDate duration}}}}}}}"""
PROPOSED="""query($owner:String!,$repo:String!,$number:Int!,$field:String!){repository(owner:$owner,name:$repo){
  nameWithOwner issue(number:$number){id number issueType{name} """+MEMBERS+"""}}}"""


def collection(first,fetch):
    rows={}
    visited=set()
    count=first["totalCount"]
    page=first
    while True:
        if type(count)!=int or count<0 or page["totalCount"]!=count:
            raise Refused("requirement sizing inventory changed")
        for row in page["nodes"]:
            if not row or not row["id"] or row["id"] in rows:
                raise Refused("incomplete requirement sizing inventory")
            rows[row["id"]]=row
        info=page["pageInfo"]
        if info["hasNextPage"] is False:
            break
        cursor=info["endCursor"]
        if info["hasNextPage"] is not True or not cursor or cursor in visited:
            raise Refused("incomplete requirement sizing pagination")
        visited.add(cursor)
        page=fetch(cursor)
    if len(rows)!=count:
        raise Refused("missing requirement sizing records")
    return list(rows.values())


def requirement_size(binding,number,*,adding=None,read=query):
    """A proposed existing Task is counted once. Use adding='new' before creating a new Task."""
    if type(number)!=int or number<1 or (adding not in (None,"new") and (type(adding)!=int or adding<1)):
        raise Refused("invalid Requirement or proposed Task")
    tracker=binding["project"]["tracker"]
    from .pass_reads import project_view
    project=project_view(binding,read)["id"]
    owner,repo=binding["slug"].split("/")
    def fetch(query_text,**fields):
        args=["api","graphql","-f","query="+query_text,"-f","field="+tracker["iterationField"]]
        for key,value in fields.items():
            args.extend(["-F" if type(value)==int else "-f",key+"="+str(value)])
        result=read(args)
        if result.get("errors"):
            raise Refused("incomplete requirement sizing observation")
        return result["data"]
    def parent(after=None):
        data=fetch(SUBS,owner=owner,repo=repo,number=number,**({"after":after} if after else {}))["repository"]
        issue=data["issue"]
        if data["nameWithOwner"].casefold()!=binding["slug"].casefold() or not issue or issue["number"]!=number:
            raise Refused("sizing observation belongs to a different issue")
        return issue
    def iteration(issue):
        def more(after):
            node=fetch(MORE,id=issue["id"],after=after)["node"]
            if node["id"]!=issue["id"]:
                raise Refused("project membership belongs to a different issue")
            return node["projectItems"]
        rows=[r for r in collection(issue["projectItems"],more) if not r["isArchived"] and r["project"]["id"]==project]
        if len(rows)>1:
            raise Refused("ambiguous project iteration")
        return (rows[0]["iteration"] or {}) if rows else {}
    source=parent()
    if (source.get("issueType") or {}).get("name")!="Requirement":
        raise Refused("size checks require a Requirement")
    placement_field=iteration(source)
    target=placement_field.get("iterationId")
    scope={}
    if adding=="new" and target:
        try:
            start=date.fromisoformat(placement_field["startDate"])
            duration=placement_field["duration"]
            if type(duration)!=int or duration<1:
                raise ValueError
        except (KeyError,TypeError,ValueError) as error:
            raise Refused("missing native Requirement iteration dates") from error
        if start<=date.today()<start+timedelta(days=duration):
            from .requirement_context import native
            scope["currentParentCriteria"]=[row["text"] for row in native("criteria.py")["parse"](source["body"])]
    def more_children(after):
        current=parent(after)
        if current["id"]!=source["id"] or current["projectItems"]!=source["projectItems"]:
            raise Refused("Requirement changed while reading its Tasks")
        return current["subIssues"]
    tasks={}
    questions=0
    children=collection(source["subIssues"],more_children)
    for child in children:
        kind=(child["issueType"] or {}).get("name")
        if not kind:
            raise Refused("child issue type unavailable for requirement sizing")
        if kind=="Question":
            questions+=1
        if kind=="Task":
            if child["repository"]["nameWithOwner"].casefold()!=binding["slug"].casefold():
                raise Refused("direct Task belongs to another repository")
            if child["number"] in tasks:
                raise Refused("duplicate direct Task")
            tasks[child["number"]]=iteration(child).get("iterationId")
    count=len(tasks)+int(adding is not None and adding not in tasks)
    mismatched=sorted(n for n,value in tasks.items() if value!=target)
    if type(adding)==int and adding not in tasks:
        repository=fetch(PROPOSED,owner=owner,repo=repo,number=adding)["repository"]
        proposed=repository["issue"]
        if (repository["nameWithOwner"].casefold()!=binding["slug"].casefold() or not proposed
                or proposed["number"]!=adding or (proposed["issueType"] or {}).get("name")!="Task"):
            raise Refused("proposed link must identify an existing project Task")
        if iteration(proposed).get("iterationId")!=target:
            mismatched.append(adding)
    placement=None
    if adding is not None and adding not in tasks and len(children)>=100:
        placement=dict(parent=number,children=len(children),limit=100,owner="product-owner")
    # The limit of 10 binds agents that add a Task. The product owner may create more by hand, and measuring
    # such a Requirement without an addition must not block the work already under it.
    added=adding is not None and adding not in tasks
    return dict(requirement=number,iteration=target,tasks=sorted(tasks),questions=questions,proposedCount=count,
                overLimit=count>10,otherIteration=mismatched,placementDecision=placement,
                ready=bool(target) and count>0 and (count<=10 or not added) and not mismatched and placement is None,**scope)
