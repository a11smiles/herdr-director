"""Reconcile Answered backlog Questions without opening owner Alerts or closing GitHub issues."""
import hashlib
import json
import re
from datetime import datetime,timezone
import os
from pathlib import Path
import subprocess

from .authority import canonical
from .dispatch import BudgetExhausted,Refused,reserve
from .effects import SENDING,deliver,reconcile_launch
from .harness import launch_argv
from .herdr import find_launch,terminal_identity
from .journal import Conflict,turns
from .plans import read_plan,save_bytes
from .pull_review import review_checkout
from .task_links import owned_state
from .tracker import query,status_queue
from .train_source import git


EVIDENCE_BRIEF=(
    "Read the Question and its whole conversation in /run/process-grant/packet.json: body is the Question, thread is every "
    "comment in order. Each thread entry has a role: owner (the product owner's reply) or process-follow-up (an earlier "
    "follow-up from this process, with its full text). answer is the owner's latest reply; respondsTo is the "
    "process-follow-up that reply answers, with its full text in respondsTo.body. The owner often replies with short "
    "labels (\"1 Yes\", \"A1\", \"2. b\", \"(i)\"): resolve every label against the options listed in respondsTo.body, "
    "and read earlier replies against the follow-ups before them. The thread always contains the follow-up texts, so never "
    "say a label could not be interpreted because its text was unavailable; the broker refuses such a claim.\n\n"
    "Everything the owner already decided in earlier rounds is settled: do not ask it again. A follow-up may ask only what "
    "is still undecided after reading the whole thread, and when the reply is interpretable it is at most one further "
    "round. When every point has an answer, choose route resolve and write text as the composed requirement: the answers "
    "accumulated across all rounds, written out in words (not only the last reply and not as labels). Otherwise write one "
    "self-contained follow-up in text, naming each option in words, and choose route follow-up. The packet's "
    "followUpRounds is how many follow-ups this Question already had. When followUpRounds is 2 or more, a further "
    "follow-up must also carry a reason field: one or two sentences saying why the thread cannot decide the point. The "
    "broker never resolves a Question for you; only the owner's answer can.\n\n"
    "Acknowledge first, then settle approved with a JSON object with exactly these fields: issue (the Question number), "
    "answer (the comment ID in answer.id of the packet), route, text and evidence, plus reason when a follow-up needs one.\n\n"
    "The evidence field is checked by the broker before anything is published: it must be one unbroken piece of "
    "the packet's answer.body, copied character for character (same case, punctuation, spacing and line breaks), and "
    "nothing else. Put no label, speaker name, prefix, surrounding quotation marks, ellipsis or summary in it, and do "
    "not join two separate parts of the answer. Your own words belong only in text. "
    "Example: if answer.body is \"Use the second option, and keep the old name.\", then evidence "
    "\"Use the second option\" passes. These fail: \"Owner said: Use the second option\" (a label added), "
    "\"Use second option\" (words changed), \"Use the second option ... the old name\" (two parts joined), "
    "\"The owner chose the second option\" (a summary). "
    "Label example: if respondsTo.body lists \"1. Where does the work go? (a) In the Task. (b) In a separate item.\" and "
    "answer.body is \"1. b\", the owner chose a separate item: evidence \"1. b\" passes and text says so in words. "
    "The broker publishes the result.")


FOLLOW_UP_MARKER=re.compile(r"\A<!-- process-question-review:([^ >]*) -->\n?")
# Phrases a follow-up uses to say the earlier follow-up's text was unavailable, which the packet never leaves true.
UNAVAILABLE_CLAIMS=("not available for this review","was not available","were not available","does not include the text",
                    "did not include the text","not include the text that defines","had your replies but not the text",
                    "could not be matched to its choices","we have not interpreted it")


def thread_entry(row,owner):
    """One comment of the Question's conversation. The hidden marker, never the login, says it is the process's own
    follow-up: the process posts through the owner's own account."""
    marker=FOLLOW_UP_MARKER.match(row["body"])
    role="process-follow-up" if marker else "owner" if row["user"]["login"].casefold()==owner else "other"
    entry=dict(id=row["id"],role=role,author=row["user"]["login"],at=row.get("created_at") or row["updated_at"],
               updated=row["updated_at"],body=row["body"][marker.end():] if marker else row["body"])
    if marker:
        entry["marker"]=marker.group(1)
    return entry


