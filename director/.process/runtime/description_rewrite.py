"""Have the business analyst rewrite a Task description that needs judgment, before the Task is registered.

A description the process can put right by itself (criteria written without their numbers) never comes here. One that
needs judgment does: no criteria section, or criteria the process cannot read as written. The registered business
analyst rewrites it from the parent Requirement and Feature, and the process writes the result through the registered
issue editor. A gap that is a product decision becomes a Question, and the Task waits on it. Two rewrites are tried;
after them the owner is told once which readiness condition still fails."""
import hashlib
import json
from pathlib import Path
import re

from .authority import canonical
from .dispatch import Refused
from .journal import Conflict
from .plans import read_plan,save_bytes
from .task_links import owned_state
from .tracker import query
from .rulings import RulingCovers,as_questions as rulings_as,covering_ruling,note_refusal,public as rulings_public,refused_by,ruling_rows

ATTEMPTS=2
SUBJECT="description"
STAGE="requirement-review"
ARCHIVE="requirement-evidence"
ALERT="task-description/"
CRITERION=re.compile(r"^- \[ \] ([1-9][0-9]*)\. \S")
BRIEF="""Acknowledge your assignment with process-worker ack. Read /run/process-grant/packet.json. packet.task is a Task
whose description the process cannot start work from, and packet.problem names the readiness condition that fails.
packet.requirement is its parent and packet.feature that parent's Feature. packet.questions lists the product Questions
already raised for this Task with any recorded answer: an answer is binding. packet.rulings holds the owner's decided
rulings on the Questions under the Requirement (their text and the owner's own words): they are decided, never ask them
again, and apply each to the criteria. When packet.refused is present, a Question you raised before was refused because a
ruling already decides it. Rewrite the Task description so it conforms:
keep every section and every statement of the original that still holds, state the one outcome this Task delivers
within its parent Requirement, and end with a "### Acceptance criteria" section holding one line per criterion in the
form "- [ ] 1. <observable result>", numbered from 1 in order, each one checkable by a test or an inspection and each
traceable to a criterion or statement of the parent Requirement. Invent no scope the Requirement and Feature do not
contain. Write {"task":<number>,"body":"<the complete new description>"} to /tmp/description.json. If the description
cannot be completed without a product decision that the Requirement, the Feature and the recorded answers do not make,
do not guess: write {"task":<number>,"question":{"title":"<the decision in one line>","body":"<what must be decided,
the options, and what each changes>"}} instead. Submit with process-worker settle approved /tmp/description.json.
The worker has no network. Nobody answers questions in this terminal, so never wait for an answer."""


def context(binding,issue,problem,state=None,*,read=query,head=None,answer=None,rulings=None,refused=()):
    """What the analyst rewrites from: the Task, its parent Requirement, that parent's Feature, and the Questions
    already raised for the Task."""
    prefix=f"repos/{binding['slug']}/issues/"
    def shape(row):
        return dict(number=row["number"],title=row["title"],body=row.get("body") or "",kind=(row.get("type") or {}).get("name"))
    task=read(["api",prefix+str(issue)])
    if task.get("number")!=issue or task.get("state")!="open" or (task.get("type") or {}).get("name")!="Task":
        raise Refused("a description is rewritten only for the current open Task")
    parent=read(["api",prefix+str(issue)+"/parent"])
    if (parent.get("type") or {}).get("name") not in {"Requirement","Bug"}:
        raise Refused("a description is rewritten from the Task's parent Requirement")
    feature=read(["api",prefix+str(parent["number"])+"/parent"]) if parent["type"]["name"]=="Requirement" else None
    questions=[]
    for key,row in sorted((state or {}).get("productQuestions",{}).items()):
        if row["issue"]==issue and row.get("number"):
            questions.append(dict(number=row["number"],answer=answer(row) if answer else None))
    if head is None:
        from .base_merge import default_head as head
    packet=dict(description=issue,problem=problem,task=shape(task),requirement=shape(parent),
                feature=shape(feature) if feature and feature.get("number") else None,questions=questions)
    ruled=rulings(parent["number"]) if rulings else []
    if ruled:
        known={row["number"] for row in questions}
        packet.update(rulings=rulings_public(ruled),questions=[*questions,*(q for q in rulings_as(ruled,parent["number"])
                                                                           if q["number"] not in known)])
    if refused:
        packet["refused"]=list(refused)
    return dict(packet,digest=hashlib.sha256(canonical(packet)).hexdigest(),revision=head(binding))


