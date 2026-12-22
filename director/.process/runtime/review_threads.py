"""Review comments on a pull request the process owns are an obligation from the moment they are posted.

Every publication pass reads the unresolved review threads of each open pull request the process owns, a registered
Task's and an existing one's, and records them against the head they were read on. A recorded comment is owed a
correction as soon as no worker of that Task is out, whatever stage the Task is in. A comment is closed in one of
two ways and no other: its developer corrected the code, and the process resolves the comment once that commit is on
the pull request, without a reply; or its developer wrote why it is not an issue or where it is handled, a review
confirmed that head, and the process posts that reason as the reply and resolves the comment. A comment with no
answer line stays open, keeps the Task out of Ready and is owed again."""
import json
import re
import subprocess
import sys
import time

from .authority import canonical
from .dispatch import Refused,Unreadable,check_epoch
from .journal import Conflict
from .plans import read_plan,save_bytes
from .seat_yield import fault


EVERY=120
TRIES=3
REVIEW_WAIT=1200
FAILURES=(Refused,OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError)
# A delivery review's finding, posted under the repository owner's login.
FINDING=re.compile(r"\[R[1-3]\]")
# Where a registered Task can sit with nobody out while its published head has comments.
WAITING=("conformance","qa","completion","complete")
THREADS="""query($owner:String!,$repo:String!,$number:Int!,$after:String){repository(owner:$owner,name:$repo){
  pullRequest(number:$number){headRefOid state reviewThreads(first:100,after:$after){pageInfo{hasNextPage endCursor}
  nodes{id isResolved isOutdated diffSide path line startLine originalLine comments(first:1){nodes{author{login} body}}}}
  comments(last:100){pageInfo{hasPreviousPage startCursor} nodes{body}}}}}"""
EARLIER="""query($owner:String!,$repo:String!,$number:Int!,$before:String){repository(owner:$owner,name:$repo){
  pullRequest(number:$number){comments(last:100,before:$before){pageInfo{hasPreviousPage startCursor} nodes{body}}}}}"""
# The marks of a comment of a closed draft train carried to a pull request as a general comment (dead_train).
CARRIED="<!-- carried-from:"
SETTLED="<!-- carried-settled -->"
CORRECTED=re.compile(r"^(?:corrected|fixed)\b",re.I)
REASONED=re.compile(r"^(?:not an issue|not applicable|false positive|handled elsewhere|already addressed)\b",re.I)
ANSWER_FORMS=("In the commit message write one line for every comment, in the form 'Thread <number>: corrected - "
              "<what changed>' when you changed the code for it, 'Thread <number>: not an issue - <why>' when the "
              "comment is wrong, or 'Thread <number>: handled elsewhere - <where>' when the code already does what it "
              "asks. A corrected comment is resolved by the process once your commit is on the pull request. For the "
              "other two the process posts your reason as the reply and resolves the comment once a review has "
              "confirmed your head, so the reason must stand on its own. A comment without its line stays open and "
              "comes back to you. A comment that carries [R1], [R2] or [R3] is a delivery review's finding: correct "
              "it unless the code already satisfies it.")


