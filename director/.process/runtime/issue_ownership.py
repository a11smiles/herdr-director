"""Search the registered repository for an existing owner before filing planner work."""
import re

from .dispatch import Refused
from .requirement_context import written_scope
from .tracker import query


def normalized(text):
    return " ".join(text.split()).casefold()


def phrase(text):
    words=re.findall(r"[^\W_]+",text,re.UNICODE)
    return " ".join(words[:12])[:100]


def other_owners(binding,kind,parent,proposal,*,read=query):
    slug=binding["slug"]
    wanted=written_scope(dict(proposal,number=0,state="open"))
    criteria={normalized(c) for c in wanted["criteria"]}
    if not criteria:
        raise Refused("issue ownership needs a written criterion")
    candidates=set()
    for field,value in [("title",proposal["title"])]+[("body",c) for c in wanted["criteria"]]:
        term=phrase(value)
        if not term:
            continue
        q=f'repo:{slug} is:issue in:{field} "{term}"'
        page=1
        received=set()
        while True:
            reply=read(["api","--method","GET","search/issues","-f","q="+q,"-F","per_page=100","-F",f"page={page}"])
            count=reply.get("total_count")
            rows=reply.get("items")
            if (reply.get("incomplete_results") is not False or type(count)!=int or count>1000
                    or not isinstance(rows,list)):
                raise Refused("repository issue ownership search is incomplete")
            for row in rows:
                n=row["number"]
                if (type(n)!=int or n<=0 or row["repository_url"].casefold()!=f"https://api.github.com/repos/{slug}".casefold()
                        or "pull_request" in row or n in received):
                    raise Refused("repository issue ownership search returned inconsistent identities")
                received.add(n)
                if normalized(row.get("title",""))==normalized(wanted["title"]) or any(c in normalized(row.get("body") or "") for c in criteria):
                    candidates.add(n)
            if len(received)==count:
                break
            if len(rows)<100 or len(received)>count:
                raise Refused("issue ownership changed during repository search")
            page+=1
    owners=[]
    for n in sorted(candidates):
        path=f"repos/{slug}/issues/{n}"
        row=read(["api",path])
        if row.get("number")!=n or row.get("url","").casefold()!=("https://api.github.com/"+path).casefold():
            raise Refused("issue ownership belongs to another repository")
        if (row.get("type") or {}).get("name")!=kind:
            continue
        native=written_scope(row)
        same_purpose=(normalized(native["title"])==normalized(wanted["title"]) or
                      bool({normalized(s) for s in wanted["outcomes"]}&{normalized(s) for s in native["outcomes"]}))
        if not same_purpose or not criteria.intersection(normalized(t) for t in native["criteria"]):
            continue
        try:
            relation=read(["api",path+"/parent"])
        except Refused as error:
            raise Refused(f"matching {kind} #{n} needs a verified native parent before filing equivalent work") from error
        owner=relation["number"]
        if (type(owner)!=int or owner<1 or relation.get("url","").casefold()!=
                f"https://api.github.com/repos/{slug}/issues/{owner}".casefold()):
            raise Refused("cannot verify the matching issue's native parent")
        if owner!=parent:
            owners.append(dict(issue=n,parent=owner,state=row["state"]))
    return owners


def check_ownership(binding,kind,parent,row):
    matches=other_owners(binding,kind,parent,row)
    if matches:
        owners=", ".join(f"#{r['issue']} under #{r['parent']}" for r in matches)
        raise Refused(f"existing {kind} ownership needs reconciliation before filing an equivalent issue: {owners}")