def check_body(body):
    """Refuse a rewritten description the process still could not start work from."""
    if not isinstance(body,str) or not body.strip() or len(body)>60000 or "<!-- criteria-ledger" in body:
        raise Refused("the rewritten description must be the complete Task text")
    lines=[line.rstrip("\r") for line in body.split("\n")]
    start=next((i for i,line in enumerate(lines) if re.match(r"^###\s+Acceptance criteria\s*$",line)),None)
    if start is None:
        raise Refused('the rewritten description needs a "### Acceptance criteria" section')
    count=0
    for line in lines[start+1:]:
        if line.startswith("### "):
            break
        if line.startswith("- ["):
            found=CRITERION.match(line)
            if not found or int(found[1])!=count+1:
                raise Refused('each criterion is written "- [ ] <n>. <result>", numbered from 1 in order')
            count+=1
    if not count:
        raise Refused("the rewritten description needs at least one acceptance criterion")


def verify_rewrite(packet,assigned,report,disposition):
    """Validate the analyst's signed report against the description it was given."""
    if (disposition!="approved" or assigned["issue"]!=packet["description"] or assigned["contextDigest"]!=packet["digest"]
            or assigned["inputHead"]!=packet["revision"]):
        raise Refused("description rewrite differs from its measured Task or assignment")
    if not isinstance(report,dict) or report.get("task")!=packet["description"]:
        raise Refused("description rewrite names another Task")
    if set(report)=={"task","body"}:
        check_body(report["body"])
        if report["body"].strip()==packet["task"]["body"].strip():
            raise Refused("the rewritten description is the description that failed")
    elif set(report)=={"task","question"}:
        question=report["question"]
        if (not isinstance(question,dict) or set(question)!={"title","body"}
                or not all(isinstance(question[k],str) and question[k].strip() for k in question)):
            raise Refused("a product Question needs its title and body")
    else:
        raise Refused("return the rewritten body or one product Question, not both")


def attempts(state,issue):
    """The Task's description rewrites in order, without the ones that never reached a worker or that no worker delivered."""
    from .undelivered import lost
    rows=[state["actions"][key] for key in state.get("stages",{}).get(f"{issue}/{STAGE}",[])]
    return [row for row in rows if row.get("planningSubject")==SUBJECT and not lost(row)
            and row.get("disposition") not in {"superseded-before-delivery","not-delivered"}]


def raise_question(cfg,store,binding,enabled,issue,receipt,packet,question,*,conflict=None):
    """Queue the analyst's product Question for the project's Question writer, under the Task's parent."""
    report=canonical(dict(parent=packet["requirement"]["number"],title=question["title"].strip(),body=question["body"].strip()))
    digest=save_bytes(Path(cfg["witness"]).with_suffix(".incidental-evidence"),report)
    identity=hashlib.sha256(canonical([issue,digest])).hexdigest()
    for _ in range(8):
        tip,state=owned_state(cfg,store,binding,enabled)
        pending=state.setdefault("productQuestions",{})
        if identity in pending:
            return identity
        same=next((key for key,row in sorted(pending.items()) if conflict and row.get("conflict")==conflict),None)
        if same:
            # The review words the same conflict again: it is the Question already queued, answered or not.
            return same
        ruling=covering_ruling(cfg,state,packet["requirement"]["number"],question["title"],question["body"],conflict)
        if ruling:
            # The owner already decided it: nothing is filed, and the worker's next turn is given the ruling.
            note_refusal(cfg,store,binding,enabled,issue,ruling["number"])
            raise RulingCovers(ruling)
        pending[identity]=dict(issue=issue,source=receipt,status="pending",digest=digest,**({"conflict":conflict} if conflict else {}))
        try:
            store.append(tip,state)
            return identity
        except Conflict:
            continue
    raise Conflict("Question filing needs journal reconciliation")


def waits_on_question(store,binding,enabled,state,issue,*,read=query,link=None,change=None):
    """Whether a Question raised for this Task is still unanswered. A filed Question is recorded as the Task's blocker
    on the tracker, and one its owner closed stops holding the Task: its answer is read into the next rewrite."""
    from . import question_hold
    waits=False
    for identity,row in sorted((state or {}).get("productQuestions",{}).items()):
        if row["issue"]!=issue or row.get("applied"):
            continue
        if row["status"]!="filed":
            waits=True
        elif (((state or {}).get("questionPublications",{}).get(str(row.get("number"))) or {}).get("destination")=="Resolved"
              and not question_hold.held(((state or {}).get("tasks") or {}).get(str(issue)) or {})):
            # The owner's ruling on it is published: nothing waits on it, whether its issue was closed yet or not.
            (change or question_hold.change)(store,state,enabled,
                                             lambda live,key=identity:not live["productQuestions"][key].update(applied=True))
        elif read(["api",f"repos/{binding['slug']}/issues/{row['number']}"]).get("state")=="closed":
            (change or question_hold.change)(store,state,enabled,
                                             lambda live,key=identity:not live["productQuestions"][key].update(applied=True))
        else:
            (link or question_hold.link)(store,state,enabled,binding,identity,row)
            waits=True
    return waits