def read_threads(binding,pr,*,read=None):
    """The pull request's head, state and every unresolved review thread with who opened it."""
    if read is None:
        from .tracker import query as read
    owner,repo=binding["slug"].split("/")
    args=["api","graphql","-f","query="+THREADS,"-f","owner="+owner,"-f","repo="+repo,"-F","number="+str(pr)]
    rows,cursor,cursors=[],None,set()
    while True:
        reply=read(args+(["-f","after="+cursor] if cursor else []))
        if not isinstance(reply,dict) or reply.get("errors"):
            raise Refused("GitHub returned incomplete review threads")
        pull=((reply.get("data") or {}).get("repository") or {}).get("pullRequest")
        page=pull.get("reviewThreads") if isinstance(pull,dict) else None
        if (not isinstance(page,dict) or not isinstance(page.get("nodes"),list) or not isinstance(page.get("pageInfo"),dict)
                or "headRefOid" not in pull or "state" not in pull):
            raise Refused(f"GitHub answered without the review threads of pull request #{pr}")
        for node in page["nodes"]:
            if node["isResolved"]:
                continue
            first=((node.get("comments") or {}).get("nodes") or [{}])[0]
            rows.append(dict(thread=node["id"],path=node["path"],
                             line=node["line"] if node["line"] is not None else node["originalLine"],
                             **({"start":node["startLine"]} if node.get("startLine") is not None else {}),
                             **({"side":node["diffSide"]} if node.get("diffSide") else {}),
                             **({"outdated":True} if node.get("isOutdated") is True or ("isOutdated" in node and node["line"] is None) else {}),
                             author=(first.get("author") or {}).get("login") or "a reviewer",
                             finding=bool(FINDING.search(first.get("body") or ""))))
        info=page["pageInfo"]
        if info["hasNextPage"] is not True:
            return dict(head=pull["headRefOid"],state=pull["state"],threads=rows,carried=carried_count(read,owner,repo,pr,pull.get("comments")))
        cursor=info["endCursor"]
        if not isinstance(cursor,str) or not cursor or cursor in cursors:
            raise Refused("incomplete review thread pagination")
        cursors.add(cursor)


def carried_count(read,owner,repo,pr,said):
    """How many general comments carried from a closed draft train the pull request holds unanswered, in all of its comments:
    the last hundred read with its threads, and every earlier hundred while GitHub says there are more."""
    count,seen=0,set()
    while isinstance(said,dict):
        count+=sum(1 for row in said.get("nodes") or [] if CARRIED in (row.get("body") or "") and SETTLED not in (row.get("body") or ""))
        info=said.get("pageInfo") or {}
        if info.get("hasPreviousPage") is not True:
            break
        before=info.get("startCursor")
        if not isinstance(before,str) or not before or before in seen:
            raise Refused("incomplete comment pagination")
        seen.add(before)
        reply=read(["api","graphql","-f","query="+EARLIER,"-f","owner="+owner,"-f","repo="+repo,"-F","number="+str(pr),
                    "-f","before="+before])
        if not isinstance(reply,dict) or reply.get("errors"):
            raise Refused("GitHub returned incomplete comments")
        said=((((reply.get("data") or {}).get("repository") or {}).get("pullRequest") or {}).get("comments"))
    return count


def owed_general(state,pr):
    """The general comments carried to this pull request (dead_train) that its developer has not answered: they are findings
    of the pull request that no review thread of it shows."""
    task=next((row for key,row in state.get("tasks",{}).items() if (row.get("publication") or {}).get("pr")==pr),{})
    answered=set(task.get("generalSettled") or [])
    return [row for row in recorded(state,pr) if row.get("general") and row["thread"] not in answered]


def owned(state):
    """(Task, pull request) for every open pull request the process owns."""
    landed=state.get("landedTasks",{})
    rows=[(key,(task.get("publication") or {})["pr"]) for key,task in state.get("tasks",{}).items()
          if (task.get("publication") or {}).get("pr") and not task["publication"].get("merged") and key not in landed]
    rows+=[(key,entry["pr"]) for key,entry in state.get("migrationInventory",{}).items()
           if entry.get("next")=="resume-existing-pr" and entry.get("pr") and key not in state.get("tasks",{})
           and key not in landed]
    return rows


def recorded(state,pr,head=None):
    """The unresolved comments recorded for this pull request, on this head when one is given."""
    seen=(state.get("reviewThreads") or {}).get(str(pr)) or {}
    return list(seen.get("threads",[])) if head is None or seen.get("head")==head else []


def authors(rows):
    names=sorted({row["author"] for row in rows})
    return ", ".join(f"{name} {sum(1 for row in rows if row['author']==name)}" for name in names)


