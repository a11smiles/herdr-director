"""Measure the tracker evidence used by requirement preparation and pre-start coverage."""
from functools import cache
import copy
from concurrent.futures import ThreadPoolExecutor
import hashlib
from pathlib import Path
import re
import runpy
import threading
import time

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
# What marks a comment as the process's own writing. The process comments under the owner's login, so the login
# never tells them apart: only these markers and the fixed sentence of the default-lane note do.
MARKS=("<!-- process-","<!-- review-verdict","<!-- security-review","<!-- plan-review-escalation","<!-- train-record",
       "<!-- train-drop","<!-- train-metadata","<!-- verify-train","<!-- pr-metadata")
LANE_NOTE=re.compile(r"The process set `Lane: [^`\n]+` on this Task because it had no Lane line")
FIT=("iteration","durationDays","limit","additionalTasks","fits")


def own_comment(body):
    """Whether the process wrote this comment."""
    return any(mark in body for mark in MARKS) or bool(LANE_NOTE.match(body))


BUDGET_LINE=re.compile(r"^[ \t]*(?:[-*][ \t]+)?Budget:[^\n]*\n?",re.I|re.M)
SIZE_DERIVED=("proposedCount","overLimit","ready")


def written(context):
    """The digest of what people wrote in a Requirement's reviewed context: the context without the process's own
    comments, without what follows from delivering a Task (its closing, the dependency edges on it that close with
    it) and without what is derived from those. Two contexts with one digest need one review."""
    delivered=set(context.get("delivered",[]))
    def said(row):
        return dict(row,ownerComments=[c for c in row["ownerComments"] if not own_comment(c["body"])]) if "ownerComments" in row else row
    def task(row):
        row=said(row)
        # The budget is the process's own recorded measurement (it writes the Budget line and fills a missing one itself: the
        # review treats a missing budget as clerical), so neither the line nor the field derived from it is something people wrote.
        row=dict(row,decisionContext=[BUDGET_LINE.sub("",text) for text in row.get("decisionContext",[])]) if "decisionContext" in row else row
        row={key:value for key,value in row.items() if key!="budget"}
        edges=[edge for edge in row.get("dependencies",[]) if not (edge["number"] in delivered
               and edge["repository"].casefold()==context["repository"].casefold())]
        return dict(row,dependencies=edges,**(dict(state="open") if row["number"] in delivered else {}))
    kept={key:value for key,value in context.items() if key not in {"digest","delivered","workload","capacity"}}
    kept.update(requirement=said(context["requirement"]),feature=said(context["feature"]),
                tasks=[task(row) for row in context["tasks"]],questions=[said(row) for row in context["questions"]])
    if isinstance(context.get("size"),dict):
        # Measured, not written: the count, the ten-Task flag and readiness follow from the Task set, its iteration and its
        # placement, which stay in (a dependency, an iteration or a Task set that moves is a change to review).
        kept["size"]={key:value for key,value in context["size"].items() if key not in SIZE_DERIVED}
    if "capacity" in context:
        kept["capacity"]={key:context["capacity"].get(key) for key in FIT}
    return hashlib.sha256(canonical(kept)).hexdigest()


def same_writing(before,now):
    """Whether everything that differs between a reviewed context and the present one is the process's own writing
    or follows from Tasks delivered since."""
    delivered=sorted(set(now.get("delivered",[])))
    try:
        return written(dict(before,delivered=delivered))==written(dict(now,delivered=delivered))
    except (KeyError,TypeError,AttributeError):
        return False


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


CONTEXT_MEMO={}   # (project, Requirement) -> (when it was read, what was read)
CONTEXT_FRESH=300  # seconds: reading one Requirement and its Tasks takes up to a minute, and selection asks again each pass


def recent_context(binding,number,*,clock=time.time):
    """The Requirement's context as read within the last CONTEXT_FRESH seconds, else read now. A change to it that
    comes later is seen by the pass after that; a context read again for a change this process made is never taken
    from here (requirement_context)."""
    key=(binding.get("slug"),number)
    now=clock()
    found=CONTEXT_MEMO.get(key)
    if found and now-found[0]<CONTEXT_FRESH:
        return copy.deepcopy(found[1])
    context=requirement_context(binding,number)
    CONTEXT_MEMO[key]=(now,copy.deepcopy(context))
    return context


PREFETCH=6   # reads of one Requirement's Tasks that are in flight together (the gateway spaces their starts)


