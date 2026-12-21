"""Every open product Question that waits for the owner reaches him as exactly one Herdr Alert.

A Question in status Asked with no answer from the owner is asked of him here, whether or not a registered Task is parked
on it. The Alert carries the Question's title, its text and its options; the owner picks an option or types an answer. The
answer is recorded on the Question as the owner's own comment and the Question is set to Answered, which hands it to the
Question sweep like an answer written on the tracker. The Alert is withdrawn when the Question is answered, closed or
no longer Asked, and a Task parked on a Question points at this Alert instead of raising another."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from .authority import canonical
from .dispatch import Refused
from .owner_stop import OwnerStops
from .plans import read_plan
from .seat_yield import fault
from .tracker import query,status_queue
from .launch_argv import argv_for

PREFIX="question-ask/"
SECTION=re.compile(r"^### +{name}[ \t]*\n(.*?)(?=^### |\Z)",re.S|re.M)
CHOICE=re.compile(r"^\s*(?:[-*]|\d{1,2}[.)]|[A-Za-z][.)])\s+(\S.*)$")
LIMIT=1800
MARK="<!-- process-owner-alert-answer:%s -->"
LIVE=("pending","reserved","open")


def section(body,name):
    found=re.search(SECTION.pattern.format(name=name),body or "",re.S|re.M)
    return found[1].strip() if found else ""


def options_of(body):
    """The Question's own options, one Alert button each, or none when it states none as a list."""
    found=[]
    for line in section(body,"Options").splitlines():
        match=CHOICE.match(line)
        if match and not match[1].lower().startswith("recommended default"):
            found.append(" ".join(match[1].split())[:300])
    return found[:9] if len(set(found))==len(found) else []


def words(body):
    """What the Alert says besides its title: the Question and its options, on one line."""
    asked=section(body,"Question") or " ".join((body or "").split())
    listed=section(body,"Options")
    text=f"{asked}\n\nOptions: {listed}" if listed else asked
    return " ".join(text.split())[:LIMIT]


def marker(thread):
    """What tells one asking of the Question from the next: the process's latest follow-up on it, or 0."""
    return max((row["id"] for row in thread if row["role"]=="process-follow-up"),default=0)


def answered(thread):
    """Whether the owner has written on the Question since it was last asked."""
    for row in reversed(thread):
        if row["role"]=="process-follow-up":
            return False
        if row["role"]=="owner" and row["body"].strip():
            return True
    return False


def action_of(number,thread):
    return f"{PREFIX}{number}/{marker(thread)}"


def key_of(state,number,action):
    return hashlib.sha256(canonical([state["project"],number,action,hashlib.sha256(f"{number}/{action}".encode()).hexdigest()])).hexdigest()


def alert_packet(state,number,action,title,body):
    text=words(body)
    return dict(project=state["project"],issue=number,action=action,category="implementation",criteria=[],risk="unknown",
                options=options_of(body),evidence=text,measurement=hashlib.sha256(f"{number}/{action}".encode()).hexdigest())


def raise_alert(cfg,store,state,binding,number,issue,thread):
    """Queue the Question's one Alert. The Alert already queued for this asking is the same one, whatever the Question's
    text has become since."""
    action=action_of(number,thread)
    key=key_of(state,number,action)
    if key in state.get("questions",{}):
        return key
    from .alerts import queue_question
    packet=alert_packet(state,number,action,issue["title"],issue.get("body") or "")
    title=" ".join(str(issue["title"]).split())
    return queue_question(cfg,store,state["epoch"],packet,dict(route="owner",reason=title))


def reading(binding,number,read):
    """(the Question as the tracker holds it, its comments) when it is an open Question, else None."""
    from .question_sweep import read_comments
    issue=read(["api",f"repos/{binding['slug']}/issues/{number}"])
    if issue.get("number")!=number or issue.get("state")!="open" or (issue.get("type") or {}).get("name")!="Question":
        return None
    return issue,read_comments(binding,number,read)