def observe(store,binding,snapshot,enabled,read_at,*,read=read_threads,clock=time.time,out=None,extra=None,storage=None):
    """Read each owned pull request's unresolved comments, record them against the head, and say once what is new."""
    changed=False
    carrier=None
    shut=set()
    from .train_fault import say as fault_say
    fault_say(snapshot,clock(),out=out)
    # The open threads of the draft train each member Task owes, as that member's own (train_threads).
    from . import dead_train
    # A draft train the process closed unmerged: its members are read now, once, whatever the cache and the wait say.
    closed=dead_train.closed_unseen(snapshot) if extra else set()
    if closed and hasattr(extra,"refresh"):
        extra.refresh()
    train_rows=extra(binding,snapshot) if extra else {}
    for key,pr in owned(snapshot):
        if clock()-read_at.get(pr,0)<EVERY and not (closed and dead_train.rushed(snapshot,pr,closed)):
            continue
        read_at[pr]=clock()
        try:
            found=read(binding,pr)
        except FAILURES as error:
            words=f"{fault(error)}: {error}"
            if read_at.get(("said",pr))!=words:
                # Said once for each distinct fault: the read is tried again every EVERY seconds without saying so.
                read_at[("said",pr)]=words
                print(f"PR #{pr} review comments not read: {words}",file=out or sys.stderr,flush=True)
            continue
        read_at.pop(("said",pr),None)
        seen=(snapshot.get("reviewThreads") or {}).get(str(pr)) or {}
        if found["state"]!="OPEN":
            shut.add(pr)
        threads=found["threads"] if found["state"]=="OPEN" else []
        if threads or found["state"]=="OPEN":
            threads=threads+[row for row in train_rows.get(pr,[]) if row["thread"] not in {t["thread"] for t in threads}]
        if extra and found["state"]=="OPEN":
            # A comment of a draft train that left the open drafts and was closed unmerged is carried to this pull request.
            carrier=carrier or dead_train.Carrier(store,snapshot,enabled,clock=clock,out=out,storage=storage)
            ours={row["thread"] for row in threads}
            threads=threads+[row for row in carrier.settle(binding,key,pr,found["head"],seen.get("threads",[]),
                                                           {row["thread"] for row in train_rows.get(pr,[])})
                             if row["thread"] not in ours]
        ids={row["thread"] for row in threads}
        fresh=[row for row in threads if row["thread"] not in seen.get("logged",[])]
        record=dict(issue=int(key),head=found["head"],threads=threads,logged=sorted(ids))
        if {name:seen.get(name) for name in record}==record or not (threads or seen):
            continue
        for _ in range(8):
            tip,state=store.read()
            check_epoch(state,snapshot["epoch"])
            if not enabled() or state["owner"]!=snapshot["owner"]:
                return changed
            if threads:
                state.setdefault("reviewThreads",{})[str(pr)]=dict(record,at=int(clock()))
            else:
                state.get("reviewThreads",{}).pop(str(pr),None)
            try:
                store.append(tip,state)
                changed=True
                break
            except Conflict:
                continue
        if fresh:
            print(f"PR #{pr} has {len(threads)} unresolved review comment{'' if len(threads)==1 else 's'} "
                  f"({authors(threads)}) on {found['head'][:12]}"
                  +(f", {sum(1 for row in threads if row.get('train'))} on its draft train" if any(row.get("train") for row in threads) else "")
                  +f": Task #{key} owes each a correction or a reason",
                  file=out or sys.stderr,flush=True)
    if closed:
        dead_train.seen_closed(store,closed)
    if extra:
        # What the carrying kept of a pull request that merged or closed, or of a comment that is settled, is forgotten.
        dead_train.prune(store,{pr for _,pr in owned(snapshot)},shut,storage,snapshot=snapshot)
    return changed


