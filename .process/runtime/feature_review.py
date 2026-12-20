"""Map the Feature's published outcomes to native sibling Requirements during preparation."""
import hashlib
import re

from .authority import canonical
from .dispatch import Refused
from .prior_work import planning_review
from .requirement_context import native,written_scope
from .requirement_review import description,indexed,question_routes
from .tracker import query


BRIEF="""Acknowledge with /run/process-grant/process-worker ack. Read packet.json in the grant.
Trace each written Feature statement to its implementing native Requirement criteria. A Feature states an outcome
and a scope; its criteria live on its Requirements. Statements are the Feature's outcome (and the acceptance criteria
of an older Feature that still has them). packet.scope.featureScope, when present, says what is in and out of scope:
use it to judge what is missing, never as a statement to map.
The packet lists all direct Requirements, including those belonging to other iterations. Reuse existing ownership.
If evidence is insufficient or scope is missing, identify exactly what remains. Do not invent a new deliverable.
Return JSON with feature and digest copied from the packet and a mappings array. Each mapping contains
number (the numbered Feature statement in packet.statements), text (copy the statement text), owners (array of
{requirement,criterion,quote} with a verbatim excerpt from the named child criterion), and missing (null for
full coverage, otherwise the specific missing scope or decision). Report partial coverage with both owners
and missing. Return [] for mappings if the Feature has no written statements. For a clearly specified
unowned outcome with filing metadata, include newRequirements, an array of {statements,title,body,tasks}.
Each proposal implements exactly one missing outcome. Cite its numbered statements. Use the native
Requirement template. Each supporting Task has {title,body}. Give the Requirement and each Task one
independent result. An "and" in the title, Outcome section, or expected result after "then" requires
decomposition under. Use the native Task template with
#{{requirement}} for its future parent number. Include only the implementation or verification needed
for that outcome. Reuse existing ownership, leave genuinely undecided work as a named gap, and
never request a specific iteration. Submit the measured assessment
using process-worker settle approved /tmp/assessment.json. The assessment accepts exactly three top-level keys:
feature, digest and mappings, plus the optional newRequirements array. When the packet contains Questions,
also include questions, one {issue,criteria,reason,answer} per Question. Use criteria for the affected
Feature statement numbers. For unrelated Questions use an empty list. An answer cites the owner's
comment ID and exact quote plus incorporated:[{criterion,quote}] quoting the written Feature statement.
Use null for an unanswered Question. File work only for outcomes whose decisions are resolved.
Transport status belongs to the
worker's separate receipt. Leave tracker placement unchanged."""


def feature_packet(binding,number,revision,*,read=query):
    slug=binding["slug"]
    prefix=f"repos/{slug}/issues/"
    feature=read(["api",prefix+str(number)])
    def valid(row):
        n=row.get("number")
        return (type(n)==int and n>0 and row.get("url","").casefold()==("https://api.github.com/"+prefix+str(n)).casefold()
                and row.get("state") in {"open","closed"})
    if not valid(feature) or feature["number"]!=number or (feature.get("type") or {}).get("name")!="Feature":
        raise Refused("Feature scope differs from its registered repository or native issue type")
    pages=read(["api","--paginate","--slurp",prefix+str(number)+"/sub_issues?per_page=100"])
    if not isinstance(pages,list) or not pages or any(not isinstance(page,list) for page in pages):
        raise Refused("Feature child inventory is incomplete")
    seen=set()
    requirements=[]
    questions=[]
    project=binding.get("project",{})
    labels=project.get("labels",{})
    owner=project.get("productOwnerLogin")
    ready=native("ready-check.py")
    for page in pages:
        for row in page:
            if not valid(row) or row["number"] in seen:
                raise Refused("Feature child has an inconsistent native issue identity")
            seen.add(row["number"])
            if (row.get("type") or {}).get("name")=="Requirement":
                requirements.append(written_scope(row))
            elif ready["is_question"](row,labels):
                path=prefix+str(row["number"])
                thread=read(["api","--paginate","--slurp",path+"/comments?per_page=100"])
                if not isinstance(thread,list) or not thread or any(not isinstance(page,list) for page in thread):
                    raise Refused("Feature Question has an incomplete decision thread")
                comments=[r for page in thread for r in page]
                if (any(c["issue_url"].casefold()!=("https://api.github.com/"+path).casefold() for c in comments)
                        or len({c["id"] for c in comments})!=len(comments)):
                    raise Refused("Feature Question has inconsistent decision provenance")
                questions.append(dict(number=row["number"],parent=number,title=row["title"],body=row.get("body") or "",
                             resolved=row["state"]=="closed" or bool(comments and ready["answered_comment"](comments[-1]["body"])),
                             ownerComments=[dict(id=c["id"],body=c["body"]) for c in comments if owner and c["user"]["login"].casefold()==owner.casefold()]))
    root=written_scope(feature)
    statements=[dict(number=i,text=text) for i,text in enumerate([*root["outcomes"],*root["criteria"]],1) if text.strip()]
    scope=re.search(r"^###\s+Scope\s*$(.*?)(?=^###\s|\Z)",feature.get("body") or "",flags=re.MULTILINE|re.DOTALL)
    if scope and scope.group(1).strip():
        root=dict(root,featureScope=scope.group(1).strip())
    packet=dict(repository=slug,feature=number,statements=statements,scope=root,requirements=sorted(requirements,key=lambda r:r["number"]))
    if questions:
        packet.update(questions=sorted(questions,key=lambda q:q["number"]),decisionOwner=owner)
    inherited=set(labels.get("area",[]))|set(labels.get("stream",[]))
    packet["filing"]=dict(milestone=(feature.get("milestone") or {}).get("title"),
                          labels=sorted(r["name"] for r in feature.get("labels",[]) if r["name"] in inherited))
    return dict(packet,revision=revision,digest=hashlib.sha256(canonical(packet)).hexdigest())


