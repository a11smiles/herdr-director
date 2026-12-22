"""Review comments on a published pull request converge.

The repository's code reviewer reads every head that is pushed, so each correcting commit can draw new comments, and
each round costs a development turn, both reviews, and a security review of the new head. Three rules end that:

- a developer whose comments need no code change answers each with a reason and makes no commit. The head stays, so
  no review is made again. The Governor confirms the reasons before the process posts them and resolves the comments;
- every correction is told what the Task's earlier comments were answered with, so a repeat is answered by reference;
- from the third round of one Task the comments still open go to the Governor as one case, before any developer.

Every comment still ends resolved with a correction or a reason: nothing here closes one without either."""
import json
import re
import sys
from pathlib import Path

from .governor import Refused
from .plans import read_plan

ROUNDS=2          # rounds a developer answers by itself before the Governor rules on what is still open
LIMIT=5           # rounds of comments one Task has; the round after them closes what an automated reviewer still has open
AUTOMATED=("copilot-pull-request-reviewer",)
FINDING=re.compile(r"\[R[1-3]\]")  # a delivery review's finding, posted under the repository owner's login
BOUND=("The repository's automated reviewer has now commented in %d rounds on this Task, each answered in code or with a "
       "reason. No further round is made: this comment is answered with this recorded reason and resolved, and the Task "
       "goes on to its delivery gate.")
UNRULED=("The Governor gave no ruling on this round after %d cases, and the developer's reason for each comment stands "
         "on an unchanged head: it is posted and the comment resolved, and the Task goes on to its delivery gate.")
FINAL=("These comments were answered with a reason on an unchanged head and the Governor gave no ruling on them. A "
       "comment that is not an automated reviewer's stands unless the code changes: the developer delivers a commit "
       "that corrects it, an answers-only result is refused for it, and the security review then judges the finding "
       "again on the new head.")
STANDING="the same review finding answered three times"
TIMES=3           # times one finding (reviewer, file, text) is answered before the Governor is asked once whether it stands
STANDING_QUESTION=("The findings under standingFindings were each answered three times on this Task (answeredBefore) and were raised again "
                   "after each answer was resolved. Rule once whether each stands. "+"%s"+": a finding no written criterion asks for is "
                   "ruled not required: closure is the reason, it is posted on the comment and the comment resolved, and the reviewer "
                   "is told on every later head that the finding is ruled not required, so it blocks again only with new evidence. "
                   "%s"+": a finding that names a real defect against the written criteria stands, and the developer corrects it in code. "
                   "Quote decidingEvidence from one sentence of the evidence that has no quotation mark or line break in it.")
ANSWER,CORRECT="answer-with-reason","correct-within-approved-scope"
REASON="review comment rounds"
FILE="answers.json"
SIZE=65536
NO_COMMIT=("When no comment needs a code change, make no commit at all: write /run/process-outbox/"+FILE+" (or "
           "$PROCESS_WORKER_OUTBOX/"+FILE+") as {\"<number>\": \"not an issue - <why>\" or \"handled elsewhere - "
           "<where>\"} with one entry for every comment, and settle approved on your unchanged head. The head is not "
           "replaced, so nothing is reviewed again; the Governor confirms your reasons and the process posts them and "
           "resolves the comments. ")
BRIEF=("Every comment still open on the pull request is in this one list: answer all of them in this turn. A comment "
       "that names no defect in what the written criteria ask for (a style or naming preference, a hardening or test "
       "the criteria do not name, a case that cannot occur here) is answered with a reason and no code change. A "
       "comment that repeats a point this Task already answered, listed under answeredBefore in correction.json, is "
       "answered 'handled elsewhere - <that answer and its head>'. One correction push answers every open "
       "comment. Re-run \"Before every push\" on the whole diff. When a comment shows a class of defect, find "
       "every other instance in the diff and fix them in the same push. "+NO_COMMIT)
QUESTION=("The pull request of this Task has review comments nobody resolved, in round %d of comments on it. Each must "
          "end resolved with a correction or a reason. Choose once for all the comments under threads. "
          +ANSWER+": none of them names a defect in what the written criteria ask for (a preference, a hardening or "
          "test the criteria do not name, a case that cannot occur, or a repeat of a point under answeredBefore); "
          "closure is the reason, written to stand on its own, and it is posted as the reply to each comment, which "
          "is then resolved with no code change. Where developerAnswers gives the developer's own reason for a "
          "comment, choose this when those reasons hold. "
          +CORRECT+": at least one comment names a real defect against the written criteria; closure names which "
          "comments the developer corrects in code and which it answers with which reason, and the developer is "
          "bound to that. Quote decidingEvidence from one sentence of the evidence that has no quotation mark or "
          "line break in it.")