def forget(state,pr,closed):
    """Drop the comments the process just resolved from the record, so they are not owed again before the next read."""
    seen=(state.get("reviewThreads") or {}).get(str(pr))
    if seen:
        seen["threads"]=[row for row in seen["threads"] if row["thread"] not in closed]
        if not seen["threads"]:
            state["reviewThreads"].pop(str(pr))


def answer_case(text):
    """How the developer's line answers a comment: 'corrected', 'reasoned', or None when it says neither."""
    text=(text or "").strip()
    return "corrected" if CORRECTED.match(text) else "reasoned" if REASONED.match(text) else None


def before_security(task):
    """Whether this Task's completion check stands at the security review of its published head. Comments on that
    head are answered first: the completion check reads them only after the review, the answer moves the head, and
    the review would be made twice. Until then nothing gives the comments an owner."""
    check=task.get("completionCheck") or {}
    return (task.get("stage")=="verify-task-completion" and check.get("next")=="review-task-security"
            and check.get("head")==(task.get("publication") or {}).get("head"))


def own_heads(state,task):
    """The heads of this registered Task whose comments are its own to answer: the head its artifact (the last approved
    development turn) made, and, for a finished Task, the head its completion check delivered. A finished Task's
    artifact is older than its published head whenever a later round (a security review, a refused change) moved
    the head without a new development turn; the comments on that delivered head are still the Task's."""
    heads={(state.get("actions",{}).get(task.get("artifact")) or {}).get("head")}
    check=task.get("completionCheck") or {}
    if task.get("stage")=="complete" and check.get("next")=="complete":
        heads.add(check.get("head"))
    return heads-{None}


def carried_row(state,row):
    """The row of a comment a draft train carried to the member's own pull request (dead_train) in place of the row of the
    train's dead thread, which a developer sent after the dead thread is still answering. A row not carried is as it was."""
    entry=(state.get("deadTrainCarry") or {}).get(row.get("thread")) or {}
    posted=entry.get("posted")
    if not row.get("train") or not posted or posted.get("resolved") or entry.get("renewed"):
        # A comment carried because a reviewer wrote after the developer's answer is a new comment: that answer is not its.
        return row
    return carried_into(row,posted)


def carried_into(row,posted):
    """The one row a Task's packet holds for a comment carried to its pull request: the packet's row with the carried
    comment's identity, place and (for a general comment) text, and the dead thread it came from."""
    return dict({name:value for name,value in row.items() if name!="train"},via=row["thread"],
                **{name:posted[name] for name in ("thread","path","line","url","general","commentId","body") if name in posted})


def owed_registered(state,key,task,storage=None):
    """The recorded comments on a registered Task's published head that nobody is correcting. A carried comment its
    developer is answering already (the packet it was sent names the dead thread it was carried from) is not owed again."""
    published=task.get("publication") or {}
    if (not published.get("pr") or published.get("merged") or task.get("active") or task.get("ownerDecision")
            or task.get("gateCorrection") or task.get("correction") or task.get("gateDecision")
            or not (task.get("stage") in WAITING or before_security(task)) or published.get("head") not in own_heads(state,task)):
        return []
    rows=recorded(state,published["pr"],published["head"])
    if storage is not None and any(state.get("deadTrainCarry") or {}):
        answering={row["thread"] for _,packet,_ in answering_actions(state,key,task,storage) for row in packet["threads"] if row.get("via")}
        rows=[row for row in rows if row["thread"] not in answering]
    return rows


def route_registered(binding,state,key,task,storage,*,comments=None):
    """The journal changes that return a registered Task to development for the comments on its published head,
    from whatever stage it waits in, or None."""
    from . import gate_findings
    rows=owed_registered(state,key,task,storage)
    if not rows:
        return None
    head=task["publication"]["head"]
    evidence=save_bytes(storage,canonical(dict(pull=dict(unresolved=rows))))
    extra=dict(comments=comments) if comments else {}
    return gate_findings.route(binding,state,int(key),storage,dict(failed=["threads"],head=head,evidence=evidence),**extra)


