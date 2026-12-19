"""Measure the tracker evidence used by requirement preparation and pre-start coverage."""
from functools import cache
import hashlib
from pathlib import Path
import re
import runpy

from .authority import canonical
from .blockers import blocker_report
from .dispatch import Refused
from .iteration_fit import dependency_fit,iteration_capacity,task_budget
from .requirement_size import requirement_size
from .tracker import query


@cache
def native(name):
    return runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts"/name))


ADVISORY_MARK="<!-- process-requirement-advisory:"


def written_scope(row):
    n=row["number"]
    body=row.get("body") or ""
    sections=re.split(r"^###\s+(.+?)\s*$",body,flags=re.MULTILINE)
    fields=[(title.casefold(),re.split(r"^<!-- criteria-ledger ",text,flags=re.MULTILINE)[0].strip())
            for title,text in zip(sections[1::2],sections[2::2])]
    criteria=native("criteria.py")["parse"](body)
    if [c["number"] for c in criteria]!=list(range(1,len(criteria)+1)):
        raise Refused(f"nonsequential acceptance criteria on #{n}")
    return dict(number=n,title=row["title"],state=row["state"],outcomes=[text for title,text in fields if title=="outcome"],
                decisionContext=[text for title,text in fields if title in {"context","decisions","rulings"} and text],
                criteria=[c["text"] for c in criteria])


def requirement_context(binding,number,*,read=query,size=requirement_size):
    slug=binding["slug"]
    if type(number)!=int or number<1:
        raise Refused("expected a positive Requirement number")
    prefix=f"repos/{slug}/issues/"
    url="https://api.github.com/"+prefix
    owner=(binding["project"].get("productOwnerLogin") or "").casefold()
    labels=binding["project"].get("labels",{})
    ready=native("ready-check.py")
    def issue(row):
        n=row.get("number")
        if (type(n)!=int or n<1 or row.get("url","").casefold()!=(url+str(n)).casefold()
                or row.get("state") not in {"open","closed"}):
            raise Refused("issue does not belong to the registered repository")
        return row
    def pages(n,path):
        result=read(["api","--paginate","--slurp",prefix+str(n)+"/"+path+"?per_page=100"])
        if not isinstance(result,list) or not result or not all(isinstance(page,list) for page in result):
            raise Refused(f"incomplete {path} inventory on #{n}")
        rows=[row for page in result for row in page]
        ids=[row["id"] for row in rows]
        if len(set(ids))!=len(ids):
            raise Refused(f"repeated {path} record on #{n}")
        return rows
    def comments(n):
        rows=pages(n,"comments")
        if any(row["issue_url"].casefold()!=(url+str(n)).casefold() for row in rows):
            raise Refused(f"comment belongs to another issue while reading #{n}")
        return rows
    def owner_comments(rows):
        return [dict(id=row["id"],body=row["body"],created=row["created_at"],updated=row["updated_at"])
                for row in rows if owner and row["user"]["login"].casefold()==owner and row["body"].strip()
                # The process's own sizing and placement note is no written state: it asks for no review.
                and ADVISORY_MARK not in row["body"]]
    def describe(row):
        return dict(written_scope(row),ownerComments=owner_comments(comments(row["number"])))
    def children(n):
        return [issue(row) for row in pages(n,"sub_issues")]
    root=issue(read(["api",prefix+str(number)]))
    if root["number"]!=number or (root.get("type") or {}).get("name")!="Requirement":
        raise Refused(f"#{number} is not the requested Requirement")
    feature=issue(read(["api",prefix+str(number)+"/parent"]))
    if (feature.get("type") or {}).get("name")!="Feature":
        raise Refused(f"Requirement #{number} needs its native Feature parent")
    feature_rows=children(feature["number"])
    if not any(row["number"]==number and row["id"]==root["id"] for row in feature_rows):
        raise Refused(f"Feature and Requirement #{number} disagree on parentage")
    sizing=size(binding,number,read=read)
    rows=children(number)
    tasks=sorted((row for row in rows if (row.get("type") or {}).get("name")=="Task"),key=lambda r:r["number"])
    if sizing["tasks"]!=[row["number"] for row in tasks] or sizing["requirement"]!=number:
        raise Refused(f"Requirement #{number} Task inventory changed during measurement")
    questions={}
    def collect(parent,children):
        for row in children:
            if not ready["is_question"](row,labels):
                continue
            n=row["number"]
            if n in questions:
                raise Refused(f"Question #{n} has conflicting parents")
            thread=comments(n)
            questions[n]=dict(number=n,parent=parent,title=row["title"],body=row.get("body") or "",
                              resolved=row["state"]=="closed" or bool(thread and ready["answered_comment"](thread[-1]["body"])),
                              ownerComments=owner_comments(thread))
    collect(number,rows)
    if sizing["questions"]!=sum((row.get("type") or {}).get("name")=="Question" for row in rows):
        raise Refused(f"Requirement #{number} Question inventory changed during measurement")
    collect(feature["number"],feature_rows)
    descriptions=[]
    for task in tasks:
        n=task["number"]
        collect(n,children(n))
        description=describe(task)
        descriptions.append(dict(description,budget=task_budget(description["decisionContext"]),
                                 dependencies=blocker_report(binding,n,read=read)["relationships"]))
    result=dict(repository=slug,checkConflicts=True,decisionOwner=binding["project"].get("productOwnerLogin"),
                feature=describe(feature),requirement=describe(root),tasks=descriptions,
                questions=[questions[n] for n in sorted(questions)],size=sizing,workload=dependency_fit(slug,descriptions))
    inherited=set(labels.get("area",[]))|set(labels.get("stream",[]))|{"debt"}
    result["filing"]=dict(milestone=(root.get("milestone") or {}).get("title"),
                          labels=sorted({r["name"] for r in root.get("labels",[]) if r["name"] in inherited}))
    template=binding["project"].get("baselineBugs",{}).get("taskTemplate")
    if template:
        result["filing"]["taskTemplate"]=template
    semantic=dict(result)
    if sizing.get("iteration") and binding["project"].get("tracker",{}).get("iterationTaskCap") is not None:
        capacity=iteration_capacity(binding,sizing["iteration"],sizing["tasks"],read)
        result["capacity"]=capacity
        # Traffic elsewhere on the board warrants a fresh assessment only when it changes this scope's fit.
        semantic["capacity"]={key:capacity[key] for key in ("iteration","durationDays","limit","additionalTasks","fits")}
    return dict(result,digest=hashlib.sha256(canonical(semantic)).hexdigest())