def _storage(cfg):
    return Path(cfg["witness"]).with_suffix(".pr-evidence")


def finding_key(row):
    """What makes two comments one finding: the same reviewer, the same file and the same text (spacing and case ignored).
    A comment as the record keeps it (`comment`, already shortened) and as the pull request has it (`body`) agree."""
    from .train_answers import digest
    text=digest(row["body"]) if row.get("body") is not None else digest(row.get("comment"),kept=True)
    return ":".join((str(row.get("author") or "").removesuffix("[bot]"),str(row.get("path") or ""),text or ""))


def standing(rows,threads,task):
    """[dict(key, path, times)]: the findings among `threads` that this Task answered TIMES times before (`rows` are
    answered_before's), that no Governor case has been asked about. Each is asked once, whatever the answer."""
    counts={}
    rows=[row for row in rows if isinstance(row,dict)]
    for row in rows:
        counts[finding_key(row)]=counts.get(finding_key(row),0)+1
    threads=[row for row in threads if isinstance(row,dict)]
    asked={key for case in task.get("commentCases",[]) for key in case.get("standing") or []}
    return [dict(key=finding_key(row),path=row.get("path"),times=counts[finding_key(row)]) for row in threads
            if counts.get(finding_key(row),0)>=TIMES and finding_key(row) not in asked]


def automated(row):
    """Whether a comment is the repository's automated reviewer's, which a round limit may close. A delivery review's
    finding, a person's comment, and one whose author is unknown are never closed that way."""
    return isinstance(row,dict) and str(row.get("author") or "").removesuffix("[bot]") in AUTOMATED and not FINDING.search(row.get("body") or "")


def ending(task,decision,threads,number,*,forced=False,cases=3):
    """The result that closes a round of comments without a Governor turn or a developer, or None. From round LIMIT+1 of
    one Task the automated reviewer's comments are answered by the process with a recorded reason. A round the Governor
    left without a ruling, whose developer reasons stand on the same head as an earlier unruled case, is closed with those
    reasons when they are all an automated reviewer's; when one is not, the comment is settled as a correction in code
    that is final (see final): the developer is not sent it as an answer again, and nobody is parked."""
    if not threads:
        return None
    every=all(automated(row) for row in threads)
    if every and number>LIMIT:
        return dict(route="implement",choice=ANSWER,closure=BOUND%(number-1),bound=True)
    again=any(row.get("unruled") and row.get("digest")==decision["digest"] and row.get("head")==decision["head"]
              for row in task.get("commentCases",[]))
    said=decision.get("answers") or {}
    if forced and again and all(said.get(str(index)) for index in range(1,len(threads)+1)):
        return (dict(route="implement",choice=ANSWER,closure=UNRULED%cases,bound=True) if every
                else dict(route="implement",choice=CORRECT,closure=FINAL,final=True))
    return None


def final(task,digest):
    """Whether these comments were settled as a correction in code that is final: no answers-only turn is taken for them."""
    return any(row.get("final") and row.get("digest")==digest for row in task.get("commentCases",[]))


def binding_of(cfg):
    from .config import project_binding
    return project_binding(cfg["worktree"])


def _packet(storage,digest,load=read_plan):
    try:
        packet=json.loads(load(storage,digest))
    except (OSError,ValueError,TypeError,Refused):
        return {}
    return packet if isinstance(packet,dict) else {}


def answering_turns(state,issue,storage,*,load=read_plan):
    """(turn, its comment packet) for every finished development turn of this Task that was sent review comments."""
    rows=[]
    for receipt in state.get("stages",{}).get(f"{issue}/development",[]):
        action=state["actions"][receipt]
        if action.get("status")!="settled":
            continue
        for digest in dict.fromkeys((action.get("gateEvidence"),action.get("threadEvidence"))):
            packet=_packet(storage,digest,load) if digest else {}
            if packet.get("threads"):
                rows.append((action,packet))
                break
    return rows