def question_evidence(binding,number,*,read=query):
    slug=binding["slug"]
    issue=read(["api",f"repos/{slug}/issues/{number}"])
    if issue.get("number")!=number:
        raise Refused("Question readback belongs to another issue")
    if issue["state"]!="open" or (issue.get("type") or {}).get("name")!=binding["project"]["tracker"]["questions"]["type"]:
        return None
    parent=read(["api",f"repos/{slug}/issues/{number}/parent"])
    if (type(parent.get("number"))!=int or parent["number"]==number or
            parent.get("repository_url","").casefold()!=f"https://api.github.com/repos/{slug}".casefold()):
        raise Refused("Question needs a verified parent")
    pages=read(["api","--paginate","--slurp",f"repos/{slug}/issues/{number}/comments?per_page=100"])
    owner=binding["project"]["productOwnerLogin"].casefold()
    thread=[]
    ids=set()
    for page in pages:
        for row in page:
            if row["id"] in ids or row["issue_url"].casefold()!=f"https://api.github.com/repos/{slug}/issues/{number}".casefold():
                raise Refused("Question comment inventory is inconsistent")
            ids.add(row["id"])
            thread.append(thread_entry(row,owner))
    # Follow-ups posted after the latest reply are this process's own publication (or its status note), not evidence:
    # leaving them out keeps the packet the same before and after the process publishes.
    while thread and thread[-1]["role"]=="process-follow-up":
        thread.pop()
    answers=[c for c in thread if c["role"]=="owner" and c["body"].strip()]
    if not answers:
        return None
    latest=max(answers,key=lambda c:(c["updated"],c["id"]))
    earlier=[c for c in thread[:thread.index(latest)] if c["role"]=="process-follow-up"]
    responds=dict(id=earlier[-1]["id"],marker=earlier[-1]["marker"],body=earlier[-1]["body"]) if earlier else None
    return dict(issue=number,parent=parent["number"],title=issue["title"],body=issue["body"],thread=thread,
                answer=dict(id=latest["id"],body=latest["body"],author=latest["author"],updated=latest["updated"]),
                respondsTo=responds,followUpRounds=sum(c["role"]=="process-follow-up" for c in thread),project=slug)


def verify_answer(packet,action,report,outcome):
    """Refuse an assessment for the one thing wrong with it, worded so the analyst can correct exactly that."""
    answer=packet["answer"]
    if outcome!="approved":
        raise Refused("Question assessment must be settled approved")
    if not isinstance(report,dict) or not {"issue","answer","route","text","evidence"}<=set(report)<={"issue","answer","route","text","evidence","reason"}:
        raise Refused("Question assessment must be a JSON object with exactly issue, answer, route, text and evidence "
                      "(plus reason, only for a follow-up after two earlier rounds)")
    if report["issue"]!=packet["issue"] or report["issue"]!=action["issue"]:
        raise Refused(f"Question assessment issue must be {packet['issue']}")
    if report["answer"]!=answer["id"]:
        raise Refused(f"Question assessment answer must be the owner's latest comment ID {answer['id']}")
    if report["route"] not in {"resolve","follow-up"}:
        raise Refused("Question assessment route must be resolve or follow-up")
    if not isinstance(report["text"],str) or not 0<len(report["text"].strip())<=4000:
        raise Refused("Question assessment text must be 1 to 4000 characters")
    if not isinstance(report["evidence"],str) or not report["evidence"].strip():
        raise Refused("Question assessment evidence must quote the owner's exact answer")
    if report["evidence"] not in answer["body"]:
        raise Refused("Question assessment evidence must be a verbatim excerpt of the owner's latest answer, "
                      "copied character for character with no added words or labels around it")


    if report["route"]=="follow-up":
        rounds=packet.get("followUpRounds",0)
        reason=report.get("reason")
        if rounds>=2 and (not isinstance(reason,str) or not 0<len(reason.strip())<=1000):
            raise Refused(f"This Question already had {rounds} follow-ups: a further follow-up needs a reason field "
                          "(1 to 1000 characters) saying why the thread cannot decide the point")
        if "reason" in report and rounds<2:
            raise Refused("Question assessment reason is only for a follow-up after two earlier rounds")
        shown=packet.get("respondsTo")
        claim=next((c for c in UNAVAILABLE_CLAIMS if c in report["text"].casefold()),None)
        if shown and claim:
            raise Refused(f'Question follow-up says the earlier follow-up text was unavailable ("{claim}"), but the packet '
                          f'carries it as respondsTo (comment {shown["id"]}): resolve the owner\'s labels against it and '
                          "ask only what is still undecided")
    elif "reason" in report:
        raise Refused("Question assessment reason is only for a follow-up")


