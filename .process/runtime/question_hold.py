"""A Task that raised a product Question waits for the owner's answer before any more of it is built.

The filed Question blocks the whole Task. Its running worker turn is ended uncharged with the work kept, its lead is
settled and closed, its slot goes to other work, the tracker records the Question as its blocker, and one notice and
one Alert point the owner at the Question. When the answer is recorded the blocker is removed, the answer becomes a
binding instruction for every later worker of the Task, and the Task returns to delivery with a new lead."""
from datetime import datetime,timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from .authority import canonical
from .dispatch import Refused,check_epoch
from .journal import Conflict
from .owner_stop import OwnerStops,parked,recall_team

OPTION="noted"
SCOPE="question-answer"
ENDABLE=frozenset(("plan","development","conformance","qa"))
DELIVERED=frozenset(("conformance","qa","completion","publish-task-pr","verify-task-completion"))
FINISHED=frozenset(("complete","done"))
# The turns an answer may need: one more development turn and the reviews of the delivered head against the answer.
ANSWER_TURNS=(("development",1),("conformance",2),("qa",1),("completion",1))


def held(task):
    """Whether this Task is stopped for the answer to a Question it raised."""
    return parked(task) and bool(task["ownerDecision"].get("waitsOn"))


def waiting(state):
    """Each Task still in delivery with the filed-or-pending Questions it raised that have no applied answer."""
    found={}
    for key,row in state.get("productQuestions",{}).items():
        task=state.get("tasks",{}).get(str(row["issue"]))
        if (row.get("applied") or not task or task.get("stage") in FINISHED
                or str(row["issue"]) in state.get("landedTasks",{})):
            continue
        found.setdefault(int(row["issue"]),{})[key]=row
    return found


def held_issues(state):
    """The Tasks no delivery may carry forward: each has a filed Question without an applied answer."""
    return {issue for issue,rows in waiting(state).items() if any(row["status"]=="filed" for row in rows.values())}


def without_held(state,observed):
    """A train inventory without the pull requests of a Task that waits on a Question."""
    blocked=held_issues(state)
    if not blocked or "candidates" not in observed:
        return observed
    kept=[row for row in observed["candidates"] if not blocked.intersection(row["issues"])]
    dropped=[dict(issue=issue,pr=row["pr"],head=row["head"],reason="waits-on-question")
             for row in observed["candidates"] if row not in kept for issue in row["issues"] if issue in blocked]
    return dict(observed,candidates=kept,excluded=[*observed.get("excluded",[]),*dropped])


def hold(state,issue,task,questions,now):
    """Stop the whole Task where it stands. `questions` lists each filed Question's number, title and link."""
    numbers=[row["number"] for row in questions]
    own=task["ownerDecision"] if held(task) else None
    if not numbers or (own and own["waitsOn"]==numbers):
        return False
    if not own and (task.get("stage")=="owner-decision" or task.get("active")):
        # Another stop owns the Task, or a turn is still ending: the hold follows.
        return False
    stage=own["resume"] if own else task["stage"]
    names=" and ".join(f"Question #{row['number']} ({row['title']})" for row in questions)
    receipt=hashlib.sha256(canonical([state["project"],issue,"question-hold",numbers])).hexdigest()
    task["ownerDecision"]=dict(stage=stage,resume=stage,receipt=receipt,reason="it waits on your answer to "+names,
                               ask=True,at=now,waitsOn=numbers,questions=questions)
    task["stage"]="owner-decision"
    lead=state["actions"].get(state.get("issueTeams",{}).get(str(issue)))
    if lead and lead["epoch"]==state["epoch"] and lead["status"]!="settled":
        lead.update(status="settled",disposition="owner-decision")
    return True


def notice_lines(own):
    """What the Task's one notice says while it waits on a Question."""
    lines=["Product owner: this Task is held. It raised a question that only you can answer, and nothing more of it "
           "is built until you do:"]
    lines+=[f"- Question #{row['number']}: {row['title']} ({row['url']})" for row in own["questions"]]
    lines.append("Answer on the Question and set its status to Answered. The Task then resumes by itself with your "
                 "answer as a requirement. Its team has been released and its slot went to other work.")
    return lines


def alert(state,issue,task,own):
    """The one Alert of a held Task: it names the Question and asks for no decision."""
    named="; ".join(f"Question #{row['number']} \"{row['title']}\" {row['url']}" for row in own["questions"])
    evidence=(f"Task #{issue} waits on {named}. Answer on the Question itself and set its status to Answered: the Task "
              f"then resumes by itself with your answer as a requirement. Nothing is decided here; {OPTION} closes this "
              "Alert and the Task stays held until the Question is answered.")
    return dict(project=state["project"],issue=issue,action="owner-stop/"+own["receipt"],category="implementation",
                criteria=task.get("criteria",[]),risk="unknown",options=[OPTION],evidence=evidence,
                measurement=hashlib.sha256(evidence.encode()).hexdigest())