def rounds(state,issue,task,storage,*,load=read_plan):
    """How many rounds of review comments this Task has had: the development turns that were sent comments, and the
    Governor cases that answered a round without a turn. The cases of one chain of standing findings are one round: the
    case that started the chain counts, the cases chained after it (each its own finding's ruling) do not."""
    # One reviewer round is one packet of comments: the case that closed some of them names the rest (`rest`), and the
    # developer's turn for that rest, or a later case's, is part of the same round and counts nothing more.
    rested={row["rest"] for row in task.get("commentCases",[]) if row.get("rest")}
    turns=[turn for turn,packet in answering_turns(state,issue,storage,load=load)
           if not {turn.get("gateEvidence"),turn.get("threadEvidence")}&rested]
    return len(turns)+len([row for row in task.get("commentCases",[]) if row.get("choice")==ANSWER and not row.get("chained")])


def answered_before(binding,state,issue,task,storage,*,answers=None,load=read_plan):
    """What this Task's earlier review comments were answered with, for the developer and the Governor to refer to."""
    from .security_threads import developer_answers
    from .convergence import short
    rows=[]
    for action,packet in answering_turns(state,issue,storage,load=load):
        said=action.get("answersOnly") or {}
        if not said and action.get("head") and action.get("head")!=action.get("inputHead"):
            try:
                said=(answers or developer_answers)(binding,action["inputHead"],action["head"])
            except Exception:  # an unread answer is left out; the comment it answered is closed all the same
                said={}
        for number,row in enumerate(packet["threads"],1):
            answer=said.get(number) or said.get(str(number))
            if answer:
                rows.append(dict(path=row.get("path"),line=row.get("line"),comment=short(row.get("body"),400),
                                 answer=short(answer,400),head=str(action.get("head") or "")[:12],
                                 author=row.get("author"),thread=row.get("thread"),side=row.get("side"),
                                 measured=packet.get("head") or action.get("inputHead")))
    for case in task.get("commentCases",[]):
        if case.get("choice")==ANSWER:
            packet=_packet(storage,case.get("digest"),load)
            # Only the comments the ruling closed are answered by it: any other comment of the round was never ruled on.
            shut=case.get("closed")
            rows+=[dict(path=row.get("path"),line=row.get("line"),comment=short(row.get("body"),400),
                        answer=short("Governor ruling: "+(("ruled: not required, by %s - "%str(case.get("digest"))[:12])
                                                          if finding_key(row) in (case.get("standing") or []) else "")
                                     +case.get("statement",""),400),head=str(case.get("head") or "")[:12],
                        author=row.get("author"),thread=row.get("thread"),side=row.get("side"),
                        measured=packet.get("head") or case.get("head"))
                   for row in packet.get("threads",[]) if not isinstance(shut,list) or row.get("thread") in shut]
    return rows[-30:]


def owed(state,issue,task,packet,digest,storage,*,load=read_plan,before=None):
    """The journal changes that put a round of comments to the Governor instead of a developer, or None. From the third
    round on, unless the round before was the Governor's and it returned no ruling: then the developer's turn and the
    Task's limit of gate corrections apply as they always did."""
    if packet.get("checks") or not packet.get("threads") or digest in task.get("resolved",[]):
        return None
    count=rounds(state,issue,task,storage,load=load)
    cases=task.get("commentCases",[])
    found=standing(before or [],packet["threads"],task)
    if found:
        # A finding answered TIMES times and raised again is put once, alone, to the Governor as a standing ruling; the reviewer
        # is told its ruling and nothing here closes a comment.
        return dict(stage="adjudicate-delivery-gate",gateDecision=dict(
            gate="threads",head=packet["head"],digest=digest,receipt=task.get("prReceipt"),exhausted=[],reason=STANDING,
            round=count+1,standing=found[:1]))
    if count+1>LIMIT and all(automated(row) for row in packet["threads"]):
        # The round limit ends them (ending): a round of the same comments on the same head that was seen before is
        # opened again for that, or the developer's refused handoffs would stop the Task before the limit closes them.
        return dict(stage="adjudicate-delivery-gate",gateDecision=dict(
            gate="threads",head=packet["head"],digest=digest,receipt=task.get("prReceipt"),exhausted=[],reason=REASON,
            round=count+1))
    if (count<ROUNDS or (cases and cases[-1].get("unruled") and cases[-1].get("round")==count)
            or any(row.get("digest")==digest and row.get("head")==packet["head"] for row in cases)):
        return None
    return dict(stage="adjudicate-delivery-gate",gateDecision=dict(
        gate="threads",head=packet["head"],digest=digest,receipt=task.get("prReceipt"),exhausted=[],reason=REASON,
        round=count+1))