def ask_for(cfg,store,state,numbers,*,read=None,queue=None,binding=None):
    """The Alert key of the first of these Questions that is asked of the owner; a Task parked on Questions raises no
    Alert of its own, it points at theirs."""
    from .config import project_binding
    binding=binding or project_binding(cfg["worktree"])
    read,queue=read or query,queue or status_queue
    asked={item["issue"] for item in queue(binding,"Asked",read=read)["items"]}
    keys=[]
    for number in numbers:
        if number not in asked:
            continue
        found=reading(binding,number,read)
        if found and not answered(found[1]):
            keys.append(raise_alert(cfg,store,state,binding,number,found[0],found[1]))
    return keys[0] if keys else None


def details_of(cfg,rec):
    return json.loads(read_plan(Path(cfg["witness"]).with_suffix(".alerts"),rec["details"]))


def comment_answer(binding,number,text,key,read):
    """The owner's answer, written on the Question as a comment from the owner's own account; once only."""
    endpoint=f"repos/{binding['slug']}/issues/{number}/comments"
    tag=MARK%key[:20]
    body=f"{text}\n\n{tag}"
    pages=read(["api","--paginate","--slurp",endpoint+"?per_page=100"])
    if not any(tag in (row.get("body") or "") for page in pages for row in page):
        read(["api","--method","POST",endpoint,"-f","body="+body])
        pages=read(["api","--paginate","--slurp",endpoint+"?per_page=100"])
        if not any(tag in (row.get("body") or "") for page in pages for row in page):
            raise Refused("the owner's answer awaits readback on its Question")


def set_answered(binding,number,*,read=query,queue=status_queue,write=None):
    if any(item["issue"]==number for item in queue(binding,"Answered",read=read)["items"]):
        return
    if write:
        write(binding,number,"Answered")
    else:
        from .config import registered_program
        from .pull_review import review_checkout
        with review_checkout(binding) as source:
            root=Path(source["root"])
            subprocess.run([*argv_for(registered_program(source,"setStatus")),str(number),"Answered"],cwd=root,check=True,
                           capture_output=True,env=dict(os.environ,PROCESS_PROJECT_ROOT=str(root)),timeout=300)
    if not any(item["issue"]==number for item in queue(binding,"Answered",read=read)["items"]):
        raise Refused("Question status awaits readback")


RETRY=(30,60,120,300,600)


def record(cfg,store,binding,state,enabled,*,read=query,queue=status_queue,write=None,memory=None,clock=time.time):
    """Write each answer the owner gave in an Alert onto its Question as the owner's own comment, then mark the Alert's
    answer recorded. The comment, with its marker, is the Question's answer for every reader: the board status is not
    written here, because the program that sets statuses never sets Answered; the Question moves from Asked when its
    assessment is published. Each Question is handled alone: one that cannot be written is said once for each reason and
    tried again after a growing wait, and never stops the others or the withdrawals."""
    from .question_hold import change
    memory=memory if memory is not None else {}
    root=Path(cfg["witness"]).with_suffix(".alerts")
    for key,rec in sorted(state.get("questions",{}).items()):
        if rec.get("state")!="answered" or rec.get("recorded") or not str(rec.get("action") or "").startswith(PREFIX):
            continue
        failed,due,said=memory.get(key,(0,0,None))
        if clock()<due:
            continue
        number=int(rec["issue"])
        try:
            live=read(["api",f"repos/{binding['slug']}/issues/{number}"])
            if live.get("state")=="open":
                comment_answer(binding,number,read_plan(root,rec["answer"]).decode(),key,read)
            change(store,state,enabled,lambda live_state,key=key:not live_state["questions"][key].update(recorded=True))
            memory.pop(key,None)
        except (OSError,KeyError,TypeError,ValueError,RuntimeError,Refused,subprocess.SubprocessError) as error:
            reason=fault(error)+": "+" ".join(str(error).split())[:200]
            memory[key]=(failed+1,clock()+RETRY[min(failed,len(RETRY)-1)],reason)
            if said!=reason:
                print(f"Question #{number} Alert answer pending: {reason}",file=sys.stderr,flush=True)