def alert_text(issue,details):
    """The Alert's title and its one line of text."""
    return f"Task #{issue} waits on your answer to a Question"," ".join(details["evidence"].split())


def end_turn(state,action,now):
    """End the running worker turn of a Task that must stop. The turn is not counted against its stage."""
    from .idle_worker import end_turn as close
    close(state,action,now,True)
    action["idleClosed"].update(toolOutage=False,question=True)


def endable(state,cfg,action):
    """Whether this is a hosted worker turn in its own terminal that the process may end."""
    owner=(state.get("owner") or {})
    return bool(action and action.get("status")=="acknowledged" and action.get("epoch")==state.get("epoch")
                and action.get("stage") in ENDABLE and action.get("terminal") and action["terminal"]!=owner.get("terminal")
                and not action.get("idleClosed") and not action.get("architectRequest",{}).get("selfStage"))


def release(state,issue,task):
    """Return an answered Task to delivery. Delivered work is judged again from conformance against the answer."""
    own=task.pop("ownerDecision")
    stage=own["resume"]
    if task.get("artifact") and stage in DELIVERED:
        reviewed=[key for name in ("conformance","qa") for key in state.get("stages",{}).get(f"{issue}/{name}",[])]
        task["ownerReopened"]=[*task.get("ownerReopened",[]),*(key for key in reviewed if key not in task.get("ownerReopened",[]))]
        turns=dict(task.get("ownerTurns",{}))
        for name,count in ANSWER_TURNS:
            # The answer is the owner's: applying it never spends the Task's own turns.
            turns[name]=turns.get(name,0)+count
        task["ownerTurns"]=turns
        stage="conformance"
    task.update(stage=stage,active=None)
    recall_team(state,issue)


def apply_answer(state,identity,direction,now):
    """Record the answer on its Question and release the Task once none of its Questions is open."""
    row=state["productQuestions"][identity]
    if row.get("applied"):
        return False
    row.update(applied=True,appliedAt=now,**({"answer":direction} if direction else {}))
    issue=int(row["issue"])
    task=state.get("tasks",{}).get(str(issue))
    if task and held(task):
        left=[n for n in task["ownerDecision"]["waitsOn"] if n!=row["number"]]
        if left and issue in waiting(state):
            own=task["ownerDecision"]
            own.update(waitsOn=left,questions=[q for q in own["questions"] if q["number"] in left])
        else:
            release(state,issue,task)
    return True


def instruction(answer,parent):
    """The binding instruction every later worker of the Task reads."""
    text=answer["text"].strip()
    if len(text)>2800:
        text=text[:2800]+" (shortened: read the full answer at its source)"
    return (f"The product owner answered Question #{answer['number']} ({answer['title']}), which this Task raised. The "
            "answer is a binding requirement of this Task and replaces the Question's recommended default. Build and "
            "judge the Task against it. Work the answer needs outside this Task's written scope is never added to "
            f"this Task: report it as a finding so it is filed as its own Task under #{parent} that blocks this one. "
            "The owner's words: "+text)


def recorded_answer(cfg,state,row):
    """The owner's answer the Question sweep published as resolved, or None while there is none."""
    from .plans import read_plan
    published=state.get("questionPublications",{}).get(str(row["number"])) or {}
    if published.get("destination")!="Resolved":
        return None
    action=state["actions"][published["action"]]
    packet=json.loads(read_plan(Path(cfg["witness"]).with_suffix(".question-evidence"),action["evidence"]))
    return dict(number=packet["issue"],title=packet["title"],text=packet["answer"]["body"],parent=packet["parent"],
                url=f"https://github.com/{state['project']}/issues/{packet['issue']}#issuecomment-{packet['answer']['id']}")


BLOCKS=re.compile(r"^### What it blocks[ \t]*\n(.*?)(?=^### |\Z)",re.S|re.M)


def declared_body(body,task):
    """The Question's text with the Task listed under "What it blocks", or None when it already is. The issue editor
    accepts a Question as a blocker only of the issues that section lists."""
    found=BLOCKS.search(body)
    if not found:
        return body.rstrip("\n")+f"\n\n### What it blocks\n\n#{task}\n"
    listed=[word for word in found[1].replace(","," ").split() if word not in ("-","*")]
    plain=bool(listed) and all(re.fullmatch(r"#[1-9][0-9]*",word) for word in listed)
    if plain and f"#{task}" in listed:
        return None
    names=" ".join([*listed,f"#{task}"]) if plain else f"#{task}"
    return body[:found.start(1)]+"\n"+names+"\n\n"+body[found.end(1):]