def ask_owner(cfg,store,state,issue,problem):
    """The Task's description could not be corrected by the analyst. Nobody is asked: it is no product decision. The Task is
    passed over and one backlog finding for the architect names the condition it still fails. Returns the finding's identity."""
    observation=dict(title=f"Task #{issue}: its description cannot be read for work"[:200],
                     observed=f"Task #{issue} cannot start: {problem}. The business analyst rewrote its description {ATTEMPTS} times "
                              "and it still fails that condition.",
                     outcome=f"Correct the description of Task #{issue} so that it meets that condition.")
    digest=save_bytes(Path(cfg["witness"]).with_suffix(".incidental-evidence"),canonical(observation))
    identity=hashlib.sha256(canonical([issue,digest])).hexdigest()
    for _ in range(8):
        tip,live=owned_state(cfg,store,{"slug":state["project"]},lambda:True)
        findings=live.setdefault("incidentalFindings",{})
        if identity in findings:
            return identity
        findings[identity]=dict(issue=issue,source=ALERT+str(issue),status="awaiting-architect",digest=digest)
        try:
            store.append(tip,live)
            return identity
        except Conflict:
            continue
    return identity


def rewrite(cfg,store,binding,issue,problem,enabled,capacity,*,observe=context,review=None,write=None,ask=ask_owner,
            head=None,answer=None,waits=waits_on_question):
    """Move one Task's description one step. True once a rewritten body is on the tracker, so the Task is read
    again. Otherwise Refused says why the Task is passed over this round."""
    if review is None:
        from .prior_work import planning_review as review
    if write is None:
        from .scope_reconciliation import edit_body as write
    _,state=owned_state(cfg,store,binding,enabled)
    if waits(store,binding,enabled,state,issue):
        raise Refused("it waits on the product Question raised for its description")
    if answer is None:
        from .question_hold import recorded_answer
        answer=lambda row:recorded_answer(cfg,state,row)
    given=dict(rulings=lambda number:ruling_rows(cfg,state,number),refused=refused_by(state,issue)) if observe is context else {}
    packet=observe(binding,issue,problem,state,answer=answer,**given)
    tried=attempts(state,issue)
    last=tried[-1] if tried else None
    current=bool(last and (last["status"]!="settled" or (last["contextDigest"]==packet["digest"] and last.get("assessment"))))
    if len([row for row in tried if row["status"]=="settled"])>=ATTEMPTS and not current:
        ask(cfg,store,state,issue,problem)
        raise Refused(f"{problem}; {ATTEMPTS} analyst rewrites did not correct it and nobody is asked: it is filed for the architect")
    result=review(cfg,store,binding,packet,enabled,capacity,subject=SUBJECT,stage=STAGE,archive_name=ARCHIVE,brief=BRIEF,
                  report_fields=("body","question"))
    if result["next"]!="reviewed":
        if result["next"].startswith("resolve-"):
            ask(cfg,store,state,issue,problem)
            raise Refused(f"{problem}; the analyst could not rewrite it and nobody is asked: it is filed for the architect")
        raise Refused(f"{problem}; the business analyst is rewriting its description")
    if "question" in result:
        raise_question(cfg,store,binding,enabled,issue,result["receipt"],packet,result["question"])
        raise Refused("it waits on the product Question raised for its description")
    def fence():
        live=query(["api",f"repos/{binding['slug']}/issues/{issue}"])
        if live.get("state")!="open" or (live.get("body") or "")!=packet["task"]["body"]:
            raise Refused("Task body changed before its description was rewritten")
    if head is None:
        from .base_merge import default_head as head
    write(binding,issue,result["body"],head(binding),fence)
    return True


def repairer(cfg,store,enabled,capacity,*,number=None,advance=rewrite):
    """The description repair selection runs: number the criteria when that is all it takes, else the analyst."""
    if number is None:
        from .scope_reconciliation import number_criteria as number
    def repair(binding,issue,problem="its acceptance criteria cannot be read as written"):
        return number(binding,issue) or advance(cfg,store,binding,issue,problem,enabled,capacity)
    return repair