def is_case(decision):
    return (decision or {}).get("reason") in (REASON,STANDING)


def evidence(text,decision,count):
    """The Governor's evidence for one round: the comments as measured, the question, and the developer's reasons."""
    facts=dict(gate=text,question=QUESTION%count)
    if decision.get("reason")==STANDING:
        facts.update(question=STANDING_QUESTION%(ANSWER,CORRECT),standingFindings=decision.get("standing") or [])
    if decision.get("answers"):
        facts["developerAnswers"]=decision["answers"]
    return json.dumps(facts,sort_keys=True,ensure_ascii=False)


def ruled_after_review(state,issue,head,evidence):
    """Whether the Governor ruled on this very correction after its review began to judge, by the same record the re-review reads
    (delivery_review.ruled_since): the Task's binding answers that review, or a turn that was sent this same correction, and was
    recorded after the latest Not Ready delivery review of this head began. The unchanged head then goes through every gate again
    and a new delivery review is owed it; a binding with no ruling of the Task behind it is no ruling."""
    from .delivery_review import ruled_since
    rows=[state["actions"][key] for key in state.get("stages",{}).get(f"{issue}/delivery-review",[]) if key in state["actions"]]
    rows=[row for row in rows if row.get("status")=="settled" and row.get("head")==head and row.get("disposition")=="revision-required"]
    if not rows:
        return False
    review=rows[-1]
    bound=(state.get("tasks",{}).get(str(issue)) or {}).get("governorBinding") or {}
    answered=state["actions"].get(bound.get("receipt")) or {}
    tied=bound.get("receipt")==review.get("id") or (bool(evidence) and answered.get("gateEvidence")==evidence)
    return (tied and (bound.get("at") or 0)>(review.get("reservedAt") or review.get("settledAt") or 0)
            and ruled_since(state,issue,review))


def empty_packet(cfg,action):
    """Whether the correction this turn was sent can be read and names no check and no review thread a developer could answer."""
    try:
        packet=_packet(_storage(cfg),action.get("gateEvidence"),read_plan)
    except (KeyError,TypeError):
        return False
    return bool(packet) and not packet.get("checks") and not packet.get("threads")


def gate_owed(cfg,action,*,load=read_plan,settled=False,ruled=False):
    """What a development turn that hands off its unchanged head still owes, from the correction it was sent: None when
    the correction cannot be read, dict(nothing=True) when it names nothing a developer can change (hosted checks that
    failed with no text anywhere: the process starts them again itself), else dict(said=the one thing missing)."""
    from .gate_findings import told
    packet=_packet(_storage(cfg),action.get("gateEvidence"),load)
    checks,threads=packet.get("checks") or [],packet.get("threads") or []
    head=str(action.get("inputHead"))[:12]
    from .check_report import FILE as CHECKS,ROUTE,SHAPE,names
    if names(packet) is not None and not checks:
        # A delivery-gate decision that stood on failed hosted checks: the packet lists none of them.
        return dict(said=f"the head {head} is unchanged and no {CHECKS} is in your outbox: commit the fix for the failed "
                         f"hosted checks as a new commit on top of {head} and hand off that head. "+ROUTE)
    if not checks and not threads:
        # Nothing a developer can change or answer: after a ruling that amended what the review judged, the unchanged head
        # is the hand-in, verified like any other and judged again by the delivery review.
        return dict(nothing=True) if ruled and packet else None
    if checks and not threads and not any(told(row) for row in checks):
        return dict(nothing=True)
    refusal=action.get("receiptRefusal") or {}
    if (checks and not threads and refusal.get("count",0)>=3 and str(refusal.get("reason","")).startswith("delivery gate correction")):
        # The worker was refused three times for handing in the head it was sent, and no commit of its own can make a
        # failed hosted check different: the process takes the head as a no-change handoff and starts the checks again
        # itself (gate_findings.route); a check that fails again goes through the Task's bounded gate corrections.
        return dict(nothing=True)
    if settled and threads:
        return dict(said=f"the head {head} is unchanged, and an answers-only result is refused for these {len(threads)} review "
                         "comments: they were answered with a reason, the Governor gave no ruling, and they stand unless the code "
                         f"changes. Commit the correction they name as a new commit on top of {head} and hand off that head; "
                         "the security review then judges the finding again on it")
    if checks:
        return dict(said=f"the head {head} is unchanged, and the failing hosted checks "
                         f"({', '.join(row['name'] for row in checks if told(row))}) are not fixed: commit the fix for the "
                         f"failures named under checks in correction.json as a new commit on top of {head} and hand off "
                         "that head; a head that is not new cannot be verified, and answers.json answers review comments only"
                         +("" if threads else ". "+ROUTE))
    said=written(cfg,action.get("id")) if action.get("id") else None
    if said:
        from .review_threads import answer_case
        bad=[str(number) for number in range(1,len(threads)+1) if answer_case(said.get(number))!="reasoned"]
        if bad:
            return dict(said=f"the head {head} is unchanged and your {FILE} does not answer review comment(s) {', '.join(bad)} with a "
                             "reason: each entry must begin 'not an issue - <why>', 'not applicable - <why>', 'false positive - <why>', "
                             "'handled elsewhere - <where>' or 'already addressed - <where>' (an entry that says 'corrected' needs a "
                             f"new commit), and the numbers 1 to {len(threads)} must each have one. Fix those entries, or commit the "
                             f"fix as a new commit on top of {head} and hand off that head")
    return dict(said=f"the head {head} is unchanged and no answers.json is in your outbox with a reason for each of the "
                     f"{len(threads)} review comments: write {FILE} as "+'{"1": "not an issue - <why>", ...}'+f" with one entry "
                     f"for each of the numbers 1 to {len(threads)}, or commit the fix for the comments that are right as a new "
                     f"commit on top of {head} and hand off that head")