def edit(binding,verb,task,question,*,text=None,run=subprocess.run):
    """Write through the project's registered issue editor: the blocked-by relationship, or a Question's text."""
    from .config import registered_program
    from .pull_review import review_checkout
    with review_checkout(binding) as source:
        root=Path(source["root"])
        result=run([registered_program(source,"editIssue"),verb,str(task),str(question)],cwd=root,
                   **(dict(input=text) if text is not None else dict(stdin=subprocess.DEVNULL)),capture_output=True,text=True,timeout=300,
                   env=dict(os.environ,PROCESS_PROJECT_ROOT=str(root)))
    if result.returncode:
        raise Refused(f"issue editor refused {verb} #{task} #{question}: "+" ".join((result.stderr or "").split())[:300])


def change(store,snapshot,enabled,update):
    """Apply one journal change under the snapshot's ownership. True when it was written."""
    for _ in range(8):
        tip,state=store.read()
        check_epoch(state,snapshot["epoch"])
        if not enabled() or state["owner"]!=snapshot["owner"]:
            return False
        if not update(state):
            return False
        try:
            store.append(tip,state)
            return True
        except Conflict:
            continue
    return False


def describe(cfg,state,rows):
    from .product_questions import report_for
    return [dict(number=row["number"],title=" ".join(report_for(cfg,row)["title"].split())[:160],
                 url=f"https://github.com/{state['project']}/issues/{row['number']}")
            for row in sorted(rows,key=lambda row:row["number"])]


def stop_task(cfg,store,snapshot,enabled,issue,rows,*,clock=time.time,run=subprocess.run):
    """End the Task's running worker turn, then hold it. True when the journal changed."""
    key=str(issue)
    task=snapshot["tasks"][key]
    filed=[row for row in rows.values() if row["status"]=="filed"]
    if not filed:
        return False
    active=snapshot["actions"].get(task.get("active"))
    if endable(snapshot,cfg,active):
        def close(state):
            live=state["actions"][active["id"]]
            if not endable(state,cfg,live) or state["tasks"][key].get("active")!=live["id"]:
                return False
            end_turn(state,live,int(clock()))
            return True
        if not change(store,snapshot,enabled,close):
            return False
        # The session closes after the journal says so: a late settle from it is no longer accepted.
        run(["hc","kill",active["terminal"]],text=True,capture_output=True,timeout=15)
        if active["stage"]!="development":
            from .worker_receipts import action_area,release_worker_grant
            release_worker_grant(action_area(cfg,active["id"]),cfg["project"],active["id"])
        return True
    questions=describe(cfg,snapshot,filed)
    return change(store,snapshot,enabled,lambda state:key in state.get("tasks",{}) and int(key) in waiting(state)
                  and hold(state,issue,state["tasks"][key],questions,int(clock())))


def link(store,snapshot,enabled,binding,identity,row,*,write=edit,read=None):
    """Record the Question as the Task's blocker on the tracker, once. The Question first lists the Task it blocks."""
    if row["status"]!="filed" or row.get("linked") or row.get("linkAttempts",0)>=3:
        return False
    if read is None:
        from .tracker import query as read
    try:
        body=declared_body(read(["api",f"repos/{binding['slug']}/issues/{row['number']}"]).get("body") or "",row["issue"])
        if body is not None:
            write(binding,"body",row["number"],"-",text=body)
        write(binding,"blocked-by",row["issue"],row["number"])
        mark=dict(linked=True)
    except Refused as error:
        # A refusal is tried three times in all, then left recorded: the hold itself never depends on the link.
        mark=dict(linkRefused=str(error),linkAttempts=row.get("linkAttempts",0)+1)
    return change(store,snapshot,enabled,lambda state:not state["productQuestions"][identity].update(mark))


def answer(cfg,store,snapshot,enabled,binding,identity,row,closed,*,write=edit,clock=time.time):
    """Give a recorded answer to its Task and clear the tracker's blocker. A Question closed without one only releases."""
    found=recorded_answer(cfg,snapshot,row) if row["status"]=="filed" else None
    if not found and not closed:
        return False
    direction=None
    if found:
        from .directions import record_direction
        direction=record_direction(cfg,store,dict(instruction=instruction(found,found["parent"]),source=found["url"],
                                                  scope=dict(issue=int(row["issue"]),action=SCOPE),supersedes=None))["id"]
    if row.get("linked") and not row.get("unlinked"):
        write(binding,"unblock",row["issue"],row["number"])
        change(store,snapshot,enabled,lambda state:not state["productQuestions"][identity].update(unlinked=True))
    return change(store,snapshot,enabled,lambda state:apply_answer(state,identity,direction,int(clock())))