def ride(state,key,task,storage,*,comments=None,binding=None):
    """The journal change that adds the published head's comments to a correction this Task's developer has not
    started yet, so one development turn answers the finding and the comments. None when there is nothing to add."""
    from . import gate_findings
    published=task.get("publication") or {}
    artifact=state.get("actions",{}).get(task.get("artifact")) or {}
    if (task.get("stage")!="development" or task.get("active") or not task.get("correction") or task.get("threadRider")
            or not published.get("pr") or published.get("head")!=artifact.get("head")):
        return None
    rows=recorded(state,published["pr"],published["head"])
    known=set()
    for digest in task.get("gateFindings",[]):
        try:
            known|={row["thread"] for row in json.loads(read_plan(storage,digest)).get("threads",[])}
        except (OSError,ValueError):
            pass
    rows=[row for row in rows if row["thread"] not in known]
    if not rows:
        return None
    threads=[dict(row,number=index) for index,row in enumerate((comments or gate_findings.thread_comments)(binding,rows),1)]
    packet=dict(gate="threads",issue=int(key),pr=published["pr"],head=published["head"],checks=[],threads=threads,
                numbered=True,mapped=True)
    return dict(threadRider=save_bytes(storage,canonical(packet)))


def answering_actions(state,issue,task,storage):
    """(packet digest, packet, the approved development turn that answered it) for every set of comments this Task's
    developer was sent and the process has not closed yet."""
    done=task.get("threadsResolved",[])
    rows=[]
    for receipt in state.get("stages",{}).get(f"{issue}/development",[]):
        action=state["actions"][receipt]
        for digest in (action.get("gateEvidence"),action.get("threadEvidence")):
            if (not digest or digest in done or action.get("status")!="settled" or action.get("disposition")!="approved"
                    or not action.get("head") or action.get("answersOnly")):
                # A turn that answered with reasons alone made no commit: the Governor's case closes its comments
                # (comment_rounds), and a correction it orders for the same comments is closed here when it lands.
                continue
            try:
                packet=json.loads(read_plan(storage,digest))
            except (OSError,ValueError):
                continue
            if packet.get("threads"):
                packet=dict(packet,threads=[carried_row(state,row) for row in packet["threads"]])
                rows.append((digest,packet,action))
    return rows


def confirmed_head(state,issue,head):
    """Whether conformance approved this head of a registered Task."""
    return any(row.get("inputHead")==head and row.get("status")=="settled" and row.get("disposition")=="approved"
               for row in (state["actions"][r] for r in state.get("stages",{}).get(f"{issue}/conformance",[])))


def unpublished_answer(state,issue,task,storage):
    """The head to publish now: a conformance-approved head that answers review comments and is not on the pull
    request yet. Publishing it at this point lets GitHub mark the comments outdated and the process close them hours
    before QA and the handoff finish, and the head has already been checked against the approved scope."""
    published=task.get("publication") or {}
    artifact=state.get("actions",{}).get(task.get("artifact")) or {}
    head=artifact.get("head")
    if (not published.get("pr") or published.get("merged") or not head or head in (published.get("head"),published.get("pushed"))
            or not confirmed_head(state,issue,head)):
        return None
    return head if answering_actions(state,issue,task,storage) else None


def contains(binding,older,newer,*,read=None):
    """Whether the commit `older` is on the pull request whose head is `newer`."""
    if older==newer:
        return True
    if read is None:
        from .tracker import query as read
    return read(["api",f'repos/{binding["slug"]}/compare/{older}...{newer}']).get("status") in ("ahead","identical")


def on_train(binding,head,threads,*,read=None):
    """Whether the correcting commit is on the draft train each of these comments sits on. A comment of a train is
    answered only once the train carries the member's corrected head, so the train is the one that was corrected."""
    if read is None:
        from .tracker import query as read
    for pr in sorted({row["train"]["pr"] for row in threads if row.get("train")}):
        pull=read(["api",f'repos/{binding["slug"]}/pulls/{pr}'])
        if pull.get("state")=="closed":
            # A train that was closed or merged carries nothing more: its thread holds no member, and the process has
            # nothing left to resolve on it.
            continue
        live=((pull.get("head") or {}).get("sha"))
        if not live or not contains(binding,head,live,read=read):
            return False
    return True