def written(cfg,action_id,*,area=None):
    """The answers a developer left in its outbox, by comment number, or None."""
    if area is None:
        from .worker_receipts import action_area as area
    try:
        said=json.loads((area(cfg,action_id)/"outbox"/FILE).read_bytes()[:SIZE])
    except (OSError,ValueError,Refused):
        return None
    if not isinstance(said,dict):
        return None
    return {int(key):" ".join(value.split())[:1000] for key,value in said.items()
            if str(key).isdigit() and isinstance(value,str)}


def note_answers(cfg,store,state,action,request,*,read=None,load=read_plan):
    """Record on a development turn that it answers every one of its review comments with a reason and changes no
    code. Its settlement is then taken on the unchanged head (broker._verify_developer_head) and the Governor
    confirms the reasons (workflow.finish_stage, adjudication.adjudicate_gate). A turn that leaves a comment without a
    reason, or says it corrected one, is not marked: a correction is a commit."""
    from .journal import Conflict
    from .review_threads import answer_case
    task=state.get("tasks",{}).get(str(action.get("issue")))
    if (not task or action.get("stage")!="development" or request.get("target")!="approved"
            or action.get("status")!="acknowledged" or action.get("repairPr") or not action.get("gateEvidence")
            or request.get("head")!=action.get("inputHead") or task.get("active")!=action.get("id")
            or (task.get("publication") or {}).get("head")!=action.get("inputHead") or action.get("answersOnly")):
        return
    if final(task,action["gateEvidence"]):
        return
    packet=_packet(_storage(cfg),action["gateEvidence"],load)
    threads=packet.get("threads") or []
    said=(read or written)(cfg,action["id"]) or {}
    if (packet.get("gate")!="threads" or packet.get("checks") or not threads
            or any(answer_case(said.get(number))!="reasoned" for number in range(1,len(threads)+1))):
        return
    for _ in range(8):
        tip,live=store.read()
        turn=live.get("actions",{}).get(action["id"]) or {}
        if turn.get("status")!="acknowledged":
            return
        turn["answersOnly"]={str(number):said[number] for number in range(1,len(threads)+1)}
        try:
            store.append(tip,live)
            action["answersOnly"]=turn["answersOnly"]
            return
        except Conflict:
            continue


def confirm(task,action):
    """Send a turn that answered every comment with a reason to the Governor. True when it was such a turn."""
    published=task.get("publication") or {}
    if (action.get("stage")!="development" or action.get("disposition")!="approved" or not action.get("answersOnly")
            or action.get("head")!=action.get("inputHead") or published.get("head")!=action.get("head")):
        return False
    task.pop("gateCorrection",None)
    task.update(stage="adjudicate-delivery-gate",correction=None,gateDecision=dict(
        gate="threads",head=action["head"],digest=action["gateEvidence"],receipt=task.get("prReceipt"),exhausted=[],
        reason=REASON,answers=action["answersOnly"],turn=action["id"]))
    return True