def answers_for(cfg,state,issue):
    """The owner's answers that bind this Task, for its lead's brief."""
    from .directions import effective
    return [row["instruction"] for row in effective(cfg,state,issue,SCOPE) if row["scope"]==dict(issue=issue,action=SCOPE)]


class QuestionHolds(OwnerStops):
    """Hold and release Tasks on their Questions on its own thread, and have a newly answered Question assessed at once."""

    def __init__(self,cfg,store,enabled,*,clock=time.monotonic,work=None,read=None,queue=None):
        super().__init__(cfg,store,enabled,clock=clock,work=work)
        self.read,self.queue=read,queue
        self.looked,self.prompted,self.closed=0,{},set()

    def run(self):
        try:
            self.work()
        except Exception as error:
            print("Question hold sweep pending",type(error).__name__," ".join(str(error).split())[:300],file=sys.stderr,flush=True)

    def sweep(self):
        from .config import project_binding
        if not self.enabled():
            return
        _,state=self.store.read()
        if not state or (state.get("owner") or {}).get("machine")!=self.cfg["machine"] or not waiting(state):
            return
        binding=project_binding(self.cfg["worktree"])
        if binding["slug"]!=state["project"]:
            raise Refused("Question holds belong to another registered checkout")
        # The blocker is recorded before a sweep slot opens, so the Question's text is settled when it is assessed.
        advance(self.cfg,self.store,binding,state,self.enabled,closed=self.closed)
        self.observe(binding,state)

    def observe(self,binding,state):
        """Once a minute: read each open Question, and open a sweep slot for those the owner marked Answered."""
        if self.clock()-self.looked<60 and self.looked:
            return self.closed
        self.looked=self.clock()
        from .tracker import query,status_queue
        read=self.read or query
        rows=[row for found in waiting(state).values() for row in found.values() if row["status"]=="filed"]
        closed={row["number"] for row in rows
                if read(["api",f"repos/{binding['slug']}/issues/{row['number']}"]).get("state")=="closed"}
        numbers={row["number"] for row in rows}-closed
        busy=any(job["job"]=="question-sweep" and job["state"]!="complete" for job in state.get("jobs",{}).values())
        if numbers and not busy:
            board=(self.queue or status_queue)(binding,"Answered")
            prompt_sweep(self.cfg,self.store,state,board,numbers,self.prompted,self.clock())
        self.closed=closed
        return closed


def prompt_sweep(cfg,store,state,board,numbers,prompted,now,*,wall=time.time):
    """Open a Question sweep slot now for the held Questions on the Answered queue, at most once in ten minutes each."""
    from .jobs import collect_delivery_queue
    due=[item for item in board["items"] if item["issue"] in numbers and now-prompted.get(item["issue"],-600)>=600
         and (state.get("questionPublications",{}).get(str(item["issue"])) or {}).get("destination")!="Resolved"]
    if not due:
        return None
    for item in due:
        prompted[item["issue"]]=now
    stamp=datetime.fromtimestamp(int(wall()),timezone.utc).replace(second=0).isoformat()
    slot=f"{state['project']}/question-sweep/{stamp}"
    return collect_delivery_queue(store,cfg["machine"],state["epoch"],"question-sweep",slot,lambda:dict(board,items=due))


def advance(cfg,store,binding,snapshot,enabled,*,closed=(),write=edit,read=None,clock=time.time,run=subprocess.run):
    """Move every Task with an open Question one step: apply a recorded answer, else stop it and record its blocker."""
    changed=False
    for issue,rows in waiting(snapshot).items():
        for identity,row in rows.items():
            try:
                if answer(cfg,store,snapshot,enabled,binding,identity,row,row.get("number") in closed,write=write,clock=clock):
                    changed=True
                    break
                changed|=link(store,snapshot,enabled,binding,identity,row,write=write,read=read)
            except (OSError,KeyError,TypeError,ValueError,RuntimeError,subprocess.SubprocessError) as error:
                print(f"Task #{issue} Question hold pending: {type(error).__name__}: {error}",file=sys.stderr,flush=True)
        else:
            try:
                changed|=stop_task(cfg,store,snapshot,enabled,issue,rows,clock=clock,run=run)
            except (OSError,KeyError,TypeError,ValueError,RuntimeError,subprocess.SubprocessError) as error:
                print(f"Task #{issue} Question hold pending: {type(error).__name__}: {error}",file=sys.stderr,flush=True)
    return changed