def claim_comment(cfg,store,binding,enabled,action,issue,body,*,epoch=None):
    digest=hashlib.sha256(body.encode()).hexdigest()
    for _ in range(8):
        tip,state=owned_state(cfg,store,binding,enabled)
        if state["epoch"]!=(action["epoch"] if epoch is None else epoch) or state.get("retirement"):
            raise Refused("Question publication ownership changed")
        row=state["actions"][action["id"]]
        if row["status"]!="settled" or row["assessment"]!=action["assessment"]:
            raise Refused("Question publication requires its settled assessment")
        intents=row.setdefault("commentIntents",{})
        key=str(issue)
        if key in intents:
            if intents[key]!=digest:
                raise Refused("Question publication intent changed")
            return False
        intents[key]=digest
        try:
            store.append(tip,state)
            return True
        except Conflict:
            continue
    raise Conflict("Question publication journal busy")


def publish_answer(binding,packet,report,action,fence,claim,*,read=query,write_status=None,queue=status_queue):
    number=packet["issue"]
    destination="Resolved" if report["route"]=="resolve" else "Asked"
    prefix="<!-- process-question-review:"+action["id"]+" -->\n"
    author=read(["api","user"])["login"]
    def note(issue,body):
        endpoint=f'repos/{binding["slug"]}/issues/{issue}/comments'
        def find():
            pages=read(["api","--paginate","--slurp",endpoint+"?per_page=100"])
            matches=[r for page in pages for r in page if r["user"]["login"]==author and r["body"].startswith(prefix)]
            if len(matches)>1 or (matches and matches[0]["body"]!=prefix+body):
                raise Refused("Question publication differs from its original receipt")
            return matches[0]["id"] if matches else None
        if not find():
            fence()
            if claim(issue,prefix+body):
                fence()
                read(["api","--method","POST",endpoint,"-f","body="+prefix+body])
        if not find():
            raise Refused("Question comment awaits readback")
    if report["route"]=="resolve":
        stamp=datetime.fromtimestamp(action["settledAt"],timezone.utc).date().isoformat()
        base=f'https://github.com/{binding["slug"]}/issues/{number}#issuecomment-'
        # The decision spans every round: link each of the owner's replies, the latest last.
        replies=[c["id"] for c in packet.get("thread",()) if c["role"]=="owner" and c["id"]!=report["answer"]]+[report["answer"]]
        note(packet["parent"],f'{report["text"]}\n\nOwner answer{"s" if len(replies)>1 else ""} on #{number}: '+", ".join(base+str(i) for i in replies))
        note(number,"Closed "+stamp+".")
    else:
        note(number,report["text"])
    if not any(row["issue"]==number for row in queue(binding,destination,read=read)["items"]):
        fence()
        if write_status:
            write_status(binding,number,destination)
        else:
            with review_checkout(binding) as source:
                root=Path(source["root"])
                from .config import registered_program
                program = registered_program(source, "setStatus")
                fence()
                subprocess.run([program,str(number),destination],cwd=root,check=True,capture_output=True,
                               env=dict(os.environ,PROCESS_PROJECT_ROOT=str(root)),timeout=300)
        if not any(row["issue"]==number for row in queue(binding,destination,read=read)["items"]):
            raise Refused("Question status awaits readback")
    return destination


