"""Reconcile iteration search results with repeated full GitHub Project enumerations."""
import subprocess

from .dispatch import Refused
from .tracker import project_items,query


INVENTORY="""
query($project:ID!,$field:String!,$iteration:String!,$cursor:String){
  node(id:$project){... on ProjectV2 {
    iterationField: field(name:$iteration){... on ProjectV2IterationField {
      configuration { iterations {id} completedIterations {id} }
    }}
    items(first:100,after:$cursor){
      totalCount pageInfo{hasNextPage endCursor}
      nodes{id isArchived content{__typename ... on Issue{number repository{nameWithOwner}}}
        status:fieldValueByName(name:$field){... on ProjectV2ItemFieldSingleSelectValue{name}}
        iteration:fieldValueByName(name:$iteration){... on ProjectV2ItemFieldIterationValue{iterationId}}
      }
    }
  }}
}"""


def inspect_planned(binding,iteration,search_ids,*,read=query):
    if (not isinstance(iteration,str) or not iteration.strip() or not isinstance(search_ids,list)
            or not all(type(n)==int and n>0 for n in search_ids)):
        raise Refused("supply the iteration ID and positive repository issue numbers")
    search=set(search_ids)
    tracker=binding["project"]["tracker"]
    report=dict(repository=binding["slug"],iteration=iteration,complete=False,count=None,
                searchIssues=sorted(search),observations=[],changes=[])
    previous=None
    for _ in range(3):
        try:
            project,scanned,rows,metadata=project_items(binding,INVENTORY,read,["-f","iteration="+tracker["iterationField"]])
            if report.get("project",project)!=project:
                raise Refused("project identity changed during inventory")
            report["project"]=project
            config=metadata["configuration"]
            if sum(row["id"]==iteration for row in [*config["iterations"],*config["completedIterations"]])!=1:
                raise Refused("iteration ID missing or ambiguous")
            issues=set()
            seen=set()
            for row in rows:
                number=row["content"]["number"]
                if type(number)!=int or number<1 or number in seen:
                    raise Refused("duplicate or invalid repository issue")
                seen.add(number)
                if (row["status"] or {}).get("name")=="Planned" and (row["iteration"] or {}).get("iterationId")==iteration:
                    issues.add(number)
        except (Refused,KeyError,TypeError,OSError,subprocess.SubprocessError) as error:
            report["error"]=str(error)
            return report
        report["observations"].append(dict(scanned=scanned,issues=sorted(issues)))
        if issues==previous:
            report.update(complete=True,issues=sorted(issues),count=len(issues),missingFromSearch=sorted(issues-search),
                          outsideCurrentScope=sorted(search-issues))
            return report
        if previous is not None:
            report["changes"].append(dict(added=sorted(issues-previous),removed=sorted(previous-issues)))
        previous=issues
    report["error"]="Planned issue identities changed on each complete enumeration"
    return report