def close_registered(binding,state,issue,task,storage,fence,live_head,*,answers=None,resolve=None,read=None):
    """Close the comments a registered Task's developer answered, once the answering commit is on the pull request.
    Returns the journal change that records it, or None."""
    from .security_threads import developer_answers,resolve_answered
    published=task.get("publication") or {}
    done=list(task.get("threadsResolved",[]))
    tried=dict(task.get("threadsTried") or {})
    closed=[]
    unread=[]
    for digest,packet,action in answering_actions(state,issue,task,storage):
        try:
            if not contains(binding,action["head"],live_head,read=read) or not on_train(binding,action["head"],packet["threads"],read=read):
                continue
            said=(answers or developer_answers)(binding,action["inputHead"],action["head"])
            if not packet.get("numbered"):
                # A correction sent before answer lines were asked for answered every comment with its one commit.
                said={number:"corrected - the developer's correction "+action["head"][:12]
                      for number in range(1,len(packet["threads"])+1)}
            confirmed=confirmed_head(state,issue,action["head"])
            now=(resolve or resolve_answered)(binding,published["pr"],live_head,packet["threads"],said,fence,confirmed=confirmed)
        except Unreadable as error:
            # A packet whose thread GitHub does not serve is tried again on the next pass; it holds back no other packet.
            unread.append(error)
            continue
        closed+=now
        # A comment with an answer that the resolve passed over (the pull request moved under it, or its thread could
        # not be read) is tried again on the next passes, TRIES times; then the next read owes it as a new round.
        missed=[row["thread"] for number,row in enumerate(packet["threads"],1)
                if row["thread"] not in now and answer_case(said.get(number)) in (("corrected","reasoned") if confirmed else ("corrected",))]
        if missed and tried.get(digest,0)<TRIES:
            tried[digest]=tried.get(digest,0)+1
            continue
        tried.pop(digest,None)
        done.append(digest)
    if done==list(task.get("threadsResolved",[])) and tried==dict(task.get("threadsTried") or {}):
        if unread:
            raise unread[0]
        return None
    result=dict(threadsResolved=done,closedThreads=closed)
    general={row["thread"] for _,packet,_ in answering_actions(state,issue,task,storage) for row in packet["threads"] if row.get("general")}
    if general&set(closed):
        result["generalSettled"]=sorted(set(task.get("generalSettled") or [])|(general&set(closed)))
    if tried or task.get("threadsTried"):
        result["threadsTried"]=tried or None
    return result


def ask_review(asked,head,now,request,say,what):
    """Ask the code reviewer for its review of this head: once, once more after REVIEW_WAIT, and after another
    REVIEW_WAIT say that the reviewer never answered. Ready stays held throughout. Returns the record to keep."""
    asked=asked if (asked or {}).get("head")==head else dict(head=head,count=0,at=0)
    if asked["count"]>=2:
        if not asked.get("defect") and now-asked["at"]>=REVIEW_WAIT:
            say(f"Process defect: {what} head {head[:12]} has no code review {int((now-asked['first'])//60)} minutes "
                "after two requests. Ready stays held until the reviewer answers")
            return dict(asked,defect=True)
        return asked
    if asked["count"] and now-asked["at"]<REVIEW_WAIT:
        return asked
    try:
        name=request()
        say(f"{what} head {head[:12]} has no review by {name}; the process requested it"
            +(" again" if asked["count"] else ""))
    except FAILURES as error:
        say(f"{what} head {head[:12]} has no review by its code reviewer and the request failed: {error}")
    return dict(asked,count=asked["count"]+1,at=int(now),first=asked.get("first") or int(now))