def withdraw(cfg,store,state,enabled,wanted,unread=()):
    """Withdraw each unanswered Alert whose Question is not asked of the owner any more, and any pointer Alert of a parked
    Task that names a Question which has its own Alert."""
    from .question_hold import change
    named={}
    for key,rec in state.get("questions",{}).items():
        if rec.get("state") in LIVE and not rec.get("withdrawn"):
            details=details_of(cfg,rec)
            if str(details["action"]).startswith(PREFIX):
                if key not in wanted and int(rec["issue"]) not in unread:
                    named[key]=rec
            elif str(details["action"]).startswith("owner-stop/"):
                numbers={int(n) for n in re.findall(r"Question #(\d+)",details.get("evidence",""))}
                if numbers and numbers<={int(action.split("/")[1]) for action in wanted.values()}:
                    named[key]=rec
    def mark(live):
        for key in named:
            if live["questions"][key].get("state") in LIVE:
                live["questions"][key]["withdrawn"]=True
        return True
    if named:
        change(store,state,enabled,mark)
    return sorted(named)


class QuestionAlerts(OwnerStops):
    """Ask the owner each Question he has not answered, once a minute, on its own thread."""

    def __init__(self,cfg,store,enabled,*,clock=time.monotonic,work=None,read=query,queue=status_queue,write=None):
        super().__init__(cfg,store,enabled,clock=clock,work=work)
        self.read,self.queue,self.write=read,queue,write
        self.due=0
        self.pending={}

    def poll(self):
        if self.clock()<self.due or (self.thread and self.thread.is_alive()):
            return
        self.due=self.clock()+60
        import threading
        self.thread=threading.Thread(target=self.run,name="question-alerts",daemon=True)
        self.thread.start()

    def run(self):
        try:
            self.work()
        except Exception as error:
            print("Question alert sweep pending",fault(error)," ".join(str(error).split())[:300],file=sys.stderr,flush=True)

    def sweep(self):
        from .config import project_binding
        if not self.enabled():
            return
        _,state=self.store.read()
        if not state or (state.get("owner") or {}).get("machine")!=self.cfg["machine"]:
            return
        binding=project_binding(self.cfg["worktree"])
        if binding["slug"]!=state["project"]:
            raise Refused("Question Alerts belong to another registered checkout")
        sweep_once(self.cfg,self.store,state,binding,self.enabled,read=self.read,queue=self.queue,write=self.write,memory=self.pending)


def sweep_once(cfg,store,state,binding,enabled,*,read=query,queue=status_queue,write=None,memory=None):
    """Raise each Asked Question's Alert, record answers, withdraw what is over. Returns the Alerts now wanted by key."""
    wanted,unread={},set()
    for item in queue(binding,"Asked",read=read)["items"]:
        number=item["issue"]
        try:
            found=reading(binding,number,read)
            if not found or answered(found[1]):
                continue
            wanted[raise_alert(cfg,store,state,binding,number,found[0],found[1])]=action_of(number,found[1])
        except (OSError,KeyError,TypeError,ValueError,RuntimeError,Refused,subprocess.SubprocessError) as error:
            unread.add(number)
            print(f"Question #{number} Alert pending: {fault(error)}: {' '.join(str(error).split())[:300]}",file=sys.stderr,flush=True)
    _,state=store.read()
    # Withdrawals come first and never wait on an answer being written: a Question closed for any reason is no longer
    # asked, whatever else is pending.
    withdraw(cfg,store,state,enabled,wanted,unread)
    record(cfg,store,binding,store.read()[1],enabled,read=read,queue=queue,write=write,memory=memory)
    return wanted