def answer(cfg,binding,task,decision,closure,*,close=None,load=read_plan,bound=False):
    """Post the reason to every comment of the round and resolve it. The resolved threads, or None when one of them
    is not on this open pull request head any more: the round is then measured again."""
    if close is None:
        from .stop_rulings import close_comment as close
    published=task.get("publication") or {}
    head=decision["head"]
    said=decision.get("answers") or {}
    closed=[]
    asked={found.get("key") for found in decision.get("standing") or []}
    for number,row in enumerate(_packet(_storage(cfg),decision["digest"],load).get("threads",[]),1):
        if asked and finding_key(row) not in asked:
            # A standing ruling is about the findings it was asked: any other comment of the round was never ruled on.
            continue
        own=said.get(str(number))
        text=((f"Answered with a reason at {head[:12]}: {own} {closure}" if own else closure) if bound
              else f"Answered with a reason at {head[:12]}, which the Governor confirmed: {own} The Governor's ruling: {closure}"
              if own else f"Governor ruling for this pull request at {head[:12]}: {closure}")
        train=row.get("train")
        if not close(binding,train["pr"] if train else published.get("pr"),None if train else head,row["thread"],closure,body=text):
            return None
        closed.append(row["thread"])
    return closed


def unclosed(cfg,decision,closed,*,load=read_plan):
    """The digest of the round's comments that `closed` (answer's thread ids) did not resolve, saved as a packet of their
    own, numbered from 1; None when every comment of the round is closed."""
    from .plans import save_bytes
    from .authority import canonical
    packet=_packet(_storage(cfg),decision["digest"],load)
    left=[dict(row,number=index) for index,row in enumerate([row for row in packet.get("threads",[]) if row.get("thread") not in closed],1)]
    if not left:
        return None
    return save_bytes(_storage(cfg),canonical(dict(packet,threads=left)))


def record(task,decision,result,count,now,*,closed=None,rest=None):
    """Keep what was decided for this round on the Task."""
    ruled=result.get("route")=="implement" and result.get("choice") in (ANSWER,CORRECT) and bool(result.get("closure"))
    row=dict(digest=decision["digest"],head=decision["head"],round=(decision["round"] if decision.get("chained") and decision.get("round") else count),at=now)
    if decision.get("chained"):
        row["chained"]=True
    if ruled:
        row.update(choice=result["choice"],statement=" ".join(str(result["closure"]).split()),
                   **{name:True for name in ("bound","final") if result.get(name)})
        if result["choice"]==CORRECT and count>LIMIT:
            # The Governor's ruling after the round limit is the last one: its named change is dispatched as final, so
            # the developer commits it and an answers-only result is refused for it.
            row["final"]=True
    else:
        row["unruled"]=True
    if closed is not None:
        row["closed"]=closed
    if rest:
        row["rest"]=rest
    if decision.get("standing"):
        row["standing"]=[found["key"] for found in decision["standing"]]
    task.setdefault("commentCases",[]).append(row)
    return row


def announce(issue,pr,row,out=None):
    count=len(row.get("closed") or [])
    print(f"Task #{issue} review comments, round {row.get('round')}: "
          +(f"no ruling on an unchanged head: the comment stands unless the code changes, and the developer must commit "
            f"its correction ({row['statement'][:200]})" if row.get("final")
            else f"the round limit ended it: {count} comment{'' if count==1 else 's'} answered with a recorded reason and resolved "
            f"on PR #{pr}; the Task goes on to its delivery gate" if row.get("bound")
            else f"the Governor answered {count} with a reason and the process resolved them on PR #{pr}; no head changes, "
            f"nothing is reviewed again: {row['statement'][:300]}" if row.get("choice")==ANSWER
            else f"the Governor ruled that the developer corrects in code: {row['statement'][:300]}" if row.get("choice")
            else "the Governor returned no ruling, so the developer answers them within the approved scope"),
          file=out or sys.stderr,flush=True)


def ruling(task,digest):
    """What a developer's brief says of the Governor's ruling on the comments it is sent, or ''."""
    for row in reversed(task.get("commentCases",[])):
        if row.get("digest")!=digest:
            continue
        if row.get("choice")!=CORRECT:
            break
        if row.get("final"):
            return " The process settled these comments: "+row["statement"]
        return (" The Governor ruled on these comments: "+row["statement"]+" That ruling is binding: correct "
                "what it says is corrected, and answer the others with the reason it gives.")
    return ""