def verify_feature(packet,action,report,disposition):
    fields={"feature","digest","mappings"}
    if packet.get("questions"):
        fields.add("questions")
    if (disposition!="approved" or not isinstance(report,dict) or set(report)-{"newRequirements"}!=fields
            or type(report["feature"])!=int or report["feature"]!=packet["feature"] or action["issue"]!=packet["feature"]
            or report["digest"]!=packet["digest"] or action["contextDigest"]!=packet["digest"] or action["inputHead"]!=packet["revision"]):
        raise Refused("Feature assessment differs from the reserved scope")
    targets={s["number"]:s["text"] for s in packet["statements"]}
    children={r["number"]:r for r in packet["requirements"]}
    mappings=indexed(report["mappings"],"number",targets,"Feature statement")
    for n,row in mappings.items():
        if (set(row)!={"number","text","owners","missing"} or row["text"]!=targets[n] or not isinstance(row["owners"],list)
                or (row["missing"] is not None and not description(row["missing"])) or not (row["owners"] or row["missing"])):
            raise Refused("each Feature statement requires supported ownership or the specific missing scope")
        seen=set()
        for owner in row["owners"]:
            if not isinstance(owner,dict) or set(owner)!={"requirement","criterion","quote"}:
                raise Refused("Feature owner must name a native Requirement criterion")
            r,i=owner["requirement"],owner["criterion"]
            if (type(r)!=int or r not in children or type(i)!=int or not 1<=i<=len(children[r]["criteria"])
                    or (r,i) in seen or not description(owner["quote"]) or owner["quote"] not in children[r]["criteria"][i-1]):
                raise Refused("Feature owner citation differs from the current native Requirement")
            seen.add((r,i))
    routes=feature_questions(packet,report)
    proposals=verify_proposals(packet,report)
    held={n for r in routes for n in r["criteria"]}
    if any(held.intersection(p["statements"]) for p in proposals):
        raise Refused("proposed Requirement depends on an unresolved Feature decision")


def feature_questions(packet,report):
    routes,_=question_routes(packet.get("questions",[]),report.get("questions",[]),
                             [r["text"] for r in packet["statements"]],packet["feature"],packet.get("decisionOwner"))
    return routes


def verify_proposals(packet,report):
    from .planning_filing import atomic_item
    proposals=report.get("newRequirements",[])
    if not isinstance(proposals,list):
        raise Refused("new Requirements must identify individual missing outcomes")
    claimed=set()
    existing={" ".join(c.split()).casefold() for r in packet["requirements"] for c in r["criteria"]}
    missing={r["number"] for r in report["mappings"] if r["missing"]}
    filing=packet.get("filing",{})
    if proposals and (not filing.get("labels") or not filing.get("milestone")):
        raise Refused("new Requirements need their Feature's native placement metadata")
    for row in proposals:
        if not isinstance(row,dict) or set(row)!={"statements","title","body","tasks"}:
            raise Refused("new Requirement must name its missing statements and supporting Tasks")
        refs=row["statements"]
        if (not isinstance(refs,list) or not refs or any(type(n)!=int for n in refs)
                or len(set(refs))!=len(refs) or not set(refs)<=missing-claimed):
            raise Refused("a proposed Requirement must own specific missing scope exactly once")
        claimed.update(refs)
        criterion=" ".join(atomic_item(row).split()).casefold()
        if criterion in existing:
            raise Refused("reuse the existing Requirement for this outcome")
        existing.add(criterion)
        tasks=row["tasks"]
        if not isinstance(tasks,list) or not 1<=len(tasks)<=10:
            raise Refused("split a Requirement into atomic outcomes with one to ten supporting Tasks")
        seen=set()
        for task in tasks:
            if not isinstance(task,dict) or set(task)!={"title","body"}:
                raise Refused("each supporting Task needs its title and native body")
            text=" ".join(atomic_item(task).split()).casefold()
            if text in seen or "#{{requirement}}" not in task["body"]:
                raise Refused("each supporting Task needs unique coverage and its direct parent")
            seen.add(text)
    return proposals


def review_feature(cfg,store,binding,packet,enabled,capacity,**options):
    result=planning_review(cfg,store,binding,packet,enabled,capacity,subject="feature",stage="requirement-review",
                           archive_name="requirement-evidence",brief=BRIEF,report_fields=("mappings","newRequirements","questions"),**options)
    if "questions" in result:
        result["questionRoutes"]=feature_questions(packet,result)
        del result["questions"]
    if "mappings" in result:
        from .planning_questions import record_routes
        record_routes(cfg,store,binding,enabled,packet["feature"],result["receipt"],result.get("questionRoutes",[]))
    return result