def deduplicated(read):
    """`read` that asks for each request once while one measurement lasts: a second asker, in any thread, waits for the first
    and is given a copy of its answer. An answer that failed is not kept: its asker meets the same failure on its own."""
    answers,turns,lock={},{},threading.Lock()
    def ask(argv):
        key=tuple(argv)
        with lock:
            turn=turns.setdefault(key,threading.Lock())
        with turn:
            if key in answers:
                return copy.deepcopy(answers[key])
            answer=read(argv)
            answers[key]=copy.deepcopy(answer)
            return answer
    return ask


def requirement_context(binding,number,*,read=query,size=requirement_size):
    slug=binding["slug"]
    raw=read
    read=deduplicated(raw)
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
        try:
            scope=written_scope(row)
        except Refused as error:
            if not str(error).startswith("nonsequential acceptance criteria"):
                raise
            # Criteria written out of order are numbered by the process itself, through the registered issue writer, and read
            # again once; a body it may not renumber (a ticked box, a ledger) keeps the refusal that names it.
            from .scope_reconciliation import number_criteria
            if not number_criteria(binding,row["number"],read=raw):
                raise
            scope=written_scope(issue(raw(["api",prefix+str(row["number"])])))
        return dict(scope,ownerComments=owner_comments(comments(row["number"])))
    def children(n):
        return [issue(row) for row in pages(n,"sub_issues")]
    pool=ThreadPoolExecutor(max_workers=PREFETCH+1)
    # The reads that need nothing of each other start together; what they answer is judged in the order it always was.
    asked_root=pool.submit(lambda:issue(read(["api",prefix+str(number)])))
    asked_feature=pool.submit(lambda:issue(read(["api",prefix+str(number)+"/parent"])))
    asked_size=pool.submit(size,binding,number,read=read)
    asked_rows=pool.submit(children,number)
    root=asked_root.result()
    if root["number"]!=number or (root.get("type") or {}).get("name")!="Requirement":
        raise Refused(f"#{number} is not the requested Requirement")
    feature=asked_feature.result()
    if (feature.get("type") or {}).get("name")!="Feature":
        raise Refused(f"Requirement #{number} needs its native Feature parent")
    feature_rows=children(feature["number"])
    if not any(row["number"]==number and row["id"]==root["id"] for row in feature_rows):
        raise Refused(f"Feature and Requirement #{number} disagree on parentage")
    sizing=asked_size.result()
    def warm(n):
        # What the loop below asks of each Task is read here, several Tasks at once; the loop then finds every answer in hand,
        # and anything that failed here fails there as it always did.
        try:
            for row in children(n):
                if ready["is_question"](row,labels):
                    comments(row["number"])
            comments(n)
            blocker_report(binding,n,read=read)
        except Exception:
            pass
    def warm_question(n):
        try:
            comments(n)
        except Exception:
            pass
    measuring_capacity=bool(sizing.get("iteration") and binding["project"].get("tracker",{}).get("iterationTaskCap") is not None)
    # The board scan (many pages, one after another) runs beside the other reads, not after them.
    scan=pool.submit(iteration_capacity,binding,sizing["iteration"],sizing["tasks"],raw) if measuring_capacity else None
    rows=asked_rows.result()
    tasks=sorted((row for row in rows if (row.get("type") or {}).get("name")=="Task"),key=lambda r:r["number"])
    if sizing["tasks"]!=[row["number"] for row in tasks] or sizing["requirement"]!=number:
        raise Refused(f"Requirement #{number} Task inventory changed during measurement")
    for row in [*rows,*feature_rows]:
        if ready["is_question"](row,labels):
            pool.submit(warm_question,row["number"])
    for row in tasks:
        pool.submit(warm,row["number"])
    pool.shutdown(wait=False)   # the scan, if it is still reading, is waited for where its answer is used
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
    if measuring_capacity:
        capacity=scan.result()
        result["capacity"]=capacity
        # Traffic elsewhere on the board warrants a fresh assessment only when it changes this scope's fit.
        semantic["capacity"]={key:capacity[key] for key in FIT}
    # Tasks closed as completed: their delivery is no new writing (same_writing). Not part of the digest.
    result["delivered"]=[row["number"] for row in tasks if row["state"]=="closed" and row.get("state_reason")=="completed"]
    return dict(result,digest=hashlib.sha256(canonical(semantic)).hexdigest())