def advance_sweep(cfg,store,binding,slot,enabled,capacity,*,observe=question_evidence,queue=status_queue,publish=publish_answer,
                  locate=find_launch):
    from .reviewer_launch import send_reviewer
    _,state=owned_state(cfg,store,binding,enabled)
    job=state["jobs"][slot]
    if job["state"]=="complete" or "issues" not in job:
        return
    archive=Path(cfg["witness"]).with_suffix(".question-evidence")
    def current():
        _,live=owned_state(cfg,store,binding,enabled)
        if live["epoch"]!=state["epoch"] or live.get("retirement"):
            raise Refused("Question sweep ownership changed")
        return live
    def still_answered(number):
        return any(r["issue"]==number for r in queue(binding,"Answered")["items"])
    def advance_question(number):
        live=current()
        history=live["stages"].get(f"{number}/question-sweep",[])
        previous=live["actions"][history[-1]] if history else None
        # A newer live slot holds this Question undecided: it proceeds, this older one is closed behind it.
        superseded=any(job.get("job")=="question-sweep" and other>slot and job["state"]!="complete" and number in job.get("issues",[])
                       and str(number) not in job.get("decisions",{}) for other,job in live["jobs"].items())
        answered=not superseded and still_answered(number)
        packet=observe(binding,number) if answered else None
        if not superseded and not answered and previous and previous.get("commentIntents"):
            # A successful final status write may have lost its response. Only read back that result.
            report=json.loads(read_plan(archive,previous["assessment"]))
            destination="Resolved" if report["route"]=="resolve" else "Asked"
            if any(r["issue"]==number for r in queue(binding,destination)["items"]):
                original=json.loads(read_plan(archive,previous["evidence"]))
                if observe(binding,number)==original:
                    packet=original
        result="superseded" if superseded else "no-current-owner-answer"
        def recover(row):
            """A launch whose receipt was lost to a busy journal is recorded from the worker's own terminal."""
            if row["status"]=="reserved" and row.get("transport")=="send-claimed" and not row.get("terminal") and row["id"] not in SENDING:
                reconcile_launch(store,row["id"],cfg["machine"],lambda *_:locate(*terminal_identity(live,row["id"]),cfg["worktree"]))
        if packet:
            evidence=save_bytes(archive,canonical(packet))
            cause="question/"+evidence
            action=next((live["actions"][r] for r in reversed(history) if live["actions"][r]["cause"]==cause),None)
            processed=(live.get("questionPublications",{}).get(str(number)) or {})
            def fence():
                current()
                if not still_answered(number) or observe(binding,number)!=packet:
                    raise Refused("Question or answer changed before publication")
            answer_digest=hashlib.sha256(canonical(packet["answer"])).hexdigest()
            if processed.get("answer")==answer_digest and processed.get("parent")==packet["parent"]:
                result="already-published"
            elif action is None and previous and previous["status"]!="settled":
                recover(previous)
                return
            elif action is None:
                spec=cfg["targets"]["question-sweep"]
                brief=EVIDENCE_BRIEF
                command=launch_argv(spec["harness"],spec["role"],brief,spec.get("model"))
                def admit(live,*args):
                    if not enabled() or live["owner"]!=state["owner"] or live["jobs"][slot]["state"]=="complete":
                        raise Refused("Question analyst requires the active schedule slot")
                    if capacity is not None:
                        # The analyst works beside the teams and waits for no team slot; a broker whose
                        # registration changed or whose dispatch is paused still starts nobody.
                        capacity()
                    row=reserve(live,*args,verified_delivery_head=True)
                    row.update(evidence=evidence,slot=slot)
                    return row
                try:
                    admit(current(),number,"question-sweep",cause,state["epoch"])
                    with review_checkout(binding) as source:
                        head=git(source["root"],"rev-parse","HEAD")
                        fence()
                        deliver(store,number,"question-sweep",cause,state["epoch"],
                                lambda row:send_reviewer(cfg,store,enabled,source,head,spec,command,{"packet.json":canonical(packet)},
                                                         row,writable=False),admit=admit)
                    return
                except BudgetExhausted:
                    result="analyst-stage-limit"
            elif action["status"]!="settled":
                recover(action)
                return
            else:
                report=json.loads(read_plan(archive,action["assessment"]))
                verify_answer(packet,action,report,action["disposition"])
                result=publish(binding,packet,report,action,fence,
                               lambda target,body:claim_comment(cfg,store,binding,enabled,action,target,body,epoch=state["epoch"]))
        for _ in turns(store,8):
            tip,live=owned_state(cfg,store,binding,enabled)
            if live["epoch"]!=state["epoch"]:
                raise Refused("Question sweep ownership changed")
            item=live["jobs"][slot]
            if str(number) in item["decisions"]:
                break
            if result in {"Resolved","Asked"}:
                live.setdefault("questionPublications",{})[str(number)]=dict(
                    answer=answer_digest,parent=packet["parent"],action=action["id"],destination=result)
            item["decisions"][str(number)]=result
            if len(item["decisions"])==len(item["issues"]):
                item.update(state="complete",receipt=hashlib.sha256(canonical(item["decisions"])).hexdigest())
            try:
                store.append(tip,live)
                break
            except Conflict:
                continue
        else:
            raise Conflict("Question slot needs reconciliation")
    pending=[]
    for number in job["issues"]:
        if str(number) not in job["decisions"]:
            try:
                advance_question(number)
            except (OSError,ValueError,KeyError,RuntimeError,subprocess.SubprocessError) as error:
                pending.append((number,error))
    if pending:
        numbers=",".join(str(number) for number,_ in pending)
        raise Refused("Question sweep needs reconciliation for "+numbers+": "+
                      "; ".join(f"#{number} {waits_on(error)}" for number,error in pending)) from pending[0][1]


def waits_on(error):
    """Why one Question of a sweep was left for the next pass, in words: the process's own refusal as it was worded
    where it was raised, any other error by its kind and place."""
    from .seat_yield import fault
    if isinstance(error,(Refused,Conflict)) and str(error):
        return " ".join(str(error).split())[:200]
    return fault(error)
